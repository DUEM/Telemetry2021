from numpy import uint32
from datetime import timezone, datetime
from typing import NamedTuple
from unittest.mock import MagicMock

import pytest
from influxdb import InfluxDBClient


@pytest.fixture(scope="function")
def mock_influxdb_client(monkeypatch):
    mock_client_class = MagicMock(
        spec=InfluxDBClient
    )
    # patch where the name is looked up, not where it is defined
    monkeypatch.setattr(
        "Receiver.storer_extension.InfluxDBClient", mock_client_class
    )
    mock_client_instance = mock_client_class.return_value

    return mock_client_class, mock_client_instance


def test_data_written_to_influx(
    monkeypatch, nrt_bytes,  run_in_receiver, patch_receiver_config, mock_influxdb_client,
):
    # arrange
    class influxCredentials(NamedTuple):
        username: str = "mock"
        password: str = "mockmockmock"
        db: str = "mockDB"
        host: str = "localhost"
        port: int = 8086
        enabled: bool = True

    monkeypatch.setattr("Receiver.receiver_config.ifCredentials", influxCredentials())

    monkeypatch.setattr("Receiver.receiver_config.xlsxEnabled", False)

    from Receiver.telemetry_storer import store_data
    from Receiver.telemetry_parser import TelemetryParser

    telemetry_parser = TelemetryParser()
    telemetry_parser.last_gps_time = datetime(
        year=1970, month=1, day=1, hour=3, minute=0, second=0, tzinfo=timezone.utc
    )
    telemetry_parser.time_fetched = uint32(0)  # reference: millis 0 at that time
    # StorerWrapper builds its own parser; hand it this pre-seeded one
    monkeypatch.setattr(
        "Receiver.telemetry_storer.TelemetryParser", lambda: telemetry_parser
    )

    # Act
    store_data(nrt_bytes[26])

    # Assert
    mock_client_class, mock_client_instance = mock_influxdb_client
    mock_client_class.assert_called_once_with(
        host="localhost",
        port=8086,
        username="mock",
        password="mockmockmock",
        database="mockDB",
        timeout=2.0,
    )

    mock_client_instance.write_points.assert_called_once_with(
        [
            {
                "measurement": "Orion/PackParameters",
                "time": "1970-01-01T03:22:23.552000Z",
                "fields": {
                    "PackCurrent": 0,
                    "PackInstVoltage": 1179 * 0.1,  # raw x scale in dbc/Orion.dbc
                    "PackSoc": 148 * 0.5,
                    "RelayState": 75,
                    "Checksum": 54,
                },
            }
        ],
        time_precision="ms",
        protocol="json",
    )


def test_influx_closed(monkeypatch, nrt_bytes, run_in_receiver, patch_receiver_config, mock_influxdb_client):
    # Arrange
    class influxCredentials(NamedTuple):
        username: str = "mock"
        password: str = "mockmockmock"
        db: str = "mockDB"
        host: str = "localhost"
        port: int = 8086
        enabled: bool = True

    monkeypatch.setattr("Receiver.receiver_config.ifCredentials", influxCredentials())

    monkeypatch.setattr("Receiver.receiver_config.xlsxEnabled", False)

    from Receiver.telemetry_storer import end_session

    # Act

    end_session()

    # Assert
    mock_client_class, mock_client_instance = mock_influxdb_client
    mock_client_class.assert_called_once_with(
        host="localhost",
        port=8086,
        username="mock",
        password="mockmockmock",
        database="mockDB",
        timeout=2.0,
    )
    mock_client_instance.close.assert_called_once_with()


def test_influx_client_error_logged_not_raised(mock_influxdb_client, caplog):
    # Arrange
    from influxdb.exceptions import InfluxDBClientError
    from Receiver.receiver_config import load_config
    from Receiver.storer_extension import Influx1Storer

    _, mock_client_instance = mock_influxdb_client
    mock_client_instance.write_points.side_effect = InfluxDBClientError(
        '{"error":"database not found: \\"mockDB\\""}', 404
    )
    storer = Influx1Storer(load_config()["ifCredentials"]._replace(db="mockDB"))
    msg_time = datetime(1970, 1, 1, tzinfo=timezone.utc)

    # Act
    storer.store_data("PackParameters", "Orion", {"PackSoc": 159}, msg_time, True)

    # Assert
    mock_client_instance.write_points.assert_called_once()
    assert "Influx rejected write for Orion/PackParameters" in caplog.text
    assert "database not found" in caplog.text


def test_message_without_fields_not_written(mock_influxdb_client):
    # e.g. the MPPT poll requests carry no data; influx rejects a point with no fields
    from Receiver.storer_extension import Influx1Storer

    class influxCredentials(NamedTuple):
        username: str = "mock"
        password: str = "mock"
        db: str = "mockDB"
        host: str = "localhost"
        port: int = 8086
        enabled: bool = True

    _, client = mock_influxdb_client
    storer = Influx1Storer(influxCredentials())

    storer.store_data("MpptPollJaved", "Telemetry", {}, datetime(2026, 1, 1, tzinfo=timezone.utc), True)

    client.write_points.assert_not_called()


def test_influx_unreachable_does_not_stop_receiver(mock_influxdb_client, caplog, monkeypatch):
    # InfluxDB not running: the client raises a requests ConnectionError
    import logging
    from requests.exceptions import ConnectionError as RequestsConnectionError
    from Receiver.receiver_config import load_config
    from Receiver import storer_extension
    from Receiver.storer_extension import Influx1Storer

    now = [1000.0]
    monkeypatch.setattr(storer_extension.time, "monotonic", lambda: now[0])
    _, client = mock_influxdb_client
    client.write_points.side_effect = RequestsConnectionError("Connection refused")
    storer = Influx1Storer(load_config()["ifCredentials"]._replace(db="mockDB"))
    msg_time = datetime(2026, 12, 6, tzinfo=timezone.utc)
    caplog.set_level(logging.INFO)

    storer.store_data("PackParameters", "Orion", {"PackSoc": 50}, msg_time, True)  # no exception
    storer.store_data("PackParameters", "Orion", {"PackSoc": 51}, msg_time, True)
    assert client.write_points.call_count == 1  # not tried again straight away
    assert caplog.text.count("InfluxDB cannot be reached") == 1

    now[0] += storer.retry_after + 0.1  # still down: tried again, not logged again
    storer.store_data("PackParameters", "Orion", {"PackSoc": 52}, msg_time, True)
    assert client.write_points.call_count == 2
    assert caplog.text.count("InfluxDB cannot be reached") == 1

    now[0] += storer.retry_after + 0.1  # back up
    client.write_points.side_effect = None
    client.write_points.return_value = True
    storer.store_data("PackParameters", "Orion", {"PackSoc": 53}, msg_time, True)
    assert client.write_points.call_count == 3
    storer.store_data("PackParameters", "Orion", {"PackSoc": 54}, msg_time, True)  # batched
    assert client.write_points.call_count == 3
    storer.close()  # writes the batch
    assert client.write_points.call_count == 4
    assert "InfluxDB can be reached again" in caplog.text


def test_receiver_stats_written_to_influx(mock_influxdb_client):
    """The radio bandwidth goes to the Receiver/RadioLink measurement."""
    from Receiver.storer_extension import Influx1Storer

    class creds(NamedTuple):
        username: str = "mock"
        password: str = "mock"
        db: str = "mockDB"
        host: str = "localhost"
        port: int = 8086
        enabled: bool = True

    _, client = mock_influxdb_client
    storer = Influx1Storer(creds())
    when = datetime(2026, 12, 12, 11, 30, 5, 250000, tzinfo=timezone.utc)

    storer.store_receiver_stats({"KilobytesPerSecond": 1.24}, when)

    client.write_points.assert_called_once_with(
        [{"measurement": "Receiver/RadioLink", "time": "2026-12-12T11:30:05.250000Z",
          "fields": {"KilobytesPerSecond": 1.24}}],
        time_precision="ms", protocol="json",
    )


def test_receiver_stats_ignored_by_file_storers_and_before_first_frame(monkeypatch, tmp_path):
    """Only InfluxDB keeps the receiver's own measurements, and nothing is
    stored before the first frame starts the session (so no files are made)."""
    from Receiver.storer_extension import CSVStorer
    from Receiver.telemetry_storer import StorerWrapper, TelemetryStorer
    from Receiver.telemetry_parser import TelemetryParser

    csv_file = tmp_path / "out.csv"
    storer = TelemetryStorer(TelemetryParser(), [CSVStorer(csv_file)])
    storer.store_receiver_stats({"KilobytesPerSecond": 0.005}, datetime.now(timezone.utc))
    storer.end_session()
    assert csv_file.read_text().splitlines() == ["Timestamp,Source,Item,Message Body,CRC"]

    wrapper = StorerWrapper()
    wrapper.store_receiver_stats({"KilobytesPerSecond": 0.0}, datetime.now(timezone.utc))
    assert not wrapper._is_storer_init


def _batch_storer(mock_influxdb_client, monkeypatch):
    """An Influx1Storer with a mock client and a clock the test moves on."""
    from Receiver import storer_extension
    from Receiver.storer_extension import Influx1Storer

    class creds(NamedTuple):
        username: str = "mock"
        password: str = "mock"
        db: str = "mockDB"
        host: str = "localhost"
        port: int = 8086
        enabled: bool = True

    now = [1000.0]
    monkeypatch.setattr(storer_extension.time, "monotonic", lambda: now[0])
    _, client = mock_influxdb_client
    client.write_points.return_value = True
    return Influx1Storer(creds()), client, now


def _written(client):
    """The SOC values written, one list per write_points call."""
    return [[p["fields"]["PackSoc"] for p in call.args[0]] for call in client.write_points.call_args_list]


def test_influx_points_written_in_batches(mock_influxdb_client, monkeypatch):
    """The first point is written straight away; after that the points are
    written together every influxBatchSeconds, and the rest when it closes."""
    from Receiver.storer_extension import Influx1Storer

    storer, client, now = _batch_storer(mock_influxdb_client, monkeypatch)
    msg_time = datetime(2026, 12, 12, tzinfo=timezone.utc)

    storer.store_data("PackParameters", "Orion", {"PackSoc": 1}, msg_time, True)
    for soc in (2, 3, 4):
        now[0] += 0.1
        storer.store_data("PackParameters", "Orion", {"PackSoc": soc}, msg_time, True)
    assert _written(client) == [[1]]

    now[0] += storer.batch_seconds
    storer.store_data("PackParameters", "Orion", {"PackSoc": 5}, msg_time, True)
    assert _written(client) == [[1], [2, 3, 4, 5]]

    now[0] += 0.1
    storer.store_data("PackParameters", "Orion", {"PackSoc": 6}, msg_time, True)
    storer.close()
    assert _written(client) == [[1], [2, 3, 4, 5], [6]]
    client.close.assert_called_once_with()


def test_influx_batch_written_when_full(mock_influxdb_client, monkeypatch):
    """A batch is written as soon as influxBatchPoints are waiting, even within influxBatchSeconds."""
    from Receiver.storer_extension import Influx1Storer

    storer, client, now = _batch_storer(mock_influxdb_client, monkeypatch)
    msg_time = datetime(2026, 12, 12, tzinfo=timezone.utc)

    for soc in range(1 + storer.batch_points):  # the clock does not move
        storer.store_data("PackParameters", "Orion", {"PackSoc": soc}, msg_time, True)

    assert [len(batch) for batch in _written(client)] == [1, storer.batch_points]


def test_influx_server_error_logged_not_raised(mock_influxdb_client, monkeypatch, caplog):
    """An InfluxDB server error (HTTP 5xx) drops that batch but does not stop the receiver."""
    from influxdb.exceptions import InfluxDBServerError

    storer, client, now = _batch_storer(mock_influxdb_client, monkeypatch)
    client.write_points.side_effect = InfluxDBServerError("internal error")
    msg_time = datetime(2026, 12, 12, tzinfo=timezone.utc)

    storer.store_data("PackParameters", "Orion", {"PackSoc": 1}, msg_time, True)  # no exception

    assert "InfluxDB failed to write Orion/PackParameters" in caplog.text


def test_influx_timings_come_from_receiver_config(mock_influxdb_client, monkeypatch):
    """influxBatchPoints, influxBatchSeconds, influxTimeout and influxRetryAfter
    are read from Receiver/config.yml when the storer is created."""
    from Receiver import receiver_config

    monkeypatch.setattr(receiver_config, "influxBatchPoints", 3)
    monkeypatch.setattr(receiver_config, "influxBatchSeconds", 60.0)
    monkeypatch.setattr(receiver_config, "influxTimeout", 7.5)
    monkeypatch.setattr(receiver_config, "influxRetryAfter", 30.0)
    storer, client, now = _batch_storer(mock_influxdb_client, monkeypatch)
    msg_time = datetime(2026, 12, 12, tzinfo=timezone.utc)

    for soc in range(7):  # the clock does not move
        storer.store_data("PackParameters", "Orion", {"PackSoc": soc}, msg_time, True)

    assert _written(client) == [[0], [1, 2, 3], [4, 5, 6]]
    assert storer.retry_after == 30.0
    mock_client_class, _ = mock_influxdb_client
    assert mock_client_class.call_args.kwargs["timeout"] == 7.5
