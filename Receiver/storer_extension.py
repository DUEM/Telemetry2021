import csv
import logging
import os
import time

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Union

from Receiver import receiver_config
from Receiver.frame_reader import END_OF_FRAME_MARKER, UnterminatedPiece

from openpyxl import load_workbook, Workbook
from os.path import exists as fileExists

from influxdb import InfluxDBClient
from influxdb.exceptions import InfluxDBClientError, InfluxDBServerError
from requests.exceptions import RequestException

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


class StorerExtension(ABC):
    """Represents a storage option.

    Each class represents a storage option (e.g. csv, excel, influx, bin...)
    The methods `store_data` and `close` must be implemented. `store_raw`
    can be overridden to receive each frame as received, before decoding.

    Additional methods can be implemented to be called by either `store_data`
    or `close`.

    To add a new storage option, subclass this and then add it to
    `StorerWrapper.init_storer` in `telemetry_storer.py` behind a setting in
    `config.yml` (read by `receiver_config.py`), following how `CSVStorer` is wired up. Storers can
    also be passed directly to `TelemetryStorer` if the wrapper is not used.
    """

    @abstractmethod
    def store_data(
        self,
        msg_item: str,
        msg_source: str,
        msg_body: dict,
        msg_time: datetime,
        msg_crc_status: bool,
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError

    def store_raw(self, frame: bytes) -> None:
        """Called with each frame exactly as received, before it is decoded.

        Does nothing unless overridden: only storers that keep the raw radio
        data (e.g. `BinStorer`) need it.
        """

    def store_receiver_stats(self, fields: dict, when: datetime) -> None:
        """Called with the receiver's own measurements, e.g. the radio
        bandwidth, which are not CAN messages.

        Does nothing unless overridden: only `Influx1Storer` keeps them.
        """


class ExcelStorer(StorerExtension):
    """Storer for an Excel file.

    A new Excel will be created if not already present and a sheet named
    `Translated Messages` will be created.

    Each row will correspond to a single CAN message.

    When appending to an existing file, a gap of three lines will be added
    before the new session.

    Saving rewrites the whole workbook, so the time it takes grows with the
    file. Rows are therefore saved at most every `save_interval` seconds (the
    first row is saved straight away, so the file appears as soon as data
    arrives), and again on `close`.
    """

    def __init__(
        self, xlsx_output_file: Union[str, os.PathLike], save_interval: float = 10.0
    ):
        self.xlsx_output_file = xlsx_output_file
        self.save_interval = save_interval
        # -inf so the first row is saved immediately
        self._last_save: float = float("-inf")
        # skip first row as that is for column labels
        self.xlsx_out_row_pointer: int = 2
        # if '', disable xlsx output
        if self.xlsx_output_file == "":
            logger.error("No excel output path provided.")
            return

        if fileExists(self.xlsx_output_file):
            self.xlsx_out_workbook = load_workbook(
                self.xlsx_output_file, read_only=False
            )
            if "Translated Messages" in self.xlsx_out_workbook.sheetnames:
                self.xlsx_out_worksheet = self.xlsx_out_workbook["Translated Messages"]
                # leave a gap of three empty rows between sessions, to make
                # the reader aware that more than one session continued with
                # the same file: the new session starts 4 rows after the last
                self.xlsx_out_row_pointer = self.xlsx_out_worksheet.max_row + 4
            else:
                self.create_new_sheet()
        else:
            self.xlsx_out_workbook = Workbook()  # Create new workbook
            default_sheet = self.xlsx_out_workbook.active  # empty "Sheet"
            self.create_new_sheet()
            self.xlsx_out_workbook.remove(default_sheet)

    def create_new_sheet(self):
        # Create the new sheet
        self.xlsx_out_worksheet = self.xlsx_out_workbook.create_sheet(
            title="Translated Messages"
        )

        # Add columns labels at the top of the sheet
        for i, label in enumerate(["Date", "Time", "Source", "Item", "Data..."]):
            self.xlsx_out_worksheet.cell(column=i + 1, row=1, value=label)

        # longest record is 19 cells so put CRC in 20th
        self.xlsx_out_worksheet.cell(column=21, row=1, value="CRC check")

        # Add filters to columns (Source and Item)
        self.xlsx_out_worksheet.auto_filter.ref = "A1:T" + str(
            self.xlsx_out_worksheet.max_row
        )

        # Set the pointer to write at the first row under the labels
        self.xlsx_out_row_pointer = 2

    def store_data(
        self,
        msg_item: str,
        msg_source: str,
        msg_body: dict,
        msg_time: datetime,
        msg_crc_status: bool,
    ) -> None:
        xlsx_out_workbook = self.xlsx_out_workbook
        xlsx_out_worksheet = self.xlsx_out_worksheet
        xlsx_out_row_pointer = self.xlsx_out_row_pointer
        xlsx_output_file = self.xlsx_output_file

        msg_time = msg_time.replace(tzinfo=None)
        xlsx_out_worksheet.cell(column=1, row=xlsx_out_row_pointer, value=msg_time)
        xlsx_out_worksheet.cell(column=2, row=xlsx_out_row_pointer, value=msg_time)

        xlsx_out_worksheet.cell(column=3, row=xlsx_out_row_pointer, value=msg_source)
        xlsx_out_worksheet.cell(column=4, row=xlsx_out_row_pointer, value=msg_item)

        column_pointer: int = 5
        for data_label, value in msg_body.items():
            xlsx_out_worksheet.cell(
                column=column_pointer, row=xlsx_out_row_pointer, value=data_label
            )
            xlsx_out_worksheet.cell(
                column=column_pointer + 1, row=xlsx_out_row_pointer, value=value
            )
            column_pointer += 2

        xlsx_out_worksheet.cell(
            column=21, row=xlsx_out_row_pointer, value=msg_crc_status
        )

        self.xlsx_out_row_pointer += 1

        # Save at most every save_interval seconds, not after every row. If the
        # program does not exit cleanly (e.g. the computer is unplugged), rows
        # since the last save are lost from the xlsx (and a save cut short can
        # corrupt it). This is fine as it can be rebuilt from the telemetry hex
        # dump on the SD card.
        now = time.monotonic()
        if now - self._last_save >= self.save_interval:
            xlsx_out_workbook.save(xlsx_output_file)
            self._last_save = now

    def close(self) -> None:
        logger.info("Closing xlsx output file")
        self.xlsx_out_workbook.save(self.xlsx_output_file)
        self.xlsx_out_workbook.close()


class Influx1Storer(StorerExtension):
    """Storer for Influx db 1.x

    Storer for Influx db 1.x utilising the python-influxdb library.
    This storer does not support Influx 2 or 3.

    Points are written in batches, one request each, rather than one request
    per message (about 80 to 120 a second with the whole car on): a batch is
    written when influxBatchSeconds have passed since the last write or
    influxBatchPoints are waiting, whichever comes first, and when the receiver
    stops. The first point is written straight away. So Grafana shows data
    up to about influxBatchSeconds later. A batch is only written when a point
    arrives, but the radio bandwidth is recorded every bandwidthLogInterval
    seconds (5 s in Receiver/config.yml, see LiveTelemetry.receive), so if the
    car stops sending, its last points still reach InfluxDB within about that
    time.

    If InfluxDB cannot be reached (not running, or the network is down), the
    messages are dropped, not stored, and the receiver carries on: the error
    is logged once, writes are not tried again for influxRetryAfter seconds (so a
    connection attempt per message does not slow the receiver down), and a
    message is logged when InfluxDB can be reached again. A batch that cannot
    be written is dropped, not kept for another try, so memory cannot fill up;
    the BIN, CSV and Excel outputs still have the data, and
    tools/hex2influx.py can load it into InfluxDB afterwards.

    Batching is from Ben Jennery's PERI-DEVELOPMENT-BBJ-1126-receiver-buffering
    branch.
    """

    # The timings (influxBatchSeconds, influxBatchPoints, influxTimeout and
    # influxRetryAfter) are settings in Receiver/config.yml, read when the
    # storer is created.

    def __init__(self, if_credentials):
        self.batch_seconds = receiver_config.influxBatchSeconds  # write the waiting points at least this often
        self.batch_points = receiver_config.influxBatchPoints  # or as soon as this many are waiting
        self.timeout = receiver_config.influxTimeout  # seconds to wait for InfluxDB to answer a write
        self.retry_after = receiver_config.influxRetryAfter  # seconds without trying after a connection error
        self._unreachable_until = None  # time.monotonic() before which writes are skipped
        self._unreachable = False
        self._pending = []  # points waiting to be written in the next batch
        self._last_write = None  # time.monotonic() of the last batch written
        # if false, do not initialise or enable influx output
        if if_credentials.enabled:
            self.influx_client = InfluxDBClient(
                host=if_credentials.host,
                port=if_credentials.port,
                username=if_credentials.username,
                password=if_credentials.password,
                database=if_credentials.db,
                timeout=self.timeout,
            )
        else:
            logger.error("Influx credentials not enable.")

    def store_data(
        self,
        msg_item: str,
        msg_source: str,
        msg_body: dict,
        msg_time: datetime,
        msg_crc_status: bool,
    ) -> None:
        if not msg_crc_status:
            # CRC failed, message was corrupted. Do not add to database
            logger.debug(
                "CRC FAILED for %s/%s at %s",
                msg_source,
                msg_item,
                msg_time.strftime("%Y-%m-%d %H:%M:%S"),
            )
            return
        if not msg_body:
            # e.g. the MPPT poll requests, which carry no data: influx
            # rejects a point with no fields
            logger.debug("No fields to store for %s/%s", msg_source, msg_item)
            return

        self._add(
            {
                # "<sender>/<message>" from the DBC files, e.g. Tritium/Velocity:
                # the live calculations and Grafana use these names, and
                # different messages can have fields with the same name
                "measurement": msg_source + "/" + msg_item,
                "time": msg_time.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                # dictionary of all fields and corresponding values in CAN message
                "fields": msg_body,
            }
        )

    def _add(self, point: dict) -> None:
        """Add a point to the next batch, and write the batch if it is due."""
        if self._unreachable_until is not None and time.monotonic() < self._unreachable_until:
            return  # InfluxDB was unreachable a moment ago: drop this point
        self._pending.append(point)
        if (
            len(self._pending) >= self.batch_points
            or self._last_write is None
            or time.monotonic() - self._last_write >= self.batch_seconds
        ):
            self._flush()

    def _flush(self) -> None:
        """Write the waiting points to InfluxDB in one request."""
        if not self._pending:
            return
        body, self._pending = self._pending, []
        self._last_write = time.monotonic()
        measurements = sorted({point["measurement"] for point in body})
        if len(body) == 1:
            name = measurements[0]
        else:
            name = "%i points (%s)" % (len(body), ", ".join(measurements))
        try:
            influx_success = self.influx_client.write_points(
                body, time_precision="ms", protocol="json"
            )
        except RequestException as e:
            # InfluxDB not running, or the network is down. Drop the message
            # rather than letting it stop the receiver, and wait a while
            # before trying again.
            if not self._unreachable:
                logger.error(
                    "InfluxDB cannot be reached (%s): messages are not stored in InfluxDB "
                    "until it can be; trying again every %.0f s", e, self.retry_after,
                )
            self._unreachable = True
            self._unreachable_until = time.monotonic() + self.retry_after
            return
        except InfluxDBClientError as e:
            # e.g. database missing or bad credentials. Log and drop this
            # message rather than letting it stop the receiver.
            logger.error(
                "Influx rejected write for %s: %s", name, e
            )
            return
        except InfluxDBServerError as e:
            # InfluxDB answered with a server error (HTTP 5xx): log and drop
            # this batch rather than letting it stop the receiver
            logger.error("InfluxDB failed to write %s: %s", name, e)
            return
        if self._unreachable:
            logger.info("InfluxDB can be reached again: storing messages")
            self._unreachable = False
            self._unreachable_until = None
        if influx_success is False:
            logger.warning("Error writing to Influx for %s", name)

    # InfluxDB measurement for the receiver's own measurements (not CAN messages)
    RECEIVER_MEASUREMENT = "Receiver/RadioLink"

    def store_receiver_stats(self, fields: dict, when: datetime) -> None:
        """Write the receiver's own measurements, e.g. {"KilobytesPerSecond": 1.24},
        to the Receiver/RadioLink measurement at time `when` (laptop clock, UTC).
        They are batched with the messages, and like them are dropped while
        InfluxDB cannot be reached."""
        self._add(
            {
                "measurement": self.RECEIVER_MEASUREMENT,
                "time": when.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                "fields": fields,
            }
        )

    def close(self) -> None:
        self._flush()  # the points from the last fraction of a second
        logger.info("Closing InfluxDB connection")
        self.influx_client.close()


class CSVStorer(StorerExtension):
    """Storer for CSV file output.

    Writes decoded CAN messages to a CSV file with the following columns:
    - Timestamp: ISO format datetime
    - Source: Message source (e.g., 'Orion', 'Tritium')
    - Item: Message name (e.g., 'PackParameters')
    - Data columns: One value per column (field_name, field_value)
    - CRC: CRC validation status

    A header row with column labels is added when a new file is created.
    """

    def __init__(self, csv_output_file: Union[str, os.PathLike]):
        """Initialize CSV storer.

        Args:
            csv_output_file: Path to the CSV output file. Will be created if
                it does not exist. Existing files will be appended to.

        Raises:
            IOError: If the file cannot be opened for writing.
        """
        self.csv_output_file = csv_output_file
        self.csv_file = None
        self.csv_writer = None

        try:
            # Check if file exists to determine if we need to write headers
            file_exists = os.path.exists(csv_output_file)

            # Open file in append mode
            self.csv_file = open(csv_output_file, mode='a', newline='', encoding='utf-8')
            self.csv_writer = csv.writer(self.csv_file)

            # Write header if file is new
            if not file_exists:
                self._write_header()

        except IOError as e:
            logger.error(f"Failed to open CSV file {csv_output_file}: {e}")
            raise

    def _write_header(self) -> None:
        """Write CSV header row."""
        if self.csv_writer:
            headers = ["Timestamp", "Source", "Item", "Message Body", "CRC"]
            self.csv_writer.writerow(headers)
            self.csv_file.flush()

    def store_data(
        self,
        msg_item: str,
        msg_source: str,
        msg_body: dict,
        msg_time: datetime,
        msg_crc_status: bool,
    ) -> None:
        """Store decoded message data to CSV file.

        Args:
            msg_item: Message name/identifier
            msg_source: Message source (sender)
            msg_body: Dictionary of decoded message fields and values
            msg_time: Timestamp of the message
            msg_crc_status: CRC validation result

        Note:
            Message body fields are written as comma-separated key-value pairs
            in a single column for compact representation.
        """
        if not self.csv_writer:
            logger.warning("CSV file not initialized; skipping store_data")
            return

        try:
            # Format message body as key=value pairs
            msg_body_str = ",".join(
                f"{key}={value}" for key, value in msg_body.items()
            )

            # Write row: timestamp, source, item, body, crc
            row = [
                msg_time.isoformat(),
                msg_source,
                msg_item,
                msg_body_str,
                msg_crc_status,
            ]
            self.csv_writer.writerow(row)
            self.csv_file.flush()

            logger.debug(
                f"Wrote to CSV: {msg_source}/{msg_item} at {msg_time.isoformat()}"
            )
        except Exception as e:
            logger.error(f"Error writing to CSV: {e}")

    def close(self) -> None:
        """Close the CSV file and flush any buffered data."""
        if self.csv_file:
            try:
                self.csv_file.close()
                logger.info(f"Closed CSV output file: {self.csv_output_file}")
            except Exception as e:
                logger.error(f"Error closing CSV file: {e}")
            finally:
                self.csv_file = None
                self.csv_writer = None


class BinStorer(StorerExtension):
    """Storer for the raw radio data, as received (a .BIN file).

    Writes every frame exactly as it arrived from the radio, each followed by
    the end of frame marker 0x7E, so the file has the same format as the SD
    card log on the vehicle (and the LEGACY-ESC-CODE receiver's BIN files). Frames
    that fail their CRC or have an unknown CAN ID are kept too. The file can
    be decoded later with tools/hex2csv.py or tools/hex2influx.py, or replayed
    through a virtual serial port (see the receiver README).

    A frame split by an unescaped 0x7E is written as it arrived, marker
    included, once all its pieces have been received. Frames split apart
    after radio losses are written back without the marker they did not have. Bytes after the last
    0x7E when the receiver stops (an unfinished frame) are not written.
    """

    def __init__(self, bin_output_file: Union[str, os.PathLike]):
        self.bin_output_file = bin_output_file
        # append, like the other storers, so an existing file is never lost
        self.bin_file = open(bin_output_file, mode="ab")

    def store_raw(self, frame: bytes) -> None:
        # bytes split off the front of a longer piece were not followed by a
        # marker when received (see frame_reader.split_run_together)
        marker = b"" if isinstance(frame, UnterminatedPiece) else END_OF_FRAME_MARKER
        self.bin_file.write(bytes(frame) + marker)
        self.bin_file.flush()  # a crash loses at most the frame in progress

    def store_data(
        self,
        msg_item: str,
        msg_source: str,
        msg_body: dict,
        msg_time: datetime,
        msg_crc_status: bool,
    ) -> None:
        pass  # the raw frame was already written by store_raw

    def close(self) -> None:
        logger.info("Closing BIN output file: %s", self.bin_output_file)
        self.bin_file.close()
