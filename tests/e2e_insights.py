"""End to end: the Insights tab. Run: python3 -m unittest tests.e2e_insights"""
import re
import sys
import time

from tests.terminal_driver import LAUNCH, E2E, day_after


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

    def test_squares_are_a_picture_where_the_terminal_shows_them(self):
        """(tmux isn't a terminal LockIN knows, so it's told it's in foot, and what it writes is read.)"""
        run = f"unset TMUX; TERM=foot {sys.executable} {LAUNCH}"
        b = self.open(cols=100, rows=36, command=run)
        log = b.home.dir / "written"
        log.touch()
        b.tmux("pipe-pane", "-t", b.session, f"cat >> {log}")

        def written() -> tuple[list[tuple[int, int, int]], str]:
            """Since the last call: each picture's line, column and width in pixels, and everything."""
            time.sleep(0.3)
            text = log.read_text(errors="replace")
            log.write_text("")
            return [(int(y), int(x), int(w)) for y, x, w in
                    re.findall(r'\x1b7\x1b\[(\d+);(\d+)H\x1bP0;1;0q"1;1;(\d+);\d+', text)], text

        b.keys("4", "Escape", "End", pause=0.4)
        shown, _ = written()
        mon = next(n for n, ln in enumerate(b.lines()) if ln.startswith("  Mon"))
        key = next(n for n, ln in enumerate(b.lines()) if "Less" in ln)
        self.assertEqual([(y, x) for y, x, _ in shown[-2:]], [(mon + 1, 8), (key + 1, b.lines()[key].index("Less") + 6)])
        self.assertEqual(shown[-2][2] * 10, shown[-1][2] * 90)  # 45 weeks; 5 squares
        self.assertNotIn("■", b.screen())
        self.assertRegex(b.lines()[key], r"Less {12}More")
        b.keys("Up", pause=0.3)
        self.assertEqual(self.day_line(b), "Yesterday · 2 of 2 done")
        self.assertEqual(len(written()[0]), 2)       # the ring moved
        y, x = mon + 2, 7 + 43 * 2                  # Tuesday, the last week but one
        b.tmux("send-keys", "-t", b.session, "-l", f"\x1b[<0;{x + 1};{y}M\x1b[<0;{x + 1};{y}m")
        time.sleep(0.4)
        self.assertRegex(b.screen(), r"Tue \d+ Dec")
        written()
        b.keys("x", pause=0.3)                      # changes nothing: the same pictures, drawn again in place
        again, text = written()                     # (wiped first: curses may scroll lines, and foot would move them)
        self.assertEqual([(y, x) for y, x, _ in again], [(mon + 1, 8), (key + 1, b.lines()[key].index("Less") + 6)])
        self.assertLess(text.index("90X"), text.index("\x1bP0;1;0q"))
        b.keys("?", pause=0.3)                      # under a pop-up they're wiped, and stay off until it closes
        _, text = written()
        self.assertGreater(text.rfind("90X"), text.rfind("\x1bP0;1;0q"))
        b.keys("Down", pause=0.3)
        self.assertEqual(written()[0], [])
        b.keys("Escape", pause=0.3)                 # drawn again, whatever was over them
        self.assertEqual(len(written()[0]), 2)
        b.keys("1", pause=0.3)
        shown, text = written()
        self.assertEqual(shown, [])
        self.assertEqual(len(re.findall(r"\x1b\[\d+;8H\x1b\[90X", text)), 7)  # wiped
        b.keys("4", "?", pause=0.3)
        written()
        b.resize(90, 30)                            # the board behind the shortcuts is drawn afresh, with characters
        self.assertEqual(written()[0], [])                # (it covers the whole board at this size)
        b.keys("Escape", "a", pause=0.3)
        b.resize(100, 32)                           # behind a form: characters until it closes
        time.sleep(0.4)
        self.assertIn("■", b.screen())
        self.assertIn("New task", b.screen())
        written()
        b.keys("Escape", pause=0.3)
        self.assertNotIn("■", b.screen())
        self.assertEqual(len(written()[0]), 2)
        for cols, rows in ((40, 14), (26, 13), (12, 5), (140, 40)):
            b.resize(cols, rows)
            b.keys("Left", "f", pause=0.1)
        self.assertHealthy(b)
        written()
        b.keys("q", pause=0.4)
        self.assertIn("X\x1b", written()[1])        # wiped on the way out
        b = self.open(cols=100, rows=36)            # tmux, with no known terminal around it: characters
        b.keys("4", pause=0.4)
        self.assertIn("■", b.screen())

    def test_the_usual_day_under_all_only(self):
        day = "2026-12-17"
        for i in range(4):                          # up to the 20th: seven days are over once it's the 21st
            self.home.set_day(day)
            for t in "abc":
                self.home.lockin("add", f"{t}{i}", "-p", "high")
                self.home.lockin("done", self.home.number(f"{t}{i}"))
            day = day_after(day)
        b = self.open(cols=100, rows=40)
        b.keys("4", pause=0.4)
        self.assertIn("30 days", b.screen())
        self.assertNotIn("Usual day", b.screen())   # six full days so far, and today isn't over
        self.home.set_day(day)
        b.keys("1", "4", pause=0.4)
        self.assertIn("Usual day  3 done", b.screen())
        self.assertIn("This week", b.screen())
        b.keys("f", pause=0.4)
        self.assertNotIn("Usual day", b.screen())
        b.keys("1", pause=0.4)
        self.assertNotIn("Usual", b.screen())       # Today stays clean
        self.assertHealthy(b)

    def test_the_tab_and_its_days(self):
        b = self.open(cols=120, rows=30)
        b.keys("4", pause=0.4)
        self.assertIn("Show   All   Routines   Tasks", b.screen())
        self.assertTrue(self.day_line(b).startswith("Today · 0 of 2 so far · open: "), b.screen())
        b.keys("Down")                            # today is the bottom of this week's column: into the list
        self.assertIn("Gym", b.selected())
        b.keys("Up")                              # and back up to the day it came from
        self.assertTrue(self.day_line(b).startswith("Today"))
        b.keys("Up")
        self.assertEqual(self.day_line(b), "Yesterday · 2 of 2 done")
        b.keys("Up")
        self.assertEqual(self.day_line(b), "Tue 15 Dec · 0 of 2 done · not done: Gym, Write report")
        b.keys("Up")
        self.assertEqual(self.day_line(b), "Mon 14 Dec · 1 of 2 done · not done: Write report")
        b.keys("Left")                            # a week back
        self.assertEqual(self.day_line(b), "Mon 7 Dec · before LockIN's records")
        b.keys("End", "Left")
        self.assertTrue(self.day_line(b).startswith("Thu 10 Dec"))
        b.keys("Right", "Right")                  # never past today
        self.assertTrue(self.day_line(b).startswith("Today"))
        screen = b.screen()
        self.assertIn("Streak     1 day · longest 1", screen)  # Tuesday broke it
        self.assertIn("This week  3 of 8 done", screen)  # 2 due on each of Mon to Thu
        self.assertHealthy(b)

    def under_cursor(self, b) -> tuple[str, str]:
        """(the brackets' colour, the square's) of the day picked, as 256-colour numbers."""
        raw = b.tmux("capture-pane", "-p", "-e", "-t", b.session).replace("\x1b[", "<")
        m = re.search(r"38;5;(\d+)m\[(?:<[\d;]*m)*<[\d;]*38;5;(\d+)m■(?:<[\d;]*m)*\]", raw)
        self.assertIsNotNone(m, b.screen())
        return m.groups()

    def test_the_picked_day_keeps_its_colour(self):
        self.home.set_setting("colours", "lockin")             # LockIN's own colours: these exact numbers
        b = self.open(cols=120, rows=30)
        b.keys("4", "Up", pause=0.3)
        self.assertEqual(self.under_cursor(b), ("141", "77"))   # Wed, all done: bright green, in purple brackets
        b.keys("Up", pause=0.2)
        self.assertEqual(self.under_cursor(b), ("141", "239"))  # Tue, nothing done: grey
        b.keys("Up", pause=0.2)
        monday = self.under_cursor(b)
        self.assertEqual(monday, ("141", "28"))                 # Mon, half done
        b.keys("Up", pause=0.2)                                 # round into the list
        self.assertIn("Gym", b.selected())
        self.assertEqual(self.under_cursor(b), ("244", "28"))   # the brackets go grey, the square doesn't
        b.keys("Escape", "Home", pause=0.2)                     # the first column has room for them too
        self.assertEqual(self.under_cursor(b)[0], "141")

    def test_filters(self):
        b = self.open(cols=120, rows=30)
        b.keys("4", "Up", pause=0.3)
        b.keys("f")
        self.assertEqual(self.day_line(b), "Yesterday · 1 of 1 done")  # Routines
        b.keys("f", "Up")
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
        b.keys("BTab", pause=0.3)
        self.assertIn("Show", b.screen())          # Today ← Insights
        b.keys("Tab", pause=0.3)
        self.assertIn("Call mom", b.screen())      # Insights → Today
        b.keys("Right", "Left", pause=0.3)         # ←→ don't switch tabs
        self.assertIn("Call mom", b.screen())
        b.keys("i", pause=0.3)
        self.assertIn("Show", b.screen())
        b.keys("h", pause=0.3)
        self.assertIn("History", b.screen())
        b.keys("Escape", pause=0.3)
        self.assertIn("Show", b.screen())          # back to Insights, where History was opened from

    def test_it_changes_nothing(self):
        b = self.open()
        before = self.home.board()
        b.keys("4", "Space", "d", "e", "p", "s", "BSpace", "Enter", pause=0.2)
        self.assertIn("Move down to the list to pick something", b.screen())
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
        b.keys("4", pause=0.3)
        self.assertTrue(self.day_line(b).startswith("Today · 0 of 2"))
        b.keys("1", "Space", "4", pause=0.3)       # tick a task on Today, come back
        self.assertTrue(self.day_line(b).startswith("Today · 1 of 2"))
        b.keys("u", pause=0.3)                     # undo from Insights: shows Today, ticked no more
        self.assertIn("Undid", b.screen())
        b.keys("4", pause=0.3)
        self.assertTrue(self.day_line(b).startswith("Today · 0 of 2"))
        self.home.lockin("done", self.home.number("Call mom"))  # another process
        b.keys("End", pause=1.2)
        self.assertTrue(self.day_line(b).startswith("Today · 1 of 2"), b.screen())

    def test_midnight_with_insights_open(self):
        b = self.open(cols=120, rows=30)
        b.keys("4", pause=0.3)
        self.home.set_day(day_after("2026-12-17"))
        b.keys("j", pause=0.6)
        b.keys("End", pause=0.3)
        self.assertTrue(self.day_line(b).startswith("Today · 0 of"), b.screen())
        b.keys("Up", pause=0.3)
        self.assertTrue(self.day_line(b).startswith("Yesterday · 0 of 2 done · not done: "), b.screen())
        self.assertHealthy(b)

    def test_any_window_size_and_terminal(self):
        b = self.open()
        b.keys("4")
        for cols, rows in ((60, 14), (30, 7), (4, 3), (1, 1), (200, 60), (90, 24), (24, 9), (23, 12), (40, 10)):
            b.resize(cols, rows)
            b.keys("Left", "[", "f", "Down", "?", "?", "Escape", pause=0.08)
        self.assertHealthy(b)
        for term in ("vt100", "xterm", None):
            with self.subTest(term=term):
                o = self.open(term=term)
                o.keys("4", "Left", "f", pause=0.2)
                self.assertIn("Show", o.screen())
                self.assertHealthy(o)

    def test_the_shortcuts_list_has_it(self):
        b = self.open(cols=120, rows=40)
        b.keys("4", "?", pause=0.3)
        self.assertIn("next · previous filter", b.screen())


class Empty(E2E):
    TODAY = "2026-12-23"  # a Wednesday

    def test_a_new_board(self):
        b = self.open()
        b.keys("4", pause=0.4)
        self.assertIn("0 done in the past year", b.screen())
        self.assertIn("Streak     0 days · longest 0", b.screen())
        b.keys("Space", pause=0.2)
        self.assertIn("Insights only shows how it went", b.screen())
        b.keys("Left", "f", "f", "f", "F", "Home", "End", pause=0.1)
        b.keys("Down", pause=0.2)                 # nothing listed: round the week's column, to Monday
        self.assertIn("Mon 21 Dec", b.screen())
        b.keys("Up", pause=0.1)
        self.assertIn("Needs a look · nothing right now", b.screen())
        self.assertHealthy(b)


class Stuck(E2E):
    TODAY = "2026-12-14"

    def setUp(self):
        super().setUp()
        self.home.lockin("add", "Plan the trip", "-p", "high")
        self.home.lockin("add", "Call the bank")
        self.home.set_day("2026-12-16")
        self.home.lockin("add", "Fresh one")          # not stuck: added today
        self.home.set_day("2026-12-18")               # the first two have waited 4 days
        self.b = self.open(cols=110, rows=34)
        self.b.keys("4", pause=0.4)

    @staticmethod
    def needs(b) -> str:
        """The screen from "Needs a look" down."""
        lines = b.lines()
        return "\n".join(lines[next(n for n, ln in enumerate(lines) if "Needs a look" in ln):])

    def dates(self) -> dict:
        return dict(self.home.sql("SELECT title, date FROM tasks WHERE deleted_at IS NULL"))

    def test_listed_longest_first(self):
        lines = self.b.lines()
        head = next(n for n, ln in enumerate(lines) if "Needs a look" in ln)
        self.assertIn("2 stuck tasks", lines[head])
        self.assertIn("Plan the trip", lines[head + 1])   # High first, as both waited as long
        self.assertIn("waiting 4 days", lines[head + 1])
        self.assertIn("Call the bank", lines[head + 2])
        self.assertNotIn("Fresh one", "\n".join(lines[head:]))

    def day(self, b) -> str:
        return next((ln.strip() for ln in b.lines() if " · " in ln and ln.strip().startswith(
            ("Today ·", "Yesterday ·", "Mon ", "Tue ", "Wed ", "Thu ", "Fri "))), "")

    def test_opens_on_the_first_stuck_task_and_goes_round(self):
        b = self.b
        self.assertIn("Plan the trip", b.selected())
        self.assertIn("t tomorrow", b.screen())
        b.keys("Down")
        self.assertIn("Call the bank", b.selected())
        b.keys("Down")                               # off the last: round to the top of the days, Monday
        self.assertEqual(b.selected(), "")
        self.assertIn("↑↓ day", b.screen())
        self.assertTrue(self.day(b).startswith("Mon 14 Dec"), self.day(b))
        b.keys("Up")                                 # off Monday, the top: round to the last stuck task
        self.assertIn("Call the bank", b.selected())
        b.keys("Up", "Up")                           # off the first: up to the days, on the day picked
        self.assertEqual(b.selected(), "")
        self.assertTrue(self.day(b).startswith("Mon 14 Dec"))
        b.keys("Down", "Down", "Down", "Down")       # down the week to Friday, today
        self.assertTrue(self.day(b).startswith("Today"))
        b.keys("Down")                               # off the bottom: the first stuck task
        self.assertIn("Plan the trip", b.selected())
        b.keys("Escape")
        self.assertEqual(b.selected(), "")
        b.keys("Tab", "Tab", "Tab", "Tab", pause=0.3)       # round the tabs and back: on the first stuck task again
        self.assertIn("Plan the trip", b.selected())

    def test_a_key_for_the_days_takes_them_back(self):
        b = self.b
        b.keys("Left", pause=0.2)
        self.assertEqual(b.selected(), "")
        self.assertTrue(any(ln.strip().startswith("Fri 11 Dec") for ln in b.lines()))

    def test_tomorrow_and_undo(self):
        b = self.b
        b.keys("t", pause=0.4)
        self.assertEqual(self.dates()["Plan the trip"], "2026-12-19")
        self.assertIn("is on tomorrow", b.screen())
        self.assertIn("1 stuck task", b.screen())
        b.keys("u", pause=0.4)
        self.assertEqual(self.dates()["Plan the trip"], "2026-12-14")
        self.assertIn("2 stuck tasks", b.screen())
        self.assertIn("Show", b.screen())            # undo stays on Insights

    def test_keep_it_hides_it_for_a_week(self):
        b = self.b
        b.keys("w", pause=0.4)
        self.assertIn("off this list until Fri 25 Dec", b.screen())
        self.assertIn("1 stuck task", b.screen())
        self.assertEqual(self.dates()["Plan the trip"], "2026-12-14")  # the task itself is as it was
        b.keys("u", pause=0.4)
        self.assertIn("2 stuck tasks", b.screen())
        b.keys("r", pause=0.4)
        b.close()
        self.home.set_day("2026-12-24")
        again = self.open(cols=110, rows=34)
        again.keys("4", pause=0.4)
        self.assertNotIn("Plan the trip", self.needs(again))  # still kept on the 24th
        again.close()
        self.home.set_day("2026-12-25")
        back = self.open(cols=110, rows=34)
        back.keys("4", pause=0.4)
        self.assertIn("Plan the trip", self.needs(back))  # and back on the 25th

    def test_done_drop_and_edit(self):
        b = self.b
        b.keys("Space", pause=0.4)
        self.assertIn(("Plan the trip", 1), self.home.board())
        b.keys("d", pause=0.4)                       # the next one is picked now
        self.assertNotIn("Call the bank", self.dates())
        self.assertIn("Needs a look · nothing right now", b.screen())
        b.keys("u", "u", pause=0.4)
        self.assertIn("Call the bank", self.dates())
        b.keys("Down", "Down", "e", pause=0.4)
        self.assertIn("Reminder", b.screen())       # the form, with the task in it
        self.assertIn("Call the bank", b.screen())
        b.keys("Escape", pause=0.3)
        self.assertIn("Show", b.screen())
        self.assertHealthy(b)

    def test_a_short_window_scrolls_to_the_list(self):
        b = self.b
        b.resize(80, 24)
        b.keys("Up", "Down", pause=0.3)              # up to the days and back
        self.assertIn("Plan the trip", b.selected())
        b.keys("Down", pause=0.3)
        self.assertIn("Call the bank", b.selected())
        self.assertIn("Show", b.screen())            # the squares stay on screen
        self.assertHealthy(b)

    def test_a_key_at_midnight_is_for_the_task_that_was_picked(self):
        self.b.keys("w", pause=0.4)                  # Plan the trip comes back on the 25th, on top
        self.b.close()
        self.home.set_day("2026-12-24")
        b = self.open(cols=110, rows=34)
        b.keys("4", pause=0.4)
        self.assertIn("Call the bank", b.selected())
        self.home.set_day("2026-12-25")
        b.keys("d", pause=0.5)
        self.assertIn("Plan the trip", self.dates())
        self.assertNotIn("Call the bank", self.dates())


class Health(E2E):
    TODAY = "2026-12-07"  # a Monday

    def setUp(self):
        super().setUp()
        h, day = self.home, self.TODAY
        h.lockin("routine", "Read 20 pages", "--daily", "-t", "21:30")
        h.lockin("routine", "Gym", "--daily")
        for n in range(10):
            h.lockin("ls")
            h.lockin("done", h.number("Gym"))
            if n < 2:
                h.lockin("done", h.number("Read 20 pages"))
            day = day_after(day)
            h.set_day(day)
        h.lockin("routine", "Stretch", "--daily")   # today, the 17th: too new to say
        self.b = self.open(cols=110, rows=36)
        self.b.keys("4", pause=0.4)

    def routines(self) -> dict:
        return dict(self.home.sql("SELECT title, active FROM routines WHERE deleted_at IS NULL"))

    def test_weakest_first_and_opens_on_it(self):
        lines = self.b.lines()
        self.assertTrue(any("Needs a look · 1 routine under 50%" in ln for ln in lines), self.b.screen())
        head = next(n for n, ln in enumerate(lines) if "Routines · last 30 due days" in ln)
        self.assertIn("Read 20 pages  Every day at 21:30", lines[head + 1])
        self.assertIn("20% · 2 of 10 days", lines[head + 1])
        self.assertIn("100% · 10 of 10 days", lines[head + 2])
        self.assertIn("new · no days yet", lines[head + 3])
        self.assertIn("Read 20 pages", self.b.selected())
        self.assertIn("␣ pause", self.b.screen())

    def test_pause_and_undo(self):
        b = self.b
        b.keys("Space", pause=0.4)
        self.assertEqual(self.routines()["Read 20 pages"], 0)
        self.assertIn("Needs a look · nothing right now", b.screen())
        b.keys("u", pause=0.4)
        self.assertEqual(self.routines()["Read 20 pages"], 1)
        self.assertIn("1 routine under 50%", b.screen())
        self.assertIn("Show", b.screen())

    def test_delete_asks_first(self):
        b = self.b
        b.keys("d", pause=0.3)
        self.assertIn("(y/n)", b.screen())
        b.keys("n", pause=0.3)
        self.assertIn("Read 20 pages", self.routines())
        b.keys("d", "y", pause=0.4)
        self.assertNotIn("Read 20 pages", self.routines())
        b.keys("u", pause=0.4)
        self.assertIn("Read 20 pages", self.routines())

    def test_edit_opens_the_routine_form(self):
        b = self.b
        b.keys("e", pause=0.4)
        self.assertIn("Repeat", b.screen())
        b.keys("End")
        b.type(" a day")
        b.keys("Enter", pause=0.5)
        self.assertIn("Read 20 pages a day", self.routines())
        self.assertIn("Read 20 pages a day", b.selected())  # still on it
        self.assertHealthy(b)

    def test_stuck_task_keys_do_nothing_here(self):
        b = self.b
        before = self.routines()
        b.keys("w", pause=0.3)
        self.assertIn("That key is for stuck tasks", b.screen())
        self.assertEqual(self.routines(), before)

    def test_goes_round_with_a_stuck_task_on_top(self):
        self.home.set_day("2026-12-13")
        self.home.lockin("add", "Plan the trip")
        self.home.set_day("2026-12-17")
        b = self.open(cols=80, rows=24)
        b.keys("4", pause=0.4)
        for want in ("Plan the trip", "Read 20 pages", "Gym", "Stretch", "", ):
            self.assertIn(want, b.selected()) if want else self.assertEqual(b.selected(), "")
            b.keys("Down")
        b.keys("Up", "Up")
        self.assertIn("Stretch", b.selected())
        self.assertHealthy(b)

    def test_all_well_opens_on_today(self):
        self.b.keys("Space", "1", "4", pause=0.4)   # the weak one paused: only good and new ones left
        self.assertEqual(self.b.selected(), "")
        self.assertIn("↑↓ day", self.b.screen())


class PicturesStayWhereTheyAre(E2E):
    """In foot, Insights' squares are pictures. curses may scroll part of the screen to save redrawing, and foot moves
    every picture along with such a scroll, so one that moved couldn't be wiped any more: leaving Insights left squares
    on Today (found 2026-12-30, after j/k in the list). Played here as foot, as no terminal is drawn."""
    TODAY = "2026-12-29"
    ANSWER = b"\x1b]11;rgb:1a1a/1b1b/2626\x1b\\\x1bP>|foot(1.28.0)\x1b\\\x1b[?62;4;22;28;29;52c"

    def history(self):
        """24 days of 12 routines, some done, and three old tasks: a list long enough to scroll."""
        import random
        from datetime import date, timedelta
        from lockin_core import Store
        rnd, start = random.Random(5), date(2026, 12, 29) - timedelta(days=24)
        s = Store(self.home.data / "lockin.db", source="tui")
        s.refresh_day(start)
        names = [f"Routine {i:02}" for i in range(12)]
        for n in names:
            s.add_routine(n)
        for i, title in enumerate(("Read and finish an article", "Notes in C++", "Complete BST preorder")):
            s.add_task(title, date=(start + timedelta(days=i * 3)).isoformat())
        for i in range(24):
            d = start + timedelta(days=i)
            s.refresh_day(d)
            for t in s.today_tasks(d):
                if t.routine_id and rnd.random() < 0.4 + 0.04 * names.index(t.title):
                    s.toggle(t.id)
        s.refresh_day(date(2026, 12, 29))
        s.log.close()

    def test_no_scroll_while_squares_are_on_screen(self):
        import fcntl, os, pty, re, select, struct, sys, termios, time
        from tests.terminal_driver import LAUNCH
        self.history()
        pid, fd = pty.fork()
        if pid == 0:
            os.execvpe(sys.executable, [sys.executable, str(LAUNCH)], self.home.env(TERM="xterm-256color"))
        out = bytearray()

        def read(seconds, until=None):
            end = time.monotonic() + seconds
            while (left := end - time.monotonic()) > 0 and not (until and until in out):
                if select.select([fd], [], [], left)[0]:
                    try:
                        out.extend(os.read(fd, 65536))
                    except OSError:
                        return
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("4H", 30, 110, 1210, 990))
            read(5, b"\x1b[c")
            os.write(fd, self.ANSWER)
            read(4, b"LockIN")
            read(0.4)
            for key in [b"4", b"\x1b[A"] + [b"j"] * 25 + [b"k"] * 25 + [b"1"]:
                os.write(fd, key)
                read(0.07)
            read(0.5)
            os.write(fd, b"q")
            read(1)
        finally:
            os.close(fd)
            os.waitpid(pid, 0)
        text = out.decode(errors="replace")
        self.assertIn("\x1bP0;1;0q", text)                       # (the squares were pictures)
        on_screen, scrolls = False, []
        for m in re.finditer(r"\x1bP0;1;0q|\x1b\[\d+;\d+H\x1b\[\d+X|\x1b\[\d*[ST]", text):
            e = m.group(0)
            if e.startswith("\x1bP"):
                on_screen = True
            elif e.endswith("X"):
                on_screen = False
            elif on_screen:
                scrolls.append(e)
        self.assertEqual(scrolls, [])                            # every scroll came after the squares were wiped
