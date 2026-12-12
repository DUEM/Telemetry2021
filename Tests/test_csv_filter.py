"""tools/csv_filter.py: filter hex2csv.py CSV logs to one message and plot a field."""

import builtins
import csv
from datetime import datetime
from pathlib import Path

import polars as pl
import pytest

import tools.csv_filter as cf

DATA = Path(__file__).parent / "data"


def row(time, item, source, pairs, crc="True", millis="1"):
    """A row as tools/hex2csv.py writes it: 8 name/value pairs, then CRC and millis."""
    cells = [time, item, source]
    for name, value in pairs:
        cells += [name, value]
    cells += [""] * (3 + 16 - len(cells))
    return cells + [crc, millis]


def write_csv(path, rows):
    with open(path, "w", newline="") as f:
        csv.writer(f).writerows(rows)
    return path


@pytest.fixture
def soc_csv(tmp_path):
    """PackSoc at 0, 1, 2 s, then a 5 s gap, then 7 s; and one other message."""
    rows = [
        row(f"01/01/2026 10:00:0{s}.000000", "PackParameters", "Orion",
            [("PackCurrent", "1.5"), ("PackSoc", str(50 + s))])
        for s in (0, 1, 2, 7)
    ]
    rows.insert(1, row("01/01/2026 10:00:00.500000", "Velocity", "Tritium",
                       [("MotorVelocity", "100.0")]))
    return write_csv(tmp_path / "soc.csv", rows)


def test_columns_are_named_the_same_whatever_the_polars_version(soc_csv):
    df = cf.read_csvs(soc_csv)
    assert df.columns[:3] == ["c1", "c2", "c3"]
    assert df["c2"][0] == "PackParameters"  # message name, column 2


def test_reads_every_csv_in_a_folder(tmp_path, soc_csv):
    write_csv(tmp_path / "more.csv", [row("01/01/2026 10:01:00.000000", "Velocity", "Tritium",
                                          [("MotorVelocity", "5.0")])])
    df = cf.read_csvs(tmp_path)
    counts = dict(cf.id_counts(df, "c2").iter_rows())
    assert counts == {"PackParameters": 4, "Velocity": 2}


def test_filter_writes_the_chosen_rows_in_the_input_layout(tmp_path, soc_csv):
    out = tmp_path / "out.csv"
    cf.main([str(soc_csv), "-m", "PackParameters", "-o", str(out), "--no-plot"])
    written = list(csv.reader(open(out)))
    original = [r for r in csv.reader(open(soc_csv)) if r[1] == "PackParameters"]
    assert written == original


def test_to_long_skips_crc_and_millis_and_parses_time(soc_csv):
    df = cf.read_csvs(soc_csv).filter(pl.col("c2") == "PackParameters")
    long = cf.to_long(df)
    assert set(long["key"].to_list()) == {"PackCurrent", "PackSoc"}  # not True/1
    first = long.filter(pl.col("key") == "PackSoc").sort("time").row(0, named=True)
    assert first == {"time": datetime(2026, 1, 1, 10, 0, 0), "key": "PackSoc", "value": 50.0}


def test_line_is_broken_at_gaps(soc_csv):
    df = cf.read_csvs(soc_csv).filter(pl.col("c2") == "PackParameters")
    segments = cf.field_segments(cf.to_long(df), "PackSoc")
    assert [s["value"].to_list() for s in segments] == [[50.0, 51.0, 52.0], [57.0]]


def test_text_values_are_not_plotted(tmp_path):
    path = write_csv(tmp_path / "crc.csv", [row("01/01/2026 10:00:00.000000", "CRCFail", "",
                                                [("Data", "ef99")], crc="False", millis="-1")])
    long = cf.to_long(cf.read_csvs(path))
    assert cf.field_segments(long, "Data") == []


def test_real_hex2csv_output(tmp_path):
    out = tmp_path / "soc.csv"
    cf.main([str(DATA / "NRT.csv"), "-m", "PackParameters", "-o", str(out), "--no-plot"])
    df = cf.read_csvs(out)
    assert df.height == 83 and set(df["c2"].to_list()) == {"PackParameters"}
    soc = cf.field_segments(cf.to_long(df), "PackSoc")
    assert soc and all(0 <= v <= 100 for s in soc for v in s["value"].to_list())


def test_filter_by_source_column(tmp_path, soc_csv):
    out = tmp_path / "orion.csv"
    cf.main([str(soc_csv), "-c", "3", "-m", "Orion", "-o", str(out), "--no-plot"])
    assert len(list(csv.reader(open(out)))) == 4


def test_prompts_when_nothing_is_given(tmp_path, soc_csv, monkeypatch):
    answers = iter([str(soc_csv), "", "", "", "PackParameters", "PackSoc", str(tmp_path / "p.csv")])
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(answers))
    plotted = []
    monkeypatch.setattr(cf, "plot_field", lambda long, message, field: plotted.append((message, field)))
    cf.main([])
    assert plotted == [("PackParameters", "PackSoc")]
    assert list(csv.reader(open(tmp_path / "p.csv"))) == [
        ["Time", "PackSoc"],
        ["01/01/2026 10:00:00.000000", "50"],
        ["01/01/2026 10:00:01.000000", "51"],
        ["01/01/2026 10:00:02.000000", "52"],
        ["01/01/2026 10:00:07.000000", "57"],
    ]


def status(time, flag, millis):
    return row(time, "SystemStatusMessages", "Telemetry",
               [("Power", "1"), ("Flag", flag)], millis=str(millis))


def gps_time(time, day, millis):
    return row(time, "TimeAndFix", "Telemetry", [("GpsDay", day)], millis=str(millis))


MINUTE = 60_000


@pytest.fixture
def flag_csv(tmp_path):
    """Board starts at 15:00 (GPS time known at 15:02), one press at 15:10 and
    one at 15:30, then it starts again at 15:40."""
    return write_csv(tmp_path / "flags.csv", [
        status("01/01/1970 00:00:00.000000", "0", 0),
        status("01/01/1970 00:00:01.000000", "1", 1000),  # start-up
        gps_time("01/01/1970 00:01:00.000000", "0", 1 * MINUTE),
        gps_time("06/12/2026 15:02:00.000000", "6", 2 * MINUTE),
        status("06/12/2026 15:10:00.000000", "0", 10 * MINUTE),  # pressed
        status("06/12/2026 15:10:02.000000", "1", 10 * MINUTE + 2000),  # released
        status("06/12/2026 15:20:00.000000", "1", 20 * MINUTE),
        status("06/12/2026 15:30:00.000000", "0", 30 * MINUTE),
        status("06/12/2026 15:30:01.000000", "1", 30 * MINUTE + 1000),
        status("01/01/1970 00:00:00.000000", "0", 0),
        status("01/01/1970 00:00:01.000000", "1", 1000),  # start-up
        gps_time("06/12/2026 15:41:00.000000", "6", 1 * MINUTE),
    ])


def kept_times(path):
    """The clock times (HH:MM:SS) of the rows in a written CSV."""
    return [r[0][11:19] for r in csv.reader(open(path))]


def test_a_press_is_one_flag_and_start_ups_are_listed(flag_csv):
    assert cf.find_flags(cf.read_csvs(flag_csv)) == [
        {"time": datetime(2026, 12, 6, 15, 0, 1), "start_up": True},
        {"time": datetime(2026, 12, 6, 15, 10), "start_up": False},
        {"time": datetime(2026, 12, 6, 15, 30), "start_up": False},
        {"time": datetime(2026, 12, 6, 15, 40, 1), "start_up": True},
    ]


def test_only_times_from_before_the_gps_time_are_corrected(flag_csv):
    original = [r[0] for r in csv.reader(open(flag_csv))]
    times = cf.read_csvs(flag_csv)["c1"].to_list()
    assert times[:3] == [f"06/12/2026 15:0{t}.000000" for t in ("0:00", "0:01", "1:00")]
    assert times[3:9] == original[3:9]
    assert times[9:] == [f"06/12/2026 15:4{t}.000000" for t in ("0:00", "0:01", "1:00")]


def test_times_are_left_alone_without_a_gps_time(tmp_path, capsys):
    rows = [status("01/01/1970 00:00:01.000000", "1", 1000)]
    df = cf.read_csvs(write_csv(tmp_path / "no_gps.csv", rows))
    assert df["c1"].to_list() == ["01/01/1970 00:00:01.000000"]
    assert "dates may be wrong" in capsys.readouterr().out


@pytest.mark.parametrize("args, times", [
    (["--start", "15:10", "--end", "3:20pm"], ["15:10:00", "15:10:02", "15:20:00"]),
    (["--start", "2", "--end", "3"], ["15:10:00", "15:10:02", "15:20:00", "15:30:00"]),
    (["--start", "1", "--end", "15:10"], ["15:00:01", "15:10:00"]),
    (["--start", "06/12/2026 15:40"], ["15:40:00", "15:40:01"]),
    (["--end", "15:05"], ["15:00:00", "15:00:01"]),
])
def test_time_range(tmp_path, flag_csv, args, times):
    out = tmp_path / "out.csv"
    cf.main([str(flag_csv), "-m", "SystemStatusMessages", "-o", str(out), "--no-plot"] + args)
    assert kept_times(out) == times


def test_time_range_prompts_ask_again_after_a_mistake(tmp_path, flag_csv, monkeypatch):
    out = tmp_path / "out.csv"
    answers = iter(["9", "", "2", "15:20", "", "SystemStatusMessages", "Flag"])
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(answers))
    cf.main([str(flag_csv), "-o", str(out), "--no-plot"])
    assert list(csv.reader(open(out))) == [
        ["Time", "Flag"],
        ["06/12/2026 15:10:00.000000", "0"],
        ["06/12/2026 15:10:02.000000", "1"],
        ["06/12/2026 15:20:00.000000", "1"],
    ]


def test_pressing_enter_for_the_field_keeps_whole_rows(tmp_path, soc_csv, monkeypatch):
    monkeypatch.setattr(builtins, "input", lambda prompt="": "")
    monkeypatch.setattr(cf, "plot_field", lambda *args: pytest.fail("should not plot"))
    out = tmp_path / "out.csv"
    cf.main([str(soc_csv), "-m", "PackParameters", "-o", str(out)])
    written = list(csv.reader(open(out)))
    assert written == [r for r in csv.reader(open(soc_csv)) if r[1] == "PackParameters"]


@pytest.mark.parametrize("args, message", [
    (["--start", "5"], "no flag 5"),
    (["--start", "teatime"], "Cannot read 'teatime'"),
    (["--start", "16:00", "--end", "15:00"], "before the start"),
    (["--start", "18:00", "--end", "19:00"], "no data in that time range"),
])
def test_bad_time_ranges_are_reported(flag_csv, args, message):
    with pytest.raises(SystemExit, match=message):
        cf.main([str(flag_csv), "-m", "SystemStatusMessages", "--no-plot"] + args)


def test_plot_draws_one_line_per_segment(soc_csv, monkeypatch):
    plt = pytest.importorskip("matplotlib.pyplot")
    monkeypatch.setattr(plt, "show", lambda: None)
    long = cf.to_long(cf.read_csvs(soc_csv).filter(pl.col("c2") == "PackParameters"))
    cf.plot_field(long, "PackParameters", "PackSoc")
    assert len(plt.gca().get_lines()) == 2
    plt.close("all")


def test_live_receiver_csv_is_refused(tmp_path):
    path = write_csv(tmp_path / "live.csv", [
        ["Timestamp", "Source", "Item", "Message Body", "CRC"],
        ["2026-01-01T10:00:00+00:00", "Orion", "PackParameters", "PackSoc=50.0", "True"],
    ])
    with pytest.raises(SystemExit, match="live receiver"):
        cf.read_csvs(path)


@pytest.mark.parametrize("args, message", [
    (["-m", "Nothing"], "not in column 2"),
    (["-m", "PackParameters", "-f", "Nothing"], "has no field Nothing"),
    (["-c", "99", "-m", "PackParameters"], "--column must be"),
])
def test_bad_arguments_are_reported(tmp_path, soc_csv, args, message):
    with pytest.raises(SystemExit, match=message):
        cf.main([str(soc_csv), "-o", str(tmp_path / "x.csv")] + args)


def test_files_of_different_widths_are_refused(tmp_path, soc_csv):
    write_csv(tmp_path / "narrow.csv", [["a", "b", "c"]])
    with pytest.raises(SystemExit, match="different numbers of columns"):
        cf.read_csvs(tmp_path)


def test_empty_folder(tmp_path):
    with pytest.raises(SystemExit, match="No CSV files"):
        cf.read_csvs(tmp_path)
