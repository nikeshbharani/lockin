"""Run: python3 -m unittest shared/test_lockin_history.py (or from shared/: python3 -m unittest)"""
import json
import random
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from lockin_core import History, Routine, Store, Task
from lockin_history import DB_NAME, HistoryLog

THU = date(2026, 12, 3)
WED = THU - timedelta(days=1)
FRI, SAT, SUN, MON = (THU + timedelta(days=n) for n in range(1, 5))


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "data.json"
        self.store = Store(self.path, source="tui")

    def tearDown(self):
        self.store.log.close()
        if getattr(self, "_db", None):
            self._db.close()
        self.dir.cleanup()

    def db(self):
        if not getattr(self, "_db", None):
            self._db = sqlite3.connect(self.path.parent / DB_NAME)
            self._db.row_factory = sqlite3.Row
        return self._db

    def events(self, entity_id=None):
        sql, args = "SELECT action, source, changes FROM events", ()
        if entity_id:
            sql, args = sql + " WHERE entity_id = ?", (entity_id,)
        return [(r["action"], r["source"]) for r in self.db().execute(sql + " ORDER BY id", args)]

    def task_row(self, tid):
        return self.db().execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone()

    def days(self, day=None):
        sql = "SELECT day, task_id, routine_id, outcome, overdue_days, estimated FROM task_days"
        rows = self.db().execute(sql + (" WHERE day = ?" if day else "") + " ORDER BY day, id",
                                 (day.isoformat(),) if day else ())
        return [tuple(r) for r in rows]


class TaskEvents(Base):
    def test_lifecycle_of_a_task(self):
        t = self.store.add_task("Reply to recruiter", time="18:00", remind=True)
        self.store.update_task(t.id, priority=1, time="17:30")
        self.store.toggle(t.id)
        self.store.toggle(t.id)
        self.store.mark_reminded([t])
        self.store.delete_task(t.id)
        self.assertEqual(self.events(t.id), [("created", "tui"), ("edited", "tui"), ("done", "tui"),
                                             ("undone", "tui"), ("reminded", "tui"), ("deleted", "tui")])
        edit = json.loads(self.db().execute("SELECT changes FROM events WHERE action = 'edited'").fetchone()[0])
        self.assertEqual(edit, {"priority": [2, 1], "time": ["18:00", "17:30"]})  # reminded reset isn't an edit
        row = self.task_row(t.id)
        self.assertEqual((row["title"], row["priority"], row["time"], row["kind"], row["created_via"]),
                         ("Reply to recruiter", 1, "17:30", "task", "tui"))
        self.assertIsNone(row["done_at"])
        self.assertIsNotNone(row["deleted_at"])  # deleted tasks stay in the record

    def test_done_at_is_a_full_timestamp(self):
        t = self.store.add_task("A")
        self.store.toggle(t.id)
        done_at = self.task_row(t.id)["done_at"]
        self.assertRegex(done_at, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")

    def test_undo_restores_and_says_so(self):
        h = History(self.store)
        t = self.store.add_task("A")
        self.store.toggle(t.id)
        h.do("delete", lambda: self.store.delete_task(t.id))
        h.undo()
        self.assertEqual(self.events(t.id)[-2:], [("deleted", "tui"), ("restored", "undo")])
        row = self.task_row(t.id)
        self.assertIsNone(row["deleted_at"])
        self.assertIsNotNone(row["done_at"])  # still done, at the time it was done

    def test_other_processes_changes_are_theirs(self):
        t = self.store.add_task("A")
        other = Store(self.path, source="cli")
        other.update_task(t.id, title="B")
        self.store.toggle(t.id)  # the board reloads first: the rename isn't recorded again as the board's
        self.assertEqual(self.events(t.id), [("created", "tui"), ("edited", "cli"), ("done", "tui")])
        other.log.close()

    def test_settings_and_one_off_events(self):
        self.store.set_sort("time")
        self.store.settings["widget_pos"] = [10, 10]
        self.store.save()
        self.store.record("settings", "reminders", "reminders_off")
        self.store.record("app", "tui", "opened")
        rows = self.db().execute("SELECT entity, entity_id, action, changes FROM events ORDER BY id").fetchall()
        self.assertEqual([tuple(r) for r in rows], [
            ("settings", "sort", "edited", '{"sort": ["priority", "time"]}'),
            ("settings", "reminders", "reminders_off", None),
            ("app", "tui", "opened", None)])

    def test_a_task_saved_while_the_log_was_locked_is_recovered(self):
        blocker = sqlite3.connect(self.path.parent / DB_NAME, isolation_level=None)
        self.store.add_task("Before")                # creates the log
        blocker.execute("BEGIN IMMEDIATE")
        self.store.log.close()
        import lockin_history
        real = lockin_history.HistoryLog._open
        lockin_history.HistoryLog._open = lambda s: (lambda db: (db.execute("PRAGMA busy_timeout = 0"), db)[1])(real(s))
        try:
            lost = self.store.add_task("Saved while locked")
        finally:
            lockin_history.HistoryLog._open = real
        blocker.execute("ROLLBACK")
        blocker.close()
        self.assertEqual(self.events(lost.id), [])   # the log missed it...
        self.store.log.close()
        self.store.add_task("Later")                 # ...and the next save puts it right
        rows = self.db().execute("SELECT action, source, changes FROM events WHERE entity_id = ?", (lost.id,)).fetchall()
        self.assertEqual([(r[0], r[1]) for r in rows], [("created", "system")])
        self.assertTrue(json.loads(rows[0][2])["recovered"])
        self.assertEqual(self.task_row(lost.id)["title"], "Saved while locked")

    def test_a_damaged_log_is_moved_aside(self):
        (self.path.parent / DB_NAME).write_bytes(b"this is not a database" * 100)
        t = self.store.add_task("Recorded anyway")
        self.assertEqual(self.events(t.id), [("created", "tui")])
        self.assertEqual(len(list(self.path.parent.glob("lockin_history.corrupt-*.db"))), 1)

    def test_a_broken_log_never_breaks_saving(self):
        (self.path.parent / DB_NAME).mkdir()  # can't be opened as a database
        self.store.add_task("Still saved")
        self.assertEqual([t.title for t in Store(self.path).tasks], ["Still saved"])
        self.assertTrue((self.path.parent / "lockin_history_errors.log").read_text())


class Routines(Base):
    def test_routine_events_and_its_tasks(self):
        r = self.store.add_routine("LeetCode", repeat="daily", time="07:00")
        self.store.update_routine(r.id, active=False)
        self.store.update_routine(r.id, active=True)
        self.store.update_routine(r.id, title="Two LeetCode problems")
        self.store.delete_routine(r.id)
        self.assertEqual([a for a, _ in self.events(r.id)], ["created", "paused", "resumed", "edited", "deleted"])
        tasks = self.db().execute("SELECT kind, created_via, routine_id FROM tasks").fetchall()
        self.assertTrue(tasks and all(tuple(t) == ("routine", "routine", r.id) for t in tasks))
        created = self.db().execute("SELECT source FROM events WHERE entity = 'task' AND action = 'created'")
        self.assertEqual({row[0] for row in created}, {"system"})  # put there by LockIN, not typed in
        rule = self.db().execute("SELECT repeat FROM routines").fetchone()[0]
        self.assertEqual(json.loads(rule), {"repeat": "daily"})


class DayClose(Base):
    """These tests move the board day by hand, so they set routines up directly: add_routine() and
    update_routine() also refresh the board for the real today, which would close the test days early."""

    def setUp(self):
        super().setUp()
        self.store.refresh_day(THU)  # recording starts on Thursday

    def routine(self, title, **kw):
        r = Routine(title=title, created="2026-12-01T09:00:00", **kw)
        self.store.routines.append(r)
        self.store.save()
        return r

    def test_what_happened_on_a_day(self):
        r = self.routine("LeetCode", repeat="daily")
        p = self.routine("Gym", repeat="days", days=[3, 4], active=False)  # paused on Thursday
        self.store.refresh_day(THU)
        done = self.store.add_task("Done today", date=THU.isoformat())
        self.store.toggle(done.id)
        late = self.store.add_task("From Tuesday", date="2026-12-01")
        open_ = self.store.add_task("Left open", date=THU.isoformat())
        later = self.store.add_task("Next week", date="2026-12-10")
        # tick on Thursday: done_on is the real date, so pin it to the day being tested
        self.store.update_task(done.id, done_on=THU.isoformat())
        leet = next(t for t in self.store.tasks if t.routine_id == r.id)
        self.store.refresh_day(FRI)
        self.assertEqual(sorted(self.days(THU), key=lambda x: x[3]), sorted([
            ("2026-12-03", leet.id, r.id, "missed", 0, 0),
            ("2026-12-03", done.id, None, "done", 0, 0),
            ("2026-12-03", late.id, None, "carried", 2, 0),
            ("2026-12-03", open_.id, None, "carried", 0, 0),
            ("2026-12-03", None, p.id, "paused", 0, 0),
        ], key=lambda x: x[3]))
        self.assertNotIn(later.id, [d[1] for d in self.days()])
        self.assertEqual(self.events(leet.id)[-1], ("missed", "system"))  # not "deleted"
        self.assertIsNone(self.task_row(leet.id)["deleted_at"])

    def test_days_nobody_ran_lockin_are_estimated(self):
        r = self.routine("LeetCode", repeat="weekdays")
        task = self.store.add_task("Plan trip", date=THU.isoformat())
        self.store.refresh_day(MON)  # laptop off Friday to Sunday
        fri, sat = self.days(FRI), self.days(SAT)
        self.assertIn(("2026-12-04", None, r.id, "missed", 0, 1), fri)
        self.assertIn(("2026-12-04", task.id, None, "carried", 1, 1), fri)
        self.assertEqual(sat, [("2026-12-05", task.id, None, "carried", 2, 1)])  # no LeetCode on weekends

    def test_closing_happens_once_across_processes(self):
        self.store.add_task("Open", date=THU.isoformat())
        other = Store(self.path, source="timer")
        other.refresh_day(FRI)
        self.store.refresh_day(FRI)
        self.assertEqual(len(self.days(THU)), 1)
        self.assertEqual([a for a, _ in self.events() if a == "carried"], ["carried"])
        other.log.close()

    def test_tidying_old_done_tasks_is_not_deleting(self):
        t = self.store.add_task("Long done", date=THU.isoformat())
        self.store.update_task(t.id, done=True, done_on=THU.isoformat())
        self.store.refresh_day(THU + timedelta(days=40))
        self.assertNotIn(t.id, [x.id for x in self.store.tasks])
        self.assertNotIn("deleted", [a for a, _ in self.events(t.id)])


    def test_clock_going_back_does_not_stop_recording(self):
        self.store.add_task("Open since Thursday", date=THU.isoformat())
        self.store.refresh_day(date(2030, 1, 1))     # clock jumped ahead once: the days before it are estimated
        self.store.refresh_day(FRI)                  # and was put right: those guesses go
        self.assertEqual(self.db().execute("SELECT count(*) FROM task_days WHERE day > ?", (FRI.isoformat(),)).fetchone()[0], 0)
        self.store.add_task("Open", date=FRI.isoformat())
        self.store.refresh_day(SAT)
        self.assertEqual([d[3] for d in self.days(FRI)], ["carried", "carried"])  # both open tasks, seen on Friday
        self.assertEqual({d[5] for d in self.days(FRI)}, {0})

    def test_a_day_seen_replaces_its_estimate(self):
        t = self.store.add_task("Open", date=THU.isoformat())
        self.store.refresh_day(SUN)                  # Fri and Sat estimated
        self.store.refresh_day(SAT)                  # the clock goes back to Saturday...
        self.store.update_task(t.id, done=True, done_on=SAT.isoformat())
        self.store.refresh_day(SUN)                  # ...and Saturday is really seen
        self.assertEqual(self.days(SAT), [("2026-12-05", t.id, None, "done", 2, 0)])
        self.store.refresh_day(SAT)
        self.store.refresh_day(MON)                  # an estimate never overwrites what was seen
        self.assertEqual(self.days(SAT)[0][3:], ("done", 2, 0))

    def test_a_day_happening_twice(self):
        """Flying west after midnight: Thursday closes, then it's Thursday again for a while."""
        r = self.routine("Meditate", repeat="daily")
        self.store.refresh_day(THU)
        report = self.store.add_task("Write report", date=THU.isoformat())
        self.store.refresh_day(FRI)                 # midnight where the flight left
        self.store.refresh_day(THU)                 # landed: Thursday again
        copies = [t for t in self.store.tasks if t.routine_id == r.id]
        self.store.update_task(report.id, done=True, done_on=THU.isoformat())
        self.store.refresh_day(FRI)                 # Thursday closes a second time
        self.store.refresh_day(FRI)
        thu = {(d[1] or d[2]): d[3] for d in self.days(THU)}
        self.assertEqual(thu, {report.id: "done", next(d[1] for d in self.days(THU) if d[2] == r.id): "missed"})
        self.assertEqual(len([d for d in self.days(THU) if d[2] == r.id]), 1)   # one outcome for the routine
        fri_copies = [t for t in self.store.tasks if t.routine_id == r.id and t.date == FRI.isoformat()]
        self.assertEqual(len(fri_copies), 1)        # and no second copy on the board
        actions = [a for a, _ in self.events() if a in ("carried", "missed")]
        self.assertEqual(sorted(actions), ["carried", "missed"])  # nothing recorded twice
        self.assertTrue(copies)

    def test_nothing_to_close_takes_no_write_lock(self):
        self.store.refresh_day(THU)
        blocker = sqlite3.connect(self.path.parent / DB_NAME, timeout=0)
        blocker.execute("BEGIN IMMEDIATE")           # another process is writing
        self.store.log.close()
        self.store.log._db = None
        self.store.refresh_day(THU)                  # same day: must not wait for (or need) the lock
        self.assertFalse((self.path.parent / "lockin_history_errors.log").exists())
        blocker.execute("ROLLBACK")
        blocker.close()

    def test_routine_changes_say_why_its_task_went(self):
        r = self.routine("LeetCode", repeat="daily")
        self.store.refresh_day(date.today())         # the routine methods work on the real today
        task = next(t for t in self.store.tasks if t.routine_id == r.id)
        self.store.update_routine(r.id, active=False)
        rows = self.db().execute("SELECT action, changes FROM events WHERE entity_id = ?", (task.id,)).fetchall()
        self.assertEqual(tuple(rows[-1]), ("deleted", '{"reason": "routine paused"}'))
        self.store.update_routine(r.id, active=True)
        again = next(t for t in self.store.tasks if t.routine_id == r.id)
        self.store.delete_routine(r.id)
        last = self.db().execute("SELECT changes FROM events WHERE entity_id = ? ORDER BY id DESC", (again.id,))
        self.assertEqual(last.fetchone()[0], '{"reason": "routine deleted"}')


class FirstRun(unittest.TestCase):
    def test_existing_data_is_taken_in(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "data.json"
            old = Store(path)
            old.log.path = Path(d) / "elsewhere.db"  # pretend: an install from before the history log
            old.log.errors = Path(d) / "x.log"
            old.routines.append(Routine(title="LeetCode", created="2026-11-01T08:00:00"))
            old.tasks.append(Task(title="Old done", date="2026-11-20", done=True, done_on="2026-11-21",
                                  created="2026-11-19T10:00:00"))
            old.tasks.append(Task(title="Open", date="2026-12-01"))
            old.save()
            old.log.close()
            s = Store(path, source="cli")
            s.refresh_day(THU)
            db = sqlite3.connect(Path(d) / DB_NAME)
            rows = db.execute("SELECT title, created_via, done_at FROM tasks WHERE kind = 'task' ORDER BY title").fetchall()
            self.assertEqual(rows, [("Old done", "import", "2026-11-21"), ("Open", "import", None)])
            self.assertEqual(db.execute("SELECT day, outcome FROM task_days").fetchall(), [("2026-11-21", "done")])
            meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
            self.assertEqual((meta["recording_since"], meta["board_day"]), ("2026-12-03", "2026-12-03"))
            self.assertEqual(meta["schema_version"], "1")
            db.close()
            s.log.close()


class YearAndExport(Base):
    def test_backup_includes_the_last_day_of_the_year(self):
        self.store.refresh_day(date(2026, 12, 31))
        self.store.add_task("New Year's Eve", date="2026-12-31")
        self.store.refresh_day(date(2027, 1, 1))
        backup = sqlite3.connect(self.path.parent / "lockin_history-2026.db")
        self.assertEqual(backup.execute("SELECT day, outcome FROM task_days").fetchall(), [("2026-12-31", "carried")])
        self.assertEqual(backup.execute("SELECT value FROM meta WHERE key = 'year'").fetchone(), ("2026",))
        backup.close()

    def test_yearly_backup_copy(self):
        self.store.add_task("Last year's task")
        log = self.store.log
        log.yearly_backup(date(2026, 6, 1))           # same year: nothing
        copy = log.yearly_backup(date(2027, 1, 1))
        self.assertEqual(copy.name, "lockin_history-2026.db")
        backup = sqlite3.connect(copy)
        self.assertEqual(backup.execute("SELECT title FROM tasks").fetchall(), [("Last year's task",)])
        backup.close()
        self.assertIsNone(log.yearly_backup(date(2027, 3, 1)))  # once a year

    def test_export(self):
        t = self.store.add_task("A")
        self.store.toggle(t.id)
        out = self.store.log.export()
        self.assertEqual(set(out), {"meta", "events", "tasks", "routines", "goals", "task_days"})
        self.assertEqual([e["action"] for e in out["events"]], ["created", "done"])
        self.assertEqual(self.store.log.export(year=1999)["events"], [])
        files = self.store.log.export_csv(Path(self.dir.name) / "csv")
        self.assertEqual(len(files), 6)
        self.assertTrue((Path(self.dir.name) / "csv" / "tasks.csv").read_text().startswith("id,title"))


class HistoryView(Base):
    """Store.history(): what the History list shows. Past days from the log, today from the board."""

    def setUp(self):
        super().setUp()
        self.store.refresh_day(THU)  # recording starts on Thursday

    def routine(self, title, **kw):
        r = Routine(title=title, created="2026-12-01T09:00:00", **kw)
        self.store.routines.append(r)
        self.store.save()
        return r

    def tick(self, t, on):
        self.store.update_task(t.id, done=True, done_on=on.isoformat())

    def day(self, history, d):
        return next(r for r in history if r.day == d)

    def test_x_of_y_with_what_was_missed(self):
        self.routine("LeetCode", repeat="daily", priority=1)
        self.routine("Gym", repeat="days", days=[3], active=False)       # paused: not part of the day
        self.store.refresh_day(THU)
        done = self.store.add_task("Reply", date=THU.isoformat(), time="18:00")
        self.tick(done, THU)
        self.store.add_task("Plan trip", date=THU.isoformat(), priority=3)
        self.store.refresh_day(FRI)
        thu = self.day(self.store.history(FRI), THU)
        self.assertEqual((thu.done, thu.total, thu.estimated, thu.today), (1, 3, False, False))
        self.assertEqual([(e.title, e.outcome, e.routine) for e in thu.entries],
                         [("Reply", "done", False), ("LeetCode", "missed", True), ("Plan trip", "carried", False)])
        self.assertEqual(thu.entries[0].time, "18:00")

    def test_today_counts_so_far_and_lists_only_what_is_done(self):
        a = self.store.add_task("A", date=FRI.isoformat())
        self.store.add_task("B", date=FRI.isoformat())
        self.store.refresh_day(FRI)
        self.store.toggle(a.id)
        self.store.update_task(a.id, done_on=FRI.isoformat())
        fri = self.store.history(FRI)[0]
        self.assertEqual((fri.day, fri.today, fri.done, fri.total, [e.title for e in fri.entries]),
                         (FRI, True, 1, 2, ["A"]))

    def test_days_laptop_was_off_are_marked_estimated(self):
        self.routine("LeetCode", repeat="daily")
        self.store.refresh_day(SUN)                                        # Fri and Sat not seen
        sat = self.day(self.store.history(SUN), SAT)
        self.assertEqual((sat.done, sat.total, sat.estimated), (0, 1, True))
        self.assertEqual((sat.entries[0].outcome, sat.entries[0].task_id), ("missed", None))

    def test_before_recording_only_done_counts(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "data.json"
            old = Store(path)
            old.log.path = Path(d) / "elsewhere.db"                    # an install from before the log
            old.tasks.append(Task(title="Done before", date="2026-12-01", done=True, done_on="2026-12-02"))
            old.save()
            old.log.close()
            s = Store(path)
            s.refresh_day(THU)                                         # recording starts: the task is imported
            rec = self.day(s.history(THU), date(2026, 12, 2))
            self.assertEqual((rec.done, rec.total, [e.title for e in rec.entries]), (1, None, ["Done before"]))
            s.log.close()

    def test_last_30_days_only(self):
        for back in (30, 29):
            d = MON + timedelta(days=30) - timedelta(days=back)
            self.store.refresh_day(d)
            t = self.store.add_task(f"{back} days ago", date=d.isoformat())
            self.tick(t, d)
        today = MON + timedelta(days=30)
        self.store.refresh_day(today)
        titles = [e.title for r in self.store.history(today) for e in r.entries if e.outcome == "done"]
        self.assertEqual(titles, ["29 days ago"])

    def test_a_day_with_only_paused_routines_is_left_out(self):
        self.routine("Gym", repeat="daily", active=False)
        self.store.refresh_day(SAT)
        self.assertEqual([r.day for r in self.store.history(SAT) if r.entries], [])

    def test_unreadable_log_falls_back_to_the_board(self):
        t = self.store.add_task("Done Thursday", date=THU.isoformat())
        self.tick(t, THU)
        self.store.log.close()
        (self.path.parent / DB_NAME).unlink()
        (self.path.parent / DB_NAME).mkdir()                            # can't be opened as a database
        thu = self.day(self.store.history(FRI), THU)
        self.assertEqual((thu.done, thu.total, [e.title for e in thu.entries]), (1, None, ["Done Thursday"]))
        self.assertTrue((self.path.parent / "lockin_history_errors.log").exists())

    def test_streak_counts_logged_days(self):
        for d in (THU, FRI, SAT):
            self.store.refresh_day(d)
            t = self.store.add_task(f"on {d}", date=d.isoformat())
            self.tick(t, d)
        self.store.refresh_day(SUN)
        self.assertEqual(self.store.streak(SUN), 3)                      # nothing yet today: still counts
        self.assertEqual(self.store.streak(SUN + timedelta(days=2)), 0)

    def test_old_done_tasks_without_done_on_use_their_date(self):
        self.store.tasks.append(Task(title="Legacy", date=WED.isoformat(), done=True))
        self.store.save()
        self.store.log.close()
        (self.path.parent / DB_NAME).unlink()
        (self.path.parent / DB_NAME).mkdir()
        self.assertEqual([r.day for r in self.store.history(THU) if not r.today], [WED])


class RandomUse(unittest.TestCase):
    """40 days of random use by the board and the timer at once. After each day closes, the history
    log must agree with data.json and with what was on that day's board."""

    def run_days(self, seed):
        rnd = random.Random(seed)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "data.json"
            board, timer = Store(path, source="tui"), Store(path, source="timer")
            day = date(2026, 3, 1)
            board.refresh_day(day)
            for _ in range(40):
                for _ in range(rnd.randint(0, 8)):
                    s = rnd.choice([board, timer, board])
                    s.reload_if_changed()
                    tasks, op = s.tasks, rnd.random()
                    if op < .3 or not tasks:
                        s.add_task(f"t{rnd.randint(0, 999)}", date=(day + timedelta(days=rnd.choice([0, 0, 1, 3]))).isoformat(),
                                   time=rnd.choice([None, "09:00"]), remind=rnd.random() < .3)
                    elif op < .55:
                        t = rnd.choice(tasks)
                        s.update_task(t.id, done=not t.done, done_on=None if t.done else day.isoformat())
                    elif op < .65:
                        s.update_task(rnd.choice(tasks).id, date=(day + timedelta(days=rnd.randint(0, 2))).isoformat())
                    elif op < .72:
                        s.delete_task(rnd.choice(tasks).id)
                    elif op < .78:
                        s.mark_reminded([rnd.choice(tasks)])
                    elif op < .88:
                        s.routines.append(Routine(title=f"r{rnd.randint(0, 99)}", repeat=rnd.choice(["daily", "weekdays", "weekends"]),
                                                  created=f"{day.isoformat()}T08:00:00"))
                        s.save()
                    elif s.routines:
                        r = rnd.choice(s.routines)
                        if rnd.random() < .5:
                            r.active = not r.active
                        else:
                            s.routines.remove(r)
                        s.save()
                before = Store(path)
                before.log.close()
                board_tasks = {t.id: t for t in before.tasks
                               if (t.done and t.done_on == day.isoformat()) or (not t.done and t.date <= day.isoformat())}
                day += timedelta(days=rnd.choice([1, 1, 1, 3]))  # sometimes the laptop is off for two days
                rnd.choice([board, timer]).refresh_day(day)
                self.check(path, board_tasks, (day - timedelta(days=1)).isoformat())
            board.log.close()
            timer.log.close()

    def check(self, path, board_tasks, last_closed):
        db = sqlite3.connect(path.parent / DB_NAME)
        try:
            self.assertFalse((path.parent / "lockin_history_errors.log").exists())
            now = Store(path)
            now.log.close()
            rows = {r[0]: r for r in db.execute("SELECT id, done_at, deleted_at FROM tasks")}
            for t in now.tasks:  # everything on the board is in the record, current and not deleted
                self.assertIn(t.id, rows)
                self.assertIsNone(rows[t.id][2])
                self.assertEqual(t.done, rows[t.id][1] is not None, t)
            routines = dict(db.execute("SELECT id, active FROM routines WHERE deleted_at IS NULL"))
            self.assertEqual(routines, {r.id: int(r.active) for r in now.routines})
            self.assertEqual(db.execute("SELECT value FROM meta WHERE key = 'board_day'").fetchone()[0],
                             (date.fromisoformat(last_closed) + timedelta(days=1)).isoformat())
            # the day that just closed: every task on its board has exactly one row saying what became of it
            observed = db.execute("SELECT task_id, outcome FROM task_days WHERE estimated = 0 AND task_id IS NOT NULL"
                                  " AND day = (SELECT MAX(day) FROM task_days WHERE estimated = 0)").fetchall()
            if board_tasks:
                self.assertTrue(observed)
                got = dict(observed)
                self.assertEqual(set(got), set(board_tasks))  # nothing missing, nothing extra
                for tid, t in board_tasks.items():
                    want = "done" if t.done else "missed" if t.routine_id else "carried"
                    self.assertEqual(got.get(tid), want, t)
            firsts = db.execute("SELECT e.action FROM events e WHERE e.entity = 'task' AND e.id ="
                                " (SELECT MIN(id) FROM events WHERE entity_id = e.entity_id)").fetchall()
            self.assertEqual(bool(firsts), bool(rows))
            if rows:  # (a quiet first day has no tasks yet)
                self.assertEqual({a for (a,) in firsts}, {"created"})  # every task's story starts with its creation
        finally:
            db.close()

    def test_random_use(self):
        for seed in range(12):
            with self.subTest(seed=seed):
                self.run_days(seed)


if __name__ == "__main__":
    unittest.main()
