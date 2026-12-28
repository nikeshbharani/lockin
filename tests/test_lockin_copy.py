"""Saving and loading a copy of everything. Run: python3 -m unittest tests.test_lockin_copy"""
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import lockin_copy
from lockin_copy import Exists, here, latest, load_copy, new_name, read_copy, save_copy, typed_path
from lockin_core import Store
from lockin_db import SCHEMA_VERSION, StorageError

ROOT = Path(__file__).resolve().parent.parent


class Copies(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="lockin-copy-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.old, self.new = self.store("old"), self.store("new")
        self.old.add_task("Write report", time="09:00", remind=True)
        self.old.toggle(self.old.add_task("Sent").id)
        self.old.add_routine("Gym", repeat="daily")
        self.old.refresh_day()
        g = self.old.add_goal("Learn Rust")
        self.old.add_step(g.id, "Read chapter 1")
        self.old.set_setting("sort", "time")

    def store(self, name):
        s = Store(self.dir / name / "lockin.db")
        self.addCleanup(s.log.close)
        return s

    def files(self, name="new"):
        return sorted(p.name for p in (self.dir / name).iterdir())

    @staticmethod
    def dump(path):
        db = sqlite3.connect(path)
        try:
            return {t: sorted(map(repr, db.execute(f"SELECT * FROM {t}"))) for t in
                    ("tasks", "routines", "goals", "settings", "task_days")}
        finally:
            db.close()

    def refused(self, path, text):
        before, files = self.dump(self.new.path), self.files()
        for act in (read_copy, load_copy):
            with self.assertRaises(ValueError) as e:
                act(self.new, path)
            self.assertIn(text, str(e.exception))
        self.assertEqual(self.dump(self.new.path), before)
        self.assertEqual(self.files(), files)  # nothing left behind either

    # ---------- there and back ----------
    def test_everything_arrives(self):
        p = save_copy(self.old, self.dir)
        self.assertEqual(p.name, f"lockin-{date.today().isoformat()}.db")
        self.assertEqual(self.dump(p), self.dump(self.old.path))
        self.assertIsNone(load_copy(self.new, p))                 # nothing was here to keep
        self.assertEqual(self.dump(self.new.path), self.dump(self.old.path))
        self.assertEqual([t.title for t in self.new.tasks], [t.title for t in self.old.tasks])
        self.assertEqual(self.new.settings["sort"], "time")
        self.assertEqual(self.dump(self.new.log.backup), self.dump(self.old.path))  # not of the board before
        self.new.add_task("Goes on")
        self.assertEqual(self.files(), ["lockin.backup.db", "lockin.db"])

    def test_what_was_here_is_kept_and_can_be_loaded_back(self):
        self.new.add_task("Mine")
        before = self.dump(self.new.path)
        kept = load_copy(self.new, save_copy(self.old, self.dir))
        self.assertEqual(self.dump(kept), before)
        self.assertNotIn("Mine", [t.title for t in self.new.tasks])
        load_copy(self.new, kept)
        self.assertEqual([t.title for t in self.new.tasks], ["Mine"])

    def test_what_is_in_a_copy(self):
        c = read_copy(self.new, save_copy(self.old, self.dir))
        self.assertRegex(c.what, r"^\d tasks · 1 routine · 1 goal$")
        self.assertRegex(c.last, rf"^{date.today().day} \w{{3}} {date.today().year}, \d\d:\d\d$")
        self.assertEqual((here(self.new).what, here(self.new).last), ("0 tasks · 0 routines", ""))

    def test_other_open_lockins_see_it_and_can_go_on(self):
        other = Store(self.new.path)
        self.addCleanup(other.log.close)
        load_copy(self.new, save_copy(self.old, self.dir))
        self.assertTrue(other.reload_if_changed())
        other.add_task("From the other one")
        self.new.reload_if_changed()
        self.assertIn("From the other one", [t.title for t in self.new.tasks])
        self.assertIn("Write report", [t.title for t in self.new.tasks])

    def test_saving_while_another_process_writes(self):
        code = ("import sys; sys.path.insert(0, 'shared')\nfrom lockin_core import Store\nfrom pathlib import Path\n"
                f"s = Store(Path({str(self.old.path)!r}))\nfor i in range(40): s.add_task(f'w{{i}}')")
        writer = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT)
        n = 0
        while writer.poll() is None or not n:
            p = save_copy(self.old, self.dir / "busy.db", replace=True)
            self.assertIn("tasks", read_copy(self.new, p).what)
            n += 1
        self.assertEqual(writer.returncode, 0)

    # ---------- what can't be loaded ----------
    def test_files_that_are_not_copies(self):
        p = self.dir / "x.db"
        self.refused(p, "There's no file x.db")
        self.refused(self.dir, "is a folder")
        for data in (b"", b"hello", b"SQLite format 3\0" + b"\xff" * 5000):
            p.write_bytes(data)
            self.refused(p, "isn't a LockIN copy" if len(data) < 99 else "damaged")
        p.unlink()
        for sql in ("CREATE TABLE notes(a)", "CREATE TABLE meta(key, value)"):
            db = sqlite3.connect(p)
            db.execute(sql)
            db.close()
            self.refused(p, "isn't a LockIN copy")
        self.refused(self.new.path, "using now")

    def test_damaged_and_newer_copies(self):
        good = save_copy(self.old, self.dir).read_bytes()
        p = self.dir / "bad.db"
        for data in (good[: len(good) // 2], good[:4096] + b"\x55" * 8192 + good[12288:]):
            p.write_bytes(data)
            self.refused(p, "damaged")
        p.write_bytes(good)
        db = sqlite3.connect(p)
        with db:
            db.execute("ALTER TABLE tasks DROP COLUMN title") if sqlite3.sqlite_version_info >= (3, 35) else None
        self.refused(p, "damaged") if sqlite3.sqlite_version_info >= (3, 35) else None
        db.close()
        p.write_bytes(good)
        db = sqlite3.connect(p)
        with db:
            db.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION + 1),))
        db.close()
        self.refused(p, "newer LockIN")

    def test_an_older_copy_is_brought_up_and_the_file_left_alone(self):
        p = save_copy(self.old, self.dir)
        db = sqlite3.connect(p)
        with db:
            db.execute("DELETE FROM goals")
            for c in ("priority", "time", "remind", "start", "repeat", "times", "planned_end", "skipped_on"):
                db.execute(f"ALTER TABLE goals DROP COLUMN {c}")
            db.execute("UPDATE meta SET value = '2' WHERE key = 'schema_version'")
        db.close()
        was = p.read_bytes()
        load_copy(self.new, p)
        self.assertEqual(p.read_bytes(), was)
        self.assertEqual(self.new.log.meta(self.new.log.connect(), "schema_version"), str(SCHEMA_VERSION))
        self.new.add_goal("New one")

    def test_a_copy_another_tool_left_in_wal_mode(self):
        p = save_copy(self.old, self.dir)
        db = sqlite3.connect(p)
        db.execute("PRAGMA journal_mode = WAL")
        db.close()
        load_copy(self.new, p)
        self.assertEqual(self.new.log.connect().execute("PRAGMA journal_mode").fetchone()[0], "delete")
        self.assertIn("Write report", [t.title for t in self.new.tasks])

    def test_when_it_cannot_be_written_nothing_changes(self):
        self.new.add_task("Mine")
        p, before = save_copy(self.old, self.dir), self.dump(self.new.path)
        with mock.patch.object(lockin_copy, "BUSY_SECONDS", 0.2):
            other = sqlite3.connect(self.new.path, isolation_level=None)
            other.execute("BEGIN IMMEDIATE")
            with self.assertRaisesRegex(StorageError, "busy"):
                load_copy(self.new, p)
            other.execute("ROLLBACK")
            other.close()
        with mock.patch.object(self.new.log, "_copy_to", side_effect=OSError(28, "No space left on device")):
            with self.assertRaisesRegex(StorageError, "nothing was loaded: No space"):
                load_copy(self.new, p)
        self.assertEqual(self.dump(self.new.path), before)
        self.assertEqual([f for f in self.files() if "before" in f or "tmp" in f], [])
        self.new.add_task("Still works")

    # ---------- where it's saved ----------
    def test_where_it_can_be_saved(self):
        first = save_copy(self.old, self.dir)
        self.assertEqual(save_copy(self.old, self.dir).name, first.stem + "-2.db")  # a folder: never over another
        self.assertEqual(save_copy(self.old, self.dir / "mine").name, "mine.db")
        with self.assertRaises(Exists):
            save_copy(self.old, first)
        save_copy(self.old, first, replace=True)
        notes = self.dir / "notes.db"
        notes.write_text("precious")
        with self.assertRaisesRegex(ValueError, "some other file"):
            save_copy(self.old, notes, replace=True)
        self.assertEqual(notes.read_text(), "precious")
        with self.assertRaisesRegex(ValueError, "no folder"):
            save_copy(self.old, self.dir / "nowhere" / "a.db")
        for name in ("lockin.db", "lockin.backup.db", "lockin-2026.db"):
            with self.assertRaisesRegex(ValueError, "its own files"):
                save_copy(self.old, self.old.path.with_name(name), replace=True)
        if hasattr(os, "geteuid") and os.geteuid():
            locked = self.dir / "locked"
            locked.mkdir()
            locked.chmod(0o500)
            with self.assertRaisesRegex(ValueError, "Couldn't save it there"):
                save_copy(self.old, locked / "a.db")
            locked.chmod(0o700)

    def test_typed_paths(self):
        home = Path.home()
        for text, want in (("~/a.db", home / "a.db"), ("  '/tmp/a b.db' ", Path("/tmp/a b.db")), ('"/tmp/a.db"', Path("/tmp/a.db")),
                           (r"/tmp/a\ b\'s.db", Path("/tmp/a b's.db")), ("file:///tmp/a%20b.db", Path("/tmp/a b.db")),
                           ("a.db", Path.cwd() / "a.db"), ("/tmp/x/../a.db", Path("/tmp/a.db"))):
            self.assertEqual(typed_path(text), want, text)
        for text in ("", "  ", "''", "a\0b", "~nobody-here/a.db"):
            with self.assertRaises(ValueError):
                typed_path(text)

    def test_the_suggested_copy_is_the_newest(self):
        for i, name in enumerate(("lockin-2026-01-02.db", "lockin-2026-01-01-3.db", "lockin.db", "lockin-2026.db", "other.db")):
            (self.dir / name).touch()
            os.utime(self.dir / name, (1000 + i, 1000 + i))
        self.assertEqual(latest([self.dir, self.dir / "nowhere"]).name, "lockin-2026-01-01-3.db")
        self.assertIsNone(latest([self.dir / "old"]))
        self.assertEqual(new_name(self.dir / "nowhere").parent, self.dir / "nowhere")


if __name__ == "__main__":
    unittest.main()
