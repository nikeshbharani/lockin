"""Run: python3 -m unittest shared/test_lockin_storage.py (or from shared/: python3 -m unittest)

lockin.db itself: the move from data.json, damage and restoring, several processes, saves that fail."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import lockin_history
from lockin_core import History, Routine, Store, Task, snap
from lockin_history import Damaged, NewerVersion, StorageError

TODAY = date.today()
TS = TODAY.isoformat()
AGO = lambda n: (TODAY - timedelta(days=n)).isoformat()  # noqa: E731

# lockin_history.db as it was before lockin.db (schema 1)
OLD_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE events (id INTEGER PRIMARY KEY, at TEXT NOT NULL, day TEXT NOT NULL, entity TEXT NOT NULL,
    entity_id TEXT NOT NULL, action TEXT NOT NULL, changes TEXT, source TEXT NOT NULL);
CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, notes TEXT, priority INTEGER, date TEXT, time TEXT,
    remind INTEGER, kind TEXT NOT NULL, routine_id TEXT, goal_id TEXT, created_at TEXT, created_via TEXT,
    done_at TEXT, deleted_at TEXT);
CREATE TABLE routines (id TEXT PRIMARY KEY, title TEXT NOT NULL, notes TEXT, repeat TEXT NOT NULL, time TEXT,
    priority INTEGER, remind INTEGER, goal_id TEXT, active INTEGER, created_at TEXT, deleted_at TEXT);
CREATE TABLE goals (id TEXT PRIMARY KEY, title TEXT NOT NULL, notes TEXT, parent_id TEXT, position INTEGER,
    deadline TEXT, created_at TEXT, completed_at TEXT, deleted_at TEXT);
CREATE TABLE task_days (id INTEGER PRIMARY KEY, day TEXT NOT NULL, task_id TEXT, routine_id TEXT,
    outcome TEXT NOT NULL, overdue_days INTEGER NOT NULL DEFAULT 0, estimated INTEGER NOT NULL DEFAULT 0);
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "lockin.db"
        self.stores = []

    def tearDown(self):
        for s in self.stores:
            s.log.close()
        self.tmp.cleanup()

    def open(self, **kw) -> Store:
        self.stores.append(Store(self.path, **kw))
        return self.stores[-1]

    def sql(self, q, *args, path=None):
        db = sqlite3.connect(path or self.path)
        try:
            with db:
                return db.execute(q, args).fetchall()
        finally:
            db.close()

    def titles(self, store=None):
        return sorted(t.title for t in (store or self.open()).tasks)

    def names(self, pattern):
        return sorted(p.name for p in self.dir.glob(pattern))

    def damage(self):
        for s in self.stores:
            s.log.close()
        self.path.write_bytes(b"this is not a database" * 500)


class MovingIn(Base):
    """The first start with lockin.db, on a computer that used data.json and lockin_history.db."""

    def old_files(self, tasks, routines=(), settings=None, log=True):
        (self.dir / "data.json").write_text(json.dumps({"version": 1, "settings": settings or {},
                                                        "tasks": [snap(t) for t in tasks],
                                                        "routines": [snap(r) for r in routines]}))
        if not log:
            return
        db = sqlite3.connect(self.dir / "lockin_history.db")
        db.executescript(OLD_SCHEMA)
        for t in tasks:
            db.execute("INSERT INTO tasks(id, title, notes, priority, date, time, remind, kind, routine_id, created_at,"
                       " created_via, done_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (t.id, t.title, t.notes, t.priority, t.date, t.time, int(t.remind),
                        "routine" if t.routine_id else "task", t.routine_id, t.created + "+05:30", "tui",
                        f"{t.done_on}T10:00:00+05:30" if t.done else None))
            db.execute("INSERT INTO events(at, day, entity, entity_id, action, source) VALUES(?,?,?,?,?,?)",
                       (t.created + "+05:30", t.created[:10], "task", t.id, "created", "tui"))
        for r in routines:
            db.execute("INSERT INTO routines(id, title, notes, repeat, time, priority, remind, active, created_at)"
                       " VALUES(?,?,?,?,?,?,?,?,?)", (r.id, r.title, "", lockin_history.repeat_rule(snap(r)), r.time,
                                                      r.priority, int(r.remind), int(r.active), r.created))
        db.execute("INSERT INTO task_days(day, task_id, outcome) VALUES(?, 'gone', 'done')", (AGO(3),))
        db.executemany("INSERT INTO meta VALUES(?, ?)", [("schema_version", "1"), ("board_day", TS),
                                                         ("recording_since", AGO(9)), ("year", str(TODAY.year))])
        db.commit()
        db.close()

    def sample(self):
        r = Routine(title="Gym", repeat="days", days=[0, 3], time="06:30", created=f"{AGO(9)}T08:00:00", last_spawned=AGO(1))
        once = Routine(title="Dentist", repeat="once", date=(TODAY + timedelta(days=5)).isoformat())
        tasks = [Task(title="Open", date=AGO(2), notes="n", time="18:00", remind=True, reminded=True, priority=1),
                 Task(title="Done", date=AGO(4), done=True, done_on=AGO(3)),
                 Task(title="From Gym", date=AGO(1), routine_id=r.id, done=True, done_on=AGO(1)),
                 Task(title="Later", date=(TODAY + timedelta(days=3)).isoformat())]
        return tasks, [r, once], {"sort": "time", "theme": "black", "widget_pos": [5, 6]}

    def test_everything_moves(self):
        tasks, routines, settings = self.sample()
        for log in (True, False):
            with self.subTest(log=log):
                self.tearDown()
                self.setUp()
                self.old_files(tasks, routines, settings, log)
                s = self.open()
                self.assertEqual([snap(t) for t in s.tasks], [snap(t) for t in tasks])
                self.assertEqual([snap(r) for r in s.routines], [snap(r) for r in routines])
                self.assertEqual(s.settings, settings)
                self.assertEqual(self.names("data*.json")[0][:22], "data.before-lockin-db-")  # kept, out of the way
                self.assertEqual(len(self.names("lockin_history.before*")), int(log))
                days = [d for d, in self.sql("SELECT day FROM task_days")]
                self.assertIn(AGO(3), days)  # what was done before counts
                self.assertEqual(self.sql("SELECT count(*) FROM events WHERE action = 'created' AND entity = 'task'"), [(4,)])
                again = self.open()
                self.assertEqual([snap(t) for t in again.tasks], [snap(t) for t in tasks])

    def test_data_json_is_right_where_the_log_missed_changes(self):
        a, b = Task(title="A"), Task(title="B")
        self.old_files([a, b])
        a.done, a.done_on, b.title = True, TS, "B renamed"
        new = Task(title="Never logged")
        data = json.loads((self.dir / "data.json").read_text())
        data["tasks"] = [snap(a), snap(b), snap(new)]
        (self.dir / "data.json").write_text(json.dumps(data))
        s = self.open()
        self.assertEqual([(t.title, t.done) for t in s.tasks], [("A", True), ("B renamed", False), ("Never logged", False)])

    def test_tasks_only_in_the_log_stay_off_the_board(self):
        a, b = Task(title="On it"), Task(title="Long finished", done=True, done_on=AGO(50))
        self.old_files([a, b])
        data = json.loads((self.dir / "data.json").read_text())
        data["tasks"] = [snap(a)]
        (self.dir / "data.json").write_text(json.dumps(data))
        self.assertEqual(self.titles(), ["On it"])
        self.assertEqual(self.sql("SELECT off_board, deleted_at FROM tasks WHERE title = 'Long finished'"), [("cleanup", None)])

    def test_damaged_data_json_can_be_rebuilt_from_the_log(self):
        tasks, routines, _ = self.sample()
        for content in (b"{", b"", b"[1, 2]", b"\xff\xfe\x00"):
            with self.subTest(content=content):
                self.tearDown()
                self.setUp()
                self.old_files(tasks, routines)
                (self.dir / "data.json").write_bytes(content)
                with self.assertRaisesRegex(Damaged, "data.json is damaged") as e:
                    self.open()
                self.assertIn("4 tasks, 2 routines", e.exception.offer)
                self.assertEqual((self.dir / "data.json").read_bytes(), content)  # nothing touched until the answer
                with self.assertRaises(Damaged):
                    self.open()                                                   # asked again next time
                e.exception.restore()
                self.assertEqual(self.titles(), ["Done", "From Gym", "Later", "Open"])
                self.assertEqual((self.dir / self.names("data.before*")[0]).read_bytes(), content)

    def test_damaged_data_json_with_no_log(self):
        (self.dir / "data.json").write_text("{")
        with self.assertRaises(Damaged) as e:
            self.open()
        self.assertIsNone(e.exception.restore)
        e.exception.start_empty()
        self.assertEqual(self.titles(), [])

    def test_damaged_log_doesnt_stop_the_move(self):
        self.old_files([Task(title="A")], log=False)
        (self.dir / "lockin_history.db").write_bytes(b"junk" * 500)
        self.assertEqual(self.titles(), ["A"])
        self.assertIn("history wasn't taken in", (self.dir / "lockin_errors.log").read_text())

    def test_interrupted_move_starts_over(self):
        self.old_files([Task(title="A")])
        with mock.patch.object(lockin_history.HistoryLog, "_import", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.open()
        self.assertTrue((self.dir / "data.json").exists() and (self.dir / "lockin_history.db").exists())
        self.assertEqual(self.titles(), ["A"])

    def test_an_older_lockin_left_open(self):
        a = Task(title="A")
        self.old_files([a], log=False)
        self.open().log.close()
        self.old_files([a, Task(title="Added in the old one")], log=False)  # it saves data.json again
        s = self.open()
        self.assertEqual(self.titles(s), ["A", "Added in the old one"])
        self.assertIn("close it. 1 new item", s.log.notice)
        self.assertFalse((self.dir / "data.json").exists())

    def test_broken_characters_from_the_shell(self):
        self.old_files([], log=False)
        (self.dir / "data.json").write_text('{"tasks": [{"title": "caf\\udce9", "id": "x"}]}')
        s = self.open()
        s.add_task("th\udce9")
        self.assertEqual(self.titles(), ["caf?", "th?"])


    def test_odd_entries_all_survive(self):
        (self.dir / "data.json").write_bytes(b"\xef\xbb\xbf" + json.dumps({"tasks": [   # saved by Notepad, with a BOM
            {"title": "A", "id": "x"}, {"title": "B", "id": "x"}, {"title": "C", "id": None}, {"title": "D", "id": [1]},
            {"title": "E", "id": "e", "priority": float("inf"), "routine_id": 5}]}).encode())
        self.assertEqual(self.titles(), ["A", "B", "C", "D", "E"])

    def test_json_too_deep_to_read_is_damage(self):
        (self.dir / "data.json").write_text("[" * 200_000)
        with self.assertRaises(Damaged):
            self.open()


class Trouble(Base):
    def test_content_that_makes_no_sense(self):
        def setup(*sql):
            self.tearDown()
            self.setUp()
            s = self.open()
            s.add_task("A")
            s.add_routine("R", repeat="weekdays")
            s.log.close()
            for q in sql:
                self.sql(q)
        for q in ("UPDATE meta SET value = 'abc' WHERE key = 'schema_version'", "DELETE FROM meta", "DROP TABLE settings",
                  "UPDATE tasks SET title = CAST(x'ff' AS TEXT)", "UPDATE tasks SET id = NULL",
                  "ALTER TABLE tasks RENAME COLUMN notes TO nptes"):
            with self.subTest(damage=q):
                setup(q)
                with self.assertRaises(Damaged):
                    self.open()
        for q in ("INSERT INTO settings VALUES('sort', 'oops')", "UPDATE routines SET repeat = '[]'",
                  "UPDATE tasks SET date = NULL, created_at = NULL, priority = 'x'", "UPDATE tasks SET done_at = 'x'", "UPDATE tasks SET done_at = 5",
                  "INSERT INTO task_days(day, task_id, outcome) VALUES('junk', 'q', 'done')",
                  "UPDATE meta SET value = 'junk' WHERE key IN ('board_day', 'year')"):
            with self.subTest(odd=q):
                setup(q)
                s = self.open()
                s.refresh_day()
                s.history(), s.streak(), s.add_task("B")
                self.assertIn("B", self.titles())

    def test_a_day_that_cant_be_recorded_doesnt_hold_the_board_back(self):
        s = self.open()
        s.refresh_day(TODAY)
        s.add_routine("R")
        with mock.patch.object(s.log, "event", side_effect=sqlite3.IntegrityError("UNIQUE constraint failed")):
            with self.assertRaises(StorageError):
                s.add_task("not this one")      # (only closing the day is let off)
        real = s.log.close_days

        def broken(state, today):
            real(state, today)
            raise sqlite3.IntegrityError("UNIQUE constraint failed")
        tomorrow = TODAY + timedelta(days=1)
        with mock.patch.object(s.log, "close_days", broken):
            s.refresh_day(tomorrow)
        self.assertEqual([t.date for t in s.tasks], [tomorrow.isoformat()])
        self.assertEqual(self.sql("SELECT count(*) FROM task_days"), [(0,)])
        self.assertIn("UNIQUE", (self.dir / "lockin_errors.log").read_text())

    def test_leftovers_of_a_cut_short_copy_are_cleared(self):
        s = self.open()
        s.add_task("A")
        old, new = self.dir / ".lockin.backup-1.tmp", self.dir / ".lockin.backup-2.tmp"
        old.write_text(""), new.write_text("")
        os.utime(old, (1, 1))
        self.sql("UPDATE meta SET value = ? WHERE key = 'backup_day'", AGO(1))
        s.add_task("B")
        self.assertEqual(self.names(".lockin*"), [new.name])

    def test_restoring_the_backup(self):
        s = self.open()
        s.add_task("Yesterday's")
        self.sql("UPDATE meta SET value = ? WHERE key = 'backup_day'", AGO(1))
        s.add_task("First today")   # backed up before this one
        s.add_task("Second today")
        self.damage()
        with self.assertRaisesRegex(Damaged, "lockin.db is damaged") as e:
            self.open()
        self.assertIn("1 task, 0 routines", e.exception.offer)
        self.assertTrue(self.path.read_bytes().startswith(b"this is not"))  # nothing touched until the answer
        e.exception.restore()
        self.assertEqual(self.titles(), ["Yesterday's"])
        self.assertEqual(len(self.names("lockin.damaged-*.db")), 1)

    def test_one_backup_a_day_before_the_first_change(self):
        s = self.open()
        s.add_task("A")
        self.assertEqual(self.names("*backup*"), [])  # a new database has nothing to back up
        for day in (2, 1):
            self.sql("UPDATE meta SET value = ? WHERE key = 'backup_day'", AGO(day))
            s.add_task(f"after {day}")
        self.assertEqual(self.names("*backup*"), ["lockin.backup.db"])
        self.assertEqual(self.sql("SELECT title FROM tasks", path=self.dir / "lockin.backup.db"), [("A",), ("after 2",)])

    def test_a_damaged_database_never_replaces_the_backup(self):
        s = self.open()
        for i in range(300):
            s.tasks.append(Task(title=f"task {i} " + "x" * 100))
        s.save()
        self.sql("UPDATE meta SET value = ? WHERE key = 'backup_day'", AGO(1))
        s.add_task("Backed up before this")
        good = (self.dir / "lockin.backup.db").read_bytes()
        self.sql("UPDATE meta SET value = ? WHERE key = 'backup_day'", AGO(1))
        s.log.close()
        raw = bytearray(self.path.read_bytes())
        raw[8 * 4096:20 * 4096] = os.urandom(12 * 4096)  # the header is fine, the middle isn't
        self.path.write_bytes(raw)
        with self.assertRaises(Damaged):
            self.open().add_task("B")
        self.assertEqual((self.dir / "lockin.backup.db").read_bytes(), good)

    def test_missing_or_emptied_database_isnt_taken_for_a_new_one(self):
        s = self.open()
        s.add_task("A")
        self.sql("UPDATE meta SET value = ? WHERE key = 'backup_day'", AGO(1))
        s.add_task("B")
        for breakit, word in ((self.path.unlink, "missing"), (lambda: self.path.write_bytes(b""), "empty")):
            s.log.close()
            breakit()
            with self.assertRaisesRegex(Damaged, word) as e:
                self.open()
            e.exception.restore()
            self.assertEqual(self.titles(), ["A"])

    def test_no_backup_start_empty(self):
        self.open().add_task("A")
        self.damage()
        with self.assertRaises(Damaged) as e:
            self.open()
        self.assertIsNone(e.exception.restore)
        e.exception.start_empty()
        self.assertEqual(self.titles(), [])
        self.assertEqual(len(self.names("lockin.damaged-*.db")), 1)

    def test_newer_version_is_left_alone(self):
        s = self.open()
        t = s.add_task("A")
        self.sql("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
        with self.assertRaises(NewerVersion):
            self.open()
        with self.assertRaises(NewerVersion):  # upgraded while this one was open
            s.toggle(t.id)
        self.assertEqual(self.sql("SELECT done_at FROM tasks"), [(None,)])

    def test_a_failed_save_changes_nothing(self):
        s = self.open()
        keep = s.add_task("Keep")
        h = History(s)
        h.do("tick", lambda: s.toggle(keep.id))
        events = self.sql("SELECT count(*) FROM events")
        full = sqlite3.OperationalError("database or disk is full")
        for change in (lambda: s.add_task("Lost"), lambda: s.delete_task(keep.id), lambda: s.set_sort("time"),
                       lambda: s.add_routine("R"), h.undo):
            with mock.patch.object(s.log, "event", side_effect=full):
                with self.assertRaisesRegex(StorageError, "Couldn't save: the disk is full"):
                    change()
            self.assertEqual([(t.title, t.done) for t in s.tasks], [("Keep", True)])  # the screen shows what's saved
            self.assertEqual((s.routines, s.settings), ([], {"sort": "priority"}))
        self.assertEqual(self.sql("SELECT count(*) FROM events"), events)
        self.assertEqual(len(h.undos), 1)
        h.undo()                                                                      # works once there's room
        self.assertFalse(self.open().tasks[0].done)

    def test_busy_database(self):
        s = self.open()
        s.add_task("A")
        other = sqlite3.connect(self.path, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        s.log.connect().execute("PRAGMA busy_timeout = 0")
        self.assertEqual(self.titles(), ["A"])        # reading goes on
        with self.assertRaisesRegex(StorageError, "another LockIN is busy"):
            s.add_task("B")
        other.execute("ROLLBACK")
        other.close()
        s.add_task("B")
        self.assertEqual(self.titles(), ["A", "B"])


class Together(Base):
    CODE = ("import sys; sys.path.insert(0, sys.argv[1]); from lockin_core import Store; from pathlib import Path\n"
            "s = Store(Path(sys.argv[2]))\n"
            "for i in range(3): s.add_task(f'{sys.argv[3]}-{i}')")

    def run_all(self, n):
        here = str(Path(__file__).resolve().parent)
        ps = [subprocess.Popen([sys.executable, "-c", self.CODE, here, str(self.path), str(i)]) for i in range(n)]
        self.assertEqual({p.wait() for p in ps}, {0})

    def test_many_processes_adding_at_once(self):
        self.run_all(12)  # from nothing: they also race to make the database
        self.assertEqual(len(self.titles()), 36)
        self.assertEqual(self.sql("SELECT count(*) FROM events WHERE action = 'created'"), [(36,)])
        self.assertFalse((self.dir / "lockin_errors.log").exists())

    def test_many_processes_moving_in_at_once(self):
        (self.dir / "data.json").write_text(json.dumps({"tasks": [snap(Task(title="Old"))]}))
        self.run_all(8)
        self.assertEqual(len(self.titles()), 25)
        self.assertEqual(self.titles().count("Old"), 1)

    def test_direct_changes_dont_undo_another_processs(self):
        a = self.open()
        t = a.add_task("A")
        self.open().update_task(t.id, title="Renamed elsewhere")
        a.tasks.append(Task(title="B"))
        a.save()                          # only its own difference is written
        self.assertEqual(self.titles(), ["B", "Renamed elsewhere"])


if __name__ == "__main__":
    unittest.main()
