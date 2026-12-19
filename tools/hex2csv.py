"""CLI Tool to convert offloaded binary files to csv.

This tool is backwards compatible with HexReader and outputs the csv in the
same layout as the Excel output: time, item, source, up to eight pairs of field
name and value, CRC result and the board's millis.

Run it as a script, from any directory. File paths are relative to the
directory you run it from.

usage:
    `python3 tools/hex2csv.py [-h] -i HEXFILE [-o OUTFILE] [-m {a,w}]
    [-s DBC_SET]`
example (from the top of the repository):
    `python3 tools/hex2csv.py -i 23071805.BIN -o 230718.csv -m a`
    `python3 tools/hex2csv.py -i 00000004.BIN -o wsc.csv --dbc-set wsc2023`
"""
import argparse
from time import time

import numpy as np
import tqdm
from tqdm.contrib.logging import logging_redirect_tqdm

import sys
from pathlib import Path

# Run as a script (python3 tools/<name>.py), so put the repository root on the
# import path to find the Receiver package. Works from any directory.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from Receiver.telemetry_parser import TelemetryParser
from Receiver.frame_reader import read_frames

mode = "a"


def hex2csv(hex_file, output_csv="output.csv", csv_write_mode=mode,
            telemetry_parser=None, config=None, dbc_set=None) -> None:
    """Convert hex file to csv

    Decodes with the dbc files listed in receiver_config, unless a config and
    the name of one of its dbc_sets are given. Their paths are
    resolved relative to the repository, so this can be run from anywhere.

    Args:
        hex_file: hex file path
        output_csv: output file path
        csv_write_mode: write mode for the output csv, either "a" for append or
        "w" for overwrite
        telemetry_parser: parser to decode with, one is created if not given
        config: settings (receiver_config.load_config) for a created parser
        dbc_set: name of the config's DBC set for a created parser

    Returns:
            None
    """
    if telemetry_parser is None:
        telemetry_parser = TelemetryParser(config, dbc_set)
    time_start = time()
    msgs = read_frames(hex_file)
    with open(output_csv, csv_write_mode) as file:
        with logging_redirect_tqdm():
            for msg in tqdm.tqdm(msgs):
                msg_item, msg_source, msg_body, msg_time, msg_crc_status = telemetry_parser.translate_msg(msg)
                if msg_crc_status:
                    recievedMillisTime = np.frombuffer(msg[0:4],
                                                       dtype=np.uint32)[0]
                else:
                    recievedMillisTime = -1
                msg_body = [",".join([str(i), str(j)]) for i, j in msg_body.items()]
                msg_body = msg_body + (8 - len(msg_body)) * 2 * [""]
                line = (
                    f'{msg_time.strftime("%d/%m/%Y %T.%f")},{msg_item},'
                    f'{msg_source},{",".join(msg_body)},{msg_crc_status},{recievedMillisTime}\n'
                )
                file.write(line)
    print(f"Converted to csv in: {time() - time_start} seconds")


if __name__ == '__main__':
    from Receiver import receiver_config

    config = receiver_config.load_config()
    parser = argparse.ArgumentParser(description="Convert hex file to csv")
    parser.add_argument(
        "-i",
        "--hexfile",
        action="store",
        type=str,
        help="Hex file to convert",
        required=True,
    )
    parser.add_argument(
        "-o",
        "--outfile",
        action="store",
        type=str,
        help="Out csv file path",
        default="output.csv",
    )
    parser.add_argument(
        "-m",
        "--mode",
        action="store",
        type=str,
        help="File writing mode: append or overwrite",
        default="a",
        choices=["a", "w"],
    )
    parser.add_argument(
        "-s",
        "--dbc-set",
        help="DBC set to decode with, from dbc_sets in Receiver/config.yml "
             "(default: the files in dbc_files)",
        choices=[receiver_config.DEFAULT_DBC_SET, *config["dbc_sets"]],
    )
    args = parser.parse_args()
    # TODO: we can also consider taking a list of bin files?

    hexfile = args.hexfile
    outfile = args.outfile
    mode = args.mode
    hex2csv(hexfile, outfile, mode, config=config, dbc_set=args.dbc_set)
