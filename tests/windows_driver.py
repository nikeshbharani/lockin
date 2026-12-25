"""What the end-to-end tests of the Windows app (e2e_windows_*.py) drive it with. Not a test itself.

The real app (windows/lockin_desktop.pyw) runs in the test, its window never shown, on a throwaway home folder: keys and
clicks go to the same code as yours would, and what it draws is read back. It runs on Linux too, wherever Python has Tk
and there's a display, so most of the app can be tested without Windows. Fonts, glyphs and the look can't.
"""
from __future__ import annotations

import datetime as real
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "shared"), str(ROOT / "windows")]

try:
    import tkinter as tk
    tk.Tk().destroy()
    MISSING = ""
except Exception as e:  # noqa: BLE001 - no Tk, or no display
    tk, MISSING = None, f"the Windows app's tests need Tk and a display ({e})"


def load_app():
    if "lockin_desktop" not in sys.modules:
        loader = importlib.machinery.SourceFileLoader("lockin_desktop", str(ROOT / "windows" / "lockin_desktop.pyw"))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader("lockin_desktop", loader))
        sys.modules["lockin_desktop"] = module
        loader.exec_module(module)
    return sys.modules["lockin_desktop"]


class WindowsE2E(unittest.TestCase):
    TODAY = "2026-12-14"  # a Monday
    WIDTH, HEIGHT = 480, 780

    @classmethod
    def setUpClass(cls):
        if MISSING:
            raise unittest.SkipTest(MISSING)
        cls.desk = load_app()

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="lockin-win-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.now = date.fromisoformat(self.TODAY)
        self.at = real.time(12, 0)
        self.size = (self.WIDTH, self.HEIGHT)
        self.popups: list[str] = []  # reminders shown
        test = self

        class Date(real.date):
            @classmethod
            def today(cls):
                return cls(test.now.year, test.now.month, test.now.day)

        class DateTime(real.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.combine(test.now, test.at, tz)

        fakes = {"date": Date, "datetime": DateTime}
        for name, module in list(sys.modules.items()):
            if name.startswith("lockin"):
                for k, fake in fakes.items():
                    if getattr(module, k, None) is getattr(real, k):
                        self.patch(module, k, fake)
        self.patch(subprocess, "Popen", mock.Mock(side_effect=AssertionError("the app started a program")))
        self.patch(self.desk, "Reminder", lambda app, t: self.popups.append(t.title) or mock.Mock())

        def side(key, i):  # hidden windows have no size of their own
            def get(w):
                v = str(w[key]) if not isinstance(w, tk.Tk) else ""
                return int(v) if v.isdigit() and int(v) > 10 else self.size[i]
            return get
        for cls in (tk.Tk, tk.Canvas):
            self.patch(cls, "winfo_width", side("width", 0), create=True)
            self.patch(cls, "winfo_height", side("height", 1), create=True)
        self.patch(tk.Wm, "deiconify", lambda w: None)  # (the app shows its window: never on your screen)
        self.patch(tk.Tk, "deiconify", lambda w: None, create=True)
        self.patch(tk.Toplevel, "deiconify", lambda w: None, create=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("LC_")}
        self.patch(os, "environ", {**env, "LOCKIN_HOME": str(self.dir), "LANG": "C.UTF-8"})  # (dates day first)
        self.app = self.start()

    def patch(self, target, name, value, **kw):
        p = mock.patch.object(target, name, value, **kw)
        p.start()
        self.addCleanup(p.stop)

    def start(self):
        app = self.desk.App()
        self.assertEqual(app.root.state(), "withdrawn")
        self.addCleanup(self.stop, app)

        def broke(kind, e, tb):
            raise e
        app.root.report_callback_exception = broke
        return app

    @staticmethod
    def stop(app):
        app.store.log.close()
        try:
            app.root.destroy()
        except tk.TclError:
            pass

    # ---------- time ----------
    def go(self, days: int) -> None:
        """Days pass with the app open: its timer notices, as it does every 20 seconds."""
        self.now += timedelta(days=days)
        self.tick()

    def tick(self) -> None:
        with mock.patch.object(self.app.root, "after"):
            self.app.tick()

    # ---------- hands ----------
    def key(self, *keys: str) -> None:
        """"a", "Return", "S-Up" (Shift), "C-z" (Ctrl)..."""
        for k in keys:
            state = 1 if k.startswith("S-") else 4 if k.startswith("C-") else 0
            ks = k[2:] if state else k
            ch = " " if ks == "space" else ks if len(ks) == 1 and state != 4 else ""
            self.app.on_key(types.SimpleNamespace(keysym=ks, char=ch, state=state))

    def row(self, title: str):
        rows = [r for r in self.app.rows if title in (getattr(r.item, "title", None), r.text)]
        self.assertTrue(rows, f"no row {title!r} in {self.titles()}")
        return rows[0]

    def titles(self, kind: str | None = None) -> list[str]:
        return [getattr(r.item, "title", "") for r in self.app.rows if r.selectable and kind in (None, r.kind)]

    def spot(self, row, zone: str):
        """A place in the row that's this zone."""
        for y in range(row.y0 + 3, row.y1, 6):
            for x in range(4, self.size[0], 6):
                if self.app.zone(row, x, y) == zone:
                    return types.SimpleNamespace(x=x, y=y - self.app.cv.canvasy(0), x_root=x, y_root=y)
        raise AssertionError(f"nowhere to click {zone!r}")

    def click(self, title: str, zone: str = "body") -> None:
        row = self.row(title)
        self.app.set_hover(self.app.rows.index(row), zone)  # (the mouse gets there first)
        self.app.on_click(self.spot(row, zone))

    def menu(self, title: str, choose: str | None = None, zone: str = "body") -> list[str]:
        """Right-click; picks an entry if told."""
        self.app.on_right_click(self.spot(self.row(title), zone))
        items = self.app.popover.items
        self.app.close_popover()
        if choose:
            next(act for label, act, _ in items if label == choose)()
        return [label for label, *_ in items]

    def fill(self, save=True, **fields):
        """Fill in the open form and save it. Text goes in text boxes; the rest are set as a click would."""
        form = self.app.modal
        self.assertIsNotNone(form, "no form is open")
        for k, v in fields.items():
            w = getattr(form, k)
            if hasattr(w, "var"):
                w.var.set(v)
            elif k == "days":
                w.days = set(v)
            else:
                w.value = v
                if k == "repeat":
                    form._repeat_changed(v)
        if save:
            self.key("Return")
        return form

    def error(self) -> str:
        return self.app.modal.err["text"]

    # ---------- eyes ----------
    def drawn(self, title: str | None = None) -> str:
        """The text drawn, in a row or in the whole list."""
        cv = self.app.cv
        tag = f"r{self.app.rows.index(self.row(title))}" if title else "all"
        return " ".join(cv.itemcget(i, "text") for i in cv.find_withtag(tag) if cv.type(i) == "text")

    def picked(self) -> str:
        return self.app.current().item.title if self.app.kb and self.app.current() else ""

    def sql(self, query: str, *args) -> list[tuple]:
        return [tuple(r) for r in self.app.store.log.connect().execute(query, args)]
