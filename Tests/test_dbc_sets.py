"""Named DBC sets (dbc_sets in Receiver/config.yml), and the WSC 2023 set."""
import re
import struct
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from crccheck.crc import Crc16Modbus

from Receiver import LiveTelemetry, receiver_config
from Receiver.can_bus_load import CanBusLoad
from Receiver.gps_clock import GpsClock
from Receiver.receiver_config import (
    CONFIG_FILE, ConfigError, dbc_set_files, load_config)
from Receiver.telemetry_parser import TelemetryParser

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG = load_config()
DEFAULT = CONFIG["dbc_default_set"]
WSC_2023 = "DUSC2023-WSC-2023"
# 0x602, the 2023 car's bus measurement: 120.5 V, -3.25 A
BUS_DATA = struct.pack("<ff", 120.5, -3.25)
BUS_VALUES = {"BusVoltage": 120.5, "BusCurrent": -3.25}


def make_frame(can_id, data):
    """A raw frame as the board logs it, without the end marker."""
    body = struct.pack("<I", 1000) + struct.pack(">HB", can_id, len(data))
    body += data
    return body + Crc16Modbus.calc(body).to_bytes(2, "big")


def decode(can_id, layout, *values):
    """Pack `values` and decode them with the WSC 2023 set."""
    frame = make_frame(can_id, struct.pack(layout, *values))
    return TelemetryParser(CONFIG, WSC_2023).translate_msg(frame)[2]


# ---- choosing a set

def test_no_name_gives_the_default_set():
    assert DEFAULT != WSC_2023
    assert dbc_set_files(CONFIG) == CONFIG["dbc_sets"][DEFAULT]
    assert dbc_set_files(CONFIG, DEFAULT) == CONFIG["dbc_sets"][DEFAULT]


def test_only_the_parser_that_asks_for_a_set_uses_it():
    frame = make_frame(0x602, BUS_DATA)

    named = TelemetryParser(CONFIG, WSC_2023).translate_msg(frame)
    assert named[:3] == ("BusMeasurement", "Tritium", BUS_VALUES)
    # the default files have the motor controller at 0x300, not 0x600
    for default in (TelemetryParser(), TelemetryParser(CONFIG)):
        assert default.translate_msg(frame)[0] == "ID UNRECOGNISED"


def test_every_dbc_file_is_in_a_set():
    listed = {f for files in CONFIG["dbc_sets"].values() for f in files}
    assert listed == set((REPO_ROOT / "dbc").rglob("*.dbc"))


def test_the_whole_receiver_uses_the_chosen_set(caplog):
    """The parser, GPS clock and CAN bus load each load the DBC files."""
    frame = make_frame(0x602, BUS_DATA)

    def in_use():
        return (TelemetryParser().translate_msg(frame)[0],
                GpsClock(False, "")._year_min, bool(CanBusLoad()._not_on_bus))

    with caplog.at_level("INFO"):
        LiveTelemetry.choose_dbc_set()
        assert receiver_config.dbc_set == DEFAULT
        assert in_use() == ("ID UNRECOGNISED", 20, True)
        assert "not the default" not in caplog.text

        LiveTelemetry.choose_dbc_set(WSC_2023)
        assert receiver_config.dbc_set == WSC_2023
        assert in_use() == ("BusMeasurement", 0, False)
        assert f"Decoding with DBC set {WSC_2023}" in caplog.text
        assert "use a separate database" in caplog.text


def test_receiver_command_line():
    assert LiveTelemetry.parse_arguments([]).dbc_set is None
    options = LiveTelemetry.parse_arguments(["--dbc-set", WSC_2023])
    assert options.dbc_set == WSC_2023
    with pytest.raises(SystemExit):
        LiveTelemetry.parse_arguments(["--dbc-set", "x"])


def test_unknown_set_is_reported_with_the_sets_there_are():
    message = f"no DBC set called 'x': choose from {DEFAULT}, {WSC_2023}"
    with pytest.raises(ConfigError, match=re.escape(message)):
        TelemetryParser(CONFIG, "x")


def test_set_without_config_is_refused():
    with pytest.raises(ValueError, match="dbc_set needs the config"):
        TelemetryParser(dbc_set=WSC_2023)


@pytest.mark.parametrize("value, message", [
    ("Orion.dbc", "dbc_sets must be named lists of files"),
    ({2023: ["Orion.dbc"]}, "dbc_sets name must be text"),
    ({"old": "Orion.dbc"}, "dbc_sets.old must be a list of names"),
    ({"old": ["Orion.dbc"]}, f"no DBC set called '{DEFAULT}'"),
])
def test_bad_sets_are_reported(tmp_path, value, message):
    settings = yaml.safe_load(CONFIG_FILE.read_text(encoding="utf-8"))
    settings["dbc_sets"] = value
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(settings))
    with pytest.raises(ConfigError, match=re.escape(message)):
        load_config(path)


def test_hex2csv_option(tmp_path):
    capture, out = tmp_path / "capture.BIN", tmp_path / "out.csv"
    capture.write_bytes(make_frame(0x602, BUS_DATA) + b"\x7e")

    def convert(*options):
        tool = REPO_ROOT / "tools" / "hex2csv.py"
        subprocess.run(
            [sys.executable, tool, "-i", capture, "-o", out, "-m", "w",
             *options], check=True, capture_output=True)
        return out.read_text().splitlines()[0].split(",")[1:5]

    assert convert() == ["ID UNRECOGNISED", "ERROR", "ID", "1538"]
    assert convert("--dbc-set", WSC_2023) == [
        "BusMeasurement", "Tritium", "BusVoltage", "120.5"]


def test_hex2influx_uses_the_set(tmp_path, monkeypatch):
    from tools import hex2influx

    written = []

    class Client:
        """Stands in for InfluxDBClient and keeps what is written."""

        def __init__(self, **_):
            pass

        def write_points(self, data, **_):
            written.extend(data)

    credentials = CONFIG["ifCredentials"]
    monkeypatch.setattr(
        "Receiver.receiver_config.ifCredentials", credentials)
    monkeypatch.setattr(hex2influx, "InfluxDBClient", Client)
    capture = tmp_path / "capture.BIN"
    capture.write_bytes(make_frame(0x602, BUS_DATA) + b"\x7e")

    hex2influx.hex2influx(str(capture), config=CONFIG, dbc_set=WSC_2023)

    assert written[0].startswith(
        "Tritium/BusMeasurement BusVoltage=120.5,BusCurrent=-3.25 ")


# ---- the WSC 2023 set

def test_pack_parameters():
    values = decode(0x700, ">hHBHB", -270, 1305, 159, 0x804B, 0xD6)
    assert values == pytest.approx({
        "PackCurrent": -27.0, "PackInstVoltage": 130.5, "PackSoc": 79.5,
        "RelayState": 0x804B, "Checksum": 0xD6})


def test_cell_temperatures_and_checksum():
    values = decode(0x701, ">hhbbbB", 90, 0, 41, -2, 0, 0xB9)
    assert values == {
        "PackDcl": 90, "Unknown": 0, "HighTemperatureSensor": 41,
        "LowTemperatureSensors": -2, "Blank": 0, "Checksum": 0xB9}


def test_cell_voltages_checksum():
    assert decode(0x702, ">7xB", 0x12)["Checksum"] == 0x12


def test_status_flags_are_2_bytes_and_error_counts_1_byte():
    values = decode(0x601, "<HHHBB", 0x0130, 0x0202, 0x0102, 115, 123)
    assert values == {
        "LimitFlags": 0x0130, "ErrorFlags": 0x0202, "ActiveMotor": 0x0102,
        "TransmitErrorCount": 115, "ReceiveErrorCount": 123}


def test_multipliers():
    assert decode(0x501, "<ff", 1000.0, 0.5) == pytest.approx(
        {"DriverSetSpeed": 30.31637, "DriverSetCurrent": 0.5})
    assert decode(0x502, "<ff", 0.0, 0.25) == pytest.approx(
        {"Zero": 0.0, "MaxBusCurrent": 12.5})
    assert decode(0x0F7, "<ff", 10.0, 90.0) == pytest.approx(
        {"GpsSpeed": 5.1444444444, "GpsAngle": 90.0})


@pytest.mark.parametrize("can_id, name", [
    (0x711, "MpptPollJaved"), (0x712, "MpptPollWoof")])
def test_mppt_polls_have_no_data(can_id, name):
    parser = TelemetryParser(CONFIG, WSC_2023)
    result = parser.translate_msg(make_frame(can_id, b""))
    assert result[:3] == (name, "Telemetry", {})
