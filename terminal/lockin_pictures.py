"""LockIN's terminal app: Insights' squares as a real picture, with rounded corners and a ring round the day picked, in
terminals that can show one (sixel graphics: foot, WezTerm, and tmux inside them). Others get ■ characters.

The picture lies exactly over cells that curses believes are blank, so curses never draws there. Whatever it draws
elsewhere stays, and whoever draws over a picture (a form) says so with covered().
"""
from __future__ import annotations

import curses
import fcntl
import math
import os
import re
import select
import struct
import subprocess
import sys
import termios
import time

GAP = 0.22    # of a square and its gap together: GitHub's 3 of 13 pixels
CORNER = 0.2  # a corner's radius, of the square: GitHub's 2 of 10
RING = 2      # pixels: the ring on the edge of the day picked, inside the square so that the gaps stay the same
EDGE = 3      # pixels left free above and below the squares


def supported(env=None) -> bool:
    """Whether the terminal shows sixel pictures: only those known to, as others would print them as rubbish."""
    env = os.environ if env is None else env
    if env.get("TMUX"):  # tmux has to be able to, and the terminal around it
        try:
            out = subprocess.run(["tmux", "display", "-p", "#{sixel_support} #{client_termname} #{client_termfeatures}"],
                                 capture_output=True, text=True, timeout=1, check=False).stdout.split()
        except (OSError, subprocess.SubprocessError):
            return False
        return len(out) == 3 and out[0] == "1" and "sixel" in out[2].split(",")
    return env.get("TERM", "").startswith(("foot", "wezterm")) or env.get("TERM_PROGRAM") == "WezTerm"


def knows_pictures(reply: str) -> bool:
    """From a terminal's answer to ask(): one that LockIN knows, and it says it has sixel (4)."""
    name, can = re.search(r"\x1bP>\|(foot|WezTerm)\b", reply), re.search(r"\x1b\[\?([\d;]+)c", reply)
    return bool(name and can and "4" in can[1].split(";")[1:])


def ask(seconds: float = 1.0) -> str:
    """Asks the terminal for its background colour, its name and what it can do: TERM is often xterm-256color whatever
    it really is (foot's term= setting). Every terminal answers the last question, so this only waits as long as one
    that doesn't. Needs curses to have started; keys that were typed meanwhile are kept."""
    try:
        fd = sys.__stdin__.fileno()
        os.write(sys.__stdout__.fileno(), b"\x1b]11;?\x1b\\\x1b[>0q\x1b[c")
        got, end, done = b"", time.monotonic() + seconds, None
        while not done and (left := end - time.monotonic()) > 0:
            if select.select([fd], [], [], left)[0]:
                more = os.read(fd, 1024)
                if not more:
                    break
                got += more
                done = re.search(rb"\x1b\[\?[\d;]*c", got)
    except (OSError, ValueError, AttributeError):
        return ""
    reply = got.decode(errors="replace")
    typed = re.sub(r"\x1bP.*?\x1b\\|\x1b\[\?[\d;]*c|\x1b\]11;[^\x07\x1b]*(?:\x07|\x1b\\)", "", reply, flags=re.S)
    if "\x1b" not in typed:
        for ch in reversed(typed):
            curses.unget_wch(ch)
    return reply


def light_background(reply: str) -> bool | None:
    """From a terminal's answer to ask(): whether its background is light. None if it didn't say."""
    m = re.search(r"\x1b\]11;rgba?:([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})", reply)
    if not m:
        return None
    r, g, b = (int(x, 16) / (16 ** len(x) - 1) for x in m.groups())
    return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.5


def cell_size() -> tuple[int, int] | None:
    """A character cell's (width, height) in pixels, if the terminal says."""
    try:
        rows, cols, w, h = struct.unpack("4H", fcntl.ioctl(sys.__stdout__.fileno(), termios.TIOCGWINSZ, bytes(8)))
    except (OSError, ValueError, AttributeError):
        return None
    if not (rows and cols and w // cols >= 6 and h // rows >= 12):
        return None  # (not known, or too small for a square to look like one)
    return w // cols, h // rows


def box(w: int, h: int, r: int) -> list[tuple[int, int]]:
    """A rounded box, as the (first, last + 1) column filled in each row."""
    out = []
    for y in range(h):
        d = max(r - y - 0.5, y + 0.5 - (h - r), 0)  # how far into a corner this row is
        cut = round(r - math.sqrt(max(0.0, r * r - d * d))) if d else 0
        out.append((cut, w - cut))
    return out


class Canvas:
    """Pixels in a few colours, written as a sixel. Unpainted ones stay see-through."""

    def __init__(self, w: int, h: int):
        self.w, self.h = w, h
        self.colours: list[str] = []
        self.bands: list[dict[int, bytearray]] = [{} for _ in range((h + 5) // 6)]  # six rows each: colour -> bits

    def run(self, y: int, x0: int, x1: int, colour: str) -> None:
        if not 0 <= y < self.h:
            return
        if colour not in self.colours:
            self.colours.append(colour)
        line = self.bands[y // 6].setdefault(self.colours.index(colour), bytearray(self.w))
        bit = 1 << y % 6
        for x in range(max(0, x0), min(self.w, x1)):
            line[x] |= bit

    def square(self, x: int, y: int, w: int, h: int, colour: str, ring: str | None = None) -> None:
        r = max(2, round(CORNER * w))
        inner = box(w - 2 * RING, h - 2 * RING, max(1, r - RING)) if ring else []
        for dy, (a, b) in enumerate(box(w, h, r)):
            if ring and 0 <= dy - RING < len(inner):
                i, j = (RING + side for side in inner[dy - RING])
                self.run(y + dy, x + a, x + i, ring)
                self.run(y + dy, x + i, x + j, colour)
                self.run(y + dy, x + j, x + b, ring)
            else:
                self.run(y + dy, x + a, x + b, ring or colour)

    def sixel(self) -> str:
        out = [f'\x1bP0;1;0q"1;1;{self.w};{self.h}']
        for n, c in enumerate(self.colours):
            r, g, b = (round(int(c[i:i + 2], 16) * 100 / 255) for i in (1, 3, 5))
            out.append(f"#{n};2;{r};{g};{b}")
        for band in self.bands:
            lines = []
            for n, bits in band.items():
                line, x = [f"#{n}"], 0
                bits = bytes(bits).rstrip(b"\0")
                while x < len(bits):
                    end = x + 1
                    while end < len(bits) and bits[end] == bits[x]:
                        end += 1
                    ch = chr(63 + bits[x])
                    line.append(f"!{end - x}{ch}" if end - x > 3 else ch * (end - x))
                    x = end
                lines.append("".join(line))
            out.append("$".join(lines) + "-")
        return "".join(out) + "\x1b\\"


def grid(weeks: list[list[str | None]], cell: tuple[int, int], picked: tuple[int, int] | None = None, ring: str = "") -> str:
    """The squares: a column a week, each a list of colours from Monday down. A week is two cells wide and a day one
    high, so that clicks and the labels beside them line up. `picked` is the (week, weekday) with the ring."""
    cw, ch = cell
    rows = max(map(len, weeks), default=0)
    pitch, gap = 2 * cw, max(3, round(GAP * min(2 * cw, ch)))
    side = pitch - gap
    high = 7 * ch // 6 * 6 if rows > 1 else ch // 6 * 6  # (whole sixel bands, so it can't reach into the next line)
    h = min(side + 1, ch - gap)
    canvas = Canvas(len(weeks) * pitch, high)
    for w, days in enumerate(weeks):
        for d, colour in enumerate(days):
            if colour:
                y = EDGE + round(d * (high - 2 * EDGE - h) / 6) if rows > 1 else min((ch - h) // 2, high - h)
                canvas.square(w * pitch + gap // 2, y, side, h, colour, ring if picked == (w, d) else None)
    return canvas.sixel()


class Pictures:
    """The pictures on screen. A draw starts with start(), says what it wants with want(), and ends with show()."""
    can = False                    # the terminal shows them
    said = False                   # ... by its own answer, whatever TERM is
    on = False                     # ... and they're wanted now: not behind some pop-ups (see covered)
    wanted: list[tuple] = []       # (y, x, rows, columns, sixel)
    shown: list[tuple] = []
    stale = False                  # something was drawn over them
    moved = False                  # the terminal changed size since they were shown
    redraw = staticmethod(lambda: None)  # paints the board

    @classmethod
    def begin(cls, redraw, reply: str | None = None) -> None:
        """Once, when the app opens. `reply`: the terminal's answer to ask(), if it was asked already."""
        cls.said = not supported() and not os.environ.get("TMUX") and os.environ.get("TERM", "").startswith("xterm") \
            and knows_pictures(ask() if reply is None else reply)
        cls.can = cls.on = supported() or cls.said
        cls.redraw = staticmethod(redraw)
        cls.wanted, cls.shown, cls.stale, cls.moved = [], [], False, False

    @classmethod
    def start(cls) -> None:
        cls.wanted = []

    @classmethod
    def want(cls, y: int, x: int, rows: int, cols: int, sixel: str) -> None:
        cls.wanted.append((y, x, rows, cols, sixel))

    @classmethod
    def covered(cls) -> None:
        """A pop-up is about to be drawn over the board: until it closes, the board behind it has characters for
        squares. The pictures go first: the pop-up's own drawing could move them (see show), tmux drops a whole picture
        once anything touches it, and putting them back after each of its draws would paint over the pop-up."""
        if cls.on and cls.shown:
            cls.on = False
            cls.redraw()  # (which wipes them)
        if cls.shown:
            cls.write(cls._wipe())
            cls.shown = []
        cls.stale = True

    @classmethod
    def resized(cls, scr) -> None:
        """The terminal may have moved or dropped them: everything is drawn afresh. (And tmux may be in another
        terminal now, one that can't show them.)"""
        if cls.can or os.environ.get("TMUX"):
            scr.clearok(True)
            cls.stale = cls.moved = True
            cls.can = supported() or cls.said
            cls.on = cls.on and cls.can

    @classmethod
    def show(cls, update) -> None:
        """`update` has curses draw. The pictures on screen are wiped before it and the wanted ones shown after it, even
        when they're the same: curses may scroll part of the screen to save redrawing, and foot moves every picture
        along with such a scroll (even those outside it), to where they couldn't be wiped any more. The terminal is
        asked to show it all at once, so nothing flickers; not tmux, which then draws its text last and drops the
        picture."""
        if not (cls.wanted or cls.shown):
            update()
            return
        hold, go = ("", "") if os.environ.get("TMUX") else ("\x1b[?2026h", "\x1b[?2026l")
        cls.write(hold + cls._wipe())
        update()
        cls.write("".join(f"\x1b7\x1b[{y + 1};{x + 1}H{sixel}\x1b8" for y, x, _, _, sixel in cls.wanted) + go)
        cls.shown, cls.stale, cls.moved = cls.wanted, False, False

    @classmethod
    def end(cls) -> None:
        if cls.shown:
            cls.write(cls._wipe())
        cls.shown = cls.wanted = []

    @classmethod
    def _wipe(cls) -> str:
        """Blanks their cells, as curses has them."""
        cells = "".join(f"\x1b[{y + 1 + i};{x + 1}H\x1b[{cols}X" for y, x, rows, cols, _ in cls.shown for i in range(rows))
        return f"\x1b7\x1b[0m{cells}\x1b8" if cells else ""

    @classmethod
    def write(cls, text: str) -> None:
        if text:
            data = text.encode()
            while data:
                data = data[os.write(sys.__stdout__.fileno(), data):]
