"""LockIN's database: lockin.db, a SQLite file with everything LockIN knows.

The live state (today's board, routines, settings) and the record of what happened: every change as an event,
the latest version of every task and routine ever made (deleted ones included), and what became of each task
on each board day. A change and its event are saved together or not at all.

lockin.backup.db beside it is a copy made before each day's first change, to go back to if lockin.db is damaged.

Until December 2026 the board was in data.json, and lockin_history.db only logged it. Both are taken into
lockin.db the first time it's opened, then kept under other names (see HistoryLog._create).

The schema, and what every table and column is for, is documented in docs/history-db.md.
Pure standard library (sqlite3).
"""
from __future__ import annotations

import csv
import json
import os
import shutil
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

DB_NAME = "lockin.db"
BACKUP_NAME = "lockin.backup.db"
OLD_JSON, OLD_DB = "data.json", "lockin_history.db"  # where everything was before lockin.db
SCHEMA_VERSION = 2  # 1 was lockin_history.db
BUSY_SECONDS = 5  # how long to wait for another LockIN process that's saving
KEEP_DONE_DAYS = 30  # finished tasks leave the board after this long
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
    deleted_at  TEXT,
    reminded    INTEGER NOT NULL DEFAULT 0,
    off_board   TEXT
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
    deleted_at TEXT,
    last_spawned TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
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

TABLES = ["meta", "events", "tasks", "routines", "settings", "goals", "task_days"]

# fields that are bookkeeping rather than something the user changed
TASK_QUIET = {"id", "created", "done", "done_on", "reminded"}
ROUTINE_QUIET = {"id", "created", "active", "last_spawned"}
SETTINGS_QUIET = {"widget_pos"}  # where the Windows widget was dragged to: not a choice worth recording
# tasks leaving the board that aren't deletions (kept in tasks.off_board): missed (recorded when the day closed),
# replaced by today's copy before recording began, tidied 30 days after being done
QUIET_DROPS = {"missed", "replaced", "cleanup"}
# the other reasons ("routine paused", "routine changed", "routine deleted") are recorded on the "deleted" event


def now_iso() -> str:
    """Local time with its UTC offset, to the second: 2026-12-12T07:42:10+05:30."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def local_iso(naive: str | None) -> str | None:
    """A naive local timestamp, given its UTC offset."""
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


class StorageError(Exception):
    """The database couldn't be read or written. The text is for the user."""


class NewerVersion(StorageError):
    """The database was made by a newer LockIN than this one."""


class Damaged(StorageError):
    """Tasks can't be loaded, and only the user can decide what to do. `offer` says what restore() would bring
    back (None: nothing to restore from). start_empty() begins again. Both keep the damaged file."""

    def __init__(self, text: str, offer: str | None = None, restore=None, start_empty=None):
        super().__init__(text)
        self.offer, self.restore, self.start_empty = offer, restore if offer else None, start_empty


def task_state(r) -> dict:
    """A tasks row as the board's Task fields."""
    return {"id": r["id"], "title": r["title"], "notes": r["notes"], "priority": r["priority"], "date": r["date"],
            "time": r["time"], "remind": bool(r["remind"]), "routine_id": r["routine_id"],
            "created": (r["created_at"] or "")[:19], "reminded": bool(r["reminded"]),
            "done": r["done_at"] is not None, "done_on": r["done_at"][:10] if r["done_at"] else None}


def routine_state(r) -> dict:
    """A routines row as the Routine fields."""
    try:
        rule = json.loads(r["repeat"])
    except (TypeError, ValueError):
        rule = None
    rule = rule if isinstance(rule, dict) else {}
    return {"id": r["id"], "title": r["title"], "notes": r["notes"], "priority": r["priority"], "time": r["time"],
            "remind": bool(r["remind"]), "active": bool(r["active"]), "created": (r["created_at"] or "")[:19] or None,
            "last_spawned": r["last_spawned"], "repeat": rule.get("repeat"), "days": rule.get("days") or [],
            "date": rule.get("date")}


def done_stamp(t: dict) -> str:
    """done_at for a ticked task: now, unless it was ticked on another day, when only the day is known."""
    now, day = now_iso(), t.get("done_on") or t.get("date")
    return now if not day or now[:10] == day else day


def plural(n: int, what: str) -> str:
    return f"{n} {what}{'s' * (n != 1)}"


class HistoryLog:
    def __init__(self, path: Path, read_json=None):
        """`read_json(path)`: data.json's state, for the move into the database. ValueError if it's damaged."""
        self.path = Path(path)
        self.backup = self.path.with_name(BACKUP_NAME)
        self.errors = self.path.with_name("lockin_errors.log")
        self.read_json = read_json
        self.notice = ""         # something the user should be told, once
        self._db: sqlite3.Connection | None = None
        self._opened = 0         # times the file was opened: with data_version, says if anything changed
        self._first_run = "ask"  # what to do when the old data.json can't be read: ask, rebuild or empty

    # ---------- connection ----------
    def connect(self) -> sqlite3.Connection:
        if self._db is not None and self._inode() != self._ino:
            self.close()  # the file was deleted or replaced while open: writing on would go nowhere
        if self._db is None:
            self._db = self._open()
            self._ino = self._inode()
            self._opened += 1
        return self._db

    def _open(self) -> sqlite3.Connection:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            size = self.path.stat().st_size if self.path.exists() else 0
        except OSError as e:
            raise StorageError(f"Couldn't open {self.path}: {e.strerror}") from e
        if not size and (self.backup.exists() or self._opened):
            # SQLite would quietly make a new, empty one
            raise self.damaged(f"{self.path.name} is {'empty' if self.path.exists() else 'missing'}")
        db = None
        try:
            db = sqlite3.connect(self.path, timeout=BUSY_SECONDS, isolation_level=None)  # transactions are explicit
            db.row_factory = sqlite3.Row
            if self._version(db) is None:
                self._create(db)
            self._check_version(db)
            if self.path.with_name(OLD_JSON).exists() and self.read_json:
                self._take_in_stray_json(db)
            return db
        except BaseException as e:
            if db is not None:
                db.close()
            if isinstance(e, (sqlite3.Error, UnicodeDecodeError)):
                raise self.problem(e, "open your tasks") from e
            raise

    @classmethod
    def _version(cls, db) -> int | None:
        """None: a new, empty file."""
        if not db.execute("SELECT 1 FROM main.sqlite_master").fetchone():
            return None
        v = cls.meta(db, "schema_version")
        if not str(v).isdigit():
            raise sqlite3.DatabaseError("not a LockIN database")
        return int(v)

    def _check_version(self, db) -> None:
        if (self._version(db) or 0) > SCHEMA_VERSION:
            raise NewerVersion("Your tasks were saved by a newer version of LockIN. Please update LockIN on this "
                               "computer (and restart it if it's open). Nothing was changed.")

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
        """One write at a time across all LockIN processes (board, commands, reminder timer): others wait.
        All of it is saved, or none. Inside another transaction, it's part of that one."""
        db = self.connect()
        if db.in_transaction:
            yield db
            return
        db.execute("BEGIN IMMEDIATE")
        try:
            self._check_version(db)  # a newer LockIN may have upgraded it while this one was open
            yield db
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:  # (a full disk rolls back by itself)
                db.execute("ROLLBACK")
            raise

    # ---------- when something's wrong ----------
    @contextmanager
    def guard(self, doing: str):
        """SQLite's errors as a StorageError saying what LockIN was `doing`, e.g. "save"."""
        try:
            yield
        except (sqlite3.Error, UnicodeDecodeError) as e:
            raise self.problem(e, doing) from e

    def problem(self, e: Exception, doing: str) -> StorageError:
        text = str(e)
        if self.is_damage(e):
            return self.damaged(f"{self.path.name} is damaged")
        why = ("the disk is full" if "full" in text else
               "another LockIN is busy, try again" if "locked" in text else
               "no access to LockIN's files (read-only?)" if "readonly" in text or "unable to open" in text else text)
        return StorageError(f"Couldn't {doing}: {why}")

    @staticmethod
    def is_damage(e: Exception) -> bool:
        """The file itself is wrong, as opposed to busy, full or read-only (SQLite's own subclasses)."""
        return type(e) is sqlite3.DatabaseError or isinstance(e, UnicodeDecodeError) or \
            any(x in str(e) for x in ("UTF-8", "no such table", "no such column", "malformed", "unsupported file format"))

    def damaged(self, text: str) -> Damaged:
        self.close()
        offer = None
        if self.backup.exists():
            try:
                db = sqlite3.connect(self.backup)
                try:
                    if db.execute("PRAGMA integrity_check(1)").fetchone()[0] == "ok":
                        live = [db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in
                                ("tasks WHERE deleted_at IS NULL AND off_board IS NULL", "routines WHERE deleted_at IS NULL")]
                        last = db.execute("SELECT at FROM events ORDER BY id DESC LIMIT 1").fetchone()
                        offer = f"the backup: {plural(live[0], 'task')}, {plural(live[1], 'routine')}" + \
                                (f", last change {last[0][:16].replace('T', ' ')}" if last else "")
                finally:
                    db.close()
            except (sqlite3.Error, UnicodeDecodeError):
                pass  # the backup is no good either
        return Damaged(text, offer, self._restore_backup, self._start_empty)

    def _set_aside(self, p: Path, label: str) -> None:
        if p.exists():
            p.replace(p.with_name(f"{p.stem}.{label}-{datetime.now():%Y%m%d-%H%M%S-%f}{p.suffix}"))

    def _clear_damaged(self) -> None:
        """Keep the damaged file under another name, with its journal (which would spoil the next one)."""
        self.close()
        journal = self.path.with_name(self.path.name + "-journal")
        self._set_aside(journal, "damaged")
        if self.path.exists() and self.path.stat().st_size:
            self._set_aside(self.path, "damaged")

    def _restore_backup(self) -> None:
        tmp = self.path.with_name(f".lockin-{os.getpid()}.tmp")
        try:
            shutil.copyfile(self.backup, tmp)
            self._clear_damaged()
            os.replace(tmp, self.path)
        except OSError as e:
            tmp.unlink(missing_ok=True)
            raise StorageError(f"Couldn't restore the backup: {e.strerror}. Close any other LockIN and try again") from e

    def _start_empty(self) -> None:
        try:
            self._clear_damaged()
            self.path.unlink(missing_ok=True)
            self._set_aside(self.backup, "damaged")
        except OSError as e:
            raise StorageError(f"Couldn't start again: {e.strerror}. Close any other LockIN and try again") from e
        self._opened = 0
        self._first_run = "empty"
        self.connect()

    # ---------- moving in from data.json and lockin_history.db ----------
    def _create(self, db) -> None:
        """A new database. If this LockIN used data.json and lockin_history.db until now, it starts with what
        they hold, all in one transaction: stopped halfway, nothing has changed and the next start does it."""
        old_json, old_db = self.path.with_name(OLD_JSON), self.path.with_name(OLD_DB)
        log = False
        if old_db.exists() and old_db.stat().st_size:
            try:
                db.execute("ATTACH ? AS old", (str(old_db),))
                log = bool(db.execute("SELECT count(*) FROM old.meta").fetchone()[0])
            except sqlite3.DatabaseError as e:
                if "locked" in str(e):
                    raise
                self.report(RuntimeError(f"{old_db.name} couldn't be read ({e}): its history wasn't taken in"))
        db.execute("BEGIN IMMEDIATE")
        try:
            if self._version(db) is not None:  # another LockIN process got here first
                db.execute("ROLLBACK")
                return
            sql = "\n".join(ln for ln in SCHEMA.splitlines() if not ln.startswith("--"))
            for statement in filter(str.strip, sql.split(";")):
                db.execute(statement)
            if log:
                for table in TABLES:
                    cols = ", ".join(c[1] for c in db.execute(f"PRAGMA old.table_info({table})"))
                    if cols:
                        db.execute(f"INSERT INTO main.{table}({cols}) SELECT {cols} FROM old.{table} ORDER BY rowid")
            self._fill_board(db, old_json, log)
            for key, value in (("schema_version", str(SCHEMA_VERSION)), ("created_at", now_iso()),
                               ("backup_day", date.today().isoformat())):  # (nothing worth a backup before today)
                self.set_meta(db, key, value)
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            if old_db.exists() and not db.in_transaction:
                try:
                    db.execute("DETACH old")
                except sqlite3.Error:
                    pass  # it was never attached
        for p in (old_json, old_db):
            try:
                self._set_aside(p, "before-lockin-db")
            except OSError as e:  # Windows: an older LockIN still has it open
                self.report(e)

    def _fill_board(self, db, old_json: Path, log: bool) -> None:
        """Set the new database's board from data.json, or from the history log if that's what the user chose."""
        today = date.today()
        vals = {"today": today.isoformat(), "cutoff": (today - timedelta(days=KEEP_DONE_DAYS)).isoformat()}
        left = ("CASE WHEN done_at IS NOT NULL AND substr(done_at, 1, 10) < :cutoff THEN 'cleanup'"
                " WHEN done_at IS NULL AND routine_id IS NOT NULL AND date < :today THEN 'missed' END")
        if self._first_run == "ask":
            why = None
            try:
                state = self.read_json(old_json) if self.read_json else None
            except OSError as e:
                raise StorageError(f"Couldn't read {old_json}: {e.strerror}") from e
            except ValueError:
                state, why = None, f"{old_json.name} is damaged"
            n = [db.execute(f"SELECT count(*) FROM main.tasks WHERE deleted_at IS NULL AND {left} IS NULL", vals).fetchone()[0],
                 db.execute("SELECT count(*) FROM main.routines WHERE deleted_at IS NULL").fetchone()[0]]
            if state is None and (why or any(n)):
                def rebuild():
                    self._first_run = "rebuild"
                    self.connect()
                offer = f"your history: {plural(n[0], 'task')}, {plural(n[1], 'routine')}" if any(n) else None
                raise Damaged(why or f"{old_json.name} is missing", offer, rebuild, self._start_empty)
            if state:
                self._import(db, state)
        elif self._first_run == "rebuild":
            db.execute(f"UPDATE main.tasks SET off_board = {left} WHERE deleted_at IS NULL", vals)
            for r in db.execute("SELECT changes FROM main.events WHERE entity = 'settings' AND action = 'edited'"
                                " ORDER BY id").fetchall():
                for key, (_, new) in json.loads(r[0] or "{}").items():
                    self.put_setting(db, key, new)
        else:
            db.execute("UPDATE main.tasks SET off_board = 'cleanup' WHERE deleted_at IS NULL")
            db.execute("UPDATE main.routines SET deleted_at = ? WHERE deleted_at IS NULL", (now_iso(),))

    def _import(self, db, state: dict) -> None:
        """Put data.json's state on the board. Where it and the history log disagree, data.json is right: it
        was saved first, and the log could miss a change."""
        known = {r["id"]: r for r in db.execute("SELECT * FROM main.tasks").fetchall()}
        routines = {r[0] for r in db.execute("SELECT id FROM main.routines").fetchall()}
        for r in state["routines"].values():
            if r["id"] not in routines:
                created = local_iso(r.get("created")) or now_iso()
                self.event(db, "routine", r["id"], "created", "import", changes=r, at=created, day=created[:10])
            self.put_routine(db, r)
            db.execute("UPDATE routines SET deleted_at = NULL WHERE id = ?", (r["id"],))
        for t in state["tasks"].values():
            old = known.get(t["id"])
            self.put_task(db, t, created_via="import")
            day = (t.get("done_on") or t.get("date")) if t.get("done") else None
            done_at = old["done_at"] if day and old and (old["done_at"] or "")[:10] == day else day
            db.execute("UPDATE tasks SET deleted_at = NULL, off_board = NULL, done_at = ? WHERE id = ?", (done_at, t["id"]))
            if not old:
                created = local_iso(t.get("created")) or now_iso()
                self.event(db, "task", t["id"], "created", "import", changes=t, at=created, day=created[:10])
            if day and not (old and old["done_at"]):
                self.event(db, "task", t["id"], "done", "import", at=day, day=day)
                if day < date.today().isoformat():  # (today's are recorded when today closes)
                    db.execute("INSERT OR IGNORE INTO task_days(day, task_id, routine_id, outcome) VALUES(?,?,?,?)",
                               (day, t["id"], t.get("routine_id"), "done"))
        for tid in known.keys() - state["tasks"].keys():  # in the record, but no longer on the board
            db.execute("UPDATE tasks SET off_board = CASE WHEN done_at IS NOT NULL THEN 'cleanup' WHEN routine_id"
                       " IS NOT NULL THEN 'missed' ELSE 'replaced' END WHERE id = ? AND deleted_at IS NULL", (tid,))
        for rid in routines - state["routines"].keys():
            db.execute("UPDATE routines SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL", (now_iso(), rid))
        for key, value in state["settings"].items():
            self.put_setting(db, key, value)
        self.set_meta(db, "imported_from", f"data.json: {len(state['tasks'])} tasks, {len(state['routines'])} routines")

    def _take_in_stray_json(self, db) -> None:
        """data.json is back: an older LockIN left open during the update is still saving to it (or someone
        copied one here). Tasks and routines that are new are added, then the file is set aside."""
        p = self.path.with_name(OLD_JSON)
        try:
            state = self.read_json(p)
            n = 0
            if state:
                db.execute("BEGIN IMMEDIATE")
                known = {r[0] for t in ("tasks", "routines") for r in db.execute(f"SELECT id FROM {t}")}
                spawned = {tuple(r) for r in db.execute("SELECT routine_id, date FROM tasks WHERE routine_id IS NOT NULL")}
                for r in state["routines"].values():
                    if r["id"] not in known:
                        self.put_routine(db, r)
                        self.event(db, "routine", r["id"], "created", "import", changes=r)
                        n += 1
                for t in state["tasks"].values():
                    if t["id"] not in known and (t.get("routine_id"), t.get("date")) not in spawned:
                        self.put_task(db, t, created_via="import")
                        self.event(db, "task", t["id"], "created", "import", changes=t)
                        if t.get("done"):
                            db.execute("UPDATE tasks SET done_at = ? WHERE id = ?", (done_stamp(t), t["id"]))
                        n += 1
                db.execute("COMMIT")
            self._set_aside(p, "from-older-lockin")
            self.notice = f"An older LockIN is still open: close it. {plural(n, 'new item')} taken in from it"
        except (OSError, ValueError, sqlite3.Error) as e:  # it isn't the board any more: never a reason not to open
            if db.in_transaction:
                db.execute("ROLLBACK")
            self.report(e)

    def report(self, err: BaseException) -> None:
        """Something went wrong that the app can carry on without (a backup, an app-opened event): note it."""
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

    def _copy_to(self, dest: Path) -> None:
        """Copy the database to dest, checked first: dest is only replaced by a sound copy."""
        for old in dest.parent.glob(".lockin*.tmp*"):  # left by a copy that was cut short
            try:
                if time.time() - old.stat().st_mtime > 3600:
                    old.unlink()
            except OSError:
                pass
        tmp = dest.with_name(f".{dest.stem}-{os.getpid()}.tmp")
        try:
            out = sqlite3.connect(tmp)
            try:
                self.connect().backup(out)
                if out.execute("PRAGMA integrity_check(1)").fetchone()[0] != "ok":
                    raise sqlite3.DatabaseError("damaged")
            finally:
                out.close()
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)

    def daily_backup(self, today: date | None = None) -> None:
        """Before a day's first change: copy the database to lockin.backup.db, replacing the last copy."""
        day = (today or date.today()).isoformat()
        if self.meta(self.connect(), "backup_day") == day:
            return
        try:
            self._copy_to(self.backup)
            with self.transaction() as tx:
                self.set_meta(tx, "backup_day", day)
        except (sqlite3.Error, UnicodeDecodeError, OSError) as e:
            if self.is_damage(e):
                raise  # damaged: the last good backup stays, and the user is asked
            self.report(e)  # e.g. no room for a copy: not a reason to refuse the change itself

    def yearly_backup(self, today: date | None = None) -> Path | None:
        """On the first run of a new year, copy the database to lockin-<last year>.db: a snapshot
        of the record as the year ended. The live file keeps everything, so insights can span years.
        Called after close_days(), so the copy includes 31 December."""
        today = today or date.today()
        year = self.meta(self.connect(), "year")
        if year == str(today.year):
            return None
        dest = None
        if year and int(year) < today.year:
            dest = self.path.with_name(f"lockin-{year}.db")
            if not dest.exists():
                self._copy_to(dest)
        with self.transaction() as tx:
            self.set_meta(tx, "year", str(today.year))
        return dest

    # ---------- the board ----------
    @staticmethod
    def _json(text):
        try:
            return json.loads(text)
        except (TypeError, ValueError):
            return None  # a setting edited by hand: its default applies

    def stamp(self) -> tuple[int, int]:
        """Changes whenever another process has saved something (or the file was replaced)."""
        db = self.connect()
        return self._opened, db.execute("PRAGMA data_version").fetchone()[0]

    def board(self) -> tuple[tuple[int, int], dict]:
        """What's on the board now (tasks, routines, settings), all from the same moment, and its stamp()."""
        db = self.connect()
        own = not db.in_transaction
        if own:
            db.execute("BEGIN")
        try:
            self._check_version(db)
            tasks = [task_state(r) for r in db.execute(
                "SELECT * FROM tasks WHERE deleted_at IS NULL AND off_board IS NULL ORDER BY rowid")]
            routines = [routine_state(r) for r in db.execute("SELECT * FROM routines WHERE deleted_at IS NULL ORDER BY rowid")]
            settings = {r[0]: v for r in db.execute("SELECT key, value FROM settings") if (v := self._json(r[1])) is not None}
            if any(not isinstance(x["id"], str) for x in tasks + routines):
                raise sqlite3.DatabaseError("a row without its ID")
            return self.stamp(), {"tasks": tasks, "routines": routines, "settings": settings}
        except (TypeError, AttributeError, IndexError) as e:  # a value, or a column name, LockIN never writes
            raise sqlite3.DatabaseError(f"unreadable row: {e}") from e
        finally:
            if own and db.in_transaction:
                db.execute("COMMIT")

    # ---------- writing ----------
    def event(self, db, entity: str, entity_id: str, action: str, source: str,
              changes: dict | None = None, day: str | None = None, at: str | None = None) -> None:
        db.execute("INSERT INTO events(at, day, entity, entity_id, action, changes, source) VALUES(?,?,?,?,?,?,?)",
                   (at or now_iso(), day or date.today().isoformat(), entity, entity_id, action,
                    json.dumps(changes, ensure_ascii=False) if changes else None, source))

    def record(self, entity: str, entity_id: str, action: str, source: str, changes: dict | None = None) -> None:
        """A single event that isn't a change to the board: the app opening, reminders switched off, ..."""
        try:
            with self.transaction() as tx:
                self.event(tx, entity, entity_id, action, source, changes)
        except Exception as e:  # noqa: BLE001 - recording must never break the app
            self.report(e)

    @staticmethod
    def put_task(db, t: dict, created_via: str | None = None) -> None:
        db.execute("""
            INSERT INTO tasks(id, title, notes, priority, date, time, remind, kind, routine_id, goal_id,
                              created_at, created_via, reminded)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET title = excluded.title, notes = excluded.notes,
                priority = excluded.priority, date = excluded.date, time = excluded.time,
                remind = excluded.remind, kind = excluded.kind, routine_id = excluded.routine_id,
                reminded = excluded.reminded""",
                   (t["id"], t["title"], t.get("notes") or "", t.get("priority"), t.get("date"), t.get("time"),
                    int(bool(t.get("remind"))), task_kind(t), t.get("routine_id"), t.get("goal_id"),
                    local_iso(t.get("created")) or now_iso(), created_via, int(bool(t.get("reminded")))))

    @staticmethod
    def put_routine(db, r: dict) -> None:
        db.execute("""
            INSERT INTO routines(id, title, notes, repeat, time, priority, remind, goal_id, active, created_at,
                                 last_spawned)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET title = excluded.title, notes = excluded.notes,
                repeat = excluded.repeat, time = excluded.time, priority = excluded.priority,
                remind = excluded.remind, active = excluded.active, last_spawned = excluded.last_spawned""",
                   (r["id"], r["title"], r.get("notes") or "", repeat_rule(r), r.get("time"), r.get("priority"),
                    int(bool(r.get("remind"))), r.get("goal_id"), int(bool(r.get("active", True))),
                    local_iso(r.get("created")), r.get("last_spawned")))  # (no created: unknown, from before it was kept)

    @staticmethod
    def put_setting(db, key: str, value) -> None:
        db.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                   (key, json.dumps(value)))

    def start(self, today: date) -> None:
        """The first change ever: days are recorded from here on."""
        if self.meta(self.connect(), "board_day") is None:
            with self.transaction() as tx:
                self.set_meta(tx, "recording_since", today.isoformat())
                self.set_meta(tx, "board_day", today.isoformat())

    def record_changes(self, before: dict, after: dict, source: str, dropped: dict[str, str]) -> None:
        """Save the difference between two states of the board, with an event for each change.

        `dropped` names tasks that left the board for a reason that isn't the user deleting them:
        "missed" (already recorded by close_days) or "cleanup" (done long ago; still in the record)."""
        with self.transaction() as tx:
            self._diff_tasks(tx, before["tasks"], after["tasks"], source, dropped)
            self._diff_routines(tx, before["routines"], after["routines"], source)
            for key in sorted(set(before["settings"]) | set(after["settings"])):
                old, new = before["settings"].get(key), after["settings"].get(key)
                if old == new:
                    continue
                if key in after["settings"]:
                    self.put_setting(tx, key, new)
                else:
                    tx.execute("DELETE FROM settings WHERE key = ?", (key,))
                if key not in SETTINGS_QUIET:
                    self.event(tx, "settings", key, "edited", source, changes={key: [old, new]})

    def _diff_tasks(self, tx, before: dict, after: dict, source: str, dropped: dict[str, str]) -> None:
        for tid, t in after.items():
            old = before.get(tid)
            if old is None:
                known = tx.execute("SELECT deleted_at, off_board, done_at FROM tasks WHERE id = ?", (tid,)).fetchone()
                via = "routine" if t.get("routine_id") else "goal" if t.get("goal_id") else source
                self.put_task(tx, t, created_via=via)
                if known:  # back after being deleted (undo); a done task keeps the time it was done
                    self.event(tx, "task", tid, "restored", source)
                    tx.execute("UPDATE tasks SET deleted_at = NULL, off_board = NULL WHERE id = ?", (tid,))
                else:
                    self.event(tx, "task", tid, "created", source, changes=t)
                if not t.get("done"):
                    tx.execute("UPDATE tasks SET done_at = NULL WHERE id = ?", (tid,))
                elif not known or not known["done_at"]:
                    tx.execute("UPDATE tasks SET done_at = ? WHERE id = ?", (done_stamp(t), tid))
                    self._record_done_on(tx, t)
                continue
            edits = {k: [old.get(k), t.get(k)] for k in t if k not in TASK_QUIET and old.get(k) != t.get(k)}
            if edits:
                self.event(tx, "task", tid, "edited", source, changes=edits)
            if bool(old.get("done")) != bool(t.get("done")):
                self.event(tx, "task", tid, "done" if t.get("done") else "undone", source)
            if (old.get("done"), old.get("done_on")) != (t.get("done"), t.get("done_on")):
                was = tx.execute("SELECT done_at FROM tasks WHERE id = ?", (tid,)).fetchone()[0]
                if old.get("done"):
                    was = self._take_back_done_on(tx, tid, was)
                stamp = done_stamp(t) if t.get("done") else None
                if stamp and was and was[:10] == stamp[:10]:
                    stamp = was  # back to when it was first ticked (undo): the time is still known
                tx.execute("UPDATE tasks SET done_at = ? WHERE id = ?", (stamp, tid))
                if stamp != was:
                    self._record_done_on(tx, t, was)
            if t.get("reminded") and not old.get("reminded"):
                self.event(tx, "task", tid, "reminded", source)
            if edits or old != t:
                self.put_task(tx, t)
        for tid, old in before.items():
            if tid in after:
                continue
            reason = dropped.get(tid)
            if reason in QUIET_DROPS:  # missed (recorded when the day closed) or tidied: not a deletion
                tx.execute("UPDATE tasks SET off_board = ? WHERE id = ?", (reason, tid))
                if old.get("done") and reason == "missed":  # undoing "done on that day" from History
                    self._take_back_done_on(tx, tid)
                    self.event(tx, "task", tid, "undone", source)
                    tx.execute("UPDATE tasks SET done_at = NULL WHERE id = ?", (tid,))
                continue
            self.event(tx, "task", tid, "deleted", source, changes={"reason": reason} if reason else None)
            tx.execute("UPDATE tasks SET deleted_at = ? WHERE id = ?", (now_iso(), tid))

    def _record_done_on(self, tx, t: dict, done_at: str | None = None) -> None:
        """If the task was finished on a day that's already closed, put that day's record right: done on it, and
        not "carried" or "missed" from then on. The rows this replaces, and when it had been ticked (`done_at`),
        are kept in the event, so taking it back restores them exactly."""
        day = t.get("done_on")
        board = self.meta(tx, "board_day")
        if not t.get("done") or not day or not board or day >= board:
            return
        tid, rid = t["id"], t.get("routine_id")
        which = "((task_id = ? AND day >= ?) OR (task_id IS NULL AND routine_id = ? AND day = ?))"
        args = (tid, day, rid, day)
        rows = [list(r) for r in tx.execute("SELECT day, task_id, routine_id, outcome, overdue_days, estimated"
                                            f" FROM task_days WHERE {which} ORDER BY id", args)]
        if [(r[0], r[3]) for r in rows if r[1] == tid] == [(day, "done")]:
            return  # already right (it was ticked that day, then reopened, and that's being undone)
        tx.execute(f"DELETE FROM task_days WHERE {which}", args)
        late = (date.fromisoformat(day) - date.fromisoformat(t.get("date") or day)).days
        tx.execute("INSERT INTO task_days(day, task_id, routine_id, outcome, overdue_days) VALUES(?,?,?,'done',?)",
                   (day, tid, rid, max(0, late)))
        self.event(tx, "task", tid, "done_on", "system", day=day,
                   changes={"done_on": day, "replaced": rows, "done_at": done_at})

    def _take_back_done_on(self, tx, tid: str, done_at: str | None = None) -> str | None:
        """Undo _record_done_on(), if that's how the task was finished. Returns when it had been ticked before
        that; if it was simply ticked, `done_at`."""
        last = tx.execute("SELECT changes FROM events WHERE entity_id = ? AND action = 'done_on' ORDER BY id DESC",
                          (tid,)).fetchone()
        was = json.loads(last[0] or "{}") if last else {}
        if not was.get("done_on"):
            return done_at
        tx.execute("DELETE FROM task_days WHERE task_id = ? AND day >= ?", (tid, was["done_on"]))
        tx.executemany("INSERT OR IGNORE INTO task_days(day, task_id, routine_id, outcome, overdue_days, estimated)"
                       " VALUES(?,?,?,?,?,?)", was["replaced"])
        self.event(tx, "task", tid, "done_on", "system", changes={"done_on": None})
        return was["done_at"]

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
                        if outcome != "done" or other["outcome"] == "done":
                            return False
                        tx.execute("DELETE FROM task_days WHERE id = ?", (other["id"],))  # this copy's row replaces it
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

    def done_days(self, without: str | None = None) -> set[str]:
        """Every day with at least one task done (not counting the task `without`)."""
        return {r[0] for r in self.connect().execute("SELECT DISTINCT day FROM task_days WHERE outcome = 'done'"
                                                     " AND (? IS NULL OR task_id IS NOT ?)", (without, without))}

    def task(self, tid: str) -> dict | None:
        """The task's fields, on the board or not. None if it doesn't exist or was deleted."""
        r = self.connect().execute("SELECT * FROM tasks WHERE id = ? AND deleted_at IS NULL", (tid,)).fetchone()
        return task_state(r) if r else None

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
            out[table] = [dict(r) for r in db.execute(sql + " ORDER BY rowid", args)]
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
