"""Make a sped-up video of the car's GPS track on a map, from the board's NMEA logs.

The telemetry board writes the GPS receiver's NMEA sentences to its SD card
(YYMMDDNN.GPS, with gps_nmea_log 1 in config.txt). This reads the RMC sentences
from one or more of those files and draws, frame by frame, the car on a
satellite map with a trail of its last GPS points, and an inset with its speed,
the distance it has driven and (from the receiver's flags) the driver.

Time runs at --speedup while the car is moving and at --idle-speedup while it
is stopped or switched off, so long breaks pass quickly.

With --laps (or --lap-line), it also times laps: the lap line is where the car
first joins the circuit, found from the GPS (the circuit is the part of the map
driven fast at least 3 times), or the line given with --lap-line. Laps that
include a stop, a GPS gap or a detour are shown but marked, and never count as
the best lap. Leave both out for a road route, or any run without laps.

Driver initials come from the receiver CSV (--flags): "Driver change" flags
whose label is the driver (e.g. "SR"), and flags of any type whose label has
"driver XX" in it with XX in capitals (e.g. "driver PD out"). Add or correct
them with --driver.

With --plot (and --plot-csv), signals from a receiver CSV (the live receiver's
or hex2csv's) are plotted against time down the left of the frame, with a dot
on each line at the frame's time; the map moves right to make room.

With --dusk and --dawn (local times), the map is darker at night, fading over
half an hour around each, and a sun shows by day and a moon at night.

With --follow KM, the map is zoomed in to about KM km across and moves with
the car, kept in the middle of it (the imagery for the whole route is
downloaded first). With --plot-window MINUTES, the plots show that much time
around the frame's and scroll. With --distance-before KM (e.g. the distance
of earlier days), the distance shown is the total, with the run's own in
brackets.

With --solcast, the solar irradiance on the car's array (GTI, global tilted
irradiance, W/m²) is fetched from Solcast's historic data (estimates from
satellite images, every 5 minutes) at the middle of the route, or at LAT,LON,
or with --solcast-every KM where the car was (at the middle of each KM driven;
--solcast-split N for every KM/N, reusing the answers kept for N/2),
and plotted with the other plots. The API key is read from SOLCAST_API_KEY (in the environment or in
tools/.env); if there is none, it is asked for and saved in tools/.env.
Solcast's answers are kept with the map tiles, so it is asked only once.

usage:
    python3 tools/track_video.py GPS [GPS ...] -o OUT.mp4 [options]
    python3 tools/track_video.py GPS [GPS ...] --prefetch-only [options]   (only download, draw nothing)
examples (from the top of the repository):
    python3 tools/track_video.py /media/$USER/SDCARD/*.GPS -o run.mp4
    python3 tools/track_video.py data/from_car -o test.mp4 --laps \\
        --flags session-logs/csv/telem-received-2026-12-16-105218.csv \\
        --title "Peri - test track, 16 December 2026"
    python3 tools/track_video.py data/from_car -o test.mp4 --laps --preview 14:44:10
    python3 tools/track_video.py data/from_car -o test.mp4 --plot-csv run.csv \\
        --plot "Velocity.VehicleVelocity*3.6=Vehicle speed (km/h)" --plot "PackParameters.PackSoc=Pack SOC (%)"
    python3 tools/track_video.py day2.GPS -o day2.mp4 --follow 1.5 --plot-window 60 --distance-before 537.8 \\
        --plot-csv day2.csv --plot "Velocity.VehicleVelocity*3.6=Vehicle speed (km/h)"
    python3 tools/track_video.py race.GPS -o race.mp4 --dusk 20:18 --dawn 06:48 --solcast
    python3 tools/track_video.py day2.GPS --follow 1.5 --solcast --solcast-every 60 --prefetch-only

Needs ffmpeg on the PATH, and Pillow and matplotlib (tools/requirements.txt).
Map imagery is downloaded once from Esri World Imagery and cached (--tile-cache).
See tools/README.md.
"""

import argparse
import bisect
import collections
import datetime as dt
import functools
import getpass
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

UTC = dt.timezone.utc
TILE_URL = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
TILE_CREDIT = "Imagery © Esri, Maxar, Earthstar Geographics"
USER_AGENT = "Telemetry2021-track-video/1.0"
MOVING_KMH = 2.0      # faster than this counts as moving (GPS jitter at standstill is below it)
GPS_GAP_S = 5.0       # fixes further apart than this are not joined up (board or GPS off)
DRIVER_LABEL_MAX = 6  # longest "Driver change" label taken as the driver's initials
TWILIGHT_S = 30 * 60  # with --dusk/--dawn, the map darkens or brightens over this long, centred on each
NIGHT_RGB = (0.5, 0.55, 0.72)   # the map at night: dimmer, and bluer
ENV_FILE = Path(__file__).resolve().parent / ".env"   # tools/.env (ignored by git): the Solcast API key
SOLCAST_URL = "https://api.solcast.com.au/data/historic/radiation_and_weather"
SOLCAST_LABEL = "Solar irradiance (GTI, W/m²)"
SOLCAST_STEP_S = 300             # Solcast values every 5 minutes, each the mean over the 5 minutes to its time
SOLCAST_MAX_DAYS = 31            # the most Solcast's historic data gives in one request
SOLCAST_COLOUR = "#ffc832"


# ---------------------------------------------------------------- GPS


class Fix(collections.namedtuple("Fix", "t lat lon kmh course")):
    """One GPS fix: time (UTC datetime), position (degrees), speed (km/h), course (degrees)."""


def nmea_checksum_ok(line):
    """True if the sentence has a checksum and it matches."""
    if not line.startswith("$") or "*" not in line:
        return False
    body, cs = line[1:].split("*", 1)
    return format(functools.reduce(lambda a, c: a ^ ord(c), body, 0), "02X") == cs[:2].upper()


def parse_rmc(line):
    """A Fix from an RMC sentence ($GPRMC, $GNRMC, ...) with a valid fix, else None."""
    line = line.strip()
    if line[3:6] != "RMC" or not nmea_checksum_ok(line):
        return None
    f = line.split("*")[0].split(",")
    if len(f) < 10 or f[2] != "A" or len(f[1]) < 6 or len(f[9]) != 6 or not f[3] or not f[5]:
        return None
    try:
        t = dt.datetime.strptime(f[9] + f[1][:6], "%d%m%y%H%M%S").replace(tzinfo=UTC)
        if len(f[1]) > 7:
            t += dt.timedelta(seconds=float("0" + f[1][6:]))
        lat = int(f[3][:2]) + float(f[3][2:]) / 60
        lon = int(f[5][:3]) + float(f[5][3:]) / 60
        kmh = float(f[7] or 0) * 1.852
        course = float(f[8] or 0)
    except ValueError:
        return None
    return Fix(t, -lat if f[4] == "S" else lat, -lon if f[6] == "W" else lon, kmh, course)


def gps_files(paths):
    """The .GPS files named, and those in any directories named, in order."""
    out = []
    for p in map(Path, paths):
        if p.is_dir():
            out += sorted(q for q in p.iterdir() if q.suffix.upper() == ".GPS")
        elif p.exists():
            out.append(p)
        else:
            sys.exit(f"track_video: no such file or directory: {p}")
    return out


def read_fixes(files):
    """Every valid RMC fix in the files, sorted by time, at most one each half second."""
    fixes = []
    for p in files:
        with open(p, errors="replace") as fh:
            fixes += filter(None, map(parse_rmc, fh))
    fixes.sort(key=lambda x: x.t)
    out = []
    for x in fixes:
        if not out or (x.t - out[-1].t).total_seconds() >= 0.5:
            out.append(x)
    return out


def dist_m(a, b):
    """Distance in metres between two fixes (equirectangular: fine for the few metres between fixes)."""
    k = 111320.0
    return math.hypot((a.lat - b.lat) * k, (a.lon - b.lon) * k * math.cos(math.radians((a.lat + b.lat) / 2)))


def cumulative_m(fixes):
    """Distance driven (m) up to each fix: moves between fixes less than GPS_GAP_S apart, while moving."""
    out = [0.0]
    for p, q in zip(fixes, fixes[1:]):
        moved = (q.t - p.t).total_seconds() < GPS_GAP_S and q.kmh > 1
        out.append(out[-1] + (dist_m(p, q) if moved else 0.0))
    return out


# ---------------------------------------------------------------- drivers


def read_flags(csv_paths):
    """[(time, type, label)] of the laptop's flags in the receiver CSV files."""
    import csv
    out = []
    for p in csv_paths:
        with open(p, newline="") as fh:
            for row in csv.reader(fh):
                if len(row) < 4 or row[1:3] != ["Laptop", "Flag"]:
                    continue
                body = dict(kv.split("=", 1) for kv in row[3].split(",") if "=" in kv)
                t = dt.datetime.fromisoformat(row[0])
                t = t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)   # no offset: UTC, never the computer's zone
                out.append((t, body.get("Type", ""), body.get("Label", "")))
    return sorted(out)


def drivers_from_flags(flags):
    """[(time, initials)] for each driver change found in the flags."""
    import re
    out = []
    for t, typ, label in flags:
        label = label.strip()
        m = re.search(r"\bdriver ([A-Z]{2,4})\b", label, re.IGNORECASE)
        if typ == "Driver change" and label and len(label) <= DRIVER_LABEL_MAX and " " not in label:
            out.append((t, label.upper()))
        elif m and m.group(1).isupper():
            out.append((t, m.group(1)))
    return out


def parse_driver_option(text, day, utc_offset):
    """--driver HH:MM[:SS]=XX (local time on the run's first day) -> (UTC datetime, XX)."""
    when, _, name = text.partition("=")
    if not name:
        raise argparse.ArgumentTypeError(f"--driver {text}: expected TIME=INITIALS, e.g. 13:10=PD")
    return local_time(when, day, utc_offset), name.strip()


# ---------------------------------------------------------------- laps


def grid_cell(lat, lon, cell_m=10):
    return round(lat * 111320 / cell_m), round(lon * 111320 * math.cos(math.radians(lat)) / cell_m)


def circuit_cells(fixes, cell_m=10, fast_kmh=30, min_passes=3):
    """The grid cells (about cell_m square) driven through at fast_kmh or more at least
    min_passes times: the circuit. Paddocks and pit lanes are driven slower."""
    n = collections.Counter(grid_cell(x.lat, x.lon, cell_m) for x in fixes if x.kmh >= fast_kmh)
    return {c for c, k in n.items() if k >= min_passes}


def track_entry(fixes, fast_kmh=30):
    """(lat, lon, heading) where the car first joins the circuit, or None if there is no circuit.
    The heading is the direction of the fast laps there (the car may still be turning onto it)."""
    cells = circuit_cells(fixes, fast_kmh=fast_kmh)
    for x in fixes:
        c = grid_cell(x.lat, x.lon)
        if x.kmh > 8 and c in cells:
            laps_here = [math.radians(f.course) for f in fixes if f.kmh >= fast_kmh and grid_cell(f.lat, f.lon) == c]
            heading = math.degrees(math.atan2(sum(map(math.sin, laps_here)), sum(map(math.cos, laps_here)))) % 360
            return x.lat, x.lon, heading
    return None


def gate_crossings(fixes, gate, half_width_m=30):
    """Times (interpolated between fixes) when the car crosses the lap line in its direction."""
    lat0, lon0, heading = gate
    ux, uy = math.sin(math.radians(heading)), math.cos(math.radians(heading))
    k = 111320.0
    out, prev = [], None
    for x in fixes:
        ex, ny = (x.lon - lon0) * k * math.cos(math.radians(lat0)), (x.lat - lat0) * k
        along, across = ex * ux + ny * uy, -ex * uy + ny * ux
        if prev and prev[1] < 0 <= along and abs(across) < half_width_m and (x.t - prev[0]).total_seconds() < GPS_GAP_S:
            out.append(prev[0] + (x.t - prev[0]) * (-prev[1] / (along - prev[1])))
        prev = (x.t, along)
    return out


Lap = collections.namedtuple("Lap", "n start end secs metres stopped_s clean")


def laps(fixes, crossings):
    """A Lap between each pair of crossings. A lap is clean if it has no GPS gap, under 10 s
    stopped, and its length is within 10% of the median lap (so no detour to the paddock)."""
    rows = []
    for a, b in zip(crossings, crossings[1:]):
        seg = fixes[bisect.bisect_left([x.t for x in fixes], a):]
        seg = [x for x in seg if x.t <= b]
        pairs = list(zip(seg, seg[1:]))
        metres = sum(dist_m(p, q) for p, q in pairs if (q.t - p.t).total_seconds() < GPS_GAP_S)
        stopped = sum((q.t - p.t).total_seconds() for p, q in pairs if p.kmh < 3)
        gap = max(((q.t - p.t).total_seconds() for p, q in pairs), default=0)
        rows.append((a, b, (b - a).total_seconds(), metres, stopped, gap))
    if not rows:
        return []
    med = statistics.median(r[3] for r in rows)
    return [Lap(k + 1, a, b, s, m, st, gap < GPS_GAP_S and st < 10 and abs(m - med) < 0.1 * med)
            for k, (a, b, s, m, st, gap) in enumerate(rows)]


def fmt_lap(secs):
    return f"{int(secs // 60)}:{secs % 60:04.1f}"


# ---------------------------------------------------------------- map


def world_px(lat, lon, z):
    """Web Mercator pixel coordinates at zoom z."""
    n = 256 * 2 ** z
    lat = max(min(lat, 85.0), -85.0)
    y = (1 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2 * n
    return (lon + 180) / 360 * n, y


def get_tile(z, x, y, cache):
    from PIL import Image
    p = Path(cache) / f"{z}_{x}_{y}.jpg"
    if not p.exists():
        req = urllib.request.Request(TILE_URL.format(z=z, x=x, y=y), headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        time.sleep(0.1)
    return Image.open(p).convert("RGB")


class MapView:
    """The map image for the frame, and lat/lon -> frame pixel conversion."""

    def __init__(self, fixes, size, imagery, cache, margin=1.15, region=None):
        """The run is fitted into the columns region = (left, right) of the frame (default: all
        of it); the imagery still fills the whole frame."""
        from PIL import Image, ImageEnhance
        W, H = size
        left, right = region or (0, W)
        Wr = right - left
        z0 = [world_px(x.lat, x.lon, 0) for x in fixes]
        span_x = max(p[0] for p in z0) - min(p[0] for p in z0)
        span_y = max(p[1] for p in z0) - min(p[1] for p in z0)
        # the world-pixel box at zoom 0 that fits the whole run, with the region's shape
        box_w = max(span_x * margin, span_y * margin * Wr / H, 1e-9)
        # zoom: the closest whose pixels are at least as fine as the region's
        self.z = max(1, min(18, math.ceil(math.log2(Wr / (box_w * 256) * 256))))
        s = 2 ** self.z
        self.scale = Wr / (box_w * s)
        cx = (max(p[0] for p in z0) + min(p[0] for p in z0)) / 2 * s
        cy = (max(p[1] for p in z0) + min(p[1] for p in z0)) / 2 * s
        self.x0, self.y0 = cx - (left + right) / 2 / self.scale, cy - H / 2 / self.scale
        box_w, box_h = W / self.scale / s, H / self.scale / s        # the whole frame
        if imagery:
            tx0, ty0 = int(self.x0 // 256), int(self.y0 // 256)
            tx1, ty1 = int((self.x0 + box_w * s) // 256), int((self.y0 + box_h * s) // 256)
            n = 2 ** self.z
            img = Image.new("RGB", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256), (20, 24, 30))
            for tx in range(tx0, tx1 + 1):
                for ty in range(max(ty0, 0), min(ty1, n - 1) + 1):
                    img.paste(get_tile(self.z, tx % n, ty, cache), ((tx - tx0) * 256, (ty - ty0) * 256))
            ox, oy = self.x0 - tx0 * 256, self.y0 - ty0 * 256
            img = img.crop((round(ox), round(oy), round(ox + box_w * s), round(oy + box_h * s))).resize((W, H), Image.LANCZOS)
            self.image = ImageEnhance.Brightness(ImageEnhance.Color(img).enhance(0.7)).enhance(0.75)
        else:
            self.image = Image.new("RGB", (W, H), (24, 28, 36))

    def px(self, lat, lon):
        x, y = world_px(lat, lon, self.z)
        return (x - self.x0) * self.scale, (y - self.y0) * self.scale


class FollowMap:
    """Imagery around the car, moved with it: centre() puts (lat, lon) at the middle of the
    columns region = (left, right) of the frame (default: all of it) and image() is the frame's
    map. The zoom is the map zoom level that shows closest to km across the region, at the
    imagery's own pixels. The imagery fills the whole frame, behind the plots too."""

    def __init__(self, fixes, size, imagery, cache, km, region=None):
        self.W, self.H = size
        left, right = region or (0, self.W)
        self.cx, self.cy = (left + right) / 2, self.H / 2
        lat = statistics.median(x.lat for x in fixes)
        m0 = 156543.03392 * math.cos(math.radians(lat))       # metres per pixel at zoom 0
        self.z = max(1, min(18, round(math.log2(m0 * (right - left) / (km * 1000)))))
        self.km = m0 / 2 ** self.z * (right - left) / 1000    # what the region shows across
        self.scale = 1.0
        self.imagery, self.cache = imagery, cache
        self.tiles = collections.OrderedDict()                # (x, y) -> tile image, most recent last
        self.x0 = self.y0 = 0

    def centre(self, lat, lon):
        x, y = world_px(lat, lon, self.z)
        self.x0, self.y0 = round(x - self.cx), round(y - self.cy)

    def px(self, lat, lon):
        x, y = world_px(lat, lon, self.z)
        return x - self.x0, y - self.y0

    def _tiles_in_view(self, x0, y0):
        return [(tx, ty) for tx in range(x0 // 256, (x0 + self.W - 1) // 256 + 1)
                for ty in range(y0 // 256, (y0 + self.H - 1) // 256 + 1)]

    def _tile(self, tx, ty):
        from PIL import Image, ImageEnhance
        img = self.tiles.get((tx, ty))
        if img is None:
            n = 2 ** self.z
            if 0 <= ty < n:
                img = get_tile(self.z, tx % n, ty, self.cache)
                img = ImageEnhance.Brightness(ImageEnhance.Color(img).enhance(0.7)).enhance(0.75)
            else:
                img = Image.new("RGB", (256, 256), (20, 24, 30))
            self.tiles[(tx, ty)] = img
            if len(self.tiles) > 600:
                self.tiles.popitem(last=False)
        else:
            self.tiles.move_to_end((tx, ty))
        return img

    def prefetch(self, points, threads=4):
        """Download (into the cache) every tile the frames centred on points (lat, lon) need."""
        import concurrent.futures
        if not self.imagery:
            return
        need = set()
        for lat, lon in points:
            self.centre(lat, lon)
            need.update(self._tiles_in_view(self.x0, self.y0))
        n = 2 ** self.z
        todo = [(tx % n, ty) for tx, ty in need if 0 <= ty < n
                and not (Path(self.cache) / f"{self.z}_{tx % n}_{ty}.jpg").exists()]
        print(f"map: zoom {self.z}, {self.km:.2f} km across the map, {len(need)} tiles, {len(todo)} to download",
              flush=True)
        with concurrent.futures.ThreadPoolExecutor(threads) as pool:
            for j, _ in enumerate(pool.map(lambda xy: get_tile(self.z, xy[0], xy[1], self.cache), todo)):
                if j % 1000 == 999:
                    print(f"  {j + 1}/{len(todo)} tiles", flush=True)

    def image(self):
        from PIL import Image
        img = Image.new("RGB", (self.W, self.H), (20, 24, 30) if self.imagery else (24, 28, 36))
        if self.imagery:
            for tx, ty in self._tiles_in_view(self.x0, self.y0):
                img.paste(self._tile(tx, ty), (tx * 256 - self.x0, ty * 256 - self.y0))
        return img


# ---------------------------------------------------------------- plots


PlotSpec = collections.namedtuple("PlotSpec", "message signal factor label")


def parse_plot_spec(text):
    """--plot [MESSAGE.]SIGNAL[*FACTOR][=LABEL] -> PlotSpec, e.g.
    "Velocity.VehicleVelocity*3.6=Vehicle speed (km/h)"."""
    what, _, label = text.partition("=")
    what, star, factor = what.partition("*")
    message, _, signal = what.strip().rpartition(".")
    try:
        f = float(factor) if star else 1.0
    except ValueError:
        f = None
    if not signal or f is None:
        raise argparse.ArgumentTypeError(
            f"--plot {text}: expected [MESSAGE.]SIGNAL[*FACTOR][=LABEL], e.g. 'Velocity.VehicleVelocity*3.6=Speed (km/h)'")
    return PlotSpec(message or None, signal, f, label.strip() or signal + (f" x {factor.strip()}" if star else ""))


@functools.lru_cache(maxsize=64)
def _day_start(ddmmyyyy):
    return dt.datetime.strptime(ddmmyyyy, "%d/%m/%Y").replace(tzinfo=UTC).timestamp()


def csv_time(text):
    """Seconds since 1970 from a CSV time: hex2csv's DD/MM/YYYY HH:MM:SS.ffffff, or ISO 8601 (the
    live receiver's, with its UTC offset). A time without an offset is UTC."""
    if len(text) >= 19 and text[2] == "/" and text[5] == "/":
        return _day_start(text[:10]) + int(text[11:13]) * 3600 + int(text[14:16]) * 60 + float(text[17:])
    t = dt.datetime.fromisoformat(text)
    return (t.replace(tzinfo=UTC) if t.tzinfo is None else t).timestamp()


class Series:
    """One line, or set of dots, on a plot: times (seconds since 1970, UTC) and values."""

    def __init__(self, t, v, style="line", colour="#4da3ff", legend=None):
        import numpy as np
        t, v = np.asarray(t, dtype=float), np.asarray(v, dtype=float)
        o = np.argsort(t, kind="stable")
        self.t, self.v = t[o], v[o]
        self.style, self.colour, self.legend = style, colour, legend
        # samples further apart than this are not joined up (the device was off)
        self.gap_s = max(GPS_GAP_S, 10 * float(np.median(np.diff(self.t)))) if len(t) > 1 else GPS_GAP_S

    def at(self, t):
        """The value at t (seconds since 1970), or None if there is none in the gap_s before it."""
        import numpy as np
        j = int(np.searchsorted(self.t, t, side="right")) - 1
        return None if j < 0 or t - self.t[j] > self.gap_s else float(self.v[j])


class Plot:
    """One of the stacked plots: a label and its series. The dot follows the first series."""

    def __init__(self, label, series):
        self.label, self.series = label, list(series)


def read_plots(csv_paths, specs):
    """A Plot for each PlotSpec, from receiver CSV files: the live receiver's (time, source,
    item, "name=value,...") or hex2csv's (time, item, source, name, value, name, value, ...)."""
    import csv
    want = collections.defaultdict(list)                 # signal -> indices into specs
    for j, s in enumerate(specs):
        want[s.signal].append(j)
    messages = None if any(s.message is None for s in specs) else {s.message for s in specs}
    t_out, v_out = [[] for _ in specs], [[] for _ in specs]
    for p in csv_paths:
        with open(p, newline="") as fh:
            for row in csv.reader(fh):
                if len(row) < 5:
                    continue
                live = "=" in row[3]
                message = row[2] if live else row[1]
                if messages is not None and message not in messages:
                    continue
                pairs = (kv.split("=", 1) for kv in row[3].split(",") if "=" in kv) if live else zip(row[3:19:2], row[4:20:2])
                t = None
                for name, value in pairs:
                    for j in want.get(name, ()):
                        if specs[j].message not in (None, message):
                            continue
                        try:
                            x = float(value)
                            t = csv_time(row[0]) if t is None else t
                        except ValueError:
                            continue
                        t_out[j].append(t)
                        v_out[j].append(x * specs[j].factor)
    return [Plot(s.label, [Series(t, v)]) for s, t, v in zip(specs, t_out, v_out)]


def envelope(t, v, t0, t1, bins, gap_s):
    """The series between t0 and t1 cut down to its lowest and highest value in each of `bins`
    slices of time, so that it draws as the whole series would; NaN where it has a gap."""
    import numpy as np
    s = (t >= t0) & (t <= t1) & np.isfinite(v)
    t, v = t[s], v[s]
    if len(t) == 0:
        return t, v
    seg = np.concatenate([[0], np.cumsum(np.diff(t) > gap_s)])
    b = np.minimum(((t - t0) / max(t1 - t0, 1e-9) * bins).astype(np.int64), bins - 1)
    key = seg * (bins + 1) + b
    start = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
    end = np.r_[start[1:], len(t)] - 1
    xs = np.column_stack([t[start], t[end]]).ravel()
    ys = np.column_stack([np.minimum.reduceat(v, start), np.maximum.reduceat(v, start)]).ravel()
    brk = 2 * (np.flatnonzero(np.diff(seg[start])) + 1)    # where a new segment starts
    return np.insert(xs, brk, xs[brk - 1]), np.insert(ys, brk, np.nan)


def tick_minutes(window_s):
    """Minutes between the time labels of a window_s-second plot: about 6 across it."""
    for m in (1, 2, 5, 10, 15, 20, 30, 60, 120, 180, 360, 720):
        if m * 60 * 6 >= window_s:
            return m
    return 1440


class PlotPanel:
    """The plots, stacked in a panel down the left of the frame against the video's time
    (local), drawn once; image_at() is the panel at a frame's time and dot() marks each plot's
    value there. With window_s (shorter than the plots' time), the time axis shows window_s
    around the frame's time (the frame's time in the middle, except near the ends) and scrolls."""

    def __init__(self, plots, t0, t1, box, utc_offset, k, window_s=None):
        import matplotlib.dates as mdates
        import matplotlib.ticker as mticker
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        from matplotlib.lines import Line2D
        from PIL import Image
        self.plots, (self.x, self.y, w, h) = plots, box
        pt = 72 / 100                                         # points per pixel at 100 dpi
        a, b = t0.timestamp(), t1.timestamp()
        self.a, self.b = a, b
        self.window = window_s if window_s and b - a > window_s else max(b - a, 1e-9)
        left, right = 56 * k, 16 * k                          # the axes' margins in the panel
        self.left, self.data_w = left, w - left - right
        self.wide_w = self.data_w * (b - a) / self.window     # the whole time axis, in pixels
        legend = {}
        for p in plots:
            for s in p.series:
                if s.legend and s.legend not in legend:
                    legend[s.legend] = (Line2D([], [], color=s.colour, lw=2 * k) if s.style == "line" else
                                        Line2D([], [], color=s.colour, ls="", marker="o", ms=6 * k))
        top = (80 if legend else 40) * k                      # the legend, and the first plot's title
        vert = dict(top=1 - top / h, bottom=34 * k / h, hspace=36 * k / ((h - top - 34 * k) / len(plots)))
        tz = dt.timezone(dt.timedelta(hours=utc_offset))
        light, faint = (0.85, 0.85, 0.85), (1, 1, 1, 0.35)

        def figure(width):
            fig = Figure(figsize=(width / 100, h / 100), dpi=100)
            FigureCanvasAgg(fig)
            fig.patch.set_alpha(0)
            return fig

        def image(fig):
            fig.canvas.draw()
            return Image.frombuffer("RGBA", fig.canvas.get_width_height(), fig.canvas.buffer_rgba(), "raw", "RGBA", 0, 1)

        # the data, the time axis and the y grid, over the whole time, as wide as the window
        # scaled up; no y labels (they stay put, on the overlay)
        wide_px = max(int(math.ceil(self.wide_w)), 1)
        fig = figure(wide_px)
        fig.subplots_adjust(left=0, right=1, **vert)
        axes = fig.subplots(len(plots), 1, sharex=True, squeeze=False)[:, 0]
        for ax, p in zip(axes, plots):
            ax.set_facecolor((0, 0, 0, 0))
            for name, side in ax.spines.items():
                side.set_color(faint)
                side.set_visible(name in ("top", "bottom"))
            ax.tick_params(colors=light, labelsize=14 * k * pt, length=4 * k, width=k, labelleft=False, left=False)
            ax.grid(axis="y", color=(1, 1, 1, 0.12), lw=k)
            bins = max(int(wide_px * 2), 100)
            for s in p.series:
                if s.style == "line":
                    xs, ys = envelope(s.t, s.v, a, b, bins, s.gap_s)
                    ax.plot(xs / 86400, ys, color=s.colour, lw=1.0 * k, solid_joinstyle="miter")
                else:
                    sel = (s.t >= a) & (s.t <= b)
                    step = max(int(sel.sum()) // int(40000 * self.wide_w / self.data_w), 1)
                    ax.plot(s.t[sel][::step] / 86400, s.v[sel][::step], ".", color=s.colour, ms=2.2 * k, mew=0)
            ax.set_xlim(a / 86400, b / 86400)
            if not any(len(s.t) for s in p.series):
                ax.set_ylim(0, 1)
        if self.window < b - a:
            m = tick_minutes(self.window)
            loc = (mdates.MinuteLocator(byminute=range(0, 60, m), tz=tz) if m < 60 else
                   mdates.HourLocator(byhour=range(0, 24, m // 60), tz=tz))
        else:
            loc = mdates.AutoDateLocator(tz=tz, minticks=3, maxticks=7)
        axes[-1].xaxis.set_major_locator(loc)
        axes[-1].xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=tz))
        self.wide = image(fig)

        # what stays put: the titles, the legend, the y axes and their labels
        over = figure(w)
        over.subplots_adjust(left=left / w, right=1 - right / w, **vert)
        oaxes = over.subplots(len(plots), 1, squeeze=False)[:, 0]
        for ax, wa, p in zip(oaxes, axes, plots):
            ax.set_facecolor((0, 0, 0, 0))
            for name, side in ax.spines.items():
                side.set_color(faint)
                side.set_visible(name in ("left", "right"))
            ax.set_ylim(wa.get_ylim())
            ax.yaxis.set_major_locator(mticker.FixedLocator(wa.get_yticks()))
            ax.set_ylim(wa.get_ylim())
            ax.set_xticks([])
            ax.tick_params(colors=light, labelsize=14 * k * pt, length=4 * k, width=k)
            ax.set_title(p.label, loc="left", color=(150 / 255, 200 / 255, 1), fontsize=17 * k * pt,
                         fontweight="bold", pad=4 * k)
        if legend:
            over.legend(list(legend.values()), list(legend.keys()), loc="upper center", ncol=len(legend), frameon=False,
                        fontsize=15 * k * pt, labelcolor="white", bbox_to_anchor=(0.5, 1 - 6 * k / h))
        self.overlay = image(over)
        self.axes = []
        for ax in oaxes:                                       # values -> frame pixels, for the dots
            e = ax.get_window_extent()
            y0, y1 = ax.get_ylim()
            self.axes.append((self.y + h - e.y0, e.height, y0, y1))
        self.r = 6 * k
        self._cache = (None, None)

    def start(self, ts):
        """The time (seconds since 1970) at the left of the plots at time ts."""
        return min(max(ts - self.window / 2, self.a), self.b - self.window)

    def image_at(self, ts):
        """The panel (RGBA, the box's size) at time ts (seconds since 1970)."""
        from PIL import Image
        off = round((self.start(ts) - self.a) / (self.b - self.a) * self.wide_w) if self.b > self.a else 0
        if self._cache[0] != off:
            img = Image.new("RGBA", self.overlay.size, (0, 0, 0, 0))
            img.paste(self.wide.crop((off, 0, off + round(self.data_w), self.wide.height)), (round(self.left), 0))
            img.alpha_composite(self.overlay)
            self._cache = (off, img)
        return self._cache[1]

    def dot(self, d, t):
        """Draw each plot's dot at time t (UTC datetime) with the ImageDraw d."""
        ts = t.timestamp()
        x = self.x + self.left + (ts - self.start(ts)) / self.window * self.data_w
        for p, (py, ph, y0, y1) in zip(self.plots, self.axes):
            v = p.series[0].at(ts) if p.series else None
            if v is None or not (y0 <= v <= y1 or y1 <= v <= y0):
                continue
            y = py - (v - y0) / (y1 - y0) * ph
            r = self.r
            d.ellipse([x - r, y - r, x + r, y + r], fill=p.series[0].colour, outline="white", width=max(1, round(r / 3)))


# ---------------------------------------------------------------- video


def local_time(text, day, utc_offset):
    """HH:MM[:SS] local time on `day` -> UTC datetime."""
    tz = dt.timezone(dt.timedelta(hours=utc_offset))
    return dt.datetime.combine(day, dt.time.fromisoformat(text), tz).astimezone(UTC)


def tz_name(utc_offset):
    if utc_offset == 0:
        return "UTC"
    h, m = divmod(abs(round(utc_offset * 60)), 60)
    return f"UTC{'+' if utc_offset > 0 else '-'}{h}" + (f":{m:02d}" if m else "")


def darkness(t, dusk, dawn, utc_offset):
    """How dark the map is at t (UTC datetime): 0 by day, 1 by night (from dusk to dawn, local
    times of day in seconds), changing over TWILIGHT_S centred on each."""
    local = t.astimezone(dt.timezone(dt.timedelta(hours=utc_offset)))
    s = local.hour * 3600 + local.minute * 60 + local.second + local.microsecond / 1e6
    after_dusk = (s - dusk + 43200) % 86400 - 43200            # -12 h to 12 h
    after_dawn = (s - dawn + 43200) % 86400 - 43200
    if abs(after_dusk) < TWILIGHT_S / 2:
        return 0.5 + after_dusk / TWILIGHT_S
    if abs(after_dawn) < TWILIGHT_S / 2:
        return 0.5 - after_dawn / TWILIGHT_S
    return 1.0 if (s - dusk) % 86400 < (dawn - dusk) % 86400 else 0.0


def time_of_day(text):
    """HH:MM[:SS] -> seconds since midnight."""
    t = dt.time.fromisoformat(text)
    return t.hour * 3600 + t.minute * 60 + t.second


def frame_times(fixes, step_moving, step_idle):
    """[(time, real seconds per frame)]: step_moving while the car moves, else step_idle."""
    times = [x.t for x in fixes]
    t, end, out = times[0], times[-1], []
    while t <= end:
        i = bisect.bisect_right(times, t)
        soon = any(x.kmh > MOVING_KMH for x in fixes[i:i + 50] if (x.t - t).total_seconds() <= step_idle)
        just = i and fixes[i - 1].kmh > MOVING_KMH and (t - times[i - 1]).total_seconds() < 3
        step = step_moving if soon or just else step_idle
        out.append((t, step))
        t += dt.timedelta(seconds=step)
    return out


def font_path(name):
    import matplotlib
    return str(Path(matplotlib.get_data_path()) / "fonts" / "ttf" / name)


PANEL_W = 430                    # the info panels' width (in 1080-line units)


def plot_layout(size):
    """(plot panel box in pixels, the map's region (left, right) in pixels) for a frame of `size`
    with plots: the plots down the left, the info panels down the right, the map between."""
    W, H = size
    k = H / 1080
    w = round(0.3 * W)
    return (round(24 * k), round(24 * k), w, H - round(48 * k)), (w + 48 * k, W - (PANEL_W + 48) * k)


class Renderer:
    def __init__(self, fixes, view, args, drivers, lap_rows, crossings, gate, plots=None, t_range=None,
                 fix_colours=None):
        """fix_colours, if given: (an RGB colour for each fix, [(colour, label), ...] for a key)."""
        from PIL import Image, ImageDraw, ImageFont
        self.fx, self.times, self.cum = fixes, [x.t for x in fixes], cumulative_m(fixes)
        self.view, self.args, self.drivers = view, args, sorted(drivers)
        self.laps, self.crossings, self.gate = lap_rows, crossings, gate
        self.follow = isinstance(view, FollowMap)
        self.fix_rgb, self.fix_key = fix_colours or (None, [])
        self.W, self.H = args.size
        self.k = self.H / 1080       # layout is drawn for 1080 lines and scaled
        self.fonts = {}
        self.ImageFont = ImageFont
        # the info panels: top left, or down the right with plots on the left
        self.plot_panel, self.info_x, self.info_y, self.title_x = None, 24, 24, self.W / 2
        self.panel_layer = None
        if plots:
            box, (left, right) = plot_layout((self.W, self.H))
            self.plot_panel = PlotPanel(plots, *t_range, box, args.utc_offset, self.k,
                                        args.plot_window * 60 if args.plot_window else None)
            x, y, w, h = box
            layer = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
            self.panel(ImageDraw.Draw(layer), x / self.k, y / self.k, w / self.k, h / self.k, alpha=235)
            self.panel_box = layer.getbbox()
            self.panel_layer = layer.crop(self.panel_box)
            self.info_x, self.info_y, self.title_x = self.W / self.k - PANEL_W - 24, 190, (left + right) / 2
        # the sun or moon: right of the plots, or under the clock
        self.sky_xy = ((left / self.k, 24) if plots else (self.W / self.k - 24 - 96, 190))
        self.base = self.night_base = None
        self._blend = (None, None)
        if not self.follow:
            self.base = self.decorate(view.image, gate)
            if args.dusk is not None:
                self.night_base = self.decorate(self.night(view.image), gate)

    @staticmethod
    def night(img):
        from PIL import Image
        bands = [b.point(lambda v, m=m: v * m) for b, m in zip(img.convert("RGB").split(), NIGHT_RGB)]
        return Image.merge("RGB", bands)

    def decorate(self, img, gate):
        """The map with what is drawn on it (the lap line, the imagery credit), as RGBA."""
        from PIL import ImageDraw
        img = img.convert("RGBA")
        d = ImageDraw.Draw(img)
        if gate:
            self._lap_line(d, gate)
        if self.args.map == "satellite":
            credit = TILE_CREDIT + ("; irradiance: Solcast" if self.args.solcast else "")
            d.text((self.W - 10 * self.k, self.H - 8 * self.k), credit, font=self.f(12), fill=(230, 230, 230), anchor="rd")
        return img

    def f(self, size, style=""):
        name = {"": "DejaVuSans.ttf", "bold": "DejaVuSans-Bold.ttf", "mono": "DejaVuSansMono-Bold.ttf"}[style]
        key = (round(size * self.k), name)
        if key not in self.fonts:
            self.fonts[key] = self.ImageFont.truetype(font_path(name), key[0])
        return self.fonts[key]

    def _lap_line(self, d, gate):
        lat, lon, heading = gate
        x, y = self.view.px(lat, lon)
        ux, uy = math.sin(math.radians(heading)), -math.cos(math.radians(heading))
        ax, ay = -uy, ux                                   # across the track
        half = 22 * self.k
        for j in range(-4, 4):                             # chequered line
            a = (x + ax * half * j / 4, y + ay * half * j / 4)
            b = (x + ax * half * (j + 1) / 4, y + ay * half * (j + 1) / 4)
            d.line([a, b], fill="white" if j % 2 else "black", width=round(8 * self.k))
        d.text((x + 10 * self.k, y + 18 * self.k), "Lap line", font=self.f(18, "bold"), fill="white",
               stroke_width=3, stroke_fill="black")

    def driver_at(self, t):
        names = [n for tt, n in self.drivers if tt <= t]
        return names[-1] if names else "–"

    def panel(self, d, x, y, w, h, alpha=200):
        k = self.k
        d.rounded_rectangle([x * k, y * k, (x + w) * k, (y + h) * k], 14 * k, fill=(10, 14, 22, alpha),
                            outline=(255, 255, 255, 60), width=max(1, round(2 * k)))

    def text(self, d, x, y, s, size, style="", **kw):
        d.text((x * self.k, y * self.k), s, font=self.f(size, style), **kw)

    def render(self, t, step):
        from PIL import Image, ImageDraw
        a, k, W, H = self.args, self.k, self.W, self.H
        label, value = (150, 200, 255), "white"
        i = max(bisect.bisect_right(self.times, t) - 1, 0)
        cur = self.fx[i]
        off = (t - cur.t).total_seconds() > GPS_GAP_S
        ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)

        if self.follow:
            self.view.centre(cur.lat, cur.lon)
        # trail: the last --tail fixes, older ones fainter (in their fix_colours, if given)
        j0 = max(0, i - a.tail + 1)
        tail = self.fx[j0: i + 1]
        pts = [self.view.px(x.lat, x.lon) for x in tail]
        n = len(pts)
        rgb = self.fix_rgb[j0: i + 1] if self.fix_rgb else None
        for j in range(1, n):
            if (tail[j].t - tail[j - 1].t).total_seconds() <= GPS_GAP_S:
                c = rgb[j] if rgb else (0, 220, 255)
                d.line([pts[j - 1], pts[j]], fill=(*c, int(60 + 195 * j / n)), width=max(1, round(4 * k)))
        r = (4 if rgb else 3) * k
        for j, p in enumerate(pts):
            c = rgb[j] if rgb else (255, 255, 255)
            d.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=(*c, int(80 + 175 * j / n)))
        # the car: red with a heading arrow while moving, grey when there is no GPS
        p = pts[-1]
        colour = (150, 150, 150, 255) if off else (255, 60, 60, 255)
        if not off and cur.kmh > MOVING_KMH:
            hx, hy = math.sin(math.radians(cur.course)), -math.cos(math.radians(cur.course))
            d.polygon([(p[0] + hx * 26 * k, p[1] + hy * 26 * k), (p[0] - hy * 10 * k, p[1] + hx * 10 * k),
                       (p[0] + hy * 10 * k, p[1] - hx * 10 * k)], fill=colour)
        r = 11 * k
        d.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=colour, outline="white", width=max(1, round(3 * k)))
        if self.follow and self.gate:
            self._lap_line(d, self.gate)
        if self.plot_panel:                                # the plots, over the trail
            ov.alpha_composite(self.panel_layer, self.panel_box[:2])
            ov.alpha_composite(self.plot_panel.image_at(t.timestamp()), (self.plot_panel.x, self.plot_panel.y))
        if self.fix_key:
            self._key(d)

        # top left (or right, with plots): speed, distance, driver (and the current lap)
        x0, y0 = self.info_x - 24, self.info_y - 24
        has_driver = bool(self.drivers)
        self.panel(d, x0 + 24, y0 + 24, PANEL_W, 380 if self.laps else 262)
        self.text(d, x0 + 48, y0 + 40, "SPEED (GPS)", 20, "bold", fill=label)
        self.text(d, x0 + 44, y0 + 62, f"{0 if off else cur.kmh:3.0f}", 96, "bold", fill=value)
        self.text(d, x0 + 240, y0 + 118, "km/h", 32, "bold", fill=value)
        self.text(d, x0 + 48, y0 + 190, "DISTANCE", 20, "bold", fill=label)
        if a.distance_before is None:
            self.text(d, x0 + 48, y0 + 212, f"{self.cum[i] / 1000:.1f} km", 40, "bold", fill=value)
        else:                                              # the total, and this run's own in brackets
            total = f"{a.distance_before + self.cum[i] / 1000:,.1f} km"
            self.text(d, x0 + 48, y0 + 216, total, 34, "bold", fill=value)
            w = self.f(34, "bold").getlength(total) / k
            self.text(d, x0 + 48 + w + 8, y0 + 225, f"({self.cum[i] / 1000:,.1f} km)", 24, "bold", fill=(200, 200, 200))
        if has_driver:
            self.text(d, x0 + 260, y0 + 190, "DRIVER", 20, "bold", fill=label)
            self.text(d, x0 + 260, y0 + 212, self.driver_at(t), 40, "bold", fill=(255, 220, 90))
        if self.laps:
            self._laps(d, t, x0, y0)
        if self.plot_panel:
            self.plot_panel.dot(d, t)

        # top right: clock, playback speed, state
        self.panel(d, W / k - PANEL_W - 24, 24, PANEL_W, 150)
        local = t.astimezone(dt.timezone(dt.timedelta(hours=a.utc_offset)))
        self.text(d, W / k - 430, 40, f"{local:%H:%M:%S}", 56, "mono", fill=value)
        self.text(d, W / k - 430, 106, f"{local.day} {local:%b %Y}, {tz_name(a.utc_offset)}", 20, fill=(200, 200, 200))
        state = "car off (no GPS)" if off else ("driving" if cur.kmh > MOVING_KMH else "stopped")
        fast = step > 1 / a.fps * a.speedup + 1e-9
        self.text(d, W / k - 430, 134, f"{'▶▶' if fast else '▶'} x{round(step * a.fps)}   {state}", 22, "bold",
                  fill=(255, 220, 90) if fast else (150, 255, 160))

        if a.title:
            d.text((self.title_x, 24 * k), a.title, font=self.f(30, "bold"), fill="white", anchor="mt",
                   stroke_width=max(1, round(3 * k)), stroke_fill="black")
        dark = darkness(t, a.dusk, a.dawn, a.utc_offset) if a.dusk is not None else 0.0
        if a.dusk is not None:
            self._sky(d, dark >= 0.5)
        if self.follow:
            img = self.view.image()
            if dark > 0:
                img = Image.blend(img, self.night(img), dark)
            base = self.decorate(img, None)
        else:
            base = self.base
            q = round(dark * 60) / 60                      # cache the blend: 60 steps of twilight
            if q >= 1:
                base = self.night_base
            elif q > 0:
                if self._blend[0] != q:
                    self._blend = (q, Image.blend(self.base, self.night_base, q))
                base = self._blend[1]
        return Image.alpha_composite(base, ov).convert("RGB")

    def _key(self, d):
        """The key to the trail's colours, bottom right."""
        k, n = self.k, len(self.fix_key)
        x, y = self.W / k - PANEL_W - 24, self.H / k - 40 - 24 - 34 * n
        self.panel(d, x, y, PANEL_W, 34 * n + 16)
        for j, (c, label) in enumerate(self.fix_key):
            cy = y + 25 + 34 * j
            d.ellipse([(x + 30) * k, (cy - 8) * k, (x + 46) * k, (cy + 8) * k], fill=(*c, 255))
            self.text(d, x + 60, cy - 13, label, 22, "bold", fill="white")

    def _sky(self, d, night):
        """A sun by day, a moon and stars at night, in a small panel."""
        k, (x, y) = self.k, self.sky_xy
        self.panel(d, x, y, 96, 96)
        cx, cy = (x + 48) * k, (y + 48) * k
        if night:
            r, bg = 26 * k, (10, 14, 22, 200)
            d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(240, 236, 210, 255))
            ox, oy, r2 = cx + 13 * k, cy - 9 * k, 23 * k               # the bite out of it: a crescent
            d.ellipse([ox - r2, oy - r2, ox + r2, oy + r2], fill=bg)
            for sx, sy, sr in ((28, -26, 2.5), (34, 2, 2), (14, 26, 1.8)):
                sr *= k
                d.ellipse([cx + sx * k - sr, cy + sy * k - sr, cx + sx * k + sr, cy + sy * k + sr], fill=(240, 236, 210, 255))
        else:
            r = 17 * k
            for j in range(8):
                u, v = math.cos(j * math.pi / 4), math.sin(j * math.pi / 4)
                d.line([(cx + u * 24 * k, cy + v * 24 * k), (cx + u * 36 * k, cy + v * 36 * k)],
                       fill=(255, 200, 40, 255), width=max(1, round(5 * k)))
            d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 205, 50, 255))

    def _laps(self, d, t, x0, y0):
        label, green, grey = (150, 200, 255), (120, 255, 140), (170, 170, 170)
        done = [r for r in self.laps if r.end <= t]
        started = [c for c in self.crossings if c <= t]
        clean = [r for r in done if r.clean]
        best = min(clean, key=lambda r: r.secs) if clean else None
        last = done[-1] if done else None
        self.text(d, x0 + 48, y0 + 280, "LAP", 20, "bold", fill=label)
        if started:
            self.text(d, x0 + 48, y0 + 302, f"{len(started)}  {fmt_lap((t - started[-1]).total_seconds())}", 40, "mono", fill="white")
        else:
            self.text(d, x0 + 48, y0 + 302, "–", 40, "bold", fill="white")
        self.text(d, x0 + 48, y0 + 356, "Last " + (fmt_lap(last.secs) + ("" if last.clean else "*") if last else "–"), 24, "bold", fill="white")
        who = f" {self.driver_at(best.end)}" if best and self.drivers else ""
        self.text(d, x0 + 240, y0 + 356, "Best " + (fmt_lap(best.secs) + who if best else "–"), 24, "bold", fill=green)

        # bottom left (or right): the last 6 laps
        rows = done[-6:]
        m = max(len(rows), 1)
        H = self.H / self.k
        self.panel(d, x0 + 24, H - 92 - 34 * m, PANEL_W, 34 * m + 52)
        ty = H - 34 * m - 76
        self.text(d, x0 + 48, ty, "LAPS   time" + ("      driver" if self.drivers else ""), 20, "bold", fill=label)
        if any(not r.clean for r in rows):
            self.text(d, x0 + 440, ty + 4, "* with a stop", 16, fill=grey, anchor="ra")
        for j, r in enumerate(rows):
            c = green if r is best else ("white" if r.clean else grey)
            who = f"  {self.driver_at(r.end)}" if self.drivers else ""
            self.text(d, x0 + 48, ty + 30 + 34 * j, f"{r.n:>3}  {fmt_lap(r.secs):>8}{'' if r.clean else '*'}{who}", 24, "mono", fill=c)


# ---------------------------------------------------------------- Solcast


def read_env(path=ENV_FILE):
    """{KEY: value} from a .env file ({} if there is none): KEY=value lines, # comments ignored."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    found = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() and not key.strip().startswith("#") and value.strip():
            found[key.strip()] = value.strip()
    return found


def save_env(values, path=ENV_FILE):
    """Add or change KEY=value settings in the .env file, readable only by this user."""
    merged = {**read_env(path), **values}
    lines = ["# tools/track_video.py settings. It holds the Solcast API key:",
             "# do not commit or share it (it is ignored by git)."]
    lines += [f"{k}={v}" for k, v in merged.items()]
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)                              # also if the file was already there


def solcast_key(path=ENV_FILE, ask=getpass.getpass):
    """The Solcast API key: SOLCAST_API_KEY from the environment or the .env file, or asked for
    (and then saved in the .env file)."""
    key = os.environ.get("SOLCAST_API_KEY") or read_env(path).get("SOLCAST_API_KEY")
    if key:
        return key
    try:
        key = ask("Solcast API key (from your account at solcast.com; it is saved in tools/.env): ").strip()
    except EOFError:
        key = ""
    if not key:
        sys.exit("track_video: --solcast needs a Solcast API key: set SOLCAST_API_KEY, or run again and enter it")
    save_env({"SOLCAST_API_KEY": key}, path)
    print(f"saved the Solcast API key in {path}")
    return key


def solcast_request(lat, lon, start, end, tilt, azimuth, key):
    """Solcast's historic estimates from start to end (UTC datetimes, at most 31 days apart):
    a list of {"period_end": ISO time, "gti": W/m², ...}."""
    query = urllib.parse.urlencode({
        "latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "start": f"{start:%Y-%m-%dT%H:%M:%SZ}",
        "end": f"{end:%Y-%m-%dT%H:%M:%SZ}", "period": "PT5M", "output_parameters": "gti",
        "tilt": f"{tilt:g}", "azimuth": f"{azimuth:g}", "array_type": "fixed", "format": "json"})
    req = urllib.request.Request(f"{SOLCAST_URL}?{query}", headers={
        "Authorization": f"Bearer {key}", "User-Agent": USER_AGENT, "Accept": "application/json"})
    for wait in (30, 60, 120, 240, 0):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)["estimated_actuals"]
        except urllib.error.HTTPError as e:
            if e.code != 429 or not wait:
                return solcast_failed(e)
            print(f"Solcast: too many requests; trying again in {wait} s", flush=True)
            time.sleep(wait)
        except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
            sys.exit(f"track_video: --solcast: no answer from Solcast ({e})")


def solcast_failed(e):
    """Stop with what Solcast said about a failed request (an HTTPError)."""
    why = {401: "the API key was refused: check SOLCAST_API_KEY in tools/.env",
           402: "this account's limit of requests has been reached (the requests already made are kept, "
                "so running again later carries on)",
           403: "this account is not allowed historic data for this location or time",
           429: "too many requests: over this account's allowance for now"}.get(e.code, "")
    body = e.read().decode("utf-8", "replace")[:300]
    sys.exit(f"track_video: --solcast: Solcast answered HTTP {e.code}{': ' + why if why else ''} ({body})")


def solcast_window(t0, t1):
    """The times a Solcast request for t0 to t1 (UTC datetimes) asks for: whole 5 minutes, and one
    more at each end."""
    step = dt.timedelta(seconds=SOLCAST_STEP_S)
    return (dt.datetime.fromtimestamp((t0.timestamp() // SOLCAST_STEP_S) * SOLCAST_STEP_S, UTC) - step,
            dt.datetime.fromtimestamp(-(-t1.timestamp() // SOLCAST_STEP_S) * SOLCAST_STEP_S, UTC) + step)


def solcast_cache_file(lat, lon, t0, t1, cache_dir, tilt=0.0, azimuth=0.0):
    """(the file Solcast's answer for this request is kept in, the kept answer that covers it or
    None): an answer for a longer time at the same place covers it too."""
    start, end = solcast_window(t0, t1)
    stem = f"solcast-{lat:.3f},{lon:.3f}-tilt{tilt:g}-azimuth{azimuth:g}-"
    path = Path(cache_dir) / f"{stem}{start:%Y%m%dT%H%M}-{end:%Y%m%dT%H%M}.json"
    if path.exists():
        return path, path
    for other in sorted(Path(cache_dir).glob(stem + "*.json")):
        try:
            s, e = (dt.datetime.strptime(x, "%Y%m%dT%H%M").replace(tzinfo=UTC)
                    for x in other.name[len(stem):-len(".json")].split("-"))
        except ValueError:
            continue
        if s <= start and end <= e:
            return path, other
    return path, None


def solcast_gti(lat, lon, t0, t1, cache_dir, tilt=0.0, azimuth=0.0, key=None, request=None, quiet=False):
    """A Series of the solar irradiance on an array of this tilt and azimuth (GTI, W/m²) at lat, lon,
    from t0 to t1 (UTC datetimes), each value the mean over the 5 minutes to its time. Solcast's
    answer is kept in cache_dir, so the same request (or one for less time) is only made once."""
    start, end = solcast_window(t0, t1)
    path, cached = solcast_cache_file(lat, lon, t0, t1, cache_dir, tilt, azimuth)
    if cached:
        rows = json.loads(cached.read_text())
    else:
        key = key or solcast_key()
        rows, s = [], start
        while s < end:
            e = min(s + dt.timedelta(days=SOLCAST_MAX_DAYS), end)
            if not quiet:
                print(f"Solcast: GTI at {lat:.4f},{lon:.4f}, {s:%Y-%m-%d %H:%M} to {e:%Y-%m-%d %H:%M} UTC", flush=True)
            rows += (request or solcast_request)(lat, lon, s, e, tilt, azimuth, key)
            s = e
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows))
    t = [dt.datetime.fromisoformat(r["period_end"].replace("Z", "+00:00")) for r in rows]
    keep = [(x, r["gti"]) for x, r in zip(t, rows) if r.get("gti") is not None and start <= x <= end]
    return Series([x.timestamp() for x, _ in keep], [v for _, v in keep], colour=SOLCAST_COLOUR)


def solcast_points(fixes, t0, t1, km, split=1):
    """The route from t0 to t1 (UTC datetimes) cut into stretches of about km driven (round(distance /
    km) equal ones, at least 1), the places Solcast is asked about along it, and which the car was
    nearest in each Solcast period: ([(lat, lon)], [(period end, place)]). With split 1 the places
    are the middles of the stretches, so each 5-minute period goes to the stretch the car was in
    half way through it. With split 2, 4, 8 ... they are every 1/split of a stretch from the first
    middle to the last (with 2: the middles and the ends between them), so they include those for
    split / 2 and their answers are used again."""
    fx = [x for x in fixes if t0 <= x.t <= t1] or fixes
    times, cum = [x.t for x in fx], cumulative_m(fx)
    n = max(1, round(cum[-1] / 1000 / km))
    size = max(cum[-1], 1.0) / n
    if split == 1:
        at = [(j + 0.5) * size for j in range(n)]
    else:
        at = [k / split * size for k in range(split // 2, n * split - split // 2 + 1)]
    points = [fx[min(bisect.bisect_left(cum, d), len(fx) - 1)] for d in at]
    first = (t0.timestamp() // SOLCAST_STEP_S + 1) * SOLCAST_STEP_S
    last = -(-t1.timestamp() // SOLCAST_STEP_S) * SOLCAST_STEP_S
    order = []
    for end in range(int(first), int(last) + 1, SOLCAST_STEP_S):
        mid = dt.datetime.fromtimestamp(end - SOLCAST_STEP_S / 2, UTC)
        d = cum[max(bisect.bisect_right(times, mid) - 1, 0)]
        j = bisect.bisect_left(at, d)
        if j == len(at) or (j > 0 and d - at[j - 1] < at[j] - d):   # the nearer; half way: the later
            j -= 1
        order.append((end, j))
    return [(x.lat, x.lon) for x in points], order


def solcast_requests(fixes, t0, t1, km, split=1):
    """The Solcast requests for the irradiance where the car was, as solcast_gti_along makes them:
    ([(place, lat, lon, from, to)], one for each place the car was nearest to, for the time it was
    (UTC datetimes); the order from solcast_points)."""
    points, order = solcast_points(fixes, t0, t1, km, split)
    used = collections.defaultdict(list)
    for end, j in order:
        used[j].append(end)
    return [(j, *points[j], dt.datetime.fromtimestamp(ends[0] - SOLCAST_STEP_S, UTC),
             dt.datetime.fromtimestamp(ends[-1] - SOLCAST_STEP_S, UTC)) for j, ends in sorted(used.items())], order


def solcast_gti_along(fixes, t0, t1, km, cache_dir, tilt=0.0, azimuth=0.0, key=None, request=None, split=1):
    """A Series of the solar irradiance (GTI, W/m²) where the car was: the route is cut into
    stretches of about km driven, and each 5-minute value is Solcast's for the place (see
    solcast_points) the car was nearest half way through those 5 minutes. One request per place,
    for the time the car was nearest it; each is kept in cache_dir, so a run that is stopped
    carries on where it was."""
    reqs, order = solcast_requests(fixes, t0, t1, km, split)
    print(f"Solcast: GTI every {km / split:g} km along the route: {len(reqs)} places", flush=True)
    got = {}
    for n, (j, lat, lon, a, b) in enumerate(reqs):
        got[j] = solcast_gti(lat, lon, a, b, cache_dir, tilt, azimuth, key, request, quiet=True)
        if (n + 1) % 25 == 0 or n + 1 == len(reqs):
            print(f"  {n + 1}/{len(reqs)} places", flush=True)
    t, v = [], []
    for end, j in order:
        x = got[j].at(end)
        if x is not None:
            t.append(end)
            v.append(x)
    return Series(t, v, colour=SOLCAST_COLOUR)


# ---------------------------------------------------------------- main


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Make a sped-up video of the car's GPS track on a map from the board's NMEA (.GPS) logs.")
    p.add_argument("gps", nargs="+", metavar="GPS", help=".GPS files, or directories of them (e.g. the SD card)")
    p.add_argument("-o", "--output", help="the video to write (.mp4); --preview names its PNGs after it")
    p.add_argument("--title", default="", help="text across the top of the video")
    p.add_argument("--flags", action="append", default=[], metavar="CSV", help="the receiver's CSV output, with the laptop's flags, for the driver; repeat for more files")
    p.add_argument("--driver", action="append", default=[], metavar="TIME=XX",
                   help="driver XX from TIME (HH:MM[:SS], local time on the first day); repeat as needed")
    p.add_argument("--laps", action="store_true", help="time laps, with the lap line where the car first joins the circuit")
    p.add_argument("--lap-line", metavar="LAT,LON,HEADING", help="time laps across this line instead (heading in degrees, direction of travel)")
    p.add_argument("--start", metavar="HH:MM[:SS]", help="start the video at this local time (first day)")
    p.add_argument("--end", metavar="HH:MM[:SS]", help="end the video at this local time (first day)")
    p.add_argument("--utc-offset", type=float, default=0.0, metavar="HOURS", help="show local time at UTC + HOURS (default 0: UTC)")
    p.add_argument("--speedup", type=float, default=30, help="playback speed while the car moves (default 30)")
    p.add_argument("--idle-speedup", type=float, default=600, help="playback speed while it is stopped or off (default 600)")
    p.add_argument("--tail", type=int, default=100, help="GPS points in the trail (default 100)")
    p.add_argument("--fps", type=int, default=30, help="frames per second (default 30)")
    p.add_argument("--size", default="1920x1080", help="video size WIDTHxHEIGHT (default 1920x1080)")
    p.add_argument("--map", choices=["satellite", "none"], default="satellite", help="background: satellite imagery or plain (default satellite)")
    p.add_argument("--tile-cache", default=str(Path.home() / ".cache" / "telemetry-track-video"),
                   help="where downloaded map tiles are kept (default ~/.cache/telemetry-track-video)")
    p.add_argument("--preview", nargs="+", metavar="HH:MM:SS", help="only write PNG frames at these local times")
    p.add_argument("--prefetch-only", action="store_true",
                   help="only download what the video (or the --preview frames) needs into --tile-cache: the map "
                        "imagery and, with --solcast, Solcast's irradiance; nothing is drawn, so -o is not needed "
                        "and --plot-csv is not read")
    p.add_argument("--plot", action="append", default=[], type=parse_plot_spec, metavar="[MESSAGE.]SIGNAL[*FACTOR][=LABEL]",
                   help="plot this signal from --plot-csv down the left of the frame, times FACTOR, titled LABEL, "
                        "e.g. 'Velocity.VehicleVelocity*3.6=Vehicle speed (km/h)'; repeat for more plots (top first)")
    p.add_argument("--plot-csv", action="append", default=[], metavar="CSV",
                   help="receiver CSV output (live, or from hex2csv.py) with the --plot signals; repeat for more files")
    p.add_argument("--dusk", metavar="HH:MM[:SS]", help="night from this local time (e.g. the end of civil twilight): "
                   "the map darkens and a moon shows; needs --dawn")
    p.add_argument("--dawn", metavar="HH:MM[:SS]", help="day from this local time (e.g. the start of civil twilight): "
                   "the map brightens and a sun shows; needs --dusk")
    p.add_argument("--follow", type=float, metavar="KM",
                   help="zoom in to about KM km across the map (the nearest map zoom level) and move the map with "
                        "the car, kept in the middle")
    p.add_argument("--plot-window", type=float, metavar="MINUTES",
                   help="the plots show MINUTES around the frame's time and scroll (default: all the time at once)")
    p.add_argument("--distance-before", type=float, metavar="KM",
                   help="distance driven before these GPS files (e.g. on earlier days): the distance shown is the "
                        "total, with these files' own in brackets")
    p.add_argument("--solcast", nargs="?", const="route", metavar="LAT,LON",
                   help="plot the solar irradiance (GTI, W/m²) from Solcast's historic data at LAT,LON (default: the "
                        "middle of the route); needs a Solcast API key (SOLCAST_API_KEY, else asked for and saved in tools/.env)")
    p.add_argument("--solcast-every", type=float, metavar="KM",
                   help="with --solcast, take the irradiance where the car was: the route is cut into stretches "
                        "of about KM driven, one Solcast request each, at its middle")
    p.add_argument("--solcast-split", type=int, default=1, metavar="N",
                   help="with --solcast-every, N places per stretch instead of 1 (N = 2, 4, 8 ...: every KM/N from "
                        "the first stretch's middle to the last's), so the irradiance is every KM/N km; the answers "
                        "already kept for N/2 are used again, so only the new places are asked for")
    p.add_argument("--solcast-tilt", type=float, default=0.0, metavar="DEGREES",
                   help="tilt of the array for --solcast, from flat (default 0: flat, so GTI is the irradiance on the ground)")
    p.add_argument("--solcast-azimuth", type=float, default=0.0, metavar="DEGREES",
                   help="the way a tilted array faces for --solcast, as Solcast defines azimuth (no effect when flat)")
    a = p.parse_args(argv)
    if not a.output and not a.prefetch_only:
        p.error("the following arguments are required: -o/--output")
    if a.solcast not in (None, "route"):
        try:
            a.solcast = tuple(float(v) for v in a.solcast.split(","))
            assert len(a.solcast) == 2 and abs(a.solcast[0]) <= 90 and abs(a.solcast[1]) <= 180
        except (ValueError, AssertionError):
            p.error("--solcast: expected LAT,LON, e.g. 50.989,5.256")
    if a.solcast_every is not None and (a.solcast != "route" or a.solcast_every <= 0):
        p.error("--solcast-every needs --solcast without LAT,LON, and more than 0 km")
    if a.solcast_split != 1 and (a.solcast_every is None or a.solcast_split < 1 or a.solcast_split & (a.solcast_split - 1)):
        p.error("--solcast-split needs --solcast-every, and is 1, 2, 4, 8 ...")
    if a.follow is not None and a.follow <= 0 or a.plot_window is not None and a.plot_window <= 0:
        p.error("--follow and --plot-window must be more than 0")
    if (a.dusk is None) != (a.dawn is None):
        p.error("--dusk and --dawn go together")
    try:
        a.dusk, a.dawn = (None, None) if a.dusk is None else (time_of_day(a.dusk), time_of_day(a.dawn))
    except ValueError:
        p.error("--dusk, --dawn: expected HH:MM or HH:MM:SS, e.g. 20:18")
    if a.plot and not a.plot_csv:
        p.error("--plot needs --plot-csv: the receiver CSV file(s) to plot from")
    try:
        a.size = tuple(int(v) for v in a.size.lower().split("x"))
        assert len(a.size) == 2 and min(a.size) >= 240
    except (ValueError, AssertionError):
        p.error(f"--size {a.size}: expected WIDTHxHEIGHT, e.g. 1920x1080")
    if a.lap_line:
        try:
            a.lap_line = tuple(float(v) for v in a.lap_line.split(","))
            assert len(a.lap_line) == 3
        except (ValueError, AssertionError):
            p.error("--lap-line: expected LAT,LON,HEADING, e.g. 54.90841,-1.481655,105")
    return a


def main(argv=None, extend_plots=None, fix_colours=None):
    """extend_plots(plots, args) -> plots, if given, can change the --plot plots or add to them
    (e.g. a second series on each) before they are drawn. fix_colours(fixes, args) -> (an RGB
    colour for each fix, [(colour, label), ...]), if given, colours the trail's points and adds
    a key to the colours (e.g. to tell measured positions from made-up ones)."""
    a = parse_args(argv)
    fixes = read_fixes(gps_files(a.gps))
    if len(fixes) < 2:
        sys.exit("track_video: no valid GPS fixes (RMC sentences with status A) in those files")
    day = fixes[0].t.astimezone(dt.timezone(dt.timedelta(hours=a.utc_offset))).date()
    print(f"{len(fixes)} GPS fixes, {fixes[0].t:%Y-%m-%d %H:%M:%S} to {fixes[-1].t:%Y-%m-%d %H:%M:%S} UTC, "
          f"{cumulative_m(fixes)[-1] / 1000:.1f} km")

    drivers = drivers_from_flags(read_flags(a.flags)) + [parse_driver_option(s, day, a.utc_offset) for s in a.driver]
    for t, name in sorted(drivers):
        print(f"  driver {name} from {t.astimezone(dt.timezone(dt.timedelta(hours=a.utc_offset))):%H:%M:%S}")

    gate, crossings, lap_rows = None, [], []
    if a.laps or a.lap_line:
        gate = a.lap_line or track_entry(fixes)
        if gate is None:
            sys.exit("track_video: --laps: no circuit found (no part of the map driven at 30 km/h or more 3 times); "
                     "give the lap line with --lap-line")
        crossings = gate_crossings(fixes, gate)
        lap_rows = laps(fixes, crossings)
        print(f"lap line {gate[0]:.6f},{gate[1]:.6f},{gate[2]:.0f}: {len(lap_rows)} laps (* = with a stop, a GPS gap or a detour)")
        driver_of = lambda t: ([n for tt, n in sorted(drivers) if tt <= t] or ["–"])[-1]
        for r in lap_rows:
            print(f"  {r.n:3}  {r.start.astimezone(dt.timezone(dt.timedelta(hours=a.utc_offset))):%H:%M:%S}  "
                  f"{fmt_lap(r.secs):>8}{'' if r.clean else '*'}  {r.metres:6.0f} m  {driver_of(r.end) if drivers else ''}")
        clean = [r for r in lap_rows if r.clean]
        if clean:
            b = min(clean, key=lambda r: r.secs)
            print(f"  best: lap {b.n}, {fmt_lap(b.secs)}" + (f" ({driver_of(b.end)})" if drivers else ""))

    plots = []
    if a.plot and not a.prefetch_only:
        print(f"reading {', '.join(s.label for s in a.plot)} from {', '.join(a.plot_csv)}", flush=True)
        plots = read_plots(a.plot_csv, a.plot)
        for s, p in zip(a.plot, plots):
            if not len(p.series[0].t):
                sys.exit(f"track_video: --plot: no values of {(s.message + '.') if s.message else ''}{s.signal} in the CSV files")
            print(f"  {p.label}: {len(p.series[0].t)} values")
    if extend_plots and not a.prefetch_only:
        plots = extend_plots(plots, a)
    t_range = (local_time(a.start, day, a.utc_offset) if a.start else fixes[0].t,
               local_time(a.end, day, a.utc_offset) if a.end else fixes[-1].t)
    irradiance = None
    if a.solcast:
        if a.solcast_every:
            irradiance = solcast_gti_along(fixes, *t_range, a.solcast_every, a.tile_cache, a.solcast_tilt,
                                           a.solcast_azimuth, split=a.solcast_split)
            where = f"where the car was (every {a.solcast_every / a.solcast_split:g} km)"
        else:
            lat, lon = a.solcast if a.solcast != "route" else (
                statistics.median(x.lat for x in fixes if t_range[0] <= x.t <= t_range[1]),
                statistics.median(x.lon for x in fixes if t_range[0] <= x.t <= t_range[1]))
            irradiance = solcast_gti(lat, lon, *t_range, a.tile_cache, a.solcast_tilt, a.solcast_azimuth)
            where = f"at {lat:.4f},{lon:.4f}"
        if not len(irradiance.t):
            sys.exit("track_video: --solcast: Solcast gave no irradiance for that time")
        print(f"  {SOLCAST_LABEL}: {len(irradiance.t)} values {where}, up to {irradiance.v.max():.0f}")
        plots = plots + [Plot(SOLCAST_LABEL, [irradiance])]
    region = plot_layout(a.size)[1] if plots or a.plot else None
    if a.follow:
        view = FollowMap(fixes, a.size, a.map == "satellite", a.tile_cache, a.follow, region=region)
    else:
        view = MapView(fixes, a.size, a.map == "satellite", a.tile_cache, region=region)
    times = [x.t for x in fixes]

    def where(t):
        x = fixes[max(bisect.bisect_right(times, t) - 1, 0)]
        return x.lat, x.lon

    frames = frame_times(fixes, a.speedup / a.fps, a.idle_speedup / a.fps)
    if a.start:
        frames = [f for f in frames if f[0] >= local_time(a.start, day, a.utc_offset)]
    if a.end:
        frames = [f for f in frames if f[0] <= local_time(a.end, day, a.utc_offset)]
    if a.prefetch_only:
        if a.follow:
            view.prefetch([where(local_time(s, day, a.utc_offset)) for s in a.preview] if a.preview
                          else [where(t) for t, _ in frames])
        print(f"prefetched into {a.tile_cache}: the map imagery" + (" and the Solcast irradiance" if a.solcast else "")
              + (f" for {len(frames)} frames" if not a.preview else f" for {len(a.preview)} preview frames")
              + "; no video made")
        return
    renderer = Renderer(fixes, view, a, drivers, lap_rows, crossings, gate, plots, t_range,
                        fix_colours(fixes, a) if fix_colours else None)
    out = Path(a.output)
    out.parent.mkdir(parents=True, exist_ok=True)

    if a.preview:
        if a.follow:
            view.prefetch([where(local_time(s, day, a.utc_offset)) for s in a.preview])
        for s in a.preview:
            png = out.with_name(f"{out.stem}-{s.replace(':', '')}.png")
            renderer.render(local_time(s, day, a.utc_offset), 1 / a.fps * a.speedup).save(png)
            print(f"wrote {png}")
        return

    if not shutil.which("ffmpeg"):
        sys.exit("track_video: ffmpeg is not on the PATH (sudo apt install ffmpeg)")
    if not frames:
        sys.exit("track_video: no frames between --start and --end")
    print(f"{len(frames)} frames = {len(frames) / a.fps / 60:.1f} min of video -> {out}", flush=True)
    if a.follow:
        view.prefetch([where(t) for t, _ in frames])
    W, H = a.size
    ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                           "-s", f"{W}x{H}", "-r", str(a.fps), "-i", "-", "-c:v", "libx264", "-preset", "medium",
                           "-crf", "21", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
                          stdin=subprocess.PIPE)
    try:
        for j, (t, step) in enumerate(frames):
            ff.stdin.write(renderer.render(t, step).tobytes())
            if j % 500 == 0:
                print(f"  frame {j}/{len(frames)} ({t.astimezone(dt.timezone(dt.timedelta(hours=a.utc_offset))):%H:%M:%S})", flush=True)
    finally:
        ff.stdin.close()
        ff.wait()
    if ff.returncode:
        sys.exit(f"track_video: ffmpeg failed ({ff.returncode})")
    print("done")


if __name__ == "__main__":
    main()
