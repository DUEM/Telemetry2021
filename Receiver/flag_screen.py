"""The receiver's split screen: the messages on top, and the flags below.

A flag marks a moment in the data with a type (from flagTypes in config.yml)
and a label, e.g. "Pitstop: changed front left tyre". It is saved in the CSV
and InfluxDB (not in the BIN), at the car's time when Enter was pressed, or
at another time chosen with the arrow keys (e.g. for something missed).

New messages come in at the bottom of their panel and push the old ones up,
one at a time as they arrive. The flags panel is redrawn when a key is pressed,
and every CLOCK_SECONDS for the clock.

The receiver calls `update` on every pass of its loop. It never waits for a
key, so messages are still received while a label is being typed. If the screen
fails, it closes and the receiver carries on, printing the messages as text.
"""

import curses
import logging
import string
import sys
import time
from collections import deque
from datetime import timedelta

logger = logging.getLogger(__name__)

# No commas, = or quotes: the CSV output separates a message's values with them
LABEL_CHARACTERS = string.ascii_letters + string.digits + " -_."

MESSAGES_KEPT = 20000  # for scrolling back, about 3.5 minutes
CLOCK_SECONDS = 0.2  # redraw the flags panel this often, for the clock
LINES_LEFT = 20  # the last messages, printed when the screen closes
WHEEL_LINES = 3  # moved by one step of the mouse wheel or trackpad
SMALLEST_HEIGHT, SMALLEST_WIDTH = 16, 40

# What up and down add to a flag's time: a day, hour, minute or second
TIME_STEPS = [timedelta(days=1), timedelta(hours=1), timedelta(minutes=1), timedelta(seconds=1)]

ENTER = (curses.KEY_ENTER, 10, 13)
SPACE, ESC = ord(" "), 27
BACKSPACE = (curses.KEY_BACKSPACE, 8, 127)


class MessageLog(logging.Handler):
    """Sends the log lines to the screen, instead of printing them."""

    def __init__(self, screen):
        super().__init__()
        self.screen = screen

    def emit(self, record):
        text = record.getMessage().replace("\n", " ")
        if record.levelno >= logging.WARNING:
            text = f"{record.levelname}: {text}"
            self.screen.warnings.append(text)
        self.screen.new_message(text)


class FlagScreen:
    def __init__(self, terminal, flag_types, car_time, store_flag, saving=True):
        """
        Args:
            terminal: the whole curses window
            flag_types: the types to choose from
            car_time: function giving the car's time now, or None if there has
                been no message yet
            store_flag: function(type, label, time) that saves a flag
            saving: False if no output that keeps flags is turned on
        """
        self.terminal = terminal
        self.flag_types = flag_types
        self.car_time = car_time
        self.store_flag = store_flag
        self.saving = saving

        self.messages = deque(maxlen=MESSAGES_KEPT)
        self.not_shown = deque()  # messages not shown yet
        self.back = 0  # lines scrolled back from the newest message
        self.warnings = deque(maxlen=20)  # printed again when the screen closes
        self.flags = []  # the flags saved, as text
        self.note = ""
        self.open = True
        self._last_draw = 0.0  # time.monotonic() when the flags panel was drawn
        self._old_handlers = None
        self._start_again()
        self._layout()

    def _start_again(self):
        """No flag open."""
        self.step = "waiting"  # then "type", then "label" (and the time)
        self.flag_time = None
        self.time_part = 2  # which of TIME_STEPS up and down change: minutes
        self.choice = None  # no type chosen, so holding Enter down cannot save a flag
        self.label = ""

    # ---- called by the receiver ----

    def new_message(self, text):
        """Keep a message for the next `update`: it may come from another thread."""
        self.not_shown.append(text)

    def update(self):
        """Act on any keys pressed, and show what has changed. Never waits."""
        if not self.open:
            return
        try:
            self._show_new_messages()
            key = self.terminal.getch()
            pressed = key != -1  # -1: no key waiting
            while key != -1:
                self.key(key)
                key = self.terminal.getch()
            if pressed or time.monotonic() - self._last_draw >= CLOCK_SECONDS:
                self._draw_flags()
                self._last_draw = time.monotonic()
            curses.doupdate()
        except Exception as e:
            self._fail(e)

    def _fail(self, error):
        self.close()
        logger.error("The split screen stopped (%r): carrying on without it, flags cannot be added", error)

    def close(self):
        """Put the terminal back to normal, and print messages as usual again."""
        if not self.open:
            return
        self.open = False
        if self._old_handlers is None:  # not started by open_flag_screen
            return
        logging.getLogger().handlers[:] = self._old_handlers
        curses.nocbreak()
        self.terminal.keypad(False)
        curses.echo()
        curses.endwin()
        # these were only on the split screen: the last messages show what was
        # happening when it stopped
        last = [*self.messages, *self.not_shown][-LINES_LEFT:]
        for line in [w for w in self.warnings if w not in last] + last:
            print(line)

    # ---- keys ----

    def key(self, key):
        """Act on one key press. The messages can be scrolled whatever the flags
        panel is doing: with the mouse wheel, trackpad, Page Up or Page Down."""
        page = max(self.terminal.getmaxyx()[0] // 2, 1)
        if key == curses.KEY_RESIZE:
            self._layout()
        elif key == curses.KEY_MOUSE:
            self._mouse()
        elif key == curses.KEY_PPAGE:
            self._scroll(page)
        elif key == curses.KEY_NPAGE:
            self._scroll(-page)
        elif key == curses.KEY_END:
            self._scroll(-len(self.messages))
        elif key == curses.KEY_UP and self.step == "waiting":
            self._scroll(1)
        elif key == curses.KEY_DOWN and self.step == "waiting":
            self._scroll(-1)
        elif self.step == "type":
            self._type_key(key)
        elif self.step == "label":
            self._label_key(key)
        elif key in ENTER or key == SPACE:
            self._start_flag()
        elif key == ESC:
            self._scroll(-len(self.messages))

    def _mouse(self):
        try:
            buttons = curses.getmouse()[4]
        except curses.error:  # nothing to read
            return
        if buttons & curses.BUTTON4_PRESSED:  # wheel up
            self._scroll(WHEEL_LINES)
        elif buttons & curses.BUTTON5_PRESSED:  # wheel down
            self._scroll(-WHEEL_LINES)

    def _show_new_messages(self):
        while self.not_shown:
            text = self.not_shown.popleft()
            self.messages.append(text)
            if self.back:  # scrolled back: keep showing the same lines
                self.back = min(self.back + 1, len(self.messages) - 1)
            elif self.big_enough:
                self._add_line(text)
                self.messages_panel.noutrefresh()

    def _scroll(self, lines):
        self.back = min(max(self.back + lines, 0), max(len(self.messages) - 1, 0))
        self._draw_messages()

    def _start_flag(self):
        now = self.car_time()
        if now is None:
            self.note = "No messages from the car yet, so there is no time to give a flag"
            return
        self.note = ""
        self.flag_time = now
        self.step = "type"

    def _type_key(self, key):
        last = len(self.flag_types) - 1
        if key == curses.KEY_DOWN:
            self.choice = 0 if self.choice is None else min(self.choice + 1, last)
        elif key == curses.KEY_UP:
            self.choice = last if self.choice is None else max(self.choice - 1, 0)
        elif (key in ENTER or key == SPACE) and self.choice is not None:
            self.step = "label"
        elif key == ESC:
            self._start_again()

    def _label_key(self, key):
        """Type the label, and change the time with the arrow keys."""
        if key in ENTER:
            self._save_flag()
        elif key == ESC:
            self.step = "type"
        elif key == curses.KEY_LEFT:
            self.time_part = max(self.time_part - 1, 0)
        elif key == curses.KEY_RIGHT:
            self.time_part = min(self.time_part + 1, len(TIME_STEPS) - 1)
        elif key == curses.KEY_UP:
            self.flag_time += TIME_STEPS[self.time_part]
        elif key == curses.KEY_DOWN:
            self.flag_time -= TIME_STEPS[self.time_part]
        elif key in BACKSPACE:
            self.label = self.label[:-1]
        elif 0 <= key < 128 and chr(key) in LABEL_CHARACTERS:
            self.label += chr(key)

    def _save_flag(self):
        flag_type, label = self.flag_types[self.choice], self.label.strip()
        self.store_flag(flag_type, label, self.flag_time)
        self.flags.append(f"{self.flag_time:%H:%M:%S}  {flag_type}" + (f": {label}" if label else ""))
        self._start_again()

    # ---- drawing ----

    def _layout(self):
        """Make the two panels, at the start and when the window changes size."""
        height, width = self.terminal.getmaxyx()
        self.terminal.erase()
        self.big_enough = height >= SMALLEST_HEIGHT and width >= SMALLEST_WIDTH
        if not self.big_enough:
            self.terminal.addnstr(0, 0, "Make this window bigger", max(width - 1, 0))
        self.terminal.refresh()
        if not self.big_enough:
            return
        flags_height = min(len(self.flag_types) + 4, height // 2)
        top = height - flags_height  # the first row of the flags panel
        self.messages_frame = curses.newwin(top, width, 0, 0)
        self.messages_panel = curses.newwin(top - 2, width - 2, 1, 1)
        self.messages_panel.scrollok(True)
        self.flags_panel = curses.newwin(flags_height, width, top, 0)
        self._draw_messages()
        self._draw_flags()

    def _add_line(self, text):
        """Move the messages up one line, and write the new one at the bottom."""
        rows, width = self.messages_panel.getmaxyx()
        bad = text.startswith(("WARNING", "ERROR", "CRITICAL")) or text.endswith("CRC FAIL")
        self.messages_panel.scroll(1)
        self.messages_panel.addnstr(rows - 1, 0, text, width - 1, self._red() if bad else 0)

    def _draw_messages(self):
        """Draw the whole messages panel: only after scrolling or a size change."""
        if not self.big_enough:
            return
        title = f" Messages: {self.back} lines back, End for the newest " if self.back else " Messages "
        self.messages_frame.erase()
        self.messages_frame.box()
        self.messages_frame.addnstr(0, 2, title, self.messages_frame.getmaxyx()[1] - 4,
                                    curses.A_REVERSE if self.back else 0)
        self.messages_frame.noutrefresh()
        rows = self.messages_panel.getmaxyx()[0]
        end = len(self.messages) - self.back
        self.messages_panel.erase()
        for text in list(self.messages)[max(0, end - rows):end]:
            self._add_line(text)
        self.messages_panel.noutrefresh()

    def _draw_flags(self):
        if not self.big_enough:
            return
        self.flags_panel.erase()
        self.flags_panel.box()
        self._flags_text(0, " Flags ")
        rows = self.flags_panel.getmaxyx()[0] - 4  # without the borders, top line and help
        if self.step == "waiting":
            self._draw_waiting(rows)
            help_text = "Enter: add flag   up/down: scroll messages   Ctrl-C: stop"
        else:
            self._flags_text(1, f"NEW FLAG at {self.flag_time:%H:%M:%S} UTC", curses.A_BOLD)
            if self.step == "type":
                self._draw_types(rows)
                help_text = "up/down: choose   Enter: next   Esc: cancel   PgUp/PgDn: scroll messages"
            else:
                self._draw_label()
                help_text = "Type a label   arrows: change the time   Enter: save   Esc: back"
        self._flags_text(rows + 2, help_text, curses.A_DIM)
        self.flags_panel.noutrefresh()

    def _flags_text(self, row, text, style=0, column=2):
        """Write in the flags panel, cut off at its right border."""
        height, width = self.flags_panel.getmaxyx()
        if column < width - 2 and 0 <= row < height - 1:
            self.flags_panel.addnstr(row, column, text, width - column - 2, style)

    def _draw_waiting(self, rows):
        button = "[ Add flag ]"
        self._flags_text(1, button, curses.A_REVERSE)
        now = self.car_time()
        if now is None:
            status = "waiting for the car"
        else:
            status = f"car {now:%H:%M:%S} UTC"
            self.note = ""
        self._flags_text(1, status, column=len(button) + 5)
        row = 2
        note = self.note if self.saving else "FLAGS ARE NOT BEING SAVED: turn on CSV or InfluxDB logging"
        if note:
            self._flags_text(row, note, self._red())
            row, rows = row + 1, rows - 1
        for i, flag in enumerate(self.flags[-rows:]):
            self._flags_text(row + i, flag)

    def _draw_types(self, rows):
        first = max(0, (self.choice or 0) - rows + 1)  # scroll the list if it does not fit
        for i, name in enumerate(self.flag_types[first:first + rows]):
            chosen = first + i == self.choice
            self._flags_text(2 + i, ("> " if chosen else "  ") + name, curses.A_REVERSE if chosen else 0)

    def _draw_label(self):
        text = f"{self.flag_types[self.choice]}: {self.label}_"
        self._flags_text(2, text[-(self.flags_panel.getmaxyx()[1] - 4):], curses.A_BOLD)  # the end, if too long
        self._flags_text(3, "Time:")
        column = 9
        for i, (part, after) in enumerate((("%a %d %b", "  "), ("%H", ":"), ("%M", ":"), ("%S", " UTC"))):
            part = self.flag_time.strftime(part)
            self._flags_text(3, part, curses.A_REVERSE if i == self.time_part else 0, column)
            self._flags_text(3, after, column=column + len(part))
            column += len(part + after)

    @staticmethod
    def _red():
        return curses.A_BOLD | (curses.color_pair(1) if curses.has_colors() else 0)


def open_flag_screen(flag_types, car_time, store_flag, saving=True):
    """Start the split screen, or return None if this is not a terminal that
    can show it (the receiver then prints the messages as plain text)."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    try:
        curses.setupterm()  # an unknown terminal fails here, where it can be caught
        terminal = curses.initscr()
    except curses.error as e:
        print(f"No split screen in this terminal ({e}): flags cannot be added")
        return None
    curses.noecho()
    curses.cbreak()
    curses.set_escdelay(25)  # ms: otherwise Esc takes a second to be noticed
    terminal.keypad(True)  # arrow keys as single keys
    terminal.nodelay(True)  # getch never waits for a key
    if hasattr(curses, "BUTTON5_PRESSED"):  # not in very old versions of curses
        # otherwise the terminal sends the wheel as up and down arrow keys, which
        # would change the time of a flag. Ask for clicks too, although they are not
        # used: getch waits for the next key after a click that was not asked for
        curses.mousemask(curses.ALL_MOUSE_EVENTS)
        curses.mouseinterval(0)  # do not wait to see if a click is a double click
    try:
        curses.curs_set(0)
    except curses.error:
        pass  # this terminal cannot hide its cursor
    if curses.has_colors():
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_RED, -1)
    screen = FlagScreen(terminal, flag_types, car_time, store_flag, saving)
    root = logging.getLogger()
    screen._old_handlers = root.handlers[:]
    root.handlers[:] = [MessageLog(screen)]
    return screen
