"""Tests for Receiver/weather_forecast.py: no network, no InfluxDB."""

import threading
import urllib.error
import urllib.parse
from types import SimpleNamespace

import pytest

from Receiver import weather_forecast as wf

SETTINGS = SimpleNamespace(
    weatherForecast=True, weatherInterval=60.0, weatherHours=2,
    weatherModels=["ukmo_uk_deterministic_2km", "icon_d2"],
    weatherDefaultLatitude=54.767, weatherDefaultLongitude=-1.5717, weatherGpsMaxAge=900.0,
    weatherRainMap=False, weatherRainMapInterval=1800.0, weatherRainMapSize=3, weatherRainMapSpacing=10.0,
)
RAIN_SETTINGS = SimpleNamespace(**{**vars(SETTINGS), "weatherRainMap": True})
T0 = 1797193800  # a quarter hour


class Result:
    def __init__(self, points):
        self.points = points

    def get_points(self):
        return iter(self.points)


class Client:
    """Stands in for InfluxDBClient."""

    def __init__(self, gps=(), fail=None):
        self.gps = list(gps)
        self.fail = fail
        self.queries, self.written = [], []

    def query(self, q):
        self.queries.append(q)
        if self.fail:
            raise self.fail
        return Result(self.gps)

    def write_points(self, points, time_precision):
        assert time_precision == "s"
        self.written.append(points)


def params(url):
    return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}


def response(models, steps=3, missing=None):
    """An Open-Meteo response for `models`; `missing` = {model: from step} has no values from that step."""
    missing = missing or {}
    block = {"time": [T0 + 900 * i for i in range(steps)]}
    hourly = {"time": [T0 - T0 % 3600 + 3600 * i for i in range(2)]}
    for n, model in enumerate(models):
        suffix = "" if len(models) == 1 else f"_{model}"
        cut = missing.get(model, steps)
        for name in wf.MINUTELY_15:
            block[name + suffix] = [(10.0 * (n + 1) + i if i < cut else None) for i in range(steps)]
        hourly["precipitation_probability" + suffix] = [40 + n, 50 + n]
    return {"latitude": 54.7705, "longitude": -1.5646, "elevation": 65.0, "minutely_15": block, "hourly": hourly}


class Fetcher:
    """Stands in for fetch_json: the model probe answers with `covering` models."""

    def __init__(self, covering=("ukmo_uk_deterministic_2km",), fail=None):
        self.covering = covering
        self.fail = fail
        self.rain_fail = None
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if self.fail:
            raise self.fail
        p = params(url)
        models = p["models"].split(",")
        if p["minutely_15"] == "precipitation":  # the rain map: one reply per grid point
            if self.rain_fail:
                raise self.rain_fail
            lats = p["latitude"].split(",")
            return [{"latitude": float(lat), "minutely_15": {
                "time": [T0, T0 + 900], **{f"precipitation_{m}": [0.5 * n, None if m == models[0] else 2.0]
                                           for m in models}}} for n, lat in enumerate(lats)]
        if p["minutely_15"] == "temperature_2m":  # the model probe
            covered = [m for m in models if m in self.covering]
            block = {"time": [T0]}
            for m in covered:
                block[f"temperature_2m_{m}" if len(models) > 1 else "temperature_2m"] = [5.0]
            return {"minutely_15": block}
        return response(models)


def make(client=None, fetch=None, log=None, settings=SETTINGS, clock=None):
    return wf.WeatherForecast(client or Client(), settings, fetch or Fetcher(),
                              log=(log.append if log is not None else lambda m: None),
                              now=clock or (lambda: T0 + 10))


def test_forecast_url():
    p = params(wf.forecast_url((54.76701, -1.57172), ["a", "b"], 12))
    assert p["latitude"] == "54.7670" and p["longitude"] == "-1.5717"
    assert p["models"] == "a,b"
    assert p["minutely_15"].split(",") == list(wf.MINUTELY_15)
    assert p["forecast_minutely_15"] == "49"  # now + 12 h of 15-minute steps
    assert p["hourly"] == "precipitation_probability" and p["forecast_hours"] == "13"
    assert p["timeformat"] == "unixtime"


def test_merged_takes_each_step_from_the_first_model_with_a_value():
    block = {"time": [1, 2, 3], "x_a": [1, None, None], "x_b": [9, 8, None]}
    assert wf.merged(block, "x", ["a", "b"]) == ([1, 8, None], ["a", "b", None])
    assert wf.merged({"time": [1], "x": [4]}, "x", ["a"]) == ([4], ["a"])  # one model: no suffix


def test_forecast_points():
    models = ["ukmo_uk_deterministic_2km", "best_match"]
    points = wf.forecast_points(response(models, missing={"ukmo_uk_deterministic_2km": 2}), models)
    assert [p["time"] for p in points] == [T0, T0 + 900, T0 + 1800]
    assert all(p["measurement"] == "Weather/Forecast" for p in points)
    first, last = points[0]["fields"], points[2]["fields"]
    assert first["Temperature"] == 10.0 and first["Model"] == "ukmo_uk_deterministic_2km"
    assert last["Temperature"] == 22.0 and last["Model"] == "best_match"  # UKV ran out: best_match fills in
    assert isinstance(first["WeatherCode"], int)
    # hourly precipitation probability copied to the 15-minute points of its hour
    hour = T0 - T0 % 3600
    for p in points:
        assert p["fields"]["PrecipitationProbability"] == (40.0 if p["time"] < hour + 3600 else 50.0)


def test_uses_the_gps_position_when_there_is_one():
    client, fetch = Client(gps=[{"lat": 50.99, "lon": 5.26}]), Fetcher()
    assert make(client, fetch).update() == 3
    assert "Telemetry/GpsPosition" in client.queries[0] and "now() - 900s" in client.queries[0]
    p = params(fetch.urls[-1])
    assert (p["latitude"], p["longitude"]) == ("50.9900", "5.2600")
    assert p["models"] == "ukmo_uk_deterministic_2km,best_match"
    location = client.written[0][-1]
    assert location["measurement"] == "Weather/Location" and location["time"] == T0 + 10
    assert location["fields"]["Source"] == "GPS"
    assert location["fields"]["Model"] == "ukmo_uk_deterministic_2km"
    assert location["fields"]["GridElevation"] == 65.0 and location["fields"]["ForecastPoints"] == 3


@pytest.mark.parametrize("gps", [[], [{"lat": None, "lon": None}], [{"lat": 0.0, "lon": 0.0}], [{"lat": 99.0, "lon": 1.0}]])
def test_default_position_without_a_usable_gps_position(gps):
    client, fetch = Client(gps=gps), Fetcher()
    make(client, fetch).update()
    p = params(fetch.urls[-1])
    assert (p["latitude"], p["longitude"]) == ("54.7670", "-1.5717")
    assert client.written[0][-1]["fields"]["Source"] == "Default"


def test_model_choice_falls_back_and_is_kept_until_the_car_moves():
    log = []
    fetch = Fetcher(covering=("icon_d2",))
    forecast = make(Client(gps=[{"lat": 48.14, "lon": 11.58}]), fetch, log)
    forecast.update()
    assert params(fetch.urls[-1])["models"] == "icon_d2,best_match"
    forecast.update()
    assert len(fetch.urls) == 3  # one probe, two forecasts
    assert log == ["Weather forecast: using model icon_d2 at 48.1400, 11.5800"]
    forecast.client.gps = [{"lat": 49.14, "lon": 11.58}]  # 111 km on: ask again
    fetch.covering = ()
    forecast.update()
    assert params(fetch.urls[-1])["models"] == "best_match"


def test_problems_are_reported_once_and_recovery_is_reported():
    log = []
    fetch = Fetcher(fail=urllib.error.URLError("no internet"))
    forecast = make(Client(), fetch, log)
    assert forecast.update_and_report() is None
    assert forecast.update_and_report() is None
    assert len(log) == 1 and "Open-Meteo" in log[0] and "every 60 s" in log[0]
    fetch.fail = None
    assert forecast.update_and_report() == 3
    assert log[-1] == "Weather forecast: updating again"


def test_influx_problem_is_reported():
    log = []
    forecast = make(Client(fail=ConnectionError("refused")), Fetcher(), log)
    assert forecast.update_and_report() is None
    assert "ConnectionError" in log[0]


def test_run_stops_when_asked():
    stop = threading.Event()
    calls = []
    forecast = make()
    forecast.update_and_report = lambda: (calls.append(1), stop.set())
    forecast.run(stop)
    assert calls == [1]


def test_fetch_json_turns_an_open_meteo_error_into_valueerror(monkeypatch):
    class Reply:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, *a):
            return self.body

    monkeypatch.setattr(wf.urllib.request, "urlopen",
                        lambda req, timeout: Reply(b'{"error": true, "reason": "No data is available"}'))
    with pytest.raises(ValueError, match="No data is available"):
        wf.fetch_json("https://example.invalid/")
    monkeypatch.setattr(wf.urllib.request, "urlopen", lambda req, timeout: Reply(b'{"latitude": 1}'))
    assert wf.fetch_json("https://example.invalid/") == {"latitude": 1}


def test_main_once(monkeypatch, capsys):
    client = Client()
    monkeypatch.setattr(wf, "influx_client", lambda credentials: client)
    monkeypatch.setattr(wf, "fetch_json", Fetcher())
    from Receiver.receiver_config import InfluxCredentials
    monkeypatch.setattr(wf.receiver_config, "ifCredentials",
                        InfluxCredentials("admin", "password", "DUSCiESC", "localhost", 8086, True))
    assert wf.main(["--once", "--database", "other"]) == 0
    assert "points written to other" in capsys.readouterr().out
    assert client.written


def test_start_in_background(monkeypatch):
    started = threading.Event()
    monkeypatch.setattr(wf, "influx_client", lambda credentials: Client())
    monkeypatch.setattr(wf.WeatherForecast, "run", lambda self, stop: started.set())
    stop = wf.start_in_background(SimpleNamespace(), SETTINGS)
    assert started.wait(2)
    stop.set()


@pytest.mark.parametrize("change, message", [
    ({"weatherHours": 0}, "weatherHours must be 1 to 48"),
    ({"weatherDefaultLatitude": 95.0}, "weatherDefaultLatitude must be -90 to 90"),
    ({"weatherInterval": 0.0}, "weatherInterval must be more than 0"),
    ({"weatherModels": "icon_d2"}, "weatherModels must be a list of names"),
])
def test_weather_settings_are_checked(tmp_path, change, message):
    import yaml
    from Receiver import receiver_config

    settings = yaml.safe_load(receiver_config.CONFIG_FILE.read_text())
    settings.update(change)
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(settings))
    with pytest.raises(receiver_config.ConfigError, match=message):
        receiver_config.load_config(path)


def test_weather_dashboard_matches_its_generator_and_the_fields_written():
    import importlib.util
    import json
    import re
    from pathlib import Path

    grafana = Path(__file__).resolve().parent.parent / "Grafana"
    spec = importlib.util.spec_from_file_location("build_weather_dashboard", grafana / "build_weather_dashboard.py")
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    dashboard = build.weather_dashboard()
    assert json.loads((grafana / "Peri - Weather.json").read_text()) == dashboard, \
        "Peri - Weather.json is out of date: run python3 build_weather_dashboard.py . in Grafana/"

    written = {
        "Weather/RainMap": {"Latitude", "Longitude", "RainRate", "Model"},
        "Weather/Forecast": set(wf.MINUTELY_15.values()) | set(wf.HOURLY.values()) | {"Model"},
        "Weather/Location": {"Latitude", "Longitude", "Source", "Model", "ForecastHours", "ForecastPoints",
                             "GridLatitude", "GridLongitude", "GridElevation"},
    }
    queries = [t["query"] for p in dashboard["panels"] for t in p.get("targets", [])]
    assert queries
    for query in queries:
        measurement = re.search(r'FROM "([^"]+)"', query).group(1)
        fields = (set(re.findall(r'\(\s*"([^"]+)"\s*\)', query))            # last("Field")
                  | set(re.findall(r'(?:SELECT|,)\s*"([^"]+)"\s+AS', query)))  # "Field" AS "alias"
        assert fields and fields <= written[measurement], query


# --- the rain map ---

def test_grid_positions():
    cells = wf.grid_positions((54.767, -1.5717), 3, 10.0)
    assert [c for c, _ in cells] == ["r0c0", "r0c1", "r0c2", "r1c0", "r1c1", "r1c2", "r2c0", "r2c1", "r2c2"]
    assert cells[4][1] == pytest.approx((54.767, -1.5717))  # the centre
    north, south = cells[1][1], cells[7][1]
    west, east = cells[3][1], cells[5][1]
    assert north[0] > 54.767 > south[0] and west[1] < -1.5717 < east[1]  # row 0 is the north
    for a, b in ((north, cells[4][1]), (cells[4][1], east)):
        assert wf.distance_km(a, b) == pytest.approx(10.0, rel=0.01)
    # over the date line, longitudes stay within -180 to 180
    assert all(-180 <= lon <= 180 for _, (_, lon) in wf.grid_positions((0.0, 179.99), 5, 20.0))


def test_rain_map_url():
    p = params(wf.rain_map_url([(54.1, -1.2), (54.2, -1.3)], ["a", "b"]))
    assert p["latitude"] == "54.1000,54.2000" and p["longitude"] == "-1.2000,-1.3000"
    assert p["minutely_15"] == "precipitation" and p["models"] == "a,b"
    assert p["forecast_minutely_15"] == str(wf.RAIN_MAP_HOURS * 4 + 1)


def test_rain_map_points():
    models = ["ukmo_uk_deterministic_2km", "best_match"]
    cells = wf.grid_positions((54.767, -1.5717), 3, 10.0)
    data = Fetcher()(wf.rain_map_url([p for _, p in cells], models))
    points = wf.rain_map_points(data, cells, models)
    assert len(points) == 9 * 2
    first = points[0]
    assert first["measurement"] == "Weather/RainMap" and first["tags"] == {"Cell": "r0c0"} and first["time"] == T0
    assert first["fields"]["Latitude"] == round(cells[0][1][0], 4)
    assert points[2]["fields"]["RainRate"] == 0.5 * 4  # mm in 15 minutes -> mm/h
    assert points[3]["fields"] == {**points[3]["fields"], "RainRate": 8.0, "Model": "best_match"}  # UKV gap
    with pytest.raises(ValueError, match="sent 2 rain map points, not 9"):
        wf.rain_map_points([{}, {}], cells, models)
    assert len(wf.rain_map_points(data[0], cells[:1], models)) == 2  # one point: Open-Meteo sends no list


def test_rain_map_is_fetched_every_interval():
    now = [T0 + 10.0]
    client, fetch = Client(), Fetcher()
    forecast = make(client, fetch, settings=RAIN_SETTINGS, clock=lambda: now[0])
    forecast.update()
    rain = [u for u in fetch.urls if params(u)["minutely_15"] == "precipitation"]
    assert len(rain) == 1 and len(params(rain[0])["latitude"].split(",")) == 9
    assert params(rain[0])["models"] == "ukmo_uk_deterministic_2km,best_match"
    assert any(p["measurement"] == "Weather/RainMap" for p in client.written[-1])
    now[0] += 60
    forecast.update()
    assert sum(params(u)["minutely_15"] == "precipitation" for u in fetch.urls) == 1  # not yet due
    now[0] += 1800
    forecast.update()
    assert sum(params(u)["minutely_15"] == "precipitation" for u in fetch.urls) == 2


def test_rain_map_problem_does_not_stop_the_forecast():
    log, now = [], [T0 + 10.0]
    client, fetch = Client(), Fetcher()
    fetch.rain_fail = urllib.error.URLError("refused")
    forecast = make(client, fetch, log, settings=RAIN_SETTINGS, clock=lambda: now[0])
    assert forecast.update_and_report() == 3  # the forecast for the position is still written
    assert forecast.update_and_report() == 3
    assert len(log) == 2 and "no rain map update" in log[-1]  # model choice, then the problem once
    assert forecast.rain_map_due == now[0] + wf.RAIN_MAP_RETRY  # tried again in a few minutes
    fetch.rain_fail = None
    now[0] += wf.RAIN_MAP_RETRY
    forecast.update_and_report()
    assert log[-1] == "Weather forecast: rain map updating again"
    assert forecast.rain_map_due == now[0] + 1800


@pytest.mark.parametrize("change, message", [
    ({"weatherRainMapSize": 8}, "weatherRainMapSize must be an odd number from 3 to 15"),
    ({"weatherRainMapSize": 17}, "weatherRainMapSize must be an odd number from 3 to 15"),
    ({"weatherRainMapSpacing": 0.5}, "weatherRainMapSpacing must be 1 to 50 km"),
    ({"weatherRainMapInterval": 60.0}, "weatherRainMapInterval must be at least 300 s"),
])
def test_rain_map_settings_are_checked(tmp_path, change, message):
    test_weather_settings_are_checked(tmp_path, change, message)
