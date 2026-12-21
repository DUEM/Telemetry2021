"""Import SD card log files (.BIN) into InfluxDB.

Give it files, directories, or both. A directory imports every file in it whose
name matches a regular expression, in name order: by default the board's log
file names, YYMMDDNN.BIN (any case). Use -n first to check which files would be
imported.

Writes in batches of 5000 points, so it is much faster than the receiver's
point-by-point writes. Each file is decoded as a session of its own (its own GPS
time and millis), with the DBC set loaded once for all of them. If a file fails
the rest are still imported, and the failed files are listed at the end.

Uses the receiver's InfluxDB settings (ifCredentials in Receiver/config.yml,
database DUSCiESC). Use -d to import into a different database, e.g. to keep an
old session, or another car's DBC set, apart from live data.

Run it as a script, from any directory. Paths are relative to the directory you
run it from.

usage:
    `python3 tools/hex2influx.py [-h] [-i HEXFILE] [-d DATABASE] [-s DBC_SET]
    [-p PATTERN] [-n] [PATH ...]`
examples (from the top of the repository):
    `python3 tools/hex2influx.py 23071805.BIN`
    `python3 tools/hex2influx.py /media/sdcard -n`
    `python3 tools/hex2influx.py /media/sdcard -p "231018[0-9]{2}\\.BIN"`
    `python3 tools/hex2influx.py ~/data/WSC-2023/Day1BINs -d WSC2023 -s shrody-WSC-2023`
"""

import argparse
import copy
import re
import sys
from datetime import datetime
from pathlib import Path
from time import time

import tqdm
from influxdb import InfluxDBClient

# Run as a script (python3 tools/<name>.py), so put the repository root on the
# import path to find the Receiver package. Works from any directory.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from Receiver import receiver_config
from Receiver.telemetry_parser import TelemetryParser
from Receiver.frame_reader import read_frames

# The board names its log files YYMMDDNN.BIN (see Telemetry/README.md)
DEFAULT_PATTERN = r"[0-9]{8}\.BIN"

# Points held in memory before they are written (in batches of BATCH_SIZE), so
# that a large log file does not have to fit in memory all at once
WRITE_EVERY = 50_000
BATCH_SIZE = 5000


def hex2influx(hex_file, telemetry_parser=None, database=None, config=None,
               dbc_set=None) -> int:
    """Import one SD card log file into InfluxDB.

    Args:
        hex_file: log file path
        telemetry_parser: parser to decode with, one is created if not given.
            It keeps the session's time, so use a new one for each file.
        database: database to import into; the receiver's (receiver_config) if not given
        config: settings (receiver_config.load_config) for a created parser
        dbc_set: name of the config's DBC set for a created parser

    Returns:
        the number of points written

    Raises an error if a write fails.
    """
    if telemetry_parser is None:
        telemetry_parser = TelemetryParser(config, dbc_set)
    time_start = time()
    # read at call time, as the receiver does, so tests can patch receiver_config
    credentials = receiver_config.ifCredentials
    influxClient = InfluxDBClient(host=credentials.host,
                                  port=credentials.port,
                                  username=credentials.username,
                                  password=credentials.password,
                                  database=database or credentials.db)
    data = []
    written = 0
    for msg in tqdm.tqdm(read_frames(hex_file), desc=str(hex_file)):
        (
            msg_item,
            msg_source,
            msg_body,
            msg_time,
            msg_crc_status,
        ) = telemetry_parser.translate_msg(msg)
        if msg_source == "ERROR":  # unrecognised ID, DLC mismatch or decode error
            continue
        point = to_point(msg_item, msg_source, msg_body, msg_time, msg_crc_status)
        if point:
            data.append(point)
        if len(data) >= WRITE_EVERY:
            influxClient.write_points(data, time_precision='ms', protocol='line', batch_size=BATCH_SIZE)
            written += len(data)
            data = []
    if data:
        influxClient.write_points(data, time_precision='ms', protocol='line', batch_size=BATCH_SIZE)
        written += len(data)
    print(f"Imported {written} points from {hex_file} in {time() - time_start:.1f} seconds")
    return written


def to_point(msgItem: str, msgSource: str, msgBody: dict, msgTime: datetime,
             msgCRCStatus: bool) -> str:
    """ Convert decoded message to influx line protocol.

    Args:
        msgItem: CAN msg Identifier.
        msgSource: Device Identifier.
        msgBody: key value pair of fields
        msgTime: Time of msg received.
        msgCRCStatus: Passed CRC check

    Returns:
        string for data formatted in influx line protocol ('' for no point)
    """
    if not msgCRCStatus:  # CRC failed, message was corrupted. Do not add to database
        return ''
    if not msgBody:  # e.g. the MPPT poll requests carry no data; influx needs at least one field
        return ''
    point = f'{msgSource}/{msgItem} '
    for key, value in msgBody.items():
        if isinstance(value, str):  # e.g. GPS hemisphere chars, quote for influx
            value = f'"{value}"'
        point += f'{key}={value},'
    point = point[:-1]
    point += f' {int(msgTime.timestamp() * 1e3)}'  # convert from seconds to ms
    return point


def find_bin_files(directory, pattern=DEFAULT_PATTERN) -> list:
    """Files in `directory` whose whole name matches `pattern` (any case), sorted."""
    regex = re.compile(pattern, re.IGNORECASE)
    return sorted(
        f for f in Path(directory).iterdir() if f.is_file() and regex.fullmatch(f.name)
    )


def files_to_import(paths, pattern=DEFAULT_PATTERN) -> list:
    """The files to import, in order: each path that is a file, and the
    matching files (find_bin_files) of each path that is a directory.

    Raises FileNotFoundError for a path that does not exist."""
    files = []
    for path in map(Path, paths):
        if path.is_dir():
            files.extend(find_bin_files(path, pattern))
        elif path.is_file():
            files.append(path)
        else:
            raise FileNotFoundError(f"no such file or directory: {path}")
    return files


def import_files(files, database=None, config=None, dbc_set=None) -> list:
    """Import each file, carrying on after a failure. Returns the files that failed.

    The DBC set is loaded once. Each file is decoded with a fresh copy of the
    parser, so that each is timed as a session of its own (a parser's time
    state is set by the frames it has read)."""
    template = TelemetryParser(config, dbc_set)
    failed = []
    for hex_file in files:
        try:
            hex2influx(str(hex_file), copy.copy(template), database)
        except Exception as error:  # e.g. InfluxDB not running, or an unreadable file
            print(f"Failed to import {hex_file}: {error}")
            failed.append(hex_file)
    return failed


def main(argv=None) -> int:
    config = receiver_config.load_config()
    parser = argparse.ArgumentParser(
        description="Import SD card log files to InfluxDB, using the InfluxDB "
                    "settings in Receiver/config.yml. Give files and/or "
                    "directories: a directory imports its files whose names "
                    "match --pattern, in name order."
    )
    parser.add_argument(
        "paths",
        nargs="*",
        metavar="PATH",
        help="Log file, or directory of log files, to import",
    )
    parser.add_argument(
        "-i",
        "--hexfile",
        action="append",
        default=[],
        help="Log file to import (the same as giving it as a PATH; can be repeated)",
    )
    parser.add_argument(
        "-d",
        "--database",
        action="store",
        type=str,
        help="Database to import into (default: the receiver's, set in Receiver/config.yml)",
        default=None,
    )
    parser.add_argument(
        "-s",
        "--dbc-set",
        help="DBC set to decode with, from dbc_sets in Receiver/config.yml "
             f"(default: {config['dbc_default_set']})",
        choices=list(config["dbc_sets"]),
    )
    parser.add_argument(
        "-p",
        "--pattern",
        default=DEFAULT_PATTERN,
        help="For directories: regular expression the whole file name must match "
             f"(any case). Default: {DEFAULT_PATTERN} (the board's YYMMDDNN.BIN log files)",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="Only list the files that would be imported",
    )
    args = parser.parse_args(argv)

    paths = args.hexfile + args.paths
    if not paths:
        parser.error("give at least one log file or directory")
    try:
        files = files_to_import(paths, args.pattern)
    except FileNotFoundError as error:
        parser.error(str(error))
    if not files:
        print(f"No files to import (directories: names matching {args.pattern})")
        return 1
    if args.dry_run:
        print("\n".join(str(f) for f in files))
        print(f"{len(files)} file{'s' if len(files) != 1 else ''} would be imported")
        return 0

    time_start = time()
    failed = import_files(files, args.database, config, args.dbc_set)
    if len(files) > 1 or failed:
        print(
            f"\n{len(files) - len(failed)} of {len(files)} files imported "
            f"in {time() - time_start:.1f} seconds."
        )
    if failed:
        print("Failed: " + ", ".join(str(f) for f in failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
