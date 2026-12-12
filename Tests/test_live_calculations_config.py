"""The live calculations use the receiver's InfluxDB settings (Receiver/config.yml)."""
import importlib.util
from pathlib import Path

from Receiver.receiver_config import load_config


def test_live_calculations_read_influx_settings_from_receiver_config():
    path = Path(__file__).resolve().parents[1] / "Receiver" / "live_calculations" / "config.py"
    spec = importlib.util.spec_from_file_location("live_calculations_config", path)
    config = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(config)

    assert tuple(config.influxCredentials()) == tuple(load_config()["ifCredentials"])
