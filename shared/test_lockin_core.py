"""Run: python3 -m unittest shared/test_lockin_core.py"""
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from lockin_core import Routine, Store, parse_date, parse_time, sort_tasks, Task

THU = date(2026, 12, 3)   # Thursday
SAT = date(2026, 12, 5)   # Saturday


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / "data.json")

    def tearDown(self):
        self.dir.cleanup()


class ParsingTests(unittest.TestCase):
    def test_times(self):
        for text, want in [("7", "07:00"), ("7:30", "07:30"), ("0730", "07:30"), ("19:05", "19:05"),
                           ("7pm", "19:00"), ("12am", "00:00"), ("12:15pm", "12:15"), ("", None)]:
            self.assertEqual(parse_time(text), want, text)
        for bad in ("25:00", "7:61", "abc", "13pm"):
            with self.assertRaises(ValueError):
                parse_time(bad)

    def test_dates(self):
        self.assertEqual(parse_date("today", THU), "2026-12-03")
        self.assertEqual(parse_date("tomorrow", THU), "2026-12-04")
        self.assertEqual(parse_date("+3", THU), "2026-12-06")
        self.assertEqual(parse_date("fri", THU), "2026-12-04")
        self.assertEqual(parse_date("thu", THU), "2026-12-10")  # next week, not today
        self.assertEqual(parse_date("25/12", THU), "2026-12-25")
        self.assertEqual(parse_date("1/1", THU), "2027-01-01")
        self.assertEqual(parse_date("2027-02-01", THU), "2027-02-01")
        with self.assertRaises(ValueError):
            parse_date("31/02", THU)


class RoutineTests(Base):
    def test_occurrence_rules(self):
        self.assertTrue(Routine("a", "daily").occurs_on(SAT))
        self.assertTrue(Routine("a", "weekdays").occurs_on(THU))
        self.assertFalse(Routine("a", "weekdays").occurs_on(SAT))
        self.assertTrue(Routine("a", "weekends").occurs_on(SAT))
        self.assertFalse(Routine("a", "weekends").occurs_on(THU))
        self.assertTrue(Routine("a", "days", days=[3]).occurs_on(THU))
        self.assertFalse(Routine("a", "days", days=[0]).occurs_on(THU))
        self.assertTrue(Routine("a", "once", date="2026-12-05").occurs_on(SAT))
        self.assertFalse(Routine("a", "daily", active=False).occurs_on(SAT))

    def test_daily_routine_appears_once_per_day(self):
        self.store.routines.append(Routine("LeetCode", "daily", time="07:00"))
        self.store.refresh_day(THU)
        self.store.refresh_day(THU)
        self.assertEqual([t.title for t in self.store.today_tasks(THU)], ["LeetCode"])
        self.store.refresh_day(date(2026, 12, 4))
        today = self.store.today_tasks(date(2026, 12, 4))
        self.assertEqual(len(today), 1)  # yesterday's unfinished copy replaced, not duplicated
        self.assertEqual(today[0].date, "2026-12-04")

    def test_deleted_routine_task_does_not_return_same_day(self):
        self.store.routines.append(Routine("Gym", "daily"))
        self.store.refresh_day(THU)
        self.store.delete_task(self.store.today_tasks(THU)[0].id)
        self.store.refresh_day(THU)
        self.assertEqual(self.store.today_tasks(THU), [])

    def test_weekend_routine_skips_weekday(self):
        self.store.routines.append(Routine("Long run", "weekends"))
        self.store.refresh_day(THU)
        self.assertEqual(self.store.today_tasks(THU), [])
        self.store.refresh_day(SAT)
        self.assertEqual(len(self.store.today_tasks(SAT)), 1)

    def test_once_routine_deactivates_after_date(self):
        self.store.routines.append(Routine("Dentist", "once", date="2026-12-03"))
        self.store.refresh_day(THU)
        self.assertEqual(len(self.store.today_tasks(THU)), 1)
        self.store.refresh_day(SAT)
        self.assertFalse(self.store.routines[0].active)

    def test_survives_reload(self):
        self.store.routines.append(Routine("Read", "daily"))
        self.store.refresh_day(THU)
        again = Store(self.store.path)
        again.refresh_day(THU)
        self.assertEqual(len(again.today_tasks(THU)), 1)


class BoardTests(Base):
    def test_sorting(self):
        ts = [Task("low late", priority=3, time="20:00"), Task("high none", priority=1),
              Task("med early", priority=2, time="06:00"), Task("high early", priority=1, time="07:00"),
              Task("done high", priority=1, done=True)]
        self.assertEqual([t.title for t in sort_tasks(ts, "priority")],
                         ["high early", "high none", "med early", "low late", "done high"])
        self.assertEqual([t.title for t in sort_tasks(ts, "time")],
                         ["med early", "high early", "low late", "high none", "done high"])

    def test_one_off_carries_over_until_done(self):
        self.store.tasks.append(Task("Pay rent", date="2026-12-01"))
        self.store.refresh_day(THU)
        self.assertEqual([t.title for t in self.store.today_tasks(THU)], ["Pay rent"])

    def test_reminders(self):
        t = self.store.add_task("Call mum", date="2026-12-03", time="09:00", remind=True)
        self.assertEqual(self.store.due_reminders(datetime(2026, 12, 3, 8, 59)), [])
        due = self.store.due_reminders(datetime(2026, 12, 3, 9, 0))
        self.assertEqual([d.id for d in due], [t.id])
        self.store.mark_reminded(due)
        self.assertEqual(self.store.due_reminders(datetime(2026, 12, 3, 9, 5)), [])


if __name__ == "__main__":
    unittest.main()
