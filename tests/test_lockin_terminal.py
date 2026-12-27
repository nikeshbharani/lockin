"""Run from the repo's folder: python3 -m unittest tests.test_lockin_terminal

The `lockin` commands: what they print, refuse and send."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import lockin
import lockin_timer
from lockin_core import Store
from tests import close_databases


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        env = mock.patch.dict(os.environ, {"LOCKIN_HOME": self.tmp.name})
        env.start()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(close_databases)  # (cleanups run last first: this one before the folder goes)
        self.addCleanup(env.stop)

    def run_cmd(self, *args) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            lockin.main(list(args))
        return out.getvalue()

    def refused(self, *args) -> str:
        with self.assertRaises(SystemExit) as e:
            self.run_cmd(*args)
        self.assertIsInstance(e.exception.code, str)  # a message, not just a code
        return e.exception.code


class Reminders(Base):
    def notify(self, failing=()):
        """Run `lockin notify`; returns the notify-send commands. Titles in `failing` don't show."""
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, int(cmd[-2] in failing), "", "no notification service")
        with mock.patch.object(lockin_timer.subprocess, "run", run), \
                mock.patch.object(lockin_timer.shutil, "which", return_value="/usr/bin/notify-send"):
            self.run_cmd("notify")
        return calls

    def test_titles_starting_with_a_dash(self):
        now = datetime.now().strftime("%H:%M")
        for title in ("-5kg goal", "--help"):
            self.run_cmd("add", "-t", now, "-r", "--", title)
        calls = self.notify()
        self.assertEqual(sorted(c[-2] for c in calls), ["--help", "-5kg goal"])
        self.assertTrue(all(c[-3] == "--" for c in calls))  # ends the options: the title is text
        self.assertEqual(self.notify(), [])                 # once each

    def test_only_a_reminder_that_showed_is_marked_as_sent(self):
        now = datetime.now().strftime("%H:%M")
        for title in ("A", "B"):
            self.run_cmd("add", title, "-t", now, "-r")
        self.notify(failing=("A",))
        self.assertEqual({t.title: t.reminded for t in Store().tasks}, {"A": False, "B": True})
        self.assertIn("“A” couldn't be shown: no notification service", (Path(self.tmp.name) / "lockin_errors.log").read_text(encoding="utf-8"))
        self.assertEqual([c[-2] for c in self.notify()], ["A"])  # tried again
        self.assertTrue(all(t.reminded for t in Store().tasks))


class Waybar(Base):
    def test_markup_characters_are_escaped(self):
        self.run_cmd("add", "Fix <b> & AT&T")
        out = json.loads(self.run_cmd("waybar"))
        self.assertIn("Fix &lt;b&gt; &amp; AT&amp;T", out["text"])
        self.assertIn("Fix &lt;b&gt; &amp; AT&amp;T", out["tooltip"])

    def test_long_titles_are_cut_before_escaping(self):
        self.run_cmd("add", "&" * 40)
        self.assertTrue(json.loads(self.run_cmd("waybar"))["text"].endswith(" " + "&amp;" * 24))


class Adding(Base):
    def test_blank_titles(self):
        self.assertEqual(self.refused("add", "  "), "Give the task a name")
        self.assertEqual(self.refused("routine", "\n"), "Give the routine a name")
        self.assertEqual(Store().tasks, [])

    def test_days(self):
        for text, want in [("mon,wed,fri", [0, 2, 4]), ("Sunday, tues", [1, 6]), ("thurs,mondays,mon", [0, 3]), ("sat,", [5])]:
            self.assertEqual(lockin.parse_days(text), want, text)
        for bad in ("foo", "", " ", ",", "mon,foo", "m", "mo", "s", "sss", "monkey", "1"):
            self.assertIn("Use days like mon,wed,fri", self.refused("routine", "x", "--days", bad), bad)
        self.assertEqual(self.refused("routine", "x", "--on", ""), "Pick a date for a one-date routine")
        self.assertEqual(Store().routines, [])



class Squares(unittest.TestCase):
    def test_only_terminals_known_to_draw_them(self):
        from lockin_forms import draws_edges
        for env, want in (({"TERM": "foot"}, True), ({"TERM": "xterm-kitty"}, True), ({"TERM": "xterm-ghostty"}, True),
                          ({"TERM": "xterm-256color", "VTE_VERSION": "7600"}, True), ({"TERM": "xterm-256color", "VTE_VERSION": "5202"}, False),
                          ({"TERM": "xterm-256color", "TERM_PROGRAM": "WezTerm"}, True), ({"TERM": "alacritty"}, False),
                          ({"TERM": "xterm-256color", "VTE_VERSION": "x"}, False), ({"TERM": "xterm-256color"}, False), ({}, False)):
            self.assertEqual(bool(draws_edges(env)), want, env)

    def test_in_tmux_it_goes_by_the_terminal_around_it(self):
        from lockin_forms import draws_edges
        env = {"TMUX": "x", "TERM": "tmux-256color", "VTE_VERSION": "7600"}
        for around, want in (("foot", True), ("xterm-256color", False), ("", False)):
            with mock.patch("lockin_forms.subprocess.run", return_value=mock.Mock(stdout=around + "\n")):
                self.assertEqual(draws_edges(env), want, around)
        with mock.patch("lockin_forms.subprocess.run", side_effect=FileNotFoundError):
            self.assertFalse(draws_edges(env))


if __name__ == "__main__":
    unittest.main()
