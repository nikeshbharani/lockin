"""LockIN history log: lockin_history.db, a SQLite record of everything that happens in LockIN.

data.json is the live state (today's board, routines, settings) and is rewritten on every change.
This database is the record of what happened: every change as an event, the latest version of every
task and routine ever made (deleted ones included), and what happened to each task on each board day.
It only grows, is kept indefinitely, and is what History and future insights read.

The schema, and what every table and column is for, is documented in docs/history-db.md.

Recording never gets in the way of the app: if the database can't be written, the error goes to
lockin_history_errors.log next to it and LockIN carries on.
Pure standard library (sqlite3).
"""
from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

DB_NAME = "lockin_history.db"
SCHEMA_VERSION = 1
# Days LockIN didn't run are estimated, but only this many back from today: a longer gap is more likely a
# wrong clock (a dead CMOS battery boots in 1970) than a laptop left off, and would mean thousands of rows.
MAX_ESTIMATED_DAYS = 92

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY,
    at        TEXT NOT NULL,
    day       TEXT NOT NULL,
    entity    TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    action    TEXT NOT NULL,
    changes   TEXT,
    source    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_day ON events(day);
CREATE INDEX IF NOT EXISTS events_entity ON events(entity_id);

CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    notes       TEXT,
    priority    INTEGER,
    date        TEXT,
    time        TEXT,
    remind      INTEGER,
    kind        TEXT NOT NULL,
    routine_id  TEXT,
    goal_id     TEXT,
    created_at  TEXT,
    created_via TEXT,
    done_at     TEXT,
    deleted_at  TEXT
);
CREATE INDEX IF NOT EXISTS tasks_routine ON tasks(routine_id);
CREATE INDEX IF NOT EXISTS tasks_goal ON tasks(goal_id);

CREATE TABLE IF NOT EXISTS routines (
    id         TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    notes      TEXT,
    repeat     TEXT NOT NULL,
    time       TEXT,
    priority   INTEGER,
    remind     INTEGER,
    goal_id    TEXT,
    active     INTEGER,
    created_at TEXT,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS goals (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    notes        TEXT,
    parent_id    TEXT,
    position     INTEGER,
    deadline     TEXT,
    created_at   TEXT,
    completed_at TEXT,
    deleted_at   TEXT
);
CREATE INDEX IF NOT EXISTS goals_parent ON goals(parent_id);

CREATE TABLE IF NOT EXISTS task_days (
    id           INTEGER PRIMARY KEY,
    day          TEXT NOT NULL,
    task_id      TEXT,
    routine_id   TEXT,
    outcome      TEXT NOT NULL,
    overdue_days INTEGER NOT NULL DEFAULT 0,
    estimated    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS task_days_day ON task_days(day);
CREATE INDEX IF NOT EXISTS task_days_routine ON task_days(routine_id);
-- one row per task per day; a day with no task (a routine missed or paused while LockIN wasn't running)
-- is one row per routine per day
CREATE UNIQUE INDEX IF NOT EXISTS task_days_task ON task_days(day, task_id) WHERE task_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS task_days_untasked ON task_days(day, routine_id) WHERE task_id IS NULL;
"""

TABLES = ["meta", "events", "tasks", "routines", "goals", "task_days"]

# data.json fields that are bookkeeping rather than something the user changed
TASK_QUIET = {"id", "created", "done", "done_on", "reminded"}
ROUTINE_QUIET = {"id", "created", "active", "last_spawned"}
SETTINGS_QUIET = {"widget_pos"}
# tasks leaving the board that aren't deletions: missed (recorded when the day closed), replaced by today's
# copy before recording began, tidied 30 days after being done (still in the record)
QUIET_DROPS = {"missed", "replaced", "cleanup"}
# the other reasons ("routine paused", "routine changed", "routine deleted") are recorded on the "deleted" event  # where the Windows widget was dragged to: not a choice worth recording


def now_iso() -> str:
    """Local time with its UTC offset, to the second: 2026-12-12T07:42:10+05:30."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def local_iso(naive: str | None) -> str | None:
    """A naive local timestamp from data.json, given its UTC offset."""
    if not naive:
        return None
    try:
        return datetime.fromisoformat(naive).astimezone().isoformat(timespec="seconds")
    except ValueError:
        return naive


def task_kind(t: dict) -> str:
    return "goal" if t.get("goal_id") else "routine" if t.get("routine_id") else "task"


def repeat_rule(r: dict) -> str:
    rule = {"repeat": r.get("repeat", "daily")}
    if rule["repeat"] == "days":
        rule["days"] = sorted(r.get("days") or [])
    if rule["repeat"] == "once":
        rule["date"] = r.get("date")
    return json.dumps(rule)


def scheduled_on(r: dict, d: date) -> bool:
    """Would this routine put a task on the board on day d (ignoring whether it's paused)?"""
    rep, wd = r.get("repeat", "daily"), d.weekday()
    return {"daily": True, "weekdays": wd < 5, "weekends": wd >= 5,
            "days": wd in (r.get("days") or []), "once": r.get("date") == d.isoformat()}.get(rep, False)


class HistoryLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.errors = self.path.with_name("lockin_history_errors.log")
        self._db: sqlite3.Connection | None = None

    # ---------- connection ----------
    def connect(self) -> sqlite3.Connection:
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                db = self._open()
            except sqlite3.DatabaseError as e:
                if type(e) is not sqlite3.DatabaseError:  # e.g. "database is locked": not damage
                    raise
                # not a database any more (damaged): keep it for rescue, start a fresh one, which
                # takes in data.json again. Same idea as data.json's .corrupt.json.
                aside = self.path.with_name(f"lockin_history.corrupt-{datetime.now():%Y%m%d-%H%M%S}.db")
                self.path.replace(aside)
                self.report(RuntimeError(f"{e}: moved it to {aside.name} and started a new one"))
                db = self._open()
            self._db = db
            self._ino = self._inode()
            if self.meta(db, "schema_version") is None:  # a new file
                with self.transaction() as tx:
                    if self.meta(tx, "schema_version") is None:
                        self.set_meta(tx, "schema_version", str(SCHEMA_VERSION))
                        self.set_meta(tx, "created_at", now_iso())
        return self._db

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)  # transactions are explicit
        db.row_factory = sqlite3.Row
        try:
            db.executescript(SCHEMA)
        except sqlite3.Error:
            db.close()
            raise
        return db

    def _inode(self):
        try:
            return self.path.stat().st_ino
        except OSError:
            return None

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    def __del__(self):
        try:
            self.close()
        except Exception:  # noqa: BLE001 - interpreter shutting down
            pass

    @contextmanager
    def transaction(self):
        """One write at a time across all LockIN processes (board, commands, reminder timer)."""
        if self._db is not None and self._inode() != self._ino:
            self.close()  # the file was deleted or replaced while open: writing on would go nowhere
        db = self._db if self._db is not None else self.connect()
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")

    def report(self, err: BaseException) -> None:
        """Recording failed: note it and carry on (losing a log line must never lose a task)."""
        try:
            with open(self.errors, "a", encoding="utf-8") as f:
                f.write(f"{now_iso()} {type(err).__name__}: {err}\n")
        except OSError:
            pass

    @staticmethod
    def meta(db, key: str) -> str | None:
        row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    @staticmethod
    def set_meta(db, key: str, value: str) -> None:
        db.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                   (key, value))

    def yearly_backup(self, today: date | None = None) -> Path | None:
        """On the first run of a new year, copy the database to lockin_history-<last year>.db: a snapshot
        of the record as the year ended. The live file keeps everything, so insights can span years.
        Called after close_days(), so the copy includes 31 December."""
        today = today or date.today()
        db = self.connect()
        if self.meta(db, "year") == str(today.year):
            return None
        with self.transaction() as tx:
            year = self.meta(tx, "year")
            if year == str(today.year):
                return None  # another LockIN process just did it
            self.set_meta(tx, "year", str(today.year))
        if not year or int(year) >= today.year:
            return None
        dest = self.path.with_name(f"lockin_history-{year}.db")
        if not dest.exists():
            out = sqlite3.connect(dest)
            with out:
                db.backup(out)
                self.set_meta(out, "year", year)  # the copy is of that year, as it ended
            out.close()
        return dest

    # ---------- writing ----------
    def event(self, db, entity: str, entity_id: str, action: str, source: str,
              changes: dict | None = None, day: str | None = None, at: str | None = None) -> None:
        db.execute("INSERT INTO events(at, day, entity, entity_id, action, changes, source) VALUES(?,?,?,?,?,?,?)",
                   (at or now_iso(), day or date.today().isoformat(), entity, entity_id, action,
                    json.dumps(changes, ensure_ascii=False) if changes else None, source))

    def record(self, entity: str, entity_id: str, action: str, source: str, changes: dict | None = None) -> None:
        """A single event that isn't a data.json change: the app opening, reminders switched off, ..."""
        try:
            with self.transaction() as tx:
                self.event(tx, entity, entity_id, action, source, changes)
        except Exception as e:  # noqa: BLE001 - recording must never break the app
            self.report(e)

    @staticmethod
    def put_task(db, t: dict, created_via: str | None = None) -> None:
        db.execute("""
            INSERT INTO tasks(id, title, notes, priority, date, time, remind, kind, routine_id, goal_id,
                              created_at, created_via)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET title = excluded.title, notes = excluded.notes,
                priority = excluded.priority, date = excluded.date, time = excluded.time,
                remind = excluded.remind, kind = excluded.kind, routine_id = excluded.routine_id,
                goal_id = excluded.goal_id""",
                   (t["id"], t["title"], t.get("notes") or "", t.get("priority"), t.get("date"), t.get("time"),
                    int(bool(t.get("remind"))), task_kind(t), t.get("routine_id"), t.get("goal_id"),
                    local_iso(t.get("created")) or now_iso(), created_via))

    @staticmethod
    def put_routine(db, r: dict) -> None:
        db.execute("""
            INSERT INTO routines(id, title, notes, repeat, time, priority, remind, goal_id, active, created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET title = excluded.title, notes = excluded.notes,
                repeat = excluded.repeat, time = excluded.time, priority = excluded.priority,
                remind = excluded.remind, goal_id = excluded.goal_id, active = excluded.active""",
                   (r["id"], r["title"], r.get("notes") or "", repeat_rule(r), r.get("time"), r.get("priority"),
                    int(bool(r.get("remind"))), r.get("goal_id"), int(bool(r.get("active", True))),
                    local_iso(r.get("created")) or now_iso()))

    def started(self) -> bool:
        if self._db is not None and self._inode() != self._ino:
            self.close()
        return self.meta(self.connect(), "board_day") is not None

    def start(self, state: dict, today: date) -> None:
        """First run: take in what data.json already holds, with the dates it has. Times it doesn't know
        stay unknown: a task ticked before recording began has only the day it was ticked as done_at."""
        with self.transaction() as tx:
            if self.meta(tx, "board_day") is not None:
                return  # another LockIN process got here first
            for r in state["routines"].values():
                self.put_routine(tx, r)
                self.event(tx, "routine", r["id"], "created", "import", changes=r,
                           at=local_iso(r.get("created")) or now_iso(),
                           day=(r.get("created") or today.isoformat())[:10])
            for t in state["tasks"].values():
                created = local_iso(t.get("created")) or now_iso()
                self.put_task(tx, t, created_via="import")
                self.event(tx, "task", t["id"], "created", "import", changes=t, at=created, day=created[:10])
                if t.get("done"):
                    done_day = t.get("done_on") or t.get("date")
                    tx.execute("UPDATE tasks SET done_at = ? WHERE id = ?", (done_day, t["id"]))
                    self.event(tx, "task", t["id"], "done", "import", at=done_day, day=done_day)
                    tx.execute("INSERT OR IGNORE INTO task_days(day, task_id, routine_id, outcome) VALUES(?,?,?,?)",
                               (done_day, t["id"], t.get("routine_id"), "done"))
            self.set_meta(tx, "recording_since", today.isoformat())
            self.set_meta(tx, "imported_from", f"data.json: {len(state['tasks'])} tasks, "
                                               f"{len(state['routines'])} routines")
            self.set_meta(tx, "board_day", today.isoformat())

    def record_changes(self, before: dict, after: dict, source: str, dropped: dict[str, str]) -> None:
        """Turn the difference between two data.json states into events and snapshot updates.

        `dropped` names tasks that left the board for a reason that isn't the user deleting them:
        "missed" (already recorded by close_days) or "cleanup" (done long ago; still in the record)."""
        with self.transaction() as tx:
            self._recover(tx, before, after)
            self._diff_tasks(tx, before["tasks"], after["tasks"], source, dropped)
            self._diff_routines(tx, before["routines"], after["routines"], source)
            for key in sorted(set(before["settings"]) | set(after["settings"])):
                old, new = before["settings"].get(key), after["settings"].get(key)
                if old != new and key not in SETTINGS_QUIET:
                    self.event(tx, "settings", key, "edited", source, changes={key: [old, new]})

    def _recover(self, tx, before: dict, after: dict) -> None:
        """Tasks and routines data.json has but the log doesn't: their creation was saved while the log
        couldn't be written (locked, full disk). Record them now so they aren't missing from insights;
        "recovered" in the event marks that `at` is when it was noticed (created_at keeps the real time)."""
        for kind, put in (("tasks", self.put_task), ("routines", self.put_routine)):
            known = {r[0] for r in tx.execute(f"SELECT id FROM {kind}")}
            for item_id, item in before[kind].items():
                if item_id not in known:
                    if kind == "tasks":
                        put(tx, item, created_via="routine" if item.get("routine_id") else None)
                    else:
                        put(tx, item)
                    self.event(tx, kind[:-1], item_id, "created", "system", changes={**item, "recovered": True})
                    if kind == "tasks" and item.get("done"):
                        tx.execute("UPDATE tasks SET done_at = ? WHERE id = ?",
                                   (item.get("done_on") or item.get("date"), item_id))

    def _diff_tasks(self, tx, before: dict, after: dict, source: str, dropped: dict[str, str]) -> None:
        for tid, t in after.items():
            old = before.get(tid)
            if old is None:
                known = tx.execute("SELECT deleted_at FROM tasks WHERE id = ?", (tid,)).fetchone()
                via = "routine" if t.get("routine_id") else "goal" if t.get("goal_id") else source
                self.put_task(tx, t, created_via=via)
                if known:  # back after being deleted (undo); a done task keeps the time it was done
                    self.event(tx, "task", tid, "restored", source)
                    tx.execute("UPDATE tasks SET deleted_at = NULL WHERE id = ?", (tid,))
                else:
                    self.event(tx, "task", tid, "created", source, changes=t)
                if not t.get("done"):
                    tx.execute("UPDATE tasks SET done_at = NULL WHERE id = ?", (tid,))
                elif not known:
                    tx.execute("UPDATE tasks SET done_at = ? WHERE id = ?", (now_iso(), tid))
                continue
            edits = {k: [old.get(k), t.get(k)] for k in t if k not in TASK_QUIET and old.get(k) != t.get(k)}
            if edits:
                self.event(tx, "task", tid, "edited", source, changes=edits)
            if bool(old.get("done")) != bool(t.get("done")):
                self.event(tx, "task", tid, "done" if t.get("done") else "undone", source)
                tx.execute("UPDATE tasks SET done_at = ? WHERE id = ?", (now_iso() if t.get("done") else None, tid))
            if t.get("reminded") and not old.get("reminded"):
                self.event(tx, "task", tid, "reminded", source)
            if edits or old != t:
                self.put_task(tx, t)
        for tid, old in before.items():
            if tid in after:
                continue
            reason = dropped.get(tid)
            if reason in QUIET_DROPS:  # missed (recorded when the day closed) or tidied: not a deletion
                continue
            self.event(tx, "task", tid, "deleted", source, changes={"reason": reason} if reason else None)
            tx.execute("UPDATE tasks SET deleted_at = ? WHERE id = ?", (now_iso(), tid))

    def _diff_routines(self, tx, before: dict, after: dict, source: str) -> None:
        for rid, r in after.items():
            old = before.get(rid)
            if old is None:
                known = tx.execute("SELECT 1 FROM routines WHERE id = ?", (rid,)).fetchone()
                self.put_routine(tx, r)
                if known:
                    self.event(tx, "routine", rid, "restored", source)
                    tx.execute("UPDATE routines SET deleted_at = NULL WHERE id = ?", (rid,))
                else:
                    self.event(tx, "routine", rid, "created", source, changes=r)
                continue
            edits = {k: [old.get(k), r.get(k)] for k in r if k not in ROUTINE_QUIET and old.get(k) != r.get(k)}
            if edits:
                self.event(tx, "routine", rid, "edited", source, changes=edits)
            if bool(old.get("active", True)) != bool(r.get("active", True)):
                if r.get("active", True):
                    action = "resumed"
                elif source == "system" and r.get("repeat") == "once":
                    action = "completed"  # a one-date routine whose date has passed
                else:
                    action = "paused"
                self.event(tx, "routine", rid, action, source)
            if old != r:
                self.put_routine(tx, r)
        for rid in before:
            if rid not in after:
                self.event(tx, "routine", rid, "deleted", source)
                tx.execute("UPDATE routines SET deleted_at = ? WHERE id = ?", (now_iso(), rid))

    def close_days(self, state: dict, today: date) -> set[str]:
        """The board is moving to `today`: record what happened on the day it showed until now, and
        estimate the days in between when LockIN didn't run at all. Returns the ids of routine tasks
        recorded as missed (they're about to be replaced by today's copies).

        Must run before the board changes for the new day: `state` is still the old day's board."""
        missed: set[str] = set()
        board = self.meta(self.connect(), "board_day")
        if board is None or board == today.isoformat():
            return missed  # the usual case: nothing to close, so don't lock the database
        with self.transaction() as tx:
            board = self.meta(tx, "board_day")
            if board is None or board == today.isoformat():
                return missed  # another process closed it meanwhile
            if board > today.isoformat():
                # the clock went back (or had jumped ahead), or a flight west crossed midnight: carry on
                # from today rather than wait for the clock to catch up with board_day, which could be years
                self.set_meta(tx, "board_day", today.isoformat())
                # estimates made while the clock was ahead are guesses about days that haven't happened
                dropped = tx.execute("DELETE FROM task_days WHERE estimated = 1 AND day >= ?", (today.isoformat(),)).rowcount
                self.event(tx, "app", "clock", "clock_back", "system",
                           changes={"from": board, "to": today.isoformat(), "dropped_estimates": dropped})
                return missed
            day = date.fromisoformat(board)
            tasks, routines = state["tasks"].values(), state["routines"].values()
            on_board = set(state["tasks"])
            ds = day.isoformat()
            task_routines = set()

            def row(d: str, task_id, routine_id, outcome, overdue=0, estimated=0):
                # One row per task (or per task-less routine) per day. A day can only be recorded twice
                # when the date went back (clock fixed, flying west); then what was seen replaces an
                # estimate, and "done" replaces "carried"/"missed", never the other way round.
                if routine_id and task_id:
                    # The day happening twice gave the routine a second copy; the first already left the
                    # board, recorded. One outcome for that routine-day. (Two copies both still on the board,
                    # say one moved there from another day, each keep their own row.)
                    other = tx.execute("SELECT id, task_id, outcome FROM task_days WHERE day = ? AND routine_id = ?"
                                       " AND task_id IS NOT NULL AND task_id != ?", (d, routine_id, task_id)).fetchone()
                    if other and other["task_id"] not in on_board:
                        if outcome == "done" and other["outcome"] != "done":
                            tx.execute("UPDATE task_days SET task_id = ?, outcome = 'done', estimated = 0 WHERE id = ?",
                                       (task_id, other["id"]))
                            return True
                        return False
                target = "(day, task_id) WHERE task_id IS NOT NULL" if task_id else "(day, routine_id) WHERE task_id IS NULL"
                cur = tx.execute("INSERT INTO task_days(day, task_id, routine_id, outcome, overdue_days, estimated)"
                                 f" VALUES(?,?,?,?,?,?) ON CONFLICT{target} DO UPDATE SET outcome = excluded.outcome,"
                                 " overdue_days = excluded.overdue_days, estimated = 0"
                                 " WHERE excluded.estimated = 0 AND (task_days.estimated = 1"
                                 " OR (excluded.outcome = 'done' AND task_days.outcome != 'done'))",
                                 (d, task_id, routine_id, outcome, max(0, overdue), estimated))
                return cur.rowcount > 0  # False: this day was already recorded (closed twice after the clock went back)

            def late(t, d: date) -> int:
                try:
                    return (d - date.fromisoformat(t["date"])).days
                except (TypeError, ValueError):
                    return 0

            # the day the board showed: what was done, what was left
            for t in tasks:
                if t.get("done") and t.get("done_on") == ds:
                    row(ds, t["id"], t.get("routine_id"), "done", late(t, day))
                elif not t.get("done") and (t.get("date") or ds) <= ds:
                    if t.get("routine_id"):
                        if row(ds, t["id"], t["routine_id"], "missed", late(t, day)):
                            self.event(tx, "task", t["id"], "missed", "system", day=ds)
                        missed.add(t["id"])
                    else:
                        if row(ds, t["id"], None, "carried", late(t, day)):
                            self.event(tx, "task", t["id"], "carried", "system", day=ds)
                else:
                    continue
                if t.get("routine_id") and t.get("date") == ds:
                    task_routines.add(t["routine_id"])
            for r in routines:
                if not r.get("active", True) and scheduled_on(r, day) and r["id"] not in task_routines:
                    row(ds, None, r["id"], "paused")

            # days nobody ran LockIN (computer off): what the board would have held, flagged as estimated.
            # Days that already have a record (seen before the clock went back) are left alone.
            d = max(day + timedelta(days=1), today - timedelta(days=MAX_ESTIMATED_DAYS))
            if d > day + timedelta(days=1):
                self.event(tx, "app", "clock", "long_gap", "system", day=ds,
                           changes={"from": ds, "to": today.isoformat(), "estimated_from": d.isoformat()})
            while d < today:
                dd = d.isoformat()
                if tx.execute("SELECT 1 FROM task_days WHERE day = ? AND estimated = 0 LIMIT 1", (dd,)).fetchone():
                    d += timedelta(days=1)
                    continue
                for r in routines:
                    born = (r.get("created") or "")[:10]
                    if born and born > dd or not scheduled_on(r, d):
                        continue
                    row(dd, None, r["id"], "missed" if r.get("active", True) else "paused", estimated=1)
                for t in tasks:
                    if not t.get("routine_id") and not t.get("done") and (t.get("date") or dd) <= dd:
                        row(dd, t["id"], None, "carried", late(t, d), estimated=1)
                d += timedelta(days=1)
            self.set_meta(tx, "board_day", today.isoformat())
        return missed

    # ---------- reading out ----------
    def day_rows(self, start: str, end: str) -> list[dict]:
        """What happened to each task on each day from start to end (inclusive), with the task's (or, for
        a day the routine never put a task on the board, the routine's) title, priority, time and kind."""
        sql = """
            SELECT d.day, d.task_id, d.routine_id, d.outcome, d.overdue_days, d.estimated,
                   COALESCE(t.title, r.title, '?') AS title, COALESCE(t.priority, r.priority, 2) AS priority,
                   COALESCE(t.time, r.time) AS time, COALESCE(t.kind, 'routine') AS kind
            FROM task_days d
            LEFT JOIN tasks t ON t.id = d.task_id
            LEFT JOIN routines r ON r.id = d.routine_id
            WHERE d.day BETWEEN ? AND ?
            ORDER BY d.day, d.id"""
        return [dict(r) for r in self.connect().execute(sql, (start, end))]

    def done_days(self) -> set[str]:
        """Every day with at least one task done."""
        return {r[0] for r in self.connect().execute("SELECT DISTINCT day FROM task_days WHERE outcome = 'done'")}

    def recording_since(self) -> str | None:
        return self.meta(self.connect(), "recording_since")

    def export(self, year: int | None = None) -> dict[str, list[dict]]:
        """Every table as a list of rows. With a year: that year's events and board days only (the
        snapshot tables are always whole, as tasks and routines outlive a year)."""
        db = self.connect()
        out = {}
        for table in TABLES:
            sql, args = f"SELECT * FROM {table}", ()
            if year and table in ("events", "task_days"):
                sql, args = sql + " WHERE day LIKE ?", (f"{year}-%",)
            out[table] = [dict(r) for r in db.execute(sql + (" ORDER BY id" if table != "meta" else ""), args)]
        return out

    def export_csv(self, folder: Path, year: int | None = None) -> list[Path]:
        folder.mkdir(parents=True, exist_ok=True)
        written = []
        for table, rows in self.export(year).items():
            p = folder / f"{table}.csv"
            cols = [c[1] for c in self.connect().execute(f"PRAGMA table_info({table})")]
            with open(p, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=cols)
                w.writeheader()
                w.writerows(rows)
            written.append(p)
        return written
