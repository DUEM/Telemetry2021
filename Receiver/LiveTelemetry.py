import serial
from influxdb import InfluxDBClient
from influxdb.exceptions import InfluxDBClientError, InfluxDBServerError
from requests.exceptions import RequestException
from Receiver import receiver_config
from Receiver.can_bus_load import CanBusLoad
from Receiver.frame_reader import END_OF_FRAME_MARKER, FrameAssembler
from Receiver.gps_clock import GpsClock
from Receiver.serial_port import DEFAULT_BAUD, describe_port, list_serial_ports, suggest_port
from Receiver.telemetry_storer import car_time, store_data, store_flag, store_receiver_stats, end_session
from Receiver.weather_forecast import start_in_background as start_weather_forecast
from Receiver.xbee_at import XBeeError, describe_link_counters, read_link_counters, reset_link_counters
import argparse
import atexit
import errno
import logging
import os
import re
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple, Optional

# print every decoded CAN message (logged at INFO by telemetry_storer) to stdout
logging.basicConfig(
    stream=sys.stdout,
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

#trying to exit gracefully
keepLooping = True
def onProgramExit():
    global keepLooping
    keepLooping = False
def sigintHandler(sig, frame):
    onProgramExit()


# With no bytes waiting, sleep this long (seconds) before checking the port
# again, instead of looping straight away and keeping a CPU core at 100 %. The
# operating system buffers the serial port meanwhile (4096 bytes on Linux,
# about 3 s of radio traffic), so no data is lost. (From Ben Jennery's
# receiver-buffering branch.)
IDLE_SLEEP = 0.005


def receive(connection, store=store_data, keep_running=lambda: keepLooping,
            store_stats=store_receiver_stats, gps_clock=None, screen=None):
    """Radio listen loop: split the byte stream on the end of frame marker and
    pass each frame to `store`.

    The marker is not escaped inside frames, so the pieces go through a
    FrameAssembler, which re-joins frames split by a 0x7E in their timestamp,
    data or CRC (see frame_reader.py). A re-joined frame is stored as soon as
    its last piece arrives. Complete frames at the start or end of a piece
    that cannot be completed (frames run together after radio losses) are
    split off and stored; the bytes left are stored and reported as a CRC
    failure, as before. Returns the FrameAssembler, for its counts.

    Every bandwidthLogInterval seconds (Receiver/config.yml) it passes to
    `store_stats`, which
    records them in InfluxDB (measurement Receiver/RadioLink, laptop time)
    once the first frame has arrived, both as floats with 1 k = 1024:
    * KilobytesPerSecond: the radio bandwidth, kilobytes received per second;
    * FramesPerSecond: frames received per second, every message from the
      board whether or not it then passes its CRC check;
    * CanBusEstimatedKilobitsPerSecond: the estimated CAN bus load on the car, kilobits
      per second, from the exact bus length of each frame received plus one
      full-length frame per CAN overflow the board reports (see
      can_bus_load.py);
    * LaptopClockOffsetSeconds: with a `gps_clock` (a GpsClock), the laptop
      clock minus GPS time, averaged over the TimeAndFix messages received in
      that time (positive: the laptop clock is ahead). Left out if none
      arrived.
    They are not printed on the terminal. Each frame is also passed to
    `gps_clock`, with the laptop time it arrived, which can set the laptop
    clock from GPS time (see gps_clock.py). `screen` (a FlagScreen, see
    flag_screen.py) is updated on every pass of the loop.
    """
    assembler = FrameAssembler()
    frameBuffer = bytearray()
    bytes_received = 0  # since the last bandwidth log line
    frames_received = 0  # since the last bandwidth log line
    can_load = CanBusLoad()  # CAN bus bits since the last bandwidth log line
    last_bandwidth_log = time.monotonic()
    while keep_running():
        try:
            waiting = connection.in_waiting  # number of bytes ready to be processed
            data = connection.read(waiting) if waiting else b""
            if gps_clock is not None:
                arrived = time.time()  # laptop clock, for comparing with GPS time
        except OSError as e:  # port gone: USB unplugged, or the SIL replay ended (serial.SerialException is an OSError)
            logging.error("Serial port lost (%s): stopping the receiver", e)
            break
        if not data:
            time.sleep(IDLE_SLEEP)  # nothing waiting: do not spin
        for byte in data:
            if byte == END_OF_FRAME_MARKER[0]:
                for frame in assembler.push(frameBuffer):
                    can_load.add_frame(frame)
                    frames_received += 1
                    store(frame)
                    if gps_clock is not None:
                        gps_clock.frame(frame, arrived)
                frameBuffer = bytearray()  # reset buffer
            else:
                frameBuffer.append(byte)
        if screen is not None:
            screen.update()  # keys and drawing, never waits
        # radio bandwidth (kilobytes/s) and CAN bus load (kilobits/s), recorded every few seconds
        bytes_received += len(data)
        elapsed = time.monotonic() - last_bandwidth_log
        if elapsed >= receiver_config.bandwidthLogInterval:
            kilobytes_per_second = bytes_received / elapsed / 1024.0  # kB/s (1 kB = 1024 bytes), always a float
            can_kilobits_per_second = can_load.take_bits() / elapsed / 1024.0  # kbit/s (1 kbit = 1024 bits)
            stats = {"KilobytesPerSecond": kilobytes_per_second,
                     "FramesPerSecond": frames_received / elapsed,
                     "CanBusEstimatedKilobitsPerSecond": can_kilobits_per_second}
            offset = None if gps_clock is None else gps_clock.take_offset()
            if offset is not None:
                stats["LaptopClockOffsetSeconds"] = offset
            store_stats(stats, datetime.now(timezone.utc))
            bytes_received = 0
            frames_received = 0
            last_bandwidth_log = time.monotonic()
    for frame in assembler.flush():  # pieces held back when the loop stopped
        store(frame)
    return assembler  # its counts: rejoined, split


def open_flag_screen(*args, **kwargs):
    """The split screen for adding flags, or None where it cannot be used."""
    try:
        from Receiver import flag_screen
    except ImportError:  # Python on Windows has no curses
        print("No split screen on this computer (Python has no curses module): flags cannot be added")
        return None
    return flag_screen.open_flag_screen(*args, **kwargs)


def cannot_open_hint(port, e):
    """What to check when serial port `port` could not be opened (error e)."""
    if e.errno == errno.ENOENT:
        return (
            f"{port} does not exist. Check the XBee's USB adapter is plugged in and "
            "pick its port from the list (Windows: Device Manager > Ports). For a "
            "software-in-the-loop replay, start socat first so that it creates the port."
        )
    if e.errno == errno.EACCES:
        return (
            f"No permission to open {port}. On Linux, add yourself to the group "
            "that owns it (usually dialout: sudo usermod -aG dialout $USER), then "
            "log out and back in."
        )
    return (
        f"Check that {port} is the XBee's port and that no other program "
        "(XCTU, a serial monitor, another receiver) has it open."
    )


def try_open_serial_port(port, baud):
    """Open serial port `port`, or say why it cannot be opened (e.g. the XBee
    is not plugged in) and what to check, and return None."""
    try:
        return serial.Serial(port, baud)
    except serial.SerialException as e:
        # wrong name, unplugged, in use by another program, no permission
        print(f"Cannot open serial port {port}: {e}\n{cannot_open_hint(port, e)}")
        return None


def _natural_order(name):
    """Sort key: /dev/ttyS2 before /dev/ttyS10."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", name)]


def print_serial_ports(ports):
    """List the USB serial ports in full; the XBee is always one of these.
    Other ports (e.g. the 32 /dev/ttyS* most Linux PCs have, mostly with no
    hardware behind them) are summarised on one line."""
    if not ports:
        print("Serial ports found: none")
        return
    usb = sorted((p for p in ports if p.vid is not None), key=lambda p: _natural_order(p.device))
    other = sorted((p.device for p in ports if p.vid is None), key=_natural_order)
    print("Serial ports found:" if usb else "Serial ports found: no USB serial ports")
    for p in usb:
        print(f"  {describe_port(p)}")
    if other:
        names = ", ".join(other) if len(other) <= 3 else f"{other[0]} to {other[-1]}"
        print(f"  (and {len(other)} other serial port{'s' if len(other) > 1 else ''}, not USB so not the XBee: {names})")


def ask_serial_port(default, ask, last=None):
    """List the serial ports, suggest one if the default port is not plugged
    in, and ask which port to use (the Serial port question)."""
    ports = list_serial_ports()
    print_serial_ports(ports)
    if default not in {p.device for p in ports}:
        suggested, reason = suggest_port(ports, saved_port=last)
        if suggested:
            how = "type l to use it" if suggested == last else "type it to use it"
            print(f"Suggested: {suggested} ({reason}): {how}")
    return _ask("Serial port", default, ask, last=last)


_TRUE_WORDS = ("true", "t", "yes", "y", "on", "1")
_FALSE_WORDS = ("false", "f", "no", "n", "off", "0")


def _shown(value):
    return str(value).lower() if isinstance(value, bool) else value


def _ask(question, default, ask, check=None, last=None):
    """Ask `question`, showing `default` (and `last`, the value used last time,
    if there is one); return the answer, or `default` if the answer is blank
    (or there is no input, e.g. stdin is not a terminal). When `last` is
    shown, d also gives the default and l gives `last`.
    `check(text)` returns (value, None) or (None, reason to ask again)."""
    if last is None:
        brackets = f"[ default: {_shown(default)} ]"
    else:
        brackets = f"[ default: {_shown(default)}, last used: {_shown(last)} ]"
    while True:
        try:
            answer = ask(f"{question} {brackets}: ").strip()
        except EOFError:  # no input: use the default
            print()
            return default
        if not answer:
            return default
        if last is not None and answer.lower() == "d":
            return default
        if last is not None and answer.lower() == "l":
            return last
        if check is None:
            return answer
        value, problem = check(answer)
        if problem is None:
            return value
        print(f"  {problem}")


def _true_or_false(answer):
    word = answer.lower()
    if word in _TRUE_WORDS:
        return True, None
    if word in _FALSE_WORDS:
        return False, None
    return None, "Please answer true or false (or yes / no), or press Enter for the default"


def _file_name(answer):
    if any(c.isspace() for c in answer):
        return None, "The session name cannot contain spaces: use - or _ instead (e.g. race-day1)"
    if any(c in answer for c in '/\\:*?"<>|'):
        return None, 'The session name is used in file names: it cannot contain / \\ : * ? " < > |'
    return answer, None


def _create_or_default(answer):
    word = answer.lower()
    if word in ("create", "c"):
        return "create", None
    if word in ("default", "d"):
        return "default", None
    return None, "Please answer create (c) or default (d), or press Enter for the default"


def _continue_or_quit(ask):
    """Pause after a warning until Return (carry on) or q / Q (quit without
    starting). Any other answer asks again."""
    while True:
        try:
            answer = ask("Press Return to continue, or q to quit: ").strip()
        except EOFError:  # no input (not run from a terminal): carry on
            print()
            return
        if answer == "":
            return
        if answer.lower() == "q":
            sys.exit("Quit: the receiver was not started")
        print("  Please press Return on its own to continue, or q then Return to quit")


def check_influx_database(credentials, default_db, ask=input):
    """Check that the InfluxDB database in `credentials` exists. If it does
    not, ask whether to create it or use `default_db` (the one in
    config.yml). Returns the credentials to use."""
    db = credentials.db
    try:
        client = InfluxDBClient(
            host=credentials.host, port=credentials.port,
            username=credentials.username, password=credentials.password, timeout=5,
        )
        existing = {d["name"] for d in client.get_list_database()}
    except (RequestException, InfluxDBClientError, InfluxDBServerError, OSError) as e:
        # a connection error's text is very long: just say there was no answer
        reason = "no response" if isinstance(e, RequestException) else e
        print(
            f"  Cannot check the InfluxDB databases at {credentials.host}:{credentials.port} ({reason}). "
            "Is InfluxDB running (systemctl status influxdb)? If you continue, data is "
            "only stored in InfluxDB once it can be reached and the database exists."
        )
        _continue_or_quit(ask)
        return credentials
    if db in existing:
        print(f"  InfluxDB database '{db}' found.")
        return credentials

    if db != default_db:
        choice = _ask(
            f"InfluxDB database '{db}' does not exist. Create it, or use the default "
            f"'{default_db}'? (create/default)",
            "default", ask, _create_or_default,
        )
        if choice == "default":
            credentials = credentials._replace(db=default_db)
            db = default_db
            if db in existing:
                print(f"  Using InfluxDB database '{db}'.")
                return credentials
            # the default does not exist either: offer to create it below
        else:
            return _create_database(client, credentials, default_db, ask)

    if _ask(f"InfluxDB database '{db}' does not exist. Create it? (true/false)", True, ask, _true_or_false):
        return _create_database(client, credentials, default_db, ask)
    print(f"  Not created: nothing will be stored in InfluxDB until database '{db}' exists.")
    return credentials


def _create_database(client, credentials, default_db, ask):
    db = credentials.db
    print(f"  Creating InfluxDB database '{db}'.")
    try:
        client.create_database(db)
    except (RequestException, InfluxDBClientError, InfluxDBServerError, OSError) as e:
        print(f"  Could not create database '{db}' ({e}).")
        if db != default_db:
            print(f"  Using the default database '{default_db}' instead.")
            return credentials._replace(db=default_db)
        return credentials
    if db != default_db:
        print(
            f"  Reminder: Grafana reads from the database set in its InfluxDB data source "
            f"(normally '{default_db}'). To see this session's data in Grafana, change the "
            f"data source's Database to '{db}' (Connections > Data sources > InfluxDB), "
            f"or add a second data source for '{db}'."
        )
        _continue_or_quit(ask)
    return credentials


# The prompted settings, as stored in the .env file of last used settings
LAST_USED_FILE_NAME = ".env"
_LAST_USED_KEYS = {
    "serialPort": "SERIAL_PORT",
    "sessionLogName": "SESSION_NAME",
    "xlsxEnabled": "EXCEL_LOGGING",
    "binEnabled": "BIN_LOGGING",
    "csvEnabled": "CSV_LOGGING",
    "influxEnabled": "INFLUX_LOGGING",
    "influxDb": "INFLUX_DATABASE",
    "influxUsername": "INFLUX_USERNAME",
    "influxPassword": "INFLUX_PASSWORD",
    "gpsSetsLaptopClock": "GPS_SETS_LAPTOP_CLOCK",
    "xbeeLinkCounters": "XBEE_LINK_COUNTERS",
}


def read_last_used(path):
    """The settings in a .env file of last used settings, as {setting: text},
    or None if there is no such file. Lines are KEY=value; blank lines and
    lines starting with # are ignored, as are unknown keys."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        print(f"  Cannot read the last used settings in {path} ({e}): ignoring them")
        return None
    names = {key: name for name, key in _LAST_USED_KEYS.items()}
    found = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        key = key.strip()
        if sep and not key.startswith("#") and key in names and value.strip():
            found[names[key]] = value.strip()
    return found


def write_last_used(path, values):
    """Write {setting: value} to the .env file of last used settings."""
    lines = [
        "# Telemetry receiver: the settings used the last time it was started from",
        "# this folder, offered as 'last used' at its questions. Written by",
        "# Receiver/LiveTelemetry.py. It holds the InfluxDB password: do not commit",
        "# or share it.",
    ]
    lines += [f"{key}={_shown(values[name])}" for name, key in _LAST_USED_KEYS.items() if name in values]
    try:
        Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as e:
        print(f"  Cannot save these settings as the last used ones in {path} ({e})")


def warn_if_chrony_not_set_up(socket_path):
    """Say so if chrony has no socket for GPS time samples (it is not set up
    for them, or not running): the receiver still runs, without setting the
    laptop clock."""
    if not os.path.exists(socket_path):
        print(
            f"  chrony is not ready for GPS time: there is no {socket_path}. The laptop clock will not be set "
            "until it is. Set chrony up with: sudo python3 gpstime/setup_chrony.py (see gpstime/README.md). "
            "Answer false when replaying an old log."
        )


class SessionAnswers(NamedTuple):
    """What prompt_settings needs to hand on to open_serial_port."""

    last_used_file: Path  # where to save the last used settings
    last_used: dict  # the settings to save there, once the serial port opens
    port_default: str  # for asking for the serial port again
    port_last: Optional[str]


def prompt_settings(ask=input, last_used_file=None):
    """Ask for this session's settings, with the values in Receiver/config.yml
    as the defaults (press Enter to keep one), and use the answers for this run
    of the receiver. config.yml itself is not changed. Only these settings are
    asked for; the others are always taken from config.yml. The InfluxDB
    database name and credentials are only asked for if InfluxDB is on, and
    the database is then checked (see check_influx_database).

    The answers are saved in `last_used_file` (.env in the current working
    directory, i.e. the directory the receiver was started from) by
    open_serial_port, once the serial port has opened. If that file exists,
    each question also shows the value used last time, which l selects (d,
    like Enter, selects the default). Returns a SessionAnswers."""
    path = Path.cwd() / LAST_USED_FILE_NAME if last_used_file is None else Path(last_used_file)
    saved = read_last_used(path)

    def last(name, check=None):
        """The last used value of a setting, or None if there is none (or it is
        not a valid answer, e.g. the file was edited by hand)."""
        if saved is None or name not in saved:
            return None
        if check is None:
            return saved[name]
        value, problem = check(saved[name])
        return None if problem else value

    cfg = receiver_config
    influx = cfg.ifCredentials
    print("Receiver settings for this session (press Enter to use the default from Receiver/config.yml)")
    if saved is not None:
        print(f"Last used settings from {path}: type l to use the last used value, d (or Enter) for the default")
    port_default, port_last = cfg.serialPort, last("serialPort")
    cfg.serialPort = ask_serial_port(port_default, ask, port_last)
    cfg.sessionLogName = _ask("Telemetry Session Name (no spaces)", cfg.sessionLogName, ask, _file_name,
                              last("sessionLogName", _file_name))
    cfg.xlsxEnabled = _ask("Excel logging (true/false)", cfg.xlsxEnabled, ask, _true_or_false,
                           last("xlsxEnabled", _true_or_false))
    cfg.binEnabled = _ask("BIN logging (true/false)", cfg.binEnabled, ask, _true_or_false,
                          last("binEnabled", _true_or_false))
    cfg.csvEnabled = _ask("CSV logging (true/false)", cfg.csvEnabled, ask, _true_or_false,
                          last("csvEnabled", _true_or_false))
    enabled = _ask("InfluxDB logging (true/false)", influx.enabled, ask, _true_or_false,
                   last("influxEnabled", _true_or_false))
    if enabled:  # the database and credentials are only needed with InfluxDB on
        influx = influx._replace(
            db=_ask("InfluxDB database name", influx.db, ask, last=last("influxDb")),
            username=_ask("InfluxDB username", influx.username, ask, last=last("influxUsername")),
            password=_ask("InfluxDB password", influx.password, ask, last=last("influxPassword")),
        )
        influx = check_influx_database(influx, cfg.ifCredentials.db, ask)
    cfg.ifCredentials = influx._replace(enabled=enabled)
    cfg.gpsSetsLaptopClock = _ask("Set the laptop clock from GPS time (true/false)", cfg.gpsSetsLaptopClock, ask,
                                  _true_or_false, last("gpsSetsLaptopClock", _true_or_false))
    if cfg.gpsSetsLaptopClock:
        warn_if_chrony_not_set_up(cfg.chronySocket)
    cfg.xbeeLinkCounters = _ask("Reset (at start) and print the laptop XBee's packet counters at close down (true/false)",
                                cfg.xbeeLinkCounters, ask, _true_or_false,
                                last("xbeeLinkCounters", _true_or_false))

    used = dict(saved or {})  # keeps the InfluxDB ones if not asked this time
    used.update(serialPort=cfg.serialPort, sessionLogName=cfg.sessionLogName, xlsxEnabled=cfg.xlsxEnabled,
                binEnabled=cfg.binEnabled, csvEnabled=cfg.csvEnabled, influxEnabled=enabled,
                gpsSetsLaptopClock=cfg.gpsSetsLaptopClock, xbeeLinkCounters=cfg.xbeeLinkCounters)
    if enabled:
        used.update(influxDb=influx.db, influxUsername=influx.username, influxPassword=influx.password)
    return SessionAnswers(path, used, port_default, port_last)


def open_serial_port(answers, ask=input):
    """Open the serial port chosen at the questions. If it cannot be opened,
    say why and ask for the port again, until one opens (Enter tries the
    default again, e.g. after plugging the XBee in). Then save the settings as
    the last used ones: only now, so a port that would not open is not saved.
    Returns the open connection."""
    cfg = receiver_config
    while True:
        connection = try_open_serial_port(cfg.serialPort, cfg.serialBaud)
        if connection is not None:
            break
        no_input = []

        def ask_noting_no_input(prompt):
            try:
                return ask(prompt)
            except EOFError:
                no_input.append(True)
                raise

        cfg.serialPort = ask_serial_port(answers.port_default, ask_noting_no_input, answers.port_last)
        if no_input:  # e.g. started as a service: asking again would loop for ever
            sys.exit("Cannot ask for another serial port: there is no keyboard input")
    if cfg.serialBaud != DEFAULT_BAUD:
        # a wrong rate gives no error, only CRC FAIL frames
        print(
            f"Warning: serialBaud in Receiver/config.yml is {cfg.serialBaud}, not {DEFAULT_BAUD}. "
            "It must match the XBee's baud rate (BD): a wrong rate gives no error, only "
            "CRC FAIL frames. Check the XBee with tools/check_xbee_settings.py."
        )
    print(f"Opened {cfg.serialPort} at {cfg.serialBaud} baud")
    write_last_used(answers.last_used_file, dict(answers.last_used, serialPort=cfg.serialPort))
    return connection


def reset_xbee_counters(connection):
    """When a session starts, set the laptop XBee's counts of good packets (GD)
    and packets with errors (ER) to 0, if xbeeLinkCounters is on in
    config.yml. Takes about 3 s. Returns True if they were reset, False if the
    XBee answered but would not reset them, None if off or no XBee answered."""
    if not receiver_config.xbeeLinkCounters:
        return None
    print("Resetting the laptop XBee's packet counters (about 3 s)")
    try:
        reset = reset_link_counters(connection)
    except (XBeeError, serial.SerialException, OSError) as e:
        print(f"Could not reset the laptop XBee's packet counters: {e}")
        return None
    if not reset:
        print("The laptop XBee would not reset its packet counters (ATGD0, ATER0): "
              "the counts at the end will be since it was powered on")
    return reset


def print_xbee_counters(connection, reset, seconds):
    """When a session ends, print the laptop XBee's packet counts and the
    signal strength of the last packet received, if xbeeLinkCounters is on.
    Takes about 3 s. `reset` is what reset_xbee_counters returned; `seconds`
    the time since then."""
    if not receiver_config.xbeeLinkCounters:
        return
    print("Reading the laptop XBee's packet counters (about 3 s)")
    try:
        counters = read_link_counters(connection)
    except (XBeeError, serial.SerialException, OSError) as e:
        print(f"Could not read the laptop XBee's packet counters: {e}")
        return
    print(describe_link_counters(counters, since_reset=bool(reset), seconds=seconds))


def parse_arguments(argv=None):
    """The receiver's command line options (RunTelem.sh passes them on)."""
    parser = argparse.ArgumentParser(
        prog="Receiver.LiveTelemetry",
        description="Receive, decode and store live telemetry. The settings "
                    "are in Receiver/config.yml.",
    )
    parser.add_argument(
        "-s",
        "--dbc-set",
        help="DBC set to decode with, from dbc_sets in Receiver/config.yml "
             f"(default: {receiver_config.dbc_default_set})",
        choices=list(receiver_config.dbc_sets),
    )
    return parser.parse_args(argv)


def choose_dbc_set(name=None):
    """Use one DBC set for the whole run, and say which.

    Before the questions, so that the warning is seen before the InfluxDB
    database is chosen. Not asked for or saved as a last used setting, so an
    old car's set is never used by accident."""
    receiver_config.use_dbc_set(name)
    logger = logging.getLogger(__name__)
    logger.info("Decoding with DBC set %s", receiver_config.dbc_set)
    if receiver_config.dbc_set != receiver_config.dbc_default_set:
        logger.warning(
            "This is not the default set (%s). Its units and names can "
            "differ: if InfluxDB is on, use a separate database.",
            receiver_config.dbc_default_set,
        )


if __name__ == "__main__":
    choose_dbc_set(parse_arguments().dbc_set)
    # before the Ctrl-C handler is installed, so Ctrl-C at a question still quits
    try:
        serialConnection = open_serial_port(prompt_settings())
    except KeyboardInterrupt:
        sys.exit("\nCancelled: the receiver was not started")

    atexit.register(onProgramExit)
    signal.signal(signal.SIGINT, sigintHandler)

    # after the Ctrl-C handler, so Ctrl-C meanwhile ends the session cleanly
    xbeeCountersReset = reset_xbee_counters(serialConnection)
    xbeeCountersSince = time.monotonic()

    gpsClock = GpsClock(receiver_config.gpsSetsLaptopClock, receiver_config.chronySocket)
    # the weather forecast for the Peri - Weather dashboard, in the InfluxDB database chosen above
    weatherStop = None
    if receiver_config.ifCredentials.enabled and receiver_config.weatherForecast:
        weatherStop = start_weather_forecast(receiver_config.ifCredentials)
    flagsSaved = receiver_config.csvEnabled or receiver_config.xlsxEnabled or receiver_config.ifCredentials.enabled
    screen = open_flag_screen(receiver_config.flagTypes, car_time, store_flag, saving=flagsSaved)
    try:
        assembler = receive(serialConnection, gps_clock=gpsClock, screen=screen)
    finally:
        if screen is not None:
            screen.close()

    if weatherStop is not None:
        weatherStop.set()
    gpsClock.close()
    end_session()
    # after the session's files are closed, so a slow or unplugged XBee cannot hold them up
    print_xbee_counters(serialConnection, xbeeCountersReset, time.monotonic() - xbeeCountersSince)
    serialConnection.close()
    print(
        f"Exiting live telemetry ({assembler.rejoined} frames split by an unescaped 0x7E "
        f"were re-joined; {assembler.split} frames run together after radio losses were split apart)"
    )
