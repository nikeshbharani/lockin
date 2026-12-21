"""End to end: days passing with the board open. Run: python3 -m unittest tests.e2e_days

Midnight is made to pass by changing the date LockIN sees (see run_lockin.py)."""
from tests.terminal_driver import E2E


class Midnight(E2E):
    def setUp(self):
        super().setUp()
        self.home.lockin("routine", "Gym", "--daily")
        for title in ("Open", "Done A", "Done B"):
            self.home.lockin("add", title)
        for title in ("Done A", "Done B"):
            self.home.lockin("done", self.home.number(title))
        self.b = self.open()

    def at_midnight(self, select):
        self.b.select(select)
        self.home.set_day("2026-12-22")

    def test_no_key_crashes_after_midnight(self):
        for key in ("j", "Space", "a", "d", "e", "BSpace", "p", "u"):
            with self.subTest(key=key):
                self.b.keys("Escape", "Escape", "1")
                self.home.set_day("2026-12-21")
                self.b.keys("j", pause=0.4)
                self.at_midnight("Done B")  # the last row: yesterday's finished tasks drop off at midnight
                self.b.keys(key, pause=0.5)
                self.assertNotIn("Traceback", self.b.errors())
                self.assertFalse(self.b.exited())

    def test_the_key_acts_on_the_task_that_was_selected(self):
        self.at_midnight("Open")
        self.b.keys("Space", pause=0.5)
        done = dict(self.home.sql("SELECT title, done_at IS NOT NULL FROM tasks WHERE deleted_at IS NULL"))
        self.assertTrue(done["Open"])
        self.assertFalse(done["Gym"])
        self.assertIn("Tuesday", self.b.screen())

    def test_a_task_gone_overnight_is_left_alone_and_it_says_so(self):
        self.at_midnight("Done B")
        self.b.keys("d", pause=0.5)
        self.assertEqual(self.home.sql("SELECT count(*) FROM tasks WHERE deleted_at IS NOT NULL"), [(0,)])
        self.assertEqual(self.home.sql("SELECT title FROM tasks WHERE done_at IS NOT NULL ORDER BY 1"),
                         [("Done A",), ("Done B",)])  # nothing deleted or ticked
        self.assertIn("press that key again", self.b.screen())

    def test_history_open_at_midnight(self):
        self.b.keys("h", pause=0.3)
        self.home.set_day("2026-12-22")
        self.b.keys("Space", pause=0.5)
        self.assertIn("press that key again", self.b.screen())
        self.assertNotIn("(y/n)", self.b.screen())

    def test_a_form_open_across_midnight_saves_for_the_new_day(self):
        self.b.keys("a", pause=0.3)
        self.home.set_day("2026-12-22")
        self.b.type("Late night")
        self.b.keys("Enter", pause=0.5)
        self.assertEqual(self.home.sql("SELECT date FROM tasks WHERE title = 'Late night'"), [("2026-12-22",)])

    def test_q_still_quits(self):
        self.home.set_day("2026-12-22")
        self.b.keys("q", pause=0.5)
        self.assertIn("EXITED 0", self.b.screen())


class DaysGoingBy(E2E):
    def test_next_day_skipped_days_clock_back_and_new_year(self):
        self.home.lockin("routine", "Gym", "--daily")
        self.home.lockin("routine", "Weekdays only", "--weekdays")
        self.home.lockin("add", "Open one")
        b = self.open()
        self.home.set_day("2026-12-22")
        b.keys("j", pause=0.6)
        s = b.screen()
        self.assertIn("Tuesday", s)
        self.assertIn("overdue", s)  # carried over
        self.assertEqual(s.count("Gym"), 1)
        self.home.set_day("2026-12-27")  # a Sunday, four days later
        b.keys("j", pause=0.6)
        self.assertIn("Sunday", b.screen())
        self.assertNotIn("Weekdays only", b.screen())
        self.assertEqual(self.home.sql("SELECT count(*) FROM (SELECT 1 FROM task_days GROUP BY day, task_id,"
                                       " routine_id HAVING count(*) > 1)"), [(0,)])  # nothing recorded twice
        self.assertEqual(self.home.sql("SELECT count(*) FROM events WHERE action = 'carried'"), [(0,)])
        b.keys("G")
        self.home.set_day("2026-12-26")  # the clock goes back a day
        b.keys("j", pause=0.6)
        self.assertHealthy(b)
        self.home.set_day("2027-01-01")
        b.keys("G", "j", pause=0.6)
        self.assertHealthy(b)
        self.assertTrue((self.home.data / "lockin-2026.db").exists())  # the yearly copy
        b.keys("q", pause=0.4)
        self.assertIn("EXITED 0", b.screen())
