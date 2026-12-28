"""End to end: saving and loading a copy in the Windows app. Run: python3 -m unittest tests.e2e_windows_settings"""
from unittest import mock

from lockin_copy import save_copy
from lockin_core import Store
from tests.windows_driver import WindowsE2E


class Copies(WindowsE2E):
    def setUp(self):
        super().setUp()
        import lockin_sheets
        self.sheets = lockin_sheets
        self.app.store.add_task("Here", date=self.now.isoformat())
        self.app.render()

    def picker(self, which, path):
        p = mock.patch.object(self.sheets.filedialog, which, return_value=str(path))
        self.addCleanup(p.stop)
        return p.start()

    def texts(self, w=None) -> str:
        w = w or self.app.modal.body
        own = w["text"] if "text" in w.keys() else getattr(w, "text", "")
        return " ".join([str(own), *(self.texts(c) for c in w.winfo_children())])

    def press(self, text, w=None):
        w = w or self.app.modal.body
        if getattr(w, "text", None) == text:
            w.command()
            return True
        return any(self.press(text, c) for c in w.winfo_children())

    def made_elsewhere(self):
        s = Store(self.dir / "elsewhere" / "lockin.db")
        self.addCleanup(s.log.close)
        s.add_task("From Linux", date=self.now.isoformat())
        s.add_routine("Gym", repeat="daily")
        s.set_setting("theme", "light")
        return save_copy(s, self.dir / "from linux.db")

    def test_save(self):
        (self.dir / "usb").mkdir()
        ask = self.picker("asksaveasfilename", self.dir / "usb" / "mine.db")
        self.key("C-comma")
        self.assertTrue(self.press("Save a copy…"))
        self.assertEqual(ask.call_args.kwargs["initialfile"], "lockin-2026-12-14.db")
        self.assertTrue((self.dir / "usb" / "mine.db").exists())
        self.assertIsNone(self.app.modal)
        self.assertIn("Saved a copy: mine.db", self.app.msg)
        self.key("C-comma")
        self.press("Save a copy…")                               # Windows asked about replacing it
        self.assertIn("Saved a copy", self.app.msg)

    def test_load(self):
        self.key("space")                                        # something to undo, on the old board
        self.key("4")
        self.picker("askopenfilename", self.made_elsewhere())
        self.key("C-comma")
        self.assertTrue(self.press("Load a copy…"))
        self.assertRegex(self.texts(), r"Here now: 1 task · 0 routines, last used 14 Dec 2026, 12:00")
        self.assertRegex(self.texts(), r"The copy: 2 tasks · 1 routine, last used")
        self.key("Escape")
        self.assertEqual(self.sql("SELECT title FROM tasks"), [("Here",)])
        self.key("C-comma")
        self.press("Load a copy…")
        self.key("y")
        self.assertIn("Loaded 2 tasks · 1 routine. Before: lockin.before-load-", self.app.msg)
        self.assertEqual(self.app.view, "today")
        self.assertEqual(sorted(self.titles()), ["From Linux", "Gym"])
        self.assertEqual(self.app.theme_key(), "light")
        self.key("C-z")
        self.assertEqual(sorted(self.titles()), ["From Linux", "Gym"])   # the old board's undo is gone
        self.key("Home", "space")
        self.assertEqual(self.sql("SELECT count(*) FROM tasks WHERE done_at IS NOT NULL"), [(1,)])
        self.assertEqual(len(list(self.dir.glob("lockin.before-load-*.db"))), 1)

    def test_cancelled_and_unusable_files(self):
        for path, says in (("", ""), (self.dir / "none.db", "There's no file"), (__file__, "isn't a LockIN copy")):
            self.picker("askopenfilename", path)
            self.key("C-comma")
            self.press("Load a copy…")
            self.assertIn(says, self.texts())
            self.assertIn("Settings", self.texts())
            self.key("Escape")
        self.picker("asksaveasfilename", self.dir / "lockin.db")
        self.key("C-comma")
        self.press("Save a copy…")
        self.assertIn("its own files", self.texts())
        self.assertEqual(self.titles(), ["Here"])

    def test_the_settings_fit_in_their_card(self):
        self.key("C-comma")
        self.app.modal.body.update_idletasks()
        for row in self.app.modal.body.winfo_children():
            self.assertLessEqual(row.winfo_reqwidth(), self.sheets.px(self.app.modal.WIDTH) - 2 * self.sheets.px(24), self.texts(row))
