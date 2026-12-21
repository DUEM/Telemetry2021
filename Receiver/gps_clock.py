"""The laptop clock against the car's GPS time, and setting it through chrony.

Each TimeAndFix message (0x0F6) from the telemetry board carries the GPS date
and time in whole seconds. GpsClock compares it with the laptop clock when the
frame arrives and:

* keeps the difference, laptop clock minus GPS time, for the receiver to
  record in InfluxDB (Receiver/RadioLink, field LaptopClockOffsetSeconds);
* if setting the laptop clock is on (gpsSetsLaptopClock in config.yml, asked
  at start-up), sends it to chrony as a time sample, through chrony's SOCK
  reference clock socket (chronySocket in config.yml). chrony then sets the
  laptop clock from it. gpstime/setup_chrony.py sets chrony up for this: see
  gpstime/README.md.

Accuracy: firmware before 21 December 2026 copies the latest GPS time into
TimeAndFix every gps_update ms, on a timer not lined up with the GPS second, so
the time in a message is the start of a second that began 0.1 to 1.5 s
earlier. (Newer firmware sends it as soon as the GPS second arrives, so it is
always about the same age: see Telemetry/README.md.) GPS_TIME_AGE
adds the average of the part of that delay that comes from the timer (half a
second), so samples are within about +-0.5 s of GPS time; chrony's median
filter evens them out. The rest (the GPS module's output delay and the radio,
typically 0.1 to 0.4 s together) can be calibrated with the offset option of
the refclock line in chrony (see gpstime/README.md).

Only messages with a position fix and a plausible date are used: before a fix
the GPS module's time can come from its own backup clock, which may be wrong.
"""

import logging
import socket
import struct
from datetime import datetime, timezone
from typing import Optional

from cantools.database import DecodeError
from crccheck.crc import Crc16Modbus

from Receiver.can_dbc_decoder import DbcDecoder
from Receiver.telemetry_parser import GPS_TIME_AGE, GPS_TIME_MESSAGE, GPS_YEAR_SIGNAL

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

# GPS_TIME_AGE (from telemetry_parser.py), in seconds, is added to the GPS time
# in a TimeAndFix message: the average time since the GPS second it shows
# began, from the board's timer alone (see above)

# chrony's SOCK refclock sample (refclock_sock.c), in the machine's own layout:
# struct timeval tv (long, long); double offset; int pulse; int leap; int _pad;
# int magic
CHRONY_SAMPLE_FORMAT = "@lldiiii"
CHRONY_SAMPLE_MAGIC = 0x534F434B  # "SOCK"

_SETUP_HINT = "Set chrony up for GPS time with: sudo python3 gpstime/setup_chrony.py (see gpstime/README.md)"


def chrony_sample(when: float, offset: float) -> bytes:
    """A chrony SOCK sample: at laptop time `when` (seconds since 1970), the
    reference clock (GPS) is `offset` seconds ahead of the laptop clock."""
    seconds = int(when // 1)
    microseconds = int(round((when - seconds) * 1e6))
    if microseconds == 1_000_000:
        seconds, microseconds = seconds + 1, 0
    return struct.pack(CHRONY_SAMPLE_FORMAT, seconds, microseconds, offset, 0, 0, 0, CHRONY_SAMPLE_MAGIC)


class GpsClock:
    """Compares GPS time with the laptop clock, and optionally sets the laptop
    clock from it through chrony."""

    def __init__(self, set_clock: bool, socket_path: str, decoder: Optional[DbcDecoder] = None):
        self.set_clock = set_clock
        self.socket_path = socket_path
        decoder = decoder or DbcDecoder()
        try:
            self._message = decoder.database.get_message_by_name(GPS_TIME_MESSAGE)
        except KeyError:
            logger.error("No %s message in the DBC files: the laptop clock cannot be compared with GPS time",
                         GPS_TIME_MESSAGE)
            self._message = None
        self._id = None if self._message is None else self._message.frame_id & 0xFFFF
        year = None if self._message is None else self._message.get_signal_by_name(GPS_YEAR_SIGNAL)
        self._year_min = year.minimum if year is not None and year.minimum is not None else 0
        self._year_max = year.maximum if year is not None and year.maximum is not None else 99
        self._offsets = []  # laptop clock minus GPS time, since take_offset was last called
        self._socket = None
        self._failure = None  # the last reason chrony could not be sent a sample (reported once)
        self._first_sample_sent = False

    def gps_time(self, frame: bytes) -> Optional[datetime]:
        """The GPS time in a TimeAndFix frame (without its end of frame marker),
        or None if it is not one, fails its CRC, has no position fix or an
        implausible date."""
        if self._id is None or len(frame) < 9 or (frame[4] << 8 | frame[5]) != self._id:
            return None
        if Crc16Modbus.calc(frame[:-2]) != int.from_bytes(frame[-2:], "big"):
            return None
        data = frame[7:-2]
        if len(data) != frame[6]:
            return None
        try:
            values = self._message.decode(data, decode_choices=False)
        except DecodeError:
            return None
        if values["GpsFix"] != 1 or values["GpsDay"] == 0:
            return None
        if not self._year_min <= values["GpsYear"] <= self._year_max:
            return None
        try:
            return datetime(2000 + values["GpsYear"], values["GpsMonth"], values["GpsDay"], values["GpsHour"],
                            values["GpsMinute"], values["GpsSeconds"], tzinfo=timezone.utc)
        except ValueError:
            return None

    def frame(self, frame: bytes, arrived: float) -> Optional[float]:
        """Use a frame that arrived at laptop time `arrived` (seconds since
        1970, time.time()). If it is a usable TimeAndFix, keep the offset and,
        if setting the clock is on, send it to chrony. Returns the offset
        (laptop clock minus GPS time, seconds), or None."""
        gps = self.gps_time(frame)
        if gps is None:
            return None
        offset = arrived - (gps.timestamp() + GPS_TIME_AGE)
        self._offsets.append(offset)
        if self.set_clock:
            self._send(arrived, -offset)
        return offset

    def take_offset(self) -> Optional[float]:
        """The average offset (laptop clock minus GPS time, seconds) since the
        last call, or None if no GPS time arrived meanwhile."""
        if not self._offsets:
            return None
        offset = sum(self._offsets) / len(self._offsets)
        self._offsets = []
        return offset

    def _send(self, when: float, gps_ahead: float) -> None:
        try:
            if self._socket is None:
                self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            self._socket.sendto(chrony_sample(when, gps_ahead), self.socket_path)
        except OSError as e:
            reason = type(e).__name__
            if reason != self._failure:  # once per kind of failure, not every second
                self._failure = reason
                if isinstance(e, FileNotFoundError):
                    why = f"there is no chrony GPS socket {self.socket_path}"
                elif isinstance(e, ConnectionRefusedError):
                    why = f"chrony is not reading {self.socket_path} (is chrony running?)"
                elif isinstance(e, PermissionError):
                    why = f"no permission to write to {self.socket_path}"
                else:
                    why = str(e)
                logger.warning("Cannot set the laptop clock from GPS time: %s. %s", why, _SETUP_HINT)
            return
        if self._failure is not None:
            logger.info("Sending GPS time to chrony again")
            self._failure = None
        if not self._first_sample_sent:
            self._first_sample_sent = True
            logger.info("Laptop clock is %.1f s %s GPS time: chrony is setting it from GPS time",
                        abs(gps_ahead), "behind" if gps_ahead > 0 else "ahead of")

    def close(self) -> None:
        if self._socket is not None:
            self._socket.close()
            self._socket = None
