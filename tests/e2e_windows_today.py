"""End to end: long overdue tasks on Today in the Windows app. Run: python3 -m unittest tests.e2e_windows_today"""
from tests.windows_driver import WindowsE2E


class LongOverdue(WindowsE2E):
    def setUp(self):
        super().setUp()
        for t in ("Old one", "Old two", "Old three"):
            self.app.store.add_task(t, priority=1, date=self.now.isoformat(), created="2026-12-14T09:00:00")
        self.go(7)
        for t in ("Fresh one", "Fresh two"):
            self.app.store.add_task(t, priority=3, date=self.now.isoformat())
        self.app.render()

    def dates(self):
        return dict(self.sql("SELECT title, date FROM tasks WHERE deleted_at IS NULL"))

    def head(self) -> str:
        cv = self.app.head
        return " ".join(cv.itemcget(i, "text") for i in cv.find_all() if cv.type(i) == "text")

    def test_fold_with_the_mouse(self):
        self.assertEqual(self.titles(), ["Fresh one", "Fresh two", "Long overdue"])
        self.assertIn("2 to go", self.head())
        self.click("Long overdue")
        self.assertEqual(self.titles()[2:], ["Long overdue", "Old one", "Old two", "Old three"])
        self.assertIn("7 days late", self.drawn("Old one"))
        self.click("Long overdue")
        self.assertEqual(len(self.titles()), 3)

    def test_the_button_moves_them_all_and_undo(self):
        self.assertIn("Move all to today", self.drawn("Long overdue"))
        self.click("Long overdue", "move")
        self.assertEqual(set(self.dates().values()), {"2026-12-21"})
        self.assertNotIn("Long overdue", self.titles())
        self.assertIn("5 to go", self.head())
        self.key("C-z")
        self.assertEqual(self.dates()["Old one"], "2026-12-14")
        self.key("C-y")
        self.assertEqual(self.dates()["Old one"], "2026-12-21")

    def test_with_the_keyboard(self):
        self.key("Down", "Down", "Down")
        self.assertEqual(self.picked(), "Long overdue")
        self.key("d", "p", "BackSpace")                          # nothing to do on the line
        self.assertIsNone(self.app.modal)
        self.key("space", "Down")
        self.assertEqual(self.picked(), "Old one")
        self.key("m")
        self.assertEqual(self.dates()["Old one"], "2026-12-21")
        self.assertIn("Long overdue  ·  2", self.drawn("Long overdue"))
        self.key("Home", "m")
        self.assertIn("isn't overdue", self.app.msg)
        self.app.sel["today"] = self.titles().index("Long overdue")
        self.key("m")
        self.assertEqual(set(self.dates().values()), {"2026-12-21"})

    def test_right_click(self):
        self.assertEqual(self.menu("Long overdue", "Show"), ["Show", "Move all to today"])
        self.assertIn("Move to today", self.menu("Old two", "Move to today"))
        self.assertEqual(self.dates()["Old two"], "2026-12-21")
        self.assertNotIn("Move to today", self.menu("Fresh one"))

    def test_todays_done(self):
        self.click("Fresh one", "check")
        self.assertIn("1 to go", self.app.msg)
        self.click("Fresh two", "check")
        self.assertIn("Today's are done · 3 long overdue", self.app.msg)
        self.assertIn("All done", self.head())

    def test_recently_overdue_ones_are_among_todays(self):
        self.go(6)
        self.assertEqual(self.titles(), ["Fresh one", "Fresh two", "Long overdue"])
        self.assertIn("Overdue", self.drawn("Fresh one"))
        self.assertIn("2 to go", self.head())
        self.menu("Fresh one", "Move to today")
        self.assertEqual(self.dates()["Fresh one"], "2026-12-27")
        self.go(1)
        self.assertEqual(self.titles(), ["Fresh one", "Long overdue"])
        self.click("Long overdue", "move")
        self.assertNotIn("Long overdue", self.titles())          # none left: no line
        self.assertNotIn("Long overdue", self.drawn())

    def test_only_long_overdue(self):
        self.go(7)
        self.assertEqual(self.titles(), ["Long overdue"])
        self.assertIn("Nothing planned", self.head())
        self.assertNotIn("All done", self.drawn())

    def test_narrow_and_the_widget(self):
        self.size = (380, 540)
        self.app.render()
        self.click("Long overdue", "move")
        self.key("C-z")
        self.app.show_widget()
        self.app.widget.render()
        cv = self.app.widget.cv
        text = " ".join(cv.itemcget(i, "text") for i in cv.find_all() if cv.type(i) == "text")
        self.assertIn("3 long overdue", text)
        self.assertIn("0/2 done", text)
        self.assertNotIn("Old one", text)


class UsualDay(WindowsE2E):
    def test_in_insights_under_all_only(self):
        for i in range(8):
            for t in "abc":
                self.app.store.add_task(f"{t}{i}", date=self.now.isoformat())
            self.app.render()
            self.click(f"a{i}", "check")
            self.click(f"b{i}", "check")
            self.app.store.delete_task(next(t.id for t in self.app.store.tasks if t.title == f"c{i}"))
            if i == 6:
                self.app.set_view("insights")
                self.assertNotIn("Usual day", self.drawn())      # six full days
                self.app.set_view("today")
            self.go(1)
        self.assertNotIn("Usual day", self.drawn())
        self.app.set_view("insights")
        self.assertRegex(self.drawn(), "Usual day.*2 done")
        self.app.ins_filter("tasks")
        self.assertNotIn("Usual day", self.drawn())
