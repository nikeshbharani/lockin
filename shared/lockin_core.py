"""LockIN core: tasks and routines, saving, routine scheduling, sorting and undo. Goals are in lockin_goals.py.

Shared by the Linux terminal app and the Windows desktop app. Dates are in lockin_dates.py.
Everything is saved in one SQLite database, lockin.db (see lockin_db.py).
Pure standard library.
"""
from __future__ import annotations

import os
import sqlite3
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from lockin_dates import DATE_ORDERS, DAY_NAMES, date_order, fmt_day, parse_past_date, today_str
from lockin_db import DB_NAME, KEEP_DONE_DAYS, HistoryLog
from lockin_goals import Goal, GoalEdits
from lockin_values import (PRIORITIES, _hhmm, _iso_date, _named, _new_id, _priority, _stamp, _storable,
                           clean_title, snap)

REPEATS = ["daily", "weekdays", "weekends", "days", "once"]
REPEAT_LABELS = {
    "daily": "Every day",
    "weekdays": "Weekdays (Mon-Fri)",
    "weekends": "Weekends (Sat-Sun)",
    "days": "Chosen days",
    "once": "One date",
}
SORT_MODES = ["priority", "time"]


def reminder_text(task: "Task") -> tuple[str, str]:
    """Title and body of a reminder notification: the task name, then '07:00 · High priority · Routine'."""
    parts = [task.time] if task.time else []
    parts.append(f"{PRIORITIES[task.priority]} priority")
    if task.routine_id or task.goal_id:
        parts.append("Routine" if task.routine_id else "Goal")
    return task.title, " · ".join(parts)


@dataclass
class Task:
    title: str
    date: str = field(default_factory=today_str)
    priority: int = 2
    time: str | None = None
    remind: bool = False
    done: bool = False
    routine_id: str | None = None
    notes: str = ""
    id: str = field(default_factory=_new_id)
    created: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    reminded: bool = False
    done_on: str | None = None  # date the task was ticked; None while open (and for tasks saved before this field)
    goal_id: str | None = None  # the goal step it is

    @classmethod
    def from_dict(cls, d: dict) -> "Task":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        known["date"] = _iso_date(known.get("date"), today_str())
        known["priority"] = _priority(known.get("priority", 2))
        known["time"] = _hhmm(known.get("time"))
        known["remind"] = bool(known.get("remind")) and bool(known["time"])
        known["done"] = bool(known.get("done"))
        known["done_on"] = _iso_date(known.get("done_on"), None) if known["done"] else None
        known["title"] = clean_title(str(known.get("title") or "")) or "Untitled"
        known["notes"] = str(known.get("notes") or "")
        known["reminded"] = bool(known.get("reminded"))
        if "created" in known:
            known["created"] = _stamp(known["created"]) or datetime.now().isoformat(timespec="seconds")
        return cls(**known)


@dataclass
class Routine:
    title: str
    repeat: str = "daily"          # daily | weekdays | weekends | days | once
    days: list[int] = field(default_factory=list)   # 0=Mon..6=Sun, used when repeat == "days"
    date: str | None = None        # used when repeat == "once"
    priority: int = 2
    time: str | None = None
    remind: bool = True
    active: bool = True
    notes: str = ""
    id: str = field(default_factory=_new_id)
    last_spawned: str | None = None  # date this routine last put a task on the board
    created: str | None = None       # when the routine was made; None for routines saved before this field existed

    @classmethod
    def from_dict(cls, d: dict) -> "Routine":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        known["repeat"] = known.get("repeat") if known.get("repeat") in REPEATS else "daily"
        known["days"] = sorted({x for x in known.get("days") or [] if isinstance(x, int) and 0 <= x <= 6})
        known["date"] = _iso_date(known.get("date"), None)
        if known["repeat"] == "once" and not known["date"]:
            known["repeat"] = "daily"
        known["priority"] = _priority(known.get("priority", 2))
        known["time"] = _hhmm(known.get("time"))
        known["remind"] = bool(known.get("remind", True))
        known["active"] = bool(known.get("active", True))
        known["title"] = clean_title(str(known.get("title") or "")) or "Untitled"
        known["notes"] = str(known.get("notes") or "")
        known["last_spawned"] = _iso_date(known.get("last_spawned"), None)
        known["created"] = _stamp(known.get("created"))
        return cls(**known)

    def occurs_on(self, d: date) -> bool:
        if not self.active:
            return False
        wd = d.weekday()
        if self.repeat == "daily":
            return True
        if self.repeat == "weekdays":
            return wd < 5
        if self.repeat == "weekends":
            return wd >= 5
        if self.repeat == "days":
            return wd in self.days
        if self.repeat == "once":
            return self.date == d.isoformat()
        return False

    def passed(self, today: date | None = None) -> bool:
        """A one-date routine whose day is over (refresh_day pauses it; resuming needs a new date)."""
        return self.repeat == "once" and bool(self.date) and self.date < (today or date.today()).isoformat()

    def describe(self) -> str:
        if self.repeat == "days":
            when = ", ".join(DAY_NAMES[i] for i in sorted(self.days)) or "No days chosen"
        elif self.repeat == "once":
            when = f"On {self.date}"
        else:
            when = REPEAT_LABELS[self.repeat]
        if self.time:
            when += f" at {self.time}"
        if self.remind and self.time:
            when += " (reminder)"
        return when

    def next_occurrence(self, after: date) -> date | None:
        for i in range(0, 8):
            d = after + timedelta(days=i)
            if self.occurs_on(d):
                return d
        if self.repeat == "once" and self.date:
            dd = date.fromisoformat(self.date)
            return dd if dd >= after and self.active else None
        return None


@dataclass
class DayEntry:
    """One task's line in History: what became of it that day."""
    title: str
    priority: int
    time: str | None
    outcome: str              # done | missed (a routine task left undone) | carried (a one-off moved on undone)
    task_id: str | None       # None: a routine day LockIN wasn't running for, so no task was ever made
    routine: bool = False
    overdue_days: int = 0
    routine_id: str | None = None
    goal_id: str | None = None  # the goal step it was

    @classmethod
    def of_task(cls, t: Task, outcome: str) -> "DayEntry":
        return cls(t.title, t.priority, t.time, outcome, t.id, bool(t.routine_id), routine_id=t.routine_id,
                   goal_id=t.goal_id)

    @classmethod
    def of_row(cls, r: dict) -> "DayEntry":
        return cls(clean_title(str(r["title"])) or "Untitled", r["priority"] if r["priority"] in PRIORITIES else 2, r["time"], r["outcome"],
                   r["task_id"], r["kind"] == "routine" or bool(r["routine_id"]), r["overdue_days"] or 0, r["routine_id"], r["goal_id"])

    def order(self):
        return ({"done": 0, "missed": 1, "carried": 2}.get(self.outcome, 3), self.priority, self.time or "99", self.title)


@dataclass
class DayRecord:
    """One day in History."""
    day: date
    entries: list[DayEntry]
    done: int
    total: int | None         # None: only finished tasks are known (before the history log began)
    estimated: bool = False   # some of it was worked out afterwards (LockIN wasn't running that day)
    today: bool = False       # still going: total is "so far"


def moment(wall: datetime) -> datetime:
    """A local clock time as a real moment. In the hour skipped when clocks go forward, 02:30 is taken as the moment
    it would have been (03:30), not an hour early: Python 3.10 picks the earlier one, newer versions the later. In
    the hour that repeats when clocks go back, it's the first time round, in every version."""
    first = wall.astimezone()
    if first.astimezone().replace(tzinfo=None) == wall:
        return first
    return max(first, wall.replace(fold=1).astimezone())


def sort_tasks(tasks: list[Task], mode: str = "priority") -> list[Task]:
    """Unfinished first. 'priority': High->Low, then time, then created.
    'time': timed tasks earliest first, untimed after, then priority."""
    def key(t: Task):
        timed = 0 if t.time else 1
        if mode == "time":
            return (t.done, timed, t.time or "", t.priority, t.created)
        return (t.done, t.priority, timed, t.time or "", t.created)
    return sorted(tasks, key=key)


LONG_OVERDUE_DAYS = 7


def days_late(t: Task, today: date) -> int:
    return max(0, (today - date.fromisoformat(t.date)).days)


def can_move_to_today(t: Task, today: date) -> bool:
    """An overdue task. A goal's step can't be moved: the goal counts from its day to catch up."""
    return not t.done and not t.goal_id and t.date < today.isoformat()


def long_overdue(t: Task, today: date) -> bool:
    """Overdue for so long that Today keeps it apart, under Long overdue. A goal's step never is: it's what the
    goal is waiting for, one at a time."""
    return can_move_to_today(t, today) and days_late(t, today) >= LONG_OVERDUE_DAYS


@dataclass
class LongOverdue:
    """The line on Today that the long overdue tasks fold into."""
    tasks: list[Task]
    shown: bool = False        # unfolded: the tasks are listed under it
    id: str = "long_overdue"
    title: str = "Long overdue"
    done: bool = False


def all_done_text(late: LongOverdue | None) -> str:
    """Said when the last of today's tasks is ticked."""
    return f"Today's are done · {len(late.tasks)} long overdue" if late else "All done for today. Locked in. ✓"


def sort_routines(routines: list[Routine], mode: str = "time") -> list[Routine]:
    """'time': earliest first, untimed after, then priority. 'priority': High->Low, then time. Paused ones keep
    their place among the rest, so pausing or resuming never moves anything."""
    def key(r: Routine):
        timed = (0 if r.time else 1, r.time or "")
        return ((r.priority, *timed) if mode == "priority" else (*timed, r.priority)) + (r.title.lower(), r.id)
    return sorted(routines, key=key)


def default_data_dir() -> Path:
    env = os.environ.get("LOCKIN_HOME")
    if env:
        return Path(env)
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA", Path.home())) / "LockIN"
    xdg = os.environ.get("XDG_DATA_HOME")
    return (Path(xdg) if xdg else Path.home() / ".local" / "share") / "lockin"


class Store(GoalEdits):
    """The board in memory, kept in lockin.db, and the routine rules.

    Every change goes through editing(): nobody else can save meanwhile, it starts from the latest saved
    state, and it's saved whole or (StorageError) not at all, leaving the board as it was."""

    def __init__(self, path: Path | None = None, source: str = "app"):
        self.path = Path(path) if path else default_data_dir() / DB_NAME
        self.tasks: list[Task] = []
        self.routines: list[Routine] = []
        self.goals: list[Goal] = []  # goals and their steps
        self._past_steps: dict[str, dict] = {}  # finished goal tasks that have left the board: {id: goal_id, date, done_on}
        self.settings: dict = {"sort": "priority"}
        # what made the changes (tui, cli, desktop, timer; "system" for LockIN's own, "undo" for undo/redo), the
        # state as last read or saved, and tasks leaving the board for a reason other than being deleted
        self.log = HistoryLog(self.path)
        self.source = source
        self._stamp = None
        self._baseline = self._state()
        self._dropped: dict[str, str] = {}
        self._depth = 0
        self._day: date | None = None  # what editing() takes as today
        self.load()

    def _state(self) -> dict:
        for x in (*self.tasks, *self.routines, *self.goals):
            x.title, x.notes = _storable(x.title), _storable(x.notes)
        return {"tasks": {t.id: snap(t) for t in self.tasks},
                "routines": {r.id: snap(r) for r in self.routines},
                "goals": {g.id: snap(g) for g in self.goals},
                "settings": dict(self.settings)}

    def record(self, entity: str, entity_id: str, action: str, changes: dict | None = None) -> None:
        """Note an event that isn't a change to the board (app opened, reminders off)."""
        self.log.record(entity, entity_id, action, self.source, changes)

    # ---------- persistence ----------
    def load(self) -> None:
        with self.log.guard("open your tasks"):
            self._stamp, board = self.log.board()
        self.tasks = [Task.from_dict(t) for t in board["tasks"]]
        self.routines = [Routine.from_dict(r) for r in board["routines"]]
        self.goals = [Goal.from_dict(g) for g in board["goals"]]
        self._past_steps = board["past_steps"]
        self.settings = {"sort": "priority", **board["settings"]}
        self._baseline = self._state()  # changes from here on are this process's own

    def reload_if_changed(self) -> bool:
        """Pick up edits made by another LockIN process (e.g. terminal + notifier)."""
        with self.log.guard("open your tasks"):
            if self.log.stamp() == self._stamp:
                return False
        self.load()
        return True

    @contextmanager
    def editing(self, source: str | None = None, reload: bool = True, day: date | None = None):
        """Change tasks, routines or settings inside this and they're saved at the end, together.
        Inside another editing() it's part of that one; `source` then applies to this part only."""
        was = self.source
        if self._depth:
            self._flush()
            self.source = source or was
            try:
                yield
                self._flush()
            finally:
                self.source = was
            return
        saved, past = self._baseline, dict(self._past_steps)
        self._day = day or date.today()
        try:
            with self.log.guard("save"):
                self.log.daily_backup()
                with self.log.transaction():
                    self._depth = 1
                    if reload:
                        self.reload_if_changed()
                        saved, past = self._baseline, dict(self._past_steps)
                    self.log.start(self._day)
                    self.source = source or was
                    yield
                    self._flush()
        except BaseException:  # nothing was saved: the board goes back to what is
            self.tasks = [Task(**t) for t in saved["tasks"].values()]
            self.routines = [Routine(**{**r, "days": list(r["days"])}) for r in saved["routines"].values()]
            self.goals = [Goal(**{**g, "days": list(g["days"])}) for g in saved["goals"].values()]
            self._past_steps = past
            self.settings = dict(saved["settings"])
            self._baseline, self._dropped = saved, {}
            raise
        finally:
            self._depth, self.source = 0, was

    def _flush(self) -> None:
        self._write(self.source)
        if self._follow_goals(self._day):  # a step was finished or reopened, or goals changed: Today follows
            self._write("system")

    def _write(self, source: str) -> None:
        state = self._state()
        if state != self._baseline:
            for tid, t in self._baseline["tasks"].items():  # finished steps' tasks count on after they leave
                if t["goal_id"] and tid not in state["tasks"]:
                    self._past_steps.pop(tid, None)
                    if t["done"]:
                        self._past_steps[tid] = {k: t[k] for k in ("goal_id", "date", "done_on")}
            self.log.record_changes(self._baseline, state, source, self._dropped)
        self._baseline, self._dropped = state, {}

    def save(self) -> None:
        """Save changes made directly to tasks, routines or settings."""
        with self.editing(reload=False):
            pass

    # ---------- daily board ----------
    def refresh_day(self, today: date | None = None) -> bool:
        """Put today's routine tasks on the board and tidy old ones. Safe to call often.

        - Each active routine that occurs today adds exactly one task (tracked by last_spawned,
          so deleting it from today's board doesn't make it come back).
        - Unfinished routine tasks from earlier days are dropped (today's copy replaces them).
        - Unfinished one-off tasks from earlier days carry over (shown as overdue).
        - Each goal's next step comes when it's its day (see lockin_goals.py).
        - Finished tasks older than 30 days are cleaned up.
        """
        today = today or date.today()
        if not self._depth:
            self.reload_if_changed()  # pick up edits from other LockIN processes first
        with self.log.guard("open your tasks"):
            if not self._day_needs_work(today):
                return False  # the usual case: the database isn't locked for nothing
        with self.editing("system", day=today):  # LockIN's own changes, not the user's
            changed = self._start_day(today)
        if not self._depth:
            try:
                self.log.yearly_backup(today)  # after closing, so the copy has the year's last day
            except Exception as e:  # noqa: BLE001 - not a reason to stop
                self.log.report(e)
        return changed

    def _day_needs_work(self, today: date) -> bool:
        ts, db = today.isoformat(), self.log.connect()
        return (self.log.meta(db, "board_day") != ts or self.log.meta(db, "year") != str(today.year)
                or any(self._to_spawn(r, today) or self._is_over(r, ts) for r in self.routines)
                or any(self._leaves(t, today) for t in self.tasks) or self._goals_need_work(today))

    def _to_spawn(self, r: Routine, today: date) -> bool:
        # (the last check matters when the date goes back, e.g. flying west: last_spawned has moved on,
        # but that day's task may already be on the board)
        ts = today.isoformat()
        return r.last_spawned != ts and r.occurs_on(today) and \
            not any(t.routine_id == r.id and t.date == ts for t in self.tasks)

    @staticmethod
    def _is_over(r: Routine, ts: str) -> bool:
        """A one-date routine whose date has passed, not yet switched off."""
        return bool(r.repeat == "once" and r.date and r.date < ts and r.active)

    @staticmethod
    def _leaves(t: Task, today: date) -> str | None:
        """Why the task doesn't belong on the board any more, if it doesn't."""
        if t.routine_id and t.date < today.isoformat() and not t.done:
            return "replaced"
        if t.done and (t.done_on or t.date) < (today - timedelta(days=KEEP_DONE_DAYS)).isoformat():
            return "cleanup"  # this long after it was ticked; still in the database
        return None

    def _close_days(self, today: date) -> set[str]:
        """log.close_days(), except that a day that can't be recorded never holds the board back: without its
        record, the board still moves on."""
        with self.log.transaction() as tx:
            tx.execute("SAVEPOINT closing")
            try:
                return self.log.close_days(self._baseline, today)
            except (sqlite3.IntegrityError, ValueError, TypeError, KeyError) as e:
                tx.execute("ROLLBACK TO closing")
                self.log.set_meta(tx, "board_day", today.isoformat())
                self.log.report(e)
                return set()
            finally:
                if tx.in_transaction:  # (a full disk has ended it already)
                    tx.execute("RELEASE closing")

    @staticmethod
    def _step_task(step: Goal, goal: Goal, due: date, today: date) -> Task:
        """The task a goal's step puts on Today. Like a routine's, it counts as added at the start of the day."""
        created = max(f"{today.isoformat()}T00:00:00", goal.created)
        return Task(title=step.title, date=due.isoformat(), priority=step.priority, time=step.time,
                    remind=step.remind and bool(step.time), notes=step.notes, goal_id=step.id, created=created)

    def _start_day(self, today: date) -> bool:
        ts = today.isoformat()
        changed = False
        missed = self._close_days(today)  # record the day that's ending before its board is cleared
        for r in self.routines:
            if self._to_spawn(r, today):
                # A routine's task counts as added at the start of its day (00:00), except on the
                # day the routine itself was created, when it was really added at that moment.
                created = r.created if r.created and r.created[:10] == ts else f"{ts}T00:00:00"
                self.tasks.append(Task(title=r.title, date=ts, priority=r.priority, time=r.time,
                                       remind=r.remind and bool(r.time), routine_id=r.id,
                                       notes=r.notes, created=created))
                r.last_spawned = ts
                changed = True
            if self._is_over(r, ts):
                r.active = False
                changed = True
        keep = []
        for t in self.tasks:
            why = self._leaves(t, today)
            if why:
                self._dropped[t.id] = "missed" if t.id in missed else why
                changed = True
            else:
                keep.append(t)
        self.tasks = keep
        return changed

    def today_tasks(self, today: date | None = None, mode: str | None = None) -> list[Task]:
        ts = (today or date.today()).isoformat()
        # today's tasks, anything still open from earlier days, and anything ticked today (so a task that
        # carried over and was finished today moves to Done instead of vanishing). Long overdue ones come last.
        items = [t for t in self.tasks
                 if t.date == ts or (t.date < ts and not t.done) or (t.done and t.done_on == ts)]
        items = sort_tasks(items, mode or self.settings.get("sort", "priority"))
        day = today or date.today()
        return sorted(items, key=lambda t: 2 if t.done else 1 if long_overdue(t, day) else 0)

    def board(self, today: date | None = None) -> tuple[list[Task], LongOverdue | None, list[Task]]:
        """Today in its three parts: what's to do, the long overdue tasks (None if there are none), what's done."""
        today = today or date.today()
        tasks = self.today_tasks(today)
        late = [t for t in tasks if long_overdue(t, today)]
        return ([t for t in tasks if not t.done and not long_overdue(t, today)],
                LongOverdue(late, bool(self.settings.get("show_long_overdue"))) if late else None,
                [t for t in tasks if t.done])

    def progress(self, today: date | None = None) -> tuple[int, int]:
        """(done, planned) today. Long overdue tasks aren't planned for today, until one is moved to it or ticked."""
        todo, _, done = self.board(today)
        return len(done), len(todo) + len(done)

    HISTORY_DAYS = 30

    def done_day(self, t: Task) -> date | None:
        try:
            return date.fromisoformat(t.done_on or t.date)  # tasks ticked before done_on existed: their date
        except ValueError:
            return None

    def history(self, today: date | None = None, days: int = HISTORY_DAYS) -> list["DayRecord"]:
        """The last `days` days (today included), newest first: what was done each day and, from the day
        LockIN started recording days, what wasn't (missed routine tasks, tasks carried over).

        Past days come from the record; today, still going, from the board."""
        today = today or date.today()
        start = today - timedelta(days=days - 1)
        out: list[DayRecord] = []
        board = self.today_tasks(today)
        done_today = [t for t in board if t.done and self.done_day(t) == today]
        if board:
            out.append(DayRecord(today, [DayEntry.of_task(t, "done") for t in done_today],
                                 done=len(done_today), total=len(board), today=True))
        with self.log.guard("read your history"):
            out += self._logged_days(start, today - timedelta(days=1))
        out.sort(key=lambda r: r.day, reverse=True)
        return out

    def _logged_days(self, start: date, end: date) -> list["DayRecord"]:
        if end < start:
            return []
        since = self.log.recording_since() or "9999-12-31"
        by_day: dict[str, list[dict]] = {}
        for row in self.log.day_rows(start.isoformat(), end.isoformat()):
            if row["outcome"] != "paused":  # a paused routine wasn't due, so it's not part of the day
                by_day.setdefault(row["day"], []).append(row)
        records = []
        for d, rows in by_day.items():
            entries = sorted((DayEntry.of_row(r) for r in rows), key=DayEntry.order)
            done = sum(e.outcome == "done" for e in entries)
            # before recording began only finished tasks are known, so there's no "of y"
            total = len(entries) if d >= since else None
            records.append(DayRecord(date.fromisoformat(d), entries, done=done, total=total,
                                     estimated=any(r["estimated"] for r in rows)))
        return records

    def streak(self, today: date | None = None, moved: tuple[str, date] | None = None) -> int:
        """Days in a row with at least one task finished, up to today. Today not counting yet doesn't break it.
        `moved`: as it would be with that task finished on that day."""
        today = today or date.today()
        skip, extra = (moved[0], {moved[1]}) if moved else (None, set())
        days = {self.done_day(t) for t in self.tasks if t.done and t.id != skip} | extra
        with self.log.guard("read your history"):
            days |= {date.fromisoformat(d) for d in self.log.done_days(skip) if _iso_date(d, None)}
        d = today if today in days else today - timedelta(days=1)
        n = 0
        while d in days:
            n += 1
            d -= timedelta(days=1)
        return n

    # ---------- finished on an earlier day ----------
    @staticmethod
    def first_done_day(t: Task) -> date:
        """The earliest day the task can have been finished: when it was added (or, if earlier, its own day)."""
        return date.fromisoformat(min(t.created[:10], t.date))

    def check_done_on(self, t: Task, text: str, today: date | None = None) -> date:
        """Read the day typed for "done back then" and check the task can have been finished on it."""
        today = today or date.today()
        day, first = date.fromisoformat(parse_past_date(text, today, self.date_order)), self.first_done_day(t)
        if day > today:
            raise ValueError(f"{fmt_day(day.isoformat())} hasn't come yet")
        if day < first:
            raise ValueError(f"Added on {fmt_day(first.isoformat())}: it can't be done before that")
        return day

    def done_on_effect(self, t: Task, day: date, today: date | None = None) -> tuple[tuple, tuple, tuple]:
        """What finishing `t` on `day` would change: ((done, total) that day before, after, (streak before, after)).
        total is None for a day before LockIN recorded whole days."""
        today = today or date.today()
        rec = next((r for r in self.history(today, max(1, (today - day).days + 1)) if r.day == day), None)
        mine = next((e for e in rec.entries if e.task_id == t.id), None) if rec else None
        done, total = (rec.done, rec.total) if rec else (0, 0)
        counted = mine is not None or (day == today and any(x.id == t.id for x in self.today_tasks(today)))
        after = (done + (mine is None or mine.outcome != "done"), total if total is None or counted else total + 1)
        return (done, total), after, (self.streak(today), self.streak(today, moved=(t.id, day)))

    def mark_done_on(self, task_id: str, day: date) -> None:
        """The task was finished on `day`, an earlier one: History and the streak follow."""
        with self.editing():
            for t in self.tasks:
                if t.id == task_id:
                    self._finish_on(t, day)

    @staticmethod
    def _finish_on(t: Task, day: date) -> None:
        t.done, t.done_on = True, day.isoformat()
        t.date = min(t.date, t.done_on)  # finished before its day: it doesn't come up any more

    def entry_task(self, e: DayEntry, day: date) -> Task | None:
        """The task behind a "missed" or "carried" line of History. A missed one has left the board, and on a
        day LockIN didn't run there never was one: then it's made. None if it was deleted since."""
        t = next((t for t in self.tasks if t.id == e.task_id), None)
        if t or (e.task_id is None and not e.routine_id):
            return t
        if e.task_id is None:
            return Task(title=e.title, date=day.isoformat(), priority=e.priority, time=e.time,
                        routine_id=e.routine_id, created=f"{day.isoformat()}T00:00:00")
        with self.log.guard("read your history"):
            saved = self.log.task(e.task_id)
        return Task.from_dict(saved) if saved else None

    def mark_entry_done(self, e: DayEntry, day: date) -> None:
        """A "missed" or "carried" line of History was really done that day."""
        with self.editing():
            t = self.entry_task(e, day)
            if t is None:
                return
            if not any(x.id == t.id for x in self.tasks):
                self.tasks.append(t)
            self._finish_on(t, day)

    def upcoming_tasks(self, today: date | None = None) -> list[Task]:
        """Tasks scheduled for a later day, soonest first (then by time, then priority). They join Today on
        their day. (A future-dated task already ticked today, after the clock went back, shows on Today.)"""
        ts = (today or date.today()).isoformat()
        return sorted([t for t in self.tasks if t.date > ts and not (t.done and t.done_on == ts)],
                      key=lambda t: (t.date, t.time or "99", t.priority))

    def upcoming(self, today: date | None = None) -> list[tuple[str, list[Task]]]:
        """upcoming_tasks grouped by day: [(iso date, tasks), ...], soonest first."""
        days: dict[str, list[Task]] = {}
        for t in self.upcoming_tasks(today):
            days.setdefault(t.date, []).append(t)
        return list(days.items())

    def goal_names(self) -> dict[str, str]:
        """{step id: its goal's title}, deleted ones too: a task or a line of History may still be of one."""
        with self.log.guard("read your goals"):
            rows = self.log.goal_rows()
        names = {}
        for gid in rows:
            top, seen = gid, set()
            while rows[top][1] in rows and top not in seen:
                seen.add(top)
                top = rows[top][1]
            names[gid] = clean_title(str(rows[top][0] or "")) or "Untitled"
        return names

    # ---------- edits ----------
    def add_task(self, title: str, **kw) -> Task:
        title = _named(title, "task")
        with self.editing():
            t = Task(title=title, **kw)
            self.tasks.append(t)
        return t

    def toggle(self, task_id: str) -> None:
        with self.editing():
            for t in self.tasks:
                if t.id == task_id:
                    t.done = not t.done
                    t.done_on = date.today().isoformat() if t.done else None

    def update_task(self, task_id: str, **kw) -> None:
        if "title" in kw:
            kw["title"] = _named(kw["title"], "task")
        with self.editing():
            for t in self.tasks:
                if t.id == task_id:
                    was_done = t.done
                    for k, v in kw.items():
                        setattr(t, k, v)
                    if "done" in kw and t.done != was_done and "done_on" not in kw:
                        t.done_on = date.today().isoformat() if t.done else None
                    if "time" in kw or "date" in kw:
                        t.reminded = False
                    if t.goal_id:
                        self._edit_goal_task(t, kw)

    def move_to_today(self, task_ids: list[str]) -> None:
        """Overdue tasks that are for today now."""
        with self.editing():
            for task_id in task_ids:
                self.update_task(task_id, date=today_str())

    def delete_task(self, task_id: str) -> None:
        with self.editing():
            for t in self.tasks:
                if t.id == task_id and t.goal_id:
                    self._goal_task_deleted(t)
            self.tasks = [t for t in self.tasks if t.id != task_id]

    def add_routine(self, title: str, **kw) -> Routine:
        kw.setdefault("created", datetime.now().isoformat(timespec="seconds"))
        title = _named(title, "routine")
        with self.editing():
            r = Routine(title=title, **kw)
            self.routines.append(r)
            self.refresh_day()
        return r

    def update_routine(self, routine_id: str, **kw) -> None:
        if "title" in kw:
            kw["title"] = _named(kw["title"], "routine")
        with self.editing():
            for r in self.routines:
                if r.id == routine_id:
                    for k, v in kw.items():
                        setattr(r, k, v)
                    # keep today's copy in step with the routine
                    for t in self.tasks:
                        if t.routine_id == r.id and t.date == today_str() and not t.done:
                            t.title, t.priority, t.time, t.notes = r.title, r.priority, r.time, r.notes
                            t.remind = r.remind and bool(r.time)
                            t.reminded = False
                    if not r.occurs_on(date.today()):
                        gone = {t.id for t in self.tasks if t.routine_id == r.id and t.date == today_str() and not t.done}
                        reason = "routine paused" if kw.get("active") is False else "routine changed"
                        self._dropped.update(dict.fromkeys(gone, reason))  # recorded with the deletion
                        self.tasks = [t for t in self.tasks if t.id not in gone]
                        if r.last_spawned == today_str():
                            r.last_spawned = None
            self.refresh_day()

    def delete_routine(self, routine_id: str, remove_today: bool = True) -> None:
        with self.editing():
            self.routines = [r for r in self.routines if r.id != routine_id]
            if remove_today:
                gone = {t.id for t in self.tasks if t.routine_id == routine_id and not t.done}
                self._dropped.update(dict.fromkeys(gone, "routine deleted"))  # recorded with the deletion
                self.tasks = [t for t in self.tasks if t.id not in gone]

    def set_setting(self, key: str, value) -> None:
        """None goes back to the default."""
        with self.editing():
            if value is None:
                self.settings.pop(key, None)
            else:
                self.settings[key] = value

    @property
    def date_order(self) -> str:
        """How typed dates are read: the "date_order" setting (dmy, mdy, ymd), or by default ("auto") the
        computer's region. See detect_date_order."""
        return date_order(self.settings.get("date_order"))

    def set_date_order(self, order: str) -> None:
        if order not in DATE_ORDERS + ("auto",):
            raise ValueError(f"Date order must be auto, dmy, mdy or ymd, not '{order}'")
        self.set_setting("date_order", None if order == "auto" else order)

    @property
    def routine_sort(self) -> str:
        """How Routines is sorted, apart from Today's own "sort" setting: "time" (the default) or "priority"."""
        return "priority" if self.settings.get("routine_sort") == "priority" else "time"

    def sorted_routines(self) -> list[Routine]:
        return sort_routines(self.routines, self.routine_sort)

    def set_routine_sort(self, mode: str) -> None:
        self.set_setting("routine_sort", mode)

    def set_sort(self, mode: str) -> None:
        self.set_setting("sort", mode)

    REMIND_WINDOW = timedelta(minutes=2)

    def due_reminders(self, now: datetime | None = None) -> list[Task]:
        """Tasks whose reminder time is now: within the last REMIND_WINDOW (so a check that runs a
        minute late still catches it). Older, unsent reminders are skipped rather than sent late.

        Compared as real moments (with the UTC offset), not wall-clock times: on the night clocks go
        forward, 02:30 never shows on the clock, but its moment does (as 03:30), so the reminder still comes."""
        now = (now or datetime.now()).astimezone()
        due = []
        for t in self.tasks:
            if not (t.remind and t.time) or t.done or t.reminded:
                continue
            try:
                at = moment(datetime.strptime(f"{t.date} {t.time}", "%Y-%m-%d %H:%M"))
            except (ValueError, OverflowError, OSError):
                continue
            if now - self.REMIND_WINDOW <= at <= now:
                due.append(t)
        return due

    def mark_reminded(self, tasks: list[Task]) -> None:
        ids = {t.id for t in tasks}
        with self.editing():
            for t in self.tasks:
                if t.id in ids:
                    t.reminded = True


@dataclass
class Change:
    """One thing the user did: every task/routine it touched, as it was before and after.
    `before` None = it was created, `after` None = it was deleted."""
    label: str                                       # e.g. "delete “DSA problem”"
    items: list[tuple[str, str, dict | None, dict | None]]  # (list name, id, before, after)


class History:
    """Undo/redo for the last few changes made through do(). Kept in memory only.

    Only the items (and for edits, only the fields) a change touched are put back, so changes made
    meanwhile by another LockIN process survive an undo."""

    LIMIT = 5
    KINDS = {"tasks": Task, "routines": Routine, "goals": Goal}
    SETTINGS = ("kept",)  # settings that undo puts back too (the others are choices, not changes to undo)

    def __init__(self, store: Store):
        self.store = store
        self.undos: list[Change] = []
        self.redos: list[Change] = []

    def clear(self) -> None:
        self.undos.clear()
        self.redos.clear()

    def _snapshot(self) -> dict:
        out = {(kind, x.id): snap(x) for kind in self.KINDS for x in getattr(self.store, kind)}
        out.update({("settings", key): {"value": self.store.settings.get(key)} for key in self.SETTINGS})
        return out

    def do(self, label: str, action) -> None:
        """Run action() (which edits the store) and remember what it changed."""
        self.store.refresh_day()  # so new-day and other processes' changes aren't counted as the user's
        with self.store.editing():
            before = self._snapshot()
            action()
            after = self._snapshot()
        items = []
        for kind, id_ in {**before, **after}:
            a, b = before.get((kind, id_)), after.get((kind, id_))
            # `reminded` is bookkeeping: saving a form without changing anything may still reset it
            if a and b and all(a[k] == b[k] for k in a if k != "reminded"):
                continue
            items.append((kind, id_, a, b))
        if items:
            self.undos = (self.undos + [Change(label, items)])[-self.LIMIT:]
            self.redos.clear()

    def undo(self) -> tuple[Change, bool] | None:
        """Reverse the last change. Returns it and whether anything could be put back, or None."""
        if not self.undos:
            return None
        change = self.undos[-1]
        ok = self._apply([(kind, id_, b, a) for kind, id_, a, b in change.items])
        self.undos.pop()  # (kept if saving failed)
        if ok:
            self.redos.append(change)
        return change, ok

    def redo(self) -> tuple[Change, bool] | None:
        if not self.redos:
            return None
        change = self.redos[-1]
        ok = self._apply(change.items)
        self.redos.pop()
        if ok:
            self.undos.append(change)
        return change, ok

    def _apply(self, items) -> bool:
        """Move each item from its first state to its second. False if none were there to change."""
        applied = False
        with self.store.editing("undo"):
            for kind, id_, old, new in items:
                if kind == "settings":
                    if new["value"] is None:
                        self.store.settings.pop(id_, None)
                    else:
                        self.store.settings[id_] = new["value"]
                    applied = True
                    continue
                things = getattr(self.store, kind)
                found = next((x for x in things if x.id == id_), None)
                if old is None and found is None:    # bring it back
                    things.append(self.KINDS[kind].from_dict(new))
                elif new is None and found:          # take it away
                    things.remove(found)
                    if kind == "tasks" and found.routine_id and found.done and found.date < today_str():
                        self.store._dropped[id_] = "missed"  # it was marked done from History: missed again
                elif old and new and found:          # put the changed fields back
                    fresh = self.KINDS[kind].from_dict(new)
                    for k in new:
                        if old[k] != new[k]:
                            setattr(found, k, getattr(fresh, k))
                    if kind == "tasks" and not found.done:
                        found.done_on = None  # (another process had unticked it since)
                else:                                # another process deleted or restored it meanwhile
                    continue
                applied = True
        return applied
