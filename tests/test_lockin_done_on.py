"""Run from the repo's folder: python3 -m unittest tests.test_lockin_done_on

Finishing a task on an earlier day: from the board (Backspace) and from a line in History."""
import random
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from lockin_core import History, Routine, Store, Task, snap
from lockin_dates import effect_text, parse_past_date
from tests import close_databases

TODAY = date.today()
D = lambda n: TODAY - timedelta(days=n)  # noqa: E731  (D(1) is yesterday)


class PastDates(unittest.TestCase):
    def test_reading_them(self):
        sun = date(2026, 12, 20)
        for text, want in [("", "2026-12-19"), ("yesterday", "2026-12-19"), ("today", "2026-12-20"), ("-5", "2026-12-15"),
                           ("-0", "2026-12-20"), ("mon", "2026-12-14"), ("sun", "2026-12-13"), ("Saturday", "2026-12-19"),
                           ("17", "2026-12-17"), ("20", "2026-12-20"), ("25", "2026-11-25"), ("31", "2026-10-31"),
                           ("17/12", "2026-12-17"), ("25/12", "2025-12-25"), ("29/2", "2024-02-29"), ("1.12", "2026-12-01"),
                           ("17/12/2026", "2026-12-17"), ("2026-12-01", "2026-12-01"), (" 5-12 ", "2026-12-05")]:
            self.assertEqual(parse_past_date(text, sun), want, text)
        self.assertEqual(parse_past_date("12/17", sun, "mdy"), "2026-12-17")
        for bad in ("foo", "32", "0", "-", "--5", "-99999999999", "17/13", "31/2", "1/2/3/4", "/", "²", "-²", "5/"):
            with self.assertRaisesRegex(ValueError, "Can't read '", msg=bad):
                parse_past_date(bad, sun)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "lockin.db", source="tui")
        self.h = History(self.store)

    def tearDown(self):
        close_databases()
        self.tmp.cleanup()

    def live(self, days_ago, *tasks, routines=()):
        """Set a board up `days_ago` days back and let each day since go by."""
        s = self.store
        s.refresh_day(D(days_ago))
        s.tasks += [Task(title=t, date=D(days_ago).isoformat(), created=f"{D(days_ago)}T09:00:00") for t in tasks]
        s.routines += [Routine(title=r, repeat="daily", created=f"{D(days_ago)}T09:00:00") for r in routines]
        s.save()
        for n in range(days_ago, -1, -1):
            s.refresh_day(D(n))

    def task(self, title):
        return next(t for t in self.store.tasks if t.title == title)

    def rows(self):
        """Everything History is made of, without the ids that order it."""
        return sorted(map(str, (tuple(r) for r in self.store.log.connect().execute(
            "SELECT day, task_id, routine_id, outcome, overdue_days, estimated FROM task_days"))))

    def outcomes(self, title):
        return {(TODAY - r.day).days: e.outcome for r in self.store.history() for e in r.entries if e.title == title}

    def everything(self):
        s = Store(self.store.path)
        try:
            return ([snap(t) for t in s.tasks], self.rows(), s.streak(), [str(vars(r)) for r in s.history()])
        finally:
            s.log.close()


class FromTheBoard(Base):
    def test_yesterday(self):
        self.live(1, "Report", "Other")
        t = self.task("Report")
        self.assertEqual(self.store.streak(), 0)
        self.h.do("x", lambda: self.store.mark_done_on(t.id, D(1)))
        self.assertEqual(self.outcomes("Report"), {1: "done"})
        rec = next(r for r in self.store.history() if r.day == D(1))
        self.assertEqual((rec.done, rec.total), (1, 2))
        self.assertEqual(self.store.streak(), 1)
        self.assertEqual([x.title for x in self.store.today_tasks()], ["Other"])

    def test_in_the_middle(self):
        self.live(6, "Report")
        self.assertEqual(self.outcomes("Report"), {n: "carried" for n in range(1, 7)})
        self.store.mark_done_on(self.task("Report").id, D(4))
        self.assertEqual(self.outcomes("Report"), {6: "carried", 5: "carried", 4: "done"})
        row = self.store.log.connect().execute("SELECT overdue_days, estimated FROM task_days WHERE outcome = 'done'").fetchone()
        self.assertEqual(tuple(row), (2, 0))

    def test_undo_and_redo_put_everything_back(self):
        self.live(6, "Report", "Other", routines=["Gym"])
        before = self.everything()
        self.h.do("x", lambda: self.store.mark_done_on(self.task("Report").id, D(4)))
        after = self.everything()
        for _ in range(3):
            self.h.undo()
            self.assertEqual(self.everything(), before)
            self.h.redo()
            self.assertEqual(self.everything(), after)

    def test_already_ticked_today(self):
        self.live(3, "Report")
        t = self.task("Report")
        self.h.do("tick", lambda: self.store.toggle(t.id))
        ticked = self.store.log.connect().execute("SELECT done_at FROM tasks").fetchone()[0]
        self.h.do("x", lambda: self.store.mark_done_on(t.id, D(1)))
        self.assertEqual(self.outcomes("Report"), {3: "carried", 2: "carried", 1: "done"})
        self.assertNotIn("Report", [x.title for x in self.store.today_tasks()])
        self.h.undo()
        self.assertEqual(self.store.log.connect().execute("SELECT done_at FROM tasks").fetchone()[0], ticked)  # the time too
        self.h.undo()
        self.assertFalse(self.task("Report").done)
        self.assertEqual(self.outcomes("Report"), {3: "carried", 2: "carried", 1: "carried"})

    def test_changing_the_day_again(self):
        self.live(6, "Report")
        t = self.task("Report")
        before = self.rows()
        for n in (2, 5, 1, 6, 3):
            self.store.mark_done_on(t.id, D(n))
            self.assertEqual(self.outcomes("Report"), {**{k: "carried" for k in range(n + 1, 7)}, n: "done"})
        self.store.mark_done_on(t.id, TODAY)           # same as Space
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.task("Report").done_on, TODAY.isoformat())

    def test_reopening_later_brings_the_days_back(self):
        self.live(4, "Report")
        before = self.rows()
        self.store.mark_done_on(self.task("Report").id, D(3))
        self.store.toggle(self.task("Report").id)
        self.assertEqual(self.rows(), before)

    def test_finished_before_its_day(self):
        self.live(3, "Trip")
        t = self.task("Trip")
        self.store.update_task(t.id, date=TODAY.isoformat())  # added three days ago, planned for today
        before = self.everything()
        self.h.do("x", lambda: self.store.mark_done_on(t.id, D(1)))
        self.assertEqual((self.store.today_tasks(), self.store.upcoming_tasks()), ([], []))
        self.assertEqual(self.outcomes("Trip")[1], "done")
        self.h.undo()
        self.assertEqual(self.everything(), before)

    def test_limits(self):
        self.live(5, "Report")
        t = self.task("Report")
        check = lambda text: self.store.check_done_on(t, text)  # noqa: E731
        self.assertEqual((check("-5"), check("today"), check("")), (D(5), TODAY, D(1)))
        with self.assertRaisesRegex(ValueError, "Added on .*: it can't be done before that"):
            check("-6")
        with self.assertRaisesRegex(ValueError, "hasn't come yet"):
            check((TODAY + timedelta(days=1)).isoformat())

    def test_what_it_says_is_what_happens(self):
        self.live(6, "Report", "Other", routines=["Gym"])
        self.store.mark_done_on(self.task("Other").id, D(2))
        t = self.task("Report")
        for n in range(7):
            before, after, (s0, s1) = self.store.done_on_effect(t, D(n))
            count = lambda: next((r.done, r.total) for r in self.store.history() if r.day == D(n))  # noqa: E731
            self.assertEqual((count(), self.store.streak()), (before, s0), n)
            self.h.do("x", lambda: self.store.mark_done_on(t.id, D(n)))
            self.assertEqual((count(), self.store.streak()), (after, s1), n)
            self.h.undo()

    def test_wording(self):
        day = date(2026, 12, 19)
        self.assertEqual(effect_text(day, ((3, 5), (4, 5), (6, 7)), date(2026, 12, 20)),
                         [("Sat 19 Dec", "3 of 5 done  →  4 of 5"), ("Streak", "6 days  →  7 days")])
        self.assertEqual(effect_text(day, ((0, None), (1, None), (1, 1)), date(2027, 1, 2)),
                         [("Sat 19 Dec 2026", "0 done  →  1"), ("Streak", "1 day")])


class FromHistory(Base):
    def entry(self, title, days_ago):
        rec = next(r for r in self.store.history() if r.day == D(days_ago))
        return next(e for e in rec.entries if e.title == title)

    def test_a_missed_routine(self):
        self.live(3, routines=["Gym"])
        before = self.everything()
        todays = [t.id for t in self.store.today_tasks()]
        self.h.do("x", lambda: self.store.mark_entry_done(self.entry("Gym", 1), D(1)))
        self.assertEqual(self.outcomes("Gym"), {3: "missed", 2: "missed", 1: "done"})
        self.assertEqual([t.id for t in self.store.today_tasks()], todays)  # today's is still to do
        self.assertEqual(self.store.streak(), 1)
        self.h.undo()
        self.assertEqual(self.everything(), before)
        self.h.redo()
        self.assertEqual(self.outcomes("Gym")[1], "done")
        self.store.refresh_day(TODAY + timedelta(days=1))
        self.assertEqual(self.outcomes("Gym")[1], "done")

    def test_a_day_the_computer_was_off(self):
        s = self.store
        s.refresh_day(D(4))
        s.routines.append(Routine(title="Gym", repeat="daily", created=f"{D(4)}T09:00:00"))
        s.save()
        s.refresh_day(D(4))
        s.refresh_day(TODAY)
        e = self.entry("Gym", 2)
        self.assertIsNone(e.task_id)                   # no task was ever made that day
        before = self.everything()
        self.h.do("x", lambda: s.mark_entry_done(e, D(2)))
        self.assertEqual(self.outcomes("Gym"), {4: "missed", 3: "missed", 2: "done", 1: "missed"})
        self.assertFalse(next(r for r in s.history() if r.day == D(2)).estimated)
        self.h.undo()
        self.assertEqual(self.everything(), before)
        self.h.redo()
        self.assertEqual(self.outcomes("Gym")[2], "done")

    def test_a_carried_task_finished_later(self):
        self.live(5, "Report")
        self.store.mark_done_on(self.task("Report").id, D(1))
        before = self.everything()
        self.h.do("x", lambda: self.store.mark_entry_done(self.entry("Report", 3), D(3)))
        self.assertEqual(self.outcomes("Report"), {5: "carried", 4: "carried", 3: "done"})
        self.h.undo()
        self.assertEqual(self.everything(), before)

    def test_a_deleted_task(self):
        self.live(2, "Report")
        self.store.delete_task(self.task("Report").id)
        e, before = self.entry("Report", 1), self.everything()
        self.assertIsNone(self.store.entry_task(e, D(1)))
        self.store.mark_entry_done(e, D(1))
        self.assertEqual(self.everything(), before)

    def test_a_deleted_or_paused_routine(self):
        self.live(2, routines=["Gym"])
        self.store.delete_routine(self.store.routines[0].id)
        self.h.do("x", lambda: self.store.mark_entry_done(self.entry("Gym", 1), D(1)))
        self.assertEqual(self.outcomes("Gym"), {2: "missed", 1: "done"})


class AnyOrder(Base):
    def test_undoing_random_changes(self):
        """Whatever mix of changes is made, undoing them restores the board, History and the streak exactly."""
        for seed in range(25):
            rnd = random.Random(seed)
            self.tearDown()
            self.setUp()
            self.live(6, "A", "B", "C", routines=["R", "S"])
            for _ in range(6):
                states = [self.everything()]
                n = rnd.randint(1, 5)
                for _ in range(n):
                    entries = [(e, r.day) for r in self.store.history() for e in r.entries if e.outcome != "done"]
                    tasks = [t for t in self.store.tasks if not t.routine_id and self.store.first_done_day(t) < TODAY]
                    if rnd.random() < .5 and entries:
                        e, day = rnd.choice(entries)
                        act = lambda e=e, day=day: self.store.mark_entry_done(e, day)  # noqa: E731
                    elif rnd.random() < .7 and tasks:
                        t = rnd.choice(tasks)
                        day = D(rnd.randint(0, (TODAY - self.store.first_done_day(t)).days))
                        act = lambda t=t, day=day: self.store.mark_done_on(t.id, day)  # noqa: E731
                    elif self.store.today_tasks():
                        t = rnd.choice(self.store.today_tasks())
                        act = lambda t=t: self.store.toggle(t.id)  # noqa: E731
                    else:
                        continue
                    had = len(self.h.undos)
                    self.h.do("x", act)
                    if len(self.h.undos) > had or had == self.h.LIMIT:
                        states.append(self.everything())
                last = states.pop()
                for want in reversed(states):
                    self.h.undo()
                    self.assertEqual(self.everything(), want, seed)
                for _ in states:
                    self.h.redo()
                self.assertEqual(self.everything(), last, seed)
                self.h.clear()
                per_day = self.store.log.connect().execute("SELECT day, COALESCE(routine_id, task_id), COUNT(*) FROM task_days"
                                                           " GROUP BY 1, 2 HAVING COUNT(*) > 1").fetchall()
                self.assertEqual([tuple(r) for r in per_day], [], seed)  # one outcome per task per day


if __name__ == "__main__":
    unittest.main()
