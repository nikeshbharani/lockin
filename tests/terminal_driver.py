"""What the end-to-end tests (e2e_*.py) drive the terminal app with. Not a test itself.

Each test gets a throwaway home folder, so your own tasks are never touched, and the board runs in a tmux server
of its own, which the test types into and reads the screen of, as you would. Linux and macOS, with tmux installed.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAUNCH = Path(__file__).resolve().parent / "run_lockin.py"
STRIKE = "\u0336"  # finished tasks are drawn struck through, a stroke after every letter


GEAR = "\uf013"  # what opens Settings


class Home:
    """A throwaway home folder, with notify-send and systemctl stand-ins so nothing reaches your desktop."""

    def __init__(self, today: str | None = None, systemd: bool = False):
        self.dir = Path(tempfile.mkdtemp(prefix="lockin-e2e-"))
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        (self.bin / "notify-send").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "fc-list").write_text("#!/bin/sh\necho Some Nerd Font\n")  # (for the gear at the top right)
        # with systemd=True, systemctl "works" and writes what it was asked to a log
        (self.bin / "systemctl").write_text('#!/bin/sh\necho "$@" >> "$HOME/systemctl.log"\nexit 0\n' if systemd
                                            else "#!/bin/sh\nexit 1\n")
        # Omarchy's commands, never the real ones (they would change your desktop): they only note what they were
        # asked. `omarchy menu keybindings --print` prints $HOME/keybindings.txt, `hyprctl configerrors`
        # $HOME/hypr-errors, and a command named in $HOME/omarchy-fails (\"tui install\") fails.
        (self.bin / "omarchy").write_text(
            '#!/bin/sh\necho "$*" >> "$HOME/omarchy.log"\n'
            'case "$*" in "menu keybindings --print") cat "$HOME/keybindings.txt" 2>/dev/null;;\n'
            '  "plugin list") cat "$HOME/plugin-list.txt" 2>/dev/null;; esac\n'
            'grep -qx "$1 $2" "$HOME/omarchy-fails" 2>/dev/null && exit 1\nexit 0\n')
        # the browser, never the real one: the link it was asked to open goes to $HOME/browser.log
        (self.bin / "xdg-open").write_text('#!/bin/sh\necho "$1" >> "$HOME/browser.log"\nexit 0\n')
        (self.bin / "omarchy-theme-set-icons").write_text('#!/bin/sh\necho redraw >> "$HOME/icons.log"\nexit 0\n')
        (self.bin / "omarchy-shell").write_text('#!/bin/sh\necho "$*" >> "$HOME/omarchy-shell.log"\nexit 0\n')
        (self.bin / "hyprctl").write_text(  # (a reload with $HOME/hypr-breaks there takes it as its errors)
            '#!/bin/sh\necho "$*" >> "$HOME/hyprctl.log"\n'
            '[ "$1" = reload ] && [ -e "$HOME/hypr-breaks" ] && cp "$HOME/hypr-breaks" "$HOME/hypr-errors"\n'
            '[ "$1" = configerrors ] && cat "$HOME/hypr-errors" 2>/dev/null\nexit 0\n')
        for f in self.bin.iterdir():
            f.chmod(0o755)
        if today:
            self.set_day(today)

    @property
    def data(self) -> Path:
        return self.dir / ".local" / "share" / "lockin"

    def env(self, **more) -> dict:
        drop = ("LOCKIN_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "TMUX", "TMUX_PANE")
        e = {k: v for k, v in os.environ.items() if k not in drop}
        e.update(HOME=str(self.dir), PATH=f"{self.bin}:/usr/bin:/bin", LANG="C.UTF-8", PYTHONDONTWRITEBYTECODE="1")
        e.update(more)
        return e

    def opened(self) -> list[str]:
        """The links LockIN asked the browser to open."""
        log = self.dir / "browser.log"
        for _ in range(40):  # (the browser is started, not waited for)
            if log.exists():
                break
            time.sleep(0.05)
        return log.read_text().split() if log.exists() else []

    def set_day(self, day: str) -> None:
        """What LockIN takes as today from now on, even while it runs (written in one step)."""
        tmp = self.dir / "fakeday.tmp"
        tmp.write_text(day)
        tmp.replace(self.dir / "fakeday")

    def lockin(self, *args: str) -> subprocess.CompletedProcess:
        """A `lockin` command, as from the shell."""
        return subprocess.run([sys.executable, str(LAUNCH), *args], env=self.env(), capture_output=True,
                              text=True, errors="replace")

    def number(self, title: str) -> str:
        """The number `lockin ls` gives a task, for `lockin done N`."""
        for line in self.lockin("ls").stdout.splitlines():
            if title in line and "." in line:
                return line.split(".")[0].split()[-1]
        raise AssertionError(f"{title!r} isn't in `lockin ls`")

    def sql(self, query: str, *args) -> list[tuple]:
        db = sqlite3.connect(self.data / "lockin.db")
        try:
            return db.execute(query, args).fetchall()
        finally:
            db.close()

    def set_setting(self, key: str, value) -> None:
        """A setting, as Settings would save it (for a board opened after this)."""
        db = sqlite3.connect(self.data / "lockin.db")
        with db:
            db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", (key, json.dumps(value)))
        db.close()

    def board(self) -> list[tuple[str, int]]:
        """(title, ticked) of every task, deleted ones left out."""
        return self.sql("SELECT title, done_at IS NOT NULL FROM tasks WHERE deleted_at IS NULL ORDER BY title")

    def cleanup(self) -> None:
        """Waits for every LockIN started here to finish (a closing board still saves), then removes it all."""
        pids = self.dir / "pids"
        for pid in map(int, pids.read_text().split() if pids.exists() else []):
            for _ in range(100):
                try:
                    os.kill(pid, 0)
                except OSError:
                    break
                time.sleep(0.03)
        shutil.rmtree(self.dir, ignore_errors=True)


class Board:
    """The board in a tmux window of its own."""
    count = 0

    def __init__(self, home: Home, cols: int = 90, rows: int = 24, term: str | None = "tmux-256color",
                 command: str | None = None):
        Board.count += 1
        self.home, self.session = home, "lockin"
        self.socket = f"lockin-e2e-{os.getpid()}-{Board.count}"
        self.err = home.dir / f"err-{Board.count}"
        setterm = f"export TERM={term};" if term is not None else "unset TERM;"
        run = command or f"{sys.executable} {LAUNCH}"
        self.tmux("new-session", "-d", "-s", self.session, "-c", str(home.dir), "-x", str(cols), "-y", str(rows),
                  f"{setterm} {run} 2>{self.err}; echo EXITED $?; sleep 600")
        self.socket_file = self.tmux("display", "-p", "#{socket_path}").strip()
        self.wait_for("LockIN")

    def tmux(self, *args: str) -> str:
        return subprocess.run(["tmux", "-L", self.socket, "-f", "/dev/null", *args], env=self.home.env(),
                              capture_output=True, text=True).stdout

    def keys(self, *keys: str, pause: float = 0.12) -> None:
        """tmux key names: "a", "Enter", "Escape", "Space", "BSpace", "Down", "S-Left", "C-u"..."""
        for k in keys:
            self.tmux("send-keys", "-t", self.session, k)
            time.sleep(pause)

    def type(self, text: str) -> None:
        self.tmux("send-keys", "-t", self.session, "-l", "--", text)
        time.sleep(0.15)

    def mouse(self, y: int, x: int, button: int = 0, times: int = 1) -> None:
        """Presses a mouse button there, as the terminal would report it (4 and 5 are the wheel up and down)."""
        b = {4: 64, 5: 65}.get(button, button)
        for _ in range(times):
            data = b"\x1b[M" + bytes([32 + b, 33 + x, 33 + y])
            if button < 4:
                data += b"\x1b[M" + bytes([32 + 3, 33 + x, 33 + y])  # and lets go
            self.tmux("send-keys", "-t", self.session, "-H", *(f"{c:02x}" for c in data))
            time.sleep(0.03)
        time.sleep(0.2)

    def find(self, text: str) -> tuple[int, int]:
        """(row, column) of a text on screen."""
        for y, ln in enumerate(self.lines()):
            if text in ln:
                return y, ln.index(text)
        raise AssertionError(f"no {text!r} on screen:\n{self.screen()}")

    def click(self, text: str, dx: int = 0, times: int = 1) -> None:
        """Clicks on a text, or `dx` columns from its start."""
        y, x = self.find(text)
        self.mouse(y, x + dx, times=times)

    def tick(self, title: str) -> None:
        """Clicks the box on a task's row."""
        y, _ = self.find(title)
        ln = self.lines()[y]
        self.mouse(y, ln.index("[") + 1)

    def screen(self) -> str:
        return self.tmux("capture-pane", "-p", "-t", self.session)

    def lines(self) -> list[str]:
        """The screen with finished tasks' strike-through left out."""
        return [ln.replace(STRIKE, "") for ln in self.screen().splitlines()]

    def selected(self) -> str:
        """The selected row's text, or "" if none is. It's drawn on the terminal's bright black (100m), or with LockIN's
        own colours on a grey (48;5;237)."""
        for ln in self.tmux("capture-pane", "-p", "-e", "-t", self.session).splitlines():
            if "48;5;237" in ln or ln.startswith("\x1b[100m") or "\x1b[100m" in ln[:12]:
                plain, skip = [], False
                for ch in ln.replace(STRIKE, ""):
                    if ch == "\x1b":
                        skip = True
                    elif skip:
                        skip = ch != "m"
                    else:
                        plain.append(ch)
                return " ".join("".join(plain).split())
        return ""

    def select(self, title: str) -> None:
        """Moves the selection down to the row with this title."""
        self.keys("g")
        for _ in range(60):
            if title in self.selected():
                return
            self.keys("j", pause=0.06)
        raise AssertionError(f"couldn't select {title!r}:\n{self.screen()}")

    def cursor(self) -> tuple[int, int]:
        x, y = self.tmux("display", "-p", "-t", self.session, "#{cursor_x},#{cursor_y}").split(",")
        return int(x), int(y)

    def resize(self, cols: int, rows: int) -> None:
        self.tmux("resize-window", "-t", self.session, "-x", str(cols), "-y", str(rows))
        time.sleep(0.25)

    def wait_for(self, text: str, seconds: float = 8) -> bool:
        end = time.time() + seconds
        while time.time() < end:
            if text in self.screen():
                return True
            time.sleep(0.05)
        return False

    def errors(self) -> str:
        return self.err.read_text() if self.err.exists() else ""

    def exited(self) -> bool:
        return "EXITED" in self.screen()

    def close(self) -> None:
        self.tmux("kill-server")
        if self.socket_file:  # (a killed server leaves it behind)
            Path(self.socket_file).unlink(missing_ok=True)


class E2E(unittest.TestCase):
    """Gives each test a home (self.home) and closes what it opened; boards from self.open()."""
    TODAY = "2026-12-21"

    @classmethod
    def setUpClass(cls):
        if not shutil.which("tmux"):
            raise unittest.SkipTest("the end-to-end tests need tmux")

    def setUp(self):
        self.home = Home(self.TODAY)
        self.addCleanup(self.home.cleanup)

    def open(self, home: Home | None = None, **kw) -> Board:
        b = Board(home or self.home, **kw)
        self.addCleanup(b.close)
        return b

    def assertHealthy(self, b: Board) -> None:
        """No crash on screen or in the error output, and the database is sound."""
        self.assertNotIn("Traceback", b.errors())
        self.assertFalse(b.exited(), b.screen())
        self.assertEqual(b.home.sql("PRAGMA integrity_check"), [("ok",)])


def day_after(day: str, n: int = 1) -> str:
    return date.fromordinal(date.fromisoformat(day).toordinal() + n).isoformat()
