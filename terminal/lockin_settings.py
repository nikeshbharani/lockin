"""LockIN's terminal Settings page (, or the ⚙ at the top): the choices, and saving or loading a copy of everything."""
from __future__ import annotations

import contextlib
import curses
import io
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from lockin_copy import Exists, here, latest, load_copy, new_name, read_copy, save_copy, short, typed_path
from lockin_dates import date_example
from lockin_forms import Again, Colors, Field, Form, Mouse, cp, fit, put, vlen
from lockin_pictures import Pictures
from lockin_report import report, version_text
from lockin_timer import install_timer, remove_timer

LABEL_W = 15


@dataclass
class Choice:
    label: str
    options: list[tuple[object, str]]  # (value, its name)
    now: object
    pick: object                       # called with the value chosen
    hint: str


@dataclass
class Action:
    label: str
    do: object
    hint: str


class SettingsView:
    HINTS = ["↑↓ move", "←→ change", ",/Esc back", "? keys", "q quit"]
    ACTION_HINTS = ["↑↓ move", "Enter choose", ",/Esc back", "? keys", "q quit"]

    def __init__(self, app):
        self.app, self.sel, self.top = app, 0, 0
        self.version = ""  # (worked out when first shown: a copy run from git asks git)

    @property
    def store(self):
        return self.app.store

    def rows(self) -> list:
        s, order = self.store.settings, self.store.date_order
        reminders = self.app.reminders()
        on_off = [(True, "On"), (False, "Off")]
        return [
            Choice("Colours", [("terminal", "Terminal"), ("lockin", "LockIN")],
                   "terminal" if Colors.terminal else "lockin", self._colours,
                   "Terminal: your terminal's theme around the tasks (Omarchy and others). LockIN: its own colours."),
            Choice("Theme", [("auto", "Auto"), ("dark", "Dark"), ("light", "Light")],
                   s.get("terminal_theme") if s.get("terminal_theme") in ("dark", "light") else "auto", self._theme,
                   "For LockIN's own colours: a light or dark background. Auto asks your terminal."),
            Choice("Typed dates", [("auto", "Auto"), ("dmy", "Day first"), ("mdy", "Month first"), ("ymd", "Year first")],
                   s.get("date_order", "auto"), self.store.set_date_order,
                   f"25 December is typed {date_example(order)}, or {date_example(order, year=True)}. Auto follows your region."),
            Choice("Reminders", on_off, reminders, self._reminders,
                   "They need systemd, which isn't running here. The README has another way." if reminders is None else
                   "A pop-up when a task is due, even with LockIN closed."),
            Choice("Mouse", on_off, s.get("mouse") is not False, self._mouse,
                   "On: hold Shift to select text. Off: dragging selects text."),
            Action("Save a copy", self.save, "Everything in one file: a backup, or to move to another computer."),
            Action("Load a copy", self.load, "Replaces everything here with a saved copy, from Linux or Windows."),
            Action("Report a problem", self.report, "Opens a GitHub issue with your system details and any crash, for you to send."),
        ]

    # ---------- drawing ----------
    def draw(self, scr, top: int, bottom: int, W: int) -> None:
        rows = self.rows()
        self.sel = max(0, min(self.sel, len(rows) - 1))
        lines: list = []
        for i, r in enumerate(rows):
            if i and isinstance(r, Action) and isinstance(rows[i - 1], Choice):
                lines.append(None)
            lines.append(i)
        lines += [None, "hint"]
        room = max(1, bottom - top - 1)
        first = 1 if room >= len(lines) else 0  # a blank line on top, if there's space
        room = bottom - top - first
        if room < len(lines) and room >= 4:     # short: the rows scroll and the hint stays
            lines = lines[:-2]
            room -= 1
            put(scr, bottom - 1, 2, fit(rows[self.sel].hint, W - 4), cp(Colors.DIM))
        at = lines.index(self.sel)
        self.top = max(0, min(max(at - room + 1, min(self.top, at)), len(lines) - room))
        if room >= len(lines) + 2:  # room to spare: which LockIN this is, at the bottom
            if not self.version:
                self.version = version_text()
            put(scr, bottom - 1, 2, fit(self.version, W - 4), cp(Colors.DIM))
        for y, ln in enumerate(lines[self.top:self.top + room], top + first):
            if ln == "hint":
                put(scr, y, 2, fit(rows[self.sel].hint, W - 4), cp(Colors.DIM))
            elif ln is not None:
                self.draw_row(scr, y, W, ln, rows[ln])
        if self.top:
            put(scr, top + first, W - 3, "▲", cp(Colors.DIM))
        if self.top + room < len(lines):
            put(scr, top + first + room - 1, W - 3, "▼", cp(Colors.DIM))

    def draw_row(self, scr, y: int, W: int, i: int, r) -> None:
        picked = i == self.sel
        plain = cp(Colors.SEL) if picked else 0
        if picked:
            put(scr, y, 0, " " * W, plain)
        put(scr, y, 2, fit(r.label, W - 4), plain | (curses.A_BOLD if picked else 0))
        if isinstance(r, Action):
            Mouse.on(y, 0, W, lambda dx, double: self._go(i) or "\n")
            return
        Mouse.on(y, 0, W, lambda dx, double: self._go(i))
        x = 2 + LABEL_W
        if x + sum(vlen(name) + 3 for _, name in r.options) > W - 3:  # no room: only the one that's on
            name = next((name for v, name in r.options if v == r.now), "?")
            put(scr, y, x, fit(f"‹ {name} ›", W - 3 - x), plain or cp(Colors.ACCENT))
            Mouse.on(y, x, vlen(name) + 4, lambda dx, double: self._go(i) or (curses.KEY_LEFT if dx < 2 else curses.KEY_RIGHT))
            return
        for value, name in r.options:
            text = fit(f" {name} ", W - 3 - x)
            on = value == r.now
            put(scr, y, x, text, curses.A_REVERSE | curses.A_BOLD | cp(Colors.ACCENT) if on else
                plain if picked else cp(Colors.DIM))
            Mouse.on(y, x, vlen(text), lambda dx, double, value=value: self._go(i) or self.choose(r, value))
            x += vlen(text) + 1

    def hints(self, width: int) -> str:
        hints = list(self.ACTION_HINTS if isinstance(self.rows()[self.sel], Action) else self.HINTS)
        for h in ("↑↓ move", "? keys"):
            if len("  ".join(hints)) > width:
                hints.remove(h)
        return "  ".join(hints)

    # ---------- keys ----------
    def _go(self, i: int) -> None:
        self.app.msg = ""
        self.sel = i

    def wheel(self, turn: int) -> None:
        self.sel = max(0, min(self.sel + turn, len(self.rows()) - 1))

    def key(self, ch) -> None:
        rows = self.rows()
        r = rows[max(0, min(self.sel, len(rows) - 1))]
        if ch in (",", "\x1b"):
            self.app.close_view()
        elif ch in ("h", "l"):
            self.app.open_view("history" if ch == "h" else "upcoming")
        elif ch in (curses.KEY_UP, curses.KEY_DOWN):
            self.sel = self.app.arrows.step(ch, self.sel, len(rows))
        elif ch in ("j", "k"):
            self.sel = (self.sel + (1 if ch == "j" else -1)) % len(rows)
        elif ch in (curses.KEY_HOME, "g", curses.KEY_PPAGE):
            self.sel = 0
        elif ch in (curses.KEY_END, "G", curses.KEY_NPAGE):
            self.sel = len(rows) - 1
        elif isinstance(r, Action):
            if ch in ("\n", "\r", " ", curses.KEY_ENTER):
                r.do()
        elif ch in (curses.KEY_RIGHT, curses.KEY_LEFT, " ", "\n", "\r", curses.KEY_ENTER):
            values = [v for v, _ in r.options]
            at = values.index(r.now) if r.now in values else -1
            self.choose(r, values[(at + (-1 if ch == curses.KEY_LEFT else 1)) % len(values)])

    @staticmethod
    def choose(r: Choice, value) -> None:
        if value != r.now:
            r.pick(value)

    # ---------- the choices ----------
    def _theme(self, value: str) -> None:
        self.store.set_setting("terminal_theme", None if value == "auto" else value)
        self.apply()

    def _colours(self, value: str) -> None:
        self.store.set_setting("colours", None if value == "terminal" else value)
        self.apply()

    def _mouse(self, on: bool) -> None:
        self.store.set_setting("mouse", None if on else False)
        self.apply()
        if not on:
            self.app.msg = "The mouse is the terminal's now: come back here with , to turn it on again"

    def _reminders(self, on: bool) -> None:
        if self.app.reminders() is None:
            self.app.msg = "Reminders need systemd: see Reminders in the README for another way"
            return
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            ok = install_timer() if on else remove_timer()
        if ok:
            self.store.record("settings", "reminders", "reminders_on" if on else "reminders_off")
        if self.app.reminders(fresh=True) == on:
            self.app.msg = "Reminders are on" if on else "Reminders are off"
        else:
            self.app.msg = said.getvalue().strip().splitlines()[0]
            self.app.msg_bad = True

    def apply(self) -> None:
        """Puts the settings that need it into effect: after a change here, or loading a copy."""
        Colors.choose(self.store.settings)
        Colors.init()
        Mouse.start() if self.store.settings.get("mouse") is not False else Mouse.stop()
        Pictures.covered()
        self.app.scr.clearok(True)

    # ---------- reporting ----------
    def report(self) -> None:
        H, W = self.app.scr.getmaxyx()
        _url, opened, crash = report(self.store.path.parent, terminal_details(self.store.settings, (W, H)))
        if opened:
            self.app.msg = ("Opened a GitHub issue with the last crash in it" if crash else "Opened a GitHub issue") + \
                ": read it, then send it"
        else:
            self.app.msg = "Couldn't open a browser here: run `lockin report` for the link"
            self.app.msg_bad = True

    # ---------- copies ----------
    def save(self) -> None:
        asked: list[Path] = []  # the copy it said is there already: saving again replaces it

        def save(v):
            path = typed_path(v["path"])
            try:
                return {"path": save_copy(self.store, path, replace=path in asked)}
            except Exists as e:
                asked.append(path)
                raise Again(f"{e}: save again to replace it") from e
        res = Form("Save a copy", [Field("path", "File", "text", short(new_name(Path.home())),
                                         help="Enter save · Esc cancel. A folder works too")]).run(self.app.scr, save, lambda v: typed_path(v["path"]))
        if res:
            self.app.msg = f"Saved to {short(res['path'])}"

    def load(self) -> None:
        found = latest()
        res = Form("Load a copy", [Field("path", "File", "text", short(found) if found else "", hint="~/Downloads/lockin-….db",
                                         help="The file you saved. You'll see what's in it first")],
                   action="Next").run(self.app.scr, lambda v: {"copy": read_copy(self.store, typed_path(v["path"]))})
        if not res:
            return
        copy, now = res["copy"], here(self.store)
        never = "never used"
        self.app.draw()  # (the first form was larger or smaller)
        sure = Form("Replace everything here?", [], [
            ("Here now", now.what), ("Last used", now.last or never),
            ("The copy", copy.what), ("Last used", copy.last or never)],
            action="Load", help="What's here now is kept, so you can go back").run(self.app.scr, lambda v: {"yes": True})
        if not sure:
            self.app.msg = "Nothing was changed"
            return
        kept = load_copy(self.store, copy.path)
        self.app.loaded()
        self.apply()
        self.app.msg = f"Loaded {copy.what}" + (f". What was here: {kept.name}" if kept else "")


def terminal_details(settings: dict, size: tuple[int, int] | None = None) -> dict:
    """What a report says about the terminal and the settings that change how the board looks."""
    cols, lines = size or shutil.get_terminal_size((0, 0))
    term = ", ".join(v for v in (os.environ.get("TERM_PROGRAM"), os.environ.get("TERM")) if v)
    return {
        "Desktop": os.environ.get("XDG_CURRENT_DESKTOP", ""),
        "Terminal": term,
        "Window": f"{cols} × {lines}" if cols else "",
        "Colours": settings.get("colours") or "terminal",
        "Theme": settings.get("terminal_theme") or "auto",
        "Mouse": "off" if settings.get("mouse") is False else "on",
    }
