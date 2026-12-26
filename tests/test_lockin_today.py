"""Today's three parts: what's to do, the long overdue tasks (kept apart from it) and what's done."""
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from tests import close_databases
from lockin_core import History, Store, all_done_text, days_late

TODAY = date.today()


def day(n: int) -> str:
    return (TODAY + timedelta(days=n)).isoformat()


class TodayTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.addCleanup(close_databases)
        self.path = Path(self.dir.name) / "lockin.db"
        self.st = Store(self.path)

    def parts(self, st=None):
        todo, late, done = (st or self.st).board()
        return [t.title for t in todo], [t.title for t in late.tasks] if late else None, [t.title for t in done]


class LongOverdueTest(TodayTest):
    def test_kept_apart_from_todays(self):
        self.st.add_task("old, high", priority=1, date=day(-8))
        self.st.add_task("today, low", priority=3)
        self.st.add_task("tomorrow", date=day(1))
        self.assertEqual(self.parts(), (["today, low"], ["old, high"], []))
        self.assertEqual([t.title for t in self.st.today_tasks()], ["today, low", "old, high"])  # `lockin ls`, too

    def test_from_7_days_late(self):
        for n in (0, 1, 6, 7, 8):
            self.st.add_task(f"{n} late", date=day(-n), created=f"{day(-9)}T0{n}:00:00")
        self.assertEqual(self.parts(), (["0 late", "1 late", "6 late"], ["7 late", "8 late"], []))
        self.assertEqual(self.st.progress(), (0, 3))

    def test_none_overdue(self):
        self.st.add_task("a")
        self.assertEqual(self.parts(), (["a"], None, []))
        self.assertEqual(self.st.progress(), (0, 1))

    def test_each_part_follows_the_sort(self):
        for title, pri, tm, d in (("a", 3, "08:00", 0), ("b", 1, "09:00", 0), ("c", 3, "08:00", -7), ("d", 1, "09:00", -7)):
            self.st.add_task(title, priority=pri, time=tm, date=day(d))
        self.assertEqual(self.parts(), (["b", "a"], ["d", "c"], []))
        self.st.set_sort("time")
        self.assertEqual(self.parts(), (["a", "b"], ["c", "d"], []))

    def test_not_planned_until_ticked_or_moved(self):
        a, b = (self.st.add_task(t, date=day(-9)) for t in "ab")
        self.st.add_task("today")
        self.assertEqual(self.st.progress(), (0, 1))
        self.st.toggle(a.id)
        self.assertEqual(self.st.progress(), (1, 2))
        self.st.move_to_today([b.id])
        self.assertEqual(self.st.progress(), (1, 3))
        self.assertEqual(self.parts(), (["b", "today"], None, ["a"]))  # (sorted in with the rest)

    def test_moving_them_all_is_one_undo(self):
        ids = [self.st.add_task(t, date=day(-n)).id for n, t in enumerate("abc", 1)]
        h = History(self.st)
        h.do("move", lambda: self.st.move_to_today(ids))
        self.assertEqual({t.date for t in self.st.tasks}, {day(0)})
        h.undo()
        self.assertEqual([t.date for t in self.st.tasks], [day(-1), day(-2), day(-3)])
        h.redo()
        self.assertEqual({t.date for t in Store(self.path).tasks}, {day(0)})

    def test_moving_one_that_is_gone_or_twice(self):
        a = self.st.add_task("a", date=day(-1))
        self.st.move_to_today([a.id, "nothing", a.id])
        self.assertEqual(self.parts(), (["a"], None, []))

    def test_a_reminder_later_today_works_again(self):
        a = self.st.add_task("a", date=day(-1), time="23:59", remind=True, reminded=True)
        self.st.move_to_today([a.id])
        self.assertFalse(self.st.tasks[0].reminded)

    def test_a_goals_overdue_step_stays_among_todays(self):
        g = self.st.add_goal("goal", start=day(0))
        self.st.add_step(g.id, "step")
        self.st.tasks[0].date = day(-14)
        self.assertEqual(self.parts(), (["step"], None, []))

    def test_folded_is_remembered(self):
        self.st.add_task("a", date=day(-7))
        self.assertFalse(self.st.board()[1].shown)
        self.st.set_setting("show_long_overdue", True)
        self.assertTrue(Store(self.path).board()[1].shown)

    def test_words(self):
        self.assertIn("All done", all_done_text(None))
        a = self.st.add_task("a", date=day(-12))
        self.assertEqual(all_done_text(self.st.board()[1]), "Today's are done · 1 long overdue")
        self.assertEqual((days_late(a, TODAY), days_late(self.st.add_task("b", date=day(2)), TODAY)), (12, 0))


if __name__ == "__main__":
    unittest.main()
