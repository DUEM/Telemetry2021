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
the chosen column with their row counts, and writes a new CSV that contains
only the rows of the chosen message (in the same layout as the input). It
then plots a chosen field of that message against time with matplotlib. The
line is broken wherever readings are more than GAP_SECONDS apart, so missing
data is not drawn as a straight line.

Anything not given on the command line is asked for:

    python3 tools/csv_filter.py                       # ask for everything
    python3 tools/csv_filter.py logs/ -m PackParameters -f PackSoc
    python3 tools/csv_filter.py 230718.csv -m Velocity -f VehicleVelocity -o v.csv --no-plot
"""

import argparse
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
        frames.append(df.rename({old: col(n) for n, old in enumerate(df.columns, 1)}))
    widths = {frame.width for frame in frames}
    if len(widths) > 1:
        raise SystemExit(
            f"The CSV files have different numbers of columns ({sorted(widths)}): "
            "they are not all from tools/hex2csv.py."
        )
    return pl.concat(frames)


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
    last_pair_col = df.width - TRAILING_COLUMNS  # last column holding a value
    pairs = [
        (col(i), col(i + 1))
        for i in range(FIRST_PAIR_COLUMN, last_pair_col, 2)
    ]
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
    """List the fields in the chosen message and ask which one to plot."""
    fields = long["key"].unique(maintain_order=True).to_list()

    print("\nFields available to plot:")
    for number, name in enumerate(fields, start=1):
        print(f"  {number:>3}. {name}")

    while True:
        choice = input("\nEnter the number or name of the field to plot: ")
        choice = choice.strip()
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
        "save those rows to a new CSV, and plot one of its fields against time. "
        "Anything not given here is asked for."
    )
    parser.add_argument(
        "path", nargs="?",
        help=f"a CSV file, or a folder of them (asked for if not given; default {DEFAULT_FOLDER})",
    )
    parser.add_argument(
        "-c", "--column", type=int,
        help=f"column holding the IDs to filter on, counting from 1: 2 = message "
        f"name (default), 3 = source device (asked for if neither -c nor -m is given)",
    )
    parser.add_argument("-m", "--message", help="ID to keep, e.g. PackParameters")
    parser.add_argument("-f", "--field", help="field to plot, e.g. PackSoc")
    parser.add_argument(
        "-o", "--output", help="CSV file for the filtered rows (default <ID>.csv)"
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

    safe_name = "".join(c if c.isalnum() else "_" for c in chosen)
    default_out = f"{safe_name}.csv"
    out = args.output
    if out is None:
        out = args.message and default_out  # no prompt when run with -m
        out = out or input(f"Output file name [{default_out}]: ").strip() or default_out
    filtered.write_csv(out, include_header=False)
    print(f"Wrote {filtered.height} rows to {out}")

    if args.no_plot:
        return
    long = to_long(filtered)
    if args.field is not None:
        if args.field not in long["key"].to_list():
            raise SystemExit(f"{chosen} has no field {args.field}.")
        field = args.field
    else:
        field = choose_field(long)
    plot_field(long, chosen, field)


if __name__ == "__main__":
    main()
