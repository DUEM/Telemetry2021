"""Compare the car's SD card log with what the receiver got over the radio.

The telemetry board writes every frame to its SD card (YYMMDDNN.BIN) and sends
the same bytes over the radio, where the receiver saves them in its BIN output
(session-logs/BIN/<sessionLogName>-YYYY-MM-DD-HHMMSS.BIN). Comparing the two
shows exactly which frames the radio lost, without needing sequence numbers.

Frames are matched on their content: the board's millis timestamp, CAN ID and
data. The receiver usually runs for only part of the car's session, so frames
are compared only between the first and last frame the receiver got (by the
car's millis). Car frames outside that window were sent while the receiver
was not running, and are reported separately, not as lost.

If the board restarted during a log (its millis went back), each log is split
into one part per run of the board, and each radio part is compared with the
car part it matches best.

With --gaps, it also estimates the frames lost on the car itself, before they
were logged, from gaps in each regularly sent CAN ID in the car log, and adds
up the board's own counts from its status messages (0x111). Neither log can
contain those frames, so this is the only way to see them.

usage:
    python3 tools/compare_bins.py [-h] [--gaps] [--clusters N] CAR_BIN RADIO_BIN
example (from the top of the repository):
    python3 tools/compare_bins.py /media/$USER/SDCARD/26120607.BIN \\
        session-logs/BIN/telem-received-2026-12-06-150835.BIN --gaps

See tools/README.md for how to read the report.
"""

import argparse
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import List, NamedTuple, Tuple

# Run as a script (python3 tools/<name>.py), so put the repository root on the
# import path to find the Receiver package. Works from any directory.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from Receiver.frame_reader import frame_is_complete, read_frames  # noqa: E402

STATUS_ID = 0x111  # SystemStatusMessages (dbc/Telemetry.dbc)
# A restart of the board: millis goes back by more than this (ms). Smaller
# steps back are frames logged slightly out of order, not a restart.
RESTART_STEP_MS = 1000
# Missing frames closer together than this (ms) are reported as one cluster
CLUSTER_GAP_MS = 200


class Frame(NamedTuple):
    millis: int  # board's millis when the frame was sent
    can_id: int
    data: bytes


class Log(NamedTuple):
    path: Path
    frames: List[Frame]  # complete frames, in file order
    bad_pieces: int  # pieces that are not a complete frame (CRC or length wrong)
    parts: List[List[Frame]]  # frames split at each restart of the board


def load(path) -> Log:
    """Read a BIN file (SD card log or receiver BIN output)."""
    frames, bad = [], 0
    for piece in read_frames(path):
        if frame_is_complete(piece):
            frames.append(Frame(
                int.from_bytes(piece[0:4], "little"),
                int.from_bytes(piece[4:6], "big"),
                bytes(piece[7:-2]),
            ))
        elif len(piece):
            bad += 1
    return Log(Path(path), frames, bad, split_at_restarts(frames))


def split_at_restarts(frames: List[Frame]) -> List[List[Frame]]:
    """One list of frames per run of the board (millis restarts from 0)."""
    parts, current = [], []
    for frame in frames:
        if current and frame.millis + RESTART_STEP_MS < current[-1].millis:
            parts.append(current)
            current = []
        current.append(frame)
    if current:
        parts.append(current)
    return parts


class PartComparison(NamedTuple):
    car_part: int  # index into Log.parts
    radio_part: int
    start_ms: int  # radio window, car millis
    end_ms: int
    car_in_window: int  # car frames sent while the receiver was running
    received: int  # of those, how many the receiver got
    missing: List[Frame]  # car frames in the window the receiver did not get
    radio_only: List[Frame]  # received frames that are not in the car log
    same_order: bool  # received frames are the car's, in the same order
    car_before: int  # car frames before the receiver's first frame
    car_after: int  # car frames after the receiver's last frame


def compare_parts(car: Log, radio: Log) -> List[PartComparison]:
    """Compare each radio part with the car part it shares most frames with."""
    results = []
    car_counts = [Counter(part) for part in car.parts]
    for r, radio_part in enumerate(radio.parts):
        radio_count = Counter(radio_part)
        c = max(range(len(car.parts)), key=lambda i: sum((car_counts[i] & radio_count).values()))
        car_part = car.parts[c]
        start, end = radio_part[0].millis, radio_part[-1].millis
        window = [f for f in car_part if start <= f.millis <= end]
        window_count = Counter(window)
        missing = sorted((window_count - radio_count).elements())
        radio_only = sorted((radio_count - car_counts[c]).elements())
        results.append(PartComparison(
            car_part=c,
            radio_part=r,
            start_ms=start,
            end_ms=end,
            car_in_window=len(window),
            received=sum((window_count & radio_count).values()),
            missing=missing,
            radio_only=radio_only,
            same_order=window == radio_part,
            car_before=sum(1 for f in car_part if f.millis < start),
            car_after=sum(1 for f in car_part if f.millis > end),
        ))
    return results


def clusters(frames: List[Frame], gap_ms: int = CLUSTER_GAP_MS) -> List[Tuple[int, int, int]]:
    """Group frames (sorted by millis) into (first ms, last ms, count) runs."""
    groups = []
    for frame in sorted(frames):
        if groups and frame.millis - groups[-1][1] <= gap_ms:
            first, _, n = groups[-1]
            groups[-1] = (first, frame.millis, n + 1)
        else:
            groups.append((frame.millis, frame.millis, 1))
    return groups


class IdGaps(NamedTuple):
    can_id: int
    period_ms: float  # median interval between frames
    logged: int
    estimated_missing: int


def estimate_car_gaps(frames: List[Frame], min_frames: int = 20) -> List[IdGaps]:
    """Estimate frames lost before logging, from gaps in regularly sent IDs.

    For each CAN ID with at least `min_frames` frames in one run of the board,
    the usual interval is the median gap between its frames; a gap of about
    n intervals means n - 1 frames are missing. This is an estimate: an ID
    sent only some of the time (e.g. GPS messages, only with a fix) shows
    gaps that are not losses, and if most of an ID's frames were lost, its
    median interval is too long and the loss is underestimated.
    """
    times = defaultdict(list)  # (run of the board, CAN ID) -> millis
    for run, part in enumerate(split_at_restarts(frames)):
        for frame in part:
            times[(run, frame.can_id)].append(frame.millis)
    logged_by_id, gaps_by_id = Counter(), defaultdict(list)  # gaps never span a restart
    for (_, can_id), ts in times.items():
        logged_by_id[can_id] += len(ts)
        gaps_by_id[can_id].extend(b - a for a, b in zip(ts, ts[1:]))
    result = []
    for can_id, logged in sorted(logged_by_id.items()):
        gaps = gaps_by_id[can_id]
        if logged < min_frames or not gaps:
            continue
        period = statistics.median(gaps)
        if period <= 0:
            continue
        missing = sum(round(g / period) - 1 for g in gaps if round(g / period) > 1)
        result.append(IdGaps(can_id, period, logged, missing))
    return result


class StatusTotals(NamedTuple):
    messages: int
    can_overflows: int  # byte 5: CAN controller receive overflows
    max_loop_ms: int  # byte 6: longest loop() seen
    radio_drops: int  # byte 7: frames left out of the radio stream


def status_totals(frames: List[Frame]) -> StatusTotals:
    """Add up the board's own counts from its status messages (0x111)."""
    status = [f.data for f in frames if f.can_id == STATUS_ID and len(f.data) >= 8]
    return StatusTotals(
        messages=len(status),
        can_overflows=sum(d[5] for d in status),
        max_loop_ms=max((d[6] for d in status), default=0),
        radio_drops=sum(d[7] for d in status),
    )


def _seconds(ms: int) -> str:
    return f"{ms / 1000:.1f} s"


def _percent(part: int, whole: int) -> str:
    return f"{100 * part / whole:.2f}%" if whole else "-"


def report(car: Log, radio: Log, show_gaps: bool = False, max_clusters: int = 15) -> str:
    """The comparison as text, as printed by the script."""
    out = []
    for name, log in (("Car SD log", car), ("Radio log ", radio)):
        if log.frames:
            span = f"millis {_seconds(log.frames[0].millis)} .. {_seconds(log.frames[-1].millis)}"
        else:
            span = "no complete frames"
        restarts = len(log.parts) - 1
        out.append(
            f"{name}  {log.path.name}: {len(log.frames)} good frames, {log.bad_pieces} bad pieces, "
            f"{span}" + (f", board restarted {restarts} times" if restarts else "")
        )
    duplicates = {name: sum(n - 1 for n in Counter(log.frames).values() if n > 1)
                  for name, log in (("car", car), ("radio", radio))}
    out.append(f"Exact duplicate frames: car {duplicates['car']}, radio {duplicates['radio']}")

    if not car.frames or not radio.frames:
        out.append("\nNothing to compare: a log has no complete frames.")
        return "\n".join(out)

    total_window = total_received = 0
    for p in compare_parts(car, radio):
        total_window += p.car_in_window
        total_received += p.received
        heading = "\nWhile the receiver was running"
        if len(car.parts) > 1 or len(radio.parts) > 1:
            heading += f" (radio part {p.radio_part + 1}, car part {p.car_part + 1})"
        out.append(f"{heading}: car millis {_seconds(p.start_ms)} .. {_seconds(p.end_ms)} "
                   f"({(p.end_ms - p.start_ms) / 1000:.1f} s)")
        out.append(f"  car frames sent:       {p.car_in_window}")
        out.append(f"  received by radio:     {p.received}")
        out.append(f"  MISSING from radio:    {len(p.missing)} ({_percent(len(p.missing), p.car_in_window)})")
        out.append(f"  radio-only frames:     {len(p.radio_only)}")
        out.append(f"  same order as the car: {'yes' if p.same_order else 'no'}")
        out.append(f"  car frames sent before the receiver started: {p.car_before}, "
                   f"after it stopped: {p.car_after} (not radio losses)")
        if p.missing:
            by_id = Counter(f.can_id for f in p.missing).most_common(15)
            out.append("  missing by CAN ID: " + ", ".join(f"0x{i:03X} {n}" for i, n in by_id))
            groups = clusters(p.missing)
            out.append(f"  missing frames fall in {len(groups)} clusters"
                       + (f" (first {max_clusters})" if len(groups) > max_clusters else "") + ":")
            for first, last, n in groups[:max_clusters]:
                out.append(f"    {first / 1000:9.2f} .. {last / 1000:9.2f} s  {n} frames")
        if p.radio_only:
            by_id = Counter(f.can_id for f in p.radio_only).most_common(10)
            out.append("  radio-only by CAN ID: " + ", ".join(f"0x{i:03X} {n}" for i, n in by_id))

    out.append(f"\nRadio loss overall: {total_window - total_received} of {total_window} frames "
               f"({_percent(total_window - total_received, total_window)})")

    if show_gaps:
        out.append("\nFrames lost on the car before logging (estimated from gaps in the car log):")
        out.append("  ID     period ms  logged  est. missing")
        all_missing = all_expected = 0
        for g in estimate_car_gaps(car.frames):
            all_missing += g.estimated_missing
            all_expected += g.logged + g.estimated_missing
            if g.estimated_missing:
                out.append(f"  0x{g.can_id:03X}  {g.period_ms:9.0f}  {g.logged:6}  {g.estimated_missing:6} "
                           f"({_percent(g.estimated_missing, g.logged + g.estimated_missing)})")
        out.append(f"  all regularly sent IDs: {all_missing} of {all_expected} "
                   f"({_percent(all_missing, all_expected)})")
        s = status_totals(car.frames)
        if s.messages:
            out.append(f"  board's status messages ({s.messages}): CAN overflows {s.can_overflows}, "
                       f"radio drops {s.radio_drops}, longest loop {s.max_loop_ms} ms")
            out.append("  (firmware from before December 2026 always reports 0 for these)")
    return "\n".join(out)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare the car's SD card log with the receiver's BIN output, frame by frame.",
    )
    parser.add_argument("car_bin", help="SD card log from the car (YYMMDDNN.BIN)")
    parser.add_argument("radio_bin", help="receiver's BIN output for the same session")
    parser.add_argument("--gaps", action="store_true",
                        help="also estimate frames lost on the car before logging, from gaps in the car log")
    parser.add_argument("--clusters", type=int, default=15, metavar="N",
                        help="list at most N clusters of missing frames (default 15)")
    args = parser.parse_args(argv)
    try:
        car, radio = load(args.car_bin), load(args.radio_bin)
    except OSError as e:
        print(f"Cannot read {e.filename}: {e.strerror}", file=sys.stderr)
        return 1
    print(report(car, radio, show_gaps=args.gaps, max_clusters=args.clusters))
    return 0


if __name__ == "__main__":
    sys.exit(main())
