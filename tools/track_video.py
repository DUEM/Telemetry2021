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

usage:
    python3 tools/track_video.py GPS [GPS ...] -o OUT.mp4 [options]
examples (from the top of the repository):
    python3 tools/track_video.py /media/$USER/SDCARD/*.GPS -o run.mp4
    python3 tools/track_video.py data/from_car -o test.mp4 --laps \\
        --flags session-logs/csv/telem-received-2026-12-16-105218.csv \\
        --title "Peri - test track, 16 December 2026"
    python3 tools/track_video.py data/from_car -o test.mp4 --laps --preview 14:44:10
    python3 tools/track_video.py data/from_car -o test.mp4 --plot-csv run.csv \\
        --plot "Velocity.VehicleVelocity*3.6=Vehicle speed (km/h)" --plot "PackParameters.PackSoc=Pack SOC (%)"

Needs ffmpeg on the PATH, and Pillow and matplotlib (tools/requirements.txt).
Map imagery is downloaded once from Esri World Imagery and cached (--tile-cache).
See tools/README.md.
"""

import argparse
import bisect
import collections
import datetime as dt
import functools
import math
import os
import shutil
import statistics
import subprocess
import sys
import time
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


class PlotPanel:
    """The plots, stacked in a panel down the left of the frame against the video's time
    (local), drawn once; dot() marks each plot's value at the frame's time."""

    def __init__(self, plots, t0, t1, box, utc_offset, k):
        import matplotlib.dates as mdates
        import numpy as np
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        from matplotlib.lines import Line2D
        from PIL import Image
        self.plots, (self.x, self.y, w, h) = plots, box
        pt = 72 / 100                                         # points per pixel at 100 dpi
        fig = Figure(figsize=(w / 100, h / 100), dpi=100)
        FigureCanvasAgg(fig)
        fig.patch.set_alpha(0)
        legend = {}
        for p in plots:
            for s in p.series:
                if s.legend and s.legend not in legend:
                    legend[s.legend] = (Line2D([], [], color=s.colour, lw=2 * k) if s.style == "line" else
                                        Line2D([], [], color=s.colour, ls="", marker="o", ms=6 * k))
        top = (80 if legend else 40) * k                      # the legend, and the first plot's title
        fig.subplots_adjust(left=56 * k / w, right=1 - 16 * k / w, top=1 - top / h, bottom=34 * k / h,
                            hspace=36 * k / ((h - top - 34 * k) / len(plots)))
        axes = fig.subplots(len(plots), 1, sharex=True, squeeze=False)[:, 0]
        tz = dt.timezone(dt.timedelta(hours=utc_offset))
        a, b = t0.timestamp(), t1.timestamp()
        light, faint = (0.85, 0.85, 0.85), (1, 1, 1, 0.35)
        self.axes = []
        for ax, p in zip(axes, plots):
            ax.set_facecolor((0, 0, 0, 0))
            for side in ax.spines.values():
                side.set_color(faint)
            ax.tick_params(colors=light, labelsize=14 * k * pt, length=4 * k, width=k)
            ax.grid(axis="y", color=(1, 1, 1, 0.12), lw=k)
            ax.set_title(p.label, loc="left", color=(150 / 255, 200 / 255, 1), fontsize=17 * k * pt,
                         fontweight="bold", pad=4 * k)
            bins = max(int(w * 2), 100)
            for s in p.series:
                if s.style == "line":
                    xs, ys = envelope(s.t, s.v, a, b, bins, s.gap_s)
                    ax.plot(xs / 86400, ys, color=s.colour, lw=1.0 * k, solid_joinstyle="miter")
                else:
                    sel = (s.t >= a) & (s.t <= b)
                    step = max(int(sel.sum()) // 40000, 1)
                    ax.plot(s.t[sel][::step] / 86400, s.v[sel][::step], ".", color=s.colour, ms=2.2 * k, mew=0)
            ax.set_xlim(a / 86400, b / 86400)
            if not any(len(s.t) for s in p.series):
                ax.set_ylim(0, 1)
        loc = mdates.AutoDateLocator(tz=tz, minticks=3, maxticks=7)
        axes[-1].xaxis.set_major_locator(loc)
        axes[-1].xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=tz))
        if legend:
            fig.legend(list(legend.values()), list(legend.keys()), loc="upper center", ncol=len(legend), frameon=False,
                       fontsize=15 * k * pt, labelcolor="white", bbox_to_anchor=(0.5, 1 - 6 * k / h))
        fig.canvas.draw()
        self.image = Image.frombuffer("RGBA", fig.canvas.get_width_height(), fig.canvas.buffer_rgba(), "raw", "RGBA", 0, 1)
        for ax in axes:                                        # data -> frame pixels, for the dots
            e = ax.get_window_extent()
            (x0, x1), (y0, y1) = ax.get_xlim(), ax.get_ylim()
            self.axes.append((self.x + e.x0, self.y + h - e.y0, e.width, e.height, x0, x1, y0, y1))
        self.r = 6 * k

    def dot(self, d, t):
        """Draw each plot's dot at time t (UTC datetime) with the ImageDraw d."""
        ts = t.timestamp()
        for p, (px, py, pw, ph, x0, x1, y0, y1) in zip(self.plots, self.axes):
            v = p.series[0].at(ts) if p.series else None
            if v is None or not (y0 <= v <= y1 or y1 <= v <= y0):
                continue
            x = px + (ts / 86400 - x0) / (x1 - x0) * pw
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
    def __init__(self, fixes, view, args, drivers, lap_rows, crossings, gate, plots=None, t_range=None):
        from PIL import Image, ImageDraw, ImageFont
        self.fx, self.times, self.cum = fixes, [x.t for x in fixes], cumulative_m(fixes)
        self.view, self.args, self.drivers = view, args, sorted(drivers)
        self.laps, self.crossings = lap_rows, crossings
        self.W, self.H = view.image.size
        self.k = self.H / 1080       # layout is drawn for 1080 lines and scaled
        self.fonts = {}
        self.ImageFont = ImageFont
        # the info panels: top left, or down the right with plots on the left
        self.plot_panel, self.info_x, self.info_y, self.title_x = None, 24, 24, self.W / 2
        panel_layer = None
        if plots:
            box, (left, right) = plot_layout((self.W, self.H))
            self.plot_panel = PlotPanel(plots, *t_range, box, args.utc_offset, self.k)
            panel_layer = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
            x, y, w, h = box
            self.panel(ImageDraw.Draw(panel_layer), x / self.k, y / self.k, w / self.k, h / self.k, alpha=235)
            panel_layer.alpha_composite(self.plot_panel.image, (x, y))
            self.info_x, self.info_y, self.title_x = self.W / self.k - PANEL_W - 24, 190, (left + right) / 2
        # the sun or moon: right of the plots, or under the clock
        self.sky_xy = ((left / self.k, 24) if plots else (self.W / self.k - 24 - 96, 190))

        def decorate(img):
            img = img.convert("RGBA")
            d = ImageDraw.Draw(img)
            if gate:
                self._lap_line(d, gate)
            if args.map == "satellite":
                d.text((self.W - 12 * self.k, self.H - 10 * self.k), TILE_CREDIT, font=self.f(16), fill=(230, 230, 230), anchor="rd")
            return Image.alpha_composite(img, panel_layer) if panel_layer else img
        self.base = decorate(view.image)
        self.night_base, self._blend = None, (None, None)
        if args.dusk is not None:
            bands = [b.point(lambda v, m=m: v * m) for b, m in zip(view.image.convert("RGB").split(), NIGHT_RGB)]
            self.night_base = decorate(Image.merge("RGB", bands))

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

        # trail: the last --tail fixes, older ones fainter
        tail = self.fx[max(0, i - a.tail + 1): i + 1]
        pts = [self.view.px(x.lat, x.lon) for x in tail]
        n = len(pts)
        for j in range(1, n):
            if (tail[j].t - tail[j - 1].t).total_seconds() <= GPS_GAP_S:
                d.line([pts[j - 1], pts[j]], fill=(0, 220, 255, int(60 + 195 * j / n)), width=max(1, round(4 * k)))
        r = 3 * k
        for j, p in enumerate(pts):
            d.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=(255, 255, 255, int(80 + 175 * j / n)))
        # the car: red with a heading arrow while moving, grey when there is no GPS
        p = pts[-1]
        colour = (150, 150, 150, 255) if off else (255, 60, 60, 255)
        if not off and cur.kmh > MOVING_KMH:
            hx, hy = math.sin(math.radians(cur.course)), -math.cos(math.radians(cur.course))
            d.polygon([(p[0] + hx * 26 * k, p[1] + hy * 26 * k), (p[0] - hy * 10 * k, p[1] + hx * 10 * k),
                       (p[0] + hy * 10 * k, p[1] - hx * 10 * k)], fill=colour)
        r = 11 * k
        d.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=colour, outline="white", width=max(1, round(3 * k)))

        # top left (or right, with plots): speed, distance, driver (and the current lap)
        x0, y0 = self.info_x - 24, self.info_y - 24
        has_driver = bool(self.drivers)
        self.panel(d, x0 + 24, y0 + 24, PANEL_W, 380 if self.laps else 262)
        self.text(d, x0 + 48, y0 + 40, "SPEED (GPS)", 20, "bold", fill=label)
        self.text(d, x0 + 44, y0 + 62, f"{0 if off else cur.kmh:3.0f}", 96, "bold", fill=value)
        self.text(d, x0 + 240, y0 + 118, "km/h", 32, "bold", fill=value)
        self.text(d, x0 + 48, y0 + 190, "DISTANCE", 20, "bold", fill=label)
        self.text(d, x0 + 48, y0 + 212, f"{self.cum[i] / 1000:.1f} km", 40, "bold", fill=value)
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
        base = self.base
        if self.night_base is not None:
            dark = darkness(t, a.dusk, a.dawn, a.utc_offset)
            self._sky(d, dark >= 0.5)
            q = round(dark * 60) / 60                      # cache the blend: 60 steps of twilight
            if q >= 1:
                base = self.night_base
            elif q > 0:
                if self._blend[0] != q:
                    self._blend = (q, Image.blend(self.base, self.night_base, q))
                base = self._blend[1]
        return Image.alpha_composite(base, ov).convert("RGB")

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


# ---------------------------------------------------------------- main


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Make a sped-up video of the car's GPS track on a map from the board's NMEA (.GPS) logs.")
    p.add_argument("gps", nargs="+", metavar="GPS", help=".GPS files, or directories of them (e.g. the SD card)")
    p.add_argument("-o", "--output", required=True, help="the video to write (.mp4); --preview names its PNGs after it")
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
    p.add_argument("--plot", action="append", default=[], type=parse_plot_spec, metavar="[MESSAGE.]SIGNAL[*FACTOR][=LABEL]",
                   help="plot this signal from --plot-csv down the left of the frame, times FACTOR, titled LABEL, "
                        "e.g. 'Velocity.VehicleVelocity*3.6=Vehicle speed (km/h)'; repeat for more plots (top first)")
    p.add_argument("--plot-csv", action="append", default=[], metavar="CSV",
                   help="receiver CSV output (live, or from hex2csv.py) with the --plot signals; repeat for more files")
    p.add_argument("--dusk", metavar="HH:MM[:SS]", help="night from this local time (e.g. the end of civil twilight): "
                   "the map darkens and a moon shows; needs --dawn")
    p.add_argument("--dawn", metavar="HH:MM[:SS]", help="day from this local time (e.g. the start of civil twilight): "
                   "the map brightens and a sun shows; needs --dusk")
    a = p.parse_args(argv)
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


def main(argv=None, extend_plots=None):
    """extend_plots(plots, args) -> plots, if given, can change the --plot plots or add to them
    (e.g. a second series on each) before they are drawn."""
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
    if a.plot:
        print(f"reading {', '.join(s.label for s in a.plot)} from {', '.join(a.plot_csv)}", flush=True)
        plots = read_plots(a.plot_csv, a.plot)
        for s, p in zip(a.plot, plots):
            if not len(p.series[0].t):
                sys.exit(f"track_video: --plot: no values of {(s.message + '.') if s.message else ''}{s.signal} in the CSV files")
            print(f"  {p.label}: {len(p.series[0].t)} values")
    if extend_plots:
        plots = extend_plots(plots, a)
    t_range = (local_time(a.start, day, a.utc_offset) if a.start else fixes[0].t,
               local_time(a.end, day, a.utc_offset) if a.end else fixes[-1].t)
    view = MapView(fixes, a.size, a.map == "satellite", a.tile_cache, region=plot_layout(a.size)[1] if plots else None)
    renderer = Renderer(fixes, view, a, drivers, lap_rows, crossings, gate, plots, t_range)
    out = Path(a.output)
    out.parent.mkdir(parents=True, exist_ok=True)

    if a.preview:
        for s in a.preview:
            png = out.with_name(f"{out.stem}-{s.replace(':', '')}.png")
            renderer.render(local_time(s, day, a.utc_offset), 1 / a.fps * a.speedup).save(png)
            print(f"wrote {png}")
        return

    if not shutil.which("ffmpeg"):
        sys.exit("track_video: ffmpeg is not on the PATH (sudo apt install ffmpeg)")
    frames = frame_times(fixes, a.speedup / a.fps, a.idle_speedup / a.fps)
    if a.start:
        frames = [f for f in frames if f[0] >= local_time(a.start, day, a.utc_offset)]
    if a.end:
        frames = [f for f in frames if f[0] <= local_time(a.end, day, a.utc_offset)]
    if not frames:
        sys.exit("track_video: no frames between --start and --end")
    print(f"{len(frames)} frames = {len(frames) / a.fps / 60:.1f} min of video -> {out}", flush=True)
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
