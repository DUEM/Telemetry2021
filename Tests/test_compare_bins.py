"""tools/compare_bins.py: compare a car SD card log with the receiver's BIN output."""

import struct

from crccheck.crc import Crc16Modbus

import tools.compare_bins as cb


def make_frame(millis: int, can_id: int, data: bytes) -> bytes:
    """A frame as the board writes it, with its end of frame marker."""
    body = struct.pack("<I", millis) + struct.pack(">H", can_id) + bytes([len(data)]) + data
    return body + struct.pack(">H", Crc16Modbus.calc(body)) + b"\x7e"


def car_session(start=0, seconds=10, restart_at=None):
    """Frames like the car's: 0x303 every 40 ms, 0x301 every 200 ms, 0x111 status every 1000 ms."""
    frames = []
    for t in range(start, start + seconds * 1000, 40):
        millis = t if restart_at is None or t < restart_at else t - restart_at + 5
        frames.append((millis, 0x303, bytes([t % 256, (t >> 8) % 256, 1, 2, 3, 4, 5, 6])))
        if t % 200 == 0:
            frames.append((millis + 1, 0x301, bytes([t % 256, 0, 0, 0, 0, 0, 0, 0])))
        if t % 1000 == 0:
            frames.append((millis + 2, 0x111, bytes([1, 255, 255, 107, 1, 3, 9, 0])))
    return frames


def write(path, frames, prefix=b""):
    path.write_bytes(prefix + b"".join(make_frame(*f) for f in frames))
    return path


def test_identical_window_reports_no_loss(tmp_path):
    car = car_session()
    radio = [f for f in car if 2000 <= f[0] <= 8000]
    text = cb.report(cb.load(write(tmp_path / "car.BIN", car)),
                     cb.load(write(tmp_path / "radio.BIN", radio, prefix=b"\x01\x02\x7e")))
    assert "MISSING from radio:    0 (0.00%)" in text
    assert "same order as the car: yes" in text
    assert "1 bad pieces" in text  # the partial frame at the start of the radio log
    before = sum(1 for f in car if f[0] < 2000)
    after = sum(1 for f in car if f[0] > 8000)
    assert f"before the receiver started: {before}, after it stopped: {after}" in text


def test_missing_and_radio_only_frames_are_found(tmp_path):
    car = car_session()
    radio = [f for f in car if 1000 <= f[0] <= 9000]
    lost = [radio.pop(100), radio.pop(100), radio.pop(200)]
    radio.insert(50, (radio[50][0], 0x7FF, b"\x00"))  # not in the car log
    car_log = cb.load(write(tmp_path / "car.BIN", car))
    radio_log = cb.load(write(tmp_path / "radio.BIN", radio))
    [part] = cb.compare_parts(car_log, radio_log)
    assert sorted((f.millis, f.can_id, f.data) for f in part.missing) == sorted(lost)
    assert [f.can_id for f in part.radio_only] == [0x7FF]
    assert part.received == part.car_in_window - 3
    assert not part.same_order
    text = cb.report(car_log, radio_log)
    assert "MISSING from radio:    3" in text
    assert "radio-only by CAN ID: 0x7FF 1" in text
    assert "missing frames fall in 2 clusters" in text


def test_board_restart_compares_each_run_separately(tmp_path):
    # the board restarted 5 s in: millis start again, and the same millis
    # values occur in both runs
    car = car_session(seconds=10, restart_at=5000)
    radio = [f for f in car[-60:]]  # the end of the second run only
    car_log = cb.load(write(tmp_path / "car.BIN", car))
    assert len(car_log.parts) == 2
    [part] = cb.compare_parts(car_log, cb.load(write(tmp_path / "radio.BIN", radio)))
    assert part.car_part == 1
    assert part.missing == [] and part.radio_only == []
    assert part.car_after == 0


def test_gaps_estimate_frames_lost_before_logging(tmp_path):
    car = car_session(seconds=20)
    # every tenth 0x303 never reached the SD card
    car = [f for i, f in enumerate(car) if not (f[1] == 0x303 and i % 10 == 5)]
    gaps = {g.can_id: g for g in cb.estimate_car_gaps(cb.load(write(tmp_path / "car.BIN", car)).frames)}
    assert gaps[0x303].period_ms == 40
    expected = 500 - sum(1 for f in car if f[1] == 0x303)
    assert gaps[0x303].estimated_missing == expected
    assert gaps[0x301].estimated_missing == 0


def test_status_totals_add_up_the_boards_counts(tmp_path):
    log = cb.load(write(tmp_path / "car.BIN", car_session(seconds=5)))
    totals = cb.status_totals(log.frames)
    assert totals.messages == 5
    assert totals.can_overflows == 15  # 3 in each
    assert totals.max_loop_ms == 9
    assert totals.radio_drops == 0


def test_script_prints_report_with_gaps(tmp_path, capsys):
    car = write(tmp_path / "car.BIN", car_session())
    radio = write(tmp_path / "radio.BIN", car_session()[10:200])
    assert cb.main([str(car), str(radio), "--gaps"]) == 0
    out = capsys.readouterr().out
    assert "Radio loss overall: 0 of 190 frames" in out
    assert "Frames lost on the car before logging" in out
    assert "CAN overflows" in out


def test_missing_file_is_reported(tmp_path, capsys):
    assert cb.main([str(tmp_path / "nothing.BIN"), str(tmp_path / "nothing.BIN")]) == 1
    assert "Cannot read" in capsys.readouterr().err
