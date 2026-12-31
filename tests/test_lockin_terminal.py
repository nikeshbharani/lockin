"""Run from the repo's folder: python3 -m unittest tests.test_lockin_terminal

The `lockin` commands: what they print, refuse and send."""
import contextlib
import io
import itertools
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import lockin
import lockin_board
import lockin_timer
from lockin_core import Store
from tests import ROOT
from lockin_pictures import grid, knows_pictures, light_background, supported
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



def pixels(sixel: str) -> list[list[str | None]]:
    """A sixel's rows of colours ('#rrggbb', near enough), None where it's see-through."""
    w, h = map(int, re.match(r'\x1bP0;1;0q"1;1;(\d+);(\d+)', sixel).groups())
    colours = {n: "#" + "".join(f"{round(int(v) * 255 / 100):02x}" for v in rgb)
               for n, *rgb in re.findall(r"#(\d+);2;(\d+);(\d+);(\d+)", sixel)}
    out = [[None] * w for _ in range(h)]
    body = re.sub(r"#\d+;2;\d+;\d+;\d+", "", sixel.split(f";{h}", 1)[1].removesuffix("\x1b\\"))
    for band, line in enumerate(body.removesuffix("-").split("-")):
        for n, run in re.findall(r"#(\d+)([^#$]*)", line):
            x = 0
            for many, ch in re.findall(r"(?:!(\d+))?([?-~])", run):
                for _ in range(int(many or 1)):
                    for bit in range(6):
                        if ord(ch) - 63 >> bit & 1:
                            assert out[band * 6 + bit][x] is None, "painted twice"
                            out[band * 6 + bit][x] = colours[n]
                    x += 1
    return out


class WhichTerminal(unittest.TestCase):
    def test_by_its_own_answer(self):
        for reply, want in (("\x1bP>|foot(1.28.0)\x1b\\\x1b[?62;4;22;28;29;52c", True),
                            ("\x1bP>|WezTerm 20240203\x1b\\\x1b[?65;4;6;18;22c", True),
                            ("\x1bP>|foot(1.28.0)\x1b\\\x1b[?62;22;28c", False),   # its pictures are turned off
                            ("\x1bP>|XTerm(390)\x1b\\\x1b[?64;4;22c", False),      # not one that LockIN knows
                            ("\x1b[?6c", False), ("\x1b[?4c", False), ("", False)):
            self.assertEqual(knows_pictures(reply), want, reply)


class Gear(unittest.TestCase):
    """What opens Settings: a Nerd Font's gear, or the word where there might be none."""

    def icon(self, fonts="", **env):
        said = mock.Mock(stdout=fonts) if isinstance(fonts, str) else None
        with mock.patch("lockin_board.subprocess.run", side_effect=None if said else fonts, return_value=said):
            return lockin_board.gear_icon({"TERM": "foot", **env})

    def test_which(self):
        self.assertEqual(self.icon("JetBrainsMono Nerd Font,JetBrainsMono NF\n"), "\uf013")
        self.assertEqual(self.icon("Some CJK Font\n"), "Settings")
        self.assertEqual(self.icon(""), "Settings")
        self.assertEqual(self.icon(FileNotFoundError("fc-list")), "Settings")
        self.assertEqual(self.icon(subprocess.TimeoutExpired("fc-list", 1)), "Settings")
        self.assertEqual(self.icon("A Nerd Font", TERM="linux"), "Settings")
        self.assertEqual(self.icon("A Nerd Font", SSH_CONNECTION="1.2.3.4 5 6.7.8.9 22"), "Settings")


class Squares(unittest.TestCase):
    GREEN, RING = "#33cc33", "#ff00ff"

    def test_only_terminals_known_to_show_pictures(self):
        for env, want in (({"TERM": "foot"}, True), ({"TERM": "foot-extra"}, True), ({"TERM": "wezterm"}, True),
                          ({"TERM": "xterm-256color", "TERM_PROGRAM": "WezTerm"}, True), ({"TERM": "alacritty"}, False),
                          ({"TERM": "xterm-kitty"}, False), ({"TERM": "xterm-256color"}, False), ({}, False)):
            self.assertEqual(supported(env), want, env)

    def test_in_tmux_it_and_the_terminal_around_it_must_both_show_them(self):
        env = {"TMUX": "x", "TERM": "foot"}
        for says, want in (("1 foot 256,sixel,title", True), ("1 xterm 256,title", False), ("0 foot 256,sixel", False),
                           (" foot 256,sixel", False), ("1  ", False), ("", False)):
            with mock.patch("lockin_pictures.subprocess.run", return_value=mock.Mock(stdout=says + "\n")):
                self.assertEqual(supported(env), want, says)
        with mock.patch("lockin_pictures.subprocess.run", side_effect=FileNotFoundError):
            self.assertFalse(supported(env))

    def test_squares_are_rounded_evenly_spaced_and_the_same_size(self):
        for cell in ((12, 26), (12, 27), (8, 17), (6, 12), (10, 20), (24, 52)):
            with self.subTest(cell):
                px = pixels(grid([[self.GREEN] * 7] * 3, cell))
                self.assertEqual(len(px[0]), 6 * cell[0])
                self.assertEqual(len(px) % 6, 0)
                self.assertLessEqual(len(px), 7 * cell[1])        # never into the line below
                across = [n for on, n in runs(px[self.first_row(px) + cell[1] // 3])]
                self.assertEqual(across[1], across[3])
                self.assertEqual(across[2], across[4])
                self.assertEqual(across[1] + across[2], 2 * cell[0])
                self.assertGreater(across[1], 2 * across[2] - 1)  # a square is a good deal wider than a gap
                middle = [row[cell[0]] for row in px]
                tall = [n for on, n in runs(middle) if on]
                self.assertEqual((len(tall), len(set(tall))), (7, 1))
                gaps = [n for on, n in runs(middle) if not on][1:-1]
                self.assertLessEqual(max(gaps) - min(gaps), 1)
                self.assertLessEqual(abs(tall[0] - across[1]), 2 + cell[0] // 6)
                top = px[self.first_row(px)]
                self.assertLess(sum(c is not None for c in top), 3 * across[1])  # the corners are cut

    def test_the_ring_is_on_the_squares_edge_and_leaves_the_gaps_alone(self):
        for cell in ((12, 26), (12, 27), (8, 17), (6, 12), (10, 20), (24, 52)):
            plain = pixels(grid([[self.GREEN] * 7] * 3, cell))
            for week, wd in ((0, 0), (1, 3), (2, 6), (0, 6), (2, 0)):
                with self.subTest(cell=cell, picked=(week, wd)):
                    px = pixels(grid([[self.GREEN] * 7] * 3, cell, (week, wd), self.RING))
                    painted = lambda rows: {(y, x) for y, row in enumerate(rows) for x, c in enumerate(row) if c}
                    self.assertEqual(painted(px), painted(plain))    # the same shape, picked or not
                    ring = {(y, x) for y, x in painted(px) if px[y][x] == self.RING}
                    ys, xs = [y for y, _ in ring], [x for _, x in ring]
                    top, bottom, left, right = min(ys), max(ys), min(xs), max(xs)
                    self.assertEqual((left // (2 * cell[0]), right // (2 * cell[0])), (week, week))
                    for y, x in painted(px):
                        if top <= y <= bottom and left <= x <= right:
                            deep = min(y - top, bottom - y, x - left, right - x)
                            if deep < 2:
                                self.assertIn((y, x), ring)
                            elif deep > 3:                           # (the corners are a little thicker)
                                self.assertNotIn((y, x), ring)
                    middle = px[(top + bottom) // 2][left:right + 1]
                    self.assertEqual([n for on, n in runs([c if c == self.RING else None for c in middle]) if on], [2, 2])

    def test_days_to_come_and_a_key_one_row_high(self):
        px = pixels(grid([[self.GREEN] * 7, [self.GREEN] * 2, []], (12, 26)))
        self.assertTrue(all(c is None for row in px[60:] for c in row[24:]))
        px = pixels(grid([[self.GREEN]] * 5, (12, 27)))
        self.assertLessEqual(len(px), 27)
        self.assertEqual(len(px[0]), 120)

    @staticmethod
    def first_row(px) -> int:
        return next(y for y, row in enumerate(px) if any(row))


def runs(line) -> list[tuple[bool, int]]:
    return [(on, len(list(g))) for on, g in itertools.groupby(c is not None for c in line)]



class Background(unittest.TestCase):
    def test_light_or_dark_from_the_terminals_answer(self):
        for reply, want in (("\x1b]11;rgb:1a1a/1b1b/2626\x1b\\", False),      # Tokyo Night
                            ("\x1b]11;rgb:efef/f1f1/f5f5\x07", True),            # Catppuccin Latte
                            ("\x1b]11;rgb:ff/ff/ff\x1b\\", True), ("\x1b]11;rgba:0000/0000/0000/ffff\x07", False),
                            ("\x1b[?62;4c", None), ("", None), ("\x1b]11;nonsense\x07", None)):
            self.assertEqual(light_background(reply), want, repr(reply))



class ForTheBar(Base):
    """`lockin bar` and `lockin done --id`, which the Omarchy bar widget uses."""

    def test_today_as_json_in_board_order(self):
        self.run_cmd("add", "Later one")
        self.run_cmd("add", "First", "-p", "high", "-t", "09:00")
        self.run_cmd("add", "Buy <b>milk</b> & bread")
        self.run_cmd("done", "3")
        data = json.loads(self.run_cmd("bar"))
        self.assertEqual((data["done"], data["planned"]), (1, 3))
        self.assertEqual([(t["title"], t["done"]) for t in data["tasks"]],
                         [("First", False), ("Later one", False), ("Buy <b>milk</b> & bread", True)])
        self.assertEqual(data["tasks"][0]["time"], "09:00")

    def test_tick_and_untick_by_id(self):
        self.run_cmd("add", "Call")
        tid = json.loads(self.run_cmd("bar"))["tasks"][0]["id"]
        self.assertEqual(self.run_cmd("done", "--id", tid), "Done: Call\n")
        self.assertTrue(json.loads(self.run_cmd("bar"))["tasks"][0]["done"])
        self.assertEqual(self.run_cmd("done", "--id", tid), "Not done: Call\n")
        for args in (("done", "--id", "nope"), ("done",)):
            with self.assertRaises(SystemExit):
                self.run_cmd(*args)

    @unittest.skipUnless(shutil.which("omarchy"), "needs Omarchy")
    def test_the_bar_widget_is_a_valid_plugin(self):
        r = subprocess.run(["omarchy", "plugin", "validate", str(ROOT / "terminal/omarchy/lockin.today")],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
