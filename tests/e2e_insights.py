"""End to end: the Insights tab. Run: python3 -m unittest tests.e2e_insights"""
from tests.terminal_driver import E2E, day_after


class Insights(E2E):
    TODAY = "2026-12-14"  # a Monday; the setup lives through to Thursday the 17th

    def setUp(self):
        super().setUp()
        h = self.home
        h.lockin("routine", "Gym", "--daily")
        h.lockin("add", "Write report")
        h.lockin("ls")
        h.lockin("done", h.number("Gym"))          # Mon: Gym done, the report waits
        day = day_after(self.TODAY)
        h.set_day(day)
        h.lockin("ls")                              # Tue: nothing done
        day = day_after(day)
        h.set_day(day)
        h.lockin("ls")
        h.lockin("done", h.number("Gym"))
        h.lockin("done", h.number("Write report"))  # Wed: both
        h.set_day(day_after(day))                   # Thu: today
        h.lockin("add", "Call mom")

    def day_line(self, b) -> str:
        """The line under the squares, about the day the cursor is on."""
        return next((ln.strip() for ln in b.lines() if " · " in ln and "Show" not in ln and not ln.strip().startswith("LockIN")
                     and ln.strip().startswith(("Today", "Yesterday", "Mon", "Tue", "Wed", "Thu", "Sun"))), "")

    def test_the_tab_and_its_days(self):
        b = self.open(cols=120, rows=30)
        b.keys("3", pause=0.4)
        self.assertIn("Show   All   Routines   Tasks", b.screen())
        self.assertTrue(self.day_line(b).startswith("Today · 0 of 2 so far · open: "), b.screen())
        b.keys("k")
        self.assertEqual(self.day_line(b), "Yesterday · 2 of 2 done")
        b.keys("k")
        self.assertEqual(self.day_line(b), "Tue 15 Dec · 0 of 2 done · not done: Gym, Write report")
        b.keys("k")
        self.assertEqual(self.day_line(b), "Mon 14 Dec · 1 of 2 done · not done: Write report")
        b.keys("k")
        self.assertEqual(self.day_line(b), "Sun 13 Dec · before LockIN's records")
        b.keys("End")
        self.assertTrue(self.day_line(b).startswith("Today"))
        b.keys("[")
        self.assertTrue(self.day_line(b).startswith("Thu 10 Dec"))
        b.keys("]", "]")  # never past today
        self.assertTrue(self.day_line(b).startswith("Today"))
        screen = b.screen()
        self.assertIn("Streak     1 day · longest 1", screen)  # Tuesday broke it
        self.assertIn("This week  3 of 8 done", screen)  # 2 due on each of Mon to Thu
        self.assertHealthy(b)

    def test_filters(self):
        b = self.open(cols=120, rows=30)
        b.keys("3", "k", pause=0.3)
        b.keys("f")
        self.assertEqual(self.day_line(b), "Yesterday · 1 of 1 done")  # Routines
        b.keys("f", "k")
        self.assertEqual(self.day_line(b), "Tue 15 Dec · 0 of 1 done · not done: Write report")  # Tasks
        b.keys("f")
        self.assertIn("⟳ Gym  1/1", b.screen())
        self.assertEqual(self.day_line(b), "Tue 15 Dec · 0 of 1 done · not done: Gym")
        b.keys("f")
        self.assertEqual(self.day_line(b), "Tue 15 Dec · 0 of 2 done · not done: Gym, Write report")  # All again
        b.keys("F")
        self.assertIn("⟳ Gym  1/1", b.screen())
        self.assertHealthy(b)

    def test_tabs_go_round_through_insights(self):
        b = self.open()
        b.keys("Left", pause=0.3)
        self.assertIn("Show", b.screen())          # Today ← Insights
        b.keys("Right", pause=0.3)
        self.assertIn("Call mom", b.screen())      # Insights → Today
        b.keys("i", pause=0.3)
        self.assertIn("Show", b.screen())
        b.keys("h", pause=0.3)
        self.assertIn("History", b.screen())
        b.keys("Escape", pause=0.3)
        self.assertIn("Show", b.screen())          # back to Insights, where History was opened from

    def test_it_changes_nothing(self):
        b = self.open()
        before = self.home.board()
        b.keys("3", "Space", "d", "e", "p", "s", "BSpace", "Enter", pause=0.2)
        self.assertIn("Insights only shows how it went", b.screen())
        self.assertEqual(self.home.board(), before)
        self.assertNotIn("What do you need to do?", b.screen())  # no form opened
        b.keys("a", pause=0.3)                     # but a adds a task, as everywhere but Routines
        self.assertIn("What do you need to do?", b.screen())
        b.type("From insights")
        b.keys("Enter", pause=0.4)
        self.assertIn(("From insights", 0), self.home.board())
        self.assertIn("Show", b.screen())          # still on Insights
        self.assertHealthy(b)

    def test_it_follows_what_you_do(self):
        b = self.open(cols=120, rows=30)
        b.keys("3", pause=0.3)
        self.assertTrue(self.day_line(b).startswith("Today · 0 of 2"))
        b.keys("1", "Space", "3", pause=0.3)       # tick a task on Today, come back
        self.assertTrue(self.day_line(b).startswith("Today · 1 of 2"))
        b.keys("u", pause=0.3)                     # undo from Insights: shows Today, ticked no more
        self.assertIn("Undid", b.screen())
        b.keys("3", pause=0.3)
        self.assertTrue(self.day_line(b).startswith("Today · 0 of 2"))
        self.home.lockin("done", self.home.number("Call mom"))  # another process
        b.keys("j", pause=1.2)
        self.assertTrue(self.day_line(b).startswith("Today · 1 of 2"), b.screen())

    def test_midnight_with_insights_open(self):
        b = self.open(cols=120, rows=30)
        b.keys("3", pause=0.3)
        self.home.set_day(day_after("2026-12-17"))
        b.keys("j", pause=0.6)
        b.keys("End", pause=0.3)
        self.assertTrue(self.day_line(b).startswith("Today · 0 of"), b.screen())
        b.keys("k", pause=0.3)
        self.assertTrue(self.day_line(b).startswith("Yesterday · 0 of 2 done · not done: "), b.screen())
        self.assertHealthy(b)

    def test_any_window_size_and_terminal(self):
        b = self.open()
        b.keys("3")
        for cols, rows in ((60, 14), (30, 7), (4, 3), (1, 1), (200, 60), (90, 24), (24, 9), (23, 12), (40, 10)):
            b.resize(cols, rows)
            b.keys("k", "[", "f", "?", "?", pause=0.08)
        self.assertHealthy(b)
        for term in ("vt100", "xterm", None):
            with self.subTest(term=term):
                o = self.open(term=term)
                o.keys("3", "k", "f", pause=0.2)
                self.assertIn("Show", o.screen())
                self.assertHealthy(o)

    def test_the_shortcuts_list_has_it(self):
        b = self.open(cols=120, rows=40)
        b.keys("3", "?", pause=0.3)
        self.assertIn("next · previous filter", b.screen())


class Empty(E2E):
    def test_a_new_board(self):
        b = self.open()
        b.keys("3", pause=0.4)
        self.assertIn("0 done in the past year", b.screen())
        self.assertIn("Streak     0 days · longest 0", b.screen())
        b.keys("k", "f", "f", "f", "F", "Home", "End", pause=0.1)
        self.assertHealthy(b)
