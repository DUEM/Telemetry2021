"""Filter telemetry CSV logs down to a single message, and plot one field.

Written by Ben Jennery as Receiver/CSVclean.py; moved to tools/ and fixed to
work with polars 2 and to run without prompts.

A quick analysis tool for logged data. It reads the CSV layout written by
tools/hex2csv.py: no header row; the time (dd/mm/YYYY HH:MM:SS.ffffff); the
message name (item); the device that sent it (source); then pairs of field
name and value; then the CRC result and the board's millis. (The live
receiver's CSV output, with a "Timestamp,Source,Item,Message Body,CRC"
header, has a different layout and is not supported.)

Reads every .csv file in a folder (or one file), lists the message names in
the chosen column with their row counts, and asks for a message and one of
its fields. It writes a new CSV with just the time and that field, and plots
it with matplotlib. (With no field chosen, it writes the message's whole rows
in the same layout as the input, and does not plot.) The
line is broken wherever readings are more than GAP_SECONDS apart, so missing
data is not drawn as a straight line.

The log can first be cut down to a time range. The start and the end can each
be a time (15:00, 3pm) or the number of a marker flag, from the numbered list
it prints. Times are in UTC, as in the CSV.

Anything not given on the command line is asked for:

    python3 tools/csv_filter.py                       # ask for everything
    python3 tools/csv_filter.py logs/ -m PackParameters -f PackSoc
    python3 tools/csv_filter.py 230718.csv -m Velocity -f VehicleVelocity -o v.csv --no-plot
    python3 tools/csv_filter.py logs/ -m Velocity --start 3pm --end 4pm
    python3 tools/csv_filter.py logs/ -m Velocity --start 1 --end 2   # flags 1 to 2
"""

import argparse
from datetime import datetime, time
from pathlib import Path

import polars as pl

DEFAULT_FOLDER = Path(__file__).resolve().parent.parent / "Tests" / "data"
DEFAULT_ID_COLUMN = 2  # 2nd column: message name, e.g. PackParameters
PREVIEW_ROWS = 3
GAP_SECONDS = 2  # break the plotted line where readings are further apart
TIME_FORMAT = "%d/%m/%Y %H:%M:%S%.f"
FIRST_PAIR_COLUMN = 4  # field name/value pairs start in the 4th column
TRAILING_COLUMNS = 2  # CRC result and millis, after the pairs
LIVE_CSV_HEADER = "Timestamp"  # first cell of the live receiver's CSV output
STATUS_MESSAGE = "SystemStatusMessages"  # the message that holds the marker flag
FLAG_FIELD = "Flag"
FLAG_SECONDS = 10  # changes closer together than this count as one flag
START_UP_SECONDS = 10  # a flag this soon after the board starts is the start-up one
GPS_TIME_MESSAGE = "TimeAndFix"
GPS_DAY_FIELD = "GpsDay"  # 0 until the GPS knows the time
# What can be typed for the start or end of the time range
CLOCK_FORMATS = ["%H:%M", "%H:%M:%S", "%I%p", "%I:%M%p"]  # 15:00, 15:00:30, 3pm, 3:30pm
DATE_FORMATS = ["%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S"]


def col(number):
    """Name of the given column, counting from 1 as a spreadsheet does.

    Columns are named here, not by polars: polars has changed its default
    names for files without a header (column_1, column_2 ... before version 2,
    column_0, column_1 ... after).
    """
    return f"c{number}"


def read_csvs(path):
    """Read one CSV file, or all CSV files in a folder, into one DataFrame."""
    path = Path(path)
    files = [path] if path.is_file() else sorted(path.glob("*.csv"))
    if not files:
        raise SystemExit(f"No CSV files found in {path}")

    frames = []
    for file in files:
        print(f"Reading {file}")
        # No header row; read everything as text so nothing gets altered
        df = pl.read_csv(file, has_header=False, infer_schema=False)
        if df.height and df.row(0)[0] == LIVE_CSV_HEADER:
            raise SystemExit(
                f"{file} is the live receiver's CSV output, which has a different "
                "layout. Decode the session's BIN file with tools/hex2csv.py and "
                "use that CSV instead."
            )
        df = df.rename({old: col(n) for n, old in enumerate(df.columns, 1)})
        frames.append(fix_early_times(df))
    widths = {frame.width for frame in frames}
    if len(widths) > 1:
        raise SystemExit(
            f"The CSV files have different numbers of columns ({sorted(widths)}): "
            "they are not all from tools/hex2csv.py."
        )
    return pl.concat(frames)


def pair_columns(df):
    """The (field name, value) column pairs, e.g. [("c4", "c5"), ("c6", "c7")]."""
    last_pair_col = df.width - TRAILING_COLUMNS  # last column holding a value
    return [
        (col(i), col(i + 1))
        for i in range(FIRST_PAIR_COLUMN, last_pair_col, 2)
    ]


def field_text(df, field):
    """The value of one field in each row, as text (empty if it has no such field)."""
    return pl.coalesce([
        pl.when(pl.col(name) == field).then(pl.col(value))
        for name, value in pair_columns(df)
    ])


def row_times():
    """The time column as real times (empty where it cannot be read)."""
    return pl.col(col(1)).str.strptime(pl.Datetime, TIME_FORMAT, strict=False)


def board_millis(df):
    """The board's millis (last column): milliseconds since the board started.

    CRC failures have -1, so they take the millis of the row before.
    """
    millis = pl.col(col(df.width)).cast(pl.Int64, strict=False)
    return pl.when(millis >= 0).then(millis).forward_fill().backward_fill()


def fix_early_times(df):
    """Correct the times of rows from before the GPS knew the time.

    Until then hex2csv.py can only guess, so those rows are dated 1970 or the
    day the BIN file was decoded. The first GPS time gives the moment the
    board started (GPS time - millis), and so the real time of every earlier
    row. All other rows are left exactly as they are.
    """
    if not pair_columns(df):
        return df
    millis = board_millis(df)
    is_gps_time = (pl.col(col(2)) == GPS_TIME_MESSAGE) & (
        field_text(df, GPS_DAY_FIELD) != "0"
    )
    work = df.with_columns(
        millis=millis,
        # A new run of the board starts where millis goes back down
        run=(millis.diff() < -1000).fill_null(False).cum_sum(),
        started=pl.when(is_gps_time).then(
            row_times() - pl.duration(milliseconds=millis)
        ),
    ).with_columns(
        before_gps=pl.col("started").forward_fill().over("run").is_null(),
        started=pl.col("started").drop_nulls().first().over("run"),
    )
    if work["started"].has_nulls():
        print("  No GPS time for some or all of this file, so its dates may be wrong")
    real_time = pl.col("started") + pl.duration(milliseconds=pl.col("millis"))
    return work.with_columns(
        pl.when(pl.col("before_gps") & pl.col("started").is_not_null())
        .then(real_time.dt.strftime("%d/%m/%Y %H:%M:%S%.6f"))
        .otherwise(pl.col(col(1)))
        .alias(col(1))
    ).select(df.columns)


def find_flags(df):
    """The marker flags, in time order: a list of {"time", "start_up"}.

    A flag is a change of the Flag signal. Changes within FLAG_SECONDS of a
    flag are part of it, so a press and its release count as one. Every time
    the board starts, Flag goes from 0 to 1: that is listed too, as start_up.
    """
    if not pair_columns(df):
        return []
    status = df.select(
        item=pl.col(col(2)),
        time=row_times(),
        flag=field_text(df, FLAG_FIELD),
        millis=board_millis(df),
    ).filter(pl.col("item") == STATUS_MESSAGE).drop_nulls()

    flags = []
    old_flag = old_millis = flag_millis = None
    for _, when, flag, millis in status.iter_rows():
        if old_millis is not None and millis < old_millis:
            old_flag = flag_millis = None  # the board has started again
        changed = old_flag is not None and flag != old_flag
        if changed and (
            flag_millis is None or millis - flag_millis > FLAG_SECONDS * 1000
        ):
            flags.append({"time": when, "start_up": millis < START_UP_SECONDS * 1000})
            flag_millis = millis
        old_flag, old_millis = flag, millis
    return sorted(flags, key=lambda flag: flag["time"])


def show_flags(flags):
    """List the flags with the numbers used to choose them."""
    if not flags:
        print("\nNo flags found in this log.")
        return
    print("\nFlags found (UTC):")
    for number, flag in enumerate(flags, start=1):
        note = "  (board start-up)" if flag["start_up"] else ""
        print(f"  {number:>3}. {flag['time']:%d/%m/%Y %H:%M:%S}{note}")


def main_day(df):
    """The date most rows have, or None if no times can be read.

    If the GPS never got the time, rows have a wrong date (1970, or the day the
    BIN file was decoded), so the first or last date cannot be trusted.
    """
    days = df.select(day=row_times().dt.date()).drop_nulls()
    if days.is_empty():
        return None
    return days["day"].mode().min()


def parse_point(text, flags, day):
    """Turn a flag number, time, or date and time into a datetime.

    A time without a date is taken to be on the given day.
    """
    text = text.strip()
    if text.isdigit():
        if 1 <= int(text) <= len(flags):
            return flags[int(text) - 1]["time"]
        raise ValueError(f"There is no flag {text} ({len(flags)} found).")
    for time_format in DATE_FORMATS + CLOCK_FORMATS:
        try:
            point = datetime.strptime(text, time_format)
        except ValueError:
            continue
        if time_format in CLOCK_FORMATS:
            point = datetime.combine(day, point.time())
        return point
    raise ValueError(
        f"Cannot read '{text}'. Use a time (15:00 or 3pm), a date and time "
        "(06/12/2026 15:00), or a flag number."
    )


def time_range(start, end, flags, day):
    """Work out the (start, end) datetimes from what was typed.

    If only one is given, the range runs from the start, or to the end, of
    that day.
    """
    start = parse_point(start, flags, day) if start else None
    end = parse_point(end, flags, start.date() if start else day) if end else None
    if start is None:
        start = datetime.combine(end.date(), time.min)
    if end is None:
        end = datetime.combine(start.date(), time.max)
    if end < start:
        raise ValueError(f"The end ({end}) is before the start ({start}).")
    return start, end


def choose_range(flags, day):
    """Ask for the start and end. Returns None to keep the whole log."""
    print(
        f"\nTime range: enter a time in UTC (15:00 or 3pm, on {day:%d/%m/%Y}), "
        "or a flag number.\nPress Enter at both to keep the whole log."
    )
    while True:
        start = input("Start: ").strip()
        end = input("End: ").strip()
        if not start and not end:
            return None
        try:
            return time_range(start, end, flags, day)
        except ValueError as error:
            print(f"{error} Try again.")


def keep_range(df, start, end):
    """Keep only the rows from start to end, including both."""
    kept = df.filter(row_times().is_between(start, end))
    print(f"\nKept {kept.height} of {df.height} rows, from {start} to {end} UTC")
    if kept.is_empty():
        raise SystemExit("There is no data in that time range.")
    return kept


def select_range(df, start, end):
    """Cut the log down to a time range, asking for it if start and end are empty."""
    flags = find_flags(df)
    show_flags(flags)
    day = main_day(df)
    if day is None:
        if start or end:
            raise SystemExit("The times in this log cannot be read.")
        return df
    if start or end:
        try:
            chosen = time_range(start, end, flags, day)
        except ValueError as error:
            raise SystemExit(str(error))
    else:
        chosen = choose_range(flags, day)
    return keep_range(df, *chosen) if chosen else df


def preview(df):
    """Print the first few rows, one line per column, with column numbers.

    The CSVs are too wide to show as normal rows in a terminal, so the
    table is turned on its side: each line is a column, each cell a row.
    """
    head = df.head(PREVIEW_ROWS)
    print(f"\nFirst {head.height} rows (one line per column):")
    print("  Col  " + "".join(f"Row {r + 1:<24}" for r in range(head.height)))
    for number, name in enumerate(head.columns, start=1):
        cells = ["" if v is None else v[:26] for v in head[name].to_list()]
        print(f"  {number:>3}  " + "".join(f"{c:<28}" for c in cells))


def choose_column(df):
    """Ask which column holds the IDs to filter on."""
    while True:
        choice = input(
            f"\nWhich column holds the IDs? [{DEFAULT_ID_COLUMN}]: "
        ).strip() or str(DEFAULT_ID_COLUMN)
        if choice.isdigit() and 1 <= int(choice) <= df.width:
            return col(int(choice))
        print(f"Enter a column number from 1 to {df.width}.")


def id_counts(df, id_column):
    """Every ID in the column, with its number of rows, sorted by ID."""
    return df.drop_nulls(id_column).group_by(id_column).len().sort(id_column)


def choose_id(df, id_column):
    """Show every ID with its row count and ask the user to pick one."""
    counts = id_counts(df, id_column)
    ids = counts[id_column].to_list()

    print("\nIDs found:")
    for number, (name, count) in enumerate(counts.iter_rows(), start=1):
        print(f"  {number:>3}. {name} ({count} rows)")

    while True:
        choice = input("\nEnter the number or name of the ID to keep: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(ids):
            return ids[int(choice) - 1]
        if choice in ids:
            return choice
        print("Not a valid choice, try again.")


def to_long(df):
    """Turn the key/value pair columns into rows of (time, key, value).

    Columns 4 onwards hold pairs like VoltageIn,88.1,CurrentIn,0.0 and the
    last two columns are the CRC result and millis, so they are skipped.
    Values that are not numbers (e.g. the hex Data of a CRC failure, or a
    GPS hemisphere letter) become empty.
    """
    pairs = pair_columns(df)
    if not pairs:
        raise SystemExit("These rows have no field name/value columns.")
    long = pl.concat([
        df.select(
            pl.col(col(1)).alias("time"),
            pl.col(key).alias("key"),
            pl.col(value).alias("value"),
        )
        for key, value in pairs
    ])
    return long.drop_nulls("key").with_columns(
        pl.col("time").str.strptime(pl.Datetime, TIME_FORMAT),
        pl.col("value").cast(pl.Float64, strict=False),
    )


def choose_field(long):
    """List the fields in the chosen message and ask which one to save and plot.

    Returns None to keep all of them.
    """
    fields = long["key"].unique(maintain_order=True).to_list()

    print("\nFields in this message:")
    for number, name in enumerate(fields, start=1):
        print(f"  {number:>3}. {name}")

    while True:
        choice = input(
            "\nEnter the number or name of the field to save and plot "
            "(Enter = save all of them, no plot): "
        ).strip()
        if not choice:
            return None
        if choice.isdigit() and 1 <= int(choice) <= len(fields):
            return fields[int(choice) - 1]
        if choice in fields:
            return choice
        print("Not a valid choice, try again.")


def field_segments(long, field):
    """The field's numeric readings in time order, split where there are gaps.

    Returns a list of DataFrames (columns time, value): a new one starts
    wherever readings are more than GAP_SECONDS apart.
    """
    data = long.filter(pl.col("key") == field).drop_nulls("value").sort("time")
    if data.is_empty():
        return []
    gap_ms = pl.col("time").diff().dt.total_milliseconds()
    data = data.with_columns(
        segment=(gap_ms > GAP_SECONDS * 1000).fill_null(False).cum_sum()
    )
    return [
        segment.select("time", "value")
        for segment in data.partition_by("segment", maintain_order=True)
    ]


def plot_field(long, message_id, field):
    """Plot one field against time with matplotlib."""
    segments = field_segments(long, field)
    if not segments:
        print(f"{field} has no numeric values to plot.")
        return

    import matplotlib.pyplot as plt  # only needed for the plot

    plt.figure(figsize=(10, 5))
    for segment in segments:
        plt.plot(
            segment["time"].to_list(),
            segment["value"].to_list(),
            color="tab:blue",
            marker=".",
        )
    plt.title(f"{message_id}: {field} (line broken at gaps > {GAP_SECONDS}s)")
    plt.xlabel("Time")
    plt.ylabel(field)
    plt.grid(True)
    plt.tight_layout()
    plt.show()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Filter CSV logs from tools/hex2csv.py down to one message, "
        "save one of its fields against time to a new CSV, and plot it. "
        "Anything not given here is asked for."
    )
    parser.add_argument(
        "path", nargs="?",
        help=f"a CSV file, or a folder of them (asked for if not given; default {DEFAULT_FOLDER})",
    )
    parser.add_argument(
        "-c", "--column", type=int,
        help="column holding the IDs to filter on, counting from 1: 2 = message "
        "name (default), 3 = source device (asked for if neither -c nor -m is given)",
    )
    parser.add_argument("-m", "--message", help="ID to keep, e.g. PackParameters")
    parser.add_argument(
        "--start", help="start of the time range: a UTC time (15:00, 3pm, "
        '"06/12/2026 15:00") or a flag number',
    )
    parser.add_argument("--end", help="end of the time range, given the same way")
    parser.add_argument("-f", "--field", help="field to save (with the time) and plot, e.g. PackSoc")
    parser.add_argument(
        "-o", "--output", help="CSV file to write (default <ID>_<field>.csv, or <ID>.csv for whole rows)"
    )
    parser.add_argument("--no-plot", action="store_true", help="do not plot")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if args.path is None:
        folder = input(
            f"CSV file, or folder containing the CSV files [{DEFAULT_FOLDER}]: "
        ).strip()
        args.path = folder or DEFAULT_FOLDER
    df = read_csvs(args.path)

    # Cut the log down to a time range. Not asked for when run with -m.
    if args.start or args.end or args.message is None:
        df = select_range(df, args.start, args.end)

    if args.column is not None:
        if not 1 <= args.column <= df.width:
            raise SystemExit(f"--column must be from 1 to {df.width}.")
        id_column = col(args.column)
    elif args.message is not None:
        id_column = col(DEFAULT_ID_COLUMN)
    else:
        preview(df)
        id_column = choose_column(df)

    if args.message is not None:
        if args.message not in id_counts(df, id_column)[id_column].to_list():
            raise SystemExit(f"{args.message} is not in column {id_column[1:]}.")
        chosen = args.message
    else:
        chosen = choose_id(df, id_column)
    filtered = df.filter(pl.col(id_column) == chosen)

    # Pick the field. Not asked for when run with -m and --no-plot.
    field = args.field
    if field is None and not (args.message and args.no_plot):
        field = choose_field(to_long(filtered))
    if field is None:
        result = filtered  # whole rows, in the input's layout (no header row)
    else:
        result = filtered.select(
            pl.col(col(1)).alias("Time"), field_text(filtered, field).alias(field)
        ).drop_nulls(field)
        if result.is_empty():
            raise SystemExit(f"{chosen} has no field {field}.")

    name = f"{chosen}_{field}" if field else chosen
    default_out = "".join(c if c.isalnum() else "_" for c in name) + ".csv"
    out = args.output
    if out is None:
        out = args.message and default_out  # no prompt when run with -m
        out = out or input(f"Output file name [{default_out}]: ").strip() or default_out
    result.write_csv(out, include_header=field is not None)
    print(f"Wrote {result.height} rows to {out}")

    if field and not args.no_plot:
        plot_field(to_long(filtered), chosen, field)


if __name__ == "__main__":
    main()
