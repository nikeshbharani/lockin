"""End to end: the Goals tab, and goals' steps on Today. Run: python3 -m unittest tests.e2e_goals"""
from tests.terminal_driver import E2E, day_after


class Goals(E2E):
    TODAY = "2026-12-14"  # a Monday

    def day(self, n: int) -> None:
        self.home.set_day(day_after(self.TODAY, n) if n else self.TODAY)

    def step(self, b, title: str, *more, key="a") -> None:
        """Adds a step with the form: `more` is typed after the title, as keys."""
        b.keys(key, pause=0.25)
        b.type(title)
        for k in more:
            b.keys(k, pause=0.05) if k in ("Down", "Right", "Left", "Up", "Space", "Tab") else b.type(k)
        b.keys("Enter", pause=0.35)

    def goal(self, *steps, cols=100, rows=30):
        """A board on the Goals tab, inside a new goal with these steps."""
        b = self.open(cols=cols, rows=rows)
        b.keys("3", "a", pause=0.3)
        b.type("Learn Rust")
        b.keys("Enter", pause=0.35)
        for s in steps:
            self.step(b, *((s,) if isinstance(s, str) else s))
        return b

    def line(self, b, text: str) -> str:
        return next((ln for ln in b.lines()[1:] if text in ln), "")  # (not the top bar: "done" has "one" in it)

    def on_today(self) -> list[tuple]:
        return self.home.sql("SELECT title, date FROM tasks WHERE goal_id IS NOT NULL AND done_at IS NULL"
                             " AND deleted_at IS NULL")


class Making(Goals):
    def test_a_goal_from_nothing(self):
        b = self.open(cols=100, rows=30)
        b.keys("3", pause=0.3)
        self.assertIn("No goals yet", b.screen())
        b.keys("a", pause=0.3)
        b.type("Learn Rust")
        b.keys("Down", pause=0.1)
        b.type("31/1")
        b.keys("Enter", pause=0.4)
        self.assertIn("No steps yet", b.screen())     # straight into it
        self.step(b, "Read chapter 1")
        self.assertIn("it's on Today", b.screen())
        self.step(b, "Read chapter 2")
        self.assertIn("on Today", self.line(b, "Read chapter 1  "))
        b.keys("Escape", pause=0.3)
        self.assertIn("0 of 2 · 48 days left", self.line(b, "◎ Learn Rust"))
        self.assertIn("on Today", self.line(b, "Next: Read chapter 1"))
        b.keys("1", pause=0.3)
        self.assertIn("◎ Learn Rust", self.line(b, "Read chapter 1"))
        self.assertNotIn("Read chapter 2", b.screen())
        self.assertHealthy(b)

    def test_four_levels(self):
        b = self.goal("Basics")
        for t in ("Book", "Part 1", "Chapter 1"):
            self.step(b, t, key="b")
        self.assertIn("Chapter 1", b.selected())
        b.keys("b", pause=0.2)
        self.assertIn("4 levels deep", b.screen())
        self.step(b, "Chapter 2")                      # a: beside it
        cols = [self.line(b, t).index(t[:4]) for t in ("Basics", "Book", "Part 1", "Chapter 1", "Chapter 2")]
        self.assertEqual(cols[0] < cols[1] < cols[2] < cols[3], True, cols)
        self.assertEqual(cols[3], cols[4])
        self.assertEqual([t for t, _ in self.on_today()], ["Chapter 1"])
        self.assertIn("0 of 2", self.line(b, "Basics"))

    def test_a_repeating_step(self):
        # Repeat: No → Every day → Weekdays → Weekends → Chosen days (Mon, Wed, Fri to begin with)
        b = self.goal(("Rust exercises", "Down", "Right", "Right", "Right", "Right", "Down", "Down", "3"), "Project")
        self.assertIn("Mon, Wed, Fri · 0 of 3 times · on Today", self.line(b, "Rust exercises"))
        b.keys("Up", "Space", pause=0.3)
        self.assertIn("1 of 3 times · comes Wed 16 Dec", self.line(b, "Rust exercises"))

    def test_a_form_says_what_is_wrong_and_stays_open(self):
        b = self.goal()
        b.keys("a", "Enter", pause=0.2)
        self.assertIn("Give the step a name", b.screen())
        b.type("run")
        b.keys("Down", "Right", "Enter", pause=0.15)
        self.assertIn("Say how many times", b.screen())
        b.keys("Escape", pause=0.2)
        self.assertEqual(self.on_today(), [])
        self.assertHealthy(b)

    def test_a_deadline_before_the_last_step_is_refused(self):
        b = self.goal("one", "two", "three")
        b.keys("Escape", "e", "Down", pause=0.2)
        b.type("tomorrow")
        b.keys("Enter", pause=0.3)
        self.assertIn("needs until", b.screen())
        self.assertIn("Edit goal", b.screen())        # still open
        b.keys("C-u")
        b.type("+2")
        b.keys("Enter", pause=0.3)
        self.assertEqual(self.home.sql("SELECT deadline FROM goals WHERE parent_id IS NULL"), [("2026-12-16",)])
        b.keys("Enter", "a", pause=0.3)
        b.type("four")                                 # past the deadline now
        b.keys("Enter", pause=0.3)
        self.assertIn("needs until", b.screen())
        b.keys("Escape", pause=0.2)
        self.assertEqual(len(self.home.sql("SELECT id FROM goals")), 4)


class Doing(Goals):
    def test_one_a_day(self):
        b = self.goal("one", "two", "three")
        b.keys("1", "Space", pause=0.4)
        self.assertIn("Done · “two” comes tomorrow", b.screen())
        self.assertEqual(self.on_today(), [])
        self.day(1)
        b.keys("j", pause=0.7)
        self.assertEqual(self.on_today(), [("two", "2026-12-15")])
        self.assertIn("two", b.screen())

    def test_three_days_late_they_come_one_after_another_overdue(self):
        self.goal("one", "two", "three", "four", "five").close()
        self.day(3)
        b = self.open(cols=100, rows=30)
        self.assertIn("overdue", self.line(b, "one  "))
        b.keys("3", pause=0.3)
        self.assertIn("3 days behind", self.line(b, "◎ Learn Rust"))
        b.keys("1", pause=0.2)
        for title, date, late in (("two", "15", True), ("three", "16", True), ("four", "17", False)):
            b.keys("Space", pause=0.4)
            self.assertEqual(self.on_today(), [(title, f"2026-12-{date}")])
            self.assertEqual("overdue" in self.line(b, f"[ ] !!  {title}"), late, b.screen())
            self.assertIn(f"next: “{title}”", b.screen())
        b.keys("Space", pause=0.4)
        self.assertIn("“five” comes tomorrow", b.screen())
        self.assertEqual(self.on_today(), [])
        b.keys("3", pause=0.3)
        self.assertNotIn("behind", self.line(b, "◎ Learn Rust"))
        self.assertHealthy(b)

    def test_ticking_in_the_goal(self):
        b = self.goal("one", "two")
        self.assertIn("two", b.selected())
        b.keys("Space", pause=0.3)
        self.assertIn("Its turn comes after “one”", b.screen())
        b.keys("Up", "Space", pause=0.3)
        self.assertIn("[✓]", self.line(b, "one"))
        b.keys("Down", "Space", pause=0.3)
        self.assertIn("It comes tomorrow", b.screen())
        b.keys("Up", "Space", pause=0.3)               # not done after all
        self.assertIn("[ ]", self.line(b, "one"))
        self.assertEqual(self.on_today(), [("one", "2026-12-14")])

    def test_undo_across_an_arrival(self):
        self.goal("one", "two").close()
        self.day(1)
        b = self.open(cols=100, rows=30)
        b.keys("Space", pause=0.4)
        self.assertEqual([t for t, _ in self.on_today()], ["two"])
        b.keys("u", pause=0.4)
        self.assertEqual([t for t, _ in self.on_today()], ["one"])
        b.keys("r", pause=0.4)
        self.assertEqual([t for t, _ in self.on_today()], ["two"])

    def test_the_last_step_finishes_the_goal(self):
        b = self.goal("one")
        b.keys("Space", pause=0.3)
        self.assertIn("“Learn Rust” is done", b.screen())
        b.keys("Escape", pause=0.3)
        self.assertIn("████████████  1 of 1 · done today", self.line(b, "◎ Learn Rust"))

    def test_deleted_on_today_it_is_back_tomorrow(self):
        b = self.goal("one", "two")
        b.keys("1", "d", pause=0.4)
        self.assertIn("off Today until tomorrow", b.screen())
        self.assertEqual(self.on_today(), [])
        b.keys("3", pause=0.3)
        self.assertIn("off Today until tomorrow", self.line(b, "one"))
        self.day(1)
        b.keys("1", "j", pause=0.6)
        self.assertEqual(self.on_today(), [("one", "2026-12-14")])

    def test_put_off_to_a_later_day(self):
        b = self.goal("one", "two")
        b.keys("1", "e", "Down", "Down", "C-u", pause=0.2)
        b.type("+3")
        b.keys("Enter", "3", "Home", "Space", pause=0.4)
        self.assertIn("It comes Thu 17 Dec", b.screen())  # not before its day, as in Upcoming
        self.assertEqual(self.on_today(), [("one", "2026-12-17")])
        b.keys("l", "d", pause=0.4)
        self.assertIn("off Today until tomorrow", b.screen())
        b.keys("u", pause=0.4)
        self.assertEqual(self.on_today(), [("one", "2026-12-17")])

    def test_reopened_after_its_goal_was_deleted(self):
        b = self.goal("one", "two")
        b.keys("Up", "Space", "Escape", "d", "y", "h", pause=0.35)
        self.assertIn("◎ Learn Rust", self.line(b, "] !!  one"))
        b.keys("Space", "y", "Escape", "1", pause=0.4)
        self.assertIn("[ ] !!  one", b.screen())       # on Today again, as an ordinary task
        self.assertNotIn("Learn Rust", b.screen())
        b.keys("Space", pause=0.4)
        self.assertIn("All done for today", b.screen())
        self.assertHealthy(b)

    def test_history_and_commands_name_the_goal(self):
        b = self.goal("one", "two")
        b.keys("Up", "Space", "h", pause=0.4)
        self.assertIn("◎ Learn Rust", self.line(b, "] !!  one"))
        b.keys("Escape", pause=0.3)
        self.assertIn("two", b.screen())               # back in the goal
        b.close()
        self.assertIn("one  ◎ Learn Rust", self.home.lockin("history").stdout)
        self.day(1)
        out = self.home.lockin("goals").stdout
        self.assertIn("◎ Learn Rust  1 of 2 · on track", out)
        self.assertIn("Next: two  (on Today)", out)
        self.assertIn("two  ◎ Learn Rust", self.home.lockin("ls").stdout)
        self.home.lockin("done", self.home.number("two"))
        self.assertIn("2 of 2 · done today", self.home.lockin("goals").stdout)

    def test_a_reminder(self):
        b = self.goal()
        self.step(b, "call", "Down", "Down", "Down", "Down", "Down", "9am", "Down", "Space")
        self.assertEqual(self.home.sql("SELECT time, remind FROM tasks"), [("09:00", 1)])


class InInsights(Goals):
    def test_filter_by_goal(self):
        b = self.goal("one", "two", "three")
        b.keys("Up", "Up", "Space", "Escape", "a", pause=0.3)
        b.type("Run 10K")
        b.keys("Enter", pause=0.4)
        self.step(b, "run")
        self.home.lockin("routine", "Gym", "--daily")
        self.day(3)
        b.keys("4", pause=0.7)
        self.assertIn("Show   All   Routines   Tasks   Goals   one routine or goal", b.screen())
        b.keys("Escape", "f", "f", "f", pause=0.2)      # Goals
        self.assertIn("Goals      2 in progress · 2 behind", b.screen())
        self.assertIn("Learn Rust  1 of 3 · 2 days behind", b.screen())
        self.assertIn("Run 10K  0 of 1 · 3 days behind", b.screen())
        self.assertIn("Today · 0 of 2 so far · open: run, two", b.screen())
        b.keys("f", pause=0.2)
        self.assertIn("⟳ Gym  1/1", b.screen())
        b.keys("f", pause=0.2)
        self.assertIn("◎ Learn Rust  1/2", b.screen())
        self.assertIn("Goal       1 of 3 steps · 2 days behind", b.screen())
        self.assertIn("Finish     Thu 17 Dec, doing each step on its day from now", b.screen())
        b.keys("Up", "Up", "Up", pause=0.2)
        self.assertIn("Mon 14 Dec · 1 of 1 done", b.screen())  # only its own
        for cols, rows in ((60, 24), (30, 14), (24, 9), (100, 34)):
            b.resize(cols, rows)
            b.keys("f", "F", pause=0.1)
        self.assertHealthy(b)
        b.keys("3", "Escape", "Home", "d", "y", pause=0.4)  # that goal is gone: back to All
        b.keys("4", "Escape", pause=0.4)
        self.assertIn("0 of 2 so far", b.screen())
        self.assertNotIn("Learn Rust", b.screen())

    def test_no_goals_no_filter(self):
        b = self.open(cols=100, rows=30)
        b.keys("4", pause=0.4)
        self.assertNotIn("one routine or goal", b.screen())
        self.assertIn("Show   All   Routines   Tasks", b.screen())


class Odd(Goals):
    """Things that happen rarely, or to people with unusual lists. (The Windows app has the same tests.)"""

    def test_new_year_and_a_leap_day(self):
        self.home.set_day("2027-12-31")
        b = self.goal("one", "two", ("party", "Down", "Down", "Down", "29/2/2028"), "tidy up")
        for title, day in (("one", "2027-12-31"), ("two", "2028-01-01"), ("party", "2028-02-29"), ("tidy up", "2028-03-01")):
            self.home.set_day(day)
            b.keys("1", pause=0.6)
            self.assertEqual(self.on_today(), [(title, day)])
            b.keys("Space", pause=0.4)
        b.keys("3", pause=0.3)
        self.assertIn("4 of 4 · done today", self.line(b, "◎ Learn Rust"))

    def test_unusual_titles(self):
        titles = ["日本語を勉強する", "run 🏁", "<b>&amp;</b> {curly} $x [y]", "a" * 200]
        b = self.goal(*titles)
        self.assertEqual([t for t, in self.home.sql("SELECT title FROM goals WHERE parent_id IS NOT NULL ORDER BY position")], titles)
        self.assertIn("日本語を勉強する", b.screen())
        for cols in (100, 60, 34):
            b.resize(cols, 20)
            b.keys("Escape", "Enter", "End", "1", "3", pause=0.1)
            for ln in b.lines():
                self.assertLessEqual(len(ln), cols)
        self.assertHealthy(b)
        self.assertIn("日本語を勉強する", self.home.lockin("goals").stdout)

    def test_midnight_with_a_form_open(self):
        b = self.goal("one", "two")
        b.keys("Up", "Space", "Down", "e", pause=0.3)
        b.type(" for real")
        self.day(1)                                    # two arrives behind the form
        self.home.lockin("ls")
        b.keys("Enter", pause=0.6)
        self.assertEqual(self.on_today(), [("two for real", "2026-12-15")])
        self.assertHealthy(b)

    def test_the_clock_goes_back(self):
        b = self.goal("one", "two")
        b.keys("Up", "Space", pause=0.3)
        for n in (5, 0, 1):
            self.day(n)
            b.keys("Down", pause=0.6)
            self.assertLessEqual(len(self.on_today()), 1)
        self.assertEqual([t for t, _ in self.on_today()], ["two"])
        self.assertHealthy(b)

    def test_a_month_away_on_a_repeating_step(self):
        self.goal(("run", "Down", "Right", "Right", "Down", "4"), "rest").close()  # weekdays, 4 times
        self.day(30)
        b = self.open(cols=100, rows=30)
        done = []
        while self.on_today() and len(done) < 9:       # all owed from back then: they can be caught up now
            done += self.on_today()
            b.keys("Space", pause=0.4)
        self.assertEqual(done, [("run", f"2026-12-{d}") for d in (14, 15, 16, 17)] + [("rest", "2026-12-18")])

    def test_a_later_start_takes_the_step_off_today(self):
        b = self.goal("Basics")
        self.step(b, "one", key="b")
        b.keys("Up", "e", "Down", pause=0.2)
        b.type("+3")
        b.keys("Enter", pause=0.4)
        self.assertEqual(self.on_today(), [])
        self.assertIn("comes Thu 17 Dec", self.line(b, "one"))


class Changing(Goals):
    def test_edit_follows_to_today_and_back(self):
        b = self.goal("one")
        b.keys("e", pause=0.3)
        b.type(" more")
        b.keys("Enter", pause=0.4)
        self.assertEqual([t for t, _ in self.on_today()], ["one more"])
        b.keys("1", "e", pause=0.3)
        b.type(" time")
        b.keys("Enter", "3", pause=0.4)
        self.assertIn("one more time", b.screen())

    def test_moving(self):
        b = self.goal("one", "two", "three")
        b.keys("S-Up", pause=0.3)
        b.keys("K", pause=0.3)
        self.assertIn("three", b.selected())
        self.assertEqual([t for t, _ in self.on_today()], ["three"])
        b.keys("u", "u", pause=0.4)
        self.assertEqual([t for t, _ in self.on_today()], ["one"])
        b.keys("J", pause=0.3)
        self.assertHealthy(b)

    def test_delete_a_step_at_once_and_a_goal_after_asking(self):
        b = self.goal("one", "two")
        b.keys("Up", "d", pause=0.4)
        self.assertEqual([t for t, _ in self.on_today()], ["two"])
        b.keys("u", pause=0.4)
        self.assertEqual([t for t, _ in self.on_today()], ["one"])
        self.assertIn("one", b.selected())
        b.keys("Escape", "d", pause=0.3)
        self.assertIn("Delete “Learn Rust” and its 2 steps?  (y/n)", b.screen())
        b.keys("n", pause=0.2)
        self.assertIn("Learn Rust", b.screen())
        b.keys("d", "y", pause=0.4)
        self.assertIn("No goals yet", b.screen())
        self.assertEqual(self.on_today(), [])
        b.keys("u", pause=0.4)
        self.assertIn("0 of 2", self.line(b, "◎ Learn Rust"))
        self.assertEqual([t for t, _ in self.on_today()], ["one"])

    def test_folding(self):
        b = self.goal("Basics")
        self.step(b, "one", key="b")
        self.step(b, "two")
        b.keys("Left", pause=0.2)                      # up to what it's under
        self.assertIn("Basics", b.selected())
        b.keys("Left", pause=0.2)
        self.assertIn("▸ Basics", b.screen())
        self.assertNotIn("two", b.screen())
        b.keys("Right", pause=0.2)
        self.assertIn("two", b.screen())

    def test_another_lockin_changes_it_meanwhile(self):
        b = self.goal("one", "two")
        self.home.lockin("done", self.home.number("one"))
        b.keys("Home", pause=0.5)
        self.assertIn("[✓]", self.line(b, "one"))
        self.assertHealthy(b)

    def test_any_window_and_terminal(self):
        b = self.goal(("run a very long way round the lake and back", "Down", "Right", "Down", "12"), "two", "three")
        for cols, rows in ((60, 14), (30, 7), (4, 3), (1, 1), (200, 60), (24, 9), (40, 10), (80, 24)):
            b.resize(cols, rows)
            b.keys("k", "Escape", "j", "Enter", "?", "?", pause=0.07)
        self.assertHealthy(b)
        self.assertIn("overdue" if "overdue" in b.screen() else "on Today", b.screen())
        b.resize(60, 20)
        b.keys("Home", pause=0.2)
        self.assertIn("run a very long way round", b.selected())  # its name before its details
        self.assertIn("on Today", b.selected())
        for term in ("vt100", "xterm"):
            o = self.open(term=term)
            o.keys("3", "Enter", pause=0.3)
            self.assertIn("two", o.screen())
            self.assertHealthy(o)

    def test_many_goals_scroll(self):
        with_goals = self.goal("one")
        for n in range(8):
            with_goals.keys("Escape", "a", pause=0.25)
            with_goals.type(f"Goal {n}")
            with_goals.keys("Enter", pause=0.3)
        b = with_goals
        b.keys("Escape", pause=0.2)
        b.resize(80, 14)
        for want in ("Goal 7", "Learn Rust", "Goal 0"):
            self.assertIn(want, b.selected())
            b.keys("Down", pause=0.45)                 # goes round
        b.keys("End", pause=0.2)
        self.assertIn("Goal 7", b.selected())
        self.assertHealthy(b)
