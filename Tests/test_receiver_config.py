"""Receiver settings: Receiver/config.yml, read and checked by receiver_config.py."""

import re
from pathlib import Path

import pytest
import yaml

from Receiver.receiver_config import CONFIG_FILE, ConfigError, load_config

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_config_yml_is_next_to_receiver_config():
    assert CONFIG_FILE == REPO_ROOT / "Receiver" / "config.yml"


def test_shipped_settings():
    """The defaults in Receiver/config.yml, as documented in Receiver/README.md."""
    settings = load_config()

    assert settings["serialPort"] == "/dev/ttyUSB0"
    assert settings["serialBaud"] == 115200
    assert settings["sessionLogName"] == "telem-received"
    # the on/off switches are changed in config.yml as needed: only check their type
    assert all(type(settings[n]) is bool for n in ("xlsxEnabled", "csvEnabled", "binEnabled"))
    assert settings["xlsxSaveInterval"] == 10.0
    assert settings["bandwidthLogInterval"] == 5.0
    assert (settings["influxBatchSeconds"], settings["influxBatchPoints"]) == (0.5, 500)
    assert (settings["influxTimeout"], settings["influxRetryAfter"]) == (2.0, 5.0)
    # relative folders are under the repository root, whatever the working directory
    assert settings["sessionLogsFolder"] == REPO_ROOT / "session-logs"
    assert settings["xlsxOutputFolder"] == REPO_ROOT / "session-logs" / "excel"
    assert settings["csvOutputFolder"] == REPO_ROOT / "session-logs" / "csv"
    assert settings["binOutputFolder"] == REPO_ROOT / "session-logs" / "BIN"
    credentials = settings["ifCredentials"]
    assert (credentials.db, credentials.host, credentials.port) == ("DUSCiESC", "localhost", 8086)
    assert type(credentials.enabled) is bool
    assert settings["dbc_default_set"] == "peri-WSC-2027"
    for name, files in settings["dbc_sets"].items():
        # each set is in the folder of the same name
        folder = REPO_ROOT / "dbc" / name
        extra = ("orion-thermister-expansion.dbc",) if name in ("peri-WSC-2027", "ortus-ESC-2026") else ()
        if name in ("ortus-ESC-2026", "shrody-WSC-2023"):
            extra += ("orion-diagnostics-tool.dbc",)
        if name == "shrody-WSC-2023":
            extra += ("wavesculptor-config-tool.dbc",)
        assert files == [folder / f for f in (
            "wavesculptor_22.dbc", "MPPT.dbc", "telemetry.dbc", "orion.dbc", *extra)]
        assert all(f.is_file() for f in files)


def test_module_values_come_from_config_yml():
    from Receiver import receiver_config

    settings = load_config()
    # the outputs and InfluxDB settings are replaced for every test by conftest
    for name in ("serialPort", "serialBaud", "sessionLogsFolder", "sessionLogName",
                 "xlsxSaveInterval", "bandwidthLogInterval", "influxBatchSeconds",
                 "influxBatchPoints", "influxTimeout", "influxRetryAfter",
                 "dbc_folder",
                 "dbc_default_set", "dbc_sets"):
        assert getattr(receiver_config, name) == settings[name], name


@pytest.fixture
def write_config(tmp_path):
    """Write a copy of the shipped config.yml with `changes` applied; return its path."""

    def write(**changes):
        settings = yaml.safe_load(CONFIG_FILE.read_text())
        for name, value in changes.items():
            if value is ...:
                del settings[name]
            else:
                settings[name] = value
        path = tmp_path / "config.yml"
        path.write_text(yaml.safe_dump(settings))
        return path

    return write


def test_serial_port_can_be_changed(write_config):
    assert load_config(write_config(serialPort="COM8"))["serialPort"] == "COM8"


def test_absolute_session_logs_folder_is_kept(write_config, tmp_path):
    settings = load_config(write_config(sessionLogsFolder=str(tmp_path / "logs")))
    assert settings["sessionLogsFolder"] == tmp_path / "logs"


def test_output_folders_are_always_inside_session_logs_folder(write_config, tmp_path):
    settings = load_config(write_config(sessionLogsFolder=str(tmp_path / "logs"), csvOutputFolder="race/csv"))
    assert settings["xlsxOutputFolder"] == tmp_path / "logs" / "excel"
    assert settings["csvOutputFolder"] == tmp_path / "logs" / "race" / "csv"
    assert settings["binOutputFolder"] == tmp_path / "logs" / "BIN"


def test_whole_number_is_accepted_as_a_number(write_config):
    assert load_config(write_config(xlsxSaveInterval=5))["xlsxSaveInterval"] == 5.0


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"serialPort": ...}, "missing: serialPort"),
        ({"xlsxEnable": True}, "not a setting (misspelt?): xlsxEnable"),
        ({"csvEnabled": "false"}, "csvEnabled must be true or false, not 'false'"),
        ({"serialBaud": "fast"}, "serialBaud must be a whole number, not 'fast'"),
        ({"serialBaud": True}, "serialBaud must be a whole number, not True"),
        ({"xlsxSaveInterval": "10s"}, "xlsxSaveInterval must be a number, not '10s'"),
        ({"bandwidthLogInterval": "5s"}, "bandwidthLogInterval must be a number, not '5s'"),
        ({"bandwidthLogInterval": 0}, "bandwidthLogInterval must be more than 0, not 0"),
        ({"influxBatchPoints": 0}, "influxBatchPoints must be more than 0, not 0"),
        ({"influxBatchPoints": 0.5}, "influxBatchPoints must be a whole number, not 0.5"),
        ({"influxTimeout": -1}, "influxTimeout must be more than 0, not -1"),
        ({"dbc_files": ["orion.dbc"]}, "dbc_files is no longer a setting"),
        ({"dbc_default_set": "x"}, "no DBC set called 'x': choose from"),
        ({"dbc_default_set": ...}, "missing: dbc_default_set"),
        ({"csvOutputFolder": "/tmp/csv"}, "csvOutputFolder must be a folder name inside sessionLogsFolder (e.g. csv), not '/tmp/csv'"),
        ({"binOutputFolder": "~/BIN"}, "binOutputFolder must be a folder name inside sessionLogsFolder (e.g. csv), not '~/BIN'"),
        ({"ifCredentials": {"db": "DUSCiESC"}}, "missing: ifCredentials.username"),
        (
            {"ifCredentials": {"username": "a", "password": "b", "db": "c", "host": "d", "port": "8086", "enabled": True}},
            "ifCredentials.port must be a whole number, not '8086'",
        ),
    ],
)
def test_bad_setting_is_reported_with_its_name(write_config, changes, message):
    path = write_config(**changes)
    with pytest.raises(ConfigError, match=re.escape(f"{path}: {message}")):
        load_config(path)


def test_missing_file_is_reported(tmp_path):
    with pytest.raises(ConfigError, match="Cannot read the receiver settings file .*nothing.yml"):
        load_config(tmp_path / "nothing.yml")


def test_invalid_yaml_is_reported(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("serialPort: [/dev/ttyUSB0\n")
    with pytest.raises(ConfigError, match="is not valid YAML"):
        load_config(path)
