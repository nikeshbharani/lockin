"""End to end: the mouse in the terminal app. Run: python3 -m unittest tests.e2e_mouse"""
import fcntl
import os
import pty
import random
import select
import struct
import termios
import time

from tests.terminal_driver import E2E, day_after


class Lists(E2E):
    def fill(self, n=3):
        for i in range(n):
            self.home.lockin("add", f"Task {i:02}")

    def done(self):
        return [t for t, done in self.home.board() if done]

    def test_pick_tick_and_open(self):
        self.fill()
        b = self.open()
        b.click("Task 01")
        self.assertIn("Task 01", b.selected())
        self.assertEqual(self.done(), [])                        # a click on the title only picks it
        b.tick("Task 02")
        self.assertEqual(self.done(), ["Task 02"])
        b.click("(u to undo)") if "(u to undo)" in b.screen() else b.keys("u")
        self.assertEqual(self.done(), [])
        b.click("Task 01", times=2)
        self.assertIn("Edit task", b.screen())
        b.click("Cancel")
        self.assertNotIn("Edit task", b.screen())
        b.tick("Task 00")
        b.tick("Task 00")                                        # it's in Done now: back again
        self.assertEqual(self.done(), [])
        self.assertHealthy(b)

    def test_a_double_click_on_a_box_ticks_only_one(self):
        self.fill()
        b = self.open()
        y, _ = b.find("Task 00")
        b.mouse(y, 3, times=2)
        self.assertEqual(self.done(), ["Task 00"])

    def test_fast_clicks_on_one_box_all_count(self):
        self.home.lockin("routine", "Gym", "--daily")
        b = self.open()
        b.keys("2", pause=0.2)
        y, _ = b.find("Gym")
        b.mouse(y, 2, times=3)
        self.assertIn("(paused)", b.screen())

    def test_tabs_sort_and_hints(self):
        self.fill()
        b = self.open()
        for tab, shows in (("Routines", "No routines yet"), ("Goals", "No goals yet"), ("Insights", "Needs a look"), ("Today", "Task 00")):
            b.click(f" {tab}", 2)
            self.assertIn(shows, b.screen())
        b.click("Sort: Priority")
        self.assertIn("Sort: Time", b.screen())
        b.click("Sorted by")                                     # a message: a click brings the hints back
        b.click("h history")
        self.assertIn("History · last 30 days", b.screen())
        b.click("h/Esc back")
        self.assertIn("Task 00", b.screen())
        b.click("Task 01")
        b.click("d delete")
        self.assertNotIn("Task 01", [t for t, _ in self.home.board()])
        b.click("(u to undo)", 3)
        self.assertIn("Task 01", [t for t, _ in self.home.board()])
        b.click("Undid")
        b.click("undo/redo", 6)                                  # the "redo" half
        self.assertNotIn("Task 01", [t for t, _ in self.home.board()])
        b.click("Redid")
        time.sleep(0.5)                                          # (not a double-click on what comes there)
        b.click("a add")
        b.type("By mouse")
        b.click(" Save ", 2)
        self.assertIn("By mouse", [t for t, _ in self.home.board()])
        b.click("Added")
        b.click("? keys")
        self.assertIn("Keyboard shortcuts", b.screen())
        self.assertIn("select text", b.screen())
        for text in ("Tasks and routines", "change priority", "Keyboard shortcuts"):
            b.click(text)                                        # on it: it stays
            self.assertIn("Keyboard shortcuts", b.screen())
        b.mouse(5, 1)                                            # beside it
        self.assertNotIn("Keyboard shortcuts", b.screen())
        b.click("? keys")
        b.click("? close")
        self.assertNotIn("Keyboard shortcuts", b.screen())
        b.click("q quit")
        time.sleep(0.4)
        self.assertIn("EXITED 0", b.screen())

    def test_the_wheel_stops_at_the_ends(self):
        self.fill(30)
        b = self.open()
        b.mouse(8, 20, 4)
        self.assertIn("Task 00", b.selected())
        b.mouse(8, 20, 5)
        self.assertIn("Task 03", b.selected())
        b.mouse(8, 20, 5, times=20)
        self.assertIn("Task 29", b.selected())
        b.mouse(8, 20, 4)
        self.assertIn("Task 26", b.selected())

    def test_a_click_in_a_scrolled_list_does_not_move_it(self):
        self.fill(30)
        b = self.open()
        b.keys("G", pause=0.2)
        before = b.find("Task 25")
        b.click("Task 25")
        self.assertIn("Task 25", b.selected())
        self.assertEqual(b.find("Task 25"), before)
        b.click("Task 25", times=2)
        self.assertIn("Edit task", b.screen())

    def test_long_overdue_opens_and_closes(self):
        self.fill()
        self.home.set_day(day_after(self.TODAY, 8))
        b = self.open()
        b.click("Long overdue (3)")
        self.assertIn("Task 01", b.screen())
        b.tick("Task 01")
        self.assertEqual(self.done(), ["Task 01"])
        b.click("▾ Long overdue")
        self.assertNotIn("Task 00", b.screen())

    def test_a_question_takes_yes_and_anything_else_is_no(self):
        self.home.lockin("routine", "Gym", "--daily")
        b = self.open()
        b.keys("2", "d", pause=0.2)
        b.mouse(8, 20, 5)                                        # the wheel doesn't answer
        self.assertIn("(y/n)", b.screen())
        b.click(" Today ", 2)                                    # no, and nothing else
        self.assertIn("● !!", b.screen())
        b.keys("d", pause=0.2)
        b.click("(y/n)", 1)
        self.assertIn("No routines yet", b.screen())

    def test_routines_history_and_upcoming(self):
        self.home.lockin("routine", "Gym", "--daily")
        self.home.lockin("add", "Later", "-d", "+3")
        b = self.open()
        b.keys("2", pause=0.2)
        b.click("●")
        self.assertIn("(paused)", b.screen())
        b.click("○")
        self.assertNotIn("(paused)", b.screen())
        b.click("Gym", times=2)
        self.assertIn("Edit routine", b.screen())
        b.click("Cancel")
        b.keys("1", "g", "Space", "l", pause=0.2)
        b.tick("Later")
        self.assertIn("Not due yet", b.screen())
        b.click("Later", times=2)
        self.assertIn("Edit task", b.screen())
        b.click("Cancel")
        b.keys("h", pause=0.2)
        b.tick("Gym")
        self.assertIn("Reopen “Gym”?", b.screen())
        b.click("(y/n)", 1)
        self.assertEqual(self.done(), [])
        self.assertHealthy(b)

    def test_at_midnight_a_click_waits_for_the_new_list(self):
        self.fill()
        b = self.open()
        y, _ = b.find("Task 01")
        self.home.set_day(day_after(self.TODAY))
        b.mouse(y, 3)
        self.assertIn("click that again", b.screen())
        self.assertEqual(self.done(), [])


class Forms(E2E):
    def test_every_kind_of_field(self):
        b = self.open()
        b.keys("2", "a", pause=0.2)
        b.type("Gm")
        b.click("Gm", 1)
        b.type("y")                                              # between them
        self.assertIn("Gym", b.screen())
        b.click("Every day", 3)                                  # the next choice
        self.assertIn("Weekdays", b.screen())
        b.click("Weekdays", -2)                                  # ‹: back
        self.assertIn("Every day", b.screen())
        for _ in range(3):
            b.mouse(*[v + d for v, d in zip(b.find("Repeat"), (0, 15))])
        self.assertIn("○Tue", b.screen())
        b.click("○Tue", 1)
        self.assertIn("●Tue", b.screen())
        b.click("[x] On", 1)                                     # the reminder: it would need a time
        b.click(" Save ", 2)
        self.assertEqual(self.home.sql("SELECT title FROM routines"), [("Gym",)])
        self.assertIn("Tue", self.home.sql("SELECT repeat FROM routines")[0][0] + b.screen())
        self.assertHealthy(b)

    def test_double_click_selects_the_text(self):
        self.home.lockin("add", "Old words")
        b = self.open()
        b.keys("e", pause=0.2)
        y, x = [(y, ln.rindex("Old words")) for y, ln in enumerate(b.lines()) if "Old words" in ln and "│" in ln][0]
        b.mouse(y, x + 2, times=2)
        b.type("New")
        b.keys("Enter", pause=0.3)
        self.assertEqual(self.home.board(), [("New", 0)])

    def test_save_says_what_is_wrong(self):
        b = self.open()
        b.keys("a", pause=0.2)
        b.click(" Save ", 1)
        self.assertIn("Give the task a name", b.screen())
        b.mouse(1, 1)                                            # outside, and nothing was typed
        self.assertNotIn("New task", b.screen())

    ASK, CANT = "Save your changes?", "Can't save this yet"

    def edit(self, *typed):
        self.home.lockin("add", "Report")
        b = self.open()
        b.click("Report", times=2)
        self.assertIn("Edit task", b.screen())
        if typed:
            b.type(*typed)
        return b

    def test_a_click_outside_closes_a_form_without_changes(self):
        b = self.edit()
        b.click("Edit task")                                     # on its frame, a label, a blank spot: it stays
        b.click("Priority  ")
        b.click("Added")
        self.assertIn("Edit task", b.screen())
        b.keys("Up", "End", "x", "BSpace", pause=0.1)            # typed and taken back: no change
        b.mouse(2, 12)                                           # over the Routines tab: only closes it
        self.assertNotIn("Edit task", b.screen())
        self.assertIn("[ ] !!", b.screen())
        self.assertHealthy(b)

    def outside(self, b, times=1):
        """A click beside whatever is open, each time somewhere else, so that two aren't a double-click."""
        self.at = (getattr(self, "at", 0) + 1) % 3
        b.mouse(2 * self.at, 0, times=times)

    def test_changes_are_saved_or_discarded_by_mouse(self):
        b = self.edit(" two")
        self.outside(b, 2)                                   # (a double-click asks too)
        self.assertIn(self.ASK, b.screen())
        b.click(self.ASK)                                        # on the question, but not on a button
        self.assertIn(self.ASK, b.screen())
        self.outside(b)                                            # beside it: back to the form
        self.assertNotIn(self.ASK, b.screen())
        self.assertIn("Report two", b.screen())
        b.type("!")                                              # which goes on where it was
        self.outside(b)
        b.resize(70, 20)
        self.assertIn(self.ASK, b.screen())
        b.click("  Save    ", 3)
        self.assertEqual(self.home.board(), [("Report two!", 0)])
        self.assertNotIn("Edit task", b.screen())
        b.click("Report", times=2)
        b.type("zz")
        self.outside(b)
        b.click("Discard", 2)
        self.assertNotIn("Edit task", b.screen())
        self.assertEqual(self.home.board(), [("Report two!", 0)])
        self.assertHealthy(b)

    def test_the_question_by_keys(self):
        b = self.edit()
        for keys, title, open_ in ((["Escape"], "Report", True), (["d", "Right", "Left", "Tab", "Tab", "Right", "Escape"], "Report", True),
                                   (["Right", "Enter"], "Report", False), (["Enter"], "Reportz", False),
                                   (["Right", "Right", "Left", "Enter"], "Reportzz", False), (["Tab", "Space"], "Reportzz", False)):
            if "Edit task" not in b.screen():
                b.keys("e", pause=0.2)
            b.keys("End", "z", pause=0.1) if "Reportz " not in b.screen() or title != "Report" else None
            self.outside(b)
            self.assertIn(self.ASK, b.screen(), keys)
            b.keys(*keys, pause=0.12)
            time.sleep(0.2)
            self.assertNotIn(self.ASK, b.screen(), keys)
            self.assertEqual(self.home.board(), [(title, 0)], keys)
            self.assertEqual("Edit task" in b.screen(), open_, keys)
        b.keys("e", "z", "Escape", pause=0.2)                    # Esc in the form: as ever, no question
        self.assertNotIn("Edit task", b.screen())
        self.assertNotIn(self.ASK, b.screen())
        self.assertEqual(self.home.board(), [("Reportzz", 0)])

    def test_something_wrong_offers_to_keep_editing(self):
        b = self.edit()
        y, x = b.find("--:--")
        b.mouse(y, x)
        b.type("99")
        b.keys("Up", "Up", pause=0.1)                            # in another field by now
        self.outside(b)
        self.assertIn(self.CANT, b.screen())
        self.assertNotIn("  Save    ", b.screen())               # there's no Save that couldn't work
        b.click("Keep editing", 2)
        self.assertNotIn(self.CANT, b.screen())
        self.assertIn("Edit task", b.screen())
        self.assertEqual(b.cursor()[1], y)                       # in the field it's about
        b.keys("C-u", pause=0.1)
        b.type("9:30")
        self.outside(b)
        self.assertIn(self.ASK, b.screen())
        b.click("  Save    ", 3)
        self.assertEqual(self.home.sql("SELECT time FROM tasks"), [("09:30",)])
        b.click("Report", times=2)                               # no name at all: discard it
        b.keys("C-u", pause=0.1)
        self.outside(b)
        self.assertIn("Give the task a name", b.screen())
        b.click("Discard", 2)
        self.assertNotIn("Edit task", b.screen())
        self.assertEqual(self.home.board(), [("Report", 0)])
        self.assertHealthy(b)

    def test_goals_and_routines_ask_and_say_what_is_wrong(self):
        b = self.open()
        b.keys("2", "a", pause=0.2)                              # a new routine has a reminder, which needs a time
        b.type("Gym")
        self.outside(b)
        self.assertIn("Reminders need a time", " ".join(b.screen().replace("│", " ").split()))
        b.click("Keep editing", 2)
        b.type("7")                                              # it's in Time already
        self.outside(b)
        b.click("  Save    ", 3)
        self.assertEqual(self.home.sql("SELECT title, time FROM routines"), [("Gym", "07:00")])
        b.keys("3", "a", pause=0.2)
        b.type("Learn Rust")
        b.click("Deadline")
        b.type("2020-01-01")
        self.outside(b)
        if self.ASK in b.screen():                               # only the saving finds out
            b.click("  Save    ", 3)
        self.assertIn(self.CANT, b.screen())
        self.assertEqual(self.home.sql("SELECT title FROM goals"), [])
        b.click("Keep editing", 2)
        b.click("Deadline")
        b.keys("C-u", pause=0.1)
        self.outside(b)
        b.click("  Save    ", 3)
        self.assertEqual(self.home.sql("SELECT title FROM goals"), [("Learn Rust",)])
        self.assertHealthy(b)

    def test_the_question_in_small_windows(self):
        b = self.edit(" two")
        for cols, rows in ((40, 12), (30, 8), (24, 9), (21, 6)):
            b.resize(cols, rows)
            self.outside(b)
            self.assertIn("Save", b.screen(), (cols, rows))
            self.assertIn("  Discard  ", b.screen(), (cols, rows))
            b.keys("Escape", pause=0.2)
            self.assertNotIn("  Discard  ", b.screen(), (cols, rows))
        self.outside(b)
        for cols, rows in ((10, 4), (3, 2), (1, 1), (90, 24)):
            b.resize(cols, rows)
        b.click("Discard", 1)
        self.assertEqual(self.home.board(), [("Report", 0)])
        self.assertHealthy(b)

    def test_more_clicks_than_two(self):
        """The extra ones aren't for what the first ones opened or closed."""
        self.home.lockin("add", "Report")
        b = self.open()
        b.click("Report", times=4)
        self.assertIn("Edit task", b.screen())
        time.sleep(0.6)
        y, x = [(y, ln.index("[ ]")) for y, ln in enumerate(b.lines()) if ln.startswith("  [ ]")][0]
        b.mouse(y, x, times=2)                                   # beside the form, over the task's box
        self.assertNotIn("Edit task", b.screen())
        self.assertEqual(self.home.board(), [("Report", 0)])
        time.sleep(0.6)
        b.click("d delete", times=2)
        self.assertEqual(self.home.board(), [])
        self.assertIn("(u to undo)", b.screen())

    def test_a_double_click_may_move_a_little(self):
        self.home.lockin("add", "Report")
        b = self.open()
        y, x = b.find("Report")
        b.mouse(y, x)
        b.mouse(y, x + 1)
        self.assertIn("Edit task", b.screen())

    def test_long_names_leave_room_for_the_answers(self):
        self.home.lockin("routine", "A routine with a very long name indeed, longer than the window is", "--daily")
        b = self.open(cols=60)
        b.keys("2", "d", pause=0.2)
        b.click("(y/n)", 1)
        self.assertIn("No routines yet", b.screen())
        b.click("(u to undo)", 3)
        self.assertIn("A routine with", b.screen())

    def test_done_back_then(self):
        self.home.lockin("add", "Report")
        self.home.set_day(day_after(self.TODAY, 4))               # Friday the 25th
        b = self.open()
        b.click("Bksp done earlier") if "Bksp" in b.screen() else b.keys("BSpace", pause=0.2)
        self.assertIn("Thu 24 Dec", b.screen())
        b.click("‹ Thu 24 Dec")
        self.assertIn("Wed 23 Dec", b.screen())
        b.mouse(1, 1)                                             # outside, with another day picked: it asks
        self.assertIn("Save your changes?", b.screen())
        b.mouse(1, 5)                                             # and back
        b.click(" 22 ", 1)
        self.assertIn("Tue 22 Dec", b.screen())
        b.click(" Save ", 1)
        self.assertEqual(self.home.sql("SELECT day FROM task_days WHERE outcome = 'done'"), [("2026-12-22",)])


class GoalsAndInsights(E2E):
    def test_goals(self):
        b = self.open()
        b.keys("3", "a", pause=0.2)
        b.type("Learn Rust")
        b.click(" Save ", 1)
        for s in ("one", "two"):
            b.keys("a", pause=0.2)
            b.type(s)
            b.keys("Enter", pause=0.3)
        b.keys("1", "3", pause=0.2)
        b.click("Esc back")
        b.click("Next: one", times=2)                            # either line of a goal opens it
        self.assertIn("[ ] one", b.screen())
        time.sleep(0.5)
        b.tick("[ ] one")
        self.assertIn("[✓] one", "\n".join(b.lines()))
        b.click("two", times=2)
        self.assertIn("Edit step", b.screen())
        b.click("Cancel")
        b.keys("k", "j", "b", pause=0.2)
        b.type("part")
        b.keys("Enter", pause=0.3)
        b.click("▾ two")
        self.assertNotIn("part", b.screen().split("Added")[0].replace("Added", ""))
        b.click("▸ two")
        self.assertIn("[ ] part", b.screen())
        self.assertHealthy(b)

    def test_insights(self):
        self.home.lockin("routine", "Gym", "--daily")
        self.home.lockin("routine", "Read", "--daily")
        self.home.lockin("add", "Stuck one")
        self.home.set_day(day_after(self.TODAY, 5))               # Saturday the 26th
        self.home.lockin("ls")
        b = self.open(cols=90, rows=36)
        b.click(" Insights", 2)
        row = next(ln for ln in b.lines() if ln.startswith("  Mon"))
        last = max(i for i, ch in enumerate(row) if ch == "■")
        top = b.find("  Mon")[0]
        b.mouse(top + 1, last)                                   # this week's Tuesday
        self.assertIn("Tue 22 Dec", b.screen())
        self.assertEqual(b.selected(), "")
        b.click("‹", 0)
        self.assertNotIn("Tue 22 Dec", b.screen())
        for _ in range(9):
            if "‹" in b.screen():
                b.click("‹", 0)                                  # to the start of the year, and no further
        self.assertHealthy(b)
        b.click(" Tasks ", 2)
        self.assertRegex(b.screen(), "Show   All   Routines   Tasks")
        b.click("one routine", 2)
        self.assertIn("1/2", b.screen())
        b.click("1/2")
        self.assertIn("2/2", b.screen())
        b.click(" All ", 1)
        b.click("waiting 5 days")
        self.assertIn("Stuck one", b.selected())
        b.mouse(20, 10, 5)
        self.assertIn("Gym", b.selected() + b.screen())
        b.mouse(20, 10, 4, times=4)
        self.assertEqual(b.selected(), "")                       # up out of the list
        b.click("waiting 5 days", times=2)
        self.assertIn("Edit task", b.screen())
        b.click("Cancel")
        b.click("t tomorrow")
        self.assertEqual(self.home.sql("SELECT date FROM tasks WHERE title = 'Stuck one'"), [("2026-12-27",)])
        self.assertHealthy(b)


class Terminals(E2E):
    def test_both_ways_of_reporting_and_a_wide_window(self):
        self.home.lockin("add", "Wide one", "-t", "09:00")
        for term, press in (("xterm-256color", lambda y, x: f"\x1b[<0;{x + 1};{y + 1}M\x1b[<0;{x + 1};{y + 1}m".encode()),
                            ("tmux-256color", lambda y, x: b"\x1b[M" + bytes([32, 33 + x, 33 + y]))):
            with self.subTest(term=term):
                b = self.open(term=term, cols=200)
                b.keys("s", pause=0.2)
                y, x = b.find("Sort: ")
                self.assertGreater(x, 150)
                was = "Time" in b.lines()[y]
                b.tmux("send-keys", "-t", b.session, "-H", *(f"{c:02x}" for c in press(y, x)))
                time.sleep(0.4)
                self.assertNotEqual("Time" in b.lines()[y], was, b.screen())
                self.assertHealthy(b)

    def test_through_tmux_with_its_mouse_on(self):
        """A terminal around tmux, as you'd use it: the click and the wheel go through tmux to LockIN."""
        for i in range(9):
            self.home.lockin("add", f"Task {i}")
        b = self.open()
        b.tmux("set", "-g", "mouse", "on")
        pid, fd = pty.fork()
        if pid == 0:
            os.execvpe("tmux", ["tmux", "-L", b.socket, "attach"], self.home.env(TERM="xterm-256color"))
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 25, 90, 0, 0))

            def read(seconds):
                end = time.monotonic() + seconds
                while (left := end - time.monotonic()) > 0:
                    if select.select([fd], [], [], left)[0]:
                        os.read(fd, 65536)
            read(1)
            y, x = b.find("Task 4")
            os.write(fd, f"\x1b[<0;{x + 1};{y + 1}M\x1b[<0;{x + 1};{y + 1}m".encode())
            read(0.5)
            self.assertIn("Task 4", b.selected())
            os.write(fd, f"\x1b[<65;{x + 1};{y + 1}M".encode())
            read(0.5)
            self.assertIn("Task 7", b.selected())
        finally:
            os.close(fd)
            os.waitpid(pid, 0)

    def test_the_mouse_is_given_back_on_quitting(self):
        b = self.open()
        self.assertEqual(b.tmux("display", "-p", "-t", b.session, "#{mouse_any_flag}").strip(), "1")
        b.keys("q", pause=0.5)
        self.assertEqual(b.tmux("display", "-p", "-t", b.session, "#{mouse_any_flag}").strip(), "0")

    def test_random_clicks_and_keys(self):
        seed = int(os.environ.get("LOCKIN_E2E_SEED", "0")) or random.randrange(10 ** 6)
        r = random.Random(seed)
        self.home.lockin("routine", "Gym", "--daily")
        for i in range(12):
            self.home.lockin("add", f"Task {i}")
        self.home.set_day(day_after(self.TODAY, 8))
        b = self.open()
        with self.subTest(seed=seed):
            for i in range(120):
                if r.random() < 0.3:
                    b.keys(r.choice(["1", "2", "3", "4", "h", "l", "a", "e", "Escape", "BSpace", "?", "x", "Enter", ",", ",", "G"]), pause=0.03)
                if r.random() < 0.04:
                    b.resize(*r.choice([(90, 24), (40, 12), (20, 8), (120, 40)]))
                h = len(b.lines())
                b.tmux("send-keys", "-t", b.session, "-H", *(f"{c:02x}" for c in b"\x1b[M" + bytes(
                    [32 + r.choice([0, 0, 0, 64, 65]), 33 + r.randrange(90), 33 + r.randrange(max(1, h))])))
                time.sleep(0.03)
                if b.exited():                                   # (it clicked q quit)
                    self.assertIn("EXITED 0", b.screen())
                    b = self.open()
            self.assertHealthy(b)
