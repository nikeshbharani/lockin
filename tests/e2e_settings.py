"""End to end: the terminal app's Settings, saving and loading a copy. Run: python3 -m unittest tests.e2e_settings"""
import time
import json
import re
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

from tests.terminal_driver import GEAR, LAUNCH, E2E, Home, day_after

# a systemctl that remembers whether the timer is on
SYSTEMCTL = """#!/bin/sh
echo "$@" >> "$HOME/systemctl.log"
[ -e "$HOME/broken" ] && case "$*" in *enable*) echo "no bus" >&2; exit 1;; esac
case "$*" in
  *"enable --now"*) touch "$HOME/timer-on";;
  *"disable --now"*) rm -f "$HOME/timer-on";;
  *is-active*) [ -e "$HOME/timer-on" ]; exit $?;;
esac
exit 0
"""


class SettingsE2E(E2E):
    def setUp(self):
        super().setUp()
        self.home.lockin("add", "Task one")
        self.home.lockin("routine", "Gym", "--daily")

    def settings(self, home=None):
        return {k: json.loads(v) for k, v in (home or self.home).sql("SELECT key, value FROM settings")}

    def on(self, b, label: str) -> str:
        """The option that's highlighted on a row (drawn in reverse)."""
        for ln in b.tmux("capture-pane", "-p", "-e", "-t", b.session).splitlines():
            plain, reverse, lit = "", False, ""
            for code, ch in re.findall(r"\x1b\[([\d;]*)m|([^\x0e\x0f\x1b])", ln):
                if ch:
                    plain, lit = plain + ch, lit + (ch if reverse else "")
                    continue
                parts = re.sub(r"[34]8;5;\d+", "", code).split(";")
                reverse = (reverse or "7" in parts) and not ("0" in parts or parts == [""] and not code or "27" in parts)
            if plain.strip().startswith(label):
                return lit.strip()
        raise AssertionError(f"no {label!r} on screen:\n{b.screen()}")

    def other_home(self, *tasks) -> Home:
        h = Home(self.TODAY)
        self.addCleanup(h.cleanup)
        for t in tasks:
            h.lockin("add", t)
        return h


class Page(SettingsE2E):
    def test_opens_from_every_screen_and_goes_back_there(self):
        b = self.open()
        for tab, shows in (("1", "Task one"), ("2", "Gym"), ("3", "No goals yet"), ("4", "The past year")):
            for close in (",", "Escape"):
                b.keys(tab, ",", pause=0.2)
                self.assertIn("Save a copy", b.screen())
                self.assertIn("Colours", b.selected())
                b.keys(close, pause=0.25)
                self.assertNotIn("Save a copy", b.screen())
                self.assertIn(shows, b.screen())
        b.keys("2", "h", ",", pause=0.2)                         # from History: still back to Routines
        self.assertIn("Save a copy", b.screen())
        b.keys("l", pause=0.2)
        self.assertIn("Upcoming · scheduled", b.screen())
        b.keys(",", "Escape", pause=0.25)
        self.assertIn("Gym", b.screen())
        b.keys(",", "Tab", pause=0.2)
        self.assertIn("No goals yet", b.screen())
        b.keys(",", "?", pause=0.2)
        self.assertRegex(b.screen(), r",\s+Settings")
        b.keys("Escape", "q", pause=0.4)
        self.assertIn("EXITED 0", b.screen())

    def test_moving_and_choosing_with_the_keys(self):
        b = self.open()
        b.keys(",", "Up", pause=0.2)
        self.assertIn("Report a problem", b.selected())               # round
        b.keys("Down", "j", "j", pause=0.2)
        self.assertIn("Typed dates", b.selected())
        self.assertEqual(self.on(b, "Typed dates"), "Auto")
        b.keys("Right", "Right", pause=0.2)
        self.assertEqual(self.settings()["date_order"], "mdy")
        self.assertEqual(self.on(b, "Typed dates"), "Month first")
        self.assertIn("typed 12/25", b.screen())
        b.keys("Left", pause=0.2)
        self.assertIn("typed 25/12", b.screen())
        b.keys("Left", pause=0.2)
        self.assertNotIn("date_order", self.settings())
        b.keys("Left", pause=0.2)
        self.assertEqual(self.settings()["date_order"], "ymd")
        b.keys("Enter", "Space", "Space", pause=0.2)
        self.assertEqual(self.settings()["date_order"], "mdy")
        b.keys(",", "a", pause=0.2)
        b.type("Party")
        b.keys("Down", "Down", pause=0.1)
        self.assertIn("12/25", b.screen())                       # the form reads dates that way now
        b.type("12/25")
        b.keys("Enter", pause=0.3)
        self.assertEqual(self.home.sql("SELECT date FROM tasks WHERE title = 'Party'"), [("2026-12-25",)])
        b.keys(",", "G", "Right", "Left", "x", "a", "d", "5", pause=0.1)   # nothing to change, or not keys here
        self.assertIn("Report a problem", b.selected())
        self.assertHealthy(b)

    def test_colours_and_theme(self):
        b = self.open()

        def raw():
            return b.tmux("capture-pane", "-p", "-e", "-t", b.session)
        b.keys(",", pause=0.3)                                   # the terminal's colours, by default
        self.assertEqual((self.on(b, "Colours"), self.on(b, "Theme")), ("Terminal", "Auto"))
        self.assertIn("\x1b[100m", raw())                        # the selected row: the terminal's bright black
        self.assertIn("38;5;141mLockIN", raw())                  # the name stays LockIN's purple
        b.keys("Right", pause=0.3)                               # LockIN's own
        self.assertEqual(self.settings()["colours"], "lockin")
        self.assertIn("48;5;237", raw())
        self.assertNotIn("\x1b[100m", raw())
        b.keys("Down", "Right", "Right", pause=0.3)              # Theme: Auto, Dark, then Light
        self.assertEqual(self.on(b, "Theme"), "Light")
        self.assertEqual(self.settings()["terminal_theme"], "light")
        self.assertIn("48;5;252", raw())
        self.assertNotIn("48;5;237", raw())
        for keys in ("1", "2", "3", "4", "h", "l", ("1", "a"), ("Escape", "?")):
            b.keys(*keys if isinstance(keys, tuple) else keys, pause=0.2)
            self.assertNotRegex(raw(), "48;5;23[57]", keys)
        b.keys("Escape", "q", pause=0.3)
        b = self.open()                                          # and next time
        self.assertIn("48;5;252", raw())
        b.keys(",", "Down", "Left", pause=0.3)
        self.assertEqual(self.settings()["terminal_theme"], "dark")
        self.assertIn("48;5;237", raw())
        b.keys("Left", pause=0.3)                                # Auto: the terminal (tmux here) says dark
        self.assertNotIn("terminal_theme", self.settings())
        self.assertIn("48;5;237", raw())
        b.keys("Up", "Left", pause=0.3)                          # back to the terminal's colours
        self.assertNotIn("colours", self.settings())
        self.assertIn("\x1b[100m", raw())
        self.assertHealthy(b)

    def test_mouse_off_and_on(self):
        b = self.open()

        def grabbed():
            return b.tmux("display", "-p", "-t", b.session, "#{mouse_any_flag}").strip()
        b.keys(",", pause=0.2)
        self.assertEqual(self.on(b, "Mouse"), "On")
        b.mouse(b.find("Mouse  ")[0], 23)
        self.assertEqual((self.on(b, "Mouse"), grabbed(), self.settings()["mouse"]), ("Off", "0", False))
        self.assertIn("The mouse is off", self.home.lockin("mouse").stdout)
        b.keys("Right", pause=0.3)
        self.assertEqual((self.on(b, "Mouse"), grabbed(), self.settings().get("mouse")), ("On", "1", None))
        b.click(GEAR)
        self.assertNotIn("Save a copy", b.screen())
        self.assertHealthy(b)

    @unittest.skipUnless(Path("/run/systemd/system").is_dir(), "needs a system that runs systemd")
    def test_reminders(self):
        ctl = self.home.bin / "systemctl"
        ctl.write_text(SYSTEMCTL)
        self.home.lockin("add", "Call", "-t", "23:59", "-r")
        b = self.open()
        self.assertIn("Reminders are off · turn them on in Settings (,)", b.screen())
        b.click("Reminders are off", 5)                          # the notice takes you there
        self.assertEqual(self.on(b, "Reminders"), "Off")
        b.keys("j", "j", "j", "Left", pause=0.4)
        self.assertEqual(self.on(b, "Reminders"), "On")
        self.assertIn("Reminders are on", b.lines()[-1])
        self.assertNotIn("Reminders are off", b.screen())
        self.assertTrue((self.home.dir / ".config/systemd/user/lockin-notify.timer").exists())
        b.keys("Left", pause=0.4)
        self.assertEqual(self.on(b, "Reminders"), "Off")
        self.assertFalse((self.home.dir / ".config/systemd/user/lockin-notify.timer").exists())
        self.assertEqual(self.home.sql("SELECT action FROM events WHERE entity_id = 'reminders' ORDER BY id"),
                         [("reminders_on",), ("reminders_off",)])
        (self.home.dir / "broken").touch()
        b.keys("Left", pause=0.4)
        self.assertIn("the timer couldn't start (no bus)", b.lines()[-1])
        self.assertEqual(self.on(b, "Reminders"), "Off")
        self.assertHealthy(b)

    def test_reminders_without_systemd(self):
        b = self.open()                                          # (its systemctl says no)
        b.keys(",", "j", "j", "j", pause=0.2)
        self.assertEqual(self.on(b, "Reminders"), "")
        self.assertIn("need systemd", b.screen())
        b.keys("Right", pause=0.3)
        self.assertIn("need systemd", b.lines()[-1])
        self.assertHealthy(b)

    def test_every_size_and_plain_terminals(self):
        b = self.open()
        b.keys(",", pause=0.2)
        for cols, rows in ((90, 24), (60, 16), (40, 12), (26, 9), (14, 7), (8, 4), (3, 2), (200, 50)):
            b.resize(cols, rows)
            b.keys("g", pause=0.08)
            for i in range(6):
                if rows >= 9 and cols >= 26:
                    self.assertTrue(b.selected(), (cols, rows, i))
                b.keys("Down", pause=0.03)
        self.assertHealthy(b)
        for term in ("vt100", "xterm", "linux"):
            b = self.open(term=term)
            b.keys(",", "Right", "G", "k", "Enter", pause=0.2)
            self.assertIn("Load a copy", b.screen())
            self.assertHealthy(b)

    def test_midnight_and_undo(self):
        self.home.lockin("add", "Two")
        b = self.open()
        b.select("Task one")
        b.keys("Space", ",", "u", pause=0.3)                     # undo shows what it did
        self.assertIn("Undid tick", b.screen())
        self.assertIn("Task one", b.screen())
        self.assertNotIn("Save a copy", b.screen())
        b.keys(",", pause=0.2)
        self.home.set_day(day_after(self.TODAY))
        b.keys("j", "j", "Right", pause=0.3)
        self.assertEqual(self.settings()["date_order"], "dmy")
        self.assertIn("Tuesday 22 December", b.screen())
        self.assertHealthy(b)


class Copies(SettingsE2E):
    def test_save_then_load_on_another_computer(self):
        self.home.lockin("add", "Task two", "-p", "high")
        self.home.lockin("done", self.home.number("Task one"))
        b = self.open()
        b.keys(",", "G", "k", "k", "Enter", pause=0.25)
        self.assertIn("~/lockin-2026-12-21.db", b.screen())
        b.keys("Enter", pause=0.4)
        self.assertIn("Saved to ~/lockin-2026-12-21.db", b.screen())
        saved = self.home.dir / "lockin-2026-12-21.db"
        there = self.other_home("Old thing")
        (there.dir / "Downloads").mkdir()
        (there.dir / "Downloads" / saved.name).write_bytes(saved.read_bytes())
        c = self.open(there)
        c.keys("Space", ",", "G", "k", "Enter", pause=0.25)
        self.assertIn("~/Downloads/lockin-2026-12-21.db", c.screen())   # found by itself
        c.keys("Enter", pause=0.4)
        s = c.screen()
        self.assertRegex(s, r"Here now +1 task · 0 routines")
        self.assertRegex(s, r"The copy +3 tasks · 1 routine")
        self.assertIn("21 Dec 2026", s)
        c.keys("Escape", pause=0.3)                              # not yet
        self.assertIn("Nothing was changed", c.screen())
        self.assertEqual(there.board(), [("Old thing", 1)])
        c.keys("Enter", "Enter", "Enter", pause=0.4)
        self.assertIn("Loaded 3 tasks · 1 routine", c.screen())
        self.assertEqual(there.board(), self.home.board())
        c.keys("u", pause=0.3)                                   # what was undone would be from the old board
        self.assertIn("Nothing to undo", c.screen())
        c.keys("1", pause=0.2)
        self.assertIn("Task two", c.selected())
        c.keys("Space", "2", pause=0.2)
        self.assertIn("Gym", c.screen())
        self.assertIn(("Task two", 1), there.board())
        kept = list(there.data.glob("lockin.before-load-*.db"))
        self.assertEqual(len(kept), 1)
        c.keys(",", "G", "k", "Enter", "C-u", pause=0.2)              # and back
        c.type(str(kept[0]))
        c.keys("Enter", "Enter", pause=0.4)
        self.assertEqual(there.board(), [("Old thing", 1)])
        self.assertHealthy(b)
        self.assertHealthy(c)

    def test_names_and_mistakes(self):
        b = self.open()
        b.keys(",", "G", "k", "k", "Enter", pause=0.2)

        def attempt(path):
            b.keys("C-u", pause=0.05)
            b.type(path)
            b.keys("Enter", pause=0.3)
            return b.screen()
        self.assertIn("Type where the file is", attempt(""))
        self.assertIn("no folder ~/nowhere", attempt("~/nowhere/a.db"))
        (self.home.dir / "notes.txt").write_text("precious")
        self.assertIn("some other file", attempt("~/notes.txt"))
        self.assertIn("its own files", attempt(str(self.home.data / "lockin.db")))
        (self.home.dir / "My files").mkdir()
        self.assertIn("Saved to ~/My files/a copy.db", attempt("'~/My files/a copy'"))
        self.home.lockin("add", "Later")
        b.keys("Enter", pause=0.2)
        self.assertIn("save again to replace it", attempt("~/My files/a copy.db"))
        b.keys("Enter", pause=0.4)
        self.assertIn("Saved to", b.lines()[-1])
        db = sqlite3.connect(self.home.dir / "My files" / "a copy.db")
        self.assertEqual(db.execute("SELECT count(*) FROM tasks WHERE title = 'Later'").fetchone(), (1,))
        db.close()
        b.keys("Down", "Enter", pause=0.2)
        self.assertIn("There's no file nope.db", attempt("~/nope.db"))
        self.assertIn("isn't a LockIN copy", attempt("~/notes.txt"))
        self.assertIn("is a folder", attempt("~"))
        self.assertIn("using now", attempt(str(self.home.data / "lockin.db")))
        b.keys("Escape", pause=0.2)
        self.assertEqual((self.home.dir / "notes.txt").read_text(), "precious")
        self.assertHealthy(b)

    def test_loading_brings_its_settings_and_other_boards_follow(self):
        there = self.other_home("From there")
        db = sqlite3.connect(there.data / "lockin.db")
        with db:
            db.executemany("INSERT INTO settings VALUES(?, ?)", [("terminal_theme", '"light"'), ("mouse", "false")])
        db.close()
        there.lockin("save", str(self.home.dir / "it.db"))
        b, second = self.open(), self.open()
        second.keys("3", "a", pause=0.2)
        second.type("A goal")
        second.keys("Enter", pause=0.3)
        b.keys(",", "G", "k", "Enter", "C-u", pause=0.2)
        b.type("~/it.db")
        b.keys("Enter", "Enter", pause=0.4)
        self.assertEqual((self.on(b, "Theme"), self.on(b, "Mouse")), ("Light", "Off"))
        self.assertEqual(b.tmux("display", "-p", "-t", b.session, "#{mouse_any_flag}").strip(), "0")
        second.keys("j", "1", pause=0.3)                         # the goal it was in is gone
        self.assertIn("From there", second.screen())
        second.keys("Space", pause=0.3)
        self.assertEqual(self.home.board(), [("From there", 1)])
        self.assertHealthy(b)
        self.assertHealthy(second)

    def test_in_a_small_window(self):
        b = self.open(cols=40, rows=12)
        b.keys(",", "G", "k", "k", "Enter", "Enter", pause=0.3)
        self.assertTrue((self.home.dir / "lockin-2026-12-21.db").exists())
        b.keys("Down", "Enter", "Enter", pause=0.3)
        self.assertIn("Replace everything", b.screen())
        self.assertIn("The copy", b.screen())
        b.resize(20, 6)
        b.resize(60, 20)
        b.keys("x", "Down", "Tab", "Right", pause=0.05)          # not answers
        self.assertIn("Replace everything", b.screen())
        b.keys("Enter", pause=0.4)
        self.assertIn("Loaded", b.screen())
        self.assertHealthy(b)

    def test_the_commands(self):
        r = subprocess.run([sys.executable, str(LAUNCH), "save"], env=self.home.env(), cwd=self.home.dir, capture_output=True, text=True)
        self.assertEqual(r.stdout, "Saved to ~/lockin-2026-12-21.db\n", r.stderr)
        r = self.home.lockin("save", str(self.home.dir / "lockin-2026-12-21.db"))
        self.assertEqual((r.returncode, "is there already" in r.stderr), (1, True))
        there = self.other_home("Old thing")
        path = str(self.home.dir / "lockin-2026-12-21.db")
        r = there.lockin("load", path)
        self.assertEqual(r.returncode, 1)
        self.assertRegex(r.stdout, r"Here now:  1 task · 0 routines, last used 21 Dec 2026, .*\nThe copy:  2 tasks · 1 routine, last used")
        self.assertIn("Add -y", r.stderr)
        self.assertEqual(there.board(), [("Old thing", 0)])
        r = there.lockin("load", "-y", path)
        self.assertIn("Loaded 2 tasks · 1 routine\nWhat was here is kept in ~/.local/share/lockin/lockin.before-load-", r.stdout)
        self.assertEqual(there.board(), self.home.board())
        r = there.lockin("load", "nope.db")
        self.assertEqual((r.returncode, r.stderr), (1, "There's no file nope.db there\n"))
        b = self.open(there, command=f"{sys.executable} {LAUNCH} ls; {sys.executable} {LAUNCH} load {path}")
        for answer, says in (("n", "Nothing was changed"),):
            b.wait_for("(y/n)")
            b.keys(answer, "Enter", pause=0.5)
            self.assertIn(says, b.errors() + b.screen())


class TheMouse(SettingsE2E):
    def test_everything_by_clicking(self):
        b = self.open()
        b.click(GEAR)
        self.assertIn("Save a copy", b.screen())
        b.click("Month first", 2)
        self.assertEqual((self.on(b, "Typed dates"), self.settings()["date_order"]), ("Month first", "mdy"))
        b.click("Month first", 2)                                # the one that's on: nothing changes
        self.assertEqual(self.on(b, "Typed dates"), "Month first")
        b.click("Theme")                                         # the label only picks the row
        self.assertIn("Theme", b.selected())
        self.assertEqual(self.on(b, "Theme"), "Auto")
        b.click(" Light", 2)
        self.assertEqual(self.on(b, "Theme"), "Light")
        b.click(" Dark", 2)
        b.mouse(8, 30, 5)
        self.assertIn("Typed dates", b.selected())
        b.mouse(8, 30, 5, times=9)
        self.assertIn("Report a problem", b.selected())
        b.mouse(8, 30, 4, times=9)
        self.assertIn("Colours", b.selected())
        b.click("Save a copy")
        b.click(" Save ·", 2)
        self.assertIn("Saved to", b.screen())
        b.click("Load a copy")
        b.click(" Cancel ", 2)
        self.assertNotIn("Next ·", b.screen())
        b.click("Load a copy")
        b.click(" Next ·", 2)
        self.assertIn("Replace everything", b.screen())
        b.mouse(1, 1)                                            # outside: no
        self.assertIn("Nothing was changed", b.screen())
        b.click("Load a copy")
        b.click(" Next ·", 2)
        b.click(" Load ·", 2)
        self.assertIn("Loaded 2 tasks", b.screen())
        b.click("Loaded")
        b.click(",/Esc back", 3)
        self.assertNotIn("Save a copy", b.screen())
        b.click(GEAR, 1)                                          # beside it will do
        b.click(" Routines", 2)
        self.assertIn("Gym", b.screen())
        self.assertHealthy(b)

    def test_the_gear_without_a_font_for_it(self):
        (self.home.bin / "fc-list").write_text("#!/bin/sh\n")
        b = self.open()
        self.assertTrue(b.lines()[0].rstrip().endswith("streak  Settings"), b.lines()[0])
        b.click("Settings", 7)
        self.assertIn("Save a copy", b.screen())
        b.resize(50, 20)                                         # no room for the word
        b.click("⚙")
        self.assertNotIn("Save a copy", b.screen())
        self.assertHealthy(b)

    def test_a_double_click_on_the_gear_opens_it_once(self):
        b = self.open()
        b.click(GEAR, times=2)
        self.assertIn("Save a copy", b.screen())
        time.sleep(0.5)
        b.click("Save a copy", times=2)                          # its form stays open too
        self.assertIn(" Save · Cancel ", b.screen())

    def test_narrow_only_the_choice_that_is_on(self):
        self.home.set_setting("terminal_theme", "dark")          # (so "‹ Auto ›" is only Typed dates)
        b = self.open(cols=40, rows=16)
        b.click(GEAR)
        self.assertNotIn("Year first", b.screen())
        b.click("‹ Auto ›", 3)                                   # a click goes to the next, on ‹ to the one before
        self.assertIn("‹ Day first ›", b.screen())
        b.click("‹ Day first ›")
        self.assertIn("‹ Auto ›", b.screen())
        b.click("‹ Auto ›", 3)
        self.assertIn("Day first", b.screen())
        self.assertEqual(self.settings()["date_order"], "dmy")
        self.assertHealthy(b)


if __name__ == "__main__":
    unittest.main()
