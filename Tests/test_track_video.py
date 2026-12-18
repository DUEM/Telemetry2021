"""tools/track_video.py: GPS track video from the board's NMEA logs."""

import datetime as dt
import functools
import math

import pytest

import tools.track_video as tv

UTC = dt.timezone.utc
T0 = dt.datetime(2026, 12, 16, 10, 0, 0, tzinfo=UTC)
LAT0, LON0 = 54.9, -1.48
M_LAT = 1 / 111320                                   # degrees of latitude per metre
M_LON = 1 / (111320 * math.cos(math.radians(LAT0)))  # degrees of longitude per metre


def rmc(t, lat, lon, kmh, course, status="A", talker="GP"):
    """An RMC sentence with a correct checksum."""
    def dm(v, width):
        d = int(abs(v))
        return f"{d:0{width}d}{(abs(v) - d) * 60:07.4f}"
    body = (f"{talker}RMC,{t:%H%M%S}.{t.microsecond // 10000:02d},{status},{dm(lat, 2)},{'N' if lat >= 0 else 'S'},"
            f"{dm(lon, 3)},{'E' if lon >= 0 else 'W'},{kmh / 1.852:.2f},{course:.1f},{t:%d%m%y},,,A")
    cs = functools.reduce(lambda a, c: a ^ ord(c), body, 0)
    return f"${body}*{cs:02X}"


def oval_run(laps=4, stop_after_lap=2, stop_s=60):
    """Fixes, one a second: leave the paddock (south of the circuit, slowly) onto the circuit
    at x = 50 m, then lap a 400 m x 100 m rectangle anticlockwise at 36 km/h (10 m/s), stopping
    for stop_s just after the joining point (so in the next lap) after stop_after_lap laps."""
    out, t = [], T0
    for k in range(10):                               # paddock road: north at 3 m/s from 30 m south
        out.append(tv.Fix(t, LAT0 + (-30 + 3 * k) * M_LAT, LON0 + 50 * M_LON, 10.8, 0.0))
        t += dt.timedelta(seconds=1)
    # one lap: east along the south side from x=50, north, west, south, back to x=50
    path = [(x, 0, 90.0) for x in range(50, 400, 10)] + [(400, y, 0.0) for y in range(0, 100, 10)] \
        + [(x, 100, 270.0) for x in range(400, 0, -10)] + [(0, y, 180.0) for y in range(100, 0, -10)] \
        + [(x, 0, 90.0) for x in range(0, 50, 10)]
    for lap in range(laps):
        for x, y, course in path:
            out.append(tv.Fix(t, LAT0 + y * M_LAT, LON0 + x * M_LON, 36.0, course))
            t += dt.timedelta(seconds=1)
        if lap + 1 == stop_after_lap:
            for _ in range(stop_s):
                out.append(tv.Fix(t, LAT0, LON0 + 50 * M_LON, 0.0, 90.0))
                t += dt.timedelta(seconds=1)
    out.append(tv.Fix(t, LAT0, LON0 + 50 * M_LON, 0.0, 90.0))        # back at the lap line, stopped
    return out


# ---------------------------------------------------------------- NMEA


def test_parse_rmc_reads_time_position_speed_and_course():
    t = dt.datetime(2026, 12, 16, 14, 44, 10, 500000, tzinfo=UTC)
    fix = tv.parse_rmc(rmc(t, 54.90841, -1.481655, 65.0, 105.4))
    assert fix.t == t
    assert fix.lat == pytest.approx(54.90841, abs=1e-6)
    assert fix.lon == pytest.approx(-1.481655, abs=1e-6)
    assert fix.kmh == pytest.approx(65.0, abs=0.01)
    assert fix.course == 105.4


def test_parse_rmc_accepts_other_talkers_and_southern_eastern_positions():
    fix = tv.parse_rmc(rmc(T0, -34.9, 138.6, 0, 0, talker="GN"))
    assert (round(fix.lat, 6), round(fix.lon, 6)) == (-34.9, 138.6)


@pytest.mark.parametrize("line", [
    rmc(T0, LAT0, LON0, 10, 0, status="V"),                      # no fix
    rmc(T0, LAT0, LON0, 10, 0)[:-2] + "00",                      # wrong checksum
    rmc(T0, LAT0, LON0, 10, 0).replace("*", ""),                 # no checksum
    "$GPGGA,101010.00,5454.0000,N,00128.8000,W,1,08,1.0,50.0,M,48.0,M,,*47",
    "$GPRMC,1010",                                               # cut short
    "",
])
def test_parse_rmc_rejects_bad_or_other_sentences(line):
    assert tv.parse_rmc(line) is None


def test_read_fixes_sorts_files_and_drops_repeats(tmp_path):
    a = [rmc(T0 + dt.timedelta(seconds=s), LAT0, LON0, 0, 0) for s in (2, 3)]
    b = [rmc(T0 + dt.timedelta(seconds=s), LAT0, LON0, 0, 0) for s in (0, 1, 1)] + ["$GPRMC,junk*00", "garbage"]
    (tmp_path / "26121601.GPS").write_text("\n".join(a) + "\n")
    (tmp_path / "26121600.GPS").write_text("\n".join(b) + "\n")
    (tmp_path / "26121600.BIN").write_bytes(b"\x00\x01")
    fixes = tv.read_fixes(tv.gps_files([tmp_path]))
    assert [(f.t - T0).seconds for f in fixes] == [0, 1, 2, 3]


def test_gps_files_rejects_a_missing_path(tmp_path):
    with pytest.raises(SystemExit):
        tv.gps_files([tmp_path / "nope.GPS"])


def test_cumulative_distance_skips_gaps_and_standing_still():
    f = [tv.Fix(T0, LAT0, LON0, 36, 0),
         tv.Fix(T0 + dt.timedelta(seconds=1), LAT0 + 10 * M_LAT, LON0, 36, 0),    # +10 m
         tv.Fix(T0 + dt.timedelta(seconds=2), LAT0 + 12 * M_LAT, LON0, 0, 0),     # jitter while stopped
         tv.Fix(T0 + dt.timedelta(seconds=60), LAT0 + 500 * M_LAT, LON0, 36, 0),  # after a GPS gap
         tv.Fix(T0 + dt.timedelta(seconds=61), LAT0 + 510 * M_LAT, LON0, 36, 0)]  # +10 m
    assert tv.cumulative_m(f)[-1] == pytest.approx(20, abs=0.1)


# ---------------------------------------------------------------- drivers


def test_drivers_from_flags(tmp_path):
    csv = tmp_path / "telem.csv"
    csv.write_text(
        "Timestamp,Source,Item,Message Body,CRC\n"
        '2026-12-16T10:29:32+00:00,Laptop,Flag,"Type=Driver change,Label=RMR",True\n'
        '2026-12-16T10:30:00+00:00,Orion,PackParameters,"PackSoc=50",True\n'
        '2026-12-16T13:02:45+00:00,Laptop,Flag,"Type=Pitstop,Label=driver change",True\n'
        '2026-12-16T13:10:17+00:00,Laptop,Flag,"Type=Driver change,Label=pd",True\n'
        '2026-12-16T14:00:00+00:00,Laptop,Flag,"Type=Driver change,Label=not a name",True\n'
        '2026-12-16T14:21:44+00:00,Laptop,Flag,"Type=Other,Label=driver SR out",True\n')
    got = tv.drivers_from_flags(tv.read_flags([csv]))
    assert [(f"{t:%H:%M}", n) for t, n in got] == [("10:29", "RMR"), ("13:10", "PD"), ("14:21", "SR")]


def test_flag_times_without_an_offset_are_utc(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "Europe/London")
    csv = tmp_path / "telem.csv"
    csv.write_text('2026-07-01T10:00:00,Laptop,Flag,"Type=Driver change,Label=AB",True\n'
                   '2026-07-01T12:00:00+01:00,Laptop,Flag,"Type=Driver change,Label=CD",True\n')
    assert [t for t, _, _ in tv.read_flags([csv])] == [dt.datetime(2026, 7, 1, 10, tzinfo=UTC),
                                                       dt.datetime(2026, 7, 1, 11, tzinfo=UTC)]


def test_driver_option_is_local_time():
    t, name = tv.parse_driver_option("13:10=PD", dt.date(2026, 7, 1), 1)
    assert (t, name) == (dt.datetime(2026, 7, 1, 12, 10, tzinfo=UTC), "PD")


# ---------------------------------------------------------------- laps


def test_track_entry_is_where_the_car_joins_the_circuit():
    lat, lon, heading = tv.track_entry(oval_run())
    assert (lat - LAT0) / M_LAT == pytest.approx(0, abs=1)        # on the south side, not the paddock road
    assert heading == 90.0


def test_no_circuit_without_repeated_fast_laps():
    assert tv.track_entry(oval_run(laps=2, stop_after_lap=0)) is None


def test_laps_are_timed_and_a_lap_with_a_stop_is_marked():
    fixes = oval_run(laps=4, stop_after_lap=2, stop_s=60)
    gate = tv.track_entry(fixes)
    rows = tv.laps(fixes, tv.gate_crossings(fixes, gate))
    assert len(rows) == 4
    lap_s = 100                                                   # 1000 m at 10 m/s
    assert [round(r.secs) for r in rows] == [lap_s, lap_s, lap_s + 60, lap_s]
    assert [r.clean for r in rows] == [True, True, False, True]
    assert rows[0].metres == pytest.approx(1000, rel=0.02)


def test_crossings_only_count_in_the_lap_direction():
    fixes = oval_run(laps=3, stop_after_lap=0)
    lat, lon, heading = tv.track_entry(fixes)
    assert len(tv.gate_crossings(fixes, (lat, lon, heading))) == 4
    assert tv.gate_crossings(fixes, (lat, lon, (heading + 180) % 360)) == []


def test_fmt_lap():
    assert tv.fmt_lap(158.44) == "2:38.4"
    assert tv.fmt_lap(4869.8) == "81:09.8"


# ---------------------------------------------------------------- video


def test_frame_times_skip_quickly_through_stops():
    fixes = oval_run(laps=3, stop_after_lap=1, stop_s=600)
    frames = tv.frame_times(fixes, 1.0, 20.0)
    steps = [s for _, s in frames]
    assert steps.count(20.0) >= 25                                # most of the 600 s stop at x20
    assert len(frames) < (fixes[-1].t - fixes[0].t).total_seconds() - 500


def test_tz_name():
    assert [tv.tz_name(h) for h in (0, 1, -5, 9.5)] == ["UTC", "UTC+1", "UTC-5", "UTC+9:30"]


def test_preview_frames_without_a_map(tmp_path, capsys):
    gps = tmp_path / "26121600.GPS"
    gps.write_text("\n".join(rmc(f.t, f.lat, f.lon, f.kmh, f.course) for f in oval_run()) + "\n")
    out = tmp_path / "out" / "run.mp4"
    tv.main([str(gps), "-o", str(out), "--map", "none", "--laps", "--size", "640x360",
             "--driver", "10:00=AB", "--title", "Test", "--preview", "10:01:00", "10:08:00"])
    from PIL import Image
    for name in ("run-100100.png", "run-100800.png"):
        img = Image.open(out.parent / name)
        assert img.size == (640, 360)
    text = capsys.readouterr().out
    assert "4 laps" in text and "best: lap" in text and "(AB)" in text


def test_laps_need_a_circuit(tmp_path):
    gps = tmp_path / "road.GPS"
    gps.write_text("\n".join(rmc(T0 + dt.timedelta(seconds=s), LAT0 + 20 * s * M_LAT, LON0, 72, 0)
                             for s in range(100)) + "\n")
    with pytest.raises(SystemExit, match="no circuit"):
        tv.main([str(gps), "-o", str(tmp_path / "x.mp4"), "--map", "none", "--laps", "--preview", "10:00:30"])


def test_bad_options_are_refused(tmp_path):
    for bad in (["--size", "big"], ["--lap-line", "54.9,-1.4"]):
        with pytest.raises(SystemExit):
            tv.parse_args(["a.GPS", "-o", "x.mp4", *bad])
