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


class Problems(Copies):
    """Settings' Report a problem, and what happens when something goes wrong."""
    def setUp(self):
        super().setUp()
        import lockin_report
        self.report = lockin_report
        self.links = []
        self.browser = True
        real = lockin_report.report
        self.patch(self.desk, "report", lambda d, extra: real(d, extra, opener=lambda u: self.links.append(u) or self.browser))
        self.asked = []
        self.answer = True
        self.patch(self.desk.messagebox, "askyesno", lambda *a, **k: self.asked.append(a) or self.answer)
        self.patch(self.desk.traceback, "print_exception", lambda *a, **k: None)

    def crash(self):
        try:
            raise KeyError("boom")
        except KeyError as e:
            self.app.callback_error(KeyError, e, e.__traceback__)

    def test_settings_says_which_lockin_and_reports_a_problem(self):
        self.key("C-comma")
        self.assertIn(self.report.version_text(), self.texts())
        self.assertIn("Nothing is sent until you send it.", self.texts())
        self.assertTrue(self.press("Report a problem…"))
        [url] = self.links
        self.assertIn("App%3A+from+source", url)
        self.assertNotIn("crash=", url)
        self.assertIn("Opened a GitHub issue: read it, then send it", self.app.msg)

    def test_a_crash_asks_once_and_reports(self):
        self.crash()
        self.assertEqual(len(self.asked), 1)
        self.assertIn("Report it now?", self.asked[0][1])
        [url] = self.links
        self.assertIn("crash=", url)
        self.assertIn("KeyError", url)
        self.assertIn("with the last crash in it", self.app.msg)
        self.crash()                                             # again: kept, not asked about again
        self.assertEqual(len(self.asked), 1)
        self.assertIn("KeyError", (self.app.store.path.parent / "crash.txt").read_text())

    def test_a_crash_not_reported_goes_into_the_next_report(self):
        self.answer = False
        self.crash()
        self.assertEqual(self.links, [])
        self.key("C-comma")
        self.press("Report a problem…")
        self.assertIn("crash=", self.links[0])

    def test_without_a_browser_the_link_is_copied(self):
        self.browser = False
        self.key("C-comma")
        self.press("Report a problem…")
        self.assertEqual(self.app.root.clipboard_get(), self.links[0])
        self.assertIn("the link is copied", self.app.msg)
