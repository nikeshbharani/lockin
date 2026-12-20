#!/usr/bin/env python3
"""LockIN for the Linux terminal.

  lockin                      open today's board (interactive)
  lockin ls                   print today's tasks
  lockin add "Title" [-p high|med|low] [-t 7:30] [-d tomorrow] [-r]
  lockin done N               tick task number N from `lockin ls`
  lockin upcoming             print tasks scheduled for later days
  lockin date-order [auto|dmy|mdy|ymd]   how typed dates like 5/12 are read (default: your region)
  lockin history              print the last 30 days
  lockin routines             list routines
  lockin routine "Title" [--daily|--weekdays|--weekends|--days mon,wed|--on DATE] [-t 7:00] [-p high]
  lockin notify               send due reminders (run by the systemd timer)
  lockin install-timer        turn reminders on (install.sh does this for you)
  lockin remove-timer         turn reminders off
  lockin waybar               one-line JSON for a waybar custom module
"""
from __future__ import annotations

import argparse
import curses
import html
import json
import os
import shutil
import subprocess
import sys
import time
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
for p in (HERE, HERE.parent / "shared"):
    if (p / "lockin_core.py").exists():
        sys.path.insert(0, str(p))
        break

from lockin_core import (DAY_NAMES, PRIORITIES, REPEAT_LABELS, REPEATS, DayEntry, DayRecord, History,  # noqa: E402
                         Routine, Store, Task, clean_title, date_example, day_name, days_ago, effect_text, fmt_stamp, parse_time, plan_date,
                         reminder_text, upcoming_heading, ORDER_NAMES, default_data_dir, detect_date_order)
from lockin_history import Damaged, NewerVersion, StorageError  # noqa: E402

PRI_SHORT = {1: "!!!", 2: "!! ", 3: "!  "}
PRI_ARG = {"high": 1, "h": 1, "1": 1, "medium": 2, "med": 2, "m": 2, "2": 2, "low": 3, "l": 3, "3": 3}


# ════════════════════════════ interactive UI ════════════════════════════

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

    # A curses colour pair is stored in the attribute bits, so `cp(A) | cp(B)` silently becomes
    # some other (often undefined → black-on-black) pair. Every combination needs its own pair.

    @staticmethod
    def init() -> None:
        curses.start_color()
        try:
            curses.use_default_colors()
            bg = -1
        except curses.error:
            bg = curses.COLOR_BLACK
        many = curses.COLORS >= 256
        curses.init_pair(Colors.ACCENT, 141 if many else curses.COLOR_MAGENTA, bg)
        curses.init_pair(Colors.HIGH, 203 if many else curses.COLOR_RED, bg)
        curses.init_pair(Colors.MED, 221 if many else curses.COLOR_YELLOW, bg)
        curses.init_pair(Colors.LOW, 117 if many else curses.COLOR_CYAN, bg)
        curses.init_pair(Colors.DIM, 244 if many else curses.COLOR_WHITE, bg)
        curses.init_pair(Colors.SEL, curses.COLOR_WHITE, 237 if many else curses.COLOR_BLUE)
        curses.init_pair(Colors.OK, 114 if many else curses.COLOR_GREEN, bg)
        bar_bg = 235 if many else curses.COLOR_BLACK
        sel_bg = 237 if many else curses.COLOR_BLUE
        curses.init_pair(Colors.BAR, 250 if many else curses.COLOR_WHITE, bar_bg)
        curses.init_pair(Colors.ACCENT_BAR, 141 if many else curses.COLOR_MAGENTA, bar_bg)
        curses.init_pair(Colors.OK_BAR, 114 if many else curses.COLOR_GREEN, bar_bg)
        curses.init_pair(Colors.HIGH_BAR, 203 if many else curses.COLOR_RED, bar_bg)
        curses.init_pair(Colors.OK_SEL, 114 if many else curses.COLOR_GREEN, sel_bg)


def cp(n: int) -> int:
    return curses.color_pair(n)


PRI_COLOR = {1: Colors.HIGH, 2: Colors.MED, 3: Colors.LOW}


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
        """The first letter to show in a box this wide: the text only moves when the cursor would leave the box."""
        self.left = max(self.cursor - width + 1, min(self.left, self.cursor, max(0, len(self.value) - width + 1)))
        return self.left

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

    def __init__(self, title: str, fields: list[Field], info: list[tuple[str, str]] | None = None):
        self.title, self.fields = title, fields
        self.info = [(k, v) for k, v in (info or []) if v]  # read-only lines under the fields
        self.idx = 0
        self.error = ""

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
            put(win, y, vx, f.value[start:start + vw].ljust(vw), curses.A_UNDERLINE | cp(Colors.BAR))
            sel = f.selected() if active else None
            if sel:
                a, b = max(sel[0], start), min(sel[1], start + vw)
                put(win, y, vx + vlen(f.value[start:a]), f.value[a:b], curses.A_REVERSE | cp(Colors.BAR))
            if not f.value:
                if f.placeholder:  # part of the input line: same underline, just dimmed
                    put(win, y, vx, f.placeholder[:vw], curses.A_UNDERLINE | curses.A_DIM | cp(Colors.BAR))
                elif f.hint:
                    put(win, y, vx, f.hint[:vw], cp(Colors.BAR) | curses.A_DIM)
            return (y, vx + f.cursor - start) if active else None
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

    def draw(self, scr) -> None:
        H, W = scr.getmaxyx()
        fields = self.shown()
        self.idx = min(self.idx, len(fields) - 1)
        w = min(64, W - 4)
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
        active_f = fields[self.idx]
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
            y += gap
        for label, value in self.info:
            put(win, y, 2, f"{label:<10}", cp(Colors.BAR) | curses.A_DIM)
            put(win, y, 13, value, cp(Colors.BAR) | curses.A_DIM)
            y += gap
        help_y = hh - 2
        if self.error:
            put(win, help_y - 1, 2, self.error[: w - 4], cp(Colors.HIGH_BAR) | curses.A_BOLD)
        help_text = active_f.help or "Enter save · Esc cancel · ↑↓ move · ←→ change · Space toggle"
        put(win, help_y, 2, help_text[: w - 4], cp(Colors.BAR) | curses.A_DIM)
        win.noutrefresh()
        if cursor_pos and cursor_pos[0] < y0 + hh - 1:
            try:
                curses.curs_set(1)
                curses.setsyx(*cursor_pos)
            except curses.error:
                pass
        else:
            try:
                curses.curs_set(0)
            except curses.error:
                pass
        curses.doupdate()

    def run(self, scr, validate) -> dict | None:
        while True:
            self.draw(scr)
            try:
                ch = scr.get_wch()
            except curses.error:
                # The board sets a 30 s input timeout (to notice midnight); in a form that just
                # means "no key yet", so keep waiting instead of crashing.
                continue
            if ch == curses.KEY_RESIZE:
                continue
            fields = self.shown()
            f = fields[self.idx]
            if ch == "\x1b":
                curses.curs_set(0)
                return None
            if ch in ("\n", "\r", curses.KEY_ENTER):
                try:
                    result = validate(self.values())
                except ValueError as e:
                    self.error = str(e)
                    continue
                curses.curs_set(0)
                return result
            self.error = ""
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
        raise ValueError("Give the task a name")
    tm = parse_time(v["time"])
    day = plan_date(v["date"], current=task.date, shown=shown, order=order) if task else \
        plan_date(v["date"], order=order)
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
        raise ValueError("Give the routine a name")
    repeat = REPEATS[v["repeat"]]
    out = dict(title=title, repeat=repeat, priority=PRI_OPTS[v["priority"]][0],
               time=parse_time(v["time"]), remind=bool(v["remind"]), active=bool(v["active"]),
               days=list(v["days"]) if repeat == "days" else [], date=None)
    if repeat == "days" and not out["days"]:
        raise ValueError("Pick at least one day (Space toggles)")
    if repeat == "once":
        if not v["date"].strip():
            raise ValueError("Pick a date for a one-date routine")
        out["date"] = plan_date(v["date"], current=routine.date, shown=routine.date or "", order=order) \
            if routine else plan_date(v["date"], order=order)
    if repeat == "once" and out["active"] and out["date"] < date.today().isoformat():
        raise ValueError("That date has passed: pick a new one, or turn Active off")
    if out["remind"] and not out["time"]:
        raise ValueError("Reminders need a time (or turn Reminder off)")
    return out


# The ? sheet: two columns of (heading, [(keys, what they do)]), one under the other when there's no room.
# Keep it in step with App.handle, history_key, upcoming_key and Form.run.
SHORTCUTS = [
    [("Tasks and routines", [("a", "add"), ("Space", "done · routine on/off"),
                             ("Backspace", "done on an earlier day"), ("Enter  e", "edit"),
                             ("d", "delete"), ("p", "change priority"), ("s", "sort by priority/time"),
                             ("u  r", "undo · redo")]),
     ("Move", [("↑ ↓  j k", "one row"), ("PgUp PgDn", "a screenful"), ("Home End", "first · last (g G)")])],
    [("Go to", [("← →  Tab", "previous · next tab"), ("1  2", "Today · Routines"), ("h", "History"),
                ("l", "Upcoming"), ("Esc", "back to the tab"), ("q", "quit")]),
     ("While typing in a form", [("↑ ↓  Tab", "other fields"), ("Shift+← →", "select text"), ("Ctrl+W", "delete a word"),
                                 ("Ctrl+U", "clear the field"), ("Enter", "save"), ("Esc", "cancel")])],
]


class Sheet:
    """The keyboard shortcuts, over the board until a key closes it."""
    OPEN = ("?", curses.KEY_F1)
    COL = 35  # columns one half needs

    def __init__(self):
        self.top = 0  # first line shown, when they don't all fit

    @staticmethod
    def lines(groups) -> list[tuple]:
        """[("head", text), ("key", keys, what), ("gap",), ...]"""
        out: list[tuple] = []
        for head, keys in groups:
            out += ([("gap",)] if out else []) + [("head", head)] + [("key", *k) for k in keys]
        return out

    def draw(self, scr) -> None:
        H, W = scr.getmaxyx()
        wide = W - 4 >= 2 * self.COL + 6
        cols = [self.lines(c) for c in SHORTCUTS] if wide else [self.lines(sum(SHORTCUTS, []))]
        n = max(map(len, cols))
        w = max(1, min(W, (2 * self.COL if wide else self.COL) + 6))
        h = max(1, min(H, n + 5))
        rows = max(0, h - 5) or max(0, h - 3)  # a very short terminal gives up the blank lines
        pad = 2 if h > 5 else 1
        self.top = max(0, min(self.top, n - rows))
        win = curses.newwin(h, w, (H - h) // 2, (W - w) // 2)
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
            x = 3 + i * self.COL
            for y, ln in enumerate(col[self.top:self.top + rows], pad):
                if ln[0] == "head":
                    put(win, y, x, fit(ln[1], w - x - 2), cp(Colors.ACCENT_BAR))
                elif ln[0] == "key":
                    put(win, y, x, ln[1], cp(Colors.BAR) | curses.A_BOLD)
                    put(win, y, x + 11, fit(ln[2], max(0, w - x - 13)), cp(Colors.BAR))
        more = self.top + rows < n
        hint = "↑↓ scroll · ? close" if more or self.top else "? or Esc to close"
        put(win, h - 2, 3, fit(hint, w - 6), cp(Colors.BAR) | curses.A_DIM)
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
            if ch == curses.KEY_RESIZE:
                redraw()
            elif ch in self.OPEN or ch in ("\x1b", "q", "Q", " ", "\n", "\r", curses.KEY_ENTER):
                return
            elif ch in (curses.KEY_DOWN, "j"):
                self.top += 1  # draw() keeps it in range
            elif ch in (curses.KEY_UP, "k"):
                self.top -= 1
            elif ch in (curses.KEY_NPAGE, curses.KEY_PPAGE):
                self.top += 8 if ch == curses.KEY_NPAGE else -8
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
                    put(win, y, 12, fit(f"‹ {day_name(self.day, self.today)} · {days_ago(self.day, self.today)} ›", max(0, w - 14)),
                        cp(Colors.BAR) | curses.A_REVERSE)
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
        win.noutrefresh()
        try:
            curses.curs_set(1 if cursor else 0)
            if cursor:
                by, bx = win.getbegyx()
                curses.setsyx(by + cursor[0], bx + cursor[1])
        except curses.error:
            pass
        curses.doupdate()

    def run(self, scr, redraw) -> date | None:
        """The day, or None if it was cancelled."""
        try:
            while True:
                self.draw(scr)
                try:
                    ch = scr.get_wch()
                except curses.error:
                    continue  # the input timeout: no key yet
                if ch == curses.KEY_RESIZE:
                    redraw()
                    continue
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
                curses.curs_set(0)
            except curses.error:
                pass


def wrap(i: int, n: int) -> int:
    """Row `i` of a list of `n`, going round at the ends: ↑ on the first row is the last, ↓ on the last the first."""
    return i % n if n else 0


class Arrows:
    """Tells scrolling from pressing ↑ ↓, so that a list goes round for a key press but stops at its ends for the
    wheel or trackpad. Terminals send scrolling as ↑ ↓ presses too, and asking for real mouse events instead would
    stop the mouse from selecting text. What differs is the timing: scrolling comes as a rapid run, a press comes
    alone. (A key held down is a rapid run as well, so it also stops at the end; the next press goes round.)"""
    KEYS = (curses.KEY_UP, curses.KEY_DOWN)
    RAPID = 0.08  # seconds between arrows: quicker than anyone taps, slower than scrolling or a held key
    REST = 0.3    # scrolling is over after this long without one, as it has gaps when it's slow
    BUNCH = 0.015  # scrolling sends several at once; a held key repeats evenly, 20 ms or more apart
    PEEK_MS = 80  # how long a lone arrow at the end waits to see if it's the start of a run

    def __init__(self, scr):
        self.scr, self.running, self.since, self.peeked = scr, False, time.monotonic(), 0.0
        self.last, self.bunched = 0.0, 0

    def waiting(self) -> None:
        """About to wait for the next key. (Measured from here, so a slow redraw doesn't look like a pause.)"""
        self.since, self.peeked = time.monotonic() - self.peeked, 0.0

    def got(self, ch) -> None:
        """The key that came."""
        now = time.monotonic()
        scrolling = self.running and self.bunched >= 3  # (one or two can be a held key after a hiccup)
        self.running = ch in self.KEYS and now - self.since < (self.REST if scrolling else self.RAPID)
        self.bunched = self.bunched + (now - self.last < self.BUNCH) if self.running else 0
        self.last = now

    def step(self, ch, i: int, n: int) -> int:
        """The row that ↑ or ↓ goes to from row `i` of `n`."""
        to = i + (1 if ch == curses.KEY_DOWN else -1)
        if 0 <= to < n:
            return to
        if not self.running:
            self.running = self._more_coming()
        return max(0, min(i, n - 1)) if self.running else wrap(to, n)

    def _more_coming(self) -> bool:
        self.scr.timeout(self.PEEK_MS)
        try:
            ch = self.scr.get_wch()
        except curses.error:
            self.peeked = self.PEEK_MS / 1000  # part of the wait for the next key
            return False
        curses.unget_wch(ch) if isinstance(ch, str) else curses.ungetch(ch)
        return ch in self.KEYS


class App:
    TABS = ["Today", "Routines"]
    TAB_KEYS = {"1": 0, "t": 0, "2": 1}  # straight to a tab
    TAB_STEPS = {"\t": 1, curses.KEY_RIGHT: 1, curses.KEY_BTAB: -1, curses.KEY_LEFT: -1}  # next/previous, going round
    MSG_SECONDS = 5  # how long a message covers the key hints in the footer
    IDLE_MS = 30_000  # wake up this often to catch midnight / external edits

    def __init__(self, scr, store: Store):
        self.scr, self.store = scr, store
        self.arrows = Arrows(scr)
        self.tab = 0
        self.sel = [0, 0]
        self.msg = ""
        self.confirm: tuple[str, callable] | None = None
        self.history = History(store)
        self.view = "today"          # on the Today tab: "today", "history" (h) or "upcoming" (l), in the list area
        self.streak_shown = False    # the top bar has the streak (it's left out when there's no room)
        self.back_tab = 0            # the tab History/Upcoming was opened from: closing it goes back there
        self.hist_sel = 0            # History: selected task
        self.hist_scroll = 0         # History: first visible line
        self.up_sel = 0              # Upcoming: selected task
        self.up_scroll = 0           # Upcoming: first visible line
        self.day = date.today()
        self._reminders: bool | None = None
        self._reminders_checked = 0.0

    def reminders_off_warning(self) -> bool:
        """Reminders are switched off but something is set to remind: worth telling the user."""
        now = time.monotonic()
        if not self._reminders_checked or now - self._reminders_checked >= 30:
            self._reminders = reminders_running()
            self._reminders_checked = now
        if self._reminders is not False:
            return False
        today = date.today().isoformat()
        return (any(t.remind and t.time and not t.done and t.date >= today for t in self.store.tasks)
                or any(r.active and r.remind and r.time for r in self.store.routines))

    @property
    def msg(self) -> str:
        """The footer message, until it has been up for MSG_SECONDS."""
        return self._msg if time.monotonic() < self._msg_until else ""

    @msg.setter
    def msg(self, text: str) -> None:
        self._msg, self.msg_bad = text, False
        self._msg_until = time.monotonic() + self.MSG_SECONDS

    @property
    def sort(self) -> str:
        """The current tab's sort: each has its own."""
        return self.store.routine_sort if self.tab == 1 else self.store.settings.get("sort", "priority")

    def items(self):
        if self.tab == 0:
            return self.store.today_tasks()
        return self.store.sorted_routines()

    # ---- drawing ----
    def draw(self) -> None:
        s = self.scr
        s.erase()
        H, W = s.getmaxyx()
        today = date.today()
        put(s, 0, 0, " " * W, cp(Colors.BAR))
        put(s, 0, 1, "LockIN", cp(Colors.ACCENT_BAR) | curses.A_BOLD)
        tasks_today = self.store.today_tasks()
        done = sum(t.done for t in tasks_today)
        prog, streak = f"{done}/{len(tasks_today)} done", self.store.streak(today)
        # "2/11 done · 6-day streak" on the right. When narrow the date is shortened first, then the streak goes.
        full, short, tail = today.strftime("· %A %d %B"), today.strftime("· %a %d %b"), f" · {streak}-day streak"
        for day, end in ((full, tail), (short, tail), (full, ""), (short, ""), ("", "")):
            at = W - 2 - len(prog + end)
            if 8 + len(day) + 2 <= at:
                break
        at, self.streak_shown = max(0, at), bool(end)
        put(s, 0, 8, day, cp(Colors.BAR))
        put(s, 0, at, prog, cp(Colors.OK_BAR) if tasks_today and done == len(tasks_today) else cp(Colors.BAR))
        if end:
            put(s, 0, at + len(prog), " · ", cp(Colors.BAR))
            put(s, 0, at + len(prog) + 3, end[3:], cp(Colors.ACCENT_BAR if streak else Colors.BAR))  # no streak: grey
        x = 1
        for i, name in enumerate(self.TABS):
            label = f" {name} "
            # History and Upcoming belong to neither tab: no tab is highlighted while one is open
            current = i == self.tab and self.view == "today"
            put(s, 2, x, label, (curses.A_REVERSE | curses.A_BOLD | cp(Colors.ACCENT)) if current else cp(Colors.DIM))
            x += len(label) + 1
        room = W - 2 - (x + 2)  # right of the tabs
        fitting = lambda *texts: next((t for t in texts if len(t) <= room), "")  # longest first
        # what the list shows; the keys are in the footer
        if self.tab == 0 and self.view == "history":
            info = fitting("History · last 30 days", "History")
            put(s, 2, W - len(info) - 2, info, cp(Colors.ACCENT) | curses.A_BOLD)
        elif self.tab == 0 and self.view == "upcoming":
            info = fitting("Upcoming · scheduled for later", "Upcoming")
            put(s, 2, W - len(info) - 2, info, cp(Colors.ACCENT) | curses.A_BOLD)
        else:
            name = "Priority" if self.sort == "priority" else "Time"
            info = fitting(f"Sort: {name}", name)
            put(s, 2, W - len(info) - 2, info, cp(Colors.DIM))
        put(s, 3, 1, "─" * (W - 2), cp(Colors.DIM))
        items = self.items()
        top, bottom = 4, H - 2
        sel = self.sel[self.tab] = max(0, min(self.sel[self.tab], len(items) - 1))
        if self.tab == 0 and self.view == "history":
            self.draw_history(top, bottom, W, today)
        elif self.tab == 0 and self.view == "upcoming":
            self.draw_upcoming(top, bottom, W, today)
        elif self.tab == 0:
            self.draw_today(items, sel, top, bottom, W, today)
        else:
            self.draw_list(items, sel, top, bottom, W, self.draw_routine,
                           "No routines yet. Press  a  to add one (e.g. daily LeetCode at 7:00).")
        put(s, H - 2, 1, "─" * (W - 2), cp(Colors.DIM))
        if self.reminders_off_warning():
            put(s, H - 2, 3, " Reminders are off · run: lockin install-timer ", cp(Colors.MED) | curses.A_BOLD)
        if self.confirm:
            put(s, H - 1, 1, self.confirm[0] + "  (y/n)", cp(Colors.HIGH) | curses.A_BOLD)
        elif self.msg:
            put(s, H - 1, 1, self.msg, cp(Colors.HIGH) | curses.A_BOLD if self.msg_bad else cp(Colors.OK))
        else:
            put(s, H - 1, 1, self.key_hints(W - 2), cp(Colors.DIM))
        s.noutrefresh()
        curses.doupdate()

    # Footer hints, most useful first: the ones at the end of `drop` go first when the terminal is narrow.
    HINTS = {
        "today": ["a add", "␣ done", "Bksp done earlier", "e edit", "d delete", "u/r undo/redo", "s sort", "h history",
                  "l upcoming", "Tab routines", "? keys", "q quit"],
        "routines": ["a add", "e edit", "␣ on/off", "d delete", "u/r undo/redo", "s sort", "h history", "l upcoming",
                     "Tab today", "? keys", "q quit"],
        "history": ["↑↓ scroll", "␣ reopen · mark done", "u/r undo/redo", "h/Esc back", "? keys", "q quit"],
        "upcoming": ["↑↓ move", "a add", "e edit", "d delete", "u/r undo/redo", "l/Esc back", "? keys", "q quit"],
    }
    DROP = ["↑↓ move", "↑↓ scroll", "e edit", "s sort", "Tab routines", "Tab today", "Bksp done earlier", "u/r undo/redo",
            "l upcoming", "h history", "a add", "d delete"]

    def key_hints(self, width: int) -> str:
        hints = list(self.HINTS[self.view if self.tab == 0 else "routines"])
        for h in self.DROP:
            if len("  ".join(hints)) <= width:
                break
            if h in hints:
                hints.remove(h)
        return "  ".join(hints)

    def history_lines(self, today: date) -> list[tuple]:
        """The History list as lines: ("summary", text), ("gap",), ("day", label, count), ("task", entry)."""
        days = self.store.history(today)
        streak = 0 if self.streak_shown else self.store.streak(today)  # don't say it twice on one screen
        lines: list[tuple] = [("summary", history_summary(days, streak))]
        for rec in days:
            if not rec.entries and not rec.today:
                continue
            lines += [("gap",), ("day", day_label(rec.day, today), day_count(rec))]
            lines += [("task", e) for e in rec.entries]
        return lines

    def history_tasks(self) -> list[DayEntry]:
        return [ln[1] for ln in self.history_lines(date.today()) if ln[0] == "task"]

    def history_day(self, sel: int) -> date:
        """The day the selected History task is listed under."""
        return [rec.day for rec in self.store.history(date.today()) for _ in rec.entries][sel]

    def draw_history(self, top, bottom, W, today) -> None:
        self.hist_sel, self.hist_scroll = self.draw_days(
            self.history_lines(today), self.hist_sel, self.hist_scroll, top, bottom, W, self.draw_done_task,
            "Nothing here yet: finished tasks will show up by day.")

    def draw_days(self, lines, sel, scroll, top, bottom, W, draw_row, empty) -> tuple[int, int]:
        """A list of ("summary", text), ("gap",), ("day", name, right-hand text) and ("task", item) lines,
        scrolled so the selected task (sel counts tasks only) stays on screen. Returns (sel, scroll) clamped."""
        rows = bottom - top
        tasks = [i for i, ln in enumerate(lines) if ln[0] == "task"]
        if rows <= 0:
            return sel, scroll
        if not tasks:
            put(self.scr, top + min(1, rows - 1), max(1, (W - vlen(empty)) // 2), empty, cp(Colors.DIM))
            return 0, 0
        sel = max(0, min(sel, len(tasks) - 1))
        at = tasks[sel]
        # keep the selection on screen; scrolling up to a day's first task brings its date line along
        first = at - 1 if lines[at - 1][0] == "day" else at
        first = 0 if sel == 0 else first
        if first < scroll:
            scroll = first
        elif at >= scroll + rows:
            scroll = at - rows + 1
        scroll = max(0, min(scroll, len(lines) - rows))
        for i, ln in enumerate(lines[scroll:scroll + rows]):
            y = top + i
            if ln[0] == "summary":
                put(self.scr, y, 2, fit(ln[1], W - 6), cp(Colors.DIM))
            elif ln[0] == "day":
                put(self.scr, y, 2, ln[1], cp(Colors.ACCENT) | curses.A_BOLD)
                if ln[2]:
                    put(self.scr, y, max(2 + len(ln[1]) + 2, W - 4 - len(ln[2])), ln[2], cp(Colors.DIM))  # clear of the arrows
            elif ln[0] == "task":
                draw_row(y, ln[1], scroll + i == at, W)
        if scroll > 0:
            put(self.scr, top, W - 3, "▲", cp(Colors.DIM))
        if scroll + rows < len(lines):
            put(self.scr, bottom - 1, W - 3, "▼", cp(Colors.DIM))
        return sel, scroll

    # ---- Upcoming (l): tasks scheduled for later days ----
    def upcoming_lines(self, today: date) -> list[tuple]:
        days = self.store.upcoming(today)
        n = sum(len(ts) for _, ts in days)
        lines: list[tuple] = [("summary", f"{n} task{'s' * (n != 1)} scheduled · each joins Today on its day")]
        for iso, ts in days:
            lines += [("gap",), ("day", *upcoming_heading(iso, today))]
            lines += [("task", t) for t in ts]
        return lines

    def upcoming_tasks(self) -> list[Task]:
        return self.store.upcoming_tasks()

    def draw_upcoming(self, top, bottom, W, today) -> None:
        self.up_sel, self.up_scroll = self.draw_days(
            self.upcoming_lines(today), self.up_sel, self.up_scroll, top, bottom, W, self.draw_later_task,
            "Nothing scheduled. Give a task a later date (e.g. tomorrow) and it waits here.")

    def draw_later_task(self, y, t: Task, selected: bool, W) -> None:
        """An Upcoming row: like a Today row, with a dim box (it can't be ticked before its day)."""
        sel_pair = cp(Colors.SEL) if selected else 0
        quiet = sel_pair if selected else cp(Colors.DIM)
        if selected:
            put(self.scr, y, 0, " " * W, sel_pair)
        put(self.scr, y, 4, "[✓]" if t.done else "[ ]", quiet)
        put(self.scr, y, 8, PRI_SHORT[t.priority], (sel_pair if selected else cp(PRI_COLOR[t.priority])) | curses.A_BOLD)
        x_time = W - 2 - 5 - 2  # leave room for the scroll arrows
        x_remind, x_routine = x_time - 2, x_time - 4
        put(self.scr, y, 12, fit(t.title, max(4, x_routine - 1 - 12)), sel_pair)
        if t.time:
            put(self.scr, y, x_time, t.time, quiet)
        if t.remind and t.time and not t.done:
            put(self.scr, y, x_remind, "◷", quiet)
        if t.routine_id:
            put(self.scr, y, x_routine, "⟳", quiet)

    def open_view(self, view: str) -> None:
        if self.view == "today":  # (switching between History and Upcoming keeps where you came from)
            self.back_tab = self.tab
        self.tab = 0
        self.view = view
        if view == "history":
            self.hist_sel, self.hist_scroll = 0, 0
        elif view == "upcoming":
            self.up_sel, self.up_scroll = 0, 0

    def close_view(self) -> None:
        """Leave History/Upcoming for the tab it was opened from."""
        self.view, self.tab, self.back_tab = "today", self.back_tab, 0

    def upcoming_key(self, ch) -> None:
        tasks = self.upcoming_tasks()
        cur = tasks[max(0, min(self.up_sel, len(tasks) - 1))] if tasks else None
        if ch in ("l", "\x1b"):
            self.close_view()
        elif ch == "h":
            self.open_view("history")
        elif ch in Arrows.KEYS:
            self.up_sel = self.arrows.step(ch, self.up_sel, len(tasks))
        elif ch in ("j", "k"):
            self.up_sel = wrap(self.up_sel + (1 if ch == "j" else -1), len(tasks))
        elif ch in (curses.KEY_HOME, "g"):
            self.up_sel = 0
        elif ch in (curses.KEY_END, "G"):
            self.up_sel = len(tasks) - 1
        elif ch in (curses.KEY_NPAGE, curses.KEY_PPAGE):
            step = max(1, self.scr.getmaxyx()[0] - 8)
            self.up_sel += step if ch == curses.KEY_NPAGE else -step
        elif ch in ("a", "n", "+"):
            self.add()
        elif cur is None:
            pass
        elif ch in ("e", "\n", "\r", curses.KEY_ENTER):
            self.edit(cur)
        elif ch in ("d", curses.KEY_DC):
            self.do(f"delete “{cur.title}”", lambda: self.store.delete_task(cur.id))
            self.msg = f"Deleted “{cur.title}”  (u to undo)"
        elif ch == "p":
            self.do(f"priority of “{cur.title}”",
                    lambda: self.store.update_task(cur.id, priority=cur.priority % 3 + 1))
        elif ch in (" ", "x"):
            self.msg = f"Not due yet: it joins Today on {upcoming_heading(cur.date)[0].split(' · ')[-1]}"

    def draw_done_task(self, y, e: DayEntry, selected: bool, W) -> None:
        """A History row. Done: green tick, no strikethrough (every row would be struck). Not done: dimmed,
        with ✗ for a missed routine task or → for a task that moved on to the next day."""
        sel_pair = cp(Colors.SEL) if selected else 0
        done = e.outcome == "done"
        quiet = sel_pair if selected else cp(Colors.DIM)
        if selected:
            put(self.scr, y, 0, " " * W, sel_pair)
        if done:
            put(self.scr, y, 4, "[✓]", (cp(Colors.OK_SEL) if selected else cp(Colors.OK)) | curses.A_BOLD)
            put(self.scr, y, 8, PRI_SHORT[e.priority], (sel_pair if selected else cp(PRI_COLOR[e.priority])))
        else:
            put(self.scr, y, 4, "[✗]" if e.outcome == "missed" else "[→]", quiet)
            put(self.scr, y, 8, PRI_SHORT[e.priority], quiet)
        x_time = W - 2 - 5 - 2  # leave room for the scroll arrows
        x_routine = x_time - 4
        x_label = x_time - 12
        title_w = max(4, (x_label if not done else x_routine) - 1 - 12)
        title = fit(e.title, title_w)
        put(self.scr, y, 12, title, sel_pair if done else quiet)
        if e.time:
            put(self.scr, y, x_time, e.time, quiet)
        if e.routine:
            put(self.scr, y, x_routine, "⟳", quiet)
        if not done:
            put(self.scr, y, x_label, "missed" if e.outcome == "missed" else "carried", quiet)

    def history_key(self, ch) -> None:
        tasks = self.history_tasks()
        if ch in ("h", "\x1b"):
            self.close_view()
        elif ch == "l":
            self.open_view("upcoming")
        elif ch in Arrows.KEYS:
            self.hist_sel = self.arrows.step(ch, self.hist_sel, len(tasks))
        elif ch in ("j", "k"):
            self.hist_sel = wrap(self.hist_sel + (1 if ch == "j" else -1), len(tasks))
        elif ch in (curses.KEY_HOME, "g"):
            self.hist_sel = 0
        elif ch in (curses.KEY_END, "G"):
            self.hist_sel = len(tasks) - 1
        elif ch in (curses.KEY_NPAGE, curses.KEY_PPAGE):
            step = max(1, self.scr.getmaxyx()[0] - 8)
            self.hist_sel += step if ch == curses.KEY_NPAGE else -step
        elif ch in (" ", "x") and tasks:
            e = tasks[max(0, min(self.hist_sel, len(tasks) - 1))]
            t = next((t for t in self.store.tasks if t.id == e.task_id), None)
            if e.outcome != "done":
                day = self.history_day(max(0, min(self.hist_sel, len(tasks) - 1)))
                if self.store.entry_task(e, day) is None:
                    self.msg = f"“{e.title}” was deleted since"
                else:
                    self.confirm = (f"Mark “{e.title}” as done on {day_name(day)}?", lambda: self.mark_entry(e, day))
            elif t is None:
                self.msg = "That task is no longer on the board (finished tasks are cleared after 30 days)"
            elif not t.done:
                self.msg = f"“{t.title}” is already open on Today"
            elif t.routine_id and t.date < date.today().isoformat():
                self.msg = "That routine's task for today is already on the board"
            else:
                self.confirm = (f"Reopen “{t.title}”? It goes back on Today, unticked.", lambda: self.move_back(t))

    def mark_entry(self, e: DayEntry, day: date) -> None:
        self.do(f"“{e.title}” done on {day_name(day)}", lambda: self.store.mark_entry_done(e, day))
        self.msg = f"“{e.title}” done on {day_name(day)}  (u to undo)"

    def done_back(self, t: Task) -> None:
        """Backspace: the task was finished on an earlier day."""
        today = date.today()
        if self.store.first_done_day(t) >= today:
            self.msg = "That's today's: for an earlier day's, press h and Space on it" if t.routine_id else \
                "You added this today, so there's no earlier day: Space marks it done"
            return
        day = DoneBack(self.store, t, today).run(self.scr, self.draw)
        if day is None:
            return
        self.do(f"“{t.title}” done on {day_name(day)}", lambda: self.store.mark_done_on(t.id, day))
        self.msg = f"“{t.title}” done on {day_name(day)}  (u to undo)"

    def move_back(self, t: Task) -> None:
        self.do(f"reopen “{t.title}”", lambda: self.store.toggle(t.id))
        self.msg = f"Reopened “{t.title}”: it's back on Today  (u to undo)"

    def draw_list(self, items, sel, top, bottom, W, draw_row, empty="", offset=0) -> None:
        """Rows top..bottom-1, scrolled so the selection (global index sel; this list starts at
        global index `offset`) stays visible."""
        rows = bottom - top
        if rows <= 0:
            return
        if not items:
            if empty:
                put(self.scr, top + min(1, rows - 1), max(1, (W - vlen(empty)) // 2), empty, cp(Colors.DIM))
            return
        local = sel - offset
        start = max(0, local - rows + 1) if 0 <= local < len(items) else 0
        for i, it in enumerate(items[start:start + rows]):
            y = top + i
            selected = start + i == local
            if selected:
                put(self.scr, y, 0, " " * W, cp(Colors.SEL))
            draw_row(y, it, selected, W)
        if start > 0:
            put(self.scr, top, W - 2, "↑", cp(Colors.DIM))
        if start + rows < len(items):
            put(self.scr, bottom - 1, W - 2, "↓", cp(Colors.DIM))

    @staticmethod
    def done_height(rows: int) -> int:
        """How many of Today's rows the Done section takes, including its divider line."""
        return max(2, round(rows * 0.3))

    def page(self, items, down: bool) -> int:
        """The row PgDn/PgUp goes to on Today or Routines: a screenful on, stopping at the ends. On Today it's
        a screenful of the section being paged, stopping at its edge first, so no row is jumped unseen."""
        sel, rows = self.sel[self.tab], self.scr.getmaxyx()[0] - 6
        first, last = 0, len(items) - 1
        if self.tab == 0:
            n_open = sum(not t.done for t in items)
            done_h = self.done_height(rows)
            if not down and sel == n_open > 0:
                return n_open - 1  # up out of Done: the open list was showing its top, so start at its end
            in_open = sel < n_open - 1 if down else sel < n_open  # at the edge, it's the next section's turn
            first, last, rows = (0, n_open - 1, rows - done_h) if in_open else (n_open, last, done_h - 1)
        step = max(1, rows - 1)  # one row stays on screen, to keep your place
        return max(0, min(sel + step, last) if down else max(sel - step, first))

    def draw_today(self, tasks, sel, top, bottom, W, today) -> None:
        """Open tasks get the top ~70%; finished ones sit in a Done section in the bottom ~30%."""
        open_ = [t for t in tasks if not t.done]
        done = [t for t in tasks if t.done]
        rows = bottom - top
        open_h = rows - self.done_height(rows)
        row = lambda y, t, selected, W: self.draw_task(y, t, selected, W, today)
        if not tasks:
            empty = "Nothing on today. Press  a  to add a task."
        elif not open_:
            empty = "All done for today. Locked in. ✓"
        else:
            empty = ""
        self.draw_list(open_, sel, top, top + open_h, W, row, empty)
        y = top + open_h
        label = f" Done ({len(done)}) "
        put(self.scr, y, 1, "──" + " " * len(label) + "─" * max(0, W - 5 - len(label)), cp(Colors.DIM))
        put(self.scr, y, 3, label, cp(Colors.OK) | curses.A_BOLD)
        self.draw_list(done, sel, y + 1, bottom, W, row,
                       "Finished tasks land here." if not done else "", offset=len(open_))

    def draw_task(self, y, t: Task, selected: bool, W, today) -> None:
        sel_pair = cp(Colors.SEL) if selected else 0
        if t.done:
            put(self.scr, y, 2, "[✓]", (cp(Colors.OK_SEL) if selected else cp(Colors.OK)) | curses.A_BOLD)
        else:
            put(self.scr, y, 2, "[ ]", sel_pair | curses.A_BOLD)
        if t.done:
            pri_attr = sel_pair | curses.A_DIM if selected else cp(Colors.DIM)
        else:
            pri_attr = (sel_pair if selected else cp(PRI_COLOR[t.priority])) | curses.A_BOLD
        put(self.scr, y, 6, PRI_SHORT[t.priority], pri_attr)
        overdue = t.date < today.isoformat() and not t.done
        # The right side is a row of fixed columns, counted from the right edge, so every row lines up
        # whatever it has: [overdue] [⟳ routine] [◷ reminder] [HH:MM]
        x_time = W - 2 - 5
        x_remind, x_routine, x_overdue = x_time - 2, x_time - 4, x_time - 12
        title_w = max(4, x_overdue - 1 - 10)
        title = fit(t.title, title_w)
        if t.done:
            put(self.scr, y, 10, strike(title), sel_pair | curses.A_DIM if selected else cp(Colors.DIM))
        else:
            put(self.scr, y, 10, title, sel_pair)
        quiet = sel_pair if selected else cp(Colors.DIM)
        if t.time:
            put(self.scr, y, x_time, t.time, quiet)
        if t.remind and t.time and not t.done:
            put(self.scr, y, x_remind, "◷", quiet)
        if t.routine_id:
            put(self.scr, y, x_routine, "⟳", quiet)
        if overdue:
            put(self.scr, y, x_overdue, "overdue", sel_pair if selected else cp(Colors.HIGH))

    def draw_routine(self, y, r: Routine, selected: bool, W) -> None:
        sel_pair = cp(Colors.SEL) if selected else 0
        dot_attr = sel_pair if selected else (cp(Colors.OK) if r.active else cp(Colors.DIM))
        put(self.scr, y, 2, "●" if r.active else "○", dot_attr)
        put(self.scr, y, 4, PRI_SHORT[r.priority], (sel_pair if selected else cp(PRI_COLOR[r.priority])) | curses.A_BOLD)
        desc = r.describe() + ("" if r.active else "  (paused)")
        title_w = max(10, W - 9 - len(desc) - 4)
        title = fit(r.title, title_w)
        put(self.scr, y, 8, title, sel_pair | (0 if r.active else curses.A_DIM))
        put(self.scr, y, W - len(desc) - 2, desc, sel_pair if selected else cp(Colors.DIM))

    # ---- actions ----
    def add(self) -> None:
        if self.tab == 0:
            order = self.store.date_order
            res = task_form(None, order=order).run(self.scr, lambda v: validate_task(v, order=order))
            if res:
                self.do(f"add “{res['title']}”", lambda: self.store.add_task(**res))
                if res["date"] > date.today().isoformat():
                    when = upcoming_heading(res["date"])[0].split(" · ")[-1]
                    self.msg = f"Added “{res['title']}” for {when}"
                else:
                    self.msg = f"Added “{res['title']}”"
        else:
            order = self.store.date_order
            res = routine_form(None, order).run(self.scr, lambda v: validate_routine(v, order=order))
            if res:
                self.do(f"add routine “{res['title']}”", lambda: self.store.add_routine(**res))
                r = self.store.routines[-1]
                self.msg = f"Routine saved: {r.title} · {r.describe()}"

    def edit(self, item) -> None:
        if self.tab == 0:
            if item.routine_id:
                self.msg = "This came from a routine: edits apply to today only. Change the routine in Routines."
            shown = edit_date(item.date)  # once, so the form and the check agree even across midnight
            order = self.store.date_order
            res = task_form(item, shown, order).run(self.scr, lambda v: validate_task(v, item, shown, order))
            if res:
                self.do(f"edit “{res['title']}”", lambda: self.store.update_task(item.id, **res))
                today = date.today().isoformat()
                if self.view == "upcoming" and res["date"] <= today:
                    self.msg = "Task updated: it's on Today now"
                elif self.view != "upcoming" and res["date"] > today:
                    self.msg = f"Task updated: moved to {upcoming_heading(res['date'])[0].split(' · ')[-1]}"
                else:
                    self.msg = "Task updated"
        else:
            order = self.store.date_order
            res = routine_form(item, order).run(self.scr, lambda v: validate_routine(v, item, order))
            if res:
                self.do(f"edit routine “{res['title']}”", lambda: self.store.update_routine(item.id, **res))
                self.msg = "Routine updated"

    def check_day(self) -> None:
        """At midnight: move the board to the new day. Yesterday's changes can't be undone any more."""
        if date.today() != self.day:
            self.store.refresh_day()  # first: if it can't be saved, the next check tries again
            self.day = date.today()
            self.history.clear()

    def do(self, label: str, action) -> None:
        self.check_day()  # a form or prompt may have been open past midnight
        self.history.do(label, action)

    def undo_redo(self, redo: bool) -> None:
        self.check_day()
        res = self.history.redo() if redo else self.history.undo()
        if res is None:
            self.msg = "Nothing to redo" if redo else "Nothing to undo"
            return
        change, ok = res
        if not ok:
            self.msg = f"Can't {'redo' if redo else 'undo'} {change.label}: it was changed elsewhere"
            return
        self.msg = f"{'Redid' if redo else 'Undid'} {change.label}"
        # show what changed: go to its tab and select it if it's there
        self.tab = 1 if any(kind == "routines" for kind, *_ in change.items) else 0
        if self.tab == 1:
            self.view, self.back_tab = "today", 0
        ids = {id_ for _, id_, *_ in change.items}
        later = [i for i, t in enumerate(self.upcoming_tasks()) if t.id in ids]
        if self.tab == 0 and later:  # a task for a later day: show it in Upcoming
            self.view, self.up_sel = "upcoming", later[0]
            return
        if self.tab == 0 and self.view == "upcoming" and any(it.id in ids for it in self.items()):
            self.view, self.back_tab = "today", 0  # it's on Today now (e.g. undoing a date change)
        for i, it in enumerate(self.items()):
            if it.id in ids:
                self.sel[self.tab] = i

    def handle(self, ch) -> bool:
        items = self.items()
        cur = items[self.sel[self.tab]] if items else None
        if self.confirm:
            action, self.confirm = self.confirm[1], None
            if ch in ("y", "Y"):
                action()
            return True
        self.msg = ""
        if ch in ("q", "Q"):
            return False
        if ch in Sheet.OPEN:
            self.draw()  # without the message just cleared
            Sheet().run(self.scr, self.draw)
            return True
        if self.tab == 0 and self.view != "today" and \
                ch not in self.TAB_KEYS and ch not in self.TAB_STEPS and ch not in ("u", "r"):
            (self.history_key if self.view == "history" else self.upcoming_key)(ch)
            return True
        if ch in self.TAB_KEYS or ch in self.TAB_STEPS:
            # From History/Upcoming, Tab and ←→ switch from the tab it was opened from (Esc goes back to that one)
            here = self.back_tab if self.view != "today" else self.tab
            self.tab = self.TAB_KEYS[ch] if ch in self.TAB_KEYS else wrap(here + self.TAB_STEPS[ch], len(self.TABS))
            self.view, self.back_tab = "today", 0
        elif ch in Arrows.KEYS:
            self.sel[self.tab] = self.arrows.step(ch, self.sel[self.tab], len(items))
        elif ch in ("j", "k"):
            self.sel[self.tab] = wrap(self.sel[self.tab] + (1 if ch == "j" else -1), len(items))
        elif ch in (curses.KEY_HOME, "g"):
            self.sel[self.tab] = 0
        elif ch in (curses.KEY_END, "G"):
            self.sel[self.tab] = len(items) - 1
        elif ch in (curses.KEY_NPAGE, curses.KEY_PPAGE):
            self.sel[self.tab] = self.page(items, ch == curses.KEY_NPAGE)
        elif ch in ("a", "n", "+"):
            self.add()
        elif ch in ("h", "l"):  # from Routines too: History and Upcoming show on the Today tab
            self.open_view("history" if ch == "h" else "upcoming")
        elif ch == "s":
            (self.store.set_routine_sort if self.tab == 1 else self.store.set_sort)(
                "time" if self.sort == "priority" else "priority")
            self.msg = f"Sorted by {self.sort}"
        elif ch in ("u", "r"):
            self.undo_redo(redo=ch == "r")
        elif cur is None:
            pass
        elif ch in (" ", "x", "\n", "\r", curses.KEY_ENTER):
            if self.tab == 0:
                if ch in ("\n", "\r", curses.KEY_ENTER):
                    self.edit(cur)
                else:
                    just_ticked = not cur.done  # toggle() changes cur in place, so read it first
                    self.do(f"{'tick' if just_ticked else 'untick'} “{cur.title}”",
                            lambda: self.store.toggle(cur.id))
                    left = sum(1 for t in self.store.today_tasks() if not t.done)
                    if just_ticked:
                        if left:  # stay in the open list rather than jumping into Done
                            self.sel[0] = min(self.sel[0], left - 1)
                        self.msg = "All done for today. Locked in. ✓" if left == 0 else f"{left} left"
            elif ch in ("\n", "\r", curses.KEY_ENTER):
                self.edit(cur)
            elif not cur.active and cur.passed():
                self.msg = "Its date has passed: Enter to pick a new one"
            else:
                resume = not cur.active  # update_routine() changes cur in place, so read it first
                self.do(f"{'resume' if resume else 'pause'} “{cur.title}”",
                        lambda: self.store.update_routine(cur.id, active=resume))
                self.msg = f"{cur.title}: {'resumed' if resume else 'paused'}"
        elif ch == "e":
            self.edit(cur)
        elif ch in ("d", curses.KEY_DC):
            if self.tab == 0:
                self.do(f"delete “{cur.title}”", lambda: self.store.delete_task(cur.id))
                self.msg = f"Deleted “{cur.title}”  (u to undo)"
            else:
                self.confirm = (f"Delete routine “{cur.title}” (and its unfinished task today)?",
                                lambda: self.delete_routine(cur))
        elif ch in DoneBack.BACK and self.tab == 0:
            self.done_back(cur)
        elif ch in ("p",) and self.tab == 0:  # cycle priority quickly
            self.do(f"priority of “{cur.title}”",
                    lambda: self.store.update_task(cur.id, priority=cur.priority % 3 + 1))
        return True

    def delete_routine(self, r: Routine) -> None:
        self.do(f"delete routine “{r.title}”", lambda: self.store.delete_routine(r.id))
        self.msg = f"Deleted routine “{r.title}”  (u to undo)"

    def trouble(self, e: StorageError) -> None:
        """Something couldn't be saved or read: say so. The board shows what is saved. (Damage ends the board:
        run_tui asks what to do.)"""
        if isinstance(e, (Damaged, NewerVersion)):
            raise e
        self.msg, self.msg_bad = str(e), True

    def run(self) -> None:
        curses.curs_set(0)
        self.msg, self.store.log.notice = self.store.log.notice, ""
        fresh = waiting = True
        while True:
            try:
                if fresh:
                    self.store.refresh_day()
                    fresh = False
                self.check_day()
                self.store.reload_if_changed()
            except StorageError as e:
                self.trouble(e)
            try:
                self.draw()
            except StorageError as e:  # even the board can't be read
                self.trouble(e)
                put(self.scr, self.scr.getmaxyx()[0] - 1, 1, self.msg, cp(Colors.HIGH) | curses.A_BOLD)
                self.scr.refresh()
            # a message on screen: wake up when it's time to take it down
            left = int((self._msg_until - time.monotonic()) * 1000) + 1 if self.msg else self.IDLE_MS
            self.scr.timeout(max(1, left))
            if waiting:
                self.arrows.waiting()
            try:
                ch = self.scr.get_wch()
                waiting = True
            except curses.error:
                waiting = False  # still the same wait
                continue
            finally:
                self.scr.timeout(self.IDLE_MS)  # forms read keys from the same screen
            self.arrows.got(ch)
            if ch == curses.KEY_RESIZE:
                continue
            try:
                if not self.handle(ch):
                    break
            except StorageError as e:
                self.trouble(e)


def settle(e: Damaged) -> bool:
    """The tasks can't be loaded: ask what to do. True if it was put right, False to leave it all as it is."""
    print(f"\nCouldn't load your tasks: {e}.\n")
    if e.offer:
        print(f"They can be restored from {e.offer}.\n")
        ask, act = "[R] Restore    [Q] Quit and leave everything as it is: ", {"r": e.restore}
    else:
        print("There's nothing to restore them from.\n")
        ask, act = "[E] Start with an empty board    [Q] Quit and leave everything as it is: ", {"e": e.start_empty}
    while True:
        try:
            print(ask, end="", flush=True)  # (input() itself would put it on stderr)
            key = input().strip().lower()[:1]
        except (EOFError, KeyboardInterrupt):
            key = "q"
        if key == "q":
            return False
        if key in act:
            try:
                act[key]()
                return True
            except StorageError as err:
                print(err)


def open_board() -> None:
    """The interactive board, asking first (or again) if the tasks turn out to be damaged."""
    store = None
    while True:
        try:
            store = store or Store()
            return run_tui(store)
        except Damaged as e:
            if not settle(e):
                sys.exit("Nothing was changed.")
            store = None


def run_tui(store: Store) -> None:
    os.environ.setdefault("ESCDELAY", "25")

    def main(scr):
        Colors.init()
        scr.keypad(True)
        App(scr, store).run()

    store.source = "tui"
    store.record("app", "tui", "opened")
    try:
        curses.wrapper(main)
    finally:
        store.record("app", "tui", "closed")


# ════════════════════════════ command line ════════════════════════════

def print_today(store: Store) -> None:
    tasks = store.today_tasks()
    today = date.today()
    tty = sys.stdout.isatty()
    c = (lambda code, s: f"\033[{code}m{s}\033[0m") if tty else (lambda code, s: s)
    print(c("1;35", "LockIN") + " · " + today.strftime("%A %d %B") +
          c("2", f"   sorted by {store.settings.get('sort', 'priority')}"))
    if not tasks:
        print(c("2", "  Nothing on today."))
    pc = {1: "1;31", 2: "1;33", 3: "1;36"}
    for i, t in enumerate(tasks, 1):
        box = c("32", "[✓]") if t.done else "[ ]"
        extra = []
        if t.time:
            extra.append(t.time)
        if t.routine_id:
            extra.append("⟳")
        if t.date < today.isoformat() and not t.done:
            extra.append(c("31", "overdue"))
        title = c("2", t.title) if t.done else t.title
        print(f"{i:>3}. {box} {c(pc[t.priority], PRI_SHORT[t.priority])} {title}  {c('2', ' '.join(extra))}")
    n = len(store.upcoming_tasks(today))
    if n:
        print(c("2", f"  {n} coming up on later days: lockin upcoming"))


def print_date_order(store: Store) -> None:
    order = store.date_order
    detected, where = detect_date_order()
    set_by = "your setting" if store.settings.get("date_order") else where
    print(f"Dates are read {ORDER_NAMES[order]}: {date_example(order)} is 25 Dec, "
          f"{date_example(order, year=True)} with the year (from {set_by}).")
    if store.settings.get("date_order"):
        print(f"Without that setting it would be {ORDER_NAMES[detected]}, from {where}. "
              "`lockin date-order auto` goes back to it.")
    else:
        print("Change it with: lockin date-order dmy | mdy | ymd")


def print_upcoming(store: Store) -> None:
    today = date.today()
    days = store.upcoming(today)
    tty = sys.stdout.isatty()
    c = (lambda code, s: f"\033[{code}m{s}\033[0m") if tty else (lambda code, s: s)
    print(c("1;35", "LockIN") + " · upcoming")
    if not days:
        print(c("2", "  Nothing scheduled. Add one with: lockin add \"Title\" -d tomorrow"))
    pc = {1: "1;31", 2: "1;33", 3: "1;36"}
    for iso, tasks in days:
        name, how = upcoming_heading(iso, today)
        print("\n" + c("1;35", name) + (c("2", f"  {how}") if how else ""))
        for t in tasks:
            extra = " ".join(x for x in (t.time, "◷" if t.remind and t.time else None, "⟳" if t.routine_id else None) if x)
            box = c("32", "[✓]") if t.done else "[ ]"
            print(f"  {box} {c(pc[t.priority], PRI_SHORT[t.priority])} {t.title}  {c('2', extra)}".rstrip())


def day_label(d: date, today: date) -> str:
    name = {0: "Today · ", 1: "Yesterday · "}.get((today - d).days, "")
    return f"{name}{d:%a} {d.day} {d:%b}"


def day_count(rec: DayRecord) -> str:
    """'4 of 6 done', '2 of 5 so far' (today), '3 done' (before recording began), '· estimated' if LockIN
    wasn't running that day and the rest was worked out afterwards."""
    if rec.total is None:
        text = f"{rec.done} done"
    elif rec.today:
        text = f"{rec.done} of {rec.total} so far"
    else:
        text = f"{rec.done} of {rec.total} done"
    return text + (" · estimated" if rec.estimated else "")


def history_summary(days: list[DayRecord], streak: int) -> str:
    """'52 done in 30 days · 78% · 6-day streak'. The % counts finished days whose total is known."""
    done = sum(r.done for r in days)
    known = [r for r in days if r.total and not r.today]
    parts = [f"{done} done in 30 days"]
    if known:
        parts.append(f"{round(100 * sum(r.done for r in known) / sum(r.total for r in known))}% of planned")
    if streak:
        parts.append(f"{streak}-day streak")
    return " · ".join(parts)


def print_history(store: Store) -> None:
    today = date.today()
    days = store.history(today)
    tty = sys.stdout.isatty()
    c = (lambda code, s: f"\033[{code}m{s}\033[0m") if tty else (lambda code, s: s)
    print(c("1;35", "LockIN") + " · history   " + c("2", history_summary(days, store.streak(today))))
    if not any(r.entries for r in days):
        print(c("2", "  Nothing here yet: finished tasks will show up by day."))
    pc = {1: "1;31", 2: "1;33", 3: "1;36"}
    for rec in days:
        if not rec.entries and not rec.today:
            continue
        print("\n" + c("1;35", day_label(rec.day, today)) + c("2", f"  {day_count(rec)}"))
        for e in rec.entries:
            extra = " ".join(x for x in (e.time, "⟳" if e.routine else None) if x)
            if e.outcome == "done":
                print(f"  {c('32', '[✓]')} {c(pc[e.priority], PRI_SHORT[e.priority])} {e.title}  {c('2', extra)}")
            else:
                mark, label = ("[✗]", "missed") if e.outcome == "missed" else ("[→]", "carried")
                print(c("2", f"  {mark} {PRI_SHORT[e.priority]} {e.title}  {label}  {extra}".rstrip()))


POPUP_MS = 15_000  # how long a Medium/Low reminder stays on screen (notification shells may cap this)


def app_icon() -> Path | None:
    """LockIN's icon: next to the installed script, or in the repo's windows/ folder."""
    for p in (HERE / "lockin.png", HERE.parent / "windows" / "lockin.png"):
        if p.is_file():
            return p
    return None


def notify_trouble(text: str) -> None:
    """The timer can't read the tasks, so no reminders come: say so, once a day rather than every minute."""
    told = default_data_dir() / ".trouble-notified"
    today = date.today().isoformat()
    try:
        if told.exists() and told.read_text() == today:
            return
        told.write_text(today)
    except OSError:
        return  # can't remember having said it: better silent than every minute
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "-a", "LockIN", "-u", "critical", "LockIN reminders have stopped", text], check=False)


def notify(store: Store) -> int:
    """Show the reminders that are due. Returns how many were shown: only those count as sent, so one that
    failed is tried again at the next check (within Store.REMIND_WINDOW)."""
    store.refresh_day()
    due, shown = store.due_reminders(), []
    icon = app_icon()
    for t in due:
        title, body = reminder_text(t)
        if shutil.which("notify-send"):
            if t.priority == 1:  # High: urgent, stays until dismissed
                cmd = ["notify-send", "-a", "LockIN", "-u", "critical"]
            else:
                cmd = ["notify-send", "-a", "LockIN", "-u", "normal", "-t", str(POPUP_MS)]
            if icon:
                cmd += ["-i", str(icon)]  # without it the notification shows a letter "L" placeholder
            # "--": what follows is text, even if it starts with a dash ("-5kg goal")
            r = subprocess.run(cmd + ["--", title, body], stderr=subprocess.PIPE, text=True, errors="replace", check=False)
            if r.returncode:
                store.log.report(RuntimeError(f"reminder “{title}” couldn't be shown: {r.stderr.strip()}"))
                continue
        else:
            print(f"\a⏰ {title} ({body})")
        shown.append(t)
    if shown:
        store.mark_reminded(shown)
    return len(shown)


UNIT_DIR = Path.home() / ".config" / "systemd" / "user"
UNITS = ("lockin-notify.service", "lockin-notify.timer")


def systemd_user_available() -> bool:
    """True if this machine runs systemd and a user session manager we can talk to."""
    if not shutil.which("systemctl") or not Path("/run/systemd/system").is_dir():
        return False
    r = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, check=False)
    return r.returncode == 0


def install_timer() -> bool:
    """Run `lockin notify` every minute via a systemd user timer. Returns True if reminders are on."""
    if not systemd_user_available():
        print("Reminders not enabled: no systemd user session (common on WSL, containers, some distros).\n"
              "To get them anyway, run `lockin notify` every minute, e.g. this cron line:\n"
              f"  * * * * * {sys.executable} {Path(__file__).resolve()} notify")
        return False
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve()  # the real file, not whichever `lockin` is first on PATH
    (UNIT_DIR / "lockin-notify.service").write_text(
        "[Unit]\nDescription=LockIN reminders\n\n[Service]\nType=oneshot\n"
        f"ExecStart={sys.executable} {script} notify\n")
    (UNIT_DIR / "lockin-notify.timer").write_text(
        "[Unit]\nDescription=Check LockIN reminders every minute\n\n[Timer]\n"
        "OnCalendar=*:*:00\nPersistent=true\nAccuracySec=5s\n\n[Install]\nWantedBy=timers.target\n")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
    r = subprocess.run(["systemctl", "--user", "enable", "--now", "lockin-notify.timer"],
                       capture_output=True, text=True, check=False)
    if r.returncode != 0:
        print("Reminders not enabled: the timer couldn't start (" + (r.stderr.strip() or "unknown error") + ").\n"
              "To retry: systemctl --user enable --now lockin-notify.timer")
        return False
    print("Reminders on: a desktop pop-up when a task is due (checked every minute).\n"
          "To turn them off: lockin remove-timer")
    if not shutil.which("notify-send"):
        print("Note: `notify-send` isn't installed, so pop-ups can't show yet (install libnotify).")
    return True


def reminders_running() -> bool | None:
    """True/False if the reminder timer is/isn't running; None when we can't tell (no systemd —
    the user may run `lockin notify` from cron instead, so don't claim reminders are off)."""
    if not systemd_user_available():
        return None
    r = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "lockin-notify.timer"], check=False)
    return r.returncode == 0


def remove_timer() -> bool:
    """Returns True if reminders were on (and are now off)."""
    if shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "disable", "--now", "lockin-notify.timer"],
                       capture_output=True, check=False)
    removed = False
    for name in UNITS:
        if (UNIT_DIR / name).exists():
            (UNIT_DIR / name).unlink()
            removed = True
    if shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, check=False)
    print("Reminders off.\nTo turn them back on: lockin install-timer" if removed
          else "Reminders were already off.\nTo turn them on: lockin install-timer")
    return removed


def waybar(store: Store) -> None:
    store.refresh_day()
    tasks = store.today_tasks()
    left = [t for t in tasks if not t.done]
    nxt = next(iter(left), None)
    text = f"🔒 {len(tasks) - len(left)}/{len(tasks)}" + (f" · {nxt.title[:24]}" if nxt else "")
    tip = "\n".join(f"{'✓' if t.done else '•'} {t.time or '     '}  {t.title}" for t in tasks) or "Nothing today"
    text, tip = html.escape(text, quote=False), html.escape(tip, quote=False)  # Waybar reads both as Pango markup
    print(json.dumps({"text": text, "tooltip": tip, "class": "done" if not left else "pending"}))


def parse_days(text: str) -> list[int]:
    """'mon,wed,fri' -> [0, 2, 4]. Longer names work too: 'Monday', 'tues', 'sundays'."""
    names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    days = set()
    for part in text.lower().split(","):
        if not part.strip():
            continue
        word = part.strip().rstrip("s")  # tues, sundays
        day = next((i for i, n in enumerate(names) if len(word) >= 3 and n.startswith(word)), None)
        if day is None:
            raise ValueError(f"Can't read day '{part.strip()}'. Use days like mon,wed,fri")
        days.add(day)
    if not days:
        raise ValueError("Pick at least one day. Use days like mon,wed,fri")
    return sorted(days)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="lockin", description="LockIN: today's tasks and routines.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="Run with no arguments for the interactive board.")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("ls", help="print today's tasks")
    a = sub.add_parser("add", help="add a task")
    a.add_argument("title", nargs="+")
    a.add_argument("-p", "--priority", default="med", choices=sorted(PRI_ARG))
    a.add_argument("-t", "--time")
    a.add_argument("-d", "--date", default="today")
    a.add_argument("-r", "--remind", action="store_true")
    d = sub.add_parser("done", help="tick (or untick) task N from `lockin ls`")
    d.add_argument("n", type=int)
    sub.add_parser("history", help="print what you finished in the last 30 days")
    sub.add_parser("upcoming", help="print tasks scheduled for later days")
    do = sub.add_parser("date-order", help="how typed dates like 5/12 are read: auto (your region), dmy, mdy or ymd")
    do.add_argument("order", nargs="?", choices=["auto", "dmy", "mdy", "ymd"])
    sub.add_parser("routines", help="list routines")
    r = sub.add_parser("routine", help="add a routine")
    r.add_argument("title", nargs="+")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--daily", action="store_const", dest="repeat", const="daily")
    g.add_argument("--weekdays", action="store_const", dest="repeat", const="weekdays")
    g.add_argument("--weekends", action="store_const", dest="repeat", const="weekends")
    g.add_argument("--days", help="e.g. mon,wed,fri")
    g.add_argument("--on", help="one specific date")
    r.add_argument("-t", "--time")
    r.add_argument("-p", "--priority", default="med", choices=sorted(PRI_ARG))
    r.add_argument("--no-remind", action="store_true")
    sub.add_parser("notify", help="send due reminders (for cron/systemd)")
    sub.add_parser("install-timer", help="turn reminders on (systemd user timer, done by install.sh)")
    sub.add_parser("remove-timer", help="turn reminders off")
    sub.add_parser("waybar", help="JSON status for a waybar custom module")
    x = sub.add_parser("export", help="write out the whole database (lockin.db) as JSON or CSV")
    x.add_argument("--year", type=int, help="only this year's events and board days")
    x.add_argument("--csv", metavar="FOLDER", type=Path, help="one CSV file per table in FOLDER (default: JSON to stdout)")
    args = ap.parse_args(argv)

    if args.cmd is None and sys.stdout.isatty() and sys.stdin.isatty():
        try:
            return open_board()
        except StorageError as e:
            sys.exit(str(e))
    try:
        run_command(args)
    except Damaged as e:
        if args.cmd == "notify":
            notify_trouble(f"Couldn't load your tasks: {e}. Open LockIN to fix it.")
        sys.exit(f"Couldn't load your tasks: {e}. Run `lockin` to fix it.")
    except StorageError as e:
        if args.cmd == "notify" and isinstance(e, NewerVersion):
            notify_trouble(str(e))
        sys.exit(str(e))


def run_command(args) -> None:
    store = Store(source="timer" if args.cmd == "notify" else "cli")
    if store.log.notice:
        print(store.log.notice, file=sys.stderr)
    was_on = args.cmd == "install-timer" and reminders_running()  # re-running install.sh isn't "turned on"
    try:
        if args.cmd is None:
            store.refresh_day()
            print_today(store)
        elif args.cmd == "ls":
            store.refresh_day()
            print_today(store)
        elif args.cmd == "add":
            tm = parse_time(args.time) if args.time else None
            t = store.add_task(" ".join(args.title), priority=PRI_ARG[args.priority], time=tm,
                               date=plan_date(args.date, order=store.date_order), remind=args.remind and bool(tm))
            when = "today" if t.date == date.today().isoformat() else upcoming_heading(t.date)[0].split(" · ")[-1]
            print(f"Added: {t.title} ({when}{' ' + t.time if t.time else ''})")
        elif args.cmd == "done":
            store.refresh_day()
            tasks = store.today_tasks()
            if not 1 <= args.n <= len(tasks):
                sys.exit(f"No task {args.n}. Run `lockin ls` to see numbers.")
            t = tasks[args.n - 1]
            was_done = t.done
            store.toggle(t.id)
            print(f"{'Not done' if was_done else 'Done'}: {t.title}")
        elif args.cmd == "history":
            print_history(store)
        elif args.cmd == "date-order":
            if args.order:
                store.set_date_order(args.order)
            print_date_order(store)
        elif args.cmd == "upcoming":
            store.refresh_day()
            print_upcoming(store)
        elif args.cmd == "routines":
            if not store.routines:
                print("No routines yet. Example: lockin routine \"One LeetCode problem\" --daily -t 7:00")
            for rt in store.sorted_routines():
                print(f"{'●' if rt.active else '○'} {PRI_SHORT[rt.priority]} {rt.title}  —  {rt.describe()}")
        elif args.cmd == "routine":
            tm = parse_time(args.time) if args.time else None
            kw = dict(repeat=args.repeat or "daily", priority=PRI_ARG[args.priority],
                      time=tm, remind=not args.no_remind and bool(tm))  # no time, nothing to remind at
            if args.days is not None:
                kw["repeat"], kw["days"] = "days", parse_days(args.days)
            if args.on is not None:
                if not args.on.strip():
                    raise ValueError("Pick a date for a one-date routine")
                kw["repeat"], kw["date"] = "once", plan_date(args.on, order=store.date_order)
            rt = store.add_routine(" ".join(args.title), **kw)
            print(f"Routine saved: {rt.title} — {rt.describe()}")
            timer = UNIT_DIR / "lockin-notify.timer"
            if rt.remind and rt.time and not timer.exists():
                print("Tip: reminders aren't on yet. Run `lockin install-timer` so they pop up.")
        elif args.cmd == "notify":
            notify(store)
        elif args.cmd == "install-timer":
            on = install_timer()
            if on and not was_on:
                store.record("settings", "reminders", "reminders_on")
            sys.exit(0 if on else 1)
        elif args.cmd == "remove-timer":
            if remove_timer():
                store.record("settings", "reminders", "reminders_off")
        elif args.cmd == "export":
            if args.csv:
                for p in store.log.export_csv(args.csv, args.year):
                    print(p)
            else:
                json.dump(store.log.export(args.year), sys.stdout, indent=2, ensure_ascii=False)
                print()
        elif args.cmd == "waybar":
            waybar(store)
    except ValueError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
