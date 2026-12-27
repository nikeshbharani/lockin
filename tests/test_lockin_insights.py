"""Run from the repo's folder: python3 -m unittest tests.test_lockin_insights"""
import itertools
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from lockin_core import History, Routine, Store, Task
from lockin_insights import (KEEP_DAYS, WEEKS, Day, Figures, Insights, Stuck, change_stamp, day_text, grid_start,
                             keep_for_now, stuck_tasks, trend_text, weekend_hint)
from tests import close_databases

TODAY = date(2026, 12, 23)  # a Wednesday
ids = itertools.count(1)


def ago(n: int) -> date:
    return TODAY - timedelta(days=n)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / "lockin.db", source="tui")
        self.since(ago(400))

    def tearDown(self):
        self.store.log.close()
        close_databases()
        self.dir.cleanup()

    def since(self, d: date) -> None:
        with self.store.log.transaction() as tx:
            self.store.log.set_meta(tx, "recording_since", d.isoformat())

    def put(self, d: date, title: str, outcome: str = "done", routine: str | None = None,
            estimated: int = 0, done_at: str | None = None) -> None:
        """A day's record for one task, as LockIN writes it when the day ends."""
        # a paused routine, or one missed while LockIN wasn't running, never had a task: only the routine is named
        tid = None if outcome == "paused" or (estimated and routine) else f"t{next(ids)}"
        with self.store.log.transaction() as tx:
            if tid:
                stamp = done_at or (f"{d.isoformat()}T09:00:00+05:30" if outcome == "done" else None)
                tx.execute("INSERT INTO tasks(id, title, priority, date, kind, routine_id, done_at)"
                           " VALUES(?,?,?,?,?,?,?)",
                           (tid, title, 2, d.isoformat(), "routine" if routine else "task", routine, stamp))
            if routine:
                tx.execute("INSERT OR IGNORE INTO routines(id, title, repeat, priority, active)"
                           " VALUES(?,?,?,?,1)", (routine, title, '{"repeat": "daily"}', 2))
            tx.execute("INSERT INTO task_days(day, task_id, routine_id, outcome, estimated) VALUES(?,?,?,?,?)",
                       (d.isoformat(), tid, routine, outcome, estimated))

    def insights(self) -> Insights:
        return Insights(self.store, TODAY)


class Squares(Base):
    def test_the_grid_is_a_year_of_whole_weeks_ending_today(self):
        days = self.insights().days()
        self.assertEqual(days[0].day, grid_start(TODAY))
        self.assertEqual(days[0].day.weekday(), 0)
        self.assertEqual(days[-1].day, TODAY)
        self.assertEqual(len(days), (WEEKS - 1) * 7 + TODAY.weekday() + 1)
        self.assertTrue(days[-1].today)

    def test_shades_follow_the_share_done_not_the_count(self):
        cases = {1: (3, 3), 2: (2, 3), 3: (1, 3), 4: (0, 3), 5: (10, 10), 6: (3, 4), 7: (1, 2)}
        for n, (done, due) in cases.items():
            for i in range(due):
                self.put(ago(n), f"task {i}", "done" if i < done else "carried")
        ins = self.insights()
        levels = {n: ins.day("all", ago(n)).level for n in cases}
        self.assertEqual(levels, {1: 4, 2: 2, 3: 1, 4: 0, 5: 4, 6: 3, 7: 2})
        self.assertIsNone(ins.day("all", ago(8)).level)  # nothing due

    def test_paused_routines_are_not_due(self):
        self.put(ago(1), "Gym", "paused", routine="r1")
        self.put(ago(1), "Read", "done")
        x = self.insights().day("all", ago(1))
        self.assertEqual((x.done, x.due, x.level), (1, 1, 4))

    def test_days_before_full_records_know_only_what_was_done(self):
        self.since(ago(5))
        self.put(ago(9), "Old one", "done")
        ins = self.insights()
        old, empty = ins.day("all", ago(9)), ins.day("all", ago(10))
        self.assertEqual((old.known, old.level), (False, 2))
        self.assertIn("only finished tasks", day_text(old, TODAY, ins.since))
        self.assertIn("before LockIN's records", day_text(empty, TODAY, ins.since))
        self.assertEqual(day_text(ins.day("all", ago(3)), TODAY, ins.since), "Sun 20 Dec · nothing due")

    def test_no_records_at_all(self):
        self.since(TODAY)
        ins = self.insights()
        self.assertTrue(all(x.level is None for x in ins.days()))
        f = ins.figures()
        self.assertEqual((f.streak, f.longest, f.total, f.rate, f.best, f.half_by), (0, 0, 0, None, None, None))

    def test_estimated_days_say_so(self):
        self.put(ago(2), "Gym", "missed", routine="r1", estimated=1)
        ins = self.insights()
        x = ins.day("all", ago(2))
        self.assertEqual((x.done, x.due, x.level, x.estimated), (0, 1, 0, True))
        self.assertEqual(day_text(x, TODAY, ins.since),
                         "Mon 21 Dec · 0 of 1 done · not done: Gym · worked out: LockIN wasn't open")

    def test_today_comes_from_the_board(self):
        a = self.store.add_task("Write report", date=TODAY.isoformat())
        self.store.add_task("Call mom", date=TODAY.isoformat())
        self.store.add_task("Later", date=(TODAY + timedelta(days=3)).isoformat())
        self.store.tasks[0].done, self.store.tasks[0].done_on = True, TODAY.isoformat()
        ins = self.insights()
        x = ins.day("all", TODAY)
        self.assertEqual((x.done, x.due, x.left, x.level), (1, 2, ["Call mom"], 2))
        self.assertEqual(day_text(x, TODAY, ins.since), "Today · 1 of 2 so far · open: Call mom")
        self.assertIsNone(ins.day("all", TODAY + timedelta(days=1)))
        self.assertIsNone(ins.day("all", grid_start(TODAY) - timedelta(days=1)))
        del a

    def test_yesterday_and_the_rest_are_named(self):
        self.put(ago(1), "A", "done")
        self.put(ago(1), "B", "missed", routine="r1")
        ins = self.insights()
        self.assertEqual(day_text(ins.day("all", ago(1)), TODAY, ins.since),
                         "Yesterday · 1 of 2 done · not done: B")


class Filters(Base):
    def setUp(self):
        super().setUp()
        self.put(ago(1), "Gym", "done", routine="r1")
        self.put(ago(1), "Read", "missed", routine="r2")
        self.put(ago(1), "Report", "carried")
        self.put(ago(1), "Email", "done")

    def test_each_filter_counts_its_own(self):
        ins = self.insights()
        got = {k: (ins.day(k, ago(1)).done, ins.day(k, ago(1)).due)
               for k in ("all", "routines", "tasks", "routine:r1", "routine:r2", "routine:gone")}
        self.assertEqual(got, {"all": (2, 4), "routines": (1, 2), "tasks": (1, 2),
                               "routine:r1": (1, 1), "routine:r2": (0, 1), "routine:gone": (0, 0)})

    def test_the_filters_list_names_each_routine(self):
        self.store.add_routine("Gym", time="07:00")
        self.store.add_routine("Stretch")
        keys = [label for _, label in self.insights().filters()]
        self.assertEqual(keys, ["All", "Routines", "Tasks", "Gym", "Stretch"])

    def test_goals_and_one_goal(self):
        st = self.store
        a, b = st.add_goal("Learn Rust"), st.add_goal("Run 10K")
        book = st.add_step(a.id, "Book")
        ch = st.add_step(book.id, "chapter 1")
        gone = st.add_step(a.id, "gone")
        run = st.add_step(b.id, "run")
        for step, n, outcome in ((ch, 1, "done"), (gone, 2, "done"), (run, 1, "carried")):
            self.put(ago(n), "x", outcome)
            with st.log.transaction() as tx:
                tx.execute("UPDATE tasks SET kind = 'goal', goal_id = ? WHERE id = (SELECT id FROM tasks ORDER BY rowid DESC"
                           " LIMIT 1)", (step.id,))
        st.delete_goal(gone.id)
        ins = self.insights()
        got = lambda k, n=1: (ins.day(k, ago(n)).done, ins.day(k, ago(n)).due)
        self.assertEqual((got("goals"), got(f"goal:{a.id}"), got(f"goal:{b.id}")), ((1, 2), (1, 1), (0, 1)))
        self.assertEqual(got(f"goal:{a.id}", 2), (1, 1))            # a step deleted since still counts for its goal
        self.assertEqual((got("tasks"), got("all")), ((1, 2), (3, 6)))  # and none of them are one-off tasks
        self.assertEqual([k for _, k in ins.filters()], ["All", "Routines", "Tasks", "Goals", "Learn Rust", "Run 10K"])

    def test_no_goals_no_goals_filter(self):
        self.assertNotIn("goals", dict(self.insights().filters()))

    def test_one_routine_is_done_or_not(self):
        ins = self.insights()
        self.assertEqual((ins.day("routine:r1", ago(1)).level, ins.day("routine:r2", ago(1)).level), (4, 0))


class Streaks(Base):
    def test_streak_and_longest(self):
        for n in (1, 2, 3, 10, 11, 12, 13, 14):
            self.put(ago(n), "x", "done")
        self.put(ago(4), "y", "carried")  # a day with nothing done breaks it
        f = self.insights().figures()
        self.assertEqual((f.streak, f.longest), (3, 5))

    def test_today_not_done_yet_does_not_break_it(self):
        self.put(ago(1), "x", "done")
        self.store.add_task("Open today", date=TODAY.isoformat())
        self.assertEqual(self.insights().figures().streak, 1)
        self.assertEqual(self.insights().figures("tasks").streak, 1)

    def test_a_routine_streak_skips_days_it_was_not_due(self):
        for n in (1, 3, 5, 8):  # Mon/Wed/Fri-ish
            self.put(ago(n), "Gym", "done", routine="r1")
        self.put(ago(10), "Gym", "missed", routine="r1")
        self.put(ago(12), "Gym", "done", routine="r1")
        f = self.insights().figures("routine:r1")
        self.assertEqual((f.streak, f.longest), (4, 4))
        self.assertEqual(self.insights().figures("all").streak, 1)  # "All" breaks on empty days, like the top bar

    def test_all_matches_the_top_bar(self):
        for n in range(1, 6):
            self.put(ago(n), "x", "done")
        self.assertEqual(self.insights().figures().streak, self.store.streak(TODAY))


class Rates(Base):
    def test_last_30_days_and_the_trend(self):
        for n in range(1, 31):  # 3 of 4 a day
            for i in range(4):
                self.put(ago(n), f"t{i}", "done" if i < 3 else "missed", routine=f"r{i}")
        for n in range(31, 61):  # 1 of 2 a day
            self.put(ago(n), "a", "done")
            self.put(ago(n), "b", "carried")
        f = self.insights().figures()
        self.assertEqual((f.rate, f.rate_before), (75, 50))
        self.assertEqual(trend_text(f), "up 25 points on the 30 days before")

    def test_no_trend_from_a_few_days(self):
        for n in range(1, 31):
            self.put(ago(n), "a", "done")
        self.put(ago(40), "b", "missed", routine="r1")
        f = self.insights().figures()
        self.assertEqual((f.rate, f.rate_before, trend_text(f)), (100, None, ""))

    def test_trend_words(self):
        self.assertEqual(trend_text(Figures(rate=60, rate_before=61)), "down 1 point on the 30 days before")
        self.assertEqual(trend_text(Figures(rate=60, rate_before=60)), "the same as the 30 days before")

    def test_this_week_runs_from_monday_to_today(self):
        self.put(ago(1), "Tue", "done")       # Tuesday
        self.put(ago(2), "Mon", "missed", routine="r1")
        self.put(ago(3), "Sun", "done")       # last week
        self.store.add_task("Today", date=TODAY.isoformat())
        f = self.insights().figures()
        self.assertEqual((f.week_done, f.week_due), (1, 3))

    def test_total_for_the_year(self):
        self.put(ago(1), "a", "done")
        self.put(ago(1), "b", "done")
        self.put(ago(200), "c", "done")
        self.put(ago(500), "too old", "done")
        f = self.insights().figures()
        self.assertEqual((f.total, f.active_days), (3, 2))


class Weekdays(Base):
    def test_best_and_toughest_day(self):
        for week in range(4):
            for wd_ago in range(1, 8):
                d = ago(wd_ago + 7 * week)
                saturday = d.weekday() == 5
                self.put(d, "a", "missed" if saturday else "done", routine="r1")
                self.put(d, "b", "done" if d.weekday() == 1 else "missed", routine="r2")
        f = self.insights().figures()
        self.assertEqual(f.best, ("Tuesday", 100))
        self.assertEqual(f.toughest, ("Saturday", 0))

    def test_not_until_there_are_a_few_weeks(self):
        for n in range(1, 14):
            self.put(ago(n), "a", "done" if n % 2 else "missed", routine="r1")
        self.assertIsNone(self.insights().figures().best)

    def test_all_days_equal_names_none(self):
        for n in range(1, 29):
            self.put(ago(n), "a", "done")
        self.assertEqual((self.insights().figures().best, self.insights().figures().toughest), (None, None))


class UsualDay(Base):
    def days(self, *done, first=1, due=8, **kw):
        for n, k in enumerate(done, first):
            for i in range(due):
                self.put(ago(n), f"task {i}", "done" if i < k else "carried", **kw)

    def usual(self, key="all"):
        return self.insights().figures(key).usual

    def test_the_middle_day_so_one_odd_day_does_not_move_it(self):
        self.days(4, 4, 8, 4, 0, 4, 5)
        self.assertEqual(self.usual(), 4)

    def test_between_two_it_rounds_up(self):
        self.days(2, 2, 2, 2, 3, 3, 3, 3)
        self.assertEqual(self.usual(), 3)

    def test_needs_seven_days_with_something_due(self):
        self.days(3, 3, 3, 3, 3, 3)
        self.assertIsNone(self.usual())
        self.days(3, first=30)                       # the 30th day back still counts, the 31st doesn't
        self.assertEqual(self.usual(), 3)

    def test_older_days_and_days_lockin_did_not_run_are_left_out(self):
        self.days(*[2] * 7)
        self.days(*[0] * 9, first=8, estimated=1)
        self.days(*[8] * 30, first=31)
        self.assertEqual(self.usual(), 2)

    def test_nothing_from_before_full_records(self):
        self.since(ago(5))
        self.days(*[3] * 10)
        self.assertIsNone(self.usual())

    def test_today_is_left_out(self):
        self.days(*[1] * 6)
        for i in range(5):
            self.store.add_task(f"now {i}", date=TODAY.isoformat(), done=True, done_on=TODAY.isoformat())
        self.assertIsNone(self.usual())

    def test_never_says_none(self):
        self.days(*[0] * 10)
        self.assertIsNone(self.usual())

    def test_only_under_all(self):
        for n in range(1, 11):
            self.put(ago(n), "Gym", routine="g")
        self.assertEqual(self.usual(), 1)
        for key in ("routines", "tasks", "routine:g", "goals"):
            self.assertIsNone(self.usual(key), key)


class Timing(Base):
    def test_half_done_by(self):
        for i, t in enumerate(["07:10", "08:00", "09:30", "13:00", "21:45"]):
            self.put(ago(i + 1), "x", "done", done_at=f"{ago(i + 1).isoformat()}T{t}:00+05:30")
        self.assertEqual(self.insights().figures().half_by, "09:30")

    def test_needs_a_few_and_skips_unknown_times(self):
        for i in range(4):
            self.put(ago(i + 1), "x", "done", done_at=f"{ago(i + 1).isoformat()}T08:00:00+05:30")
        self.put(ago(9), "only a day", "done", done_at=ago(9).isoformat())
        self.assertIsNone(self.insights().figures().half_by)

    def test_follows_the_filter(self):
        for i in range(5):
            self.put(ago(i + 1), "Gym", "done", routine="r1", done_at=f"{ago(i + 1).isoformat()}T06:30:00+05:30")
            self.put(ago(i + 1), "Mail", "done", done_at=f"{ago(i + 1).isoformat()}T18:00:00+05:30")
        ins = self.insights()
        self.assertEqual((ins.figures("routine:r1").half_by, ins.figures("tasks").half_by), ("06:30", "18:00"))


class RealDays(Base):
    """Through LockIN's own day closing, not hand-made rows."""

    def test_a_routine_over_a_few_days(self):
        thu = date(2026, 12, 3)
        self.since(thu)
        st = self.store
        st.refresh_day(thu)
        st.add_routine("Gym")
        st.add_task("Report", date=thu.isoformat())
        st.refresh_day(thu + timedelta(days=1))  # nothing done on Thursday
        st.refresh_day(thu + timedelta(days=2))
        ins = Insights(st, thu + timedelta(days=2))
        fri = thu + timedelta(days=1)  # (the store's methods work on the real date, so Thursday is set up only)
        x = ins.day("all", fri)
        self.assertEqual((x.done, x.due, sorted(x.left)), (0, 2, ["Gym", "Report"]))
        self.assertEqual((ins.day("tasks", fri).left, ins.day("routines", fri).left), (["Report"], ["Gym"]))
        st.toggle(st.tasks[0].id if st.tasks[0].title == "Report" else st.tasks[1].id)
        now = Insights(st, date.today()).day("tasks", date.today())  # today, from the board
        self.assertEqual((now.done, now.due), (1, 1))

class DayLevels(unittest.TestCase):
    def test_level_edges(self):
        self.assertIsNone(Day(TODAY).level)
        self.assertEqual(Day(TODAY, done=2, due=1).level, 4)  # more done than due (a task finished twice)
        self.assertEqual(Day(TODAY, done=0, due=5).level, 0)
        self.assertIsNone(Day(TODAY, done=0, due=5, today=True).level)  # not over yet
        self.assertEqual(Day(TODAY, done=5, due=5, today=True).level, 4)


if __name__ == "__main__":
    unittest.main()


class StuckTasks(unittest.TestCase):
    """Uses the real date: the store's own methods do."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / "lockin.db", source="tui")
        self.today = date.today()

    def tearDown(self):
        self.store.log.close()
        close_databases()
        self.dir.cleanup()

    def day(self, n: int) -> str:
        return (self.today + timedelta(days=n)).isoformat()

    def names(self, today=None):
        return [s.task.title for s in stuck_tasks(self.store, today or self.today)]

    def test_open_three_days_after_its_date(self):
        st = self.store
        for title, n in (("two days", -2), ("three days", -3), ("ten days", -10), ("today", 0)):
            st.add_task(title, date=self.day(n))
        done = st.add_task("done long ago", date=self.day(-9))
        st.toggle(done.id)
        st.add_routine("Gym")
        st.tasks.append(Task("routine copy", date=self.day(-5), routine_id=st.routines[0].id))
        self.assertEqual(self.names(), ["ten days", "three days"])
        s = stuck_tasks(st, self.today)[0]
        self.assertEqual((s.waiting, s.moved, s.text()), (10, 0, "waiting 10 days"))

    def test_moved_again_and_again(self):
        st = self.store
        t = st.add_task("Call the bank", date=self.day(1))
        for n in (2, 3):  # moved later twice: not yet
            st.update_task(t.id, date=self.day(n))
        st.update_task(t.id, date=self.day(1))  # earlier: doesn't count
        st.update_task(t.id, title="Call the bank about the card")  # not a move
        self.assertEqual(self.names(), [])
        st.update_task(t.id, date=self.day(5))
        self.assertEqual(self.names(), ["Call the bank about the card"])
        self.assertEqual(stuck_tasks(st, self.today)[0].text(), "moved 3 times")

    def test_waiting_and_moved_says_both(self):
        st = self.store
        t = st.add_task("Plan the trip", date=self.day(-1))
        st.update_task(t.id, date=self.day(-1 + 0))  # same date: no move
        st.update_task(t.id, date=self.day(0))
        self.assertEqual(Stuck(st.tasks[0], 12, 1).text(), "waiting 12 days · moved 1 time")
        self.assertEqual(Stuck(st.tasks[0], 2, 4).text(), "moved 4 times")

    def test_longest_stuck_first_then_priority(self):
        st = self.store
        st.add_task("low", date=self.day(-5), priority=3)
        st.add_task("high", date=self.day(-5), priority=1)
        st.add_task("older", date=self.day(-8), priority=3)
        self.assertEqual(self.names(), ["older", "high", "low"])

    def test_keep_it_for_a_week(self):
        st = self.store
        t = st.add_task("Plan the trip", date=self.day(-4))
        back = keep_for_now(st, t.id, self.today)
        self.assertEqual(back, self.today + timedelta(days=KEEP_DAYS))
        self.assertEqual(self.names(), [])
        self.assertEqual(self.names(self.today + timedelta(days=KEEP_DAYS - 1)), [])
        self.assertEqual(self.names(self.today + timedelta(days=KEEP_DAYS)), ["Plan the trip"])
        self.assertEqual(Store(st.path).settings["kept"], {t.id: back.isoformat()})  # saved

    def test_keep_forgets_finished_and_past_ones(self):
        st = self.store
        a = st.add_task("a", date=self.day(-4))
        b = st.add_task("b", date=self.day(-4))
        keep_for_now(st, a.id, self.today)
        st.toggle(a.id)
        st.settings["kept"]["old"] = self.day(-1)
        st.save()
        keep_for_now(st, b.id, self.today)
        self.assertEqual(list(st.settings["kept"]), [b.id])

    def test_keep_can_be_undone(self):
        st = self.store
        t = st.add_task("Plan the trip", date=self.day(-4))
        undo = History(st)
        undo.do("keep", lambda: keep_for_now(st, t.id, self.today))
        self.assertEqual(self.names(), [])
        undo.undo()
        self.assertEqual(self.names(), ["Plan the trip"])
        undo.redo()
        self.assertEqual(self.names(), [])

    def test_a_hand_edited_setting_is_ignored(self):
        st = self.store
        st.add_task("x", date=self.day(-4))
        for bad in ("nonsense", ["x"], {"x": 5}):
            st.settings["kept"] = bad
            self.assertEqual(self.names(), ["x"])

    def test_an_undone_move_does_not_count(self):
        st = self.store
        t = st.add_task("Call the bank", date=self.day(1))
        undo = History(st)
        for n in (2, 3, 4):
            undo.do("move", lambda n=n: st.update_task(t.id, date=self.day(n)))
        undo.undo()                     # 3 moves, one undone: 2
        self.assertEqual(self.names(), [])
        undo.redo()                     # and redone: 3
        self.assertEqual(self.names(), ["Call the bank"])


class RoutineHealth(Base):
    def routine(self, title: str, **kw):
        self.store.routines.append(Routine(title, **kw))
        return self.store.routines[-1]

    def history(self, r, done, days=range(1, 31)) -> None:
        """The routine's record on each of these days ago, done where done(day) says."""
        for n in days:
            if r.occurs_on(ago(n)):
                self.put(ago(n), r.title, "done" if done(ago(n)) else "missed", routine=r.id)

    def one(self):
        return self.insights().health[0]

    def test_weakest_first_and_new_ones_last(self):
        for title, k in (("strong", 9), ("weak", 3), ("middling", 6)):
            self.history(self.routine(title), lambda d, k=k: d.toordinal() % 10 < k)
        self.history(self.routine("new"), lambda d: False, range(1, 4))
        self.routine("never due")
        hs = self.insights().health
        self.assertEqual([h.routine.title for h in hs], ["weak", "middling", "strong", "never due", "new"])
        self.assertEqual([h.weak for h in hs], [True, False, False, False, False])
        self.assertEqual([h.text() for h in hs][:1] + [h.text() for h in hs][3:],
                         ["30% · 9 of 30 days", "new · no days yet", "new · 0 of 3 days so far"])

    def test_just_the_last_30_due_days(self):
        r = self.routine("Gym", repeat="days", days=[0, 2, 4])
        self.history(r, lambda d: d > ago(75), range(1, 200))
        h = self.one()
        self.assertEqual(h.due, 30)          # ten weeks of three
        self.assertEqual((h.rate, h.weak), (100, False))

    def test_half_is_not_weak_and_needs_seven_days(self):
        r = self.routine("Read")
        self.history(r, lambda d: d.toordinal() % 2 == 0, range(1, 7))
        self.assertIsNone(self.one().rate)   # six days: too new to say
        self.history(r, lambda d: True, range(7, 9))
        self.assertEqual((self.one().due, self.one().weak), (8, False))

    def test_paused_one_date_and_before_records_are_left_out(self):
        self.routine("paused", active=False)
        self.routine("dentist", repeat="once", date=TODAY.isoformat())
        r = self.routine("Read")
        self.history(r, lambda d: True, range(20, 40))
        self.since(ago(10))
        self.put(ago(3), "Read", "paused", routine=r.id)
        hs = self.insights().health
        self.assertEqual([(h.routine.title, h.due) for h in hs], [("Read", 0)])

    def test_weekend_hint_and_taking_it(self):
        r = self.routine("Read")
        self.history(r, lambda d: d.weekday() < 5)
        weak = self.routine("Run")
        self.history(weak, lambda d: d.weekday() >= 5)
        hs = {h.routine.title: h for h in self.insights().health}
        self.assertEqual(hs["Run"].hint, "100% at weekends, 0% on weekdays: drop the weekdays?")
        self.assertEqual(weekend_hint([(ago(n), ago(n).weekday() < 5) for n in range(1, 31)]),
                         "100% on weekdays, 0% at weekends: drop the weekends?")
        self.assertEqual((hs["Read"].weak, hs["Read"].hint),  # said even when it isn't weak: weekends are few
                         (False, "100% on weekdays, 0% at weekends: drop the weekends?"))
        weak.repeat = "weekends"            # taken: the weekday misses no longer count
        h = next(h for h in self.insights().health if h.routine is weak)
        self.assertEqual((h.rate, h.weak, h.hint), (100, False, ""))

    def test_no_hint_when_both_are_bad_or_too_few(self):
        self.history(self.routine("Read"), lambda d: False)
        self.assertEqual((self.one().weak, self.one().hint), (True, ""))
        self.assertEqual(weekend_hint([(ago(n), ago(n).weekday() < 5) for n in range(1, 8)]), "")  # one weekend

    def test_a_day_with_two_copies_counts_once(self):
        r = self.routine("Read")
        self.put(ago(1), "Read", "missed", routine=r.id)
        self.put(ago(1), "Read", "done", routine=r.id)
        self.assertEqual((self.one().done, self.one().due), (1, 1))

    def test_what_insights_opens_on(self):
        r = self.routine("Read")
        self.history(r, lambda d: True)
        ins = self.insights()
        self.assertEqual((ins.needs_look, ins.look_text(), len(ins.listed)), (False, "", 1))
        self.history(self.routine("Run"), lambda d: False)
        self.store.tasks.append(Task("Plan the trip", date=ago(5).isoformat()))
        ins = self.insights()
        self.assertEqual((ins.needs_look, ins.look_text()), (True, "1 stuck task · 1 routine under 50%"))
        self.assertEqual([x.id for x in ins.listed][0], self.store.tasks[-1].id)

    def test_the_stamp_sees_a_changed_schedule_or_a_pause(self):
        r = self.routine("Read")
        a = change_stamp(self.store, TODAY)
        r.repeat = "weekdays"
        b = change_stamp(self.store, TODAY)
        r.active = False
        self.assertEqual(len({a, b, change_stamp(self.store, TODAY)}), 3)
