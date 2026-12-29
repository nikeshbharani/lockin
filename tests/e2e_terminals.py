"""End to end: odd terminal types. Run: python3 -m unittest tests.e2e_terminals"""
import fcntl
import os
import pty
import select
import struct
import sys
import termios
import time

from tests.terminal_driver import LAUNCH, E2E


class TerminalTypes(E2E):
    def check(self, term):
        self.home.lockin("add", "First")
        self.home.lockin("add", "Second")
        b = self.open(term=term)
        raw = b.tmux("capture-pane", "-p", "-e", "-t", b.session)
        # the selected row: a grey background, or reverse video where there are no colours
        self.assertTrue(any("First" in ln and ("48;5;237" in ln or "\x1b[100m" in ln or "\x1b[7m" in ln or "\x1b[44m" in ln)
                            for ln in raw.splitlines()), raw)
        b.keys("a", pause=0.3)
        b.type("Added")
        b.keys("Enter", pause=0.4)
        self.assertIn(("Added", 0), self.home.board())
        b.keys("q", pause=0.4)
        self.assertIn("EXITED 0", b.screen())
        self.assertNotIn("Traceback", b.errors())
        return b

    def test_without_colours(self):
        self.check("vt100")

    def test_one_that_cant_draw(self):
        self.check("dumb")

    def test_unknown(self):
        self.check("some-new-terminal")

    def test_not_set(self):
        self.check(None)

    def test_linux_console(self):
        self.check("linux")

    def test_it_says_when_it_switched(self):
        b = self.open(term="some-new-terminal")
        self.assertIn("some-new-terminal", b.screen())


class WhatItCallsItself(E2E):
    """A terminal whose TERM says xterm-256color, played here: LockIN asks it what it really is."""
    ASKED = b"\x1b[>0q\x1b[c"

    def play(self, answer: bytes, first: bytes = b"") -> tuple[bytes, float]:
        """Opens Insights and quits. (All that LockIN wrote, how long until it drew the board)."""
        env = self.home.env(TERM="xterm-256color")
        pid, fd = pty.fork()
        if pid == 0:
            os.execvpe(sys.executable, [sys.executable, str(LAUNCH)], env)
        out, drawn, start = b"", 0.0, time.monotonic()

        def read(seconds, until=None):
            nonlocal out
            end = time.monotonic() + seconds
            while (left := end - time.monotonic()) > 0 and not (until and until in out):
                if select.select([fd], [], [], left)[0]:
                    try:
                        out += os.read(fd, 65536)
                    except OSError:
                        return
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("4H", 36, 100, 1200, 972))
            read(5, self.ASKED)
            self.assertIn(self.ASKED, out)
            os.write(fd, first + answer)
            asked = time.monotonic()
            read(5, b"LockIN")
            drawn = time.monotonic() - asked
            read(0.4)
            os.write(fd, b"4")
            read(0.6)
            os.write(fd, b"q")
            read(1)
        finally:
            os.close(fd)
            os.waitpid(pid, 0)
        return out, drawn

    def test_foot_under_another_name_gets_pictures(self):
        out, _ = self.play(b"\x1bP>|foot(1.28.0)\x1b\\\x1b[?62;4;22;28;29;52c")
        self.assertIn(b"\x1bP0;1;0q", out)
        self.assertNotIn("■".encode(), out)

    def test_others_get_characters(self):
        for answer in (b"\x1b[?6c", b"\x1bP>|XTerm(390)\x1b\\\x1b[?64;4;22c"):
            out, _ = self.play(answer)
            self.assertNotIn(b"\x1bP0;1;0q", out)
            self.assertIn("■".encode(), out)

    def test_no_answer_only_waits_a_moment(self):
        out, drawn = self.play(b"")
        self.assertNotIn(b"\x1bP0;1;0q", out)
        self.assertIn("■".encode(), out)
        self.assertLess(drawn, 2.5)

    def test_keys_typed_before_the_answer_count(self):
        self.play(b"\x1b[?6c", first="aÉarly\r".encode())
        self.assertEqual(self.home.board(), [("Éarly", 0)])
