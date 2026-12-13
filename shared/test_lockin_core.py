"""Run: python3 -m unittest shared/test_lockin_core.py"""
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from lockin_core import (History, Routine, Store, Task, fmt_stamp, ordinal, parse_date, parse_time,
                         reminder_text, sort_tasks)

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

    def test_stamps(self):
        self.assertEqual([ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 23, 31)],
                         ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "23rd", "31st"])
        self.assertEqual(fmt_stamp("2026-12-05T12:53:10", THU), "5th Dec 12:53")
        self.assertEqual(fmt_stamp("2025-11-28T09:10:00", THU), "28th Nov 2025 09:10")
        self.assertEqual(fmt_stamp("2026-12-03T00:00:00", THU), "3rd Dec 00:00")
        self.assertEqual(fmt_stamp(None), "")
        self.assertEqual(fmt_stamp("garbage"), "garbage")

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


class TimestampTests(Base):
    def test_manual_task_is_stamped_when_added(self):
        before = datetime.now().isoformat(timespec="seconds")
        t = self.store.add_task("Buy milk")
        self.assertTrue(before <= t.created <= datetime.now().isoformat(timespec="seconds"))

    def test_routine_task_is_stamped_midnight_on_later_days(self):
        self.store.routines.append(Routine("LeetCode", "daily", created="2026-12-01T15:42:10"))
        self.store.refresh_day(THU)
        self.assertEqual(self.store.today_tasks(THU)[0].created, "2026-12-03T00:00:00")

    def test_routine_task_uses_creation_time_on_the_day_it_was_made(self):
        self.store.routines.append(Routine("LeetCode", "daily", created="2026-12-03T15:42:10"))
        self.store.refresh_day(THU)
        self.assertEqual(self.store.today_tasks(THU)[0].created, "2026-12-03T15:42:10")
        self.store.refresh_day(date(2026, 12, 4))
        self.assertEqual(self.store.today_tasks(date(2026, 12, 4))[0].created, "2026-12-04T00:00:00")

    def test_add_routine_stamps_routine_and_todays_task(self):
        r = self.store.add_routine("Read", repeat="daily")
        task = next(t for t in self.store.tasks if t.routine_id == r.id)
        self.assertIsNotNone(r.created)
        self.assertEqual(task.created, r.created)

    def test_old_routine_without_created_gets_midnight(self):
        self.store.routines.append(Routine.from_dict({"title": "Old", "repeat": "daily"}))
        self.store.refresh_day(THU)
        self.assertIsNone(self.store.routines[0].created)
        self.assertEqual(self.store.today_tasks(THU)[0].created, "2026-12-03T00:00:00")


class BoardTests(Base):
    def test_sorting(self):
        ts = [Task("low late", priority=3, time="20:00"), Task("high none", priority=1),
              Task("med early", priority=2, time="06:00"), Task("high early", priority=1, time="07:00"),
              Task("done high", priority=1, done=True)]
        self.assertEqual([t.title for t in sort_tasks(ts, "priority")],
                         ["high early", "high none", "med early", "low late", "done high"])
        self.assertEqual([t.title for t in sort_tasks(ts, "time")],
                         ["med early", "high early", "low late", "high none", "done high"])

    def test_carried_over_task_ticked_today_shows_in_done(self):
        mon, tue = date(2026, 12, 7), date(2026, 12, 8)
        t = self.store.add_task("Slipped task", date="2026-12-07")
        self.store.refresh_day(tue)
        self.store.update_task(t.id, done=True, done_on="2026-12-08")  # ticked on Tuesday
        board = self.store.today_tasks(tue)
        self.assertEqual([(x.title, x.done) for x in board], [("Slipped task", True)])
        self.assertEqual(self.store.today_tasks(date(2026, 12, 9)), [])  # gone the day after

    def test_ticking_records_the_day_and_unticking_clears_it(self):
        t = self.store.add_task("Something")
        self.store.toggle(t.id)
        self.assertEqual(self.store.tasks[0].done_on, date.today().isoformat())
        self.store.toggle(t.id)
        self.assertIsNone(self.store.tasks[0].done_on)
        self.store.update_task(t.id, done=True)
        self.assertEqual(self.store.tasks[0].done_on, date.today().isoformat())

    def test_carried_over_task_ticked_today_with_real_clock(self):
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        t = self.store.add_task("Slipped task", date=yesterday)
        self.store.toggle(t.id)
        self.assertEqual([x.title for x in self.store.today_tasks() if x.done], ["Slipped task"])

    def test_old_done_tasks_without_done_on_behave_as_before(self):
        self.store.tasks.append(Task.from_dict({"title": "Old", "date": "2026-12-07", "done": True}))
        self.assertEqual(self.store.today_tasks(date(2026, 12, 8)), [])
        self.assertEqual(len(self.store.today_tasks(date(2026, 12, 7))), 1)

    def test_cleanup_counts_from_the_day_it_was_ticked(self):
        self.store.tasks.append(Task("Ancient but just ticked", date="2026-10-01", done=True, done_on="2026-12-08"))
        self.store.refresh_day(date(2026, 12, 8))
        self.assertEqual(len(self.store.tasks), 1)
        self.store.refresh_day(date(2027, 1, 8))  # 31 days after it was ticked
        self.assertEqual(self.store.tasks, [])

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
        self.assertEqual(self.store.due_reminders(datetime(2026, 12, 3, 9, 1)), [])

    def test_reminder_text(self):
        self.assertEqual(reminder_text(Task("dummy2", time="00:08")), ("dummy2", "00:08 · Medium priority"))
        self.assertEqual(reminder_text(Task("One LeetCode problem", time="07:00", priority=1, routine_id="r1")),
                         ("One LeetCode problem", "07:00 · High priority · Routine"))
        self.assertEqual(reminder_text(Task("Water plants", time="18:00", priority=3)),
                         ("Water plants", "18:00 · Low priority"))

    def test_reminder_only_at_its_time_not_caught_up_later(self):
        self.store.add_task("Morning", date="2026-12-03", time="09:00", remind=True)
        self.store.add_task("Now", date="2026-12-03", time="15:00", remind=True)
        due = self.store.due_reminders(datetime(2026, 12, 3, 15, 0, 4))
        self.assertEqual([t.title for t in due], ["Now"])  # 09:00 is long past: no late pop-up

    def test_reminder_survives_a_late_check(self):
        self.store.add_task("Now", date="2026-12-03", time="15:00", remind=True)
        self.assertEqual(len(self.store.due_reminders(datetime(2026, 12, 3, 15, 1, 30))), 1)
        self.assertEqual(self.store.due_reminders(datetime(2026, 12, 3, 15, 2, 1)), [])

    def test_reminder_just_before_midnight(self):
        self.store.add_task("Late", date="2026-12-03", time="23:59", remind=True)
        self.assertEqual(len(self.store.due_reminders(datetime(2026, 12, 4, 0, 0, 5))), 1)

    def test_edits_from_another_process_are_not_overwritten(self):
        board = Store(self.store.path)            # e.g. the TUI, opened earlier
        t = board.add_task("Reply to recruiter", time="15:00", remind=True)
        other = Store(self.store.path)            # e.g. `lockin notify` or `lockin add`
        other.mark_reminded([next(x for x in other.tasks if x.id == t.id)])
        other.add_task("Added from the CLI")
        board.toggle(t.id)                        # the board acts on its old copy
        final = Store(self.store.path)
        mine = next(x for x in final.tasks if x.id == t.id)
        self.assertTrue(mine.done)
        self.assertTrue(mine.reminded)
        self.assertIn("Added from the CLI", [x.title for x in final.tasks])


class DaylightSaving(Base):
    def setUp(self):
        super().setUp()
        import os, time
        self._tz = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        time.tzset()

    def tearDown(self):
        import os, time
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()
        super().tearDown()

    def test_reminder_in_the_hour_that_is_skipped(self):
        self.store.add_task("Skipped hour", date="2027-03-14", time="02:30", remind=True)
        seen = [len(self.store.due_reminders(datetime(2027, 3, 14, h, m))) for h, m in ((1, 59), (3, 0), (3, 30), (3, 31))]
        self.assertEqual(seen, [0, 0, 1, 1])   # comes at 03:30, the moment 02:30 would have been

    def test_repeated_hour_reminds_once(self):
        t = self.store.add_task("Repeated hour", date="2026-11-01", time="01:45", remind=True)
        first = datetime(2026, 11, 1, 1, 45)
        self.assertEqual(len(self.store.due_reminders(first)), 1)
        self.store.mark_reminded([t])
        self.assertEqual(self.store.due_reminders(datetime(2026, 11, 1, 1, 46, fold=1)), [])


class HandEditedData(Base):
    def test_nonsense_values_load_as_defaults(self):
        self.store.path.write_text(json.dumps({"tasks": [
            {"title": "Bad date", "date": "someday", "id": "a"},
            {"title": "Null date", "date": None, "id": "b", "priority": "high", "time": "99:99", "remind": True},
            {"title": "Done", "date": "2026-12-03", "done": True, "done_on": "yesterday-ish", "id": "c",
             "created": "????"}],
            "routines": [{"title": "R", "repeat": "fortnightly", "days": [9, -1, 2], "id": "r", "created": "x"},
                         {"title": "Once without a date", "repeat": "once", "id": "o"}]}))
        s = Store(self.store.path)
        a, b, c = s.tasks
        self.assertEqual((a.date, b.date), (date.today().isoformat(),) * 2)
        self.assertEqual((b.priority, b.time, b.remind), (1, None, False))
        self.assertEqual((c.done, c.done_on), (True, None))
        datetime.fromisoformat(c.created)
        r, o = s.routines
        self.assertEqual((r.repeat, r.days, r.created, o.repeat), ("daily", [2], None, "daily"))
        s.refresh_day(THU)          # and nothing downstream falls over
        s.today_tasks(THU)
        s.due_reminders()


class HistoryTests(Base):
    def setUp(self):
        super().setUp()
        self.h = History(self.store)

    def titles(self):
        return sorted(t.title for t in Store(self.store.path).tasks)

    def add(self, title, **kw):
        self.h.do("add", lambda: self.store.add_task(title, **kw))
        return self.store.tasks[-1]

    def test_undo_goes_newest_first_whatever_the_action(self):
        a = self.add("A", time="09:00")
        self.h.do("delete", lambda: self.store.delete_task(a.id))
        self.add("B")
        self.h.undo()
        self.assertEqual(self.titles(), [])
        self.h.undo()
        self.assertEqual(self.titles(), ["A"])
        self.assertEqual(self.store.tasks[0], a)
        self.h.redo()
        self.h.redo()
        self.assertEqual(self.titles(), ["B"])
        self.assertIsNone(self.h.redo())

    def test_edit_and_tick(self):
        a = self.add("A")
        self.h.do("edit", lambda: self.store.update_task(a.id, title="A2", priority=1))
        self.h.do("tick", lambda: self.store.toggle(a.id))
        self.h.undo()
        t = self.store.tasks[0]
        self.assertEqual((t.title, t.done, t.done_on), ("A2", False, None))
        self.h.undo()
        self.assertEqual((t.title, t.priority), ("A", 2))
        self.h.redo()
        self.h.redo()
        t = Store(self.store.path).tasks[0]
        self.assertEqual((t.title, t.priority, t.done), ("A2", 1, True))

    def test_keeps_five(self):
        for c in "ABCDEFG":
            self.add(c)
        for _ in range(5):
            self.assertIsNotNone(self.h.undo())
        self.assertIsNone(self.h.undo())
        self.assertEqual(self.titles(), ["A", "B"])

    def test_new_action_clears_redo_but_saving_nothing_does_not(self):
        a = self.add("A")
        self.add("B")
        self.h.undo()
        self.h.do("edit", lambda: self.store.update_task(a.id, title="A", time=None))
        self.assertEqual((len(self.h.undos), len(self.h.redos)), (1, 1))
        self.add("C")
        self.assertIsNone(self.h.redo())

    def test_routines_bring_their_task_along(self):
        self.h.do("add", lambda: self.store.add_routine("LeetCode", repeat="daily"))
        rid = self.store.routines[0].id
        self.h.undo()
        self.assertEqual((self.store.routines, self.store.tasks), ([], []))
        self.h.redo()
        for action in (lambda: self.store.delete_routine(rid),
                       lambda: self.store.update_routine(rid, active=False)):
            self.h.do("x", action)
            self.assertEqual(self.store.tasks, [])
            self.h.undo()
            self.store.refresh_day()  # must not add a second copy
            self.assertEqual((len(self.store.routines), self.titles()), (1, ["LeetCode"]))
            self.assertTrue(self.store.routines[0].active)

    def test_other_processes_changes_survive(self):
        a = self.add("A")
        self.h.do("edit", lambda: self.store.update_task(a.id, title="A2"))
        other = Store(self.store.path)
        other.add_task("From the CLI")
        other.mark_reminded(other.tasks[:1])
        self.h.undo()
        self.assertEqual(self.titles(), ["A", "From the CLI"])
        self.assertTrue(self.store.tasks[0].reminded)
        self.h.redo()
        Store(self.store.path).delete_task(a.id)
        self.assertFalse(self.h.undo()[1])  # it's gone: nothing to put back
        self.assertEqual(self.titles(), ["From the CLI"])


if __name__ == "__main__":
    unittest.main()
