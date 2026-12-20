"""The laptop XBee's link counters: reset when a session starts, read and
printed when it ends (Receiver/xbee_at.py and LiveTelemetry.py)."""

import pytest

from Receiver import xbee_at
from Receiver.xbee_at import LinkCounters, XBeeError, describe_link_counters, read_link_counters, reset_link_counters


class FakeXBee:
    """An XBee in transparent mode on an open serial port. Radio data from the
    car arrives before each reply, as it may on the telemetry laptop. ATxx
    reads a value, ATxx<value> sets it (OK), unknown commands get ERROR."""

    def __init__(self, values, answers=True, radio_data=b"\x4e\x7e\x14\x00\x07"):
        self.values, self.answers, self.radio_data = dict(values), answers, radio_data
        self.out = bytearray()
        self.sent = []
        self.in_command_mode = False
        self.timeout = None  # as LiveTelemetry opens the port

    @property
    def in_waiting(self):
        return len(self.out)

    def read(self, size=1):
        data, self.out = bytes(self.out[:size]), self.out[size:]
        return data

    def read_until(self, expected=b"\r"):
        i = self.out.find(expected)
        if i < 0:
            data, self.out = bytes(self.out), bytearray()
            return data
        data, self.out = bytes(self.out[:i + 1]), self.out[i + 1:]
        return data

    def reset_input_buffer(self):
        self.out = bytearray()

    def flush(self):
        pass

    def write(self, data):
        self.sent.append(bytes(data))
        if not self.answers:
            return
        if data == b"+++":
            self.in_command_mode = True
            self.out += self.radio_data + b"OK\r"
            return
        if not (self.in_command_mode and data.startswith(b"AT")):
            return
        cmd = data[2:-1].decode()
        self.out += self.radio_data
        if cmd == "CN":
            self.in_command_mode = False
            self.out += b"OK\r"
        elif cmd[:2] in self.values and len(cmd) > 2:
            self.values[cmd[:2]] = cmd[2:]
            self.out += b"OK\r"
        else:
            self.out += (self.values.get(cmd, "ERROR") + "\r").encode()


VALUES = {"GD": "A10E", "ER": "138", "DB": "57"}  # 41230, 312, -87 dBm


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """No real waiting: sleep returns at once and the clock moves on 0.1 s per look."""
    clock = iter(x / 10 for x in range(10**6))
    monkeypatch.setattr(xbee_at.time, "sleep", lambda s: None)
    monkeypatch.setattr(xbee_at.time, "monotonic", lambda: next(clock))


def test_reset_sets_the_counters_to_0_without_saving_settings():
    port = FakeXBee(VALUES)

    assert reset_link_counters(port) is True

    assert port.values["GD"] == "0" and port.values["ER"] == "0"
    commands = [s for s in port.sent if s.startswith(b"AT")]
    assert commands == [b"ATGD0\r", b"ATER0\r", b"ATCN\r"]  # no ATWR: nothing saved
    assert not port.in_command_mode
    assert port.timeout is None  # the receiver's timeout is put back


def test_reset_reports_a_module_that_will_not_reset():
    port = FakeXBee({"DB": "57"})  # GD and ER not supported: ERROR

    assert reset_link_counters(port) is False
    assert not port.in_command_mode


def test_read_counters_despite_radio_data():
    port = FakeXBee(VALUES)

    assert read_link_counters(port) == LinkCounters(good=41230, errors=312, rssi_dbm=-87)
    assert not port.in_command_mode and port.timeout is None


def test_read_counters_unsupported_or_no_packet():
    port = FakeXBee({"ER": "0", "DB": "0"})

    assert read_link_counters(port) == LinkCounters(good=None, errors=0, rssi_dbm=None)


def test_no_xbee_raises_and_keeps_the_timeout():
    port = FakeXBee(VALUES, answers=False)

    with pytest.raises(XBeeError, match="did not answer"):
        read_link_counters(port)
    assert port.timeout is None
    assert [s for s in port.sent if s.startswith(b"AT")] == []


def test_describe_a_session():
    line = describe_link_counters(LinkCounters(41230, 312, -87), since_reset=True, seconds=5000)

    assert line == ("Laptop XBee during this session: 41230 good packets (about 8.2 a second), "
                    "312 with errors (0.75 % of packets), last packet received at -87 dBm")


def test_describe_full_counter_not_reset_and_nothing_received():
    line = describe_link_counters(LinkCounters(0xFFFF, None, None), since_reset=False, seconds=9000)

    assert "since it was powered on (not reset at the start)" in line
    assert "65535 good packets (the counter's maximum: there were probably more)" in line
    assert "a second" not in line  # no rate from a full counter
    assert "with errors not supported" in line
    assert line.endswith("no packet received")


def test_describe_no_packets_at_all():
    line = describe_link_counters(LinkCounters(0, 0, None), since_reset=True, seconds=10)

    assert "0 good packets (about 0.0 a second), 0 with errors, no packet received" in line


# LiveTelemetry's start and end of session

@pytest.fixture
def live(monkeypatch):
    import Receiver.LiveTelemetry as live_telemetry
    monkeypatch.setattr("Receiver.receiver_config.xbeeLinkCounters", True)
    return live_telemetry


def test_session_resets_then_prints_the_counters(live, capsys):
    port = FakeXBee(VALUES)

    reset = live.reset_xbee_counters(port)
    assert reset is True
    port.values.update(GD="1F4", ER="5")  # 500 good, 5 with errors during the session
    live.print_xbee_counters(port, reset, seconds=100)

    out = capsys.readouterr().out
    assert "Laptop XBee during this session: 500 good packets (about 5.0 a second), " \
           "5 with errors (0.99 % of packets), last packet received at -87 dBm" in out


def test_session_without_an_xbee_carries_on(live, capsys):
    port = FakeXBee(VALUES, answers=False)

    reset = live.reset_xbee_counters(port)
    live.print_xbee_counters(port, reset, seconds=100)

    out = capsys.readouterr().out
    assert reset is None
    assert "Could not reset the laptop XBee's packet counters" in out
    assert "Could not read the laptop XBee's packet counters" in out


def test_session_counts_since_power_on_if_not_reset(live, capsys):
    port = FakeXBee({"DB": "57"})

    reset = live.reset_xbee_counters(port)
    port.values.update(GD="64", ER="0")
    live.print_xbee_counters(port, reset, seconds=100)

    out = capsys.readouterr().out
    assert reset is False
    assert "would not reset its packet counters" in out
    assert "Laptop XBee since it was powered on (not reset at the start): 100 good packets" in out


def test_off_in_config_sends_nothing(live, monkeypatch, capsys):
    monkeypatch.setattr("Receiver.receiver_config.xbeeLinkCounters", False)
    port = FakeXBee(VALUES)

    assert live.reset_xbee_counters(port) is None
    live.print_xbee_counters(port, None, seconds=100)

    assert port.sent == [] and capsys.readouterr().out == ""
