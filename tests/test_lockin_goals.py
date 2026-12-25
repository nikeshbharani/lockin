"""Run from the repo's folder: python3 -m unittest tests.test_lockin_goals"""
import os
import random
import sqlite3
import tempfile
import unittest
from datetime import date as real_date
from datetime import datetime as real_datetime
from datetime import timedelta
from pathlib import Path
from unittest import mock

import lockin_core
import lockin_dates
import lockin_db
import lockin_goals
from lockin_core import History, Store
from lockin_insights import Insights
from lockin_db import SCHEMA, SCHEMA_VERSION
from lockin_goals import MAX_LEVELS, cannot_tick, pace_text, step_text
from tests import close_databases

MON = real_date(2026, 12, 7)


def day(n: int) -> str:
    """The date n days after Monday the 7th."""
    return (MON + timedelta(days=n)).isoformat()


class Clock(unittest.TestCase):
    """LockIN's today is Monday 7 December until go(n) moves it to n days later."""

    def setUp(self):
        test = self
        self.now = MON

        class date(real_date):
            @classmethod
            def today(cls):
                return cls(test.now.year, test.now.month, test.now.day)

        class datetime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                n = test.now
                return cls(n.year, n.month, n.day, 12, tzinfo=tz)

        for module in (lockin_core, lockin_dates, lockin_db, lockin_goals):
            for name, fake in (("date", date), ("datetime", datetime)):
                if hasattr(module, name):
                    p = mock.patch.object(module, name, fake)
                    p.start()
                    self.addCleanup(p.stop)
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "lockin.db"
        self.st = Store(self.path, source="tui")
        self.st.refresh_day()
        self.undo = History(self.st)

    def tearDown(self):
        close_databases()
        self.dir.cleanup()

    def go(self, n: int) -> None:
        self.now = MON + timedelta(days=n)
        self.st.refresh_day()

    def goal(self, *steps, **kw):
        g = self.st.add_goal("Learn Rust", **kw)
        return g, [self.st.add_step(g.id, s) if isinstance(s, str) else self.st.add_step(g.id, **s) for s in steps]

    def today(self) -> list[str]:
        """What's still to do from goals, on Today."""
        return [t.title for t in self.st.today_tasks() if t.goal_id and not t.done]

    def tick(self, title: str) -> None:
        t = next(t for t in self.st.tasks if t.title == title and not t.done)
        self.st.toggle(t.id)

    def progress(self, g):
        v = self.st.goal_view()
        return v.progress(v.by_id[g.id])


class OneStepAtATime(Clock):
    def test_the_first_step_comes_at_once_and_the_next_the_day_after(self):
        self.goal("one", "two", "three")
        self.assertEqual(self.today(), ["one"])
        self.tick("one")
        self.assertEqual(self.today(), [])
        self.go(1)
        self.assertEqual(self.today(), ["two"])

    def test_not_done_holds_up_the_next_and_done_late_brings_it_the_same_day(self):
        self.goal("one", "two", "three")
        self.go(1)
        self.assertEqual(self.today(), ["one"])
        self.assertEqual(next(t.date for t in self.st.tasks), day(0))  # overdue
        self.tick("one")
        self.assertEqual(self.today(), ["two"])
        self.assertEqual(next(t.date for t in self.st.tasks if t.title == "two"), day(1))  # it isn't
        self.tick("two")
        self.assertEqual(self.today(), [])
        self.go(2)
        self.assertEqual(self.today(), ["three"])

    def test_catching_up_brings_one_overdue_step_after_another(self):
        g, _ = self.goal("one", "two", "three", "four", "five")
        self.go(3)
        for title, due, behind in (("one", 0, 3), ("two", 1, 2), ("three", 2, 1), ("four", 3, 0)):
            self.assertEqual([(t.title, t.date) for t in self.st.today_tasks() if not t.done], [(title, day(due))])
            self.assertEqual(self.progress(g).behind, behind)
            self.tick(title)
        self.assertEqual(self.today(), [])          # caught up: the next is tomorrow's
        self.go(4)
        self.assertEqual([(t.title, t.date) for t in self.st.today_tasks() if not t.done], [("five", day(4))])

    def test_catching_up_on_a_repeating_step(self):
        self.goal({"title": "run", "repeat": "days", "days": [0, 2], "times": 4})
        self.go(8)                                  # Tuesday of the next week: Mon, Wed, Mon are owed
        dues = []
        while self.today():
            dues.append(next(t.date for t in self.st.tasks if not t.done))
            self.tick("run")
        self.assertEqual(dues, [day(0), day(2), day(7)])
        self.go(9)
        self.assertEqual(self.today(), ["run"])

    def test_one_from_each_goal(self):
        self.goal("one", "two")
        b = self.st.add_goal("Run 10K")
        self.st.add_step(b.id, "buy shoes")
        self.st.add_step(b.id, "run 3 km")
        self.assertEqual(sorted(self.today()), ["buy shoes", "one"])

    def test_a_goal_without_steps_puts_nothing_on_today(self):
        g, _ = self.goal()
        self.assertEqual(self.today(), [])
        self.assertEqual((self.progress(g).total, self.progress(g).finished), (0, False))

    def test_unticking_takes_the_next_one_back(self):
        self.goal("one", "two")
        self.go(1)
        self.tick("one")
        self.assertEqual(self.today(), ["two"])
        self.st.toggle(next(t.id for t in self.st.tasks if t.title == "one"))
        self.assertEqual(self.today(), ["one"])
        self.tick("one")
        self.assertEqual(self.today(), ["two"])     # and it comes again the same day

    def test_undo_and_redo_of_a_tick(self):
        self.goal("one", "two")
        self.go(1)
        t = self.st.tasks[0]
        self.undo.do("tick", lambda: self.st.toggle(t.id))
        self.assertEqual(self.today(), ["two"])
        self.undo.undo()
        self.assertEqual(self.today(), ["one"])
        self.undo.redo()
        self.assertEqual(self.today(), ["two"])
        self.assertEqual(sum(t.title == "two" for t in self.st.tasks), 1)

    def test_finished_goal(self):
        g, (one,) = self.goal("one")
        self.tick("one")
        self.assertTrue(self.progress(g).finished)
        saved = {x.id: x.completed for x in Store(self.path).goals}
        self.assertEqual(saved, {g.id: day(0), one.id: day(0)})
        self.st.toggle(self.st.tasks[0].id)
        self.assertEqual({x.completed for x in self.st.goals}, {None})

    def test_done_on_an_earlier_day(self):
        self.goal("one", "two")
        self.go(3)
        self.st.mark_done_on(self.st.tasks[0].id, MON + timedelta(days=1))
        self.assertEqual(self.today(), ["two"])
        self.assertEqual(next(t.date for t in self.st.tasks if t.title == "two"), day(1))  # due then, so overdue

    def test_computer_off_for_days(self):
        self.goal("one", "two")
        self.tick("one")
        self.go(5)
        self.assertEqual([(t.title, t.date) for t in self.st.today_tasks() if not t.done], [("two", day(1))])

    def test_deleted_from_today_it_comes_back_tomorrow(self):
        self.goal("one", "two")
        self.go(2)                                  # overdue
        self.undo.do("delete", lambda: self.st.delete_task(self.st.tasks[0].id))
        self.assertEqual(self.today(), [])
        self.st.refresh_day()
        self.assertEqual(self.today(), [])
        self.undo.undo()
        self.assertEqual(self.today(), ["one"])
        self.undo.redo()
        self.go(3)
        self.assertEqual(self.today(), ["one"])

    def test_steps_stay_done_after_their_tasks_leave_the_board(self):
        g, _ = self.goal("one", {"title": "two", "start": day(45)})
        self.tick("one")
        self.go(40)                                 # finished tasks are tidied after 30 days
        self.assertEqual(self.st.tasks, [])
        self.assertEqual((self.progress(g).done, self.today()), (1, []))
        self.st = Store(self.path)
        self.assertEqual((self.progress(g).done, self.today()), (1, []))
        self.go(45)
        self.assertEqual(self.today(), ["two"])

    def test_a_done_task_deleted_from_today_still_counts(self):
        g, _ = self.goal("one", "two")
        self.tick("one")
        self.st.delete_task(self.st.tasks[0].id)
        self.assertEqual((self.progress(g).done, self.today()), (1, []))
        self.go(1)
        self.assertEqual(self.today(), ["two"])

    def test_another_lockin_does_the_same_once(self):
        self.goal("one", "two")
        self.tick("one")
        other = Store(self.path)
        self.now = MON + timedelta(days=1)
        other.refresh_day()
        self.st.refresh_day()
        self.assertEqual(self.today(), ["two"])
        self.assertEqual(len(Store(self.path).tasks), 2)


class StartDatesAndRepeats(Clock):
    def test_a_step_waits_for_its_own_date(self):
        self.goal("one", {"title": "two", "start": day(4)}, "three")
        self.tick("one")
        self.go(3)
        self.assertEqual(self.today(), [])
        self.go(4)
        self.assertEqual(self.today(), ["two"])

    def test_a_date_on_a_heading_or_the_goal_holds_what_is_under_it(self):
        g = self.st.add_goal("Later", start=day(2))
        h = self.st.add_step(g.id, "Basics", start=day(3))
        self.st.add_step(h.id, "read")
        self.go(2)
        self.assertEqual(self.today(), [])
        self.go(3)
        self.assertEqual(self.today(), ["read"])

    def test_a_repeating_step_holds_up_the_next_until_its_count(self):
        g, (run, _) = self.goal({"title": "run", "repeat": "daily", "times": 3}, "race")
        for n in range(3):
            self.go(n)
            self.assertEqual(self.today(), ["run"])
            self.tick("run")
        self.assertEqual(self.st.goal_view().times_done(run), 3)
        self.go(3)
        self.assertEqual(self.today(), ["race"])

    def test_a_missed_day_does_not_count(self):
        _, (run, _) = self.goal({"title": "run", "repeat": "daily", "times": 2}, "race")
        self.go(1)
        self.assertEqual(self.today(), ["run"])     # Monday's, overdue
        self.tick("run")
        self.assertEqual(self.today(), ["run"])     # Tuesday's
        self.assertEqual(self.st.goal_view().times_done(run), 1)
        self.tick("run")
        self.go(2)
        self.assertEqual(self.today(), ["race"])

    def test_chosen_days(self):
        self.goal({"title": "run", "repeat": "days", "days": [2, 4], "times": 3})
        seen = []
        for n in range(12):
            self.go(n)
            if self.today():
                seen.append(n)
                self.tick("run")
        self.assertEqual(seen, [2, 4, 9])           # Wed, Fri, Wed

    def test_late_on_a_chosen_day(self):
        self.goal({"title": "run", "repeat": "days", "days": [0, 2], "times": 3})
        self.go(1)
        self.tick("run")                            # Monday's, done Tuesday
        self.assertEqual(self.today(), [])          # Wednesday is next
        self.go(2)
        self.assertEqual(self.today(), ["run"])


class Levels(Clock):
    def test_four_levels_done_in_order(self):
        g = self.st.add_goal("Learn Rust")
        a = self.st.add_step(g.id, "Basics")
        b = self.st.add_step(a.id, "Book")
        c = self.st.add_step(b.id, "Part 1")
        self.st.add_step(c.id, "chapter 1")
        d = self.st.add_step(c.id, "chapter 2")
        self.st.add_step(g.id, "project")
        with self.assertRaisesRegex(ValueError, f"{MAX_LEVELS} levels"):
            self.st.add_step(d.id, "too deep")
        seen = []
        for n in range(3):
            self.go(n)
            seen += self.today()
            self.tick(self.today()[0])
        self.assertEqual(seen, ["chapter 1", "chapter 2", "project"])
        v = self.st.goal_view()
        self.assertEqual([x.title for x in v.path(d.id)], ["Learn Rust", "Basics", "Book", "Part 1", "chapter 2"])
        self.assertEqual((self.progress(a).done, self.progress(a).total, self.progress(g).total), (2, 2, 3))

    def test_breaking_down_the_step_on_today(self):
        g, (one, _) = self.goal("one", "two")
        self.st.add_step(one.id, "one a")
        self.st.add_step(one.id, "one b")
        self.assertEqual(self.today(), ["one a"])
        self.assertEqual(self.progress(g).total, 3)

    def test_what_cannot_be_broken_down(self):
        _, (one, run) = self.goal("one", {"title": "run", "repeat": "daily", "times": 3})
        with self.assertRaisesRegex(ValueError, "repeats"):
            self.st.add_step(run.id, "x")
        self.tick("one")
        with self.assertRaisesRegex(ValueError, "done already"):
            self.st.add_step(one.id, "x")
        g2 = self.st.add_goal("g")
        h = self.st.add_step(g2.id, "h")
        self.st.add_step(h.id, "k")
        with self.assertRaisesRegex(ValueError, "steps under it"):
            self.st.update_goal(h.id, repeat="daily", times=2)


class Editing(Clock):
    def test_renaming_follows_both_ways(self):
        _, (one, _) = self.goal("one", "two")
        self.st.update_goal(one.id, title="read ch. 1", priority=1, time="09:00", remind=True)
        t = self.st.tasks[0]
        self.assertEqual((t.title, t.priority, t.time, t.remind), ("read ch. 1", 1, "09:00", True))
        self.st.update_task(t.id, title="read chapter 1")
        self.assertEqual(self.st.goal_view().by_id[one.id].title, "read chapter 1")

    def test_moving_a_step_up_puts_it_on_today_instead(self):
        _, (_, two) = self.goal("one", "two")
        self.assertTrue(self.st.move_goal(two.id, -1))
        self.assertEqual(self.today(), ["two"])
        self.assertFalse(self.st.move_goal(two.id, -1))

    def test_adding_after_a_step(self):
        g, (one, _) = self.goal("one", "two")
        self.st.add_step(g.id, "one and a half", after=one.id)
        self.assertEqual([s.title for s in self.st.goal_view().steps(g.id)], ["one", "one and a half", "two"])

    def test_deleting_a_step_or_the_goal(self):
        g, (one, two) = self.goal("one", "two")
        self.undo.do("delete", lambda: self.st.delete_goal(one.id))
        self.assertEqual(self.today(), ["two"])
        self.undo.undo()
        self.assertEqual(self.today(), ["one"])
        self.undo.do("delete", lambda: self.st.delete_goal(g.id))
        self.assertEqual((self.st.goals, self.today()), ([], []))
        self.undo.undo()
        self.assertEqual((len(self.st.goals), self.today()), (3, ["one"]))
        self.assertEqual(len(Store(self.path).goals), 3)

    def test_giving_the_step_on_today_a_later_date(self):
        _, (one, _) = self.goal("one", "two")
        self.st.update_goal(one.id, start=day(2))
        self.assertEqual(self.today(), [])
        self.go(2)
        self.assertEqual(self.today(), ["one"])

    def test_a_later_date_on_a_heading_or_the_goal_takes_its_step_off_today(self):
        g, (h,) = self.goal("Basics")
        self.st.add_step(h.id, "one")
        for x, n in ((h, 2), (g, 4)):
            self.assertEqual(self.today(), ["one"])
            self.undo.do("later", lambda x=x, n=n: self.st.update_goal(x.id, start=day(n)))
            self.assertEqual(self.today(), [])
            self.undo.undo()
        self.st.update_goal(g.id, start=day(3))
        self.go(3)
        self.assertEqual([(t.title, t.date) for t in self.st.tasks], [("one", day(3))])

    def test_editing_an_overdue_step_keeps_its_day(self):
        _, (run,) = self.goal({"title": "run", "repeat": "days", "days": [0, 2], "times": 4})
        self.go(1)
        tid = self.st.tasks[0].id
        self.st.update_goal(run.id, title="jog", repeat="days", days=[0, 2], times=5, start=None)
        self.assertEqual([(t.id, t.title, t.date) for t in self.st.tasks], [(tid, "jog", day(0))])

    def test_deleted_by_another_lockin_meanwhile(self):
        g, (one,) = self.goal("one")
        Store(self.path).delete_goal(g.id)
        for change in (lambda: self.st.add_step(one.id, "x"), lambda: self.st.update_goal(one.id, title="x"),
                       lambda: self.st.move_goal(g.id, 1), lambda: self.st.delete_goal(g.id)):
            with self.assertRaisesRegex(ValueError, "deleted meanwhile"):
                change()

    def test_nonsense_is_refused_and_changes_nothing(self):
        g, (one,) = self.goal("one")
        for kw in ({"title": "  "}, {"repeat": "daily"}, {"repeat": "daily", "times": 0}, {"repeat": "hourly", "times": 2},
                   {"repeat": "days", "days": [], "times": 2}):
            with self.assertRaises(ValueError, msg=kw):
                self.st.update_goal(one.id, **kw)
        with self.assertRaises(ValueError):
            self.st.update_goal(g.id, repeat="daily", times=3)
        self.assertEqual(self.st._state(), Store(self.path)._state())


class Pace(Clock):
    def test_on_track_and_behind(self):
        g, _ = self.goal("one", "two", "three")
        self.assertEqual((self.progress(g).behind, self.progress(g).end.isoformat()), (0, day(2)))
        self.go(1)
        p = self.progress(g)
        self.assertEqual((p.overdue, p.behind), (1, 1))     # carried a day
        self.tick("one")
        self.assertEqual(self.progress(g).behind, 0)        # caught up: two is here today
        self.go(4)                                          # two waited three days
        self.assertEqual(self.progress(g).behind, 3)
        self.tick("two")
        p = self.progress(g)
        self.assertEqual((p.behind, p.end.isoformat()), (2, day(4)))  # three is here, two days overdue

    def test_moving_todays_step_to_a_later_day_is_a_slip(self):
        g, _ = self.goal("one", "two")
        self.st.update_task(self.st.tasks[0].id, date=day(3))
        self.assertEqual((self.progress(g).behind, self.progress(g).end.isoformat()), (3, day(4)))

    def test_changing_the_steps_moves_the_plan_not_the_pace(self):
        g, (_, two, _) = self.goal("one", "two", "three")
        self.go(2)
        self.assertEqual(self.progress(g).behind, 2)
        self.st.add_step(g.id, "four")
        self.assertEqual(self.progress(g).behind, 2)
        self.st.delete_goal(two.id)
        self.assertEqual(self.progress(g).behind, 2)

    def test_adding_to_a_finished_goal_starts_afresh(self):
        g, _ = self.goal("one")
        self.tick("one")
        self.go(10)
        self.st.add_step(g.id, "two")
        self.assertEqual((self.today(), self.progress(g).behind), (["two"], 0))


class Deadlines(Clock):
    def ten(self):
        return self.goal(*[f"step {n}" for n in range(10)])[0]

    def test_not_before_the_last_step(self):
        g = self.ten()                                      # the 7th to the 16th
        with self.assertRaisesRegex(ValueError, "needs until"):
            self.st.update_goal(g.id, deadline=day(8))
        self.assertIsNone(self.st.goal_view().by_id[g.id].deadline)
        self.st.update_goal(g.id, deadline=day(9))
        self.assertEqual(self.progress(g).misses, 0)

    def test_repeats_and_dates_count(self):
        g, _ = self.goal({"title": "run", "repeat": "days", "days": [0], "times": 3}, {"title": "race", "start": day(20)})
        self.assertEqual(self.progress(g).end.isoformat(), day(20))
        with self.assertRaises(ValueError):
            self.st.update_goal(g.id, deadline=day(19))

    def test_steps_cannot_run_past_it(self):
        g = self.ten()
        self.st.update_goal(g.id, deadline=day(9))
        with self.assertRaisesRegex(ValueError, "needs until"):
            self.st.add_step(g.id, "one more")
        self.assertEqual(self.progress(g).total, 10)

    def test_a_slip_is_shown_and_does_not_block_other_edits(self):
        g = self.ten()
        self.st.update_goal(g.id, deadline=day(9))
        self.go(3)                                          # three days overdue, but it can still catch up
        self.assertEqual((self.progress(g).behind, self.progress(g).misses), (3, 0))
        with self.assertRaises(ValueError):
            self.st.add_step(g.id, "one more")
        self.go(12)
        self.assertEqual(self.progress(g).misses, 3)
        self.st.update_goal(g.id, title="Learn Rust well", deadline=day(9))
        self.assertEqual(self.st.goal_view().by_id[g.id].title, "Learn Rust well")

    def test_a_steps_deadline(self):
        g, (one, two) = self.goal("one", "two", deadline=day(5))
        with self.assertRaisesRegex(ValueError, "needs until"):
            self.st.update_goal(two.id, deadline=day(0))
        with self.assertRaisesRegex(ValueError, "is due"):
            self.st.update_goal(two.id, deadline=day(6))
        self.st.update_goal(two.id, deadline=day(3))
        with self.assertRaisesRegex(ValueError, "is due"):
            self.st.update_goal(g.id, deadline=day(2))

    def test_in_the_past(self):
        with self.assertRaisesRegex(ValueError, "passed"):
            self.st.add_goal("x", deadline=day(-1))
        self.assertEqual(self.st.goals, [])


class Saved(Clock):
    def test_everything_comes_back(self):
        self.goal({"title": "run", "repeat": "days", "days": [0, 2], "times": 5, "priority": 1, "time": "07:00",
                   "remind": True, "notes": "slowly", "start": day(0), "deadline": day(30)}, "race", deadline=day(40))
        self.assertEqual(Store(self.path)._state(), self.st._state())

    def test_what_is_recorded(self):
        g, (one,) = self.goal("one")
        self.st.update_goal(one.id, title="1")
        self.tick("1")
        self.st.delete_goal(g.id)
        db = self.st.log.connect()
        ev = lambda i: [r[0] for r in db.execute("SELECT action FROM events WHERE entity = 'goal' AND entity_id = ?", (i,))]
        self.assertEqual((ev(g.id), ev(one.id)), (["created", "completed", "deleted"],
                                                  ["created", "edited", "completed", "deleted"]))
        self.assertEqual([tuple(r) for r in db.execute("SELECT kind, goal_id, created_via FROM tasks")],
                         [("goal", one.id, "goal")])

    def test_a_day_left_undone_is_carried(self):
        self.goal("one")
        self.go(1)
        rec = next(r for r in self.st.history() if not r.today)
        self.assertEqual([(e.title, e.outcome, bool(e.goal_id)) for e in rec.entries], [("one", "carried", True)])

    def old_file(self) -> Path:
        """A database as version 2 made it, with a task in it."""
        p = Path(self.dir.name) / "old.db"
        new = [f"    {c} " for *_, c, _ in lockin_db.ADDED[3]]
        a = SCHEMA.index("CREATE TABLE IF NOT EXISTS goals")
        table = SCHEMA[a:SCHEMA.index(");", a)]
        old = "\n".join(ln for ln in table.splitlines() if not any(ln.startswith(n) for n in new)).rstrip().rstrip(",")
        db = sqlite3.connect(p)
        db.executescript(SCHEMA.replace(table, old + "\n"))
        db.execute("INSERT INTO meta VALUES('schema_version', '2')")
        db.execute("INSERT INTO tasks(id, title, date, kind) VALUES('t1', 'Keep me', ?, 'task')", (day(0),))
        db.commit()
        self.assertNotIn("times", [c[1] for c in db.execute("PRAGMA table_info(goals)")])
        db.close()
        return p

    def test_an_older_database_is_upgraded(self):
        p = self.old_file()
        st = Store(p)
        self.assertEqual([t.title for t in st.tasks], ["Keep me"])
        self.assertEqual(st.log.meta(st.log.connect(), "schema_version"), str(SCHEMA_VERSION))
        g = st.add_goal("g")
        st.add_step(g.id, "run", repeat="daily", times=2)
        cols = lambda store: sorted(tuple(c)[1:3] for c in store.log.connect().execute("PRAGMA table_info(goals)"))
        self.assertEqual(cols(st), cols(self.st))
        self.assertEqual(Store(p)._state(), st._state())

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "file permissions")
    def test_an_older_database_that_cannot_be_written_yet(self):
        p = self.old_file()
        p.chmod(0o444)
        st = Store(p)
        self.assertEqual(([t.title for t in st.tasks], st.goals), (["Keep me"], []))
        p.chmod(0o644)
        st.add_goal("g")
        self.assertEqual(len(Store(p).goals), 1)

    def test_a_hand_edited_goal_does_not_crash_anything(self):
        self.goal("one", "two")
        db = sqlite3.connect(self.path)
        for sql in ("UPDATE goals SET repeat = '[', times = 'x', position = 'a', start = '9999-12-31', deadline = 'soon'",
                    "UPDATE goals SET repeat = '{\"repeat\": \"daily\"}', times = 99999999, start = NULL",
                    "UPDATE goals SET parent_id = id WHERE title = 'two'",      # its own parent
                    "UPDATE goals SET parent_id = 'gone' WHERE title = 'one'",
                    "UPDATE goals SET title = NULL, created_at = 'x' WHERE 0",
                    "UPDATE tasks SET goal_id = 'gone', date = '9999-12-31'"):
            db.execute(sql)
            db.commit()
            with self.subTest(sql=sql):
                st = Store(self.path)
                st.refresh_day()
                v = st.goal_view()
                [v.progress(g) for g in v.goals]
        db.close()


class MixedWithTheRest(Clock):
    """Goals' steps in History, Upcoming and after their goal has gone."""

    def test_reopened_after_the_step_or_goal_was_deleted(self):
        for whole in (False, True):
            with self.subTest(whole=whole):
                g, (one, _) = self.goal("one", "two")
                self.tick("one")
                t = next(t for t in self.st.tasks if t.title == "one" and t.done and t.goal_id)
                self.st.delete_goal(g.id if whole else one.id)
                self.st.toggle(t.id)
                self.assertEqual((t.done, t.goal_id), (False, None))  # an ordinary task now
                self.assertIn(t.id, [x.id for x in Store(self.path).tasks if x.goal_id is None])
                self.st.delete_task(t.id)

    def test_put_off_it_cannot_be_ticked_early(self):
        _, (one, _) = self.goal("one", "two")
        self.st.update_task(self.st.tasks[0].id, date=day(3))
        v = self.st.goal_view()
        self.assertEqual(cannot_tick(v, v.by_id[one.id], self.st.tasks), "It comes Thu 10 Dec")
        self.go(3)
        v = self.st.goal_view()
        self.assertEqual(cannot_tick(v, v.by_id[one.id], self.st.tasks), "")

    def test_an_older_step_reopened_from_history(self):
        self.goal("one", "two", "three")
        for n, title in enumerate(("one", "two")):
            self.go(n)
            self.tick(title)
        self.go(2)
        self.st.toggle(next(t.id for t in self.st.tasks if t.title == "one"))
        self.assertEqual(self.today(), ["one"])        # it holds the rest up again
        self.tick("one")
        self.assertEqual([(t.title, t.date) for t in self.st.tasks if not t.done], [("three", day(2))])

    def test_a_carried_line_of_history_marked_done(self):
        self.goal("one", "two")
        self.go(3)
        rec = next(r for r in self.st.history() if r.day == MON + timedelta(days=1))
        self.st.mark_entry_done(rec.entries[0], rec.day)
        self.assertEqual([(t.title, t.date) for t in self.st.tasks if not t.done], [("two", day(1))])

    def test_undo_after_another_lockin_unticked_it(self):
        t = self.st.add_task("x")
        self.st.toggle(t.id)
        self.go(1)
        self.undo.do("earlier", lambda: self.st.update_task(t.id, done_on=day(0)))
        self.undo.do("later", lambda: self.st.update_task(t.id, done_on=day(1)))
        other = Store(self.path)
        other.toggle(t.id)
        self.undo.undo()
        t = next(x for x in self.st.tasks if x.id == t.id)
        self.assertEqual((t.done, t.done_on), (False, None))


class TwoLockINs(Clock):
    """Two copies of LockIN change the same data in turns, often without having seen the other's last change."""

    def test_random(self):
        first = int(os.environ.get("LOCKIN_SEED", 0))
        for seed in range(first, first + int(os.environ.get("LOCKIN_RUNS", 10))):
            with self.subTest(seed=seed):
                self.now, rnd = MON, random.Random(seed)
                self.path = Path(self.dir.name) / f"two{seed}" / "lockin.db"
                apps = [(s, History(s)) for s in (Store(self.path, source="tui"), Store(self.path, source="desktop"))]
                for st, _ in apps:
                    st.refresh_day()
                for i in range(90):
                    st, undo = rnd.choice(apps)
                    if rnd.random() < .6:
                        st.reload_if_changed()
                    self.change(st, undo, rnd, i, apps)
                    self.check(st)

    def change(self, st, undo, rnd, i, apps):
        some = lambda xs: rnd.choice(xs) if xs else None
        g, t = some(st.goals), some(st.tasks)
        soon = (self.now + timedelta(days=rnd.randrange(1, 5))).isoformat()
        kw = rnd.choice([{}, {}, {}, {"repeat": "daily", "times": 2}, {"start": soon},
                         {"repeat": "days", "days": [rnd.randrange(7)], "times": 2}])

        def history():
            lines = [(r.day, e) for r in st.history() if not r.today for e in r.entries if e.outcome != "done"]
            if lines:
                day_, e = rnd.choice(lines)
                st.mark_entry_done(e, day_)
        do = {"goal": lambda: st.add_goal(f"g{i}"), "step": lambda: g and st.add_step(g.id, f"s{i}", **kw),
              "tick": lambda: t and st.toggle(t.id), "history": history,
              "delete": lambda: g and rnd.random() < .5 and st.delete_goal(g.id), "drop": lambda: t and st.delete_task(t.id),
              "move": lambda: g and st.move_goal(g.id, rnd.choice([-1, 1])), "task": lambda: st.add_task(f"t{i}"),
              "routine": lambda: rnd.random() < .3 and st.add_routine(f"r{i}"),
              "edit": lambda: g and g.parent_id and st.update_goal(g.id, title=f"e{i}", **kw),
              "later": lambda: t and not t.done and st.update_task(t.id, date=soon)}
        act = rnd.choice(list(do) + ["step", "step", "tick", "tick", "tick", "day", "undo", "redo"])
        if act == "day":
            self.now += timedelta(days=rnd.choice([1, 1, 2, 9]))
            for s, u in apps:
                u.clear()
                s.refresh_day()
        elif act in ("undo", "redo"):
            getattr(undo, act)()
        else:
            try:
                undo.do(act, do[act])
            except ValueError:
                pass

    def check(self, st):
        saved = Store(self.path)
        st.reload_if_changed()
        self.assertEqual(st._state(), saved._state())
        self.assertFalse(saved._goals_need_work(self.now))
        v, ins = saved.goal_view(), Insights(saved, self.now)
        for g in v.goals:
            mine = [t for s in v.steps(g.id) for t in v.open.get(s.id, [])]
            self.assertLessEqual(len(mine), 1)
            pace_text(g, v.progress(g), self.now), ins.goal_facts(f"goal:{g.id}"), [step_text(v, s) for s in v.under(g.id)[1:]]
        twice = "SELECT 1 FROM task_days WHERE task_id IS NOT NULL GROUP BY day, task_id HAVING count(*) > 1"
        self.assertEqual(saved.log.connect().execute(twice).fetchall(), [])
        saved.log.close()


class AnyOrder(Clock):
    """Random edits, ticks, undos and days: after each, what's saved is what's shown, and the rules hold."""

    def check(self):
        v = self.st.goal_view()
        for g in v.goals:
            mine = [t for s in v.steps(g.id) for t in v.open.get(s.id, [])]
            self.assertLessEqual(len(mine), 1)                          # one step of a goal at a time
            s = v.current(g)
            if mine:
                self.assertEqual(mine[0].goal_id, s.id)                 # the one whose turn it is
            elif s is not None:
                self.assertTrue(v.due(s) > self.now or s.skipped_on == self.now.isoformat())  # or it isn't its day yet
        self.assertEqual({t.goal_id for t in self.st.tasks if t.goal_id and not t.done} - set(v.level), set())
        self.assertLessEqual(max(v.level.values(), default=0), MAX_LEVELS)
        self.assertFalse(self.st._goals_need_work(self.now))            # settled
        again = Store(self.path)
        self.assertEqual(again._state(), self.st._state())
        self.assertEqual(again.goal_view(self.now).ticks.keys(), v.ticks.keys())
        self.assertEqual({k: sorted(x) for k, x in again.goal_view(self.now).ticks.items()},
                         {k: sorted(x) for k, x in v.ticks.items()})

    def test_random(self):
        for seed in range(12):
            with self.subTest(seed=seed):
                self.now, rnd, n = MON, random.Random(seed), 0
                self.path = Path(self.dir.name) / str(seed) / "lockin.db"
                self.st = Store(self.path)
                self.undo = History(self.st)
                self.st.refresh_day()
                for i in range(70):
                    st, some = self.st, lambda xs: rnd.choice(xs) if xs else None
                    g, t = some(st.goals), some([t for t in st.tasks if t.goal_id])
                    kw = rnd.choice([{}, {}, {"repeat": "daily", "times": 2}, {"repeat": "days", "days": [1, 4], "times": 2},
                                     {"start": (self.now + timedelta(days=rnd.randrange(5))).isoformat()}])
                    due = (self.now + timedelta(days=rnd.randrange(20))).isoformat()
                    act = rnd.choice(["goal", "step", "step", "step", "tick", "tick", "tick", "day", "day", "undo", "redo",
                                      "move", "delete", "drop", "deadline", "edit", "later", "earlier"])
                    do = {"goal": lambda: st.add_goal(f"g{i}"), "step": lambda: g and st.add_step(g.id, f"s{i}", **kw),
                          "tick": lambda: t and st.toggle(t.id), "move": lambda: g and st.move_goal(g.id, rnd.choice([-1, 1])),
                          "delete": lambda: g and rnd.random() < .4 and st.delete_goal(g.id),
                          "drop": lambda: t and st.delete_task(t.id), "deadline": lambda: g and st.update_goal(g.id, deadline=due),
                          "edit": lambda: g and g.parent_id and st.update_goal(g.id, title=f"e{i}", **kw),
                          "later": lambda: t and not t.done and st.update_task(t.id, date=due),
                          "earlier": lambda: t and not t.done and st.mark_done_on(t.id, st.first_done_day(t))}
                    if act == "day":
                        self.go((self.now - MON).days + rnd.choice([1, 1, 2, 12]))
                        self.undo.clear()
                    elif act in ("undo", "redo"):
                        getattr(self.undo, act)()
                    else:
                        try:
                            self.undo.do(act, do[act])
                            n += 1
                        except ValueError:
                            pass                                        # refused: check() sees nothing changed
                    self.check()
                self.assertGreater(n, 20)


class Words(Clock):
    def pace(self, g):
        v = self.st.goal_view()
        return pace_text(v.by_id[g.id], v.progress(v.by_id[g.id]), self.now)

    def step(self, s):
        v = self.st.goal_view()
        return step_text(v, v.by_id[s.id])

    def test_a_goals_pace(self):
        g = self.st.add_goal("g")
        self.assertEqual(self.pace(g), "no steps yet")
        one = self.st.add_step(g.id, "one", start=day(3))
        self.assertEqual(self.pace(g), "starts Thu 10 Dec")
        self.go(3)
        self.assertEqual(self.pace(g), "on track")
        self.st.update_goal(g.id, deadline=day(8))
        self.assertEqual(self.pace(g), "5 days left")
        self.go(5)
        self.assertEqual(self.pace(g), "2 days behind · due Tue 15 Dec")
        self.go(10)
        self.assertEqual(self.pace(g), "7 days behind · 2 days past its deadline")
        self.tick("one")
        self.assertEqual((self.pace(g), self.step(one)), ("done today", ""))

    def test_a_step(self):
        g = self.st.add_goal("g")
        h = self.st.add_step(g.id, "h")
        run = self.st.add_step(h.id, "run", repeat="days", days=[0, 2], times=3)
        two = self.st.add_step(h.id, "two", start=day(20), deadline=day(25))
        self.assertEqual([self.step(x) for x in (h, run, two)],
                         ["0 of 2", "Mon, Wed · 0 of 3 times · on Today", "from Sun 27 Dec · due Fri 1 Jan 2027"])
        self.tick("run")
        self.assertEqual(self.step(run), "Mon, Wed · 1 of 3 times · comes Wed 9 Dec")
        self.go(3)
        self.assertEqual(self.step(run), "Mon, Wed · 1 of 3 times · overdue 1 day")
        self.st.delete_task(next(t.id for t in self.st.tasks if not t.done))
        self.assertEqual(self.step(run), "Mon, Wed · 1 of 3 times · off Today until tomorrow")

    def test_what_insights_says(self):
        """Insights with a goal picked: how far, and when it would be done."""
        def says(key):
            return [(label, title, text, late) for label, title, text, late in Insights(self.st, self.now).goal_facts(key)]
        g, _ = self.goal("one", "two", "three")
        key = f"goal:{g.id}"
        self.assertEqual(says(key), [("Goal", "", "0 of 3 steps · on track", False),
                                     ("Finish", "", "Wed 9 Dec, doing each step on its day from now", False)])
        self.st.update_goal(g.id, deadline=day(4))
        self.assertEqual(says(key)[1][2:], ("Wed 9 Dec · 2 days to spare", False))
        self.go(3)
        self.assertEqual(says(key), [("Goal", "", "0 of 3 steps · 3 days behind · due tomorrow", True),
                                     ("Finish", "", "Thu 10 Dec · 1 day to spare", False)])   # by catching up
        self.go(6)
        self.assertEqual(says(key)[1][2:], ("Sun 13 Dec · 2 days too late", True))
        b = self.st.add_goal("empty")
        self.assertEqual(says(f"goal:{b.id}"), [("Goal", "", "no steps yet", False)])
        self.assertEqual(says("goals"), [("Goals", "", "2 in progress · 1 behind", False),
                                         ("", "Learn Rust", "0 of 3 · 6 days behind · 2 days past its deadline", True),
                                         ("", "empty", "no steps yet", False)])
        for t in ("one", "two", "three"):
            self.tick(t)
        self.assertEqual(says(key), [("Goal", "", "3 of 3 steps · done today", False), ("Took", "", "7 days", False)])
        for n in range(7):
            self.st.add_goal(f"g{n}")
        self.assertEqual((says("goals")[0][2], len(says("goals")), says("goals")[-1][2]),
                         ("8 in progress · 1 finished", 7, "and 3 more"))
        self.assertEqual((says("all"), says("routine:x"), says("goal:gone")), ([], [], []))

    def test_the_goals_name_outlives_it(self):
        g, (one,) = self.goal("one")
        sub = self.st.add_step(one.id, "a")
        self.st.delete_goal(g.id)
        self.assertEqual(self.st.goal_names()[sub.id], "Learn Rust")


if __name__ == "__main__":
    unittest.main()
