"""Receiver settings, read from config.yml in this folder.

Change the settings in config.yml, not here: this module only reads that file
and checks it. Every setting must be present and of the right type, otherwise
importing this module raises ConfigError, naming the file and the setting.

Other modules use the values as `receiver_config.<name>`, read at call time,
so that tests can monkeypatch them (see Tests/test_config_binding.py).
"""

from pathlib import Path
from typing import Dict, List, NamedTuple, Optional

import yaml

CONFIG_FILE = Path(__file__).with_name("config.yml")

# Relative paths in config.yml are relative to the repository root, so the
# receiver can be started from any working directory (e.g. as a service).
_repo_root = Path(__file__).resolve().parent.parent


class ConfigError(Exception):
    """config.yml is missing, cannot be read, or has a bad setting."""


class InfluxCredentials(NamedTuple):
    username: str
    password: str
    db: str
    host: str
    port: int
    enabled: bool


# The type each setting must have. "path" is a folder, relative to the
# repository root unless absolute. "subfolder" is a folder inside
# sessionLogsFolder.
_SETTINGS = {
    "serialPort": str,
    "serialBaud": int,
    "xbeeLinkCounters": bool,
    "sessionLogsFolder": "path",
    "sessionLogName": str,
    "xlsxEnabled": bool,
    "xlsxOutputFolder": "subfolder",
    "xlsxSaveInterval": float,
    "csvEnabled": bool,
    "csvOutputFolder": "subfolder",
    "binEnabled": bool,
    "binOutputFolder": "subfolder",
    "ifCredentials": InfluxCredentials,
    "influxBatchSeconds": float,
    "influxBatchPoints": int,
    "influxTimeout": float,
    "influxRetryAfter": float,
    "bandwidthLogInterval": float,
    "gpsSetsLaptopClock": bool,
    "chronySocket": str,
    "weatherForecast": bool,
    "weatherInterval": float,
    "weatherHours": int,
    "weatherModels": List[str],
    "weatherDefaultLatitude": float,
    "weatherDefaultLongitude": float,
    "weatherGpsMaxAge": float,
    "weatherRainMap": bool,
    "weatherRainMapInterval": float,
    "weatherRainMapSize": int,
    "weatherRainMapSpacing": float,
    "flagTypes": List[str],
    "dbc_folder": "path",
    "dbc_default_set": str,
    "dbc_sets": Dict[str, List[str]],
}

_TYPE_NAMES = {str: "text", int: "a whole number", float: "a number", bool: "true or false"}


def _check(value, expected, where):
    """Return `value` converted to `expected`, or raise ConfigError."""
    if expected == "path":
        return _repo_root / Path(_check(value, str, where)).expanduser()
    if expected == "subfolder":
        folder = Path(_check(value, str, where))
        if folder.is_absolute() or folder.parts[:1] == ("~",):
            raise ConfigError(
                f"{where} must be a folder name inside sessionLogsFolder (e.g. csv), not {value!r}"
            )
        return folder
    if expected is InfluxCredentials:
        if not isinstance(value, dict):
            raise ConfigError(f"{where} must be a group of settings: {', '.join(InfluxCredentials._fields)}")
        _check_names(value, InfluxCredentials._fields, where + ".")
        return InfluxCredentials(
            **{
                name: _check(value[name], InfluxCredentials.__annotations__[name], f"{where}.{name}")
                for name in InfluxCredentials._fields
            }
        )
    if expected == List[str]:
        if not isinstance(value, list) or not value:
            raise ConfigError(f"{where} must be a list of names, one per line starting with '- '")
        return [_check(item, str, f"{where} item {i + 1}") for i, item in enumerate(value)]
    if expected == Dict[str, List[str]]:
        if not isinstance(value, dict):
            raise ConfigError(f"{where} must be named lists of files")
        return {
            _check(name, str, f"{where} name"):
                _check(files, List[str], f"{where}.{name}")
            for name, files in value.items()
        }
    # bool is a kind of int in Python, so check it separately
    ok = (
        isinstance(value, bool)
        if expected is bool
        else not isinstance(value, bool)
        and isinstance(value, (int, float) if expected is float else expected)
    )
    if not ok:
        raise ConfigError(f"{where} must be {_TYPE_NAMES[expected]}, not {value!r}")
    return float(value) if expected is float else value


def _check_names(found, expected, prefix=""):
    missing = [prefix + name for name in expected if name not in found]
    unknown = [prefix + str(name) for name in found if name not in expected]
    if missing or unknown:
        problems = []
        if missing:
            problems.append(f"missing: {', '.join(missing)}")
        if unknown:
            problems.append(f"not a setting (misspelt?): {', '.join(unknown)}")
        raise ConfigError("; ".join(problems))


def load_config(path=CONFIG_FILE) -> dict:
    """Read and check a settings file; return {setting name: value}.

    Raises ConfigError naming the file and the problem.
    """
    try:
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except OSError as e:
        raise ConfigError(f"Cannot read the receiver settings file {path}: {e.strerror}") from e
    except yaml.YAMLError as e:
        raise ConfigError(f"{path} is not valid YAML: {e}") from e
    try:
        if not isinstance(raw, dict):
            raise ConfigError("expected one 'name: value' setting per line")
        if "dbc_files" in raw:  # a config.yml from before dbc_default_set
            raise ConfigError(
                "dbc_files is no longer a setting: list its files as a named "
                "set in dbc_sets, and give that name in dbc_default_set"
            )
        _check_names(raw, _SETTINGS)
        settings = {name: _check(raw[name], kind, name) for name, kind in _SETTINGS.items()}
        for name in ("influxBatchSeconds", "influxBatchPoints", "influxTimeout",
                     "influxRetryAfter", "bandwidthLogInterval", "weatherInterval", "weatherGpsMaxAge"):
            if settings[name] <= 0:
                raise ConfigError(f"{name} must be more than 0, not {raw[name]!r}")
        if not 1 <= settings["weatherHours"] <= 48:
            raise ConfigError(f"weatherHours must be 1 to 48, not {raw['weatherHours']!r}")
        if not (-90 <= settings["weatherDefaultLatitude"] <= 90 and -180 <= settings["weatherDefaultLongitude"] <= 180):
            raise ConfigError("weatherDefaultLatitude must be -90 to 90 and weatherDefaultLongitude -180 to 180")
        if not (3 <= settings["weatherRainMapSize"] <= 15 and settings["weatherRainMapSize"] % 2 == 1):
            raise ConfigError(f"weatherRainMapSize must be an odd number from 3 to 15, not {raw['weatherRainMapSize']!r}")
        if not 1 <= settings["weatherRainMapSpacing"] <= 50:
            raise ConfigError(f"weatherRainMapSpacing must be 1 to 50 km, not {raw['weatherRainMapSpacing']!r}")
        if settings["weatherRainMapInterval"] < 300:
            raise ConfigError(f"weatherRainMapInterval must be at least 300 s, not {raw['weatherRainMapInterval']!r}")
        dbc_set_files(settings)  # the default set must be in dbc_sets
    except ConfigError as e:
        raise ConfigError(f"{path}: {e}") from None
    # the output folders are always inside sessionLogsFolder
    for name, kind in _SETTINGS.items():
        if kind == "subfolder":
            settings[name] = settings["sessionLogsFolder"] / settings[name]
    settings["dbc_sets"] = {
        name: [settings["dbc_folder"] / file for file in files]
        for name, files in settings["dbc_sets"].items()
    }
    return settings


def dbc_set_files(config: dict, name: Optional[str] = None) -> List[Path]:
    """The files of one named DBC set in `config` (from load_config).

    No name gives the default set, dbc_default_set. Raises ConfigError, listing
    the sets there are, if there is no set with that name.
    """
    if name is None:
        name = config["dbc_default_set"]
    if name not in config["dbc_sets"]:
        known = ", ".join(config["dbc_sets"])
        raise ConfigError(f"no DBC set called {name!r}: choose from {known}")
    return config["dbc_sets"][name]


_settings = load_config()

# XBee radio serial port
serialPort: str = _settings["serialPort"]
serialBaud: int = _settings["serialBaud"]
# Reset the laptop XBee's packet counters when a session starts and print them
# when it ends (see Receiver/xbee_at.py)
xbeeLinkCounters: bool = _settings["xbeeLinkCounters"]

# Output files: session-logs/<format>/<sessionLogName>-YYYY-MM-DD-HHMMSS.<ext>
sessionLogsFolder: Path = _settings["sessionLogsFolder"]
sessionLogName: str = _settings["sessionLogName"]
xlsxEnabled: bool = _settings["xlsxEnabled"]
xlsxOutputFolder: Path = _settings["xlsxOutputFolder"]
xlsxSaveInterval: float = _settings["xlsxSaveInterval"]
csvEnabled: bool = _settings["csvEnabled"]
csvOutputFolder: Path = _settings["csvOutputFolder"]
binEnabled: bool = _settings["binEnabled"]
binOutputFolder: Path = _settings["binOutputFolder"]

# InfluxDB output
ifCredentials: InfluxCredentials = _settings["ifCredentials"]
# InfluxDB writing: batches, timeout, and the wait before trying again
influxBatchSeconds: float = _settings["influxBatchSeconds"]
influxBatchPoints: int = _settings["influxBatchPoints"]
influxTimeout: float = _settings["influxTimeout"]
influxRetryAfter: float = _settings["influxRetryAfter"]
# How often the radio bandwidth and CAN bus load are recorded (seconds)
bandwidthLogInterval: float = _settings["bandwidthLogInterval"]

# Setting the laptop clock from the car's GPS time, through chrony (see
# Receiver/gps_clock.py and gpstime/README.md)
gpsSetsLaptopClock: bool = _settings["gpsSetsLaptopClock"]
chronySocket: str = _settings["chronySocket"]

# Weather forecast for the Peri - Weather dashboard (see Receiver/weather_forecast.py)
weatherForecast: bool = _settings["weatherForecast"]
weatherInterval: float = _settings["weatherInterval"]
weatherHours: int = _settings["weatherHours"]
weatherModels: List[str] = _settings["weatherModels"]
weatherDefaultLatitude: float = _settings["weatherDefaultLatitude"]
weatherDefaultLongitude: float = _settings["weatherDefaultLongitude"]
weatherGpsMaxAge: float = _settings["weatherGpsMaxAge"]
weatherRainMap: bool = _settings["weatherRainMap"]
weatherRainMapInterval: float = _settings["weatherRainMapInterval"]
weatherRainMapSize: int = _settings["weatherRainMapSize"]
weatherRainMapSpacing: float = _settings["weatherRainMapSpacing"]

# Types of flag that can be added on the laptop (see Receiver/flag_screen.py)
flagTypes: List[str] = _settings["flagTypes"]

# CAN database files: the named sets, and the name and files (full paths) of
# the set in use for this run
dbc_folder: Path = _settings["dbc_folder"]
dbc_default_set: str = _settings["dbc_default_set"]
dbc_sets: Dict[str, List[Path]] = _settings["dbc_sets"]
dbc_set: str = dbc_default_set
dbc_files: List[Path] = dbc_set_files(_settings)


def use_dbc_set(name: Optional[str] = None) -> None:
    """Decode with one named DBC set for the rest of this run (default:
    dbc_default_set).

    Call it before anything that decodes is created: the parser, the GPS clock
    and the CAN bus load each read dbc_files when they start.
    """
    global dbc_set, dbc_files
    dbc_files = dbc_set_files(_settings, name)
    dbc_set = dbc_default_set if name is None else name
