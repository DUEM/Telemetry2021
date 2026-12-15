import logging
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional

from Receiver.telemetry_parser import TelemetryParser
from Receiver import receiver_config
from Receiver.storer_extension import (
    StorerExtension,
    ExcelStorer,
    Influx1Storer,
    CSVStorer,
    BinStorer,
)

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


class TelemetryStorer:
    """Decodes and store the CAN message."""
    def __init__(
        self, parser: TelemetryParser, storage_plugin_list: List[StorerExtension] = None
    ):
        self.parser = parser
        self.storage_plugin_list = storage_plugin_list or []
        self._last_msg_time = None  # car time of the last good message
        self._last_msg_arrived = None  # time.monotonic() when it arrived

    def store_data(self, msg: bytearray) -> None:
        """Decode and store the message.


        Args:
            msg: The message in byte array

        """
        # raw frame first, so it is kept even if decoding fails
        for storage_plugin in self.storage_plugin_list:
            storage_plugin.store_raw(msg)
        (
            msg_item,
            msg_source,
            msg_body,
            msg_time,
            msg_crc_status,
        ) = self.parser.translate_msg(msg)
        if msg_crc_status:
            self._last_msg_time = msg_time
            self._last_msg_arrived = time.monotonic()
        can_id = self.parser.get_can_id(msg)
        logger.info(
            "%s %s %s/%s %s CRC %s",
            msg_time.strftime("%Y-%m-%d %H:%M:%S.%f"),
            "ID ?" if can_id is None else "0x%03X" % can_id,
            msg_source,
            msg_item,
            msg_body,
            "OK" if msg_crc_status else "FAIL",
        )
        for storage_plugin in self.storage_plugin_list:
            storage_plugin.store_data(
                msg_item, msg_source, msg_body, msg_time, msg_crc_status
            )

    def car_time(self) -> Optional[datetime]:
        """The car's time now: the time of its last message plus the time since
        that arrived, so it keeps going if the radio drops out. None if there
        has been no message yet."""
        if self._last_msg_time is None:
            return None
        return self._last_msg_time + timedelta(seconds=time.monotonic() - self._last_msg_arrived)

    def store_flag(self, flag_type: str, label: str, when: datetime) -> None:
        """Store a flag added on the laptop as Laptop/Flag. It is not a CAN
        message, so it is not in the BIN."""
        logger.info("%s Laptop/Flag %s: %s", when.strftime("%Y-%m-%d %H:%M:%S.%f"), flag_type, label)
        for storage_plugin in self.storage_plugin_list:
            storage_plugin.store_data("Flag", "Laptop", {"Type": flag_type, "Label": label}, when, True)

    def store_receiver_stats(self, fields: dict, when: datetime) -> None:
        """Pass the receiver's own measurements (e.g. the radio bandwidth) to
        each storer; only InfluxDB keeps them."""
        for storage_plugin in self.storage_plugin_list:
            storage_plugin.store_receiver_stats(fields, when)

    def end_session(self):
        for storage_class in self.storage_plugin_list:
            storage_class.close()


def session_log_file(folder, extension: str, started: datetime) -> Path:
    """Path of this session's log file in `folder`, e.g.
    <folder>/telem-received-2026-11-15-143012.csv, creating the folder if needed."""
    os.makedirs(folder, exist_ok=True)
    name = f"{receiver_config.sessionLogName}-{started:%Y-%m-%d-%H%M%S}.{extension}"
    return Path(folder) / name


class StorerWrapper:
    """Wrapper to store data and end session via single methods.

    Wrapper to handle lazy initialisation of the storer to provide backwards
    compatibility to the store_data and end_session functions.

    Attributes:
        telemetry_storer:
    """

    def __init__(self):
        self._is_storer_init = False
        self._telemetry_storer = None

    @property
    def telemetry_storer(self):
        if not self._is_storer_init:
            self.init_storer()
        return self._telemetry_storer

    def init_storer(self):
        # read config at call time so monkeypatching receiver_config takes effect
        storer_extension_list = []
        started = datetime.now()  # local time, shared by all of this session's files
        if receiver_config.xlsxEnabled:
            excel_storer = ExcelStorer(
                session_log_file(receiver_config.xlsxOutputFolder, "xlsx", started),
                save_interval=receiver_config.xlsxSaveInterval,
            )
            storer_extension_list.append(excel_storer)
        if receiver_config.csvEnabled:
            csv_storer = CSVStorer(
                session_log_file(receiver_config.csvOutputFolder, "csv", started)
            )
            storer_extension_list.append(csv_storer)
        if receiver_config.binEnabled:
            bin_storer = BinStorer(
                session_log_file(receiver_config.binOutputFolder, "BIN", started)
            )
            storer_extension_list.append(bin_storer)
        if receiver_config.ifCredentials.enabled:
            influx_storer = Influx1Storer(receiver_config.ifCredentials)
            storer_extension_list.append(influx_storer)
        self._telemetry_storer = TelemetryStorer(
            TelemetryParser(), storage_plugin_list=storer_extension_list
        )
        self._is_storer_init = True

    def store_data(self, *args):
        self.telemetry_storer.store_data(*args)

    def store_receiver_stats(self, fields: dict, when: datetime) -> None:
        # Not stored until the first frame has started the session, so that
        # the output files are still named after the first frame's arrival
        if self._is_storer_init:
            self._telemetry_storer.store_receiver_stats(fields, when)

    def car_time(self) -> Optional[datetime]:
        return self._telemetry_storer.car_time() if self._is_storer_init else None

    def store_flag(self, flag_type: str, label: str, when: datetime) -> None:
        self.telemetry_storer.store_flag(flag_type, label, when)

    def end_session(self):
        self.telemetry_storer.end_session()


storer_wrapper = StorerWrapper()


def store_data(*args):
    storer_wrapper.store_data(*args)


def store_receiver_stats(fields: dict, when: datetime) -> None:
    storer_wrapper.store_receiver_stats(fields, when)


def car_time() -> Optional[datetime]:
    return storer_wrapper.car_time()


def store_flag(flag_type: str, label: str, when: datetime) -> None:
    storer_wrapper.store_flag(flag_type, label, when)


def end_session():
    storer_wrapper.end_session()
