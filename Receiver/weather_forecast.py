"""Weather forecast for the car's position, for the "Peri - Weather" Grafana dashboard.

Every weatherInterval seconds (Receiver/config.yml) this:

1. reads the car's latest GPS position from InfluxDB (Telemetry/GpsPosition),
   or, if there is none from the last weatherGpsMaxAge seconds, uses the
   default position (the Department of Engineering, Durham University);
2. fetches the forecast for that position from Open-Meteo (open-meteo.com, an
   open-source weather API: no key needed), in 15-minute steps for the next
   weatherHours hours, from the first model in weatherModels that covers the
   position (e.g. the Met Office UKV model, 2 km, over the UK and Ireland;
   ICON-D2, 2.2 km, over Central Europe; AROME HD, 1.3 km, over France), with
   Open-Meteo's best_match filling any gaps;
3. writes it to InfluxDB: measurement "Weather/Forecast", one point per 15
   minutes, timestamped with the time it is a forecast for. A newer forecast
   for the same time overwrites the older one. Measurement "Weather/Location"
   records, at the time of each update, where the forecast is for.

Every weatherRainMapInterval seconds (30 minutes by default) it also fetches
the rain forecast for the next RAIN_MAP_HOURS hours on a grid of
weatherRainMapSize x weatherRainMapSize points, weatherRainMapSpacing km
apart, centred on the same position: measurement "Weather/RainMap", one point
per grid point (tag Cell) per 15 minutes, with the rain rate in mm/h, for the
dashboard's rain maps (now, +30 min, +1 h, +2 h). Open-Meteo counts each grid
point as a request: 81 points every 30 minutes is about 3,900 a day.

The receiver runs this in the background while InfluxDB is on and
weatherForecast is true. To run it on its own (e.g. while the receiver is not
running), from the repository root:

    python3 -m Receiver.weather_forecast            # every weatherInterval s, until Ctrl-C
    python3 -m Receiver.weather_forecast --once     # one update
"""

import argparse
import json
import logging
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from influxdb import InfluxDBClient
from influxdb.exceptions import InfluxDBClientError, InfluxDBServerError
from requests.exceptions import RequestException

from Receiver import receiver_config

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
FALLBACK_MODEL = "best_match"
FORECAST = "Weather/Forecast"
LOCATION = "Weather/Location"
GPS = "Telemetry/GpsPosition"
RAIN_MAP = "Weather/RainMap"
RAIN_MAP_HOURS = 3        # how far ahead the rain map is fetched
RAIN_MAP_RETRY = 300.0    # seconds before trying the rain map again after a problem
KM_PER_DEGREE = 111.195   # of latitude

# Open-Meteo 15-minute variable: InfluxDB field (units: Open-Meteo's defaults)
MINUTELY_15 = {
    "temperature_2m": "Temperature",                # degC, 2 m above ground
    "relative_humidity_2m": "RelativeHumidity",     # %
    "precipitation": "Precipitation",               # mm in the 15 minutes before
    "weather_code": "WeatherCode",                  # WMO weather code
    "cloud_cover": "CloudCover",                    # %
    "shortwave_radiation": "SolarIrradiance",       # W/m2, global horizontal, mean of the 15 minutes before
    "direct_radiation": "DirectIrradiance",         # W/m2
    "diffuse_radiation": "DiffuseIrradiance",       # W/m2
    "wind_speed_10m": "WindSpeed",                  # km/h, 10 m above ground
    "wind_direction_10m": "WindDirection",          # degrees the wind comes from
    "wind_gusts_10m": "WindGusts",                  # km/h
}
# hourly only: copied to each 15-minute point in that hour
HOURLY = {"precipitation_probability": "PrecipitationProbability"}  # %

# what can go wrong in an update: no internet, Open-Meteo refusing, an unexpected reply, InfluxDB
PROBLEMS = (OSError, ValueError, KeyError, TypeError, AttributeError, RequestException,
            InfluxDBClientError, InfluxDBServerError)

# a new model is chosen when the car has moved this far
MODEL_RECHOOSE_KM = 20.0


def distance_km(a, b):
    """Great-circle distance between two (latitude, longitude) points, in km."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def grid_positions(centre, size, spacing_km):
    """size x size (latitude, longitude) points spacing_km apart, centred on `centre`, row by row from the
    north-west; and each one's cell name (r<row>c<column>)."""
    lat0, lon0 = centre
    lat_step = spacing_km / KM_PER_DEGREE
    lon_step = spacing_km / (KM_PER_DEGREE * max(math.cos(math.radians(lat0)), 0.01))
    half = (size - 1) / 2
    cells = []
    for row in range(size):
        for col in range(size):
            lat = min(max(lat0 + (half - row) * lat_step, -89.9), 89.9)
            lon = (lon0 + (col - half) * lon_step + 180) % 360 - 180
            cells.append((f"r{row}c{col}", (lat, lon)))
    return cells


def rain_map_url(positions, models, hours=RAIN_MAP_HOURS, base=OPEN_METEO_URL):
    """The Open-Meteo URL for the 15-minute precipitation at each of `positions`."""
    params = {
        "latitude": ",".join(f"{lat:.4f}" for lat, _ in positions),
        "longitude": ",".join(f"{lon:.4f}" for _, lon in positions),
        "minutely_15": "precipitation",
        "forecast_minutely_15": str(hours * 4 + 1),
        "models": ",".join(models),
        "timeformat": "unixtime",
        "timezone": "GMT",
    }
    return f"{base}?{urllib.parse.urlencode(params, safe=',')}"


def rain_map_points(data, cells, models):
    """InfluxDB points ("Weather/RainMap") from an Open-Meteo response for the grid `cells`."""
    replies = data if isinstance(data, list) else [data]
    if len(replies) != len(cells):
        raise ValueError(f"Open-Meteo sent {len(replies)} rain map points, not {len(cells)}")
    points = []
    for (cell, (lat, lon)), reply in zip(cells, replies):
        block = reply.get("minutely_15") or {}
        values, used = merged(block, "precipitation", models)
        for t, value, model in zip(block.get("time") or [], values, used):
            if value is not None:
                points.append({"measurement": RAIN_MAP, "time": int(t), "tags": {"Cell": cell},
                               "fields": {"Latitude": round(lat, 4), "Longitude": round(lon, 4),
                                          "RainRate": float(value) * 4, "Model": model}})  # mm in 15 min -> mm/h
    return points


def fetch_json(url, timeout=20.0):
    """GET `url` and return the JSON it sends. Raises OSError (including URLError) or ValueError."""
    request = urllib.request.Request(url, headers={"User-Agent": "telemetry-weather-forecast"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.load(response)
    except urllib.error.HTTPError as e:  # Open-Meteo explains a refused request in JSON
        try:
            reason = json.load(e).get("reason")
        except (ValueError, AttributeError, OSError):
            reason = None
        raise ValueError(f"Open-Meteo refused the request ({e.code}): {reason or e.reason}") from None
    if isinstance(data, dict) and data.get("error"):
        raise ValueError(f"Open-Meteo: {data.get('reason')}")
    return data


def forecast_url(position, models, hours, minutely=MINUTELY_15, hourly=HOURLY, base=OPEN_METEO_URL):
    """The Open-Meteo URL for `hours` hours of forecast at `position` from `models`."""
    params = {
        "latitude": f"{position[0]:.4f}",
        "longitude": f"{position[1]:.4f}",
        "minutely_15": ",".join(minutely),
        "forecast_minutely_15": str(hours * 4 + 1),
        "models": ",".join(models),
        "timeformat": "unixtime",
        "timezone": "GMT",
    }
    if hourly:
        params["hourly"] = ",".join(hourly)
        params["forecast_hours"] = str(hours + 1)
    return f"{base}?{urllib.parse.urlencode(params, safe=',')}"


def series(block, name, models):
    """Each model's values of `name` in an Open-Meteo block ([] where missing).

    With one model, Open-Meteo names the variable as asked; with several, it
    adds _<model> to each name."""
    if len(models) == 1:
        return [block.get(name) or []]
    return [block.get(f"{name}_{model}") or [] for model in models]


def merged(block, name, models):
    """`name` at each time in `block`, from the first model in `models` that has
    a value there; and that model (None where none has)."""
    all_values = series(block, name, models)
    values, used = [], []
    for i in range(len(block.get("time", []))):
        for model, model_values in zip(models, all_values):
            if i < len(model_values) and model_values[i] is not None:
                values.append(model_values[i])
                used.append(model)
                break
        else:
            values.append(None)
            used.append(None)
    return values, used


def forecast_points(data, models):
    """InfluxDB points ("Weather/Forecast") from an Open-Meteo response."""
    block = data.get("minutely_15") or {}
    times = block.get("time") or []
    fields = [{} for _ in times]
    model_of = [None] * len(times)
    for name, field in MINUTELY_15.items():
        values, used = merged(block, name, models)
        for i, value in enumerate(values):
            if value is not None:
                fields[i][field] = int(value) if field == "WeatherCode" else float(value)
                if name == "temperature_2m":
                    model_of[i] = used[i]
    hourly = data.get("hourly") or {}
    hour_times = hourly.get("time") or []
    for name, field in HOURLY.items():
        values, _ = merged(hourly, name, models)
        by_hour = {t: v for t, v in zip(hour_times, values) if v is not None}
        for i, t in enumerate(times):
            value = by_hour.get(t - t % 3600)
            if value is not None:
                fields[i][field] = float(value)
    points = []
    for t, point_fields, model in zip(times, fields, model_of):
        if point_fields:
            if model:
                point_fields["Model"] = model
            points.append({"measurement": FORECAST, "time": int(t), "fields": point_fields})
    return points


class WeatherForecast:
    """Fetches the forecast for the car's position and writes it to InfluxDB.

    `client` is an InfluxDBClient for the database the receiver writes to;
    `settings` has the weather* settings of Receiver/config.yml; `fetch(url)`
    returns the JSON at `url`; `log` prints a message."""

    def __init__(self, client, settings=receiver_config, fetch=None, log=print, now=time.time):
        self.client = client
        self.settings = settings
        self.fetch = fetch or fetch_json
        self.log = log
        self.now = now
        self.model = None           # the high-resolution model chosen for model_position
        self.model_position = None
        self.last_problem = None    # so a problem that continues is only reported once
        self.rain_map_due = 0.0     # time.time() when the rain map is next fetched
        self.rain_map_problem = None

    def default_position(self):
        return self.settings.weatherDefaultLatitude, self.settings.weatherDefaultLongitude

    def gps_position(self):
        """The car's latest GPS position from InfluxDB, if from the last weatherGpsMaxAge seconds."""
        result = self.client.query(
            f'SELECT last("GpsLatitudeDeg") AS "lat", last("GpsLongitudeDeg") AS "lon" FROM "{GPS}" '
            f"WHERE time > now() - {int(self.settings.weatherGpsMaxAge)}s"
        )
        for point in result.get_points():
            lat, lon = point.get("lat"), point.get("lon")
            if (lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180
                    and (lat, lon) != (0, 0)):
                return float(lat), float(lon)
        return None

    def choose_model(self, position):
        """The first model in weatherModels with a forecast at `position` (it is
        only asked again once the car has moved MODEL_RECHOOSE_KM)."""
        if self.model and distance_km(position, self.model_position) < MODEL_RECHOOSE_KM:
            return self.model
        models = [m for m in self.settings.weatherModels if m != FALLBACK_MODEL]
        chosen = FALLBACK_MODEL
        if models:
            # one variable from every model: a cheap request
            data = self.fetch(forecast_url(position, models, 1, minutely={"temperature_2m": None}, hourly={}))
            block = data.get("minutely_15") or {}
            for model, values in zip(models, series(block, "temperature_2m", models)):
                if values and values[0] is not None:
                    chosen = model
                    break
        if chosen != self.model:
            self.log(f"Weather forecast: using model {chosen} at {position[0]:.4f}, {position[1]:.4f}")
        self.model, self.model_position = chosen, position
        return chosen

    def update(self):
        """One update: position, forecast, InfluxDB. Returns the number of forecast points written."""
        position = self.gps_position()
        source = "GPS"
        if position is None:
            position, source = self.default_position(), "Default"
        model = self.choose_model(position)
        models = [model] if model == FALLBACK_MODEL else [model, FALLBACK_MODEL]
        hours = self.settings.weatherHours
        data = self.fetch(forecast_url(position, models, hours))
        points = forecast_points(data, models)
        location = {
            "Latitude": position[0], "Longitude": position[1], "Source": source, "Model": model,
            "ForecastHours": hours, "ForecastPoints": len(points),
        }
        for key, field in (("latitude", "GridLatitude"), ("longitude", "GridLongitude"), ("elevation", "GridElevation")):
            if isinstance(data.get(key), (int, float)):
                location[field] = float(data[key])
        points.append({"measurement": LOCATION, "time": int(self.now()), "fields": location})
        self.client.write_points(points, time_precision="s")
        if getattr(self.settings, "weatherRainMap", False) and self.now() >= self.rain_map_due:
            self.update_rain_map_and_report(position, models)
        return len(points) - 1

    def update_rain_map_and_report(self, centre, models):
        """update_rain_map(), reporting a problem the first time it happens and when it clears (the forecast
        for the position is not affected)."""
        try:
            count = self.update_rain_map(centre, models)
        except PROBLEMS as e:
            problem = f"{type(e).__name__}: {e}"
            if problem != self.rain_map_problem:
                self.log(f"Weather forecast: no rain map update ({problem}). Trying again every "
                         f"{RAIN_MAP_RETRY:g} s.")
                self.rain_map_problem = problem
            return None
        if self.rain_map_problem:
            self.log("Weather forecast: rain map updating again")
            self.rain_map_problem = None
        return count

    def update_rain_map(self, centre, models):
        """Fetch the rain forecast on the grid around `centre` and write it. Returns the number of points."""
        self.rain_map_due = self.now() + RAIN_MAP_RETRY  # if this fails, try again in a few minutes
        cells = grid_positions(centre, self.settings.weatherRainMapSize, self.settings.weatherRainMapSpacing)
        data = self.fetch(rain_map_url([position for _, position in cells], models))
        points = rain_map_points(data, cells, models)
        self.client.write_points(points, time_precision="s")
        self.rain_map_due = self.now() + self.settings.weatherRainMapInterval
        return len(points)

    def update_and_report(self):
        """update(), reporting a problem the first time it happens and when it clears."""
        try:
            count = self.update()
        except PROBLEMS as e:
            problem = f"{type(e).__name__}: {e}"
            if problem != self.last_problem:
                where = "Open-Meteo" if isinstance(e, (urllib.error.URLError, ValueError)) else "InfluxDB or Open-Meteo"
                self.log(f"Weather forecast: no update ({where}: {problem}). Trying again every "
                         f"{self.settings.weatherInterval:g} s.")
                self.last_problem = problem
            return None
        if self.last_problem:
            self.log("Weather forecast: updating again")
            self.last_problem = None
        return count

    def run(self, stop):
        """update_and_report() every weatherInterval seconds until the threading.Event `stop` is set."""
        while not stop.is_set():
            self.update_and_report()
            stop.wait(self.settings.weatherInterval)


def influx_client(credentials, timeout=10.0):
    return InfluxDBClient(host=credentials.host, port=credentials.port, username=credentials.username,
                          password=credentials.password, database=credentials.db, timeout=timeout)


def start_in_background(credentials, settings=receiver_config):
    """Start updating the forecast in a background thread, writing to the
    InfluxDB in `credentials`. Returns a threading.Event: set it to stop."""
    stop = threading.Event()
    forecast = WeatherForecast(influx_client(credentials), settings, log=logging.warning)
    threading.Thread(target=forecast.run, args=(stop,), name="weather-forecast", daemon=True).start()
    print(f"Weather forecast: updating every {settings.weatherInterval:g} s for the next "
          f"{settings.weatherHours} h, for the car's GPS position (default "
          f"{settings.weatherDefaultLatitude}, {settings.weatherDefaultLongitude})"
          + (f"; rain map every {settings.weatherRainMapInterval:g} s" if getattr(settings, "weatherRainMap", False)
             else ""))
    return stop


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--once", action="store_true", help="one update, then stop")
    parser.add_argument("--database", help="InfluxDB database (default: ifCredentials db in Receiver/config.yml)")
    args = parser.parse_args(argv)
    credentials = receiver_config.ifCredentials
    if args.database:
        credentials = credentials._replace(db=args.database)
    forecast = WeatherForecast(influx_client(credentials))
    if args.once:
        count = forecast.update_and_report()
        if count is None:
            return 1
        print(f"Weather forecast: {count} points written to {credentials.db}")
        return 0
    print(f"Weather forecast: updating every {receiver_config.weatherInterval:g} s into "
          f"{credentials.db}; Ctrl-C to stop")
    try:
        forecast.run(threading.Event())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
