"""End to end: goals in the Windows app. Run: python3 -m unittest tests.e2e_windows_goals

The last class has both apps open on the same data, so it needs tmux as well."""
import datetime as real
import os
import random
import shutil
import sqlite3
import time
import unittest
import unittest.mock
from datetime import timedelta

from tests import terminal_driver
from tests.windows_driver import WindowsE2E


class Goals(WindowsE2E):
    def goal(self, *steps, title="Learn Rust", **kw) -> None:
        """A goal with these steps, made with the forms, and left open."""
        self.app.set_view("goals")
        self.app.goal_in = None
        self.key("a")
        self.fill(title=title, **kw)
        for s in steps:
            self.key("a")
            form = self.fill(**({"title": s} if isinstance(s, str) else s))
            self.assertIsNone(self.app.modal, form.err["text"] if self.app.modal else "")

    def step(self, title, **kw) -> dict:
        return {"title": title, **kw}

    def on_today(self) -> list[tuple]:
        return self.sql("SELECT title, date FROM tasks WHERE goal_id IS NOT NULL AND done_at IS NULL AND deleted_at IS NULL")

    def names(self) -> list[str]:
        return [t for t, _ in self.on_today()]


class Making(Goals):
    def test_from_nothing_with_the_mouse(self):
        self.app.set_view("goals")
        self.assertEqual(self.app.rows[0].text, "No goals yet")
        self.click("No goals yet", "cta")
        self.fill(title="Learn Rust", deadline="31/1")
        self.assertIn("No steps yet", self.drawn())
        self.click("No steps yet", "cta")
        self.fill(title="Read chapter 1")
        self.assertIn("it's on Today", self.app.msg)
        self.app.add()                                # the button at the bottom
        self.fill(title="Read chapter 2")
        self.assertEqual(self.titles(), ["Read chapter 1", "Read chapter 2"])
        self.assertIn("on Today", self.drawn("Read chapter 1"))
        self.click("Learn Rust", "back")
        self.assertIn("0 of 2", self.drawn("Learn Rust"))
        self.assertIn("48 days left", self.drawn("Learn Rust"))
        self.assertIn("Next: Read chapter 1", self.drawn("Learn Rust"))
        self.app.set_view("today")
        self.assertEqual(self.titles(), ["Read chapter 1"])
        self.assertIn("◎ Learn Rust", self.drawn("Read chapter 1"))

    def test_the_tabs(self):
        self.key("3")
        self.assertEqual(self.app.view, "goals")
        self.key("4")
        self.assertEqual(self.app.view, "insights")
        self.key("ISO_Left_Tab")
        self.assertEqual(self.app.view, "goals")
        self.key("C-4", "C-3", "Tab", "Tab")
        self.assertEqual(self.app.view, "today")
        self.key("i")
        self.assertEqual(self.app.view, "insights")

    def test_four_levels(self):
        self.goal("Basics")
        self.app.kb = True
        for t in ("Book", "Part 1", "Chapter 1"):
            self.key("b")
            self.fill(title=t)
            self.assertEqual(self.picked() or self.app.current().item.title, t)
        self.key("b")
        self.assertIsNone(self.app.modal)
        self.assertIn("4 levels deep", self.app.msg)
        self.assertNotIn("Break down…", self.menu("Chapter 1"))
        self.key("a")
        self.fill(title="Chapter 2")                  # beside it
        v = self.app.store.goal_view()
        self.assertEqual([v.level[g.id] for g in v.under(v.goals[0].id)], [0, 1, 2, 3, 4, 4])
        self.assertEqual(self.names(), ["Chapter 1"])
        lefts = [self.row(t).hit for t in ("Basics", "Book", "Part 1", "Chapter 1")]
        self.assertEqual(lefts, sorted(set(lefts)))   # each further in

    def test_a_repeating_step(self):
        self.goal(self.step("Rust exercises", repeat="days", days=[0, 2, 4], times="3"), "Project")
        self.assertIn("Mon, Wed, Fri", self.drawn("Rust exercises"))
        self.click("Rust exercises", "check")
        self.assertIn("1 of 3 times", self.drawn("Rust exercises"))
        self.assertIn("comes Wed 16 Dec", self.drawn("Rust exercises"))
        for days in (2, 2):
            self.go(days)
            self.click("Rust exercises", "check")
        self.go(1)
        self.assertEqual(self.names(), ["Project"])

    def test_the_form_says_what_is_wrong_and_stays_open(self):
        self.goal()
        self.key("a", "Return")
        self.assertIn("Give the step a name", self.error())
        for kw, says in ((dict(title="run", repeat="daily", times="lots"), "Say how many times"),
                         (dict(repeat="days", days=[], times="2"), "Pick at least one day"),
                         (dict(days=[1], start="yesterday-ish"), ""), (dict(start="1/12/2020"), "has passed"),
                         (dict(start="", time="25:99"), ""), (dict(time="", remind=True), "needs a time")):
            self.fill(**kw)
            self.assertIsNotNone(self.app.modal, kw)
            self.assertIn(says, self.error())
            self.assertTrue(self.error())
        self.key("Escape")
        self.assertEqual(self.sql("SELECT count(*) FROM goals"), [(1,)])

    def test_editing_keeps_what_was_there(self):
        self.goal(self.step("run", repeat="days", days=[0, 3], times="5", pri=1, time="7", remind=True,
                            start="today", deadline="+60"))
        before = self.sql("SELECT * FROM goals")
        self.click("run")
        self.key("Return")
        self.assertEqual(self.sql("SELECT * FROM goals"), before)

    def test_a_heading_only_has_a_name_and_dates(self):
        self.goal("Basics")
        self.menu("Basics", "Break down…")
        self.fill(title="one")
        self.menu("Basics", "Edit…")
        self.assertFalse(hasattr(self.app.modal, "repeat"))
        self.fill(title="The basics", start="+3")
        self.assertEqual(self.names(), [])            # what's under it waits too
        self.go(3)
        self.assertEqual(self.names(), ["one"])

    def test_deadlines(self):
        self.goal("one", "two", "three")
        self.click("Learn Rust", "edit")
        self.fill(deadline="tomorrow")
        self.assertIn("needs until", self.error())
        self.fill(deadline="+2")
        self.key("a")
        self.fill(title="four")
        self.assertIn("needs until", self.error())
        self.key("Escape")
        self.assertEqual(self.titles(), ["one", "two", "three"])


class Doing(Goals):
    def test_one_a_day(self):
        self.goal("one", "two")
        self.app.set_view("today")
        self.click("one", "check")
        self.assertIn("“two” comes tomorrow", self.app.msg)
        self.assertEqual(self.on_today(), [])
        self.go(1)                                    # midnight, with the app open
        self.assertEqual(self.titles(), ["two"])
        self.assertNotIn("Overdue", self.drawn("two"))

    def test_catching_up(self):
        self.goal("one", "two", "three", "four", "five")
        self.go(3)
        self.key("Escape")
        self.assertIn("3 days behind", self.drawn("Learn Rust"))
        self.app.set_view("today")
        for title, day, late in (("one", 14, True), ("two", 15, True), ("three", 16, True), ("four", 17, False)):
            self.assertEqual(self.on_today(), [(title, f"2026-12-{day}")])
            self.assertEqual("Overdue" in self.drawn(title), late)
            self.click(title, "check")
        self.assertEqual(self.on_today(), [])
        self.app.set_view("goals")
        self.assertIn("on track", self.drawn("Learn Rust"))

    def test_ticking_in_the_goal(self):
        self.goal("one", "two")
        self.click("two", "check")
        self.assertIn("comes after “one”", self.app.msg)
        self.click("one", "check")
        self.click("two", "check")
        self.assertIn("It comes tomorrow", self.app.msg)
        self.click("one", "check")                    # not done after all
        self.assertEqual(self.names(), ["one"])
        self.assertEqual(self.menu("one")[0], "Mark done")
        self.assertNotIn("Mark done", self.menu("two"))
        self.menu("one", "Mark done")
        self.assertEqual(self.menu("one")[0], "Mark not done")

    def test_done_on_an_earlier_day(self):
        self.goal("one", "two")
        self.go(3)
        self.app.set_view("today")
        t = self.app.store.today_tasks()[0]
        self.app.finish_on(t, self.now - timedelta(days=2))
        self.assertEqual(self.on_today(), [("two", "2026-12-15")])
        self.key("C-z")
        self.assertEqual(self.on_today(), [("one", "2026-12-14")])

    def test_deleted_on_today_it_is_back_tomorrow(self):
        self.goal("one")
        self.app.set_view("today")
        self.menu("one", "Delete")
        self.assertIn("off Today until tomorrow", self.app.msg)
        self.app.set_view("goals")
        self.assertIn("off Today until tomorrow", self.drawn("one"))
        self.click("one", "check")
        self.assertIn("back tomorrow", self.app.msg)
        self.go(1)
        self.assertEqual(self.names(), ["one"])

    def test_the_last_step(self):
        self.goal("one")
        self.click("one", "check")
        self.assertIn("“Learn Rust” is done", self.app.msg)
        self.key("Escape")
        self.assertEqual([r.text for r in self.app.rows if r.kind == "head"], ["Finished  ·  1"])
        self.assertIn("done today", self.drawn("Learn Rust"))
        self.key("Return", "a")                       # there's more to it after all
        self.fill(title="two")
        self.key("Escape")
        self.assertEqual([r.text for r in self.app.rows if r.kind == "head"], ["In progress  ·  1"])

    def test_history_upcoming_and_the_edit_form_name_the_goal(self):
        self.goal("one", "two")
        self.click("one", "check")
        self.app.set_view("history")
        self.assertIn("◎ Learn Rust", self.drawn("one"))
        self.go(1)
        self.app.set_view("today")
        self.click("two")
        self.assertIn("◎ Learn Rust", str([w["text"] for w in self.app.modal.body.winfo_children() if "text" in w.keys()]))
        self.fill(date="+3")
        self.app.set_view("upcoming")
        self.assertIn("◎ Learn Rust", self.drawn("two"))
        self.app.set_view("goals")
        self.key("Escape")
        self.assertIn("3 days behind", self.drawn("Learn Rust"))  # put off

    def test_put_off_and_reopened(self):
        self.goal("one", "two")
        self.app.store.update_task(self.app.store.tasks[0].id, date="2026-12-17")
        self.app.render()
        self.click("one", "check")
        self.assertIn("It comes Thu 17 Dec", self.app.msg)
        self.app.store.update_task(self.app.store.tasks[0].id, date="2026-12-14")
        self.app.render()
        self.click("one", "check")
        self.app.store.delete_goal(self.app.goal_in)
        self.app.set_view("history")
        self.click("one")
        self.key("Return")                            # Reopen
        self.app.set_view("today")
        self.assertEqual(self.titles(), ["one"])      # an ordinary task now
        self.go(1)
        self.assertEqual(self.titles(), ["one"])

    def test_a_reminder(self):
        self.goal(self.step("call", time="12:01", remind=True))
        self.tick()
        self.assertEqual(self.popups, [])
        self.at = real.time(12, 1)
        self.tick()
        self.tick()
        self.assertEqual(self.popups, ["call"])


class Changing(Goals):
    def test_undo_and_redo(self):
        self.goal("one", "two")
        self.go(1)
        self.click("one", "check")
        self.assertEqual(self.names(), ["two"])
        self.key("C-z")
        self.assertEqual((self.names(), self.app.view), (["one"], "goals"))
        self.key("C-y")
        self.assertEqual(self.names(), ["two"])

    def test_moving(self):
        self.goal("one", "two", "three")
        self.app.kb = True
        self.key("S-Up", "K")
        self.assertEqual((self.titles(), self.picked(), self.names()), (["three", "one", "two"], "three", ["three"]))
        self.key("K")                                 # already the first
        self.key("J")
        self.menu("three", "Move down")
        self.assertEqual(self.titles(), ["one", "two", "three"])
        self.assertNotIn("Move down", self.menu("three"))

    def test_a_move_that_breaks_a_deadline_is_refused(self):
        self.goal(self.step("one", deadline="today"), "two")
        self.menu("two", "Move up")
        self.assertIn("needs until", self.app.msg)
        self.assertEqual(self.titles(), ["one", "two"])

    def test_deleting(self):
        self.goal("one", "two")
        self.menu("one", "Delete")
        self.assertEqual(self.names(), ["two"])
        self.key("C-z")
        self.assertEqual(self.app.current().item.title, "one")
        self.key("Escape")
        self.menu("Learn Rust", "Delete…")
        self.key("Escape")                            # not after all
        self.assertEqual(self.titles(), ["Learn Rust"])
        self.menu("Learn Rust", "Delete…")
        self.key("Return")
        self.assertEqual((self.app.rows[0].text, self.on_today()), ("No goals yet", []))
        self.key("C-z")
        self.assertEqual((self.titles(), self.names()), (["Learn Rust"], ["one"]))

    def test_delete_from_the_form(self):
        self.goal("one", "two")
        self.click("one")
        form = self.app.modal
        form.close()
        form.on_delete()
        self.assertEqual(self.titles(), ["two"])

    def test_folding(self):
        self.goal("Basics")
        self.menu("Basics", "Break down…")
        self.fill(title="one")
        self.app.kb = True
        self.key("Left")
        self.assertEqual(self.picked(), "Basics")
        self.key("Left")
        self.assertEqual(self.titles(), ["Basics"])
        self.click("Basics", "check")                 # its ▸
        self.assertEqual(self.titles(), ["Basics", "one"])
        self.key("space")
        self.assertEqual(self.titles(), ["Basics"])


class Odd(Goals):
    """Things that happen rarely, all at once, or to people with unusual lists."""

    def test_new_year_and_a_leap_day(self):
        self.now = real.date(2027, 12, 31)
        self.goal("one", "two", self.step("party", start="29/2/2028"), "tidy up")
        self.click("one", "check")
        self.go(1)
        self.assertEqual(self.on_today(), [("two", "2028-01-01")])
        self.click("two", "check")
        self.go(59)
        self.assertEqual(self.on_today(), [("party", "2028-02-29")])
        self.click("party", "check")
        self.go(1)
        self.assertEqual(self.on_today(), [("tidy up", "2028-03-01")])

    def test_unusual_titles(self):
        long = "Read the whole of “The Rust Programming Language”, twice, " * 6
        titles = ["日本語を勉強する", "🏃‍♀️ run 🏁", "<b>&amp;</b> {curly} $x [y] \\n", "عربي", long.strip(), "a" * 300]
        self.goal(*titles, title="🎯 目標 " + "x" * 200)
        self.assertEqual(self.titles(), titles)
        self.key("Escape", "4", "1", "3")
        self.assertIn("0 of 6", self.drawn())

    def test_the_clock_goes_back(self):
        self.goal("one", "two")
        self.click("one", "check")
        self.go(5)
        self.go(-5)                                   # it had been wrong
        self.assertLessEqual(len(self.on_today()), 1)
        self.go(1)
        self.assertEqual(self.names(), ["two"])

    def test_the_computer_off_for_a_month(self):
        self.goal(self.step("run", repeat="weekdays", times="4"), "rest")
        self.stop(self.app)
        self.now += timedelta(days=30)
        self.app = self.start()
        self.assertEqual(self.on_today(), [("run", "2026-12-14")])
        self.app.set_view("today")
        done = []
        while self.on_today():                        # owed from back then: they can all be caught up now
            done += self.on_today()
            self.click(done[-1][0], "check")
        self.assertEqual(done, [("run", f"2026-12-{d}") for d in (14, 15, 16, 17)] + [("rest", "2026-12-18")])

    def test_midnight_with_a_form_open(self):
        self.goal("one", "two")
        self.click("one", "check")
        self.click("two")
        self.go(1)                                    # two arrives behind the form
        self.assertEqual(self.names(), ["two"])
        self.fill(title="number two")
        self.assertEqual(self.on_today(), [("number two", "2026-12-15")])

    def test_a_goal_you_cannot_miss(self):
        """A hundred steps: opened on the one whose turn it is, on screen, and quick."""
        self.now = real.date(2026, 9, 1)
        g = self.app.store.add_goal("Big")
        with self.app.store.editing():
            for n in range(100):
                self.app.store.add_step(g.id, f"step {n}")
        self.go(100)
        for _ in range(60):
            t = next(t for t in self.app.store.tasks if not t.done)
            self.app.store.toggle(t.id)
        self.app.set_view("goals")
        t0 = time.perf_counter()
        self.click("Big")
        self.assertLess(time.perf_counter() - t0, 2)
        self.assertEqual(self.app.current().item.title, "step 60")
        row = self.row("step 60")
        self.assertTrue(self.app.target <= row.y0 and row.y1 <= self.app.target + self.app.cv.winfo_height())

    def test_several_goals_at_once(self):
        for n in range(4):
            self.goal("same name", "same name", title=f"Goal {n}")
        self.app.set_view("today")
        self.assertEqual(self.titles(), ["same name"] * 4)
        self.click("same name", "check")
        self.assertEqual(len(self.on_today()), 3)     # only its own goal moved on
        self.go(1)
        self.assertEqual(sorted(d for _, d in self.on_today()), ["2026-12-14"] * 3 + ["2026-12-15"])

    def test_undo_five_and_no_further(self):
        self.goal(*"abcdefg")
        self.key(*["C-z"] * 9)
        self.assertEqual(self.titles(), ["a", "b"])
        self.key(*["C-y"] * 9)
        self.assertEqual(self.titles(), list("abcdefg"))

    def test_a_full_disk_changes_nothing(self):
        self.goal("one", "two")
        before = self.app.store._state()
        self.app.store.log.connect().execute("PRAGMA max_page_count = 1")  # (no more than it has now)
        with self.assertRaises(self.desk.StorageError):
            for n in range(500):
                self.app.store.add_step(self.app.store.goals[0].id, "x" * 5000)
                before = self.app.store._state()
        self.assertEqual(self.app.store._state(), before)
        self.app.render()

    def test_small_window_themes_and_sheets(self):
        self.goal("Basics", self.step("run a long way", repeat="days", days=[0, 1, 2, 3, 5], times="30", deadline="+90"))
        self.menu("Basics", "Break down…")
        self.fill(title="one")
        for size in ((380, 540), (900, 700)):
            self.size = size
            for theme in ("light", "black", "dark"):
                self.app.store.settings["theme"] = theme
                self.app.apply_theme()
                self.key("Escape")
                self.assertIn("0 of 2", self.drawn("Learn Rust"))
                self.key("Return", "a")
                form = self.app.modal
                self.assertLessEqual(form.size[1], size[1])
                form.scroll(9999)                     # Save can be reached
                self.assertEqual(form.top, form.over)
                self.key("Escape")
                self.key("F1", "Escape")

    def test_anything_in_any_order(self):
        """Random keys, clicks, menus, forms and days. Whatever happens, what's drawn is what's saved, one step of each
        goal is on Today at most, and nothing breaks."""
        seed = int(os.environ.get("LOCKIN_E2E_SEED", random.randrange(10 ** 6)))
        rnd, app = random.Random(seed), self.app
        keys = ["a", "a", "a", "a", "b", "b", "b", "e", "d", "space", "space", "x", "Return", "Escape", "Up", "Down", "Left", "Right", "S-Up",
                "S-Down", "K", "J", "j", "k", "C-z", "C-z", "C-y", "Home", "End", "Next", "1", "3", "3", "3", "4", "h", "u", "Tab", "p",
                "BackSpace", "F1", "s", "g", "G"]
        did = []
        self.goal("one", "two", "three")
        for n in range(200):
            if app.modal and not hasattr(app.modal, "on_save"):
                did.append(rnd.choice(["Return", "Escape"]))  # a question or another form: answer it
                self.key(did[-1])
                if app.modal:
                    self.key("Escape")
            elif not app.modal and app.view != "goals" and rnd.random() < .4:
                did.append("3")
                self.key("3")
            elif app.modal and hasattr(app.modal, "on_save") and rnd.random() < .8:
                kw = {"title": f"s{n}"}
                if hasattr(app.modal, "repeat") and rnd.random() < .3:
                    kw.update(repeat=rnd.choice(["daily", "days"]), times=str(rnd.randint(1, 3)), days=[rnd.randrange(7)])
                if rnd.random() < .15:
                    kw[rnd.choice(["start", "start", "deadline"])] = f"+{rnd.randrange(20)}"
                did.append(("fill", kw))
                self.fill(**kw)
                if app.modal:  # refused (a deadline in the way, say): give up on it
                    self.assertTrue(self.error())
                    self.key("Escape")
            elif rnd.random() < .05:
                did.append("day")
                self.go(rnd.choice([1, 1, 3]))
            elif rnd.random() < .25 and not app.modal and self.titles():
                row = rnd.choice([r for r in app.rows if r.selectable])
                x, y = rnd.randrange(self.size[0]), rnd.randrange(row.y0, row.y1) - app.cv.canvasy(0)
                did.append(("click", x, y))
                e = type("E", (), dict(x=x, y=y, x_root=x, y_root=y))
                if rnd.random() < .3:
                    app.on_right_click(e)
                    if app.popover:
                        act = rnd.choice(app.popover.items)[1]
                        app.close_popover()
                        act()
                else:
                    app.on_click(e)
            else:
                k = rnd.choice(keys)
                did.append(k)
                self.key(k)
            with self.subTest(seed=seed, did=did[-12:]):
                v = app.store.goal_view()
                for g in v.goals:
                    self.assertLessEqual(sum(len(v.open.get(s.id, [])) for s in v.steps(g.id)), 1)
                self.assertFalse(app.store._goals_need_work(self.now))
                app.render()
                if app.view == "goals":
                    self.assertLessEqual({r.item.id for r in app.rows if r.selectable}, set(v.by_id))
        saved = self.desk.Store(self.dir / "lockin.db")
        self.assertEqual(saved._state(), app.store._state(), f"seed {seed}")
        self.assertGreater(self.sql("SELECT count(*) FROM goals")[0][0], 8)  # (many are deleted again)
        saved.log.close()

    def test_insights_by_goal(self):
        self.goal("one", "two", "three")
        self.click("one", "check")
        self.goal("run", title="Run 10K " + "far " * 40)
        self.app.store.add_routine("Gym")
        self.go(3)
        self.app.set_view("insights")
        chips = next(r for r in self.app.rows if r.kind == "filters")
        self.assertEqual(list(chips.hit["chips"]), ["all", "routines", "tasks", "goals", "menu"])
        self.app.on_click(self.spot(chips, "chip:goals"))
        facts = next(r for r in self.app.rows if r.kind == "facts").item
        self.assertEqual(facts[0][:2], ("Goals", "2 in progress · 2 behind"))
        self.assertEqual(next(f for f in facts if f[0] == "Learn Rust")[1:], ("1 of 3 · 2 days behind", self.app.p.high))
        self.app.on_click(self.spot(next(r for r in self.app.rows if r.kind == "filters"), "chip:menu"))
        labels = [label.strip() for label, *_ in self.app.popover.items]
        self.assertEqual(labels[:2], ["⟳  Gym", "◎  Learn Rust"])
        self.assertTrue(labels[2].endswith("…"))         # cut to fit the window
        self.app.popover.items[1][1]()
        self.app.close_popover()
        ins = self.app.insights_data()
        self.assertEqual((ins.day(self.app.ins_key, real.date(2026, 12, 14)).done, self.app.ins_key[:5]), (1, "goal:"))
        self.assertIn("1 of 3 steps", self.drawn())
        for size in ((380, 540), (900, 700)):
            self.size = size
            self.app.render()
            self.assertIn("1 of 3 steps", self.drawn())
            chips = next(r for r in self.app.rows if r.kind == "filters")
            self.assertEqual(len(chips.hit["chips"]), 5)  # all there, on two lines if need be
            for x0, y0, x1, y1 in chips.hit["chips"].values():
                self.assertTrue(0 < x0 < x1 < size[0] and chips.y0 <= y0 and y1 <= chips.y1)
        self.app.store.delete_goal(self.app.ins_key[5:])
        self.app.render()
        self.assertEqual(self.app.ins_key, "all")

    def test_insights_and_the_streak_count_steps(self):
        self.goal("one", "two")
        self.click("one", "check")
        self.app.set_view("insights")
        x = self.app.insights_data().day("all", self.now)
        self.assertEqual((x.done, x.due), (1, 1))
        self.assertEqual(self.app.store.streak(self.now), 1)
        self.go(5)
        self.assertEqual(self.app.insights_data().stuck, [])  # the goal says it's behind, not Needs a look


@unittest.skipUnless(shutil.which("tmux"), "needs tmux")
class BothAtOnce(Goals):
    """The terminal app and the Windows app on the same database (as with a shared folder, or WSL)."""

    def setUp(self):
        self.home = None
        super().setUp()
        self.home = terminal_driver.Home(self.TODAY)
        self.addCleanup(self.home.cleanup)
        self.home.data.parent.mkdir(parents=True)
        self.home.data.symlink_to(self.dir)
        self.goal("one", "two", "three")

    def terminal(self):
        with unittest.mock.patch.object(terminal_driver.subprocess, "Popen", self.real_popen):
            b = terminal_driver.Board(self.home, cols=100, rows=30)
        self.addCleanup(b.close)
        return b

    def patch(self, target, name, value, **kw):
        import subprocess
        if target is subprocess:                      # the terminal app has to be started
            self.real_popen = subprocess.Popen
            return
        super().patch(target, name, value, **kw)

    def both_go(self, days):
        self.home.set_day((self.now + timedelta(days=days)).isoformat())
        self.go(days)

    def test_each_sees_what_the_other_does(self):
        b = self.terminal()
        b.keys("3", "Enter", pause=0.4)
        self.click("one", "check")                    # ticked on Windows
        b.keys("Home", pause=0.6)
        self.assertIn("[✓]", next(ln for ln in b.lines()[5:] if "one" in ln))
        b.keys("End", "a", pause=0.3)                 # a step added in the terminal
        b.type("four")
        b.keys("Enter", pause=0.5)
        self.tick()
        self.assertEqual(self.titles(), ["one", "two", "three", "four"])
        self.assertEqual(b.errors(), "")

    def test_midnight_brings_the_step_once(self):
        self.click("one", "check")
        b = self.terminal()
        self.home.set_day("2026-12-15")
        self.now += timedelta(days=1)
        b.keys("j")                                   # both notice at the same moment
        self.tick()
        time.sleep(0.6)
        self.tick()
        self.assertEqual(self.on_today(), [("two", "2026-12-15")])

    def test_both_tick_the_same_step(self):
        self.both_go(3)
        b = self.terminal()                           # "one" is picked on Today there
        self.app.set_view("today")
        self.click("one", "check")
        b.keys("Down", pause=0.6)
        self.assertEqual(self.names(), ["two"])
        b.keys("Home", "Space", pause=0.6)            # and it catches up from the terminal
        self.tick()
        self.assertEqual(self.titles("task"), ["three"])

    def test_the_goal_is_deleted_while_a_form_is_open(self):
        b = self.terminal()
        b.keys("3", "Enter", "a", pause=0.4)
        b.type("late step")
        self.app.store.delete_goal(self.app.goal_in)
        b.keys("Enter", pause=0.6)
        self.assertIn("deleted meanwhile", b.screen())
        b.keys("Escape", pause=0.4)
        self.assertIn("No goals yet", b.screen())
        self.assertEqual(b.errors(), "")
        self.assertFalse(b.exited())

    def test_the_same_the_other_way_round(self):
        self.key("a")
        b = self.terminal()
        b.keys("3", "d", "y", pause=0.5)
        self.fill(title="late step")
        self.assertIn("deleted meanwhile", self.error())
        self.key("Escape")
        self.tick()
        self.assertEqual(self.app.rows[0].text, "No goals yet")

    def test_the_database_is_sound_afterwards(self):
        b = self.terminal()
        b.keys("3", "Enter", pause=0.3)
        for n in range(6):                            # both editing the same goal in turns, quickly
            b.keys("a", pause=0.1)
            b.type(f"t{n}")
            b.keys("Enter", pause=0.05)
            self.app.store.add_step(self.app.store.goals[0].id, f"w{n}")
        time.sleep(0.8)
        self.app.store.reload_if_changed()
        self.app.render()
        self.assertEqual(sorted(self.titles()), sorted(["one", "two", "three"] + [f"{a}{n}" for a in "tw" for n in range(6)]))
        db = sqlite3.connect(self.dir / "lockin.db")
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        self.assertEqual(db.execute("SELECT count(*), count(DISTINCT position) FROM goals WHERE parent_id IS NOT NULL").fetchone(), (15, 15))
        db.close()


del Goals  # (only a base)
