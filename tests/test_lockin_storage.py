"""Run from the repo's folder: python3 -m unittest tests.test_lockin_storage

lockin.db itself: damage and restoring, backups, several processes, saves that fail."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from lockin_core import History, Store, Task
from lockin_db import Damaged, NewerVersion, StorageError
from tests import SHARED, close_databases

TODAY = date.today()
TS = TODAY.isoformat()
AGO = lambda n: (TODAY - timedelta(days=n)).isoformat()  # noqa: E731

class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "lockin.db"
        self.stores = []

    def tearDown(self):
        close_databases()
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
        self.assertIn("UNIQUE", (self.dir / "lockin_errors.log").read_text(encoding="utf-8"))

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
            close_databases()  # every store this test opened, or Windows won't let the file be replaced
            breakit()
            with self.assertRaisesRegex(Damaged, word) as e:
                self.open()
            e.exception.restore()
            self.assertEqual(self.titles(), ["A"])

    def test_saving_works_again_once_the_file_is_writable(self):
        """A sync or backup tool can make lockin.db read-only for a moment. The open app must save again
        afterwards, not keep the read-only connection SQLite gave it."""
        import stat
        s = self.open()
        s.add_task("A")
        s.log.close()
        os.chmod(self.path, stat.S_IREAD)
        try:
            if os.access(self.path, os.W_OK):
                self.skipTest("can't make the file read-only here (running as root?)")
            with self.assertRaisesRegex(StorageError, "read-only"):
                s.add_task("B")
            s.history()  # the window redraws meanwhile: reading opens the file again, still read-only
        finally:
            os.chmod(self.path, stat.S_IREAD | stat.S_IWRITE)
        s.add_task("C")
        self.assertEqual(self.titles(), ["A", "C"])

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
        ps = [subprocess.Popen([sys.executable, "-c", self.CODE, str(SHARED), str(self.path), str(i)]) for i in range(n)]
        self.assertEqual({p.wait() for p in ps}, {0})

    def test_many_processes_adding_at_once(self):
        self.run_all(12)  # from nothing: they also race to make the database
        self.assertEqual(len(self.titles()), 36)
        self.assertEqual(self.sql("SELECT count(*) FROM events WHERE action = 'created'"), [(36,)])
        self.assertFalse((self.dir / "lockin_errors.log").exists())

    def test_direct_changes_dont_undo_another_processs(self):
        a = self.open()
        t = a.add_task("A")
        self.open().update_task(t.id, title="Renamed elsewhere")
        a.tasks.append(Task(title="B"))
        a.save()                          # only its own difference is written
        self.assertEqual(self.titles(), ["B", "Renamed elsewhere"])


if __name__ == "__main__":
    unittest.main()
