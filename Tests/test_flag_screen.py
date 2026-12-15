"""Flags added on the laptop: the split screen's keys, and how flags are stored."""

import csv
import curses
import sys
from datetime import datetime, timedelta, timezone

import pytest

import Receiver
from Receiver import LiveTelemetry, receiver_config, telemetry_storer
from Receiver.flag_screen import ESC, FlagScreen

NOON = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
ENTER, UP, DOWN, LEFT, RIGHT = 10, curses.KEY_UP, curses.KEY_DOWN, curses.KEY_LEFT, curses.KEY_RIGHT


class FakeWindow:
    """Gives the keys waiting, and can be drawn on, but only inside its edges."""

    def __init__(self, height=24, width=80):
        self.size = (height, width)
        self.keys = []
        self.erase()

    def getch(self):
        return self.keys.pop(0) if self.keys else -1

    def getmaxyx(self):
        return self.size

    def erase(self):
        self.lines = [""] * self.size[0]

    def scroll(self, lines):
        self.lines = self.lines[lines:] + [""] * lines

    def addnstr(self, row, column, text, n, style=0):
        assert 0 <= row < self.size[0] and 0 <= column < self.size[1]
        assert column + len(text[:n]) < self.size[1]
        line = self.lines[row].ljust(column)
        self.lines[row] = line[:column] + text[:n] + line[column + len(text[:n]):]

    def do_nothing(self, *args):
        pass

    box = refresh = noutrefresh = scrollok = do_nothing

    @property
    def text(self):
        return "\n".join(self.lines)


@pytest.fixture
def screen(monkeypatch):
    """A screen whose car clock moves on 1 s each time it is read."""
    monkeypatch.setattr(curses, "has_colors", lambda: False)
    monkeypatch.setattr(curses, "newwin", lambda height, width, top, left: FakeWindow(height, width))
    monkeypatch.setattr(curses, "doupdate", lambda: None)
    saved, clock = [], [NOON]

    def car_time():
        clock[0] += timedelta(seconds=1)
        return clock[0]

    screen = FlagScreen(FakeWindow(), ["Measure", "Test", "Other"], car_time, lambda *flag: saved.append(flag))
    screen.saved, screen.clock = saved, clock
    screen.press = lambda *keys: [screen.key(ord(k) if isinstance(k, str) else k) for k in keys]
    return screen


def test_flag_has_the_time_it_was_started_not_saved(screen):
    screen.press(ENTER)
    started = screen.clock[0]
    screen.clock[0] += timedelta(seconds=30)  # slow typing
    screen.press(DOWN, ENTER, *"coastdown start", ENTER)
    assert screen.saved == [("Measure", "coastdown start", started)]


def test_each_flag_gets_a_new_time_after_a_cancel(screen):
    screen.press(ENTER)
    cancelled = screen.clock[0]
    screen.press(ESC, ENTER, DOWN, ENTER, ENTER)
    assert len(screen.saved) == 1
    assert screen.saved[0][2] > cancelled


def test_holding_enter_or_space_does_not_save_a_flag(screen):
    screen.press(*[ENTER] * 50)
    screen.press(*[" "] * 50)
    assert screen.saved == [] and screen.step == "type"


def test_typing_does_nothing_until_a_flag_is_started(screen):
    screen.press(*"pitstop")
    assert screen.step == "waiting" and screen.saved == []


def test_label_can_be_edited_and_drops_characters_that_break_the_csv(screen):
    screen.press(ENTER, UP, ENTER, *'a,b="c"', 233, "x", curses.KEY_BACKSPACE, 127, "-", ENTER)
    assert screen.saved[0][:2] == ("Other", "ab-")


def test_esc_goes_back_one_step_at_a_time(screen):
    screen.press(ENTER, DOWN, ENTER, "a", ESC)
    assert screen.step == "type"
    screen.press(ESC)
    assert screen.step == "waiting" and screen.saved == []


def test_no_flag_before_the_first_message(screen):
    screen.car_time = lambda: None
    screen.press(ENTER)
    assert screen.step == "waiting"
    screen.update()
    assert "No messages from the car yet" in screen.flags_panel.text
    screen.car_time = lambda: NOON
    screen._draw_flags()  # gone once there are messages
    assert "No messages from the car yet" not in screen.flags_panel.text


def test_newest_message_is_at_the_bottom_from_the_start(screen):
    screen.new_message("first")
    screen.update()
    assert screen.messages_panel.lines[-1] == "first"
    screen.new_message("second")
    screen.update()
    assert screen.messages_panel.lines[-2:] == ["first", "second"]


def test_scrolled_messages_stay_still_when_more_arrive(screen):
    for n in range(100):
        screen.new_message(f"message {n}")
    screen.update()
    screen.press(UP, UP)
    before = list(screen.messages_panel.lines)
    assert before[-1] == "message 97"
    screen.new_message("new")
    screen.update()
    assert screen.messages_panel.lines == before
    screen.press(ESC)  # back to the newest
    assert screen.messages_panel.lines[-1] == "new"


def test_messages_can_be_scrolled_while_a_flag_is_open(screen):
    for n in range(100):
        screen.new_message(f"message {n}")
    screen.update()
    screen.press(ENTER, curses.KEY_PPAGE)
    assert screen.back and screen.step == "type"
    back = screen.back
    screen.press(DOWN)  # chooses a type, does not scroll
    assert screen.choice == 0 and screen.back == back
    screen.press(ENTER, DOWN)  # changes the time, does not scroll
    assert screen.step == "label" and screen.back == back


def test_mouse_wheel_scrolls_the_messages_and_not_the_time(screen, monkeypatch):
    for n in range(100):
        screen.new_message(f"message {n}")
    screen.update()
    screen.press(ENTER, DOWN, ENTER)
    flag_time = screen.flag_time
    wheel = [curses.BUTTON4_PRESSED, curses.BUTTON4_PRESSED, curses.BUTTON5_PRESSED]
    monkeypatch.setattr(curses, "getmouse", lambda: (0, 0, 0, 0, wheel.pop(0)))
    screen.press(curses.KEY_MOUSE, curses.KEY_MOUSE)
    assert screen.messages_panel.lines[-1] == "message 93"
    screen.press(curses.KEY_MOUSE)
    assert screen.messages_panel.lines[-1] == "message 96"
    assert screen.flag_time == flag_time and screen.step == "label"


@pytest.mark.parametrize("size", [(1, 1), (5, 20), (16, 40), (24, 80), (60, 200)])
def test_drawing_fits_in_any_window(screen, size):
    screen.terminal.size = size
    screen.press(curses.KEY_RESIZE)
    screen.new_message("x" * 500)
    screen.update()
    screen.press(ENTER)
    screen._draw_flags()
    screen.press(DOWN, DOWN, DOWN, ENTER, *"a long label " * 30)
    screen._draw_flags()
    assert screen.open


def test_a_screen_error_does_not_stop_the_receiver(screen):
    def broken(*args):
        raise curses.error("broken")

    screen.messages_panel.scroll = broken
    screen.new_message("text")
    screen.update()
    assert not screen.open
    screen.update()  # does nothing
    screen.new_message("text")


def test_warns_if_flags_are_not_saved(screen):
    screen.saving = False
    screen.update()
    assert "NOT BEING SAVED" in screen.flags_panel.text


def test_flag_is_in_the_csv_but_not_the_bin(monkeypatch, nrt_bytes):
    monkeypatch.setattr(receiver_config, "csvEnabled", True)
    monkeypatch.setattr(receiver_config, "binEnabled", True)
    assert telemetry_storer.car_time() is None
    for frame in nrt_bytes[:200]:
        telemetry_storer.store_data(frame)
    when = telemetry_storer.car_time()
    telemetry_storer.store_flag("Pitstop", "changed front left tyre", when)
    telemetry_storer.end_session()

    with open(next(receiver_config.csvOutputFolder.glob("*.csv")), encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows[-1] == [when.isoformat(), "Laptop", "Flag", "Type=Pitstop,Label=changed front left tyre", "True"]
    assert b"tyre" not in next(receiver_config.binOutputFolder.glob("*.BIN")).read_bytes()


def test_time_can_be_changed_while_typing_the_label(screen):
    screen.press(ENTER)
    started = screen.clock[0]
    screen.press(DOWN, ENTER, *"missed", DOWN, DOWN, LEFT, DOWN, LEFT, DOWN, *" it")  # -2 min, -1 h, -1 day
    screen.press(RIGHT, RIGHT, RIGHT, UP, ENTER)  # +1 s
    assert screen.saved == [("Measure", "missed it", started - timedelta(days=1, hours=1, minutes=2, seconds=-1))]


def test_a_flag_can_be_in_the_future(screen):
    screen.press(ENTER, DOWN, ENTER, LEFT, UP, ENTER)
    assert screen.saved[0][2] > screen.clock[0] + timedelta(minutes=59)


def test_no_curses_on_windows(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "curses", None)  # import curses now fails
    monkeypatch.delitem(sys.modules, "Receiver.flag_screen")
    monkeypatch.delattr(Receiver, "flag_screen")
    assert LiveTelemetry.open_flag_screen([], None, None) is None
    assert "flags cannot be added" in capsys.readouterr().out
