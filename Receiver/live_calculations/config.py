import sys
from pathlib import Path
from typing import NamedTuple

# The InfluxDB settings are read from the receiver's settings file,
# Receiver/config.yml (ifCredentials), so the live calculations always use the
# same database as the receiver. The scripts are run from this folder, so the
# repository root is added to the path to find the Receiver package.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from Receiver.receiver_config import load_config  # noqa: E402

_receiver_influx = load_config()["ifCredentials"]


# used by all live_calculation scripts: influxCredentials() is the receiver's
# InfluxDB settings
class influxCredentials(NamedTuple):
    username: str = _receiver_influx.username
    password: str = _receiver_influx.password
    db: str = _receiver_influx.db
    host: str = _receiver_influx.host
    port: int = _receiver_influx.port
    enabled: bool = _receiver_influx.enabled


ifCredentials = influxCredentials()

# road_lookup.py
ROAD_FILE_PATH = "Road-Top-Gear-Foo-V1.dat"  # another road file: "RoadFile-LatLon-2021.dat"

# live_power.py
TDELTA = "180d"  # how far back do we retrieve data (e.g. "2h", "180d")
NPOINTS = 100000  # how many data points we limit to
VEHICLE_MASS = 250
G = 9.81
MOTOR_EFF = 0.95
CRR = 0.004
CDA = 0.1
RHO = 1.225
