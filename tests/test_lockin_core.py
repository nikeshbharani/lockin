"""Run from the repo's folder: python3 -m unittest tests.test_lockin_core"""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

import lockin_core
import lockin_dates
from lockin_core import History, Routine, Store, Task, reminder_text, sort_routines, sort_tasks
from lockin_dates import fmt_stamp, ordinal, parse_date, parse_time, plan_date, upcoming_heading
from tests import SHARED, close_databases

THU = date(2026, 12, 3)   # Thursday
SAT = date(2026, 12, 5)   # Saturday


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / "lockin.db")

    def tearDown(self):
        close_databases()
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

    def test_dates_at_the_edges(self):
        # 29/2 typed after this year's has gone: next year has none, so say so (not a raw Python error)
        with self.assertRaisesRegex(ValueError, "no 29 Feb in 2029.*29/2/2032"):
            parse_date("29/2", date(2028, 9, 15))  # 199 days after the last one, none next year
        with self.assertRaisesRegex(ValueError, "no 29 Feb in 2026. Next one: 29/2/2028"):
            parse_date("29/2", THU)
        with self.assertRaisesRegex(ValueError, "no 29 Feb in 2027"):
            parse_date("29/2/27", THU)
        # a day/month without a year is the nearest one, before or after (plan_date refuses a past one)
        self.assertEqual(parse_date("2/12", THU), "2026-12-02")
        self.assertEqual(parse_date("1/11", THU), "2026-11-01")    # 32 days back beats 333 ahead
        self.assertEqual(parse_date("11/11", date(2026, 12, 13)), "2026-11-11")
        self.assertEqual(parse_date("15/12", date(2027, 1, 5)), "2026-12-15")  # across New Year too
        self.assertEqual(parse_date("5/1", date(2026, 12, 28)), "2027-01-05")
        self.assertEqual(parse_date("1/7", THU), "2026-07-01")     # 155 days back beats 210 ahead
        self.assertEqual(parse_date("1/6", THU), "2027-06-01")     # 180 ahead beats 185 back
        self.assertEqual(parse_date("3/6", date(2026, 12, 3)), "2027-06-03")  # 183 back vs 182 ahead
        self.assertEqual(parse_date("29/2", date(2028, 7, 1)), "2028-02-29")  # 4 months back: that one
        with self.assertRaisesRegex(ValueError, "no 29 Feb in 2029"):        # 9 months back: too long ago
            parse_date("29/2", date(2028, 12, 1))
        self.assertEqual(parse_date("29/2", date(2028, 3, 1)), "2028-02-29")
        self.assertEqual(parse_date("29/2", date(2028, 1, 10)), "2028-02-29")
        self.assertEqual(parse_date("31/12", date(2026, 12, 31)), "2026-12-31")  # today, not next year
        # past the last date Python knows: a readable error, never an OverflowError crash
        for text, base in [("+99999999", THU), ("tomorrow", date.max), ("fri", date.max), ("+1", date.max)]:
            with self.assertRaisesRegex(ValueError, "too far ahead"):
                parse_date(text, base)


class PlanDateTests(unittest.TestCase):
    """The date typed for a task or a one-date routine must be today or later (and not absurdly far out)."""

    def test_today_and_later_are_fine(self):
        for text, want in [("", "2026-12-03"), ("today", "2026-12-03"), ("tomorrow", "2026-12-04"),
                           ("+3", "2026-12-06"), ("fri", "2026-12-04"), ("2026-12-03", "2026-12-03"),
                           ("25/12", "2026-12-25"), ("1/1", "2027-01-01"),  # 1/1 is next year's: not refused
                           ("3/12", "2026-12-03"), ("1/6", "2027-06-01"),  # nearer next year than last
                           ("2031-12-03", "2031-12-03")]:                    # exactly 5 years: allowed
            self.assertEqual(plan_date(text, THU), want, text)

    def test_passed_dates_are_refused(self):
        for text in ("2026-12-02", "20261202", "2/12/2026", "1/1/1", "1/1/0", "1970-01-01", "2/12/26",
                     "2/12", "15/11", "1/11", "1/7"):  # a day/month nearer behind than ahead has passed
            with self.assertRaisesRegex(ValueError, "has passed: today is 3 Dec 2026"):
                plan_date(text, THU)
        with self.assertRaisesRegex(ValueError, "1 Jan 2001 has passed"):  # says how it was read
            plan_date("1/1/1", THU)

    def test_far_future_is_refused(self):
        for text in ("2031-12-04", "1/1/99", "+1827", "9999-12-31"):
            with self.assertRaisesRegex(ValueError, "over 5 years away"):
                plan_date(text, THU)
        self.assertEqual(plan_date("+1826", THU), "2031-12-03")
        # from 29 Feb the limit is 28 Feb five years on (no 29 Feb in 2033)
        self.assertEqual(plan_date("2033-02-28", date(2028, 2, 29)), "2033-02-28")
        with self.assertRaises(ValueError):
            plan_date("2033-03-01", date(2028, 2, 29))
        self.assertEqual(plan_date("tomorrow", date(9998, 6, 1)), "9998-06-02")  # limit capped at year 9999

    def test_unreadable_text_still_says_how_to_type_it(self):
        for text in ("yesterday", "-1", "abc", "32/12", "12/25", "2026-13-01"):
            with self.assertRaisesRegex(ValueError, "Can't read date"):
                plan_date(text, THU)

    def test_editing_keeps_a_passed_date_left_as_it_was(self):
        # an overdue task: the form shows its ISO date; saving it unchanged keeps it overdue
        self.assertEqual(plan_date("2026-11-20", THU, current="2026-11-20", shown="2026-11-20"), "2026-11-20")
        self.assertEqual(plan_date(" 2026-11-20 ", THU, current="2026-11-20", shown="2026-11-20"), "2026-11-20")
        # (Windows shows such a task's date as empty)
        self.assertEqual(plan_date("", THU, current="2026-11-20", shown=""), "2026-11-20")
        # typing the same date another way is fine too
        self.assertEqual(plan_date("20/11/2026", THU, current="2026-11-20", shown="2026-11-20"), "2026-11-20")
        # but moving it to a different passed day is not
        with self.assertRaisesRegex(ValueError, "has passed"):
            plan_date("2026-11-21", THU, current="2026-11-20", shown="2026-11-20")
        # moving it forward is
        self.assertEqual(plan_date("today", THU, current="2026-11-20", shown="2026-11-20"), "2026-12-03")

    def test_form_left_open_over_midnight(self):
        # opened on the 3rd showing "today"; saved after midnight with the field untouched: the task stays
        # on the 3rd instead of silently moving to the 4th...
        self.assertEqual(plan_date("today", date(2026, 12, 4), current="2026-12-03", shown="today"), "2026-12-03")
        # ...and a new task typed as the 3rd is refused once the 3rd is over
        with self.assertRaisesRegex(ValueError, "has passed"):
            plan_date("2026-12-03", date(2026, 12, 4))

    def test_wrong_clock(self):
        # clock stuck in 1970: relative dates work, a real date is flagged with the clock as the likely cause
        self.assertEqual(plan_date("tomorrow", date(1970, 1, 1)), "1970-01-02")
        with self.assertRaisesRegex(ValueError, "today is 1 Jan 1970"):
            plan_date("2026-12-25", date(1970, 1, 1))
        # clock far ahead: the message names the day the computer thinks it is
        with self.assertRaisesRegex(ValueError, "today is 1 Jan 2099"):
            plan_date("2026-12-25", date(2099, 1, 1))

    def test_time_zones(self):
        # 'today' is the local day by the clock, the same day the Today tab is built from (see refresh_day):
        # just after midnight in Tokyo it is already the 4th there while UTC is still on the 3rd
        import os, subprocess, sys
        code = ("import sys; sys.path.insert(0, %r); from lockin_dates import plan_date; "
                "from datetime import date; print(plan_date('today'), date.today())") % str(SHARED)
        for tz in ("Asia/Tokyo", "Pacific/Kiritimati", "Pacific/Pago_Pago", "UTC"):
            out = subprocess.run([sys.executable, "-c", code], env={**os.environ, "TZ": tz},
                                 capture_output=True, text=True, check=True).stdout.split()
            self.assertEqual(out[0], out[1], tz)


class RoutineTests(Base):
    def test_passed(self):
        r = Routine("Dentist", "once", date="2026-12-03")
        self.assertFalse(r.passed(THU))            # its day: not over yet
        self.assertTrue(r.passed(date(2026, 12, 4)))
        self.assertFalse(Routine("a", "daily").passed(SAT))
        self.assertFalse(Routine("a", "once").passed(SAT))  # no date at all (hand-edited data)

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
    def test_routine_sorting(self):
        rs = [Routine("Low early", time="06:00", priority=3), Routine("high untimed", priority=1),
              Routine("High late", time="21:00", priority=1), Routine("b same", time="08:00", priority=2),
              Routine("A same", time="08:00", priority=2), Routine("High at 8", time="08:00", priority=1)]
        by_time = ["Low early", "High at 8", "A same", "b same", "High late", "high untimed"]
        by_pri = ["High at 8", "High late", "high untimed", "A same", "b same", "Low early"]
        names = lambda mode: [r.title for r in sort_routines(rs, mode)]
        self.assertEqual((names("time"), names("priority")), (by_time, by_pri))
        for r in rs:  # pausing any of them moves nothing
            r.active = False
            self.assertEqual((names("time"), names("priority")), (by_time, by_pri))

    def test_routine_sort_setting(self):
        st = self.store
        self.assertEqual(st.routine_sort, "time")
        st.set_routine_sort("priority")
        self.assertEqual(st.settings["sort"], "priority")
        st.set_sort("time")  # Today's sort is its own
        again = Store(st.path)
        self.assertEqual((again.routine_sort, again.settings["sort"]), ("priority", "time"))
        st.settings["routine_sort"] = 5  # hand-edited
        self.assertEqual(st.routine_sort, "time")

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


@unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset to switch time zones (not on Windows)")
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
        for title in ("Bad date", "Null date", "Done"):
            self.store.add_task(title, date="2026-12-03")
        self.store.add_routine("R")
        self.store.add_routine("Once without a date")
        self.store.log.close()
        db = sqlite3.connect(self.store.path)  # lockin.db, edited by hand
        with db:
            db.execute("UPDATE tasks SET date = 'someday' WHERE title = 'Bad date'")
            db.execute("UPDATE tasks SET date = NULL, priority = 'high', time = '99:99', remind = 1"
                       " WHERE title = 'Null date'")
            db.execute("UPDATE tasks SET done_at = 'yesterday-ish', created_at = '????' WHERE title = 'Done'")
            db.execute("""UPDATE routines SET repeat = '{"repeat": "fortnightly", "days": [9, -1, 2]}',"""
                       " created_at = 'x' WHERE title = 'R'")
            db.execute("""UPDATE routines SET repeat = '{"repeat": "once"}' WHERE title = 'Once without a date'""")
        db.close()
        s = Store(self.store.path)
        a, b, c = [t for t in s.tasks if not t.routine_id]  # (the routines' own tasks left out)
        self.assertEqual((a.date, b.date), (date.today().isoformat(),) * 2)
        self.assertEqual((b.priority, b.time, b.remind), (1, None, False))
        self.assertEqual((c.done, c.done_on or c.date), (True, "2026-12-03"))  # no day for the tick: its own
        datetime.fromisoformat(c.created)
        r, o = s.routines
        self.assertEqual((r.repeat, r.days, r.created, o.repeat), ("daily", [2], None, "daily"))  # (days 9, -1 dropped)
        s.refresh_day(THU)          # and nothing downstream falls over
        s.today_tasks(THU)
        s.due_reminders()

class DateOrderTests(Base):
    """Is 5/12 the 5th of December or May 12th? Typed dates follow the region (or the date_order setting)."""

    def detect(self, **env):
        """detect_date_order() with only these locale variables set."""
        from unittest import mock
        clean = {k: v for k, v in os.environ.items() if k not in ("LC_ALL", "LC_TIME", "LANG")}
        with mock.patch.dict(os.environ, {**clean, **env}, clear=True), mock.patch.object(sys, "platform", "linux"):
            lockin_dates.detect_date_order.cache_clear()
            try:
                return lockin_dates.detect_date_order()
            finally:
                lockin_dates.detect_date_order.cache_clear()

    def test_patterns(self):
        o = lockin_dates._order_of
        # POSIX (nl_langinfo) and Windows (short date) patterns
        for pat, want in [("%m/%d/%Y", "mdy"), ("%d/%m/%y", "dmy"), ("%d.%m.%Y", "dmy"), ("%Y-%m-%d", "ymd"),
                          ("%Y年%m月%d日", "ymd"), ("%e %b %Y", "dmy"), ("%-m/%-d/%y", "mdy"),
                          ("M/d/yyyy", "mdy"), ("dd-MM-yyyy", "dmy"), ("yyyy/MM/dd", "ymd"), ("d.M.yyyy", "dmy"),
                          ("%H:%M", None), ("", None), ("%y/%d/%m", None)]:  # y-d-m isn't a real order: ignored
            self.assertEqual(o(pat), want, pat)

    def test_region_detection(self):
        self.assertEqual(self.detect(LANG="en_US.UTF-8")[0], "mdy")
        self.assertEqual(self.detect(LANG="en_IN.UTF-8")[0], "dmy")
        self.assertEqual(self.detect(LANG="en_GB.UTF-8")[0], "dmy")
        self.assertEqual(self.detect(LANG="ja_JP.UTF-8")[0], "ymd")
        self.assertEqual(self.detect(LANG="en_PH.UTF-8")[0], "mdy")
        self.assertEqual(self.detect(LANG="de_DE.UTF-8@euro")[0], "dmy")
        # no region chosen: day first, the most common (C's own %m/%d/%y says nothing about the user)
        for env in ({}, {"LANG": "C"}, {"LANG": "C.UTF-8"}, {"LANG": "POSIX"}, {"LANG": ""}):
            self.assertEqual(self.detect(**env), ("dmy", "the default, as no region is set"), env)
        # dates follow LC_TIME, which LC_ALL overrides
        self.assertEqual(self.detect(LANG="en_US.UTF-8", LC_TIME="en_IN.UTF-8")[0], "dmy")
        self.assertEqual(self.detect(LANG="en_IN.UTF-8", LC_TIME="en_US.UTF-8")[0], "mdy")
        self.assertEqual(self.detect(LC_ALL="en_US.UTF-8", LC_TIME="en_IN.UTF-8")[0], "mdy")
        self.assertIn("en_US.UTF-8", self.detect(LANG="en_US.UTF-8")[1])
        # a made-up name, or one not installed: falls back to the country, else day first
        self.assertEqual(self.detect(LANG="xx_US.UTF-8")[0], "mdy")
        self.assertEqual(self.detect(LANG="garbage")[0], "dmy")
        # looking it up leaves the program's own locale as it was
        import locale
        before = locale.setlocale(locale.LC_TIME)
        self.detect(LANG="en_US.UTF-8")
        self.assertEqual(locale.setlocale(locale.LC_TIME), before)

    def test_month_first(self):
        for text, want in [("12/25", "2026-12-25"), ("12/5", "2026-12-05"), ("1/2", "2027-01-02"),
                           ("12/25/2026", "2026-12-25"), ("1/2/27", "2027-01-02"), ("12-25", "2026-12-25"),
                           ("2026/12/25", "2026-12-25"), ("2026-12-25", "2026-12-25"), ("fri", "2026-12-04")]:
            self.assertEqual(parse_date(text, THU, "mdy"), want, text)
        with self.assertRaisesRegex(ValueError, "Can't read date '25/12'. Try 12/25"):
            parse_date("25/12", THU, "mdy")
        with self.assertRaisesRegex(ValueError, "Next one: 2/29/2028"):
            parse_date("2/29", THU, "mdy")
        with self.assertRaisesRegex(ValueError, "has passed"):  # nearest rule, month first: 11 Nov
            plan_date("11/11", date(2026, 12, 13), order="mdy")

    def test_day_first_unchanged(self):
        self.assertEqual(parse_date("12/5", THU, "dmy"), "2027-05-12")
        self.assertEqual(parse_date("5/12/2026", THU, "dmy"), "2026-12-05")
        self.assertEqual(parse_date("2026/12/25", THU, "dmy"), "2026-12-25")  # 4-digit year first: clear anyway
        self.assertEqual(parse_date("12/5", THU), parse_date("12/5", THU, "dmy"))  # the default
        self.assertEqual(parse_date("12/5", THU, "bogus"), "2027-05-12")       # unknown order: day first

    def test_year_first(self):
        # Japan etc.: with a year it's y/m/d; without one, month/day
        for text, want in [("2026/12/25", "2026-12-25"), ("26/12/25", "2026-12-25"), ("12/25", "2026-12-25"),
                           ("12/5", "2026-12-05")]:
            self.assertEqual(parse_date(text, THU, "ymd"), want, text)

    def test_setting_overrides_region(self):
        st = self.store
        self.assertEqual(st.date_order, lockin_dates.detect_date_order()[0])  # auto by default
        st.set_date_order("mdy")
        self.assertEqual(Store(st.path).date_order, "mdy")  # saved
        st.set_date_order("dmy")
        self.assertEqual(st.date_order, "dmy")
        st.set_date_order("auto")
        self.assertNotIn("date_order", st.settings)
        with self.assertRaises(ValueError):
            st.set_date_order("dym")
        st.settings["date_order"] = "nonsense"  # hand-edited: ignored, region used
        self.assertEqual(st.date_order, lockin_dates.detect_date_order()[0])


class UpcomingTests(Base):
    """Tasks scheduled for later days: the Upcoming list (l in the TUI, lockin upcoming, Coming up on Windows)."""

    def test_grouped_by_day_soonest_first(self):
        st = self.store
        st.add_task("today", date="2026-12-03")
        st.add_task("late low", date="2026-12-05", priority=3)
        st.add_task("next year", date="2027-06-01")
        st.add_task("timed", date="2026-12-05", time="09:00")
        st.add_task("late high", date="2026-12-05", priority=1)
        st.add_task("tomorrow", date="2026-12-04")
        days = st.upcoming(THU)
        self.assertEqual([d for d, _ in days], ["2026-12-04", "2026-12-05", "2027-06-01"])
        # within a day: by time (untimed last), then priority
        self.assertEqual([t.title for t in days[1][1]], ["timed", "late high", "late low"])
        self.assertNotIn("today", [t.title for _, ts in days for t in ts])
        self.assertEqual(len(st.upcoming_tasks(THU)), 5)

    def test_joins_today_on_its_day(self):
        t = self.store.add_task("Dentist", date="2026-12-04")
        self.assertIn(t, self.store.upcoming_tasks(THU))
        self.assertNotIn(t, self.store.today_tasks(THU))
        nxt = date(2026, 12, 4)
        self.store.refresh_day(nxt)
        self.assertIn(t.id, [x.id for x in self.store.today_tasks(nxt)])
        self.assertEqual(self.store.upcoming_tasks(nxt), [])

    def test_clock_went_back(self):
        # a task for "today" ticked, then the clock goes back a day: it's ahead of the clock now, but already
        # finished today, so it stays in Today's Done rather than showing up as coming up
        t = self.store.add_task("Gym", date="2026-12-04")
        t.done, t.done_on = True, "2026-12-03"
        self.assertNotIn(t, self.store.upcoming_tasks(THU))
        self.assertIn(t, self.store.today_tasks(THU))
        # an open one is simply upcoming again (so it can still be seen, edited or deleted)
        u = self.store.add_task("Read", date="2026-12-04")
        self.assertIn(u, self.store.upcoming_tasks(THU))

    def test_headings(self):
        d = date(2026, 12, 14)
        for iso, want in [("2026-12-15", ("Tomorrow · Tue 15 Dec", "")),
                          ("2026-12-18", ("Fri 18 Dec", "in 4 days")),
                          ("2026-12-27", ("Sun 27 Dec", "in 13 days")),
                          ("2026-12-28", ("Mon 28 Dec", "in 2 weeks")),
                          ("2027-01-01", ("Fri 1 Jan 2027", "in 2 weeks")),  # another year: the year shows
                          ("2027-02-12", ("Fri 12 Feb 2027", "in 2 months")),
                          ("2027-06-01", ("Tue 1 Jun 2027", "in 6 months")),
                          ("2027-12-14", ("Tue 14 Dec 2027", "in a year")),
                          ("2031-12-14", ("Sun 14 Dec 2031", "in 5 years"))]:
            self.assertEqual(upcoming_heading(iso, d), want, iso)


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


class TitleTests(Base):
    def test_clean_title(self):
        for text, want in [("  Gym ", "Gym"), ("line1\nline2\r\n\tline3", "line1 line2 line3"), ("a  b", "a  b"),
                           ("\x1b[2J\x1b[1;31mred\x07\x9b", "red"), ("a\0b", "ab"), ("a\u2028b", "a b"), (" \n\t", ""),
                           ("-5kg <b> & 100%", "-5kg <b> & 100%"), ("नमस्ते 👨‍👩‍👧 日本語 e\u0301", "नमस्ते 👨‍👩‍👧 日本語 e\u0301")]:
            self.assertEqual(lockin_core.clean_title(text), want, repr(text))

    def test_blank_titles_are_refused(self):
        s = self.store
        t, r = s.add_task("A\nB"), s.add_routine("R\x1b[0m")
        self.assertEqual((t.title, r.title), ("A B", "R"))
        for blank in ("", "   ", "\n", "\x1b[31m"):
            for change in (lambda: s.add_task(blank), lambda: s.add_routine(blank),
                           lambda: s.update_task(t.id, title=blank), lambda: s.update_routine(r.id, title=blank)):
                with self.assertRaisesRegex(ValueError, "Give the (task|routine) a name"):
                    change()
        self.assertEqual(sorted(x.title for x in Store(s.path).tasks), ["A B", "R"])

    def test_titles_saved_before_load_clean(self):
        t = self.store.add_task("A")
        with self.store.log.transaction() as tx:
            tx.execute("UPDATE tasks SET title = ? WHERE id = ?", ("old\nbad\x1b[31m", t.id))
        self.assertEqual(Store(self.store.path).tasks[0].title, "old bad")


if __name__ == "__main__":
    unittest.main()
