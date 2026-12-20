"""AT command mode access to an XBee radio on an open serial port, and the
laptop XBee's link counters for LiveTelemetry.

Used by LiveTelemetry.py, which resets the laptop XBee's packet counters when
a session starts and prints them when it ends (Ctrl-C), and by
tools/check_xbee_settings.py, which reads all of an XBee's settings.

The XBee must be in transparent mode (AP = 0), as the telemetry radios are.
Entering command mode needs about 1 s without sending to the XBee either side
of +++ (its guard time GT), so each use takes about 3 s, and radio data
arriving meanwhile is thrown away.
"""

import re
import time
from typing import NamedTuple, Optional

GUARD_TIME = 1.1  # s of silence either side of +++ (XBee default GT = 1 s)
RESPONSE_TIMEOUT = 1.5  # s to wait for each reply

# The counters are 16 bits: at FFFF the true count may be higher
COUNTER_MAX = 0xFFFF


class XBeeError(Exception):
    pass


class XBee:
    """AT command mode access to an XBee on an open serial port."""

    def __init__(self, port, guard_time=GUARD_TIME, timeout=RESPONSE_TIMEOUT):
        self.port, self.guard_time, self.timeout = port, guard_time, timeout
        self.port.timeout = timeout

    def enter_command_mode(self) -> bool:
        """Send +++ with the guard times; True if the XBee answers OK.

        Data received over the radio may arrive before the OK, so look for OK
        at the end of whatever comes back.
        """
        time.sleep(self.guard_time)
        self.port.reset_input_buffer()
        self.port.write(b"+++")
        self.port.flush()
        time.sleep(self.guard_time)
        received = bytearray()
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            received += self.port.read(self.port.in_waiting or 1)
            if received.endswith(b"OK\r"):
                return True
        return False

    def command(self, cmd: str):
        """Send AT<cmd>; return the reply text, or None if the module does not support it."""
        self.port.reset_input_buffer()
        self.port.write(f"AT{cmd}\r".encode("ascii"))
        raw = self.port.read_until(b"\r")
        if not raw.endswith(b"\r"):
            raise XBeeError(f"no reply to AT{cmd}: the XBee may have left command mode")
        # Replies are printable ASCII. Radio data from the car arriving just
        # before a reply is binary: keep only the printable text before the \r.
        reply = re.split(rb"[^\x20-\x7e]", raw[:-1])[-1].decode("ascii").strip()
        if reply == "":
            raise XBeeError(f"no reply to AT{cmd}: the XBee may have left command mode")
        return None if reply == "ERROR" else reply

    def exit_command_mode(self):
        self.port.write(b"ATCN\r")
        self.port.read_until(b"\r")


# ---------------------------------------------------------------------------
# Link counters of the laptop (receiving) XBee, for LiveTelemetry
#
#   GD  good packets received        ER  received packets with errors
#   DB  signal strength (RSSI) of the last packet received, in -dBm
#
# GD and ER count from when the XBee is powered on, and the laptop XBee stays
# powered over USB between sessions, so LiveTelemetry sets them to 0 (ATGD0,
# ATER0) when a session starts. That is not saved to the XBee's settings (no
# ATWR). DB is only the last packet's: if the car was switched off first, it
# is the car's last transmission, wherever the car was then.
# ---------------------------------------------------------------------------


class LinkCounters(NamedTuple):
    good: Optional[int]  # GD; None if the XBee does not support it
    errors: Optional[int]  # ER
    rssi_dbm: Optional[int]  # DB as dBm (negative); None if unsupported or no packet yet


def _with_command_mode(connection, action, guard_time, timeout):
    """Run action(xbee) in command mode on an open serial connection, then
    leave command mode and put the connection's timeout back as it was.
    Raises XBeeError if the XBee does not answer."""
    old_timeout = connection.timeout
    xbee = XBee(connection, guard_time, timeout)
    try:
        if not xbee.enter_command_mode():
            raise XBeeError("the XBee did not answer +++ (not an XBee, or not in transparent mode?)")
        try:
            return action(xbee)
        finally:
            xbee.exit_command_mode()
    finally:
        connection.timeout = old_timeout


def reset_link_counters(connection, guard_time=GUARD_TIME, timeout=RESPONSE_TIMEOUT) -> bool:
    """Set the XBee's GD and ER counters to 0. True if both were reset.
    Raises XBeeError if the XBee does not answer."""
    return _with_command_mode(
        connection,
        lambda xbee: all(xbee.command(cmd) is not None for cmd in ("GD0", "ER0")),
        guard_time, timeout)


def read_link_counters(connection, guard_time=GUARD_TIME, timeout=RESPONSE_TIMEOUT) -> LinkCounters:
    """Read the XBee's GD, ER and DB. Raises XBeeError if the XBee does not answer."""
    def read(xbee):
        values = {cmd: xbee.command(cmd) for cmd in ("GD", "ER", "DB")}
        number = {cmd: None if raw is None else int(raw, 16) for cmd, raw in values.items()}
        rssi = number["DB"]
        return LinkCounters(number["GD"], number["ER"], None if not rssi else -rssi)
    return _with_command_mode(connection, read, guard_time, timeout)


def describe_link_counters(counters: LinkCounters, since_reset: bool, seconds: Optional[float] = None) -> str:
    """One line for the end of a session, e.g.
    'Laptop XBee during this session: 41230 good packets (about 7.9 a second), 312 with errors
    (0.75 % of packets), last packet received at -87 dBm'"""
    def count(value, what):
        if value is None:
            return f"{what} not supported"
        return f"{value} {what}" + (" (the counter's maximum: there were probably more)"
                                    if value >= COUNTER_MAX else "")

    good, errors = counters.good, counters.errors
    parts = [count(good, "good packets")]
    if good is not None and seconds and seconds > 0 and good < COUNTER_MAX:
        parts[0] += f" (about {good / seconds:.1f} a second)"
    part = count(errors, "with errors")
    if good is not None and errors is not None and good + errors > 0:
        part += f" ({100 * errors / (good + errors):.2f} % of packets)"
    parts.append(part)
    parts.append("no packet received" if counters.rssi_dbm is None
                 else f"last packet received at {counters.rssi_dbm} dBm")
    when = "during this session" if since_reset else "since it was powered on (not reset at the start)"
    return f"Laptop XBee {when}: " + ", ".join(parts)
