"""LockIN's terminal screens, the board: Today, Routines, History and Upcoming, and the keys they take. (Goals,
Insights and Settings have files of their own.)"""
from __future__ import annotations

import curses
import os
import subprocess
import sys
import time
from datetime import date, timedelta

from lockin_core import (DayEntry, DayRecord, History, LongOverdue, Routine, Store, Task, all_done_text,
                         can_move_to_today, days_late, long_overdue)
from lockin_dates import day_name, upcoming_heading
from lockin_db import Damaged, NewerVersion, StorageError
from lockin_forms import (Colors, DoneBack, Mouse, Sheet, cp, edit_date, fit, put, routine_form, show_cursor, strike,
                          task_form, validate_routine, validate_task, vlen)
from lockin_goals import done_text
from lockin_goals_tab import GoalsTab
from lockin_insights import Health, keep_for_now
from lockin_insights_tab import InsightsTab
from lockin_pictures import Pictures, ask, light_background
from lockin_settings import SettingsView
from lockin_timer import reminders_running

PRI_SHORT = {1: "!!!", 2: "!! ", 3: "!  "}
PRI_COLOR = {1: Colors.HIGH, 2: Colors.MED, 3: Colors.LOW}


def wrap(i: int, n: int) -> int:
    """Row `i` of a list of `n`, going round at the ends: ↑ on the first row is the last, ↓ on the last the first."""
    return i % n if n else 0


class Arrows:
    """Tells scrolling from pressing ↑ ↓, so that a list goes round for a key press but stops at its ends for the
    wheel or trackpad. Where the terminal doesn't tell LockIN about the mouse (see Mouse), such as in tmux without
    "mouse on" or after `lockin mouse off`, it sends scrolling as ↑ ↓ presses too. What differs is the timing: scrolling comes as a rapid run, a press comes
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
    TABS = ["Today", "Routines", "Goals", "Insights"]
    GOALS, INSIGHTS = 2, 3
    TAB_KEYS = {"1": 0, "t": 0, "2": 1, "3": 2, "4": 3, "i": 3}  # straight to a tab
    TAB_STEPS = {"\t": 1, curses.KEY_BTAB: -1}  # next/previous, going round (←→ are Insights' days)
    MSG_SECONDS = 5  # how long a message covers the key hints in the footer
    IDLE_MS = 30_000  # wake up this often to catch midnight / external edits

    def __init__(self, scr, store: Store):
        self.scr, self.store = scr, store
        self.arrows = Arrows(scr)
        self.tab = 0
        self.sel = [0, 0, 0, 0]
        self.insights = InsightsTab(store)
        self.goals = GoalsTab(self)
        self.settings = SettingsView(self)
        self.gear = gear_icon()
        self.names: dict[str, str] = {}  # goal step id -> its goal's name, as of the last draw
        self.msg = ""
        self.confirm: tuple[str, callable] | None = None
        self.history = History(store)
        self.view = "today"          # on the Today tab: "today", "history" (h), "upcoming" (l) or "settings" (,), in the list area
        self.streak_shown = False    # the top bar has the streak (it's left out when there's no room)
        self.back_tab = 0            # the tab History/Upcoming was opened from: closing it goes back there
        self.hist_sel = 0            # History: selected task
        self.hist_scroll = 0         # History: first visible line
        self.up_sel = 0              # Upcoming: selected task
        self.up_scroll = 0           # Upcoming: first visible line
        self.tops = {}               # Today's two lists and Routines: the first row shown in each
        self.boxed = None            # the id of the row whose box was clicked last
        self.shown = None            # the id of the task or routine selected on screen
        self.day = date.today()
        self._reminders: bool | None = None
        self._reminders_checked = 0.0

    def reminders(self, fresh: bool = False) -> bool | None:
        """Whether they're on (None: can't tell), as of the last 30 seconds."""
        now = time.monotonic()
        if fresh or not self._reminders_checked or now - self._reminders_checked >= 30:
            self._reminders = reminders_running()
            self._reminders_checked = now
        return self._reminders

    def reminders_off_warning(self) -> bool:
        """Reminders are switched off but something is set to remind: worth telling the user."""
        if self.reminders() is not False:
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
        if self.tab == 0:  # today's, the line for the long overdue ones (and those, if unfolded), then the finished
            todo, late, done = self.store.board()
            return todo + ([late] + (late.tasks if late.shown else []) if late else []) + done
        if self.tab in (self.GOALS, self.INSIGHTS):
            return []  # they keep their own
        return self.store.sorted_routines()

    # ---- drawing ----
    def draw(self) -> None:
        s = self.scr
        s.erase()
        Mouse.clear()
        Pictures.start()
        H, W = s.getmaxyx()
        today = date.today()
        put(s, 0, 0, " " * W, cp(Colors.BAR))
        put(s, 0, 1, "LockIN", cp(Colors.BRAND) | curses.A_BOLD)
        done, planned = self.store.progress(today)
        prog, streak = f"{done}/{planned} done", self.store.streak(today)
        # "2/11 done · 6-day streak" on the right. When narrow the date is shortened first, then the streak goes.
        full, short, tail = today.strftime("· %A %d %B"), today.strftime("· %a %d %b"), f" · {streak}-day streak"
        gear = self.gear if len(self.gear) == 1 or W >= 64 else "⚙"
        for day, end in ((full, tail), (short, tail), (full, ""), (short, ""), ("", "")):
            at = W - 4 - len(gear) - len(prog + end)
            if 8 + len(day) + 2 <= at:
                break
        settings = self.view == "settings"
        if at < 8:  # hardly any room: the count matters more
            at += 3
        else:
            put(s, 0, W - 2 - len(gear), gear, cp(Colors.ACCENT_BAR if settings else Colors.BAR) | (curses.A_BOLD if settings else 0))
            Mouse.on(0, W - 4 - len(gear), len(gear) + 4, self.to_settings)
        at, self.streak_shown = max(0, at), bool(end)
        put(s, 0, 8, day, cp(Colors.BAR))
        put(s, 0, at, prog, cp(Colors.OK_BAR) if planned and done == planned else cp(Colors.BAR))
        if end:
            put(s, 0, at + len(prog), " · ", cp(Colors.BAR))
            put(s, 0, at + len(prog) + 3, end[3:], cp(Colors.ACCENT_BAR if streak else Colors.BAR))  # no streak: grey
        x = 1
        for i, name in enumerate(self.TABS):
            label = f" {name} "
            # History and Upcoming belong to neither tab: no tab is highlighted while one is open
            current = i == self.tab and self.view == "today"
            put(s, 2, x, label, (curses.A_REVERSE | curses.A_BOLD | cp(Colors.ACCENT)) if current else cp(Colors.DIM))
            Mouse.key(2, x, label, str(i + 1))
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
        elif settings:
            info = fitting("Settings")
            put(s, 2, W - len(info) - 2, info, cp(Colors.ACCENT) | curses.A_BOLD)
        elif self.tab == self.GOALS:
            info = fitting(self.goals.info())
            put(s, 2, W - len(info) - 2, info, cp(Colors.DIM))
        elif self.tab == self.INSIGHTS:
            info = fitting("The past year", "Year")
            put(s, 2, W - len(info) - 2, info, cp(Colors.DIM))
        else:
            name = "Priority" if self.sort == "priority" else "Time"
            info = fitting(f"Sort: {name}", name)
            put(s, 2, W - len(info) - 2, info, cp(Colors.DIM))
            Mouse.key(2, W - len(info) - 2, info, "s")
        put(s, 3, 1, "─" * (W - 2), cp(Colors.DIM))
        items = self.items()
        self.names = self.store.goal_names()
        top, bottom = 4, H - 2
        sel = self.sel[self.tab] = max(0, min(self.sel[self.tab], len(items) - 1))
        self.shown = items[sel].id if items else None  # (the next key is for this one, even after midnight)
        if self.tab == 0 and self.view == "history":
            self.draw_history(top, bottom, W, today)
        elif self.tab == 0 and self.view == "upcoming":
            self.draw_upcoming(top, bottom, W, today)
        elif settings:
            self.settings.draw(s, top, bottom, W)
        elif self.tab == 0:
            self.draw_today(items, sel, top, bottom, W, today)
        elif self.tab == self.GOALS:
            self.goals.draw(s, top, bottom, W, today)
        elif self.tab == self.INSIGHTS:
            self.insights.draw(s, top, bottom, W, today)
        else:
            self.draw_list(items, sel, top, bottom, W, self.draw_routine,
                           "No routines yet. Press  a  to add one (e.g. daily LeetCode at 7:00).", name="routines")
        put(s, H - 2, 1, "─" * (W - 2), cp(Colors.DIM))
        if self.reminders_off_warning():
            text = " Reminders are off · turn them on in Settings (,) "
            put(s, H - 2, 3, text, cp(Colors.MED) | curses.A_BOLD)
            Mouse.on(H - 2, 3, vlen(text), self.to_settings)
        if self.confirm:
            ask = fit(self.confirm[0], max(1, W - 10))  # (the y/n always shows)
            put(s, H - 1, 1, ask + "  (y/n)", cp(Colors.HIGH) | curses.A_BOLD)
            Mouse.clear()  # only the question can be clicked: y is yes, and anywhere else no
            Mouse.on(0, 0, W, lambda dx, double: "n", H)
            Mouse.key(H - 1, 1 + vlen(ask) + 2, "(y", "y")
        elif self.msg:
            before, undo, after = self.msg.partition("(u to undo)")
            if undo and vlen(self.msg) > W - 2:  # a long name gives way to the undo
                before = fit(before.rstrip(), max(1, W - 5 - len(undo))) + "  "
            put(s, H - 1, 1, before + undo + after, cp(Colors.HIGH) | curses.A_BOLD if self.msg_bad else cp(Colors.OK))
            Mouse.on(H - 1, 0, W, lambda dx, double: setattr(self, "msg", ""))  # a click brings the hints back
            if undo:
                Mouse.key(H - 1, 1 + vlen(before), undo, "u")
        else:
            hints = self.settings.hints(W - 2) if settings else \
                self.goals.hints(W - 2) if self.tab == self.GOALS else \
                self.insights.hints(W - 2, today) if self.tab == self.INSIGHTS else \
                self.key_hints(W - 2, items[sel] if items else None)
            put(s, H - 1, 1, hints, cp(Colors.DIM))
            Mouse.hints(H - 1, 1, hints)
        s.noutrefresh()
        Pictures.show(curses.doupdate)

    # Footer hints, most useful first: the ones at the end of `drop` go first when the terminal is narrow.
    HINTS = {
        "today": ["a add", "␣ done", "Bksp done earlier", "e edit", "d delete", "u/r undo/redo", "s sort", "h history",
                  "l upcoming", "Tab routines", "? keys", "q quit"],
        "overdue": ["␣ show/hide", "m move all to today", "a add", "u/r undo/redo", "s sort", "h history", "l upcoming",
                    "? keys", "q quit"],
        "routines": ["a add", "e edit", "␣ on/off", "d delete", "u/r undo/redo", "s sort", "h history", "l upcoming",
                     "Tab goals", "? keys", "q quit"],
        "history": ["↑↓ scroll", "␣ reopen · mark done", "u/r undo/redo", "h/Esc back", "? keys", "q quit"],
        "upcoming": ["↑↓ move", "a add", "e edit", "d delete", "u/r undo/redo", "l/Esc back", "? keys", "q quit"],
    }
    DROP = ["↑↓ move", "↑↓ scroll", "e edit", "s sort", "Tab routines", "Tab goals", "Bksp done earlier", "u/r undo/redo",
            "l upcoming", "h history", "a add", "d delete"]

    def key_hints(self, width: int, cur=None) -> str:
        on_today = self.tab == 0 and self.view == "today"
        hints = list(self.HINTS["overdue" if on_today and isinstance(cur, LongOverdue) else
                                self.view if self.tab == 0 else "routines"])
        if on_today and isinstance(cur, Task) and can_move_to_today(cur, date.today()):
            hints.insert(2, "m move to today")
        for h in self.DROP:
            if len("  ".join(hints)) <= width:
                break
            if h in hints:
                hints.remove(h)
        return "  ".join(hints)

    # ---- the mouse ----
    @staticmethod
    def to_settings(dx, double):
        return None if double else ","  # (a double-click would open it and close it again)

    def clicked(self, select, id_, enter="\n", box=False):
        """What a click on a row does: `select` it, and a double-click opens it. On its box: a tick."""
        def act(dx, double):
            if box and double and id_ != self.boxed:
                return None  # (the list moved up after the first click: this would tick the next task)
            self.msg, self.boxed = "", id_ if box else None
            select()
            return " " if box else enter if double else None
        return act

    def click_row(self, y: int, W: int, select, id_, box: tuple[int, int], enter="\n") -> None:
        Mouse.on(y, 0, W, self.clicked(select, id_, enter))
        Mouse.on(y, *box, self.clicked(select, id_, box=True))

    def mouse(self) -> bool:
        turn, key = Mouse.read()
        if turn and not self.confirm:
            self.wheel(turn)
        return True if key is None else self.handle(key)

    def wheel(self, turn: int) -> None:
        """Scrolls by moving the selection, stopping at the ends."""
        def by(i, n):
            return max(0, min(i + 3 * turn, n - 1))
        if self.tab == 0 and self.view == "history":
            self.hist_sel = by(self.hist_sel, len(self.history_tasks()))
        elif self.tab == 0 and self.view == "upcoming":
            self.up_sel = by(self.up_sel, len(self.upcoming_tasks()))
        elif self.tab == 0 and self.view == "settings":
            self.settings.wheel(turn)
        elif self.tab == self.GOALS:
            self.goals.wheel(turn)
        elif self.tab == self.INSIGHTS:
            self.insights.wheel(turn, date.today())
        else:
            self.sel[self.tab] = by(self.sel[self.tab], len(self.items()))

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
            self.history_lines(today), "hist_sel", self.hist_scroll, top, bottom, W, self.draw_done_task,
            "Nothing here yet: finished tasks will show up by day.")

    def draw_days(self, lines, which, scroll, top, bottom, W, draw_row, empty) -> tuple[int, int]:
        """A list of ("summary", text), ("gap",), ("day", name, right-hand text) and ("task", item) lines,
        scrolled so the selected task stays on screen (self's `which` has its number, counting tasks only).
        Returns (selected, scroll) clamped."""
        sel = getattr(self, which)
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
                self.click_row(y, W, lambda n=tasks.index(scroll + i): setattr(self, which, n),
                               scroll + i, (3, 5),
                               " " if which == "hist_sel" else "\n")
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
            self.upcoming_lines(today), "up_sel", self.up_scroll, top, bottom, W, self.draw_later_task,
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
        self.put_title(y, 12, x_routine - 1, fit(t.title, max(4, x_routine - 1 - 12)), sel_pair, t.goal_id, quiet, x_routine)
        if t.time:
            put(self.scr, y, x_time, t.time, quiet)
        if t.remind and t.time and not t.done:
            put(self.scr, y, x_remind, "◷", quiet)
        if t.routine_id:
            put(self.scr, y, x_routine, "⟳", quiet)

    def put_title(self, y, x, end, title, attr, goal_id, quiet, x_mark) -> None:
        """A task's title. A goal's step has the goal's name after it, "◎ Learn Rust", when that fits before column
        `end`, or else just the ◎ in the column for marks."""
        put(self.scr, y, x, title, attr)
        if goal_id:
            name = self.names.get(goal_id, "")
            x += vlen(title) + 2  # (a struck title takes no more columns)
            if name and end - x >= 8:
                put(self.scr, y, x, fit(f"◎ {name}", end - x), quiet)
            else:
                put(self.scr, y, x_mark, "◎", quiet)

    def open_view(self, view: str) -> None:
        if self.view == "today":  # (switching between History and Upcoming keeps where you came from)
            self.back_tab = self.tab
        self.tab = 0
        self.view = view
        if view == "history":
            self.hist_sel, self.hist_scroll = 0, 0
        elif view == "upcoming":
            self.up_sel, self.up_scroll = 0, 0
        else:
            self.settings.sel = self.settings.top = 0

    def loaded(self) -> None:
        """Another board has taken this one's place (a copy was loaded)."""
        self.day = date.today()
        self.history.clear()
        self.sel, self.tops, self.shown, self.boxed = [0, 0, 0, 0], {}, None, None
        self.goals, self.insights = GoalsTab(self), InsightsTab(self.store)

    def close_view(self) -> None:
        """Leave History, Upcoming or Settings for the tab it was opened from."""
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
            self.delete(cur)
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
        self.put_title(y, 12, 12 + title_w, title, sel_pair if done else quiet, e.goal_id, quiet, x_routine)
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

    def draw_list(self, items, sel, top, bottom, W, draw_row, empty="", offset=0, name="open") -> None:
        """Rows top..bottom-1, scrolled so the selection (global index sel; this list starts at
        global index `offset`) stays visible, and otherwise as it was (`name` tells the lists apart)."""
        rows = bottom - top
        if rows <= 0:
            return
        if not items:
            if empty:
                put(self.scr, top + min(1, rows - 1), max(1, (W - vlen(empty)) // 2), empty, cp(Colors.DIM))
            return
        local = sel - offset
        start = self.tops.get(name, 0)
        if 0 <= local < len(items):
            start = max(local - rows + 1, min(start, local))
        start = self.tops[name] = max(0, min(start, len(items) - rows))
        for i, it in enumerate(items[start:start + rows]):
            y = top + i
            selected = start + i == local
            if selected:
                put(self.scr, y, 0, " " * W, cp(Colors.SEL))
            draw_row(y, it, selected, W)

            def select(n=offset + start + i):
                self.sel[self.tab] = n
            if isinstance(it, LongOverdue):  # the whole line opens and closes it
                Mouse.on(y, 0, W, self.clicked(select, it.id, box=True))
            else:
                self.click_row(y, W, select, it.id, (1, 5) if self.tab == 0 else (1, 3))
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
        row = lambda y, t, selected, W: (self.draw_overdue if isinstance(t, LongOverdue) else self.draw_task)(
            y, t, selected, W, today)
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
                       "Finished tasks land here." if not done else "", offset=len(open_), name="done")

    def draw_overdue(self, y, late: LongOverdue, selected: bool, W, today) -> None:
        """The line the long overdue tasks fold into."""
        attr = cp(Colors.SEL) if selected else cp(Colors.HIGH)
        put(self.scr, y, 2, f"{'▾' if late.shown else '▸'} Long overdue ({len(late.tasks)})", attr)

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
        quiet = sel_pair if selected else cp(Colors.DIM)
        if t.done:
            self.put_title(y, 10, 10 + title_w, strike(title), sel_pair | curses.A_DIM if selected else quiet, t.goal_id, quiet,
                           x_routine)
        else:
            self.put_title(y, 10, 10 + title_w, title, sel_pair, t.goal_id, quiet, x_routine)
        if t.time:
            put(self.scr, y, x_time, t.time, quiet)
        if t.remind and t.time and not t.done:
            put(self.scr, y, x_remind, "◷", quiet)
        if t.routine_id:
            put(self.scr, y, x_routine, "⟳", quiet)
        if overdue:  # (under Long overdue, how long)
            text = f"{days_late(t, today)}d late" if long_overdue(t, today) else "overdue"
            put(self.scr, y, x_overdue, text, sel_pair if selected else cp(Colors.HIGH))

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
        if self.tab == self.GOALS:
            self.goals.key("a")
        elif self.tab != 1:  # (from Insights too, as in the Windows app: a task)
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
        if isinstance(item, Task):  # (from Today, Upcoming, or a stuck task on Insights)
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

    def new_day(self, ch) -> bool:
        """Midnight passed while the board waited for this key, so the list on screen has changed (yesterday's
        finished tasks are gone, carried ones moved). Move to the new day first, and let the key act on the task
        that was selected. True to go ahead; False if it's gone, or on History and Upcoming, whose lines all move."""
        self.check_day()
        if ch in ("q", "Q"):
            return True
        if ch == curses.KEY_MOUSE:  # (what was clicked may have moved)
            Mouse.skip()
            self.msg = "It's a new day, so the board has changed: click that again"
            return False
        if self.tab in (self.GOALS, self.INSIGHTS) and self.view == "today":
            return True  # (they see to it that the key is for the item that was picked)
        if self.view == "settings":
            return True
        late = self.store.board()[1]
        if self.tab == 0 and self.view == "today" and late and self.shown in {t.id for t in late.tasks}:
            self.store.set_setting("show_long_overdue", True)  # it's long overdue now: don't fold it away under the key
        ids = [it.id for it in self.items()]
        if not (self.tab == 0 and self.view != "today") and self.shown in ids:
            self.sel[self.tab] = ids.index(self.shown)
            return True
        self.msg = "It's a new day, so the board has changed: press that key again"
        return False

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
        if self.tab == self.GOALS and any(kind == "goals" or (a or b).get("goal_id") for kind, _, a, b in change.items):
            back = [id_ for kind, id_, a, b in change.items if kind == "goals" and (a if redo else b) is None]
            if back:  # goals or steps that weren't there before: show the first
                self.goals.show(back[0])
            return
        if self.tab == self.INSIGHTS and self.view == "today":
            return  # what was undone shows in its list (stuck tasks), or on Today and Routines for a look
        if self.view == "settings":
            self.view, self.back_tab = "today", 0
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
        if ch == curses.KEY_MOUSE:
            return self.mouse()
        items = self.items()
        self.sel[self.tab] = max(0, min(self.sel[self.tab], len(items) - 1))  # (in case the list got shorter)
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
            if ch == "," and self.view != "settings":
                self.open_view("settings")
                return True
            {"history": self.history_key, "upcoming": self.upcoming_key, "settings": self.settings.key}[self.view](ch)
            return True
        picked = None
        if self.tab == self.INSIGHTS and self.view == "today":
            if not self.insights.settle(date.today()):
                self.msg = "The list has changed: press that key again"
                return True
            picked = self.insights.selected(date.today())
        if isinstance(picked, Health) and ch in self.HEALTH_KEYS:
            self.health_key(ch, picked.routine)
        elif picked is not None and not isinstance(picked, Health) and ch in self.STUCK_KEYS:
            self.stuck_key(ch, picked.task)  # (before the tab keys: t is tomorrow here, not Today)
        elif ch in self.TAB_KEYS or ch in self.TAB_STEPS:
            # From History/Upcoming, Tab and ←→ switch from the tab it was opened from (Esc goes back to that one)
            here = self.back_tab if self.view != "today" else self.tab
            self.tab = self.TAB_KEYS[ch] if ch in self.TAB_KEYS else wrap(here + self.TAB_STEPS[ch], len(self.TABS))
            self.view, self.back_tab = "today", 0
            if self.tab == self.INSIGHTS:
                self.insights.opened(date.today())
        elif ch in ("h", "l", ","):  # from every tab: History, Upcoming and Settings show on the Today tab
            self.open_view({"h": "history", "l": "upcoming", ",": "settings"}[ch])
        elif ch in ("u", "r"):
            self.undo_redo(redo=ch == "r")
        elif self.tab == self.GOALS:
            self.goals.key(ch)
        elif self.tab == self.INSIGHTS and self.insights.key_press(ch, date.today()):
            pass
        elif self.tab == self.INSIGHTS and ch in self.STUCK_KEYS + ("s", "p") + DoneBack.BACK:
            self.msg = ("That key is for stuck tasks" if picked is not None else
                        "Move down to the list to pick something" if self.insights.items(date.today()) else
                        "Insights only shows how it went: add and change tasks on Today and Routines")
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
        elif ch == "s":
            (self.store.set_routine_sort if self.tab == 1 else self.store.set_sort)(
                "time" if self.sort == "priority" else "priority")
            self.msg = f"Sorted by {self.sort}"
        elif cur is None:
            pass
        elif isinstance(cur, LongOverdue):
            if ch in (" ", "x", "\n", "\r", curses.KEY_ENTER):
                self.store.set_setting("show_long_overdue", not cur.shown)
            elif ch == "m":
                self.to_today(cur.tasks)
        elif ch == "m" and self.tab == 0:
            if can_move_to_today(cur, date.today()):
                self.to_today([cur])
            else:
                self.msg = "That one isn't overdue" if cur.done or cur.date >= date.today().isoformat() else \
                    "A goal's step keeps its day, so the goal can catch up"
        elif ch in (" ", "x", "\n", "\r", curses.KEY_ENTER):
            if self.tab == 0:
                if ch in ("\n", "\r", curses.KEY_ENTER):
                    self.edit(cur)
                else:
                    just_ticked = not cur.done  # toggle() changes cur in place, so read it first
                    self.do(f"{'tick' if just_ticked else 'untick'} “{cur.title}”",
                            lambda: self.store.toggle(cur.id))
                    if just_ticked:
                        n_open = sum(not it.done for it in self.items())
                        if n_open:  # stay in the open list rather than jumping into Done
                            self.sel[0] = min(self.sel[0], n_open - 1)
                        todo, late, _ = self.store.board()
                        self.msg = f"{len(todo)} left" if todo else all_done_text(late)
                        step = next((g for g in self.store.goals if g.id == cur.goal_id), None)
                        if step:
                            self.msg = done_text(self.store, step)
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
                self.delete(cur)
            else:
                self.confirm = (f"Delete routine “{cur.title}” (and its unfinished task today)?",
                                lambda: self.delete_routine(cur))
        elif ch in DoneBack.BACK and self.tab == 0:
            self.done_back(cur)
        elif ch in ("p",) and self.tab == 0:  # cycle priority quickly
            self.do(f"priority of “{cur.title}”",
                    lambda: self.store.update_task(cur.id, priority=cur.priority % 3 + 1))
        return True

    STUCK_KEYS = (" ", "x", "t", "e", "\n", "\r", curses.KEY_ENTER, "d", curses.KEY_DC, "w")

    def stuck_key(self, ch, t: Task) -> None:
        """A stuck task picked on Insights: done, tomorrow, edit, drop, or keep it (off the list for a week)."""
        if ch in (" ", "x"):
            self.do(f"tick “{t.title}”", lambda: self.store.toggle(t.id))
            self.msg = f"Done: “{t.title}”  (u to undo)"
        elif ch == "t":
            tomorrow = (date.today() + timedelta(days=1)).isoformat()
            self.do(f"move “{t.title}” to tomorrow", lambda: self.store.update_task(t.id, date=tomorrow))
            self.msg = f"“{t.title}” is on tomorrow  (u to undo)"
        elif ch in ("e", "\n", "\r", curses.KEY_ENTER):
            self.edit(t)
        elif ch in ("d", curses.KEY_DC):
            self.do(f"delete “{t.title}”", lambda: self.store.delete_task(t.id))
            self.msg = f"Dropped “{t.title}”  (u to undo)"
        elif ch == "w":
            back = []
            self.do(f"keep “{t.title}”", lambda: back.append(keep_for_now(self.store, t.id)))
            self.msg = f"Kept “{t.title}”: off this list until {day_name(back[0])}  (u to undo)"

    HEALTH_KEYS = (" ", "x", "e", "\n", "\r", curses.KEY_ENTER, "d", curses.KEY_DC)

    def health_key(self, ch, r: Routine) -> None:
        """A routine picked on Insights: pause, edit or delete it, as on Routines."""
        if ch in (" ", "x"):
            self.do(f"pause “{r.title}”", lambda: self.store.update_routine(r.id, active=False))
            self.msg = f"{r.title}: paused, resume it on Routines  (u to undo)"
        elif ch in ("d", curses.KEY_DC):
            self.confirm = (f"Delete routine “{r.title}” (and its unfinished task today)?",
                            lambda: self.delete_routine(r))
        else:
            self.edit(r)

    def to_today(self, tasks: list[Task]) -> None:
        """Overdue tasks that are for today after all."""
        what = f"“{tasks[0].title}”" if len(tasks) == 1 else f"{len(tasks)} overdue tasks"
        ids = [t.id for t in tasks]
        self.do(f"move {what} to today", lambda: self.store.move_to_today(ids))
        self.msg = f"Moved {what} to today  (u to undo)"

    def delete(self, t: Task) -> None:
        """From Today or Upcoming. A goal's step only goes for the day: the goal still has it."""
        step = not t.done and any(g.id == t.goal_id for g in self.store.goals)
        self.do(f"delete “{t.title}”", lambda: self.store.delete_task(t.id))
        self.msg = f"“{t.title}” is off Today until tomorrow: delete it in Goals to drop it  (u to undo)" if step else \
            f"Deleted “{t.title}”  (u to undo)"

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
        show_cursor(0)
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
            Pictures.on = Pictures.can  # (a pop-up may have done without)
            try:
                self.draw()
            except StorageError as e:  # even the board can't be read
                self.trouble(e)
                put(self.scr, self.scr.getmaxyx()[0] - 1, 1, self.msg, cp(Colors.HIGH) | curses.A_BOLD)
                Pictures.start()
                Pictures.show(self.scr.refresh)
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
                Pictures.resized(self.scr)
                continue
            try:
                if date.today() != self.day and not self.new_day(ch):
                    continue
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


def can_draw(term: str, here: bool = False) -> bool:
    """Whether this system knows the terminal type well enough to draw the board (it can move the cursor).
    Python sets up a terminal type only once, so after the first try (`here`), the others are tried elsewhere."""
    if here:
        try:
            curses.setupterm(term, sys.stdout.fileno())
        except curses.error:
            return False
        return bool(curses.tigetstr("cup"))
    code = "import curses, sys; curses.setupterm(sys.argv[1], 1); sys.exit(0 if curses.tigetstr('cup') else 1)"
    return subprocess.run([sys.executable, "-c", code, term], stderr=subprocess.DEVNULL, check=False).returncode == 0


def pick_terminal() -> str:
    """The board can't start if the system doesn't know the terminal type (common over SSH from newer terminals
    such as kitty or Ghostty), or if it's one that can't move the cursor (dumb). Nearly every terminal today
    understands xterm's codes, so use those instead. Returns what to tell the user, if anything."""
    term = os.environ.get("TERM", "")
    if can_draw(term, here=True):
        return ""
    for other in ("xterm-256color", "xterm", "vt100"):
        if can_draw(other):
            os.environ["TERM"] = other
            return f"Terminal type “{term or 'not set'}” can't show the board, so LockIN treats your terminal as {other}"
    return ""


def gear_icon(env=None) -> str:
    """What opens Settings, at the top right: a Nerd Font's gear if there's one here. The ordinary ⚙ is hardly more
    than a dot in most fonts, so without one it's the word."""
    env = os.environ if env is None else env
    if env.get("TERM") == "linux" or env.get("SSH_CONNECTION"):
        return "Settings"  # (the console can't show it; over ssh the fonts are the other computer's)
    try:
        fonts = subprocess.run(["fc-list", ":charset=f013", "family"], capture_output=True, text=True, errors="replace",
                               timeout=1, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return "Settings"
    return "\uf013" if "Nerd Font" in fonts else "Settings"


def run_tui(store: Store) -> None:
    os.environ.setdefault("ESCDELAY", "25")
    note = pick_terminal()  # (before curses starts)
    store.log.notice = store.log.notice or note

    def main(scr):
        reply = ask()  # (once: its background colour, and whether it shows pictures)
        Colors.seen_light = light_background(reply)
        Colors.choose(store.settings)
        Colors.init()
        scr.keypad(True)
        if store.settings.get("mouse") is not False:
            Mouse.start()
        app = App(scr, store)
        Pictures.begin(app.draw, reply)
        try:
            app.run()
        finally:
            Pictures.end()

    store.source = "tui"
    store.record("app", "tui", "opened")
    try:
        curses.wrapper(main)
    finally:
        store.record("app", "tui", "closed")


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
