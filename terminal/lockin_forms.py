"""LockIN's terminal screens, the parts: colours, text drawing, the add/edit forms and the pop-up boxes."""
from __future__ import annotations

import contextlib
import curses
import textwrap
import time
import unicodedata
from datetime import date, timedelta

from lockin_core import REPEAT_LABELS, REPEATS, Routine, Store, Task, clean_title
from lockin_goals import STEP_REPEATS, Goal
from lockin_pictures import Pictures
from lockin_dates import DAY_NAMES, date_example, day_name, days_ago, effect_text, fmt_stamp, parse_time, plan_date


class Colors:
    ACCENT = 1
    HIGH = 2
    MED = 3
    LOW = 4
    DIM = 5
    SEL = 6
    OK = 7
    BAR = 8
    ACCENT_BAR = 9   # accent text on the top bar / form background
    OK_BAR = 10
    HIGH_BAR = 11
    OK_SEL = 12      # green tick on the selected row
    HEAT = (13, 14, 15, 16, 17, 18)  # Insights' squares: nothing due, none done, then pale to bright green
    BRAND = 19       # the name "LockIN" on the top bar: always LockIN's purple

    # A curses colour pair is stored in the attribute bits, so `cp(A) | cp(B)` silently becomes
    # some other (often undefined → black-on-black) pair. Every combination needs its own pair.

    # A terminal without colours (vt100) gets these instead: the selected row in reverse, highlights in bold
    mono = False
    light = False           # the background is light: LockIN's own colours are the light set
    seen_light = None       # what the terminal said about its background at the start (None: it didn't)
    terminal = True         # around the tasks, use the terminal's own colours (its theme), not LockIN's
    heat_colours = False    # 256 colours: every square is the same ■ and its colour is the shade
    MONO = {SEL: curses.A_REVERSE, OK_SEL: curses.A_REVERSE, HIGH: curses.A_BOLD, HIGH_BAR: curses.A_BOLD,
            ACCENT: curses.A_BOLD, ACCENT_BAR: curses.A_BOLD, DIM: curses.A_DIM, BRAND: curses.A_BOLD}
    extra: dict[int, int] = {}  # attributes a pair comes with (the terminal's own dimmed text)

    # LockIN's own colours, in 256 colours: (text, behind) for a dark and a light background. -1 is the terminal's own.
    # What carries meaning (priorities, ticks, the squares, the name) always comes from here.
    OWN = {
        False: {"accent": 141, "high": 203, "med": 221, "low": 117, "ok": 114, "dim": 244, "text": 250,
                "sel": (7, 237), "bar": 235, "heat": (236, 239, 22, 28, 34, 77)},
        True: {"accent": 97, "high": 160, "med": 130, "low": 31, "ok": 28, "dim": 242, "text": 238,
               "sel": (235, 252), "bar": 254, "heat": (254, 250, 157, 77, 34, 22)},
    }

    @staticmethod
    def choose(settings: dict) -> None:
        """Which colours, from the settings: "colours" (terminal, or lockin) and "terminal_theme" (auto, dark, light)."""
        Colors.terminal = settings.get("colours") != "lockin"
        theme = settings.get("terminal_theme")
        Colors.light = theme == "light" or theme not in ("dark", "light") and bool(Colors.seen_light)

    @staticmethod
    def init() -> None:
        if not curses.has_colors():
            Colors.mono = True
            return
        curses.start_color()
        try:
            curses.use_default_colors()
            bg = -1
        except curses.error:
            bg = curses.COLOR_BLACK
        Colors.extra = {}
        if curses.COLORS < 256:  # 8 or 16 colours: the terminal's, and the shade of a square is in its glyph
            pairs = {Colors.ACCENT: (curses.COLOR_MAGENTA, bg), Colors.HIGH: (curses.COLOR_RED, bg),
                     Colors.MED: (curses.COLOR_YELLOW, bg), Colors.LOW: (curses.COLOR_CYAN, bg),
                     Colors.DIM: (curses.COLOR_WHITE, bg), Colors.SEL: (curses.COLOR_WHITE, curses.COLOR_BLUE),
                     Colors.OK: (curses.COLOR_GREEN, bg), Colors.BAR: (curses.COLOR_WHITE, curses.COLOR_BLACK),
                     Colors.ACCENT_BAR: (curses.COLOR_MAGENTA, curses.COLOR_BLACK),
                     Colors.OK_BAR: (curses.COLOR_GREEN, curses.COLOR_BLACK),
                     Colors.HIGH_BAR: (curses.COLOR_RED, curses.COLOR_BLACK),
                     Colors.OK_SEL: (curses.COLOR_GREEN, curses.COLOR_BLUE),
                     Colors.BRAND: (curses.COLOR_MAGENTA, curses.COLOR_BLACK)}
            heat = (curses.COLOR_WHITE, curses.COLOR_WHITE) + (curses.COLOR_GREEN,) * 4
            Colors.heat_colours = False
        else:
            own = Colors.OWN[Colors.light]
            if Colors.terminal:
                # The surroundings are the terminal's: its background and text, its dimmed text, its blue for what's
                # picked, and its "bright black" (Omarchy's muted) behind the selected row. No fill for the top bar.
                text, accent, sel, bar = -1, curses.COLOR_BLUE, (-1, 8), bg
                Colors.extra = {Colors.DIM: curses.A_DIM}
                dim = -1
            else:
                text, accent, sel, bar, dim = own["text"], own["accent"], own["sel"], own["bar"], own["dim"]
            pairs = {Colors.ACCENT: (accent, bg), Colors.HIGH: (own["high"], bg), Colors.MED: (own["med"], bg),
                     Colors.LOW: (own["low"], bg), Colors.DIM: (dim, bg), Colors.SEL: sel, Colors.OK: (own["ok"], bg),
                     Colors.BAR: (text, bar), Colors.ACCENT_BAR: (accent, bar), Colors.OK_BAR: (own["ok"], bar),
                     Colors.HIGH_BAR: (own["high"], bar), Colors.OK_SEL: (own["ok"], sel[1]),
                     Colors.BRAND: (own["accent"], bar)}
            heat = own["heat"]
            Colors.heat_colours = True
        for pair, (colour, behind) in pairs.items():
            curses.init_pair(pair, colour, behind)
        for pair, colour in zip(Colors.HEAT, heat):
            curses.init_pair(pair, colour, bg)


def show_cursor(on) -> None:
    """Show or hide the text cursor, if the terminal can (vt100 can't hide it)."""
    try:
        curses.curs_set(1 if on else 0)
    except curses.error:
        pass


def cp(n: int) -> int:
    return Colors.MONO.get(n, 0) if Colors.mono else curses.color_pair(n) | Colors.extra.get(n, 0)


def cwidth(ch: str) -> int:
    """Screen columns a character takes: 0 for combining marks (like the strikethrough stroke), 2 for wide
    characters (Chinese, Japanese, Korean, most emoji), else 1."""
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def clip(text: str, n: int) -> str:
    """As much of text as fits in n screen columns."""
    out, seen = [], 0
    for ch in text:
        w = cwidth(ch)
        if seen + w > n:
            break
        seen += w
        out.append(ch)
    return "".join(out)


def vlen(text: str) -> int:
    """Screen columns text takes."""
    return sum(cwidth(ch) for ch in text)


def fit(text: str, n: int) -> str:
    """text cut to n screen columns, ending in … when it had to be cut."""
    return text if vlen(text) <= n else clip(text, max(0, n - 1)) + "…"


def strike(text: str) -> str:
    """Strikethrough via U+0336 (combining long stroke): curses has no strikethrough attribute."""
    return "".join(ch + "\u0336" for ch in text)


def put(win, y: int, x: int, text: str, attr: int = 0) -> None:
    h, w = win.getmaxyx()
    if y < 0 or y >= h or x >= w:
        return
    text = clip(text, max(0, w - x - (1 if y == h - 1 else 0)))
    try:
        win.addstr(y, x, text, attr)
    except curses.error:
        pass


class Mouse:
    """Clicks and the wheel. What's drawn says what a click on it does: every draw() starts with clear() and then
    calls on() for each spot. A spot's action gets the column inside it and whether it's a double-click; it may
    return a key, which then does what it always does."""
    DOUBLE = 0.5  # seconds between the clicks of a double-click, at most
    NEAR = 1      # and columns: a finger on a trackpad moves a little
    OUTSIDE = "outside"  # the "key" for a click beside a pop-up
    # the keys that a footer hint names
    KEYS = {"␣": " ", "⏎": "\n", "Enter": "\n", "Esc": "\x1b", "Tab": "\t", "Bksp": "\x7f", "↑": curses.KEY_UP, "↓": curses.KEY_DOWN,
            "←": curses.KEY_LEFT, "→": curses.KEY_RIGHT, "⇧↑": curses.KEY_SR, "⇧↓": curses.KEY_SF}
    spots: list[tuple] = []
    last = (0.0, -1, -1)  # the click before: when and where
    before: list[tuple] = []  # and the spots there were then

    @staticmethod
    def start() -> None:
        try:
            curses.mousemask(curses.BUTTON1_PRESSED | curses.BUTTON4_PRESSED | curses.BUTTON5_PRESSED)
            curses.mouseinterval(0)  # don't hold a press back to see if it becomes a click
        except curses.error:
            pass  # a terminal without a mouse

    @staticmethod
    def stop() -> None:
        try:
            curses.mousemask(0)
        except curses.error:
            pass

    @classmethod
    def clear(cls) -> None:
        cls.spots = []

    @classmethod
    def on(cls, y: int, x: int, w: int, act, h: int = 1) -> None:
        """Later spots lie over earlier ones."""
        cls.spots.append((y, x, h, w, act))

    @classmethod
    def popup(cls, H: int, W: int, win) -> None:
        """For a pop-up over a screen of H×W: a click beside it is OUTSIDE, one on it does nothing by itself."""
        cls.on(0, 0, W, lambda dx, double: None if double else cls.OUTSIDE, H)
        (y, x), (h, w) = win.getbegyx(), win.getmaxyx()
        cls.on(y, x, w, lambda dx, double: None, h)

    @staticmethod
    def _at(spots: list[tuple], y: int, x: int) -> tuple | None:
        return next((s for s in reversed(spots) if s[0] <= y < s[0] + s[2] and s[1] <= x < s[1] + s[3]), None)

    @staticmethod
    def skip() -> None:
        """After KEY_MOUSE: takes the click and does nothing."""
        with contextlib.suppress(curses.error):
            curses.getmouse()

    @classmethod
    def read(cls) -> tuple[int, object]:
        """After KEY_MOUSE: (-1 or 1 for the wheel up or down, the key a click stands for)."""
        try:
            _, x, y, _, what = curses.getmouse()
        except curses.error:
            return 0, None
        if what & curses.BUTTON4_PRESSED:
            return -1, None
        if what & curses.BUTTON5_PRESSED:
            return 1, None
        if not what & curses.BUTTON1_PRESSED:
            return 0, None
        now = time.monotonic()
        double = now - cls.last[0] < cls.DOUBLE and cls.last[1] == y and abs(cls.last[2] - x) <= cls.NEAR
        spot, was = cls._at(cls.spots, y, x), cls._at(cls.before, y, x)
        cls.last, cls.before = (now, y, x), cls.spots
        if spot is None or double and (was is None or was[:3] != spot[:3]):
            return 0, None  # (the first click put something else here: the second wasn't meant for it)
        return 0, spot[4](x - spot[1], double)

    @classmethod
    def key(cls, y: int, x: int, text: str, key) -> None:
        cls.on(y, x, vlen(text), lambda dx, double: key)

    @classmethod
    def hints(cls, y: int, x: int, text: str) -> None:
        """A footer line of hints, "a add  u/r undo/redo  ←→ week": each is a button for its key."""
        for hint in text.split("  "):
            name, _, what = hint.partition(" ")
            keys, words = name.split("/"), what.split("/")
            if name.strip("⇧↑↓←→") == "":  # each arrow is its own
                shift = "⇧" if name[:1] == "⇧" else ""
                for i, ch in enumerate(name):
                    if ch != "⇧":
                        cls.key(y, x + i, ch, cls.KEYS[shift + ch])
            elif len(keys) > 1 and len(keys) == len(words):  # u/r undo/redo
                at, at_word = x, x + vlen(name) + 1
                for k, word in zip(keys, words):
                    cls.key(y, at, k, cls.KEYS.get(k, k))
                    cls.key(y, at_word, word, cls.KEYS.get(k, k))
                    at, at_word = at + vlen(k) + 1, at_word + vlen(word) + 1
            else:
                cls.key(y, x, hint, cls.KEYS.get(keys[0], keys[0]))
            x += vlen(hint) + 2


def put_buttons(win, h: int, w: int, buttons: list[tuple[str, str]]) -> None:
    """A pop-up's (name, key) buttons, on its bottom edge. The last ones go when there's no room."""
    while buttons and (width := sum(len(name) + 3 for name, _ in buttons) - 1) + 4 > w:
        buttons = buttons[:-1]
    if not buttons:
        return
    y0, x0 = win.getbegyx()
    x = w - width - 2
    put(win, h - 1, x, " " + " · ".join(name for name, _ in buttons) + " ", cp(Colors.BAR))
    for name, key in buttons:
        Mouse.key(y0 + h - 1, x0 + x, f" {name} ", key)
        x += len(name) + 3


class Field:
    def __init__(self, key, label, kind, value, options=None, visible=lambda f: True, hint="",
                 beside=False, placeholder="", help=""):
        self.key, self.label, self.kind, self.value = key, label, kind, value
        self.options = options or []
        self.visible = visible
        self.hint = hint
        self.beside = beside          # may sit to the right of the text field above it
        self.placeholder = placeholder  # shown in the empty input line, e.g. --:--
        self.help = help                # shown in the form's help line while this field is active
        self.cursor = len(value) if isinstance(value, str) else 0
        self.left = 0                   # text: the first letter shown, when it's longer than the box
        self.mark: int | None = None    # text: where the selection started; it runs from here to the cursor

    def slide(self, width: int) -> int:
        """The first letter to show in a box `width` columns wide: the text only moves when the cursor would leave
        the box. Counted in screen columns, as Chinese and Japanese characters take two."""
        v, left = self.value, min(self.left, self.cursor)
        here = cwidth(v[self.cursor]) if self.cursor < len(v) else 1  # the letter under the cursor, or the end
        while left < self.cursor and vlen(v[left:self.cursor]) + here > width:
            left += 1
        while left > 0 and vlen(v[left - 1:]) + 1 <= width:  # no gap on the right while letters hide on the left
            left -= 1
        self.left = left
        return left

    # ---- selecting in a text box (Shift with ←→, Home, End) ----
    SELECT = {curses.KEY_SLEFT: -1, curses.KEY_SRIGHT: 1, curses.KEY_SHOME: -10 ** 6, curses.KEY_SEND: 10 ** 6}

    def selected(self) -> tuple[int, int] | None:
        """(start, end) of the selection, if there is one."""
        if self.mark is None or self.mark == self.cursor:
            return None
        return min(self.mark, self.cursor), max(self.mark, self.cursor)

    def select(self, step: int) -> None:
        if self.mark is None:
            self.mark = self.cursor
        self.cursor = max(0, min(len(self.value), self.cursor + step))

    def delete_selected(self) -> bool:
        sel, self.mark = self.selected(), None
        if sel:
            self.value, self.cursor = self.value[:sel[0]] + self.value[sel[1]:], sel[0]
        return bool(sel)


class Form:
    """Small modal form. ↑/↓ or Tab move, ←/→ change a choice, Space toggles, Enter saves, Esc cancels."""

    WIDE = 56  # form width needed to put paired text fields side by side (terminal ≥ 60 columns)

    def __init__(self, title: str, fields: list[Field], info: list[tuple[str, str]] | None = None,
                 action: str = "Save", help: str = ""):
        """`action`: what Enter does, on its button. Without fields it's a question. `help`: its last line."""
        self.action, self.help = action, help
        self.title, self.fields = title, fields
        self.too_small = False
        self.info = [(k, v) for k, v in (info or []) if v]  # read-only lines under the fields
        self.idx = 0
        self.error = ""
        self.buttons = [(action, "\n"), ("Cancel", "\x1b")]

    def values(self) -> dict:
        return {f.key: f.value for f in self.fields}

    def shown(self) -> list[Field]:
        vals = self.values()
        return [f for f in self.fields if f.visible(vals)]

    def rows(self, fields: list[Field], w: int) -> list[list[Field]]:
        """Group fields into lines: a `beside` text field joins the text field above it if the form is wide enough."""
        rows: list[list[Field]] = []
        for f in fields:
            prev = rows[-1] if rows else None
            if (f.beside and f.kind == "text" and w >= self.WIDE
                    and prev is not None and len(prev) == 1 and prev[0].kind == "text"):
                prev.append(f)
            else:
                rows.append([f])
        return rows

    def draw_field(self, win, f: Field, y, lx, label_w, vx, vw, active) -> tuple[int, int] | None:
        """Draws one field; returns the text cursor position (window coords) if it should show."""
        lab_attr = (curses.A_BOLD | cp(Colors.ACCENT_BAR)) if active else cp(Colors.BAR)
        put(win, y, lx, f"{f.label:<{label_w}}", lab_attr)
        vw = max(1, vw)
        if f.kind == "text":
            start = f.slide(vw)
            shown = clip(f.value[start:], vw)
            put(win, y, vx, shown + " " * (vw - vlen(shown)), curses.A_UNDERLINE | cp(Colors.BAR))
            sel = f.selected() if active else None
            if sel:
                a, b = max(sel[0], start), min(sel[1], start + len(shown))
                put(win, y, vx + vlen(f.value[start:a]), f.value[a:b], curses.A_REVERSE | cp(Colors.BAR))
            if not f.value:
                if f.placeholder:  # part of the input line: same underline, just dimmed
                    put(win, y, vx, f.placeholder[:vw], curses.A_UNDERLINE | curses.A_DIM | cp(Colors.BAR))
                elif f.hint:
                    put(win, y, vx, f.hint[:vw], cp(Colors.BAR) | curses.A_DIM)
            return (y, vx + vlen(f.value[start:f.cursor])) if active else None
        if f.kind == "choice":
            label = f.options[f.value][1]
            put(win, y, vx, f"‹ {label} ›" if active else f"  {label}  ", (curses.A_REVERSE if active else 0) | cp(Colors.BAR))
        elif f.kind == "toggle":
            put(win, y, vx, "[x] On" if f.value else "[ ] Off", (curses.A_REVERSE if active else 0) | cp(Colors.BAR))
        elif f.kind == "days":
            for d in range(7):
                on = d in f.value
                attr = cp(Colors.BAR) | (curses.A_BOLD if on else curses.A_DIM)
                if active and d == f.cursor:
                    attr |= curses.A_REVERSE
                put(win, y, vx + d * 6, f"{'●' if on else '○'}{DAY_NAMES[d]}", attr)
        return None

    def click(self, f: Field, dx: int, double: bool):
        """A click on a field's value, `dx` columns in: goes to it, and changes it if it isn't typed."""
        self.go_to(f)
        if f.kind == "text":
            f.cursor = f.left + len(clip(f.value[f.left:], dx))
            if double:  # all of it
                f.mark, f.cursor = 0, len(f.value)
        elif f.kind == "choice":
            return curses.KEY_LEFT if dx < 2 else curses.KEY_RIGHT
        elif f.kind == "toggle":
            return " "
        elif f.kind == "days" and dx < 7 * 6:
            f.cursor = dx // 6
            return " "
        return None

    def go_to(self, f: Field) -> None:
        for other in self.fields:
            other.mark = None
        self.idx = self.shown().index(f)

    MIN_W = 16  # narrower than this, a form can't be drawn: it waits for the window to grow

    def draw(self, scr) -> None:
        H, W = scr.getmaxyx()
        Pictures.covered()
        Mouse.clear()
        fields = self.shown()
        self.idx = max(0, min(self.idx, len(fields) - 1))
        w = min(64, W - 4)
        self.too_small = w < self.MIN_W
        if self.too_small:
            Pictures.end()
            scr.erase()
            for i, line in enumerate(["Make the window", "bigger", "(Esc cancels)"][:H]):
                put(scr, i + max(0, (H - 3) // 2), max(0, (W - len(line)) // 2), line[:W], curses.A_BOLD)
            show_cursor(0)
            scr.refresh()
            return
        rows = self.rows(fields, w)
        n = len(rows) + len(self.info)
        gap = 2 if n * 2 + 4 <= H else 1          # squeeze the blank lines out on short terminals
        h = n * gap + 4 + (1 if gap == 1 else 0)
        y0, x0 = max(0, (H - h) // 2), max(0, (W - w) // 2)
        hh = min(h, H)
        # Repaint the board behind the form, so nothing is left over when the form shrinks
        # (e.g. Repeat → "One date") or the terminal is resized.
        scr.touchwin()
        scr.noutrefresh()
        win = curses.newwin(hh, w, y0, x0)
        Mouse.popup(H, W, win)
        win.bkgd(" ", cp(Colors.BAR))
        win.erase()
        put(win, 0, 0, "╭" + "─" * (w - 2) + "╮", cp(Colors.BAR))
        for yy in range(1, hh - 1):
            put(win, yy, 0, "│", cp(Colors.BAR))
            put(win, yy, w - 1, "│", cp(Colors.BAR))
        try:
            win.addstr(hh - 1, 0, "╰" + "─" * (w - 2) + "╯", cp(Colors.BAR))
        except curses.error:
            pass  # writing the bottom-right cell moves the cursor off-window; harmless
        put(win, 0, 2, f" {self.title} ", cp(Colors.ACCENT_BAR) | curses.A_BOLD)
        active_f = fields[self.idx] if fields else None
        cursor_pos = None
        y = 2
        for row in rows:
            if len(row) == 1:
                cells = [(row[0], 2, 10, 13, w - 16)]
            else:  # two half-width columns; the left one stays on the usual label/value grid
                colgap = 3
                cw = (w - 4 - colgap) // 2
                left, right = row
                rx = 2 + cw + colgap
                rlw = len(right.label) + 1
                cells = [(left, 2, 10, 13, cw - 11),
                         (right, rx, rlw, rx + rlw, w - 3 - rx - rlw)]
            for f, lx, lw, vx, vw in cells:
                pos = self.draw_field(win, f, y, lx, lw, vx, vw, f is active_f)
                if pos:
                    cursor_pos = (y0 + pos[0], x0 + pos[1])
                if y < hh - 1:
                    Mouse.on(y0 + y, x0 + lx, vx - lx, lambda dx, double, f=f: self.go_to(f))
                    wide = {"choice": len(f.options[f.value][1]) + 4 if f.kind == "choice" else 0, "toggle": 7}.get(f.kind, vw)
                    Mouse.on(y0 + y, x0 + vx, min(vw, wide), lambda dx, double, f=f: self.click(f, dx, double))
            y += gap
        for label, value in self.info:
            put(win, y, 2, f"{label:<10}", cp(Colors.BAR) | curses.A_DIM)
            put(win, y, 13, fit(value, w - 15), cp(Colors.BAR) | (curses.A_DIM if fields else 0))
            y += gap
        help_y = hh - 2
        if self.error:
            put(win, help_y - 1, 2, self.error[: w - 4], cp(Colors.HIGH_BAR) | curses.A_BOLD)
        help_text = self.help or active_f and active_f.help or "Enter save · Esc cancel · ↑↓ move · ←→ change · Space toggle"
        put(win, help_y, 2, help_text[: w - 4], cp(Colors.BAR) | curses.A_DIM)
        put_buttons(win, hh, w, self.buttons)
        win.noutrefresh()
        if cursor_pos and cursor_pos[0] < y0 + hh - 1:
            try:
                show_cursor(1)
                curses.setsyx(*cursor_pos)
            except curses.error:
                pass
        else:
            try:
                show_cursor(0)
            except curses.error:
                pass
        curses.doupdate()

    def problem(self, check) -> ValueError | None:
        """What's wrong with what's typed, if `check` finds something."""
        try:
            check(self.values())
        except ValueError as e:
            return e
        return None

    def fix(self, e: ValueError) -> None:
        """Back to the form, in the field that the error is about."""
        self.error = str(e)
        f = next((f for f in self.shown() if f.key == getattr(e, "field", None)), None)
        if f:
            self.go_to(f)

    def run(self, scr, validate, check=None) -> dict | None:
        """What `validate` makes of the values, or None if it was cancelled. A ValueError from it shows in the form.
        `check` finds what's wrong without saving anything: needed if `validate` saves."""
        start = self.values()
        while True:
            leaving = False
            self.draw(scr)
            try:
                ch = scr.get_wch()
            except curses.error:
                # The board sets a 30 s input timeout (to notice midnight); in a form that just
                # means "no key yet", so keep waiting instead of crashing.
                continue
            if ch == curses.KEY_MOUSE:
                ch = Mouse.read()[1]
                if ch is None:
                    continue
            if ch == Mouse.OUTSIDE:  # as Esc, but what was changed isn't lost without asking
                ch = "\x1b"
                if self.values() != start:
                    e = self.problem(check or validate)
                    answer = Leaving(self, self.action, e).ask(scr)
                    if answer == Leaving.STAY:
                        if e:
                            self.fix(e)
                        continue
                    leaving = answer == Leaving.SAVE
                    ch = "\n" if leaving else "\x1b"
            if ch == curses.KEY_RESIZE:
                Pictures.resized(scr)
            if ch == curses.KEY_RESIZE or self.too_small and ch != "\x1b":
                continue  # (while it's too small to see, keys aren't typed blind)
            fields = self.shown()
            f = fields[self.idx] if fields else None
            if ch == "\x1b":
                show_cursor(0)
                return None
            if ch in ("\n", "\r", curses.KEY_ENTER):
                try:
                    result = validate(self.values())
                except ValueError as e:
                    self.error = str(e)
                    if leaving and not isinstance(e, Again):
                        if Leaving(self, self.action, e).ask(scr) == Leaving.DISCARD:
                            return None
                        self.fix(e)
                    continue
                show_cursor(0)
                return result
            self.error = ""
            if f is None:
                continue
            if ch in (curses.KEY_DOWN, "\t"):
                self.idx, f.mark = (self.idx + 1) % len(fields), None
            elif ch in (curses.KEY_UP, curses.KEY_BTAB):
                self.idx, f.mark = (self.idx - 1) % len(fields), None
            elif f.kind == "text" and ch in Field.SELECT:
                f.select(Field.SELECT[ch])
            elif f.kind == "text":
                sel = f.selected()
                if ch in (curses.KEY_BACKSPACE, "\x7f", "\b", curses.KEY_DC, "\x17") and f.delete_selected():
                    continue
                f.mark = None
                if sel and ch in (curses.KEY_LEFT, curses.KEY_RIGHT):  # to that edge of the selection
                    f.cursor = sel[0] if ch == curses.KEY_LEFT else sel[1]
                elif sel and isinstance(ch, str) and ch.isprintable():
                    f.value, f.cursor = f.value[: sel[0]] + ch + f.value[sel[1]:], sel[0] + 1
                elif ch in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                    if f.cursor:
                        f.value = f.value[: f.cursor - 1] + f.value[f.cursor:]
                        f.cursor -= 1
                elif ch == curses.KEY_DC:
                    f.value = f.value[: f.cursor] + f.value[f.cursor + 1:]
                elif ch == curses.KEY_LEFT:
                    f.cursor = max(0, f.cursor - 1)
                elif ch == curses.KEY_RIGHT:
                    f.cursor = min(len(f.value), f.cursor + 1)
                elif ch in (curses.KEY_HOME, "\x01"):
                    f.cursor = 0
                elif ch in (curses.KEY_END, "\x05"):
                    f.cursor = len(f.value)
                elif ch == "\x15":  # Ctrl+U clears
                    f.value, f.cursor = "", 0
                elif ch == "\x17":  # Ctrl+W deletes the word before the cursor, and any spaces after that word
                    keep = f.value[: f.cursor].rstrip(" ")
                    keep = keep[: keep.rfind(" ") + 1]
                    f.value, f.cursor = keep + f.value[f.cursor:], len(keep)
                elif isinstance(ch, str) and ch.isprintable():
                    f.value = f.value[: f.cursor] + ch + f.value[f.cursor:]
                    f.cursor += 1
            elif f.kind == "choice":
                if ch in (curses.KEY_RIGHT, " ", "l"):
                    f.value = (f.value + 1) % len(f.options)
                elif ch in (curses.KEY_LEFT, "h"):
                    f.value = (f.value - 1) % len(f.options)
            elif f.kind == "toggle":
                if ch in (" ", curses.KEY_LEFT, curses.KEY_RIGHT, "x"):
                    f.value = not f.value
            elif f.kind == "days":
                if ch in (curses.KEY_RIGHT, "l"):
                    f.cursor = (f.cursor + 1) % 7
                elif ch in (curses.KEY_LEFT, "h"):
                    f.cursor = (f.cursor - 1) % 7
                elif ch in (" ", "x"):
                    f.value = sorted(set(f.value) ^ {f.cursor})
                elif isinstance(ch, str) and ch in "1234567":
                    f.value = sorted(set(f.value) ^ {int(ch) - 1})


class Again(ValueError):
    """It didn't go ahead, but doing the same again will: the form shows the message, and that's all."""


def about(key: str, read, *args, **kw):
    """read(...), and if it refuses what was typed, the error says which field that was in."""
    try:
        return read(*args, **kw)
    except ValueError as e:
        e.field = key
        raise


def wrong(key: str, text: str) -> ValueError:
    e = ValueError(text)
    e.field = key
    return e


class Leaving:
    """After a click beside a pop-up with changes in it: a small question over it (`under`), with buttons to click, or
    to pick with the arrow keys and Enter. What can't be saved (`error` says why) can be kept working on instead."""
    SAVE, DISCARD, STAY = "save", "discard", None

    def __init__(self, under, action: str = "Save", error: object = None):
        self.under, self.text = under, str(error or "")
        self.title = "Can't save this yet" if error else "Save your changes?" if action == "Save" else "Go on with this?"
        self.buttons = [("Keep editing", self.STAY) if error else (action, self.SAVE), ("Discard", self.DISCARD)]
        self.idx = 0

    def draw(self, scr) -> None:
        self.under.draw(scr)
        H, W = scr.getmaxyx()
        Mouse.clear()
        labels = [f"  {name}  " for name, _ in self.buttons]
        row = sum(map(len, labels)) + 2
        w = max(1, min(W, max(len(self.title) + 8, row + 8, min(52, vlen(self.text) + 6))))
        text = textwrap.wrap(self.text, max(1, w - 6))
        beside = row + 2 <= w  # or one under the other
        lines: list = [""] + ([*text, ""] if text else []) + ([[0, 1]] if beside else [[0], [1]]) + [""]
        while len(lines) + 2 > H and "" in lines:  # a short window: the blank lines go, then the text
            lines.remove("")
        while len(lines) + 2 > H and isinstance(lines[0], str):
            lines.pop(0)
        h = max(1, min(H, len(lines) + 2))
        win = curses.newwin(h, w, (H - h) // 2, (W - w) // 2)
        Mouse.popup(H, W, win)
        top, left = win.getbegyx()
        win.bkgd(" ", cp(Colors.BAR))
        win.erase()
        put(win, 0, 0, "╭" + "─" * (w - 2) + "╮", cp(Colors.BAR))
        for y in range(1, h - 1):
            put(win, y, 0, "│", cp(Colors.BAR))
            put(win, y, w - 1, "│", cp(Colors.BAR))
        with contextlib.suppress(curses.error):  # (the bottom-right cell, as in Form.draw)
            win.addstr(h - 1, 0, "╰" + "─" * (w - 2) + "╯", cp(Colors.BAR))
        put(win, 0, 2, fit(f" {self.title} ", max(0, w - 4)), cp(Colors.ACCENT_BAR) | curses.A_BOLD)
        for y, ln in enumerate(lines[:max(0, h - 2)], 1):
            if isinstance(ln, str):
                put(win, y, 3, ln, cp(Colors.HIGH_BAR))
                continue
            x = max(1, (w - sum(len(labels[i]) for i in ln) - 2 * (len(ln) - 1)) // 2)
            for i in ln:
                put(win, y, x, clip(labels[i], max(0, w - x - 1)), cp(Colors.ACCENT) | curses.A_REVERSE | curses.A_BOLD if i == self.idx
                    else 0 if Colors.mono else cp(Colors.SEL))
                Mouse.on(top + y, left + x, len(labels[i]), lambda dx, double, i=i: self.press(i))
                x += len(labels[i]) + 2
        win.noutrefresh()
        show_cursor(0)
        curses.doupdate()

    def press(self, i: int) -> str:
        self.idx = i
        return "\n"

    def ask(self, scr) -> str | None:
        """SAVE, DISCARD, or STAY: Esc and a click beside the question go back to the form too."""
        while True:
            self.draw(scr)
            try:
                ch = scr.get_wch()
            except curses.error:
                continue  # the input timeout: no key yet
            if ch == curses.KEY_MOUSE:
                ch = Mouse.read()[1]
            if ch == curses.KEY_RESIZE:
                Pictures.resized(scr)
            elif ch in ("\x1b", Mouse.OUTSIDE):
                return self.STAY
            elif ch in ("\n", "\r", " ", curses.KEY_ENTER):
                return self.buttons[self.idx][1]
            elif ch in (curses.KEY_LEFT, curses.KEY_UP):
                self.idx = 0
            elif ch in (curses.KEY_RIGHT, curses.KEY_DOWN):
                self.idx = 1
            elif ch in ("\t", curses.KEY_BTAB):
                self.idx = 1 - self.idx


PRI_OPTS = [(1, "High"), (2, "Medium"), (3, "Low")]
REPEAT_OPTS = [(r, REPEAT_LABELS[r]) for r in REPEATS]


def edit_date(iso: str) -> str:
    """How an existing task's date appears in the edit form: words for today/tomorrow, else the ISO date
    (unambiguous: '01/12' on an overdue task would parse as next year)."""
    today = date.today()
    if iso == today.isoformat():
        return "today"
    if iso == (today + timedelta(days=1)).isoformat():
        return "tomorrow"
    return iso


def task_form(task: Task | None, shown: str = "", order: str = "dmy") -> Form:
    """`shown`: the date text the edit form starts with (edit_date of the task's date). `order`: how dates
    are read (Store.date_order), for the example in the help line."""
    t = task
    return Form("Edit task" if t else "New task", [
        Field("title", "Task", "text", t.title if t else "", hint="What do you need to do?"),
        Field("priority", "Priority", "choice", [p for p, _ in PRI_OPTS].index(t.priority) if t else 1, PRI_OPTS),
        Field("date", "Date", "text", shown if t else "",
              placeholder="--/--", help=f"Date: today · tomorrow · fri · +3 · {date_example(order)} · empty = today"),
        Field("time", "Time", "text", t.time or "" if t else "", placeholder="--:--",
              help="Time: 7 · 7:30 · 0730 · 19:00 · 6pm (empty = any time)", beside=True),
        Field("remind", "Reminder", "toggle", t.remind if t else False),
    ], info=[("Added", fmt_stamp(t.created))] if t else None)


def validate_task(v: dict, task: Task | None = None, shown: str = "", order: str = "dmy") -> dict:
    """`task`/`shown` when editing: a date field left as shown keeps the task's date, even a passed one."""
    title = clean_title(v["title"])
    if not title:
        raise wrong("title", "Give the task a name")
    tm = about("time", parse_time, v["time"])
    day = about("date", plan_date, v["date"], current=task.date, shown=shown, order=order) if task else \
        about("date", plan_date, v["date"], order=order)
    return dict(title=title, priority=PRI_OPTS[v["priority"]][0], time=tm,
                date=day, remind=bool(v["remind"] and tm))


def routine_form(r: Routine | None, order: str = "dmy") -> Form:
    return Form("Edit routine" if r else "New routine", [
        Field("title", "Task", "text", r.title if r else "", hint="e.g. One LeetCode problem"),
        Field("repeat", "Repeat", "choice", REPEATS.index(r.repeat) if r else 0, REPEAT_OPTS),
        Field("days", "Days", "days", list(r.days) if r else [0, 2, 4],
              visible=lambda vals: REPEATS[vals["repeat"]] == "days"),
        Field("date", "Date", "text", (r.date or "") if r else "", placeholder="--/--",
              help=f"Date: tomorrow · fri · +3 · {date_example(order)} · 2026-12-25", visible=lambda vals: REPEATS[vals["repeat"]] == "once"),
        Field("time", "Time", "text", (r.time or "") if r else "", placeholder="--:--",
              help="Time: 7 · 7:30 · 0730 · 19:00 · 6pm (empty = any time)", beside=True),
        Field("priority", "Priority", "choice", [p for p, _ in PRI_OPTS].index(r.priority) if r else 1, PRI_OPTS),
        Field("remind", "Reminder", "toggle", r.remind if r else True),
        Field("active", "Active", "toggle", r.active if r else True),
    ])


def validate_routine(v: dict, routine: Routine | None = None, order: str = "dmy") -> dict:
    """`routine` when editing: its one-date date left as it was is kept, even if that day has passed."""
    title = clean_title(v["title"])
    if not title:
        raise wrong("title", "Give the routine a name")
    repeat = REPEATS[v["repeat"]]
    out = dict(title=title, repeat=repeat, priority=PRI_OPTS[v["priority"]][0],
               time=about("time", parse_time, v["time"]), remind=bool(v["remind"]), active=bool(v["active"]),
               days=list(v["days"]) if repeat == "days" else [], date=None)
    if repeat == "days" and not out["days"]:
        raise wrong("days", "Pick at least one day (Space toggles)")
    if repeat == "once":
        if not v["date"].strip():
            raise wrong("date", "Pick a date for a one-date routine")
        out["date"] = about("date", plan_date, v["date"], current=routine.date, shown=routine.date or "", order=order) \
            if routine else about("date", plan_date, v["date"], order=order)
    if repeat == "once" and out["active"] and out["date"] < date.today().isoformat():
        raise wrong("date", "That date has passed: pick a new one, or turn Active off")
    if out["remind"] and not out["time"]:
        raise wrong("time", "Reminders need a time (or turn Reminder off)")
    return out


# The ? sheet: two columns of (heading, [(keys, what they do)]), one under the other when there's no room.
# Keep it in step with App.handle, history_key, upcoming_key, InsightsTab.key_press, GoalsTab.key and Form.run.
SHORTCUTS = [
    [("Tasks and routines", [("a", "add"), ("Space", "done · routine on/off"),
                             ("Backspace", "done on an earlier day"), ("Enter  e", "edit"),
                             ("d", "delete"), ("p", "change priority"), ("m", "move overdue to today"),
                             ("s", "sort by priority/time"),
                             ("u  r", "undo · redo")]),
     ("Move", [("↑ ↓  j k", "one row"), ("PgUp PgDn", "a screenful"), ("Home End", "first · last (g G)")]),
     ("Goals", [("Enter  Esc", "open a goal · back"), ("a  b", "add · break down a step"),
                ("Space", "done, if it's on Today"), ("← →", "fold · unfold"), ("Shift+↑ ↓", "move it (K J)")]),
     ("Insights", [("↑ ↓", "a day, then the list"), ("← →", "a week (PgUp PgDn: 4)"),
                   ("Home End", "first day · today"), ("f  F", "next · previous filter"),
                   ("t  w", "stuck: tomorrow · keep")])],
    [("Go to", [("Tab", "next tab (Shift: back)"), ("1 2 3 4", "straight to a tab"), ("h", "History"),
                ("l", "Upcoming"), (",", "Settings"), ("Esc", "back to the tab"), ("q", "quit")]),
     ("While typing in a form", [("↑ ↓  Tab", "other fields"), ("Shift+← →", "select text"), ("Ctrl+W", "delete a word"),
                                 ("Ctrl+U", "clear the field"), ("Enter", "save"), ("Esc", "cancel")]),
     ("Mouse", [("Click", "pick · a box ticks"), ("2 clicks", "open or edit"), ("Wheel", "scroll"),
                ("Shift+drag", "select text")])],
]


def _date_field(key: str, label: str, iso: str | None, help: str, order: str, **kw) -> Field:
    return Field(key, label, "text", edit_date(iso) if iso else "", placeholder="--/--",
                 help=f"{help}: fri · +10 · {date_example(order)} · empty = none", **kw)


def _typed_date(v: dict, key: str, item: Goal | None, order: str) -> str | None:
    """An optional date field. Left as it was, a date that has passed is kept."""
    if not v[key].strip():
        return None
    now = getattr(item, key) if item else None
    return about(key, plan_date, v[key], current=now, shown=edit_date(now) if now else None, order=order)


def goal_form(g: Goal | None, order: str = "dmy") -> Form:
    return Form("Edit goal" if g else "New goal", [
        Field("title", "Goal", "text", g.title if g else "", hint="e.g. Learn Rust"),
        _date_field("deadline", "Deadline", g.deadline if g else None, "Due by", order),
        _date_field("start", "Start", g.start if g else None, "Nothing comes before", order, beside=True),
    ], info=[("Added", fmt_stamp(g.created))] if g else None)


def validate_goal(v: dict, g: Goal | None = None, order: str = "dmy") -> dict:
    if not clean_title(v["title"]):
        raise wrong("title", "Give the goal a name")
    return dict(title=v["title"], deadline=_typed_date(v, "deadline", g, order), start=_typed_date(v, "start", g, order))


STEP_REPEAT_OPTS = [(None, "No, once")] + [(r, REPEAT_LABELS[r]) for r in STEP_REPEATS]


def step_form(s: Goal | None, under: str, heading: bool = False, order: str = "dmy") -> Form:
    """`under`: what it's a step of. `heading`: it has steps under it, so what a task needs isn't asked."""
    repeats = lambda vals: not heading and STEP_REPEAT_OPTS[vals["repeat"]][0]
    fields = [
        Field("title", "Step", "text", s.title if s else "", hint="e.g. Read chapter 1"),
        Field("repeat", "Repeat", "choice", [r for r, _ in STEP_REPEAT_OPTS].index(s.repeat) if s else 0, STEP_REPEAT_OPTS),
        Field("days", "Days", "days", list(s.days) if s and s.days else [0, 2, 4], visible=lambda v: repeats(v) == "days"),
        Field("times", "Times", "text", str(s.times or "") if s else "", placeholder="--",
              help="How many times to do it before the next step comes", visible=repeats),
        Field("priority", "Priority", "choice", [p for p, _ in PRI_OPTS].index(s.priority) if s else 1, PRI_OPTS),
        _date_field("start", "Not before", s.start if s else None, "Waits for this day", order),
        _date_field("deadline", "Deadline", s.deadline if s else None, "Due by", order, beside=True),
        Field("time", "Time", "text", (s.time or "") if s else "", placeholder="--:--",
              help="Time: 7 · 7:30 · 0730 · 19:00 · 6pm (empty = any time)"),
        Field("remind", "Reminder", "toggle", s.remind if s else False),
    ]
    if heading:
        fields = [f for f in fields if f.key in ("title", "start", "deadline")]
    else:
        next(f for f in fields if f.key == "remind").visible = lambda v: bool(v["time"].strip())
    return Form("Edit step" if s else f"New step in {fit(under, 30)}", fields)


def validate_step(v: dict, s: Goal | None = None, order: str = "dmy") -> dict:
    if not clean_title(v["title"]):
        raise wrong("title", "Give the step a name")
    out = dict(title=v["title"], start=_typed_date(v, "start", s, order), deadline=_typed_date(v, "deadline", s, order))
    if "repeat" not in v:
        return out
    repeat, tm = STEP_REPEAT_OPTS[v["repeat"]][0], about("time", parse_time, v["time"])
    times = v["times"].strip()
    return {**out, "repeat": repeat, "days": list(v["days"]) if repeat == "days" else [],
            "times": (int(times) if times.isascii() and times.isdigit() else 0) if repeat else None,
            "priority": PRI_OPTS[v["priority"]][0], "time": tm, "remind": bool(v["remind"] and tm)}


class Sheet:
    """The keyboard shortcuts, over the board until a key closes it."""
    OPEN = ("?", curses.KEY_F1)
    KEY_W = 12         # the keys, and the space after them
    GAP, WIDE_GAP = 4, 10  # between the two columns: at least, and with room to spare
    EDGE = 3           # from the frame to the text

    def __init__(self):
        self.top = 0  # first line shown, when they don't all fit
        self.page = 1  # lines PgUp and PgDn move

    @classmethod
    def width(cls, groups) -> int:
        """What a column of these needs."""
        return max(max(vlen(head), *(cls.KEY_W + vlen(what) for _, what in keys)) for head, keys in groups)

    @classmethod
    def lines(cls, groups, width: int) -> list[tuple]:
        """[("head", text), ("key", keys, what), ("gap",), ...]. What doesn't fit in `width` goes on a line below."""
        out: list[tuple] = []
        for head, keys in groups:
            out += ([("gap",)] if out else []) + [("head", head)]
            for k, what in keys:
                parts = textwrap.wrap(what, max(1, width - cls.KEY_W)) if width - cls.KEY_W >= 6 else [what]
                out += [("key", "" if i else k, part) for i, part in enumerate(parts)]
        return out

    def draw(self, scr) -> None:
        H, W = scr.getmaxyx()
        Pictures.covered()
        Mouse.clear()
        widths = [self.width(c) for c in SHORTCUTS]
        spare = W - 2 * self.EDGE - sum(widths) - self.GAP
        if spare >= 0:  # side by side
            groups, gap = SHORTCUTS, min(self.WIDE_GAP, self.GAP + spare)
        else:           # one under the other
            groups, gap = [sum(SHORTCUTS, [])], 0
            widths = [max(1, min(max(widths), W - 2 * self.EDGE))]
        cols = [self.lines(c, cw) for c, cw in zip(groups, widths)]
        n = max(map(len, cols))
        w = max(1, min(W, sum(widths) + gap + 2 * self.EDGE))
        h = max(1, min(H, n + 5))
        rows = max(0, h - 5) or max(0, h - 3)  # a very short terminal gives up the blank lines
        pad = 2 if h > 5 else 1
        self.top = max(0, min(self.top, n - rows))
        self.page = max(1, rows - 1)
        win = curses.newwin(h, w, (H - h) // 2, (W - w) // 2)
        Mouse.popup(H, W, win)
        win.bkgd(" ", cp(Colors.BAR))
        win.erase()
        put(win, 0, 0, "╭" + "─" * (w - 2) + "╮", cp(Colors.BAR))
        for y in range(1, h - 1):
            put(win, y, 0, "│", cp(Colors.BAR))
            put(win, y, w - 1, "│", cp(Colors.BAR))
        try:
            win.addstr(h - 1, 0, "╰" + "─" * (w - 2) + "╯", cp(Colors.BAR))
        except curses.error:
            pass  # the bottom-right cell, as in Form.draw
        put(win, 0, 2, fit(" Keyboard shortcuts ", w - 4), cp(Colors.ACCENT_BAR) | curses.A_BOLD)
        for i, col in enumerate(cols):
            x = self.EDGE + i * (widths[0] + gap)
            for y, ln in enumerate(col[self.top:self.top + rows], pad):
                if ln[0] == "head":
                    put(win, y, x, fit(ln[1], widths[i]), cp(Colors.ACCENT_BAR))
                elif ln[0] == "key":
                    put(win, y, x, fit(ln[1], widths[i]), cp(Colors.BAR) | curses.A_BOLD)
                    put(win, y, x + self.KEY_W, fit(ln[2], max(0, widths[i] - self.KEY_W)), cp(Colors.BAR))
        more = self.top + rows < n
        hint = "↑↓ scroll · ? close" if more or self.top else "? or Esc to close"
        put(win, h - 2, 3, fit(hint, w - 6), cp(Colors.BAR) | curses.A_DIM)
        Mouse.key((H - h) // 2 + h - 2, (W - w) // 2 + 3, fit(hint, w - 6), "\x1b")
        if self.top:
            put(win, pad, w - 3, "▲", cp(Colors.BAR))
        if more:
            put(win, pad + rows - 1, w - 3, "▼", cp(Colors.BAR))
        win.noutrefresh()
        curses.doupdate()

    def run(self, scr, redraw) -> None:
        """Until it's closed. `redraw` paints the board behind it (needed when the terminal is resized)."""
        while True:
            self.draw(scr)
            try:
                ch = scr.get_wch()
            except curses.error:
                continue  # the input timeout: no key yet
            if ch == curses.KEY_MOUSE:
                turn, ch = Mouse.read()
                self.top += 3 * turn
            if ch == curses.KEY_RESIZE:
                Pictures.resized(scr)
                redraw()
            elif ch in self.OPEN or ch in (Mouse.OUTSIDE, "\x1b", "q", "Q", " ", "\n", "\r", curses.KEY_ENTER):
                return
            elif ch in (curses.KEY_DOWN, "j"):
                self.top += 1  # draw() keeps it in range
            elif ch in (curses.KEY_UP, "k"):
                self.top -= 1
            elif ch in (curses.KEY_NPAGE, curses.KEY_PPAGE):
                self.top += self.page if ch == curses.KEY_NPAGE else -self.page
            elif ch in (curses.KEY_HOME, "g"):
                self.top = 0
            elif ch in (curses.KEY_END, "G"):
                self.top = 10 ** 6


class DoneBack:
    """"Done back then" (Backspace on a task): which day was it finished? ←→ a day, ↑↓ a week, Home/End the first
    and last possible day, or type a date. Shows what it changes before it's saved."""
    BACK = (curses.KEY_BACKSPACE, "\x7f", "\b")

    def __init__(self, store: Store, task: Task, today: date):
        self.store, self.task, self.today = store, task, today
        self.first = store.first_done_day(task)
        self.day = today - timedelta(days=1)  # the late-night task: Backspace, Enter
        self.text = self.error = ""

    def move(self, days: int) -> None:
        self.day = max(self.first, min(self.today, self.day + timedelta(days=days)))
        self.text = ""

    def pick(self, day: date) -> None:
        self.day, self.text, self.error = day, "", ""

    def typed(self) -> None:
        """Follow what's typed so far, when it reads as a day that will do."""
        try:
            self.day = self.store.check_done_on(self.task, self.text, self.today)
        except ValueError:
            pass

    def lines(self) -> list[tuple]:
        """[(kind, ...)], the less needed ones marked to go first when the window is short."""
        monday = self.day - timedelta(days=self.day.weekday())
        effect = effect_text(self.day, self.store.done_on_effect(self.task, self.day, self.today), self.today)
        return [("text", self.task.title, curses.A_BOLD), ("gap",), ("day",), ("week", monday), ("gap",),
                *(("pair", *e) for e in effect), ("gap",), ("foot",)]

    def draw(self, scr) -> None:
        H, W = scr.getmaxyx()
        Pictures.covered()
        Mouse.clear()
        lines = self.lines()
        for drop in ("gap", "week", "pair", "text"):  # a short window keeps the date and the keys
            while len(lines) + 2 + (drop == "gap") > H and any(ln[0] == drop for ln in lines):
                lines.remove(next(ln for ln in lines if ln[0] == drop))
        rows = sum(2 if ln[0] == "week" else 1 for ln in lines)
        if rows + 2 > H:
            lines = [ln for ln in lines if ln[0] != "week"]
            rows = len(lines)
        w, h = max(1, min(56, W)), max(1, min(H, rows + 2))
        scr.touchwin()
        scr.noutrefresh()
        win = curses.newwin(h, w, (H - h) // 2, (W - w) // 2)
        Mouse.popup(H, W, win)
        win.bkgd(" ", cp(Colors.BAR))
        win.erase()
        put(win, 0, 0, "╭" + "─" * (w - 2) + "╮", cp(Colors.BAR))
        for y in range(1, h - 1):
            put(win, y, 0, "│", cp(Colors.BAR))
            put(win, y, w - 1, "│", cp(Colors.BAR))
        try:
            win.addstr(h - 1, 0, "╰" + "─" * (w - 2) + "╯", cp(Colors.BAR))
        except curses.error:
            pass  # the bottom-right cell, as in Form.draw
        put(win, 0, 2, fit(" Done back then ", max(0, w - 4)), cp(Colors.ACCENT_BAR) | curses.A_BOLD)
        room = max(0, w - 4)
        cursor, y = None, 1
        top, left = win.getbegyx()
        for ln in lines:
            if y >= h - 1:
                break
            if ln[0] == "text":
                put(win, y, 2, fit(ln[1], room), cp(Colors.BAR) | ln[2])
            elif ln[0] == "day":
                put(win, y, 2, fit("Done on", room), cp(Colors.ACCENT_BAR) | curses.A_BOLD)
                if self.text:
                    put(win, y, 12, fit(self.text, max(0, w - 15)).ljust(max(0, min(16, w - 15))), cp(Colors.BAR) | curses.A_UNDERLINE)
                    cursor = (y, min(w - 3, 12 + vlen(self.text)))
                else:
                    text = fit(f"‹ {day_name(self.day, self.today)} · {days_ago(self.day, self.today)} ›", max(0, w - 14))
                    put(win, y, 12, text, cp(Colors.BAR) | curses.A_REVERSE)
                    Mouse.key(top + y, left + 12, "‹ ", curses.KEY_LEFT)
                    Mouse.key(top + y, left + 12 + vlen(text) - 2, " ›", curses.KEY_RIGHT)
            elif ln[0] == "week":
                for i in range(7):
                    d, x = ln[1] + timedelta(days=i), 12 + i * 5
                    if x + 4 > w - 1:
                        break
                    can = self.first <= d <= self.today
                    attr = cp(Colors.BAR) | (curses.A_REVERSE if d == self.day else 0 if can else curses.A_DIM)
                    put(win, y, x, f"{DAY_NAMES[i]:^4}", cp(Colors.BAR) | (0 if can else curses.A_DIM))
                    if y + 1 < h - 1:
                        put(win, y + 1, x, f"{d.day:^4}" if can else f"{'·':^4}", attr)
                    if can:
                        Mouse.on(top + y, left + x, 4, lambda dx, double, d=d: self.pick(d), 2)
                y += 1
            elif ln[0] == "pair":
                x = 4 + max(8, *(vlen(p[1]) for p in lines if p[0] == "pair"))
                put(win, y, 2, ln[1], cp(Colors.BAR) | curses.A_DIM)
                put(win, y, x, fit(ln[2], max(0, w - x - 2)), cp(Colors.OK_BAR if "→" in ln[2] else Colors.BAR))
            elif ln[0] == "foot":
                if self.error:
                    put(win, y, 2, fit(self.error, room), cp(Colors.HIGH_BAR) | curses.A_BOLD)
                else:
                    put(win, y, 2, fit("←→ day · ↑↓ week · or type a date · Enter · Esc", room), cp(Colors.BAR) | curses.A_DIM)
            y += 1
        put_buttons(win, h, w, [("Save", "\n"), ("Cancel", "\x1b")])
        win.noutrefresh()
        try:
            show_cursor(1 if cursor else 0)
            if cursor:
                by, bx = win.getbegyx()
                curses.setsyx(by + cursor[0], bx + cursor[1])
        except curses.error:
            pass
        curses.doupdate()

    def run(self, scr, redraw) -> date | None:
        """The day, or None if it was cancelled."""
        start = self.day
        try:
            while True:
                self.draw(scr)
                try:
                    ch = scr.get_wch()
                except curses.error:
                    continue  # the input timeout: no key yet
                if ch == curses.KEY_MOUSE:
                    ch = Mouse.read()[1]
                    if ch is None:
                        continue
                if ch == curses.KEY_RESIZE:
                    Pictures.resized(scr)
                    redraw()
                    continue
                if ch == Mouse.OUTSIDE:  # as in Form.run
                    ch, e = "\x1b", None
                    if self.day != start or self.text:
                        try:
                            self.text and self.store.check_done_on(self.task, self.text, self.today)
                        except ValueError as err:
                            e = err
                        answer = Leaving(self, error=e).ask(scr)
                        if answer == Leaving.STAY:
                            self.error = str(e or "")
                            continue
                        ch = "\n" if answer == Leaving.SAVE else "\x1b"
                if ch == "\x1b":
                    return None
                self.error, error = "", self.error
                if ch in ("\n", "\r", curses.KEY_ENTER):
                    if not self.text:
                        return self.day
                    try:
                        return self.store.check_done_on(self.task, self.text, self.today)
                    except ValueError as e:
                        self.error = str(e)
                elif ch in (curses.KEY_LEFT, curses.KEY_RIGHT):
                    self.move(-1 if ch == curses.KEY_LEFT else 1)
                elif ch in (curses.KEY_UP, curses.KEY_DOWN):
                    self.move(-7 if ch == curses.KEY_UP else 7)
                elif ch == curses.KEY_HOME:
                    self.day, self.text = self.first, ""
                elif ch == curses.KEY_END:
                    self.day, self.text = self.today, ""
                elif ch in self.BACK:
                    self.text = self.text[:-1]
                    self.typed() if self.text else None
                elif ch in ("\x15", "\x17"):  # Ctrl+U, Ctrl+W
                    self.text = ""
                elif isinstance(ch, str) and ch.isprintable() and (self.text or ch != " ") and len(self.text) < 20:
                    self.text += ch
                    self.typed()
                else:
                    self.error = error
        finally:
            try:
                show_cursor(0)
            except curses.error:
                pass
