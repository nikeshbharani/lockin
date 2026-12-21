"""End to end: scrolling stops at the ends of a list, ↑ ↓ key presses go round. Run: python3 -m unittest tests.e2e_scrolling

Terminals send scrolling as ↑ ↓ key presses, so LockIN tells them apart by timing (class Arrows). These tests send
them straight to LockIN as foot would, timed like a real trackpad, wheel and keyboard, and read which way each step
went (see run_lockin.py). The timing is modelled, not recorded, so they don't prove a given trackpad behaves this way.
"""
import fcntl
import os
import pty
import random
import select
import signal
import struct
import sys
import termios
import time
import unittest

from tests.terminal_driver import LAUNCH, Home

UP, DOWN = b"\x1bOA", b"\x1bOB"
ROW = 26  # pixels in a row of text, roughly, at foot's usual font size


class App:
    """LockIN on a terminal of its own, typed into directly."""

    def __init__(self, home: Home, tasks: int = 15):
        for i in range(tasks):
            home.lockin("add", f"t{i:02}")
        self.home, self.steps = home, home.dir / "steps"
        env = home.env(TERM="xterm-256color", LOCKIN_TEST_STEPS=str(self.steps))
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.execve(sys.executable, [sys.executable, str(LAUNCH)], env)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 90, 0, 0))
        self.out = b""
        self.read(1.5)
        self.mark()

    def read(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            if select.select([self.fd], [], [], left)[0]:
                try:
                    self.out = (self.out + os.read(self.fd, 65536))[-100_000:]
                except OSError:
                    return

    def send(self, data: bytes, then: float = 0) -> None:
        os.write(self.fd, data)
        self.read(then)

    def log(self) -> list[list[str]]:
        return [ln.split() for ln in self.steps.read_text().splitlines()] if self.steps.exists() else []

    def mark(self) -> None:
        self.seen = len(self.log())

    def since(self) -> list[list[str]]:
        return self.log()[self.seen:]

    def went_round(self) -> int:
        return sum(s[5] == "round" for s in self.since())

    def to_end(self, top: bool = False) -> None:
        self.send(b"g" if top else b"G", 0.6)
        self.mark()

    def alive(self) -> bool:
        try:
            os.kill(self.pid, 0)
        except OSError:
            return False
        return b"Traceback" not in self.out

    def close(self) -> None:
        try:
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        except OSError:
            pass
        os.close(self.fd)


class Scrolling(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.cleanup)
        self.app = App(self.home)
        self.addCleanup(self.app.close)
        self.random = random.Random(7)

    def swipe(self, key: bytes, speed: float, ms: int) -> None:
        """Two fingers on a trackpad: 125 updates a second, speeding up and easing off. foot adds up the distance
        (times its multiplier, 7 in this setup) and sends a ↑ or ↓ for every row of it."""
        moved = 0.0
        n = max(2, ms // 8)
        for i in range(n):
            x = i / n
            moved += (speed * min(1, x * 5) * min(1, (1 - x) * 2.5) + self.random.uniform(0, 0.3)) * 1.5 * 7
            if rows := int(moved / ROW):
                os.write(self.app.fd, key * rows)
                moved -= rows * ROW
            self.app.read(0.008 + abs(self.random.gauss(0, 0.0015)))

    def hold(self, key: bytes, repeats: int, every: float = 0.025, delay: float = 0.25) -> None:
        """A key held down: one press, then a repeat every 25 ms after 250 ms."""
        self.app.send(key, delay)
        for _ in range(repeats):
            self.app.send(key, every)

    def test_trackpad_stops_at_the_ends(self):
        for name, speed, ms in (("flick", 30, 180), ("normal", 10, 350), ("gentle", 4, 500)):
            for top in (False, True):
                with self.subTest(swipe=name, top=top):
                    self.app.to_end(top)  # already at the end: a new swipe there must not go round
                    key = UP if top else DOWN
                    self.swipe(key, speed, ms)
                    self.app.read(0.25)
                    self.swipe(key, speed, ms)
                    self.app.read(0.2)
                    self.assertEqual(self.app.went_round(), 0)

    def test_trackpad_end_to_end_and_back(self):
        self.app.to_end(top=True)
        for i in range(4):
            for _ in range(3):
                self.swipe(DOWN if i % 2 == 0 else UP, 12, 300)
                self.app.read(self.random.uniform(0.08, 0.4))
        self.assertEqual(self.app.went_round(), 0)

    def test_wheel_stops_at_the_ends(self):
        for top in (False, True):
            self.app.to_end(top)
            for pause in (0.4, 0.15, 0.06, 0.5):
                self.app.send((UP if top else DOWN) * 7, pause)  # one notch, 7 rows
            self.assertEqual(self.app.went_round(), 0)

    def test_presses_go_round(self):
        for gap in (0.4, 0.15, 0.1):
            with self.subTest(gap=gap):
                self.app.to_end()
                for _ in range(31):  # from the last of 15 rows: round after the 1st, 16th and 31st press
                    self.app.send(DOWN, gap)
                self.app.read(0.3)
                self.assertEqual(len(self.app.since()), 31)  # none ignored
                self.assertEqual(self.app.went_round(), 3)

    def test_held_key_stops_and_the_next_press_goes_round(self):
        for every in (0.025, 0.05):
            with self.subTest(repeat_every=every):
                self.app.to_end(top=True)
                self.hold(DOWN, 18, every)
                self.assertEqual(self.app.went_round(), 0)
                self.app.read(0.1)
                self.app.mark()
                self.app.send(DOWN, 0.2)
                self.assertEqual(self.app.went_round(), 1)

    def test_presses_right_after_letting_go_all_count(self):
        for gap in (0.09, 0.2, 0.35):
            with self.subTest(gap=gap):
                self.app.to_end(top=True)
                self.hold(DOWN, 20)
                self.app.read(gap - 0.025)
                self.app.mark()
                for _ in range(5):
                    self.app.send(DOWN, gap)
                self.assertEqual(sum(s[5] != "stop" for s in self.app.since()), 5)

    def test_resizing_and_a_flood_of_rows(self):
        self.app.to_end()
        for i in range(10):
            fcntl.ioctl(self.app.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 10 + i, 60 + i, 0, 0))
            os.kill(self.app.pid, signal.SIGWINCH)
            self.app.send(DOWN * 5, 0.02)
        self.app.to_end()
        self.app.send(DOWN * 400, 1.5)
        self.assertEqual(self.app.went_round(), 0)
        self.assertEqual(len(self.app.since()), 400)
        self.assertTrue(self.app.alive())
