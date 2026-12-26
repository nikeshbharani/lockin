"""End to end: long overdue tasks on Today. Run: python3 -m unittest tests.e2e_today"""
from tests.terminal_driver import E2E, day_after


class LongOverdue(E2E):
    TODAY = "2026-12-14"

    def setUp(self):
        super().setUp()
        for t in ("Old one", "Old two", "Old three"):
            self.home.lockin("add", t, "-p", "high")
        self.home.set_day("2026-12-21")
        self.home.lockin("add", "Fresh one", "-p", "low")
        self.home.lockin("add", "Fresh two", "-p", "low")

    def dates(self):
        return dict(self.home.sql("SELECT title, date FROM tasks WHERE deleted_at IS NULL"))

    def test_folded_under_todays_then_opened(self):
        b = self.open()
        s = b.screen()
        self.assertIn("▸ Long overdue (3)", s)
        self.assertNotIn("Old one", s)
        self.assertIn("0/2 done", s)
        self.assertIn("Fresh one", b.selected())
        b.keys("j", "j", pause=0.2)
        self.assertIn("Long overdue (3)", b.selected())
        self.assertIn("m move all to today", b.screen())
        b.keys("Space", pause=0.3)
        s = b.screen()
        self.assertIn("▾ Long overdue (3)", s)
        self.assertIn("7d late", s)
        self.assertLess(s.index("Fresh two"), s.index("Old one"))
        b.keys("q", pause=0.4)
        self.assertIn("▾ Long overdue (3)", self.open().screen())  # remembered
        self.assertHealthy(self.open())

    def test_move_all_undo_redo(self):
        b = self.open()
        b.select("Long overdue")
        b.keys("m", pause=0.3)
        self.assertIn("Moved 3 overdue tasks to today", b.screen())
        self.assertEqual(set(self.dates().values()), {"2026-12-21"})
        self.assertNotIn("Long overdue", b.screen())
        self.assertIn("0/5 done", b.screen())
        b.keys("u", pause=0.3)
        self.assertEqual(self.dates()["Old two"], "2026-12-14")
        self.assertIn("▸ Long overdue (3)", b.screen())
        b.keys("r", pause=0.3)
        self.assertEqual(self.dates()["Old two"], "2026-12-21")
        self.assertHealthy(b)

    def test_move_and_tick_one(self):
        b = self.open()
        b.select("Long overdue")
        b.keys("Enter", pause=0.2)
        b.select("Old two")
        b.keys("m", pause=0.3)
        self.assertIn("Long overdue (2)", b.screen())
        self.assertEqual(self.dates()["Old two"], "2026-12-21")
        b.select("Old one")
        b.keys("Space", pause=0.3)
        self.assertIn("Long overdue (1)", b.screen())
        self.assertIn("1/4 done", b.screen())
        b.select("Fresh one")
        b.keys("m", pause=0.3)
        self.assertIn("isn't overdue", b.screen())

    def test_ticking_todays_never_ticks_a_hidden_one(self):
        b = self.open()
        b.keys("Space", "Space", pause=0.3)
        self.assertIn("Today's are done · 3 long overdue", b.screen())
        self.assertIn("Long overdue (3)", b.selected())
        b.keys("d", "p", "e", "BSpace", pause=0.2)              # they do nothing on the line
        self.assertEqual(sorted(t for t, done in self.home.board() if not done), ["Old one", "Old three", "Old two"])
        self.assertHealthy(b)

    def test_a_key_at_midnight_is_for_the_task_that_was_selected(self):
        b = self.open()
        b.keys("j", pause=0.2)
        self.home.set_day(day_after("2026-12-21"))
        b.keys("Space", pause=0.4)                               # on Fresh two, a day overdue by now
        self.assertEqual([t for t, done in self.home.board() if done], ["Fresh two"])
        self.assertIn("▸ Long overdue (3)", b.screen())

    def test_a_key_on_the_night_a_task_becomes_long_overdue(self):
        self.home.set_day("2026-12-20")
        b = self.open()
        b.select("Old two")
        self.assertIn("overdue", b.selected())
        self.assertNotIn("Long overdue", b.screen())
        self.home.set_day("2026-12-21")
        b.keys("Space", pause=0.4)                               # it isn't folded away under the key
        self.assertEqual([t for t, done in self.home.board() if done], ["Old two"])
        self.assertIn("▾ Long overdue (2)", b.screen())

    def test_recently_overdue_ones_are_among_todays(self):
        self.home.set_day("2026-12-27")                          # Fresh one and two: 6 days late
        b = self.open()
        b.select("Fresh one")
        self.assertRegex(b.selected(), "Fresh one.*overdue")
        self.assertIn("m move to today", b.screen())
        self.assertIn("0/2 done", b.screen())
        b.keys("m", pause=0.3)
        self.assertEqual(self.dates()["Fresh one"], "2026-12-27")
        self.assertIn("▸ Long overdue (3)", b.screen())
        self.home.set_day("2026-12-28")                          # 7 days late
        b.keys("g", pause=0.4)
        self.assertIn("▸ Long overdue (4)", b.screen())

    def test_the_line_selected_at_midnight(self):
        b = self.open()
        b.select("Long overdue")
        self.home.set_day(day_after("2026-12-21"))
        b.keys("m", pause=0.4)
        self.assertEqual(sorted(self.dates().values()), ["2026-12-21"] * 2 + ["2026-12-22"] * 3)
        self.assertHealthy(b)

    def test_small_windows_and_paging(self):
        for i in range(20):
            self.home.lockin("add", f"More {i}")
        b = self.open()
        for cols, rows in ((60, 14), (30, 8), (12, 6), (90, 16)):
            b.resize(cols, rows)
            b.keys("NPage", "NPage", "NPage", "Space", "PPage", "G", "g", "Up", pause=0.08)
        self.assertHealthy(b)

    def test_commands_number_what_they_list(self):
        out = self.home.lockin("ls").stdout
        self.assertLess(out.index("Fresh one"), out.index("Old one"))
        self.home.lockin("done", self.home.number("Old three"))
        self.assertIn(("Old three", 1), self.home.board())
