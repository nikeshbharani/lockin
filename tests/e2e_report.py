"""End to end: which LockIN this is, crashes, and reporting a problem, in the terminal app.
Run: python3 -m unittest tests.e2e_report"""
import subprocess
import sys
from urllib.parse import parse_qs, urlparse

from tests.terminal_driver import E2E, LAUNCH


def fields(url: str) -> dict:
    """What a report link fills in on GitHub's form."""
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


class Report(E2E):
    def lockin(self, *args, **env) -> subprocess.CompletedProcess:
        """A `lockin` command with a desktop to open the browser on (or without, given WAYLAND_DISPLAY="")."""
        more = {"WAYLAND_DISPLAY": "wayland-test", "DISPLAY": "", **env}
        return subprocess.run([sys.executable, str(LAUNCH), *args], env=self.home.env(**more), capture_output=True,
                              text=True, errors="replace")

    def crashing_board(self):
        """A board that crashes on X, its error output on the screen like a terminal's (not in a file)."""
        run = f"env WAYLAND_DISPLAY=wayland-test LOCKIN_TEST_CRASH=X sh -c 'exec 2>/dev/tty; {sys.executable} {LAUNCH}'"
        return self.open(command=run)

    def crash_file(self, name="crash.txt"):
        return self.home.data / name

    def test_it_says_which_lockin_it_is(self):
        out = self.lockin("--version")
        self.assertEqual(out.returncode, 0)
        self.assertRegex(out.stdout, r"^LockIN 0\.1\.0(\+[0-9a-f]+)?( \(.*\))?\n$")

    def test_a_crash_on_the_board_is_reported_from_the_prompt(self):
        b = self.crashing_board()
        b.keys("X")
        self.assertTrue(b.wait_for("Report it now?"), b.screen())
        self.assertIn("LockIN crashed, sorry (RuntimeError). Details saved.", b.screen())
        crash = self.crash_file().read_text()
        self.assertIn("RuntimeError: a crash for the test, in ~/somewhere", crash)   # the home folder isn't in it
        self.assertNotIn(str(self.home.dir), crash)
        b.keys("y", "Enter")
        self.assertTrue(b.wait_for("Opened in your browser."), b.screen())
        self.assertTrue(b.wait_for("EXITED 1"))
        [url] = self.home.opened()
        form = fields(url)
        self.assertTrue(url.startswith("https://github.com/nikeshbharani/lockin/issues/new?"))
        self.assertEqual(form["template"], "bug.yml")
        self.assertEqual(form["title"], "Crash: RuntimeError: a crash for the test, in ~/somewhere")
        self.assertIn("a crash for the test", form["crash"])
        self.assertIn("Version: LockIN 0.1.0", form["system"])
        self.assertRegex(form["system"], r"Terminal: .*tmux-256color")
        self.assertFalse(self.crash_file().exists())                                # reported: not brought up again
        self.assertTrue(self.crash_file("crash-reported.txt").exists())

    def test_a_crash_not_reported_then_goes_into_the_next_report(self):
        b = self.crashing_board()
        b.keys("X")
        self.assertTrue(b.wait_for("Report it now?"), b.screen())
        b.keys("Enter")                                                             # no
        self.assertTrue(b.wait_for("EXITED 1"))
        self.assertEqual(self.home.opened(), [])
        self.assertTrue(self.crash_file().exists())

        out = self.lockin("report")
        self.assertIn("Nothing is sent until you send it on GitHub", out.stdout)
        self.assertIn("The last crash is in it too", out.stdout)
        self.assertIn("Opened in your browser.", out.stdout)
        self.assertIn("a crash for the test", fields(self.home.opened()[0])["crash"])

        (self.home.dir / "browser.log").unlink()
        out = self.lockin("report")                                                 # once is enough
        self.assertNotIn("The last crash", out.stdout)
        self.assertNotIn("crash", fields(self.home.opened()[0]))

    def test_a_crash_with_nobody_to_ask(self):
        out = self.lockin("ls", LOCKIN_TEST_CRASH="cmd:print_today")
        self.assertEqual(out.returncode, 1)
        self.assertEqual(out.stderr, "LockIN crashed, sorry (RuntimeError). Details saved.\n"
                                     "Run `lockin report` to report it.\n")
        self.assertNotIn("Traceback", out.stdout + out.stderr)
        self.assertIn("lockin ls", self.crash_file().read_text().splitlines()[0])

    def test_without_a_browser_it_gives_the_link(self):
        out = self.lockin("report", WAYLAND_DISPLAY="")
        self.assertIn("Open this link to report it:\nhttps://github.com/nikeshbharani/lockin/issues/new?", out.stdout)
        self.assertEqual(self.home.opened(), [])

    def test_report_a_problem_in_settings(self):
        b = self.open(command=f"env WAYLAND_DISPLAY=wayland-test {sys.executable} {LAUNCH}")
        b.keys(",", pause=0.3)
        self.assertRegex(b.screen(), r"LockIN 0\.1\.0")                             # which LockIN, at the bottom
        b.keys("G", pause=0.2)
        self.assertIn("Report a problem", b.selected())
        self.assertIn("system details and any crash, for you to send.", b.screen())
        b.keys("Enter")
        self.assertTrue(b.wait_for("Opened a GitHub issue: read it, then send it"), b.screen())
        form = fields(self.home.opened()[0])
        self.assertNotIn("crash", form)
        self.assertIn("Colours: terminal", form["system"])
        self.assertRegex(form["system"], r"Window: 90 × 24")

    def test_report_a_problem_in_settings_without_a_browser(self):
        b = self.open(command=f"env WAYLAND_DISPLAY= DISPLAY= {sys.executable} {LAUNCH}")
        b.keys(",", "G", "Enter", pause=0.3)
        self.assertTrue(b.wait_for("run `lockin report` for the link"), b.screen())


class Edges(Report):
    """What could go wrong around a crash, and around reporting one."""

    def pane(self, b, what: str) -> str:
        return b.tmux("display", "-p", "-t", b.session, what).strip()

    def test_after_a_crash_the_terminal_is_back_to_normal(self):
        b = self.crashing_board()
        self.assertEqual(self.pane(b, "#{alternate_on}"), "1")
        b.keys("X")
        self.assertTrue(b.wait_for("Report it now?"), b.screen())
        self.assertEqual(self.pane(b, "#{alternate_on} #{mouse_any_flag} #{cursor_flag}"), "0 0 1")
        b.type("nope")                                                              # typing shows, as in any shell
        self.assertTrue(b.wait_for("[y/N] nope"), b.screen())
        b.keys("Enter")
        self.assertTrue(b.wait_for("EXITED 1"))
        self.assertEqual(self.home.opened(), [])

    def test_ctrl_c_or_ctrl_d_at_the_question_is_a_no(self):
        for key in ("C-c", "C-d"):
            with self.subTest(key):
                b = self.crashing_board()
                b.keys("X")
                self.assertTrue(b.wait_for("Report it now?"), b.screen())
                b.keys(key)
                self.assertTrue(b.wait_for("EXITED 1"), b.screen())
                self.assertNotIn("Traceback", b.screen())
                self.assertTrue(self.crash_file().exists())
                b.close()

    def test_a_crash_on_insights_in_foot_leaves_no_pictures_behind(self):
        """Insights' squares are pictures in foot: they're wiped before the screen goes back (or they'd stay)."""
        import fcntl, os, pty, select, struct, termios, time
        from tests.e2e_insights import PicturesStayWhereTheyAre
        from lockin_core import Store
        s = Store(self.home.data / "lockin.db", source="tui")
        s.add_routine("Read")
        s.log.close()
        pid, fd = pty.fork()
        if pid == 0:
            os.execvpe(sys.executable, [sys.executable, str(LAUNCH)],
                       self.home.env(TERM="xterm-256color", LOCKIN_TEST_CRASH="X", WAYLAND_DISPLAY="wayland-test"))
        out = bytearray()

        def read(seconds, until=None):
            end = time.monotonic() + seconds
            while (left := end - time.monotonic()) > 0 and not (until and until in out):
                if select.select([fd], [], [], left)[0]:
                    try:
                        out.extend(os.read(fd, 65536))
                    except OSError:
                        return
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("4H", 30, 110, 1210, 990))
            read(5, b"\x1b[c")
            os.write(fd, PicturesStayWhereTheyAre.ANSWER)
            read(4, b"LockIN")
            os.write(fd, b"4")
            read(1.5)
            self.assertIn(b"\x1bP", out)                                            # the squares, as a picture
            at = len(out)
            os.write(fd, b"X")
            read(4, b"[y/N]")
            os.write(fd, b"n\r")
            read(1)
        finally:
            os.close(fd)
            os.waitpid(pid, 0)
        after = bytes(out[at:])
        self.assertIn(b"[y/N]", after)
        wipe, back = after.find(b"X\x1b8"), after.find(b"\x1b[?1049l")
        self.assertNotEqual(wipe, -1, after[:400])
        self.assertLess(wipe, back)                                                 # wiped, then the screen goes back
        self.assertNotIn(b"\x1bP", after)                                           # and not drawn again

    def test_nowhere_to_keep_the_crash(self):
        self.home.data.mkdir(parents=True, exist_ok=True)
        self.crash_file().mkdir()                                                   # crash.txt can't be written
        out = self.lockin("ls", LOCKIN_TEST_CRASH="cmd:print_today")
        self.assertEqual(out.returncode, 1)
        self.assertEqual(out.stderr, "LockIN crashed, sorry (RuntimeError). The details couldn't be saved.\n")
        report = self.lockin("report")                                              # a report still works
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertNotIn("crash", fields(self.home.opened()[0]))

    def test_the_latest_crash_is_the_one_reported(self):
        self.lockin("ls", LOCKIN_TEST_CRASH="cmd:print_today", LOCKIN_TEST_CRASH_TEXT="the first")
        self.lockin("ls", LOCKIN_TEST_CRASH="cmd:print_today", LOCKIN_TEST_CRASH_TEXT="the second")
        self.lockin("report")
        form = fields(self.home.opened()[0])
        self.assertIn("the second", form["crash"])
        self.assertNotIn("the first", form["crash"])

    def test_a_crash_in_any_language(self):
        text = "Couldn't read “日本語のタスク 🎯” <b>&amp;</b>"
        self.lockin("ls", LOCKIN_TEST_CRASH="cmd:print_today", LOCKIN_TEST_CRASH_TEXT=text)
        self.lockin("report")
        form = fields(self.home.opened()[0])
        self.assertEqual(form["title"], f"Crash: RuntimeError: {text}")
        self.assertIn(text, form["crash"])

    def test_a_crash_file_that_cant_be_read_is_left_out(self):
        self.home.data.mkdir(parents=True, exist_ok=True)
        self.crash_file().write_bytes(b"\xff\xfe\x00garbage")
        out = self.lockin("report")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("The last crash", out.stdout)
        self.assertNotIn("crash", fields(self.home.opened()[0]))

    def test_a_report_with_damaged_tasks_works_and_changes_nothing(self):
        self.lockin("add", "Something")
        db = self.home.data / "lockin.db"
        db.write_bytes(b"this is not a database" * 100)
        before = sorted((p.name, p.read_bytes()) for p in self.home.data.iterdir())
        out = self.lockin("report")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("Version: LockIN 0.1.0", out.stdout)
        self.assertIn("Colours: terminal", out.stdout)                             # (the defaults: settings unreadable)
        self.assertEqual(sorted((p.name, p.read_bytes()) for p in self.home.data.iterdir()), before)

    def test_when_the_browser_fails_it_gives_the_link_and_keeps_the_crash(self):
        (self.home.bin / "xdg-open").write_text('#!/bin/sh\necho "$1" >> "$HOME/browser.log"\nexit 3\n')
        self.lockin("ls", LOCKIN_TEST_CRASH="cmd:print_today")
        out = self.lockin("report")
        self.assertIn("Open this link to report it:\nhttps://github.com/", out.stdout)
        self.assertTrue(self.crash_file().exists())                                 # not reported yet

    def test_wrong_arguments_are_not_a_crash(self):
        for args in (["report", "extra"], ["done", "abc"], ["--nonsense"]):
            with self.subTest(args):
                out = self.lockin(*args)
                self.assertEqual(out.returncode, 2)
                self.assertNotIn("crashed", out.stderr)
        self.assertFalse(self.crash_file().exists())

    def test_a_crash_in_the_reminder_timer_says_so_on_the_desktop(self):
        (self.home.bin / "notify-send").write_text('#!/bin/sh\necho "$@" >> "$HOME/notified.log"\nexit 0\n')
        out = self.lockin("notify", LOCKIN_TEST_CRASH="cmd:notify")
        self.assertEqual(out.returncode, 1)
        self.assertIn("LockIN's reminders hit a problem. Run `lockin report` to report it.",
                      (self.home.dir / "notified.log").read_text())
        self.assertIn("lockin notify", self.crash_file().read_text().splitlines()[0])

    def test_settings_in_small_windows(self):
        b = self.open(command=f"env WAYLAND_DISPLAY=wayland-test {sys.executable} {LAUNCH}")
        b.keys(",", pause=0.3)
        for cols, rows in ((90, 16), (40, 24), (28, 12)):
            with self.subTest(size=(cols, rows)):
                b.resize(cols, rows)
                b.keys("G", pause=0.2)
                self.assertIn("Report", b.selected(), b.screen())
                shown = [ln for ln in b.lines() if "LockIN 0.1" in ln]
                for ln in shown:
                    self.assertLessEqual(len(ln.rstrip()), cols)
                self.assertNotIn("Traceback", b.screen() + b.errors())
        b.resize(90, 24)
        b.keys("Enter")
        self.assertTrue(b.wait_for("Opened a GitHub issue"), b.screen())
