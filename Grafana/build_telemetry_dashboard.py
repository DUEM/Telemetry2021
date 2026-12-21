"""Build 'Peri - Telemetry Board.json' and add a board-health row to Race Engineer.

Reads only the telemetry board's own messages (telemetry.dbc) and the
receiver's ERROR measurements, as written by the PERI-PRODUCTION receiver.

    python3 build_telemetry_dashboard.py .

rewrites 'Peri - Telemetry Board.json' and replaces the "Telemetry board" row
at the bottom of 'Peri - Race Engineer.json' (its other panels are
kept). It also draws the flags added on the laptop (Laptop/Flag) as lines on
the graphs of Race Engineer and Race Strategy. Edit this script, not the generated JSON, to change those panels.
"""
import json
import sys
from pathlib import Path

OUT = Path(sys.argv[1])
DS = {"type": "influxdb", "uid": "${DS_INFLUXDB}"}
STATUS = '"Telemetry/SystemStatusMessages"'
TIME = '"Telemetry/TimeAndFix"'
ALT = '"Telemetry/AltitudeAndSatellites"'
SPEED = '"Telemetry/SpeedAndAngle"'
FLAG = '"Laptop/Flag"'

# The colour of each type of flag (flagTypes in Receiver/config.yml)
FLAG_COLOURS = {
    "Measure": "blue",
    "Test": "#9E9E9E",  # grey
    "Pitstop": "yellow",
    "Driver change": "purple",
    "Technical issue": "red",
    "Lap": "green",
    "Weather": "#4DD0E1",  # light blue
}
OTHER_COLOUR = "orange"  # Other, and any type not listed above


def flag_lines(name, colour, where):
    """A line on every graph at each of these flags: hover over it for its label
    and type. Grafana gives each set of lines one colour, and its own switch."""
    return {
        "datasource": DS, "enable": True, "hide": False, "iconColor": colour, "name": name,
        "target": {"refId": name, "fromAnnotations": True, "rawQuery": True,
                   "query": f'SELECT "Type", "Label" FROM {FLAG} WHERE $timeFilter AND {where}',
                   "textColumn": "Label", "tagsColumn": "Type", "timeEndColumn": "", "titleColumn": ""}}


FLAG_LINES = [flag_lines(name, colour, f"\"Type\" = '{name}'") for name, colour in FLAG_COLOURS.items()]
FLAG_LINES.append(flag_lines("Other", OTHER_COLOUR, " AND ".join(f"\"Type\" != '{name}'" for name in FLAG_COLOURS)))

_next_id = [0]


def nid():
    _next_id[0] += 1
    return _next_id[0]


def target(query, alias=None, ref="A", fmt="time_series"):
    t = {"datasource": DS, "refId": ref, "rawQuery": True, "query": query, "resultFormat": fmt}
    if alias:
        t["alias"] = alias
    return t


def vmap(pairs):
    """{value: (text, color)} -> Grafana value mapping."""
    return {"type": "value", "options": {
        str(v): {"text": text, "color": color, "index": i} for i, (v, (text, color)) in enumerate(pairs.items())}}


def rmap(lo, hi, text, color, index=50):
    result = {"color": color, "index": index}
    if text:
        result["text"] = text  # without text, the value itself is shown
    return {"type": "range", "options": {"from": lo, "to": hi, "result": result}}


def thresholds(*steps):
    """thresholds(("green", None), ("red", 1))"""
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for c, v in steps]}


def stat(title, queries, x, y, w=4, h=4, unit="none", mappings=None, th=None, calc="lastNotNull",
         description="", decimals=None, text_mode="auto", color_mode="background", graph="none"):
    defaults = {"color": {"mode": "thresholds"}, "mappings": mappings or [],
                "thresholds": th or thresholds(("blue", None)), "unit": unit}
    if decimals is not None:
        defaults["decimals"] = decimals
    return {
        "datasource": DS, "description": description, "id": nid(), "type": "stat", "title": title,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"colorMode": color_mode, "graphMode": graph, "justifyMode": "center",
                    "orientation": "auto", "textMode": text_mode, "wideLayout": True,
                    "showPercentChange": False,
                    "reduceOptions": {"calcs": [calc], "fields": "", "values": False}},
        "pluginVersion": "11.2.0",
        "targets": [target(q, a, chr(65 + i)) for i, (q, a) in enumerate(queries)],
    }


def timeseries(title, queries, x, y, w=12, h=8, unit="none", bars=False, th=None, description="",
               mappings=None, stepped=False, min_=None, max_=None, threshold_style="off", overrides=None):
    custom = {
        "drawStyle": "bars" if bars else "line", "lineWidth": 1, "fillOpacity": 60 if bars else 10,
        "lineInterpolation": "stepAfter" if stepped else "linear", "showPoints": "never",
        "spanNulls": False, "axisPlacement": "auto", "barAlignment": 0, "gradientMode": "none",
        "pointSize": 4, "stacking": {"group": "A", "mode": "none"},
        "thresholdsStyle": {"mode": threshold_style},
    }
    defaults = {"color": {"mode": "palette-classic"}, "custom": custom, "mappings": mappings or [],
                "thresholds": th or thresholds(("green", None)), "unit": unit}
    if min_ is not None:
        defaults["min"] = min_
    if max_ is not None:
        defaults["max"] = max_
    return {
        "datasource": DS, "description": description, "id": nid(), "type": "timeseries", "title": title,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "fieldConfig": {"defaults": defaults, "overrides": overrides or []},
        "options": {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                    "tooltip": {"mode": "multi", "sort": "none"}},
        "targets": [target(q, a, chr(65 + i)) for i, (q, a) in enumerate(queries)],
    }


def row(title, y, collapsed=False):
    return {"type": "row", "title": title, "id": nid(), "collapsed": collapsed, "panels": [],
            "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}}


GOOD_BAD = {255: ("Good", "green"), 170: ("Bad", "red"), 187: ("Using defaults", "orange"), 0: ("Unknown", "text")}
OLD_FW = " Firmware from before December 2026 always sends 0 here."

# Radio loss, estimated from the status messages received: the board sends one
# every status_update ms (500 ms in Telemetry/config.txt), so with nothing lost
# they arrive 500 ms apart on average, and the fraction received is 500 ms over
# the average time between them. Gaps of 60 s or more (the board off or
# restarting) are left out. Checked against the track test of 16 December 2026,
# where comparing the car's SD card log with the radio log frame by frame found
# 18.3 % lost in an 87-minute run; this estimate gave 18.2 % for the same run.
STATUS_GAPS = f'SELECT elapsed("Power", 1ms) AS "gap" FROM {STATUS} WHERE $timeFilter'
RADIO_LOSS = 'SELECT 100 - 50000 / mean("gap") FROM (' + STATUS_GAPS + ') WHERE "gap" < 60000'
RADIO_LOSS_ABOUT = ("Estimated from the status messages received: the board sends one every status_update ms "
                    "(500 ms in config.txt), so the share that arrived is 500 ms over the average time between "
                    "them. Gaps of 60 s or more (board off or restarting) are left out, so a minute or more "
                    "completely out of range is not counted either. Status messages are lost at the same rate as "
                    "the rest: at the track test of 16 December 2026 this gave 18.2 % for a run where comparing "
                    "the car's SD card with the radio log found 18.3 % of all messages lost.")
QUEUE_DROPS_ABOUT = ("The Radio Drops status byte counts only messages the board itself left out of the radio "
                     "stream because its 512-byte radio send queue was full (still written to its SD card); it does "
                     "not see messages the XBee or the radio link lose, so it stayed 0 on 16 December 2026 while "
                     "18 % were lost over the air.")


def last(field, meas=STATUS):
    return f'SELECT last("{field}") FROM {meas} WHERE $timeFilter'


# Panel titles carry the unit and where the data comes from: the GPS, the Orion BMS, the
# Tritium motor controller, the MPPTs, the driver controls, the telemetry board itself, or
# the receiver (its own radio and CAN bus load measurements).
TITLES = {
    "CAN overflows": "CAN overflows (count) – Telemetry board",
    "CAN overflows / min": "CAN overflows (per minute) – Telemetry board",
    "Radio loss": "Radio loss (%) – Telemetry board",
    "Radio loss and queue drops": "Radio loss (%) and board queue drops (count) – Telemetry board",
    "Longest loop": "Longest Loop Delay Onboard (CAN incoming vs. SD Card Write) (ms) – Telemetry board",
    "Status msgs / s": "Status messages (per s) – Telemetry board",
    "GPS time": "GPS time obtained – GPS",
    "GPS fix": "GPS fix – GPS",
    "Satellites": "Satellites (count) – GPS",
    "SD card": "SD card – Telemetry board",
    "Power": "Power (car on / off) – Telemetry board",
    "SD log file": "SD log file – Telemetry board",
    "Marker flag": "Marker flag – Telemetry board",
    "GPS date and time (UTC)": "GPS date and time (UTC) – GPS",
    "Messages received per second (radio link)": "Messages received (per s) – Receiver",
    "Receiver errors": "Receiver errors (count) – Receiver",
    "Fix quality": "Fix quality – GPS",
    "GPS speed": "GPS speed (km/h) – GPS",
    "Heading": "Heading (°) – GPS",
    "Altitude": "Altitude (m) – GPS",
    "Latitude": "Latitude (°) – GPS",
    "Longitude": "Longitude (°) – GPS",
    "GPS speed vs motor controller speed": "GPS speed vs motor controller speed (km/h) – GPS, Tritium/MotorController",
    "Satellites and fix": "Satellites and fix – GPS",
    "Board status over time": "Board status over time – Telemetry board",
    "Radio bandwidth": "Radio bandwidth (kbit/s) – Receiver",
    "Radio link used": "Radio link used (%) – Receiver",
    "CAN bus load": "CAN bus load, estimated (kbit/s) – Receiver",
    "CAN bus used": "CAN bus used, estimated (%) – Receiver",
    "Peak radio bandwidth": "Peak radio bandwidth (kbit/s) – Receiver",
    "Peak CAN bus load": "Peak CAN bus load, estimated (kbit/s) – Receiver",
    "Laptop clock vs GPS time": "Laptop clock − GPS time (s) – Receiver",
    "Laptop clock vs GPS time over time": "Laptop clock − GPS time over time (s) – Receiver",
}


def labelled(panels):
    """Give the panels their full titles (TITLES); rows keep theirs."""
    for p in panels:
        if p["type"] != "row":
            p["title"] = TITLES.get(p["title"], p["title"])
    return panels


def health_stats(y, x0=0, w=3):
    """The board-health stats shared by both dashboards: one row, 8 panels of width w."""
    return [
        stat("CAN overflows / min",
             [(f'SELECT mean("perMinute") FROM (SELECT sum("CanOverflows") AS "perMinute" FROM {STATUS} '
               'WHERE $timeFilter GROUP BY time(1m) fill(none))', None)], x0, y, w,
             th=thresholds(("green", None), ("orange", 4), ("red", 10)), calc="lastNotNull", decimals=1,
             description="Average per minute of the board's CAN Overflows status byte, over the minutes of the "
                         "selected time range in which the board sent status messages (time with the board off "
                         "does not count): "
                         "times the MCP2515 CAN controller dropped a CAN message because both its receive buffers "
                         "were full. Each is at least one message lost on the car, before the SD card or radio. "
                         "Ideally 0; the 14 December 2026 car test ran at 0.2 to 3.6 per minute (about 0.1% of CAN "
                         "messages), so orange is 4 or more and red 10 or more." + OLD_FW),
        stat("Radio loss", [(RADIO_LOSS, None)], x0 + w, y, w, unit="percent", decimals=1,
             th=thresholds(("green", None), ("orange", 5), ("red", 20)),
             description="Share of the board's messages lost on the radio link over the selected time range "
                         "(they are still on the car's SD card). " + RADIO_LOSS_ABOUT + " Orange from 5 %, red from "
                         "20 %. " + QUEUE_DROPS_ABOUT + " Those are on the Telemetry Board dashboard."),
        stat("Longest loop", [(f'SELECT max("MaxLoopTime") FROM {STATUS} WHERE $timeFilter', None)], x0 + 2 * w, y, w,
             unit="ms", th=thresholds(("green", None), ("orange", 30), ("red", 50)),
             description="Longest pass of the board's main loop over the selected time range. CAN messages can "
                         "arrive about 1 ms apart and the MCP2515 holds only two, so long loops (mostly SD card "
                         "writes) are when messages can be lost. Normal running is up to about 20 ms (SD card writes), so "
                         "orange is 30 ms or more and red 50 ms or more." + OLD_FW),
        stat("Status msgs / s", [(f'SELECT count("Power")/10 FROM {STATUS} WHERE $timeFilter AND time > now() - 10s', None)],
             x0 + 3 * w, y, w, decimals=1, th=thresholds(("red", None), ("orange", 1), ("green", 1.8)),
             description="Status messages received in the last 10 s, per second. The board sends one every "
                         "status_update ms (500 ms in config.txt), so this should be 2: less means the radio link is "
                         "losing messages or the board is off. Live data only (always the last 10 s)."),
        stat("GPS time", [(last("GpsTimeObtained"), None)], x0 + 4 * w, y, w, mappings=[vmap(GOOD_BAD)],
             th=thresholds(("text", None)),
             description="Whether the GPS module knows the date and time (status byte GPS Time Obtained). With its "
                         "backup battery it should be Good within seconds of power-up, before a position fix."
                         + " Firmware from before December 2026 always sends 0 (Unknown)."),
        stat("GPS fix", [(last("GpsFix", TIME), None)], x0 + 5 * w, y, w,
             mappings=[vmap({1: ("Fix", "green"), 0: ("No fix", "red")})], th=thresholds(("text", None)),
             description="Position fix, from the TimeAndFix message (0xF6). The board sends this message once the "
                         "GPS has the time, with or without a fix; position, speed and altitude are sent only with a fix."),
        stat("Satellites", [(last("GpsSatellites", ALT), None)], x0 + 6 * w, y, w,
             th=thresholds(("red", None), ("orange", 4), ("green", 6)),
             description="Satellites in use (AltitudeAndSatellites, 0xFA; sent only with a position fix)."),
        stat("SD card", [(last("WritingToSd"), None)], x0 + 7 * w, y, w, mappings=[vmap(GOOD_BAD)],
             th=thresholds(("text", None)),
             description="Whether the board's SD card started (status byte Writing to SD). The board logs every "
                         "message to it; see the Telemetry Board dashboard for the log file number."),
    ]


def telemetry_dashboard():
    _next_id[0] = 0
    p = []
    y = 0
    p.append(row("Board health (over the selected time range)", y)); y += 1
    p += health_stats(y); y += 4

    p.append(row("Board status (latest status message, 0x111)", y)); y += 1
    p.append(stat("Power", [(last("Power"), None)], 0, y, 4,
                  mappings=[vmap({255: ("Starting up", "blue"), 1: ("Car on", "green"), 0: ("Car off", "orange")})],
                  th=thresholds(("text", None)),
                  description="0xFF while the board is starting up, then the state of the sleep input (pin 33): car on or off."))
    p.append(stat("SD log file", [(f'SELECT last("LoadedConfig") - 100 FROM {STATUS} WHERE $timeFilter', None)], 4, y, 4,
                  mappings=[vmap({-10: ("Could not open", "red"), 155: ("Config loaded, no log yet", "orange"),
                                  87: ("Using default config, no log yet", "orange"), 70: ("Config bad", "red"),
                                  -100: ("Unknown", "text")}),
                            rmap(0, 99, None, "green")],
                  th=thresholds(("green", None)), decimals=0,
                  description="NN of the SD card log file YYMMDDNN.BIN (and .gps) the board is writing: the Loaded "
                              "Config status byte minus 100. The card's file for this session is the one with this NN. "
                              "\"Could not open\" (status byte 90) means the log file could not be created, e.g. no SD card."))
    p.append(stat("Marker flag", [(last("Flag"), None)], 8, y, 4,
                  mappings=[vmap({1: ("1", "purple"), 0: ("0", "text")})], th=thresholds(("text", None)),
                  description="State of the marker flag input (pin 22), for marking a moment in the data."))
    p.append(stat("GPS date and time (UTC)",
                  [(f'SELECT last("GpsDay") AS "Day", last("GpsMonth") AS "Month", last("GpsYear") AS "Year", '
                    f'last("GpsHour") AS "Hour", last("GpsMinute") AS "Minute", last("GpsSeconds") AS "Second" '
                    f'FROM {TIME} WHERE $timeFilter', None)], 12, y, 12, text_mode="value_and_name",
                  color_mode="none", decimals=0,
                  description="Latest TimeAndFix message (0xF6): the GPS date and time the receiver uses to timestamp "
                              "every message. Year is the last two digits (26 = 2026). Sent every gps_update ms once "
                              "the GPS has the time."))
    y += 4

    p.append(row("Keeping up: CAN reception, radio queue and loop time", y)); y += 1
    p.append(timeseries("CAN overflows", [(f'SELECT sum("CanOverflows") FROM {STATUS} WHERE $timeFilter GROUP BY time($__interval) fill(none)', "CAN overflows")],
                        0, y, 8, bars=True, min_=0,
                        description="CAN Overflows status byte, added up per interval: CAN messages dropped by the "
                                    "board's CAN controller before they could be read. Should be 0." + OLD_FW))
    p.append(timeseries("Longest loop", [(f'SELECT max("MaxLoopTime") FROM {STATUS} WHERE $timeFilter GROUP BY time($__interval) fill(none)', "Longest loop")],
                        8, y, 8, unit="ms", min_=0, th=thresholds(("green", None), ("orange", 30), ("red", 50)),
                        threshold_style="line",
                        description="Max Loop Time status byte: the longest pass of the board's main loop in each "
                                    "interval. Spikes every sd_update ms are the SD card flush." + OLD_FW))
    queue_drops_bars = [{"matcher": {"id": "byName", "options": "Board queue drops"},
                         "properties": [{"id": "custom.drawStyle", "value": "bars"},
                                        {"id": "custom.fillOpacity", "value": 60},
                                        {"id": "custom.axisPlacement", "value": "right"},
                                        {"id": "unit", "value": "none"}]}]
    p.append(timeseries("Radio loss and queue drops",
                        [(RADIO_LOSS + ' AND $timeFilter GROUP BY time($__interval) fill(none)', "Radio loss (%)"),
                         (f'SELECT sum("RadioDrops") FROM {STATUS} WHERE $timeFilter GROUP BY time($__interval) fill(none)',
                          "Board queue drops")],
                        16, y, 8, unit="percent", min_=0, overrides=queue_drops_bars,
                        th=thresholds(("green", None), ("orange", 5), ("red", 20)), threshold_style="line",
                        description="Left axis, line: share of the board's messages lost on the radio link in each "
                                    "interval. " + RADIO_LOSS_ABOUT + " Right axis, bars: board queue drops per "
                                    "interval, which should be 0. " + QUEUE_DROPS_ABOUT + OLD_FW))
    y += 8
    right_axis = [{"matcher": {"id": "byName", "options": name},
                   "properties": [{"id": "custom.axisPlacement", "value": "right"}]}
                  for name in ("Status messages (expect 2)", "GPS time messages (expect 1)")]
    p.append(timeseries("Messages received per second (radio link)",
                        [('SELECT mean("FramesPerSecond") FROM "Receiver/RadioLink" WHERE $timeFilter GROUP BY time($__interval) fill(none)',
                          "All messages"),
                         (f'SELECT 1000 / mean("elapsed") FROM (SELECT elapsed("Power", 1ms) FROM {STATUS} WHERE $timeFilter) '
                          'WHERE $timeFilter GROUP BY time($__interval) fill(none)', "Status messages (expect 2)"),
                         (f'SELECT 1000 / mean("elapsed") FROM (SELECT elapsed("GpsHour", 1ms) FROM {TIME} WHERE $timeFilter) '
                          'WHERE $timeFilter GROUP BY time($__interval) fill(none)', "GPS time messages (expect 1)")],
                        0, y, 12, min_=0, overrides=right_axis,
                        description="Left axis: every message (frame) the receiver got from the board per second, "
                                    "recorded by the receiver every bandwidthLogInterval (5 s) in Receiver/RadioLink "
                                    "(FramesPerSecond). Right axis: status and GPS time messages per second, worked "
                                    "out from the time between consecutive messages, so the latest interval is not "
                                    "shown low just because it has not finished. Status messages are sent every "
                                    "status_update ms (500 ms, so 2 per second) and GPS time every gps_update ms "
                                    "(1000 ms, so 1 per second) once the GPS has the time. Dips are radio losses or "
                                    "dropouts; a gap means the board is off or out of range."))
    p.append(timeseries("Receiver errors",
                        [('SELECT count("ID") FROM "ERROR/ID UNRECOGNISED" WHERE $timeFilter GROUP BY time($__interval) fill(none)', "CAN ID not in the DBC files"),
                         ('SELECT count("ID") FROM "ERROR/DLC MISMATCH" WHERE $timeFilter GROUP BY time($__interval) fill(none)', "DLC mismatch"),
                         ('SELECT count("ID") FROM "ERROR/DECODE ERROR" WHERE $timeFilter GROUP BY time($__interval) fill(none)', "Decode error")],
                        12, y, 12, bars=True, min_=0,
                        description="Frames the receiver could not decode, per interval (its ERROR measurements). "
                                    "Unrecognised IDs are expected from the Orion thermistor module, whose IDs are "
                                    "not in the DBC files. Frames that fail their CRC are not stored in InfluxDB, so "
                                    "they are not counted here."))
    y += 8

    p.append(row("GPS (0xF6 to 0xFB)", y)); y += 1
    p.append(stat("Fix quality", [(last("GpsFixquality", TIME), None)], 0, y, 4,
                  mappings=[vmap({0: ("Invalid", "red"), 1: ("GPS", "green"), 2: ("Differential GPS", "green")})],
                  th=thresholds(("text", None)), description="NMEA fix quality from the TimeAndFix message."))
    p.append(stat("GPS speed", [(f'SELECT last("GpsSpeed")*1.852 FROM {SPEED} WHERE $timeFilter', None)], 4, y, 4,
                  unit="velocitykmh", decimals=1, color_mode="none",
                  description="Speed over ground from the GPS (sent in knots, shown in km/h). Sent only with a fix."))
    p.append(stat("Heading", [(last("GpsAngle", SPEED), None)], 8, y, 4, unit="degree", decimals=0, color_mode="none",
                  description="Course over ground from the GPS, degrees from true north. Only meaningful when moving."))
    p.append(stat("Altitude", [(last("GpsAltitude", ALT), None)], 12, y, 4, unit="lengthm", decimals=0, color_mode="none",
                  description="Altitude above mean sea level from the GPS. Sent only with a fix."))
    # The hemisphere is sent as an ASCII code (N 78, S 83, E 69, W 87). No valid
    # ddmm.mmmm value is 69, 78, 83 or 87 (the minutes would be over 59), so the
    # mappings cannot change the position value shown next to it.
    p.append(stat("Latitude",
                  [('SELECT last("GpsLatitudeDeg") AS "Latitude" FROM "Telemetry/GpsPosition" WHERE $timeFilter', None)],
                  16, y, 4, decimals=7, color_mode="none", text_mode="value",
                  description="Latitude in decimal degrees from GpsPosition (0x0FB), positive north. Sent only with a fix."))
    p.append(stat("Longitude",
                  [('SELECT last("GpsLongitudeDeg") AS "Longitude" FROM "Telemetry/GpsPosition" WHERE $timeFilter', None)],
                  20, y, 4, decimals=7, color_mode="none", text_mode="value",
                  description="Longitude in decimal degrees from GpsPosition (0x0FB), positive east (negative in the UK "
                              "west of Greenwich). Sent only with a fix."))
    y += 4
    p.append(timeseries("GPS speed vs motor controller speed",
                        [(f'SELECT mean("GpsSpeed")*1.852 FROM {SPEED} WHERE $timeFilter GROUP BY time($__interval) fill(none)', "GPS speed (GPS)"),
                         ('SELECT mean("VehicleVelocity")*3.6 FROM "Tritium/Velocity" WHERE $timeFilter GROUP BY time($__interval) fill(none)', "Velocity (Tritium/MotorController)")],
                        0, y, 12, unit="velocitykmh", min_=0,
                        description="GPS speed over ground against the motor controller's vehicle velocity (from "
                                    "motor speed and its wheel size setting). They should agree when the wheels are "
                                    "not slipping; a steady difference means the controller's wheel size is wrong."))
    p.append(timeseries("Satellites and fix",
                        [(f'SELECT last("GpsSatellites") FROM {ALT} WHERE $timeFilter GROUP BY time($__interval) fill(none)', "Satellites"),
                         (f'SELECT last("GpsFix") FROM {TIME} WHERE $timeFilter GROUP BY time($__interval) fill(none)', "Fix (1 = yes)")],
                        12, y, 12, min_=0, stepped=True,
                        description="Satellites in use (only sent with a fix) and the fix flag from TimeAndFix."))
    y += 8
    p.append(timeseries("Altitude", [(f'SELECT mean("GpsAltitude") FROM {ALT} WHERE $timeFilter GROUP BY time($__interval) fill(none)', "Altitude")],
                        0, y, 12, unit="lengthm", description="GPS altitude above mean sea level."))
    p.append(timeseries("Board status over time",
                        [(f'SELECT last("Power") FROM {STATUS} WHERE $timeFilter GROUP BY time($__interval) fill(none)', "Power (255 starting, 1 on, 0 off)"),
                         (f'SELECT last("GpsTimeObtained") FROM {STATUS} WHERE $timeFilter GROUP BY time($__interval) fill(none)', "GPS time (255 good, 170 bad, 0 unknown)"),
                         (f'SELECT last("WritingToSd") FROM {STATUS} WHERE $timeFilter GROUP BY time($__interval) fill(none)', "SD card (255 good, 170 bad)"),
                         (f'SELECT last("Flag") FROM {STATUS} WHERE $timeFilter GROUP BY time($__interval) fill(none)', "Marker flag")],
                        12, y, 12, stepped=True,
                        description="The status bytes over time, as raw values (see each legend entry for what they mean)."))
    y += 8

    p += bandwidth_panels(y)
    y += 13
    p += clock_panels(y)

    return {
        "__inputs": [{"name": "DS_INFLUXDB", "label": "InfluxDB", "description": "InfluxDB 1.x, database DUSCiESC",
                      "type": "datasource", "pluginId": "influxdb", "pluginName": "InfluxDB"}],
        "__requires": [{"type": "grafana", "id": "grafana", "name": "Grafana", "version": "11.2.0"},
                       {"type": "datasource", "id": "influxdb", "name": "InfluxDB", "version": "1.0.0"},
                       {"type": "panel", "id": "stat", "name": "Stat", "version": ""},
                       {"type": "panel", "id": "timeseries", "name": "Time series", "version": ""}],
        "annotations": {"list": [{"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"},
                                  "enable": True, "hide": True, "iconColor": "rgba(0, 211, 255, 1)",
                                  "name": "Annotations & Alerts", "type": "dashboard"}]},
        "description": "The telemetry board itself: whether it is keeping up with the CAN bus and the radio, its "
                       "status bytes, the GPS, and the receiver's decoding errors. Needs the PERI-PRODUCTION "
                       "receiver and firmware from December 2026 or later. The bandwidth row needs the receiver from "
                       "PERI-DEVELOPMENT-TPB-1226 or later.",
        "editable": True, "fiscalYearStartMonth": 0, "graphTooltip": 1, "id": None, "links": [],
        "panels": labelled(p), "refresh": "1s", "schemaVersion": 39, "tags": ["peri", "PERI-PRODUCTION"],
        "templating": {"list": []}, "time": {"from": "now-5m", "to": "now"}, "timepicker": {},
        "timezone": "browser", "title": "Peri - Telemetry Board", "uid": "telemetry-board-peri",
        "version": 1, "weekStart": "",
    }


RADIO = '"Receiver/RadioLink"'
# Every bandwidth is shown in kbit/s (1 kbit = 1000 bits), the unit used for the CAN bus and radio rates in the
# docs. The receiver stores kilobytes (KilobytesPerSecond) and kilobits (CanBusEstimatedKilobitsPerSecond) of
# 1024 bytes and 1024 bits, so the queries convert them.
# (InfluxQL allows no arithmetic inside last(), mean() or max(), so it goes after them.)


def radio_kbit(fn):
    """fn ('last', 'max' or 'mean') of the radio bandwidth, kB/s (1024 bytes) converted to kbit/s."""
    return f'{fn}("KilobytesPerSecond") * 8.192'


def can_kbit(fn):
    """fn of the estimated CAN bus load, kbit/s of 1024 bits converted to kbit/s."""
    return f'{fn}("CanBusEstimatedKilobitsPerSecond") * 1.024'


RADIO_LIMIT = 92.16    # kbit/s: the 115200 baud serial line, 10 bits per byte (11,520 bytes/s)
CAN_LIMIT = 125        # kbit/s: the CAN bus
RECORDED = (" Recorded by the receiver every bandwidthLogInterval seconds (5 s by default), timestamped with the "
            "laptop clock. Needs the receiver from PERI-DEVELOPMENT-TPB-1226 (December 2026) or later: older "
            "receivers do not record it.")


def bandwidth_panels(y):
    """The receiver's own measurements (Receiver/RadioLink): radio bandwidth and estimated CAN bus load."""
    radio_th = (("orange", 0.7 * RADIO_LIMIT), ("red", 0.9 * RADIO_LIMIT))
    can_th = (("orange", 0.5 * CAN_LIMIT), ("red", 0.7 * CAN_LIMIT))
    p = [row("Bandwidth: radio link and CAN bus", y)]
    y += 1
    p.append(stat("Radio bandwidth", [(f'SELECT {radio_kbit("last")} FROM {RADIO} WHERE $timeFilter', None)],
                  0, y, unit="suffix: kbit/s", decimals=1, th=thresholds(("red", None), ("green", 0.05), *radio_th),
                  description="Kilobits per second received from the XBee (1 kbit = 1000 bits; every byte counted, "
                              "whether or not its frame then passes the CRC check). The 115200 baud serial line "
                              "carries at most 92.16 kbit/s of data. 0 means nothing is arriving." + RECORDED))
    p.append(stat("Radio link used",
                  [(f'SELECT {radio_kbit("last")} / {RADIO_LIMIT} * 100 FROM {RADIO} WHERE $timeFilter', None)],
                  4, y, unit="percent", decimals=1, th=thresholds(("green", None), ("orange", 70), ("red", 90)),
                  description="Radio bandwidth as a percentage of the 92.16 kbit/s the 115200 baud serial line can "
                              "carry." + RECORDED))
    p.append(stat("CAN bus load", [(f'SELECT {can_kbit("last")} FROM {RADIO} WHERE $timeFilter', None)],
                  8, y, unit="suffix: kbit/s", decimals=2, th=thresholds(("green", None), *can_th),
                  description="Estimated load on the car's CAN bus, kilobits per second (1 kbit = 1000 bits): the "
                              "exact bus length of each frame received plus one full-length frame per CAN overflow "
                              "the board reports." + RECORDED))
    p.append(stat("CAN bus used",
                  [(f'SELECT {can_kbit("last")} / {CAN_LIMIT} * 100 FROM {RADIO} WHERE $timeFilter', None)],
                  12, y, unit="percent", decimals=1, th=thresholds(("green", None), ("orange", 50), ("red", 70)),
                  description="Estimated CAN bus load as a percentage of the 125 kbit/s bus." + RECORDED))
    p.append(stat("Peak radio bandwidth", [(f'SELECT {radio_kbit("max")} FROM {RADIO} WHERE $timeFilter', None)],
                  16, y, unit="suffix: kbit/s", decimals=1, th=thresholds(("green", None), *radio_th),
                  description="Highest radio bandwidth over the selected time range." + RECORDED))
    p.append(stat("Peak CAN bus load", [(f'SELECT {can_kbit("max")} FROM {RADIO} WHERE $timeFilter', None)],
                  20, y, unit="suffix: kbit/s", decimals=2, th=thresholds(("green", None), *can_th),
                  description="Highest estimated CAN bus load over the selected time range." + RECORDED))
    y += 4
    p.append(timeseries("Radio bandwidth",
                        [(f'SELECT {radio_kbit("mean")} FROM {RADIO} WHERE $timeFilter GROUP BY time($__interval) fill(none)',
                          "Radio (kbit/s)")],
                        0, y, 12, unit="suffix: kbit/s", min_=0, th=thresholds(("green", None), *radio_th),
                        description="Kilobits per second received from the XBee. The serial line's limit (92.16 kbit/s) "
                                    "is far above what the car sends; dips to 0 are radio dropouts." + RECORDED))
    p.append(timeseries("CAN bus load",
                        [(f'SELECT {can_kbit("mean")} FROM {RADIO} WHERE $timeFilter GROUP BY time($__interval) fill(none)',
                          "CAN bus (kbit/s)")],
                        12, y, 12, unit="suffix: kbit/s", min_=0, th=thresholds(("green", None), *can_th),
                        description="Estimated CAN bus load (1 kbit = 1000 bits). The bus runs at 125 kbit/s." + RECORDED))
    return p


CLOCK = ("Recorded by the receiver every bandwidthLogInterval seconds (5 s by default) as the average over the "
         "GPS time messages (TimeAndFix, with a position fix) received in that time: the laptop clock when each "
         "arrived, minus the GPS time in it plus half a second (the board sends the time in whole seconds, on a "
         "timer), so it is only good to about +-0.5 s. Needs the receiver from PERI-DEVELOPMENT-TPB-1226 "
         "(December 2026) or later.")


def clock_panels(y):
    """The laptop clock against the car's GPS time (Receiver/RadioLink LaptopClockOffsetSeconds)."""
    # green within 1 s either way, orange within 5 s, red beyond
    th = thresholds(("red", None), ("orange", -5), ("green", -1), ("orange", 1), ("red", 5))
    p = [row("Laptop clock vs GPS time", y)]
    y += 1
    p.append(stat("Laptop clock vs GPS time",
                  [(f'SELECT last("LaptopClockOffsetSeconds") FROM {RADIO} WHERE $timeFilter', None)],
                  0, y, 6, 8, unit="s", decimals=1, th=th,
                  description="How far the laptop clock is from the car's GPS time: positive, the laptop clock "
                              "is ahead (the latest values look older than they are); negative, it is behind "
                              "(the newest data is in the laptop's future, so Grafana does not show it until the "
                              "clock catches up and the dashboards seem to lag). With the receiver setting the "
                              "laptop clock from GPS time (see gpstime/README.md), it should settle within about "
                              "0.5 s of 0 within a minute of the first GPS time message. " + CLOCK))
    p.append(timeseries("Laptop clock vs GPS time over time",
                        [(f'SELECT mean("LaptopClockOffsetSeconds") FROM {RADIO} WHERE $timeFilter GROUP BY time($__interval) fill(none)',
                          "Laptop clock − GPS time (Receiver)")],
                        6, y, 18, unit="s", th=th, threshold_style="line",
                        description="The laptop clock minus GPS time over time. A step to near 0 is chrony "
                                    "setting the clock from GPS time. " + CLOCK))
    return p


def add_flags(path):
    """Draw the flags on this dashboard's graphs."""
    d = json.loads(path.read_text())
    others = [a for a in d["annotations"]["list"] if FLAG not in a.get("target", {}).get("query", "")]
    d["annotations"]["list"] = others + FLAG_LINES
    path.write_text(json.dumps(d, indent=2) + "\n")


def add_health_to_race_engineer(path):
    d = json.loads(path.read_text())
    d["panels"] = [p for p in d["panels"] if p.get("title") != "Telemetry board" and p.get("id", 0) < 100]
    bottom = max(p["gridPos"]["y"] + p["gridPos"]["h"] for p in d["panels"])
    _next_id[0] = 100  # clear of the existing panel ids
    d["panels"].append(row("Telemetry board", bottom))
    d["panels"] += labelled(health_stats(bottom + 1))
    path.write_text(json.dumps(d, indent=2) + "\n")


if __name__ == "__main__":
    (OUT / "Peri - Telemetry Board.json").write_text(json.dumps(telemetry_dashboard(), indent=2) + "\n")
    add_health_to_race_engineer(OUT / "Peri - Race Engineer.json")
    add_flags(OUT / "Peri - Race Engineer.json")
    add_flags(OUT / "Peri - Race Strategy.json")
    print("written")
