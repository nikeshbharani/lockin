"""End to end: the board, as you'd use it. Run: python3 -m unittest tests.e2e_board"""
import time

from tests.terminal_driver import E2E, day_after


class Basics(E2E):
    def test_add_tick_undo_delete(self):
        b = self.open()
        b.keys("a")
        b.type("Write report")
        b.keys("Enter", pause=0.4)
        self.assertEqual(self.home.board(), [("Write report", 0)])
        b.keys("Space", pause=0.3)
        self.assertEqual(self.home.board(), [("Write report", 1)])
        b.keys("u", pause=0.3)
        self.assertEqual(self.home.board(), [("Write report", 0)])
        b.keys("d", pause=0.3)
        self.assertEqual(self.home.board(), [])
        b.keys("u", pause=0.3)
        self.assertEqual(self.home.board(), [("Write report", 0)])
        self.assertHealthy(b)
        b.keys("q", pause=0.4)
        self.assertIn("EXITED 0", b.screen())

    def test_edit_keeps_what_was_typed(self):
        self.home.lockin("add", "Call mom")
        b = self.open()
        b.keys("e", "End")
        b.type(" tonight")
        b.keys("Enter", pause=0.4)
        self.assertEqual(self.home.board(), [("Call mom tonight", 0)])

    def test_shortcuts_list_opens_and_closes(self):
        b = self.open()
        b.keys("?", pause=0.3)
        self.assertIn("done on an earlier day", b.screen())
        b.keys("?", pause=0.3)
        self.assertNotIn("done on an earlier day", b.screen())

    def test_shortcuts_fit_any_window(self):
        b = self.open(cols=120, rows=50)
        b.keys("?", pause=0.3)
        for cols, rows in ((200, 60), (120, 50), (90, 40), (79, 40)):       # two columns, with a space between
            b.resize(cols, rows)
            time.sleep(0.3)
            both = [ln for ln in b.lines() if "add · break down a step" in ln]
            self.assertRegex(both[0], r"a step {4,}\S", (cols, rows))
            self.assertRegex(b.screen(), r"Tasks and routines {4,}Go to")
            self.assertNotIn("…", b.screen(), (cols, rows))
        for cols, rows in ((78, 40), (60, 20), (41, 24), (32, 14), (26, 10)):  # one: every line can be scrolled to
            b.resize(cols, rows)
            b.keys("Home", pause=0.3)
            self.assertNotRegex(b.screen(), r"Tasks and routines +Go to")
            seen = []
            for _ in range(40):
                seen += [ln for ln in b.lines() if ln not in seen]
                if "▼" not in b.screen():
                    break
                b.keys("NPage", pause=0.12)
            text = " ".join(" ".join(ln.strip(" │▲▼") for ln in seen).split())
            for word in ("priority", "straight", "Upcoming", "Settings", "clear", "scroll", "Shift+drag"):
                self.assertIn(word, text, (cols, rows))
            if cols >= 32:
                self.assertNotIn("…", "".join(ln for ln in seen if "│" in ln), (cols, rows))
            b.keys("Home", pause=0.1)
            b.mouse(5, 5, button=5)                                         # the wheel
            self.assertIn("▲", b.screen(), (cols, rows))
        self.assertHealthy(b)

    def test_any_window_size(self):
        self.home.lockin("add", "A task with a fairly long title for a small window")
        b = self.open()
        for cols, rows in ((60, 14), (30, 7), (4, 3), (1, 1), (200, 60), (90, 24)):
            b.resize(cols, rows)
            b.keys("j", "?", "?", pause=0.08)
        self.assertHealthy(b)


class DoneBackThen(E2E):
    """Backspace on a task: when was it really finished?"""
    TODAY = "2026-12-14"

    def setUp(self):
        super().setUp()
        self.home.lockin("add", "Write report")
        self.home.lockin("routine", "Gym", "--daily")
        day = self.TODAY
        for _ in range(6):
            day = day_after(day)
            self.home.set_day(day)
            self.home.lockin("ls")  # the 15th to the 20th go by
        self.home.lockin("add", "Fresh")

    def days(self, title):
        return dict(self.home.sql("SELECT d.day, d.outcome FROM task_days d JOIN tasks t ON t.id = d.task_id"
                                  " WHERE t.title = ?", title))

    def test_yesterday_with_backspace_enter_and_undo(self):
        b = self.open()
        b.select("Write report")
        b.keys("BSpace", pause=0.3)
        self.assertIn("Sat 19 Dec · yesterday", b.screen())
        b.keys("Escape", pause=0.3)
        self.assertEqual(self.days("Write report")["2026-12-19"], "carried")  # Esc changes nothing
        b.keys("BSpace", "Enter", pause=0.3)
        self.assertEqual(self.days("Write report")["2026-12-19"], "done")
        b.keys("u", pause=0.3)
        self.assertEqual(self.days("Write report")["2026-12-19"], "carried")

    def test_choosing_and_typing_the_day(self):
        b = self.open()
        b.select("Write report")
        b.keys("BSpace", *["Left"] * 12, pause=0.08)
        self.assertIn("Mon 14 Dec", b.screen())  # stops at the day it was added
        b.keys("End")
        self.assertIn("Sun 20 Dec · today", b.screen())
        b.type("zzz")
        b.keys("Enter")
        self.assertIn("Can't read 'zzz'", b.screen())
        b.keys("C-u")
        b.type("-4")
        b.keys("Enter", pause=0.4)
        self.assertEqual(self.days("Write report"), {"2026-12-14": "carried", "2026-12-15": "carried",
                                                     "2026-12-16": "done"})

    def test_says_why_when_there_is_no_earlier_day(self):
        b = self.open()
        b.select("Fresh")
        b.keys("BSpace", pause=0.3)
        self.assertIn("no earlier day", b.screen())
        b.select("Gym")
        b.keys("BSpace", pause=0.3)
        self.assertIn("press h and Space", b.screen())


class History(E2E):
    TODAY = "2026-12-18"

    def test_mark_a_missed_routine_done_that_day(self):
        self.home.lockin("routine", "Gym", "--daily")
        for day in ("2026-12-19", "2026-12-20"):
            self.home.set_day(day)
            self.home.lockin("ls")
        b = self.open()
        b.keys("h", "g", pause=0.3)
        for _ in range(10):
            if "Gym" in b.selected() and "missed" in b.selected():
                break
            b.keys("j", pause=0.08)
        b.keys("Space", pause=0.3)
        self.assertIn("(y/n)", b.screen())
        b.keys("n", pause=0.3)
        self.assertNotIn("(y/n)", b.screen())
        b.keys("Space", "y", pause=0.3)
        self.assertIn(("2026-12-19", "done"), self.home.sql(
            "SELECT day, outcome FROM task_days WHERE routine_id IS NOT NULL"))
        b.keys("u", pause=0.3)
        self.assertNotIn(("2026-12-19", "done"), self.home.sql(
            "SELECT day, outcome FROM task_days WHERE routine_id IS NOT NULL"))
        self.assertHealthy(b)

    def test_a_question_isnt_answered_by_scrolling(self):
        self.home.lockin("routine", "Gym", "--daily")
        self.home.set_day("2026-12-19")
        self.home.lockin("ls")
        b = self.open()
        b.keys("h", "g", pause=0.3)
        for _ in range(6):
            b.keys("Space", pause=0.3)
            if "(y/n)" in b.screen():
                break
            b.keys("Down", pause=0.2)
        before = self.home.sql("SELECT * FROM task_days ORDER BY 1, 2, 3")
        b.tmux("send-keys", "-t", b.session, "-N", "7", "Down")
        b.keys("y", pause=0.3)  # the question went with the first ↓: this y answers nothing
        self.assertEqual(self.home.sql("SELECT * FROM task_days ORDER BY 1, 2, 3"), before)
