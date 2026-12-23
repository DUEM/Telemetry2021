"""tools/track_video.py: GPS track video from the board's NMEA logs."""

import argparse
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


# ---------------------------------------------------------------- plots


def test_parse_plot_spec():
    assert tv.parse_plot_spec("Velocity.VehicleVelocity*3.6=Vehicle speed (km/h)") == \
        tv.PlotSpec("Velocity", "VehicleVelocity", 3.6, "Vehicle speed (km/h)")
    assert tv.parse_plot_spec("PackSoc") == tv.PlotSpec(None, "PackSoc", 1.0, "PackSoc")
    assert tv.parse_plot_spec("OdoBusAmphours.Odometer*0.001").label == "Odometer x 0.001"
    for bad in ("Velocity.", "Velocity.VehicleVelocity*fast", "=Label"):
        with pytest.raises(argparse.ArgumentTypeError):
            tv.parse_plot_spec(bad)


def test_csv_times_of_both_layouts_are_utc():
    want = dt.datetime(2026, 9, 19, 10, 0, 1, 250000, tzinfo=UTC).timestamp()
    assert tv.csv_time("19/09/2026 10:00:01.250000") == pytest.approx(want)
    assert tv.csv_time("2026-09-19T10:00:01.250000+00:00") == pytest.approx(want)
    assert tv.csv_time("2026-09-19T12:00:01.250000+02:00") == pytest.approx(want)
    assert tv.csv_time("2026-09-19 10:00:01.250000") == pytest.approx(want)


def test_read_plots_from_hex2csv_and_live_receiver_csv(tmp_path):
    hexcsv = tmp_path / "hex.csv"
    hexcsv.write_text(
        "19/09/2026 10:00:00.000000,Velocity,Tritium,MotorVelocity,100.0,VehicleVelocity,10.0,,,,,,,,,,,,,True,1000\n"
        "19/09/2026 10:00:01.000000,PackParameters,Orion,PackCurrent,-5.0,PackSoc,80.0,,,,,,,,,,,,,True,2000\n"
        "19/09/2026 10:00:02.000000,Velocity,Tritium,MotorVelocity,110.0,VehicleVelocity,11.0,,,,,,,,,,,,,True,3000\n"
        "19/09/2026 10:00:03.000000,ID UNRECOGNISED,ERROR,ID,62336,,,,,,,,,,,,,,,True,4000\n")
    live = tmp_path / "live.csv"
    live.write_text('2026-09-19T10:00:04+00:00,Tritium,Velocity,"MotorVelocity=120.0,VehicleVelocity=12.0",True\n'
                    '2026-09-19T10:00:05+00:00,Laptop,Flag,"Type=Lap,Label=",True\n')
    specs = [tv.parse_plot_spec("Velocity.VehicleVelocity*3.6=Speed"), tv.parse_plot_spec("PackSoc")]
    speed, soc = tv.read_plots([hexcsv, live], specs)
    t0 = dt.datetime(2026, 9, 19, 10, 0, 0, tzinfo=UTC).timestamp()
    assert speed.label == "Speed" and list(speed.series[0].t - t0) == [0, 2, 4]
    assert list(speed.series[0].v) == pytest.approx([36.0, 39.6, 43.2])
    assert list(soc.series[0].v) == [80.0]
    s = speed.series[0]
    assert s.at(t0 - 1) is None and s.at(t0 + 3) == pytest.approx(39.6)
    assert s.at(t0 + 4 + s.gap_s + 1) is None          # long after the last value: none


def test_envelope_keeps_extremes_and_breaks_at_gaps():
    import numpy as np
    t = np.r_[np.arange(0, 100, 0.1), np.arange(200, 300, 0.1)]   # a 100 s gap
    v = np.sin(t)
    xs, ys = tv.envelope(t, v, 0, 300, 30, 5.0)
    assert len(xs) < 70 and np.nanmax(ys) == v.max() and np.nanmin(ys) == v.min()
    gap = np.flatnonzero(np.isnan(ys))
    assert len(gap) == 1 and xs[gap[0] - 1] < 100 <= 200 <= xs[gap[0] + 1]


def test_preview_with_plots_moves_the_map_right(tmp_path):
    run = oval_run()
    gps = tmp_path / "26121600.GPS"
    gps.write_text("\n".join(rmc(f.t, f.lat, f.lon, f.kmh, f.course) for f in run) + "\n")
    csv = tmp_path / "run.csv"
    csv.write_text("".join(f"{f.t:%d/%m/%Y %H:%M:%S}.000000,Velocity,Tritium,VehicleVelocity,{f.kmh / 3.6},,,,,,,,,,,,,,,True,0\n"
                           for f in run))
    out = tmp_path / "run.mp4"
    tv.main([str(gps), "-o", str(out), "--map", "none", "--laps", "--size", "960x540", "--plot-csv", str(csv),
             "--plot", "Velocity.VehicleVelocity*3.6=Speed (km/h)", "--plot", "VehicleVelocity=Speed (m/s)",
             "--preview", "10:02:00"])
    from PIL import Image
    img = Image.open(tmp_path / "run-100200.png")
    assert img.size == (960, 540)
    (x, y, w, h), (left, right) = tv.plot_layout((960, 540))
    assert x + w < left < right < 960 - 215
    view = tv.MapView(run, (960, 540), False, None, region=(left, right))
    xs = [view.px(f.lat, f.lon)[0] for f in run]
    assert left < min(xs) and max(xs) < right


def test_plots_need_a_csv_and_known_signals(tmp_path):
    with pytest.raises(SystemExit):
        tv.parse_args(["a.GPS", "-o", "x.mp4", "--plot", "PackSoc"])
    gps = tmp_path / "26121600.GPS"
    gps.write_text("\n".join(rmc(f.t, f.lat, f.lon, f.kmh, f.course) for f in oval_run()) + "\n")
    csv = tmp_path / "run.csv"
    csv.write_text("16/12/2026 10:00:00.000000,Velocity,Tritium,VehicleVelocity,1.0,,,,,,,,,,,,,,,True,0\n")
    with pytest.raises(SystemExit, match="no values of PackSoc"):
        tv.main([str(gps), "-o", str(tmp_path / "x.mp4"), "--map", "none", "--plot-csv", str(csv),
                 "--plot", "PackSoc", "--preview", "10:01:00"])


# ---------------------------------------------------------------- night


def test_darkness_by_day_night_and_twilight():
    dusk, dawn = tv.time_of_day("20:18"), tv.time_of_day("06:48")

    def at(hhmm, offset=2):                          # local time hh:mm at UTC+offset
        h, m = map(int, hhmm.split(":"))
        return tv.darkness(dt.datetime(2026, 9, 19, h, m, tzinfo=dt.timezone(dt.timedelta(hours=offset))),
                           dusk, dawn, offset)
    assert at("12:00") == 0 and at("19:30") == 0 and at("23:59") == 1 and at("03:00") == 1 and at("08:00") == 0
    assert at("20:18") == pytest.approx(0.5) and at("06:48") == pytest.approx(0.5)
    assert at("20:10") == pytest.approx(0.5 - 8 / 30) and at("06:58") == pytest.approx(0.5 - 10 / 30)
    assert at("20:40") == 1 and at("06:30") == 1
    # the same instant seen from UTC with offset 0 and the dusk given in UTC
    assert tv.darkness(dt.datetime(2026, 9, 19, 21, 30, tzinfo=UTC), tv.time_of_day("18:18"),
                       tv.time_of_day("04:48"), 0) == 1


def test_night_preview_is_darker(tmp_path):
    gps = tmp_path / "26121600.GPS"
    gps.write_text("\n".join(rmc(f.t, f.lat, f.lon, f.kmh, f.course) for f in oval_run()) + "\n")
    out = tmp_path / "run.mp4"
    common = [str(gps), "-o", str(out), "--map", "none", "--size", "640x360", "--preview", "10:01:00"]
    from PIL import Image, ImageStat
    tv.main(common)
    day = ImageStat.Stat(Image.open(tmp_path / "run-100100.png").convert("L")).mean[0]
    tv.main(common + ["--dusk", "09:00", "--dawn", "06:00"])
    night = ImageStat.Stat(Image.open(tmp_path / "run-100100.png").convert("L")).mean[0]
    assert night < day


def test_dusk_needs_dawn():
    for bad in (["--dusk", "20:00"], ["--dawn", "06:00"], ["--dusk", "8pm", "--dawn", "06:00"]):
        with pytest.raises(SystemExit):
            tv.parse_args(["a.GPS", "-o", "x.mp4", *bad])


# ---------------------------------------------------------------- follow, plot window, distance


def test_tick_minutes_give_about_six_labels():
    assert tv.tick_minutes(3600) == 10 and tv.tick_minutes(600) == 2 and tv.tick_minutes(6 * 3600) == 60


def test_plot_window_scrolls_with_the_frame_time():
    import numpy as np
    t0 = T0
    t1 = T0 + dt.timedelta(hours=4)
    a = t0.timestamp()
    series = tv.Series(np.arange(a, a + 4 * 3600, 10.0), np.arange(0, 4 * 360, 1.0))
    panel = tv.PlotPanel([tv.Plot("x", [series])], t0, t1, (10, 10, 400, 300), 0, 0.5, window_s=3600)
    assert panel.window == 3600 and panel.wide_w == pytest.approx(panel.data_w * 4)
    assert panel.start(a) == a                                   # at the start: the dot on the left
    assert panel.start(a + 7200) == a + 7200 - 1800              # in the middle: the dot in the middle
    assert panel.start(a + 4 * 3600) == a + 3 * 3600             # at the end: the dot on the right
    assert panel.image_at(a + 7200).size == (400, 300)
    whole = tv.PlotPanel([tv.Plot("x", [series])], t0, t1, (10, 10, 400, 300), 0, 0.5)
    assert whole.window == 4 * 3600 and whole.start(a + 7200) == a


def test_follow_map_keeps_the_car_in_the_middle_at_about_the_width_asked():
    run = oval_run()
    view = tv.FollowMap(run, (960, 540), False, None, 1.5, region=(300, 800))
    assert 1.5 / 2 ** 0.5 < view.km < 1.5 * 2 ** 0.5
    for f in (run[0], run[100]):
        view.centre(f.lat, f.lon)
        x, y = view.px(f.lat, f.lon)
        assert abs(x - 550) <= 0.5 and abs(y - 270) <= 0.5
    assert view.image().size == (960, 540)


def test_preview_following_with_coloured_points_and_total_distance(tmp_path):
    run = oval_run()
    gps = tmp_path / "26121600.GPS"
    gps.write_text("\n".join(rmc(f.t, f.lat, f.lon, f.kmh, f.course) for f in run) + "\n")
    csv = tmp_path / "run.csv"
    csv.write_text("".join(f"{f.t:%d/%m/%Y %H:%M:%S}.000000,Velocity,Tritium,VehicleVelocity,{f.kmh / 3.6},,,,,,,,,,,,,,,True,0\n"
                           for f in run))
    seen = []

    def colours(fixes, args):
        seen.append(len(fixes))
        return [(60, 220, 90) if j % 2 else (70, 140, 255) for j in range(len(fixes))], [((60, 220, 90), "real")]
    tv.main([str(gps), "-o", str(tmp_path / "run.mp4"), "--map", "none", "--size", "960x540", "--follow", "0.5",
             "--plot-window", "2", "--distance-before", "1234.5", "--plot-csv", str(csv),
             "--plot", "Velocity.VehicleVelocity*3.6=Speed (km/h)", "--preview", "10:02:00"], fix_colours=colours)
    from PIL import Image
    assert seen == [len(run)] and Image.open(tmp_path / "run-100200.png").size == (960, 540)
    for bad in (["--follow", "0"], ["--plot-window", "-1"]):
        with pytest.raises(SystemExit):
            tv.parse_args(["a.GPS", "-o", "x.mp4", *bad])


def solcast_rows(start, end, gti=lambda t: 100.0):
    """Made-up Solcast answers every 5 minutes from start to end (UTC datetimes)."""
    rows, t = [], start + dt.timedelta(minutes=5)
    while t <= end:
        rows.append({"period_end": t.isoformat(), "period": "PT5M", "gti": gti(t)})
        t += dt.timedelta(minutes=5)
    return rows


def test_env_file_is_saved_private_and_keeps_other_settings(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# a comment\nOTHER=1\n")
    tv.save_env({"SOLCAST_API_KEY": "abc"}, env)
    assert tv.read_env(env) == {"OTHER": "1", "SOLCAST_API_KEY": "abc"}
    assert env.stat().st_mode & 0o777 == 0o600
    assert tv.read_env(tmp_path / "none") == {}


def test_solcast_key_from_environment_file_or_asked_for(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    monkeypatch.setenv("SOLCAST_API_KEY", "from-env")
    assert tv.solcast_key(env, ask=lambda _: pytest.fail("asked")) == "from-env"
    monkeypatch.delenv("SOLCAST_API_KEY")
    assert tv.solcast_key(env, ask=lambda _: " typed ") == "typed"           # asked, then saved
    assert tv.read_env(env)["SOLCAST_API_KEY"] == "typed"
    assert tv.solcast_key(env, ask=lambda _: pytest.fail("asked")) == "typed"
    with pytest.raises(SystemExit):
        tv.solcast_key(tmp_path / "other.env", ask=lambda _: "")


def test_solcast_gti_is_asked_for_once_and_gives_the_latest_value(tmp_path):
    calls = []

    def request(lat, lon, start, end, tilt, azimuth, key):
        calls.append((lat, lon, start, end, tilt, azimuth, key))
        return solcast_rows(start, end, gti=lambda t: t.hour * 100 + t.minute)
    t0, t1 = T0 + dt.timedelta(minutes=2), T0 + dt.timedelta(hours=1, minutes=1)
    s = tv.solcast_gti(54.9, -1.48, t0, t1, tmp_path, 10, 180, key="k", request=request)
    lat, lon, start, end, tilt, azimuth, key = calls[0]
    assert (start, end) == (T0 - dt.timedelta(minutes=5), T0 + dt.timedelta(hours=1, minutes=10))
    assert (lat, lon, tilt, azimuth, key) == (54.9, -1.48, 10, 180, "k")
    # the value at a time is the latest 5-minute mean that has ended by then
    assert s.at((T0 + dt.timedelta(minutes=12)).timestamp()) == T0.hour * 100 + 10
    assert s.at((T0 - dt.timedelta(hours=2)).timestamp()) is None
    again = tv.solcast_gti(54.9, -1.48, t0, t1, tmp_path, 10, 180, key="k", request=request)
    assert len(calls) == 1 and list(again.v) == list(s.v)                    # from the cache


def test_solcast_requests_are_split_into_31_days(tmp_path):
    spans = []

    def request(lat, lon, start, end, *rest):
        spans.append((start, end))
        return solcast_rows(start, end)
    tv.solcast_gti(0, 0, T0, T0 + dt.timedelta(days=40), tmp_path, key="k", request=request)
    assert len(spans) == 2 and spans[0][1] == spans[1][0] and spans[0][1] - spans[0][0] == dt.timedelta(days=31)


def test_solcast_option():
    base = ["a.GPS", "-o", "x.mp4"]
    assert tv.parse_args(base).solcast is None
    assert tv.parse_args(base + ["--solcast"]).solcast == "route"
    a = tv.parse_args(base + ["--solcast", "50.989,5.256", "--solcast-tilt", "5"])
    assert a.solcast == (50.989, 5.256) and a.solcast_tilt == 5
    for bad in ("50.989", "x,y", "95,0"):
        with pytest.raises(SystemExit):
            tv.parse_args(base + ["--solcast", bad])


def test_preview_with_solcast_plot(tmp_path, monkeypatch):
    run = oval_run()
    gps = tmp_path / "26121600.GPS"
    gps.write_text("\n".join(rmc(f.t, f.lat, f.lon, f.kmh, f.course) for f in run) + "\n")
    asked = []

    def request(lat, lon, start, end, tilt, azimuth, key):
        asked.append((round(lat, 3), round(lon, 3), key))
        return solcast_rows(start, end, gti=lambda t: 450.0)
    monkeypatch.setattr(tv, "solcast_request", request)
    monkeypatch.setenv("SOLCAST_API_KEY", "k")
    for extra in ([], ["--dusk", "20:00", "--dawn", "06:00"]):
        tv.main([str(gps), "-o", str(tmp_path / "run.mp4"), "--map", "none", "--size", "960x540",
                 "--tile-cache", str(tmp_path / "cache"), "--solcast", "--preview", "10:02:00", *extra])
    from PIL import Image
    assert Image.open(tmp_path / "run-100200.png").size == (960, 540)
    assert len(asked) == 1 and asked[0][2] == "k"



def test_prefetch_only_fetches_the_tiles_and_solcast_and_draws_nothing(tmp_path, monkeypatch):
    run = oval_run()
    gps = tmp_path / "26121600.GPS"
    gps.write_text("\n".join(rmc(f.t, f.lat, f.lon, f.kmh, f.course) for f in run) + "\n")
    asked, tiles = [], []
    monkeypatch.setattr(tv, "solcast_request", lambda lat, lon, start, end, *rest:
                        asked.append(lat) or solcast_rows(start, end))
    monkeypatch.setattr(tv, "get_tile", lambda z, x, y, cache: tiles.append((z, x, y)) or __import__("PIL.Image").Image.new("RGB", (256, 256)))
    monkeypatch.setattr(tv, "Renderer", lambda *a, **k: pytest.fail("drawn"))
    monkeypatch.setenv("SOLCAST_API_KEY", "k")
    tv.main([str(gps), "--prefetch-only", "--follow", "0.5", "--size", "960x540", "--tile-cache", str(tmp_path / "cache"),
             "--solcast", "--solcast-every", "0.5", "--plot", "Velocity.VehicleVelocity", "--plot-csv", str(tmp_path / "none.csv")])
    assert asked and tiles                                  # both fetched; the CSV (not there) was not read
    assert not list(tmp_path.glob("*.mp4")) and not list(tmp_path.glob("*.png"))
    with pytest.raises(SystemExit):
        tv.parse_args([str(gps)])                           # -o is needed without --prefetch-only

def straight_run(km=30, kmh=60):
    """Fixes every second driving north at kmh for km."""
    out, t, lat = [], T0, 54.0
    while (lat - 54.0) * 111.32 < km:
        out.append(tv.Fix(t, lat, -1.5, kmh, 0.0))
        t += dt.timedelta(seconds=1)
        lat += kmh / 3.6 / 111320
    return out


def test_solcast_points_cut_the_route_by_distance_driven():
    road = straight_run()                                   # 30 km in 30 minutes
    centres, order = tv.solcast_points(road, road[0].t, road[-1].t, 7.0)
    assert len(centres) == 4                                # round(30 / 7) stretches of 7.5 km
    assert [round((lat - 54.0) * 111.32, 1) for lat, _ in centres] == [3.8, 11.3, 18.8, 26.3]
    assert len(order) == 6                                  # 5-minute periods, 5 km each
    assert [j for _, j in order] == [0, 1, 1, 2, 3, 3]      # at 2.5, 7.5, ..., 27.5 km: half way through each
    assert len(tv.solcast_points(road, road[0].t, road[-1].t, 100.0)[0]) == 1


def test_solcast_split_adds_places_between_the_middles():
    road = straight_run()
    km = lambda pts: [round((lat - 54.0) * 111.32, 2) for lat, _ in pts]
    one = km(tv.solcast_points(road, road[0].t, road[-1].t, 7.0)[0])
    two, order = tv.solcast_points(road, road[0].t, road[-1].t, 7.0, split=2)
    assert km(two) == [3.75, 7.5, 11.25, 15.0, 18.75, 22.5, 26.25]   # middles and the ends between them
    assert set(one) <= set(km(two)) and set(km(two)) <= set(km(tv.solcast_points(road, road[0].t, road[-1].t, 7.0, split=4)[0]))
    assert [j for _, j in order] == [0, 1, 2, 4, 5, 6]      # the nearest at 2.5, 7.5, ..., 27.5 km


def test_solcast_along_the_route_asks_once_per_stretch(tmp_path):
    road = straight_run()
    calls = []

    def request(lat, lon, start, end, tilt, azimuth, key):
        calls.append((lat, start, end))
        return solcast_rows(start, end, gti=lambda t: round(lat, 3))
    s = tv.solcast_gti_along(road, road[0].t, road[-1].t, 7.0, tmp_path, key="k", request=request)
    centres, order = tv.solcast_points(road, road[0].t, road[-1].t, 7.0)
    assert len(calls) == 4 and len(s.t) == len(order)
    assert [round(centres[j][0], 3) for _, j in order] == list(s.v)   # each from the car's stretch then
    tv.solcast_gti_along(road, road[0].t, road[-1].t, 7.0, tmp_path, key="k", request=request)
    assert len(calls) == 4                                  # all from the cache
    s2 = tv.solcast_gti_along(road, road[0].t, road[-1].t, 7.0, tmp_path, key="k", request=request, split=2)
    assert len(calls) == 4 + 2                              # the middles' answers used again: 2 new places
    assert len(s2.t) == len(order)


def test_solcast_answer_for_longer_covers_a_shorter_request(tmp_path):
    calls = []

    def request(lat, lon, start, end, tilt, azimuth, key):
        calls.append((start, end))
        return solcast_rows(start, end, gti=lambda t: t.hour * 100 + t.minute)
    tv.solcast_gti(54.9, -1.48, T0, T0 + dt.timedelta(hours=3), tmp_path, key="k", request=request)
    s = tv.solcast_gti(54.9, -1.48, T0 + dt.timedelta(hours=1), T0 + dt.timedelta(hours=2), tmp_path, key="k", request=request)
    assert len(calls) == 1                                  # from the 3-hour answer
    start, end = tv.solcast_window(T0 + dt.timedelta(hours=1), T0 + dt.timedelta(hours=2))
    assert s.t[0] >= start.timestamp() and s.t[-1] <= end.timestamp()   # only its own time
    tv.solcast_gti(54.9, -1.48, T0 + dt.timedelta(hours=2), T0 + dt.timedelta(hours=4), tmp_path, key="k", request=request)
    assert len(calls) == 2                                  # not covered: asked


def test_solcast_waits_and_tries_again_when_there_are_too_many_requests(monkeypatch):
    import io
    import urllib.error
    answers = [urllib.error.HTTPError("u", 429, "Too Many Requests", {}, io.BytesIO(b"")),
               io.BytesIO(b'{"estimated_actuals": [{"period_end": "2026-09-19T10:05:00Z", "gti": 5}]}')]
    waits = []

    def urlopen(req, timeout):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(tv.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(tv.time, "sleep", waits.append)
    rows = tv.solcast_request(50, 5, T0, T0 + dt.timedelta(hours=1), 0, 0, "k")
    assert rows[0]["gti"] == 5 and waits == [30]


def test_solcast_every_needs_the_route():
    base = ["a.GPS", "-o", "x.mp4"]
    assert tv.parse_args(base + ["--solcast", "--solcast-every", "1"]).solcast_every == 1
    assert tv.parse_args(base + ["--solcast", "--solcast-every", "60", "--solcast-split", "2"]).solcast_split == 2
    for bad in (["--solcast", "50,5", "--solcast-every", "1"], ["--solcast-every", "1"], ["--solcast", "--solcast-every", "0"],
                ["--solcast", "--solcast-split", "2"], ["--solcast", "--solcast-every", "60", "--solcast-split", "3"],
                ["--solcast", "--solcast-every", "60", "--solcast-split", "0"]):
        with pytest.raises(SystemExit):
            tv.parse_args(base + bad)
