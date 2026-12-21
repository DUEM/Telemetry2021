from datetime import datetime, timedelta, timezone
from typing import Optional
from crccheck.crc import Crc16Modbus
from binascii import hexlify
from cantools.database import DecodeError

import numpy as np
from numpy import uint32
import logging
from Receiver import receiver_config
from Receiver.can_dbc_decoder import DbcDecoder

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

# The DBC message the receiver sets its clock from, and its year signal. Its
# CAN ID, and the range of years accepted (two digits, e.g. 20 to 79 for 2020
# to 2079), come from the DBC files: see TelemetryParser.update_last_gps_time
GPS_TIME_MESSAGE = "TimeAndFix"
GPS_YEAR_SIGNAL = "GpsYear"

# Seconds added to the GPS time in a TimeAndFix message. Firmware before 21
# December 2026 copies the latest GPS time, in whole seconds, into TimeAndFix
# on its own gps_update timer, which is not lined up with the GPS second, so
# the time it sends is the start of a second that began 0 to 1 s earlier (plus
# the GPS module's output delay): half a second on average. Newer firmware
# sends it as soon as the GPS second arrives, always about the same age
# (probably 0.2 to 0.3 s, not yet measured), so its timestamps are a little
# late but steady. Also used by gps_clock.py.
GPS_TIME_AGE = 0.5

# How the receiver's clock follows the TimeAndFix messages. Because of that
# changing age, the GPS time in successive messages, against the board's
# millis, wanders by up to a second, and where the board's timer crosses the
# GPS second it flickers by a whole second from one message to the next (in
# the 16 Dec 2026 logs, 290 times in 8 files). Setting the clock from each
# message made timestamps jump back and forward by up to 1 s. Instead each
# message moves the clock by GPS_TIME_GAIN of its difference from it, phased
# in over the following millis at no more than GPS_TIME_MAX_SLEW (ms per ms),
# so timestamps never go back, and errors of a second average out over about
# 30 messages (30 s at the usual gps_update of 1000 ms). A difference of more
# than GPS_TIME_RESYNC_MS is a real change (e.g. a different GPS time after a
# gap), and the clock is set to it at once, as it is from the first GPS time
# and after a board restart.
GPS_TIME_GAIN = 1 / 30
GPS_TIME_MAX_SLEW = 0.1
GPS_TIME_RESYNC_MS = 3000


class TelemetryParser:
    """Checks, times and decodes the frames of one session."""

    def __init__(
        self, config: Optional[dict] = None, dbc_set: Optional[str] = None
    ):
        """Decode with one DBC set of `config`.

        Args:
            config: settings from receiver_config.load_config. Without it,
                the set in use for this run (receiver_config.dbc_files).
            dbc_set: name of a set in the config's dbc_sets (default: its
                dbc_default_set). Needs `config`.
        """
        if config is None and dbc_set is not None:
            raise ValueError("dbc_set needs the config it is named in")
        files = None
        if config is not None:
            files = receiver_config.dbc_set_files(config, dbc_set)
        self.decoder = DbcDecoder(files)
        # The GPS time message's CAN ID (as sent over the radio: its lowest 16
        # bits) and the years accepted, from the DBC files
        try:
            gps_time_message = self.decoder.database.get_message_by_name(GPS_TIME_MESSAGE)
        except KeyError:
            logger.error(
                "No %s message in the DBC files: timestamps cannot follow GPS time",
                GPS_TIME_MESSAGE,
            )
            gps_time_message = None
        self.gps_time_id = None if gps_time_message is None else gps_time_message.frame_id & 0xFFFF
        year = None if gps_time_message is None else gps_time_message.get_signal_by_name(GPS_YEAR_SIGNAL)
        self.gps_year_min = year.minimum if year is not None and year.minimum is not None else 0
        self.gps_year_max = year.maximum if year is not None and year.maximum is not None else 99
        # Time reference: a frame's time is last_gps_time plus the board's
        # millis since time_fetched (uint32, so the subtraction wraps around
        # correctly), plus the part of the correction _slew_ms phased in so far
        # (see GPS_TIME_GAIN). Moved towards each valid TimeAndFix GPS message.
        # Until the first one arrives, the first frame received sets it to the
        # laptop's clock at that frame's millis (time_fetched None means not
        # set yet), so early timestamps are only off by the radio delay,
        # however long the board has been running. The same is done when the
        # board's millis go back (it restarted) until the next TimeAndFix: see
        # translate_msg.
        self.last_gps_time: datetime = datetime.now(timezone.utc)
        self.time_fetched: Optional[uint32] = None
        self._slew_ms = 0.0       # correction (ms) phased in after time_fetched
        self._slew_span_ms = 0.0  # over this many ms of millis
        self._gps_synced = False  # whether the reference comes from GPS time
        # True while implausible GPS dates are being ignored (logged once per run)
        self._gps_date_rejected = False

    def __get_time(self, received_millis: uint32) -> datetime:
        # uint32 subtraction already wraps around correctly (e.g. 100 - (2**32 - 1000)
        # -> 1100), so no extra unsigning is needed here. This works as long as the
        # GPS update is not older than 2**32-1 milliseconds.
        with np.errstate(over="ignore"):
            millis_delta: uint32 = received_millis - self.time_fetched

        delta_ms = millis_delta.item()
        if delta_ms >= self._slew_span_ms:
            slew_ms = self._slew_ms
        else:
            slew_ms = self._slew_ms * delta_ms / self._slew_span_ms
        current_time = self.last_gps_time + timedelta(milliseconds=delta_ms + slew_ms)
        logger.debug(
            "millis_delta: %i -> Current Time: %s",
            millis_delta.item(),
            current_time.strftime("%Y-%m-%d %H:%M:%S.%f"),
        )
        return current_time

    def __millis_went_back(self, received_millis: uint32) -> bool:
        """True if the frame's millis are before the time reference's.

        A difference of 2**31 ms (24.9 days) or more in the uint32 subtraction
        means the millis went back, not forward: the board restarted. (Normal
        running never goes back: in the 16 Dec 2026 radio log of 1.6 million
        frames, the only times it did were the 7 board restarts.) The wrap of
        millis after 49.7 days still counts as going forward.
        """
        with np.errstate(over="ignore"):
            millis_delta: uint32 = received_millis - self.time_fetched
        return millis_delta.item() >= 2**31

    # TRANSLATE MESSAGE REGION
    def translate_msg(
        self, msg_bytes_and_time: bytearray
    ) -> tuple[
        str, str, dict, datetime, bool
    ]:  # Format: TI0 TI1 TI2 TI3 ID0 ID1 DLC B0 B1 B2 B3 B4 B5 B6 B7 CRC0 CRC1 (NOTE that end of frame marker is not included)
        logger.debug("Translating -> %s", msg_bytes_and_time)

        can_msg_bytes = msg_bytes_and_time[4:]

        # CRC check
        msg_crc_status = self.__check_crc(msg_bytes_and_time)
        if not msg_crc_status:
            logger.debug("CRC FAILED (ignoring message) ")
            return (
                "CRCFail",
                "",
                {"Data": hexlify(msg_bytes_and_time).decode("ascii")},
                self.last_gps_time,
                False,
            )

        # convert received millis delta time
        received_millis_time = np.frombuffer(
            msg_bytes_and_time[:4], dtype=uint32
        )[0]
        if self.time_fetched is None:  # first frame: no GPS time yet
            self.__set_reference(datetime.now(timezone.utc), received_millis_time, gps=False)
        elif self.__millis_went_back(received_millis_time):
            # The board restarted (its millis start again from 0). Until its
            # next TimeAndFix, time frames from the laptop's clock now, as for
            # the first frame of a run: otherwise the uint32 subtraction in
            # __get_time gives about 49.7 days, e.g. 2027-02-04 for a frame
            # sent on 2026-12-16, when the radio loses the first TimeAndFix
            # after the restart and another frame arrives first.
            logger.warning(
                "Board millis went back from %i to %i (board restarted): "
                "timing frames from the laptop's clock until the next GPS time",
                self.time_fetched, received_millis_time,
            )
            self.__set_reference(datetime.now(timezone.utc), received_millis_time, gps=False)
        msg_time = self.__get_time(received_millis_time)

        # do a lookup in spreadsheet using can id to work out can message type
        can_id = self.get_can_id(msg_bytes_and_time)

        # Data bytes: exactly the DLC declares, never the CRC that follows them
        # (Format: TI0..TI3 ID0 ID1 DLC B0..B(DLC-1) CRC0 CRC1)
        dlc = can_msg_bytes[2] if len(can_msg_bytes) > 2 else 0
        frame_data = can_msg_bytes[3:-2]
        # A frame whose data length differs from its DLC is malformed, even if
        # the CRC passes: e.g. two frames run together after a lost end of
        # frame marker can pass the 16-bit CRC by chance (about 1 in 65536).
        if len(frame_data) != dlc:
            logger.warning(
                "CAN ID %x: DLC is %i but the frame has %i data bytes",
                can_id, dlc, len(frame_data),
            )
            return (
                "DLC MISMATCH",
                "ERROR",
                {"ID": can_id, "DLC": dlc, "Bytes": len(frame_data)},
                msg_time,
                msg_crc_status,
            )

        # Translate
        try:
            message_name, message_source, decoded_message = self.decoder.decode_can_msg(
                can_id, frame_data
            )
        except KeyError:
            logger.warning("No entry in dbc for CAN ID %x", can_id)
            return "ID UNRECOGNISED", "ERROR", {"ID": can_id}, msg_time, msg_crc_status
        except DecodeError as error:
            # e.g. fewer data bytes than the message's length in the dbc file
            logger.warning("CAN ID %x could not be decoded: %s", can_id, error)
            return "DECODE ERROR", "ERROR", {"ID": can_id, "DLC": dlc}, msg_time, msg_crc_status

        if can_id == self.gps_time_id and decoded_message["GpsDay"] != 0:
            self.update_last_gps_time(decoded_message, received_millis_time)
            msg_time = self.__get_time(received_millis_time)  # the clock it has just moved
        return message_name, message_source, decoded_message, msg_time, msg_crc_status

    def update_last_gps_time(self, gps_message, received_millis_time):
        logger.debug("Updating GPS time...")
        # Before it has the date from the satellites, the GPS module can report
        # a default date in 2080 (e.g. 2080-01-06), without a position fix.
        # Only accept plausible years. A fix is not required: the module often
        # has the correct time before it has a position.
        # The years accepted are GpsYear's range in the DBC files
        if not self.gps_year_min <= gps_message["GpsYear"] <= self.gps_year_max:
            if not self._gps_date_rejected:
                logger.warning(
                    "Ignoring implausible GPS date (year %i) until a valid one arrives: %s",
                    2000 + gps_message["GpsYear"], str(gps_message),
                )
                self._gps_date_rejected = True
            return
        self._gps_date_rejected = False
        try:
            gps_time = datetime(
                hour=gps_message["GpsHour"],
                minute=gps_message["GpsMinute"],
                second=gps_message["GpsSeconds"],
                day=gps_message["GpsDay"],
                month=gps_message["GpsMonth"],
                year=2000 + gps_message["GpsYear"],
                tzinfo=timezone.utc,
            )  # msgData only contains last 2 digits of year so have to add 2000
        except ValueError:
            logger.exception("Invalid values for GPS time, %s", str(gps_message))
            return
        # the GPS time when the message was sent, on average
        sample = gps_time + timedelta(seconds=GPS_TIME_AGE)
        if not self._gps_synced or self.time_fetched is None:
            # the first GPS time, or the first since the board restarted
            self.__set_reference(sample, received_millis_time, gps=True)
        else:
            current = self.__get_time(received_millis_time)
            error_ms = (sample - current) / timedelta(milliseconds=1)
            if abs(error_ms) > GPS_TIME_RESYNC_MS:
                logger.warning(
                    "GPS time is %.1f s from the receiver's clock: setting the clock to it",
                    error_ms / 1000,
                )
                self.__set_reference(sample, received_millis_time, gps=True)
            else:
                # carry on from the clock as it is now, and phase in a part
                # of the difference
                self.__set_reference(current, received_millis_time, gps=True)
                self._slew_ms = error_ms * GPS_TIME_GAIN
                self._slew_span_ms = abs(self._slew_ms) / GPS_TIME_MAX_SLEW
        logger.debug(
            "GPS time is now: %s", self.last_gps_time.strftime("%Y-%m-%d %H:%M:%S.%f")
        )

    def __set_reference(self, time: datetime, millis, gps: bool):
        """Time `time` at the board's `millis`, with no correction to phase in."""
        self.last_gps_time = time
        self.time_fetched = millis
        self._slew_ms = 0.0
        self._slew_span_ms = 0.0
        self._gps_synced = gps

    @staticmethod
    def get_can_id(msg_bytes_and_time: bytearray) -> Optional[int]:
        """Read the CAN ID (ID0 ID1) from a raw frame.

        Returns None if the frame is too short to hold one, which can happen
        for corrupted frames that fail the CRC check.
        """
        if len(msg_bytes_and_time) < 6:
            return None
        return msg_bytes_and_time[4] << 8 | msg_bytes_and_time[5]

    @staticmethod
    def __check_crc(msg_bytes: bytearray) -> bool:
        data = msg_bytes[0:-2]  # All except the last two
        crc_rcvd = int.from_bytes(
            msg_bytes[-2:], "big"
        )  # Convert received CRC code to int
        crc_calc = Crc16Modbus.calc(data)
        return crc_calc == crc_rcvd
