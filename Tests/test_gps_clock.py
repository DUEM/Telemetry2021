"""Receiver/gps_clock.py: the laptop clock against GPS time, and the samples sent to chrony."""

import logging
import socket
import struct
from datetime import datetime, timezone

import pytest

from Receiver.can_dbc_decoder import DbcDecoder
from Receiver.gps_clock import (CHRONY_SAMPLE_FORMAT, CHRONY_SAMPLE_MAGIC, GPS_TIME_AGE, GpsClock,
                                chrony_sample)
from Tests.test_can_bus_load import radio_frame

DECODER = DbcDecoder()
TIME_AND_FIX = DECODER.database.get_message_by_name("TimeAndFix")
GPS_TIME = datetime(2026, 9, 19, 10, 0, 7, tzinfo=timezone.utc)


def time_and_fix(when=GPS_TIME, fix=1, year=None, can_id=None):
    """A TimeAndFix radio frame (without its end of frame marker)."""
    data = TIME_AND_FIX.encode({
        "GpsHour": when.hour, "GpsMinute": when.minute, "GpsSeconds": when.second, "GpsDay": when.day,
        "GpsMonth": when.month, "GpsYear": when.year - 2000 if year is None else year,
        "GpsFix": fix, "GpsFixquality": fix,
    }, strict=False)
    return radio_frame(TIME_AND_FIX.frame_id & 0xFFFF if can_id is None else can_id, data)


def clock(set_clock=False, socket_path="/nonexistent/chrony.sock"):
    return GpsClock(set_clock, socket_path, DECODER)


def test_gps_time_is_read_from_time_and_fix():
    assert clock().gps_time(time_and_fix()) == GPS_TIME


@pytest.mark.parametrize("frame", [
    time_and_fix(fix=0),  # no position fix: the module's own clock may be wrong
    time_and_fix(year=80),  # the module's default date before it has the time
    time_and_fix(can_id=0x0F7),  # another message
    time_and_fix()[:-1] + bytes([time_and_fix()[-1] ^ 1]),  # fails its CRC
    b"\x00\x01",  # too short
])
def test_unusable_frames_are_ignored(frame):
    gps = clock()
    assert gps.gps_time(frame) is None
    assert gps.frame(frame, GPS_TIME.timestamp()) is None
    assert gps.take_offset() is None


def test_offset_is_laptop_clock_minus_gps_time():
    gps = clock()
    # the laptop clock reads 2 s after the GPS second began, plus the half second allowed for its age
    offset = gps.frame(time_and_fix(), GPS_TIME.timestamp() + GPS_TIME_AGE + 2.0)
    assert offset == pytest.approx(2.0)


def test_take_offset_averages_and_starts_again():
    gps = clock()
    gps.frame(time_and_fix(), GPS_TIME.timestamp() + GPS_TIME_AGE + 1.0)
    gps.frame(time_and_fix(), GPS_TIME.timestamp() + GPS_TIME_AGE + 2.0)
    assert gps.take_offset() == pytest.approx(1.5)
    assert gps.take_offset() is None


def test_chrony_sample_layout():
    sample = chrony_sample(1789812007.25, -1.5)
    assert len(sample) == struct.calcsize(CHRONY_SAMPLE_FORMAT)
    seconds, microseconds, offset, pulse, leap, _pad, magic = struct.unpack(CHRONY_SAMPLE_FORMAT, sample)
    assert (seconds, microseconds, offset, pulse, leap, magic) == (1789812007, 250000, -1.5, 0, 0, CHRONY_SAMPLE_MAGIC)
    # rounding up to a whole second carries into the seconds
    assert struct.unpack(CHRONY_SAMPLE_FORMAT, chrony_sample(9.9999999, 0.0))[:2] == (10, 0)


@pytest.fixture
def chrony(tmp_path):
    """A socket standing in for chrony's SOCK refclock."""
    path = tmp_path / "chrony.telemetry.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    server.bind(str(path))
    server.settimeout(1)
    yield path, server
    server.close()


def test_samples_are_sent_to_chrony_when_setting_the_clock(chrony, caplog):
    path, server = chrony
    gps = clock(True, str(path))
    caplog.set_level(logging.INFO)
    arrived = GPS_TIME.timestamp() + GPS_TIME_AGE - 3.0  # laptop clock 3 s behind
    gps.frame(time_and_fix(), arrived)

    seconds, microseconds, offset, _pulse, _leap, _pad, magic = struct.unpack(CHRONY_SAMPLE_FORMAT, server.recv(64))
    assert magic == CHRONY_SAMPLE_MAGIC
    assert seconds + microseconds / 1e6 == pytest.approx(arrived, abs=1e-6)
    assert offset == pytest.approx(3.0)  # GPS is 3 s ahead of the laptop clock
    assert "Laptop clock is 3.0 s behind GPS time" in caplog.text
    gps.close()


def test_nothing_is_sent_when_not_setting_the_clock(chrony):
    path, server = chrony
    gps = clock(False, str(path))
    gps.frame(time_and_fix(), GPS_TIME.timestamp())
    server.settimeout(0.1)
    with pytest.raises(socket.timeout):
        server.recv(64)
    assert gps.take_offset() is not None  # still measured, for the dashboard


def test_no_chrony_socket_is_reported_once_and_the_receiver_carries_on(tmp_path, caplog):
    gps = clock(True, str(tmp_path / "missing.sock"))
    for _ in range(3):
        gps.frame(time_and_fix(), GPS_TIME.timestamp())
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "there is no chrony GPS socket" in warnings[0].getMessage()
    assert "gpstime/setup_chrony.py" in warnings[0].getMessage()


def test_receive_records_the_laptop_clock_offset(monkeypatch):
    import itertools
    from types import SimpleNamespace
    from Receiver import LiveTelemetry
    from Receiver.frame_reader import END_OF_FRAME_MARKER
    from Tests.test_live_telemetry import FakeSerial

    ticks = itertools.count()  # monotonic: 1 s each time it is read
    laptop_time = GPS_TIME.timestamp() + GPS_TIME_AGE + 0.25  # laptop clock 0.25 s ahead
    monkeypatch.setattr(LiveTelemetry, "time", SimpleNamespace(
        monotonic=lambda: next(ticks), sleep=lambda seconds: None, time=lambda: laptop_time))
    data = (time_and_fix() + END_OF_FRAME_MARKER) * 3 + b"\x00" * 1000
    port = FakeSerial(data, chunk=50)
    stats = []

    LiveTelemetry.receive(port, store=lambda frame: None, keep_running=lambda: not port.finished(),
                          store_stats=lambda fields, when: stats.append(fields), gps_clock=clock())

    offsets = [fields["LaptopClockOffsetSeconds"] for fields in stats if "LaptopClockOffsetSeconds" in fields]
    assert offsets and offsets[0] == pytest.approx(0.25)
    assert any("LaptopClockOffsetSeconds" not in fields for fields in stats)  # left out when no GPS time arrived
