from numpy import uint32
from datetime import timezone, datetime
from unittest.mock import MagicMock



def test_store_data_nrt(monkeypatch, tmp_path, run_in_receiver, nrt_bytes):
    # arrange
    from Receiver.telemetry_parser import TelemetryParser
    from Receiver.telemetry_storer import TelemetryStorer

    telemetry_parser = TelemetryParser()
    telemetry_parser.last_gps_time = datetime(
        year=1970, month=1, day=1, hour=3, minute=0, second=0, tzinfo=timezone.utc
    )
    telemetry_parser.time_fetched = uint32(0)  # reference: millis 0 at that time

    mock_store_function = MagicMock()
    mock_store_class = MagicMock()
    mock_store_class.store_data = mock_store_function
    telemetry_storer = TelemetryStorer(telemetry_parser, storage_plugin_list=[mock_store_class])

    storeData = telemetry_storer.store_data

    msgs = nrt_bytes
    # act
    storeData(msgs[26])  # Orion
    mock_store_function.assert_called_with(
        "PackParameters",
        "Orion",
        {
            "PackCurrent": 0,
            "PackInstVoltage": 1179 * 0.1,  # raw x scale in dbc/Orion.dbc
            "PackSoc": 148 * 0.5,
            "RelayState": 75,
            "FanSpeed": 54 - 184,  # byte 7 (54): the Orion checksum in this iESC 2026 recording
        },
        datetime(1970, 1, 1, 3, 22, 23, 552000, tzinfo=timezone.utc),
        True,
    )

    storeData(msgs[1281])  # tritium, while driving
    mock_store_function.assert_called_with(
        "Velocity",
        "Tritium",
        {"MotorVelocity": 153.98561096191406, "VehicleVelocity": 4.498969078063965},
        datetime(1970, 1, 1, 4, 13, 34, 327000, tzinfo=timezone.utc),
        True,
    )

    storeData(msgs[305])  # crc fail: what is left of a frame damaged in the radio link
    mock_store_function.assert_called_with(
        "CRCFail",
        "",
        {"Data": "ef99140000f9053dcb004445"},
        datetime(1970, 1, 1, 3, 0, tzinfo=timezone.utc),
        False,
    )

    storeData(msgs[32])  # status msg
    mock_store_function.assert_called_with(
        "SystemStatusMessages",
        "Telemetry",
        {
            "Power": 1,
            "WritingToSd": 255,
            "GpsTimeObtained": 0,
            "LoadedConfig": 125,
            "Flag": 1,
            "CanOverflows": 0,
            "MaxLoopTime": 0,
            "RadioDrops": 0,
        },
        datetime(1970, 1, 1, 3, 22, 23, 575000, tzinfo=timezone.utc),
        True,
    )

    storeData(msgs[703])  # drv control
    mock_store_function.assert_called_with(
        "Maxbuscurrent",
        "DriverControls",
        {"Zero": 0.0, "MaxBusCurrent": 1.0},
        datetime(1970, 1, 1, 4, 11, 27, 85000, tzinfo=timezone.utc),
        True,
    )

    # assert
    assert mock_store_function.call_count == 5


def test_store_data_mppt(monkeypatch, tmp_path, run_in_receiver, mppt_bytes):
    # arrange
    from Receiver.telemetry_parser import TelemetryParser
    from Receiver.telemetry_storer import TelemetryStorer

    telemetry_parser = TelemetryParser()
    telemetry_parser.last_gps_time = datetime(
        year=1970, month=1, day=1, hour=3, minute=0, second=0, tzinfo=timezone.utc
    )
    telemetry_parser.time_fetched = uint32(0)  # reference: millis 0 at that time

    mock_store_function = MagicMock()
    mock_store_class = MagicMock()
    mock_store_class.store_data = mock_store_function
    telemetry_storer = TelemetryStorer(telemetry_parser, storage_plugin_list=[mock_store_class])

    storeData = telemetry_storer.store_data

    msgs = mppt_bytes

    # act
    storeData(msgs[19])  # Javed
    mock_store_function.assert_called_with(
        "Javed",
        "Mppt",
        {
            "VoltageIn": 508 * 0.15049,  # raw * scale in dbc/MPPT.dbc
            "CurrentIn": 121 * 0.00872,
            "VoltageOut": 612,
            "AmbientTemperature": 20,
            "BatteryVoltageLevelReached": 0,
            "OverTemperature": 0,
            "NoCharge": 0,
            "UnderVoltage": 0,
        },
        datetime(1970, 1, 1, 3, 0, 19, tzinfo=timezone.utc),
        True,
    )

    storeData(msgs[24])  # Woof
    mock_store_function.assert_called_with(
        "Woof",
        "Mppt",
        {
            "VoltageIn": 450 * 0.15049,  # raw * scale in dbc/MPPT.dbc
            "CurrentIn": 121 * 0.00872,
            "VoltageOut": 614,
            "AmbientTemperature": 20,
            "BatteryVoltageLevelReached": 0,
            "OverTemperature": 0,
            "NoCharge": 0,
            "UnderVoltage": 0,
        },
        datetime(1970, 1, 1, 3, 0, 24, tzinfo=timezone.utc),
        True,
    )

    # Woof, split by a 0x7E in its timestamp (d0 7e 01 00) and re-joined by
    # read_frames; before the resync this arrived as two CRC failures
    storeData(msgs[98])
    mock_store_function.assert_called_with(
        "Woof",
        "Mppt",
        {
            "VoltageIn": 468 * 0.15049,
            "CurrentIn": 109 * 0.00872,
            "VoltageOut": 616,
            "AmbientTemperature": 15,
            "BatteryVoltageLevelReached": 0,
            "OverTemperature": 0,
            "NoCharge": 0,
            "UnderVoltage": 0,
        },
        datetime(1970, 1, 1, 3, 1, 38, tzinfo=timezone.utc),
        True,
    )

    # assert
    assert mock_store_function.call_count == 3


def test_store_data_logs_message_at_info(nrt_bytes, caplog):
    # Arrange
    import logging
    from Receiver.telemetry_parser import TelemetryParser
    from Receiver.telemetry_storer import TelemetryStorer

    storer = TelemetryStorer(TelemetryParser())

    # Act
    with caplog.at_level(logging.INFO, logger="Receiver.telemetry_storer"):
        storer.store_data(nrt_bytes[26])

    # Assert
    assert "0x700 Orion/PackParameters" in caplog.text
    assert f"'PackInstVoltage': {1179 * 0.1}" in caplog.text
    assert "CRC OK" in caplog.text


def test_store_data_logs_short_frame_without_can_id(caplog):
    # Arrange
    import logging
    from Receiver.telemetry_parser import TelemetryParser
    from Receiver.telemetry_storer import TelemetryStorer

    storer = TelemetryStorer(TelemetryParser())

    # Act: two end of frame markers back to back give an empty frame
    with caplog.at_level(logging.INFO, logger="Receiver.telemetry_storer"):
        storer.store_data(bytearray())

    # Assert
    assert "ID ? /CRCFail" in caplog.text
    assert "CRC FAIL" in caplog.text
