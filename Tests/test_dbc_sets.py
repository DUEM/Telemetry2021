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
WSC_2023 = "shrody-WSC-2023"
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
        # GpsPosition (0x0FB), not on the CAN bus, is only in the default set
        return (TelemetryParser().translate_msg(frame)[0],
                GpsClock(False, "")._year_min, 0x0FB in CanBusLoad()._not_on_bus)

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
    message = f"no DBC set called 'x': choose from {', '.join(CONFIG['dbc_sets'])}"
    with pytest.raises(ConfigError, match=re.escape(message)):
        TelemetryParser(CONFIG, "x")


def test_set_without_config_is_refused():
    with pytest.raises(ValueError, match="dbc_set needs the config"):
        TelemetryParser(dbc_set=WSC_2023)


@pytest.mark.parametrize("value, message", [
    ("orion.dbc", "dbc_sets must be named lists of files"),
    ({2023: ["orion.dbc"]}, "dbc_sets name must be text"),
    ({"old": "orion.dbc"}, "dbc_sets.old must be a list of names"),
    ({"old": ["orion.dbc"]}, f"no DBC set called '{DEFAULT}'"),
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


# ---- the iESC 2026 set (Ortus-T), checked against the iESC 2026 qualifying capture

ESC_2026 = "ortus-ESC-2026"


def decoded_by_message(dbc_set):
    """{message name: [decoded values, ...]} for Tests/data/NRT.BIN."""
    from Receiver.frame_reader import read_frames
    parser = TelemetryParser(CONFIG, dbc_set)
    found = {}
    for frame in read_frames(REPO_ROOT / "Tests" / "data" / "NRT.BIN"):
        name, _, values = parser.translate_msg(frame)[:3]
        found.setdefault(name, []).append(values)
    return found


def test_esc_2026_orion_layout_before_the_december_2026_profiles():
    """0x701 and 0x702 as the Orion BMS sent them at iESC 2026: the default
    set's December 2026 layout reads these as nonsense (e.g. the low cell
    higher than the high cell)."""
    found = decoded_by_message(ESC_2026)

    cells = found["CellVoltages"]
    assert cells and all(3.0 < c["LowCellVoltage"] <= c["HighCellVoltage"] < 4.5 for c in cells)
    temps = found["CellTempsDCL"]
    assert temps and all(0 < t["LowTemperatureSensors"] <= t["HighTemperatureSensor"] < 60 for t in temps)
    default = decoded_by_message(DEFAULT)["CellVoltages"]
    assert any(c["LowCellVoltage"] > c["HighCellVoltage"] for c in default)


def test_esc_2026_status_message_has_spare_bytes_and_no_gps_position():
    found = decoded_by_message(ESC_2026)

    status = found["SystemStatusMessages"]
    assert status and all(s["Spare1"] == s["Spare2"] == s["Spare3"] == 0 for s in status)
    database = TelemetryParser(CONFIG, ESC_2026).decoder.database
    assert "GpsPosition" not in {m.name for m in database.messages}  # from November 2026 firmware
    assert TelemetryParser(CONFIG, ESC_2026).gps_year_min == 20  # year 0 before the GPS has the date


def test_esc_2026_decodes_the_orion_thermistor_expansion_module():
    """The same module (40 thermistors) was on Ortus-T at iESC 2026."""
    found = decoded_by_message(ESC_2026)

    assert "ID UNRECOGNISED" not in found or all(
        v["ID"] not in (0x080, 0xF380, 0xFF80) for v in found["ID UNRECOGNISED"])
    module = found["ThermistorModuleToBms"]
    assert module and all(m["ThermistorsEnabled"] == 40 for m in module)
    assert all(0 < m["LowestTemperature"] <= m["HighestTemperature"] < 60 for m in module)


# Payloads from the iESC 2026 SD card logs: a diagnostic tool polling the Orion BMS
# (requests on 0x7E3 and 0x7DF, answers on 0x7EB), decoded by orion-diagnostics-tool.dbc
ORION_DIAGNOSTICS = [
    (0x7EB, "05 62 f0 0d 04 61 00 00", "OrionDiagResponse", {"SfPid": 0xF00D, "ObdPackVoltage": 112.1}),
    (0x7EB, "05 62 f0 0c ff fe 00 00", "OrionDiagResponse", {"ObdPackCurrent": -0.2}),
    (0x7EB, "10 1b 62 f1 00 92 12 91", "OrionDiagResponse", {"FfLength": 27, "FfPid": 0xF100, "ObdCell1Voltage": 3.7394}),
    (0x7EB, "10 1b 62 f2 00 80 00 80", "OrionDiagResponse", {"ObdCell1Balancing": 1, "ObdCell1Resistance": 0}),
    (0x7EB, "06 4a 02 0a c0 0a a6 00", "OrionDiagResponse",
     {"ObdDtcListCount": 2, "ObdDtc1": 0x0AC0, "ObdDtc2": 0x0AA6}),  # P0AC0 and P0AA6
    (0x7EB, "03 41 01 83 00 00 00 00", "OrionDiagResponse", {"ObdMilOn": 1, "ObdDtcCount": 3}),
    (0x7EB, "21 4f 4e 42 4d 53 30 33", "OrionDiagResponse", {"CfByte1": ord("O"), "CfByte7": ord("3")}),
    (0x7EB, "04 f2 06 00 00 00 00 00", "OrionDiagResponse", {"SfService": 0xF2, "SfByte2": 6}),
    (0x7EB, "10 0e 49 0b 01 4f 52 49", "OrionDiagResponse", {"FfService": 0x49, "FfByte3": 0x0B}),
    (0x7E3, "03 22 f0 0d 00 00 00 00", "OrionDiagRequest", {"ReqService": 0x22, "ReqPid": 0xF00D}),
    (0x7E3, "30 07 00 00 00 00 00 00", "OrionDiagRequest", {"FcBlockSize": 7, "FcSeparationTime": 0}),
    (0x7DF, "02 09 0b 00 00 00 00 00", "ObdBroadcastRequest", {"Service": 9, "Pid": 0x0B}),
]


@pytest.fixture(scope="module")
def esc_2026_parser():
    return TelemetryParser(CONFIG, ESC_2026)


@pytest.mark.parametrize("can_id, data, name, expected", ORION_DIAGNOSTICS)
def test_esc_2026_decodes_the_orion_diagnostic_frames(esc_2026_parser, can_id, data, name, expected):
    result = esc_2026_parser.translate_msg(make_frame(can_id, bytes.fromhex(data)))
    assert result[0] == name
    assert {k: result[2][k] for k in expected} == pytest.approx(expected)
    # hex2csv's rows have room for 8 signals
    assert len(result[2]) <= 8


@pytest.mark.parametrize("dbc_set", [DEFAULT, ESC_2026])
def test_no_message_decodes_to_more_than_8_signals(dbc_set):
    """tools/hex2csv.py pads each row to 8 signals (csv_filter.py needs every
    row the same width), so a message with more signals makes a wider row.
    Multiplexed messages decode only some of their signals: see the Orion
    diagnostic frame tests."""
    database = TelemetryParser(CONFIG, dbc_set).decoder.database
    too_many = {m.name: len(m.signals) for m in database.messages
                if not m.is_multiplexed() and len(m.signals) > 8}
    assert too_many == {}


# The same kind of diagnostic tool polled Shrody's Orion BMS at WSC 2023 (payloads from its SD card logs)
WSC_2023_ORION_DIAGNOSTICS = [
    (0x7EB, "05 62 f0 0d 05 6b 00 00", "OrionDiagResponse", {"SfPid": 0xF00D, "ObdPackVoltage": 138.7}),
    (0x7EB, "10 1b 62 f1 02 9a 59 9a", "OrionDiagResponse", {"FfPid": 0xF102, "ObdCell25Voltage": 3.9513}),
    (0x7EB, "06 4a 02 0a 9c 0a a6 00", "OrionDiagResponse",
     {"ObdDtcListCount": 2, "ObdDtc1": 0x0A9C, "ObdDtc2": 0x0AA6}),  # P0A9C and P0AA6
    (0x7E3, "03 22 f1 00 00 00 00 00", "OrionDiagRequest", {"ReqService": 0x22, "ReqPid": 0xF100}),
]


@pytest.mark.parametrize("can_id, data, name, expected", WSC_2023_ORION_DIAGNOSTICS)
def test_wsc_2023_decodes_the_orion_diagnostic_frames(can_id, data, name, expected):
    result = TelemetryParser(CONFIG, WSC_2023).translate_msg(make_frame(can_id, bytes.fromhex(data)))
    assert result[0] == name
    assert {k: result[2][k] for k in expected} == pytest.approx(expected)


# The WaveSculptor configuration software reading Shrody's motor controller after the WSC 2023 finish
WSC_2023_WAVESCULPTOR_CONFIG = [
    (0x612, "07 00 02 01 8c 00 01 01", "WsConfigCommand",
     {"Command": 7, "TransferObject": 2, "TransferMode": 1, "TransferLength": 140}),
    (0x612, "01 00 8c 00 e8 03 0a 00", "WsConfigCommand", {"Command": 1, "BlockSize": 140, "TimeoutMs": 1000, "Retries": 10}),
    (0x612, "04 00 00 00 00 01 00 00", "WsConfigCommand", {"Command": 4, "BlockAckDone": 0, "BlockAckToggle": 1}),
    (0x614, "00 54 52 49 54 49 55 4d", "WsConfigData", {"Sequence": 0, "DataByte1": ord("T"), "DataByte7": ord("M")}),
    (0x6F0, "00 00 00 00 00 00 01 34", "Unknown6F0", {"Byte6": 1, "Byte7": 0x34}),
]


@pytest.mark.parametrize("can_id, data, name, expected", WSC_2023_WAVESCULPTOR_CONFIG)
def test_wsc_2023_decodes_the_wavesculptor_configuration_frames(can_id, data, name, expected):
    result = TelemetryParser(CONFIG, WSC_2023).translate_msg(make_frame(can_id, bytes.fromhex(data)))
    assert result[0] == name
    assert {k: result[2][k] for k in expected} == expected
