"""Build 'Peri - Weather.json': the weather forecast for the car's position.

Reads the InfluxDB measurements written by Receiver/weather_forecast.py:
"Weather/Forecast" (one point per 15 minutes ahead), "Weather/Location"
(where each update was for) and "Weather/RainMap" (the rain forecast on a grid
around it). Run from this folder:

    python3 build_weather_dashboard.py .

Edit this script, not the generated JSON, to change the dashboard.
"""
import json
import sys
from pathlib import Path

DS = {"type": "influxdb", "uid": "${DS_INFLUXDB}"}
FORECAST = '"Weather/Forecast"'
LOCATION = '"Weather/Location"'
RAIN_MAP = '"Weather/RainMap"'
UID = "peri-weather"
SOURCE = "Open-Meteo"
# the next 15 minutes: the forecast point at the end of the current quarter hour
NEXT_15 = "time > now() AND time <= now() + 15m"
RECENT = "time > now() - 1d"  # the location panels: the latest update, whatever the time range

_next_id = [0]


def nid():
    _next_id[0] += 1
    return _next_id[0]


def target(query, alias=None, ref="A", fmt="time_series"):
    t = {"datasource": DS, "refId": ref, "rawQuery": True, "query": query, "resultFormat": fmt}
    if alias:
        t["alias"] = alias
    return t


def thresholds(*steps):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in steps]}


# WMO weather codes, as Open-Meteo gives them
WEATHER = {
    0: ("Clear", "yellow"), 1: ("Mainly clear", "yellow"), 2: ("Partly cloudy", "light-blue"),
    3: ("Overcast", "text"), 45: ("Fog", "text"), 48: ("Freezing fog", "text"),
    51: ("Light drizzle", "light-blue"), 53: ("Drizzle", "blue"), 55: ("Heavy drizzle", "blue"),
    56: ("Freezing drizzle", "purple"), 57: ("Heavy freezing drizzle", "purple"),
    61: ("Light rain", "blue"), 63: ("Rain", "blue"), 65: ("Heavy rain", "dark-blue"),
    66: ("Freezing rain", "purple"), 67: ("Heavy freezing rain", "purple"),
    71: ("Light snow", "super-light-blue"), 73: ("Snow", "super-light-blue"), 75: ("Heavy snow", "super-light-blue"),
    77: ("Snow grains", "super-light-blue"), 80: ("Light showers", "blue"), 81: ("Showers", "blue"),
    82: ("Heavy showers", "dark-blue"), 85: ("Snow showers", "super-light-blue"),
    86: ("Heavy snow showers", "super-light-blue"), 95: ("Thunderstorm", "red"),
    96: ("Thunderstorm, hail", "red"), 99: ("Thunderstorm, heavy hail", "red"),
}
WEATHER_MAP = [{"type": "value", "options": {
    str(code): {"text": text, "color": color, "index": i} for i, (code, (text, color)) in enumerate(WEATHER.items())}}]
COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
WIND_FROM_MAP = [{"type": "range", "options": {"from": lo, "to": hi, "result": {"text": f"from {name}", "index": i}}}
                 for i, (lo, hi, name) in enumerate(
                     [(0, 22.5, "N"), (337.5, 360, "N")]
                     + [(k * 45 - 22.5, k * 45 + 22.5, COMPASS[k]) for k in range(1, 8)])]


def stat(title, query, x, y, w=3, h=5, unit="none", decimals=None, mappings=None, th=None, color="value",
         description="", fields="", fmt="time_series", calc="lastNotNull", text_mode="auto"):
    defaults = {"color": {"mode": "thresholds"}, "mappings": mappings or [],
                "thresholds": th or thresholds((None, "blue")), "unit": unit}
    if decimals is not None:
        defaults["decimals"] = decimals
    return {
        "datasource": DS, "description": description, "id": nid(), "type": "stat", "title": title,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"colorMode": color, "graphMode": "none", "justifyMode": "center", "orientation": "auto",
                    "textMode": text_mode, "wideLayout": True, "showPercentChange": False,
                    "reduceOptions": {"calcs": [calc], "fields": fields, "values": False}},
        "pluginVersion": "11.2.0", "targets": [target(query, fmt=fmt)],
    }


def timeseries(title, queries, x, y, w=12, h=8, unit="none", description="", bars=False, right=None,
               right_unit=None, minimum=None, maximum=None, th=None, decimals=None):
    custom = {
        "axisBorderShow": False, "axisCenteredZero": False, "axisColorMode": "text", "axisLabel": "",
        "axisPlacement": "auto", "barAlignment": 1 if bars else 0, "barWidthFactor": 0.8,
        "drawStyle": "bars" if bars else "line", "fillOpacity": 60 if bars else 10, "gradientMode": "none",
        "hideFrom": {"legend": False, "tooltip": False, "viz": False}, "insertNulls": False,
        "lineInterpolation": "smooth", "lineWidth": 2, "pointSize": 4, "scaleDistribution": {"type": "linear"},
        "showPoints": "never", "spanNulls": True, "stacking": {"group": "A", "mode": "none"},
        "thresholdsStyle": {"mode": "line+area" if th else "off"},
    }
    defaults = {"color": {"mode": "palette-classic"}, "custom": custom, "mappings": [],
                "thresholds": th or thresholds((None, "green")), "unit": unit}
    for key, value in (("min", minimum), ("max", maximum), ("decimals", decimals)):
        if value is not None:
            defaults[key] = value
    overrides = []
    if right:
        props = [{"id": "custom.axisPlacement", "value": "right"}, {"id": "custom.drawStyle", "value": "line"},
                 {"id": "custom.fillOpacity", "value": 0}, {"id": "min", "value": 0}]
        if right_unit:
            props.append({"id": "unit", "value": right_unit})
        if right_unit == "percent":
            props.append({"id": "max", "value": 100})
        overrides.append({"matcher": {"id": "byName", "options": right}, "properties": props})
    return {
        "datasource": DS, "description": description, "id": nid(), "type": "timeseries", "title": title,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "fieldConfig": {"defaults": defaults, "overrides": overrides},
        "options": {"legend": {"calcs": ["min", "max", "mean"], "displayMode": "table", "placement": "bottom",
                               "showLegend": True},
                    "tooltip": {"mode": "multi", "sort": "none"}},
        "targets": [target(q, alias, chr(ord("A") + i)) for i, (q, alias) in enumerate(queries)],
    }


def series(field, alias):
    return f'SELECT mean("{field}") FROM {FORECAST} WHERE $timeFilter GROUP BY time(15m) fill(none)', alias


def row(title, y):
    return {"collapsed": False, "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "id": nid(), "panels": [],
            "title": title, "type": "row"}


def next15(field):
    return f'SELECT first("{field}") FROM {FORECAST} WHERE {NEXT_15}'


def marker_layer(name, color, size, ref, symbol="circle", opacity=0.9, color_field=None, legend=True):
    color_config = {"fixed": color}
    if color_field:
        color_config["field"] = color_field
    return {"type": "markers", "name": name, "tooltip": True,
            "config": {"showLegend": legend, "style": {
                "color": color_config, "opacity": opacity, "size": {"fixed": size, "max": 15, "min": 2},
                "symbol": {"fixed": f"img/icons/marker/{symbol}.svg", "mode": "fixed"},
                "rotation": {"fixed": 0, "max": 360, "min": -360, "mode": "mod"},
                "symbolAlign": {"horizontal": "center", "vertical": "center"}}},
            "location": {"latitude": "latitude", "longitude": "longitude", "mode": "coords"},
            "filterData": {"id": "byRefId", "options": ref}}


def car_position_target(ref):
    return target(f'SELECT last("Latitude") AS "latitude", last("Longitude") AS "longitude" FROM {LOCATION} '
                  f"WHERE {RECENT}", ref=ref, fmt="table")


# rain rate (mm/h): none, drizzle, light, moderate, heavy, very heavy, torrential
RAIN_THRESHOLDS = thresholds((None, "transparent"), (0.1, "super-light-blue"), (0.5, "light-blue"), (2, "blue"),
                             (5, "dark-blue"), (10, "purple"), (25, "red"))


def rain_map(title, minutes, x, y, w, h):
    """The rain forecast on the grid around the car, for the 15 minutes ending `minutes` + 15 from now."""
    window = f"time > now() + {minutes}m AND time <= now() + {minutes + 15}m" if minutes else NEXT_15
    return {
        "datasource": DS, "id": nid(), "type": "geomap", "title": f"{title} – {SOURCE}",
        "description": "Forecast rain rate (mm/h) on a grid around the forecast position (red: the car's GPS "
                       "position, or the default), from the same model as the rest of the dashboard: blank where "
                       "no rain is forecast; light blue drizzle, blue moderate, dark blue heavy, purple and red "
                       "very heavy. The grid (weatherRainMapSize x weatherRainMapSize points, weatherRainMapSpacing "
                       "km apart: 9 x 9, 7.5 km, 60 km across by default) is fetched every "
                       "weatherRainMapInterval seconds (30 minutes by default; the models are rerun about hourly). "
                       "Compare the maps to see rain coming in. Hover over a point for its rate.",
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "fieldConfig": {"defaults": {"color": {"mode": "thresholds"}, "mappings": [], "unit": "suffix: mm/h",
                                     "decimals": 1, "thresholds": RAIN_THRESHOLDS}, "overrides": []},
        "options": {
            "basemap": {"config": {}, "name": "Layer 0", "type": "osm-standard"},
            "controls": {"mouseWheelZoom": True, "showAttribution": True, "showDebug": False, "showMeasure": False,
                         "showScale": True, "showZoom": True},
            "layers": [marker_layer("Rain (mm/h)", "transparent", 11, "A", symbol="square", opacity=0.7,
                                    color_field="rain"),
                       marker_layer("Forecast position", "red", 6, "B", legend=False)],
            "tooltip": {"mode": "details"},
            "view": {"allLayers": True, "id": "fit", "lastOnly": False, "padding": 5, "zoom": 9, "lat": 0, "lon": 0},
        },
        "targets": [
            target(f'SELECT "Latitude" AS "latitude", "Longitude" AS "longitude", "RainRate" AS "rain" '
                   f"FROM {RAIN_MAP} WHERE {window}", ref="A", fmt="table"),
            car_position_target("B"),
        ],
    }


def location_map(x, y, w, h):
    layer = marker_layer
    return {
        "datasource": DS, "id": nid(), "type": "geomap", "title": f"Forecast location – {SOURCE}",
        "description": "Red: the position the latest forecast is for (the car's latest GPS position, or the default "
                       "position, see Forecast for). Orange: the centre of the model's grid square used for it "
                       "(about 2 km across for the high-resolution models).",
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "fieldConfig": {"defaults": {"color": {"mode": "thresholds"}, "mappings": [],
                                     "thresholds": thresholds((None, "green"))}, "overrides": []},
        "options": {
            "basemap": {"config": {}, "name": "Layer 0", "type": "osm-standard"},
            "controls": {"mouseWheelZoom": True, "showAttribution": True, "showDebug": False, "showMeasure": True,
                         "showScale": True, "showZoom": True},
            "layers": [layer("Forecast grid point", "orange", 8, "B"), layer("Forecast position", "red", 10, "A")],
            "tooltip": {"mode": "details"},
            "view": {"allLayers": True, "id": "fit", "lastOnly": False, "padding": 30, "zoom": 13, "lat": 0, "lon": 0},
        },
        "targets": [
            car_position_target("A"),
            target(f'SELECT last("GridLatitude") AS "latitude", last("GridLongitude") AS "longitude" FROM {LOCATION} '
                   f"WHERE {RECENT}", ref="B", fmt="table"),
        ],
    }


def link(hours):
    return {"title": f"Next {hours} h", "type": "link", "icon": "dashboard", "tooltip": f"Show the next {hours} hours",
            "url": f"/d/{UID}?from=now&to=now%2B{hours}h&refresh=1m", "targetBlank": False, "keepTime": False,
            "includeVars": False, "asDropdown": False, "tags": []}


def weather_dashboard():
    _next_id[0] = 0
    s = f" – {SOURCE}"
    panels = [row("Next 15 minutes", 0)]
    y = 1
    panels += [
        stat("Weather" + s, next15("WeatherCode"), 0, y, w=4, mappings=WEATHER_MAP, color="value",
             description="Forecast weather for the next 15 minutes (WMO weather code)."),
        stat("Solar irradiance (W/m²)" + s, next15("SolarIrradiance"), 4, y, unit="Wm2", decimals=0,
             th=thresholds((None, "text"), (100, "yellow"), (400, "orange")),
             description="Global horizontal irradiance: the sunlight power falling on a flat surface such as the "
                         "solar array, averaged over the next 15 minutes."),
        stat("Temperature (°C)" + s, next15("Temperature"), 7, y, unit="celsius", decimals=1,
             th=thresholds((None, "blue"), (10, "green"), (25, "orange"), (32, "red")),
             description="Air temperature 2 m above the ground, in 15 minutes."),
        stat("Cloud cover (%)" + s, next15("CloudCover"), 10, y, unit="percent", decimals=0,
             th=thresholds((None, "yellow"), (30, "light-blue"), (70, "text"))),
        stat("Wind (km/h)" + s, next15("WindSpeed"), 13, y, unit="velocitykmh", decimals=0,
             th=thresholds((None, "green"), (30, "orange"), (50, "red")),
             description="Mean wind speed 10 m above the ground, in 15 minutes."),
        stat("Wind direction" + s, next15("WindDirection"), 16, y, mappings=WIND_FROM_MAP, color="none",
             description="The direction the wind comes from, in 15 minutes (0° = from the north)."),
        stat("Chance of rain this hour (%)" + s, next15("PrecipitationProbability"), 19, y, w=2, unit="percent",
             decimals=0, th=thresholds((None, "green"), (30, "orange"), (60, "red")),
             description="Probability of rain or other precipitation in the current hour."),
        stat("Rain next hour (mm)" + s,
             f'SELECT sum("Precipitation") FROM {FORECAST} WHERE time > now() AND time <= now() + 1h', 21, y,
             unit="lengthmm", decimals=1, th=thresholds((None, "green"), (0.2, "orange"), (2, "red")),
             description="Total rain (and other precipitation) forecast for the next hour."),
    ]
    y += 5
    panels.append(row("Rain around the car: forecast rain rate (mm/h) on a grid around the forecast position", y))
    y += 1
    panels += [rain_map(title, minutes, 6 * i, y, 6, 9)
               for i, (title, minutes) in enumerate((("Rain now", 0), ("Rain in 30 min", 30),
                                                     ("Rain in 1 h", 60), ("Rain in 2 h", 120)))]
    y += 9
    panels.append(row("Forecast for the selected time (default: the next hour; links at the top for up to 12 h)", y))
    y += 1
    panels += [
        timeseries("Solar irradiance (W/m²)" + s, [series("SolarIrradiance", "Total (global horizontal)"),
                                                  series("DirectIrradiance", "Direct"),
                                                  series("DiffuseIrradiance", "Diffuse")],
                   0, y, unit="Wm2", minimum=0, decimals=0,
                   description="Sunlight power on a flat surface: total = direct (straight from the sun) + diffuse "
                               "(scattered by cloud and sky). Each point is the mean of the 15 minutes before it."),
        timeseries("Temperature (°C) and humidity (%)" + s, [series("Temperature", "Temperature"),
                                                           series("RelativeHumidity", "Humidity")],
                   12, y, unit="celsius", right="Humidity", right_unit="percent", decimals=1),
    ]
    y += 8
    panels += [
        timeseries("Rain (mm per 15 min) and chance of rain (%)" + s,
                   [series("Precipitation", "Rain"), series("PrecipitationProbability", "Chance of rain")],
                   0, y, unit="lengthmm", bars=True, right="Chance of rain", right_unit="percent", minimum=0,
                   decimals=1, description="Rain (and other precipitation) in each 15 minutes, and the chance of "
                                           "rain in each hour."),
        timeseries("Wind speed and gusts (km/h)" + s, [series("WindSpeed", "Wind"), series("WindGusts", "Gusts")],
                   12, y, unit="velocitykmh", minimum=0, decimals=0,
                   th=thresholds((None, "transparent"), (50, "red")),
                   description="10 m above the ground. Red: gusts of 50 km/h or more."),
    ]
    y += 8
    cloud = timeseries("Cloud cover (%)" + s, [series("CloudCover", "Cloud cover")], 0, y, h=7, unit="percent",
                       minimum=0, maximum=100, decimals=0)
    timeline = {
        "datasource": DS, "id": nid(), "type": "state-timeline", "title": "Weather" + s,
        "description": "Forecast weather in each 15 minutes (WMO weather code).",
        "gridPos": {"h": 7, "w": 12, "x": 12, "y": y},
        "fieldConfig": {"defaults": {"color": {"mode": "fixed", "fixedColor": "text"}, "mappings": WEATHER_MAP,
                                     "custom": {"fillOpacity": 80, "lineWidth": 0},
                                     "thresholds": thresholds((None, "text"))}, "overrides": []},
        "options": {"alignValue": "center", "mergeValues": True, "rowHeight": 0.8, "showValue": "auto",
                    "legend": {"showLegend": False, "displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "single", "sort": "none"}},
        "targets": [target(f'SELECT last("WeatherCode") FROM {FORECAST} WHERE $timeFilter GROUP BY time(15m) fill(none)',
                           "Weather")],
    }
    panels += [cloud, timeline]
    y += 7
    panels.append(row("Where the forecast is for", y))
    y += 1
    panels.append(location_map(0, y, 12, 9))
    loc = f"FROM {LOCATION} WHERE {RECENT}"
    panels += [
        stat("Forecast for", f'SELECT last("Source") {loc}', 12, y, w=6, h=3, color="background",
             mappings=[{"type": "value", "options": {
                 "GPS": {"text": "Car's GPS position", "color": "green", "index": 0},
                 "Default": {"text": "Dept of Engineering, Durham", "color": "orange", "index": 1}}}],
             fields="/.*/", fmt="table",
             description="The car's latest GPS position (from the last weatherGpsMaxAge seconds, 15 minutes by "
                         "default), or, without one, the default position in Receiver/config.yml: the Department "
                         "of Engineering, Durham University."),
        stat("Weather model", f'SELECT last("Model") {loc}', 18, y, w=6, h=3, color="none", fields="/.*/",
             fmt="table", mappings=[{"type": "value", "options": {
                 "ukmo_uk_deterministic_2km": {"text": "Met Office UKV, 2 km", "index": 0},
                 "meteofrance_arome_france_hd": {"text": "Météo-France AROME HD, 1.3 km", "index": 1},
                 "icon_d2": {"text": "DWD ICON-D2, 2.2 km", "index": 2},
                 "best_match": {"text": "Open-Meteo best match (coarser)", "index": 3}}}],
             description="The forecast model used: the first in weatherModels (Receiver/config.yml) that covers "
                         "the position; Open-Meteo's best match fills any gaps."),
        stat("Last updated", f'SELECT last("ForecastPoints") {loc}', 12, y + 3, w=6, h=3, unit="dateTimeFromNow",
             fields="/^Time$/", fmt="table", color="none",
             description="When the forecast was last fetched. The receiver fetches it every weatherInterval seconds "
                         "(1 minute by default), while it is running with InfluxDB on (or run "
                         "python3 -m Receiver.weather_forecast). If this is old, the laptop has no internet, or the "
                         "receiver is not running."),
        stat("Position (latitude, longitude)", f'SELECT last("Latitude") AS "Latitude", last("Longitude") AS '
             f'"Longitude" {loc}', 18, y + 3, w=6, h=3, decimals=4, color="none", fields="/^(Latitude|Longitude)$/",
             fmt="table", text_mode="value_and_name"),
        stat("Grid point height (m)", f'SELECT last("GridElevation") {loc}', 12, y + 6, w=6, h=3,
             unit="lengthm", decimals=0, color="none",
             description="Height above sea level of the model's grid point used for the forecast."),
        stat("Forecast ahead (h)", f'SELECT last("ForecastHours") {loc}', 18, y + 6, w=6, h=3, decimals=0,
             color="none", description="How far ahead each update fetches (weatherHours in Receiver/config.yml)."),
    ]
    return {
        "__inputs": [{"name": "DS_INFLUXDB", "label": "InfluxDB", "description": "InfluxDB 1.x, database DUSCiESC",
                      "type": "datasource", "pluginId": "influxdb", "pluginName": "InfluxDB"}],
        "__requires": [{"type": "grafana", "id": "grafana", "name": "Grafana", "version": "11.2.0"},
                       {"type": "datasource", "id": "influxdb", "name": "InfluxDB", "version": "1.0.0"},
                       {"type": "panel", "id": "geomap", "name": "Geomap", "version": ""},
                       {"type": "panel", "id": "stat", "name": "Stat", "version": ""},
                       {"type": "panel", "id": "state-timeline", "name": "State timeline", "version": ""},
                       {"type": "panel", "id": "timeseries", "name": "Time series", "version": ""}],
        "annotations": {"list": [{"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"},
                                  "enable": True, "hide": True, "iconColor": "rgba(0, 211, 255, 1)",
                                  "name": "Annotations & Alerts", "type": "dashboard"}]},
        "description": "Weather forecast for the car's latest GPS position (or, without one, the Department of "
                       "Engineering, Durham University), from Open-Meteo's high-resolution models (1.3 to 2.2 km), "
                       "in 15-minute steps. Fetched every minute by the receiver (Receiver/weather_forecast.py).",
        "editable": True, "fiscalYearStartMonth": 0, "graphTooltip": 1, "id": None,
        "links": [link(h) for h in (1, 2, 3, 6, 12)],
        "panels": panels, "refresh": "1m", "schemaVersion": 39, "tags": ["peri", "PERI-PRODUCTION"],
        "templating": {"list": []}, "time": {"from": "now", "to": "now+1h"},
        "timepicker": {"refresh_intervals": ["1m", "5m", "15m"]}, "timezone": "browser",
        "title": "Peri - Weather", "uid": UID, "version": 1, "weekStart": "",
    }


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    (out / "Peri - Weather.json").write_text(json.dumps(weather_dashboard(), indent=2) + "\n")
