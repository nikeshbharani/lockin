"""End to end: terminal/install.sh, into a throwaway home. Run: python3 -m unittest tests.e2e_install

systemctl is a stand-in that only logs what it's asked, so no real timer is set up."""
import re
import subprocess
import unittest

from tests.terminal_driver import ROOT, Home

INSTALL = ROOT / "terminal" / "install.sh"


class Base(unittest.TestCase):
    def setUp(self):
        self.home = Home(systemd=True)
        self.addCleanup(self.home.cleanup)
        self.app = self.home.data / "app"
        self.command = self.home.dir / ".local" / "bin" / "lockin"

    def run_(self, *args, **kw):
        return subprocess.run(args, env=self.home.env(), capture_output=True, text=True, cwd=kw.get("cwd", "/"))


class Install(Base):
    def test_install_then_use(self):
        r = self.run_(str(INSTALL))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "")
        want = [p.name for p in (ROOT / "shared").glob("lockin_*.py")] + ["lockin.png"]
        want += [p.name for p in (ROOT / "terminal").glob("lockin*.py")] + ["lockin_build.py"]
        self.assertEqual(sorted(p.name for p in self.app.iterdir() if p.name != "__pycache__"), sorted(want))
        self.assertTrue(self.command.is_symlink())
        r = self.run_(str(self.command), "add", "From anywhere", cwd=str(self.home.dir))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("From anywhere", self.run_(str(self.command), "ls").stdout)

    def test_it_says_which_build_it_installed(self):
        commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True,
                                text=True).stdout.strip()
        r = self.run_(str(INSTALL), "--no-timer")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, rf"Installed: ~/.local/bin/lockin\n> LockIN 0\.1\.0\+{commit}( \(.*\))?\n")
        version = self.run_(str(self.command), "--version").stdout
        self.assertRegex(version, rf"^LockIN 0\.1\.0\+{commit} \((uncommitted changes, )?installed \d+ \w+ \d\d:\d\d\)\n$")

    def test_a_copy_without_git_installs_as_a_release(self):
        """Downloaded as a zip, say: no .git. Installing it over a copy from git takes the commit away too."""
        import shutil
        self.run_(str(INSTALL), "--no-timer")
        copy = self.home.dir / "lockin-zip"
        shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        r = self.run_(str(copy / "terminal" / "install.sh"), "--no-timer")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Installed: ~/.local/bin/lockin\n> LockIN 0.1.0\n", r.stdout)
        self.assertEqual(self.run_(str(self.command), "--version").stdout, "LockIN 0.1.0\n")

    def test_the_timer_runs_the_installed_script(self):
        self.run_(str(INSTALL))
        unit = (self.home.dir / ".config/systemd/user/lockin-notify.service").read_text()
        command = re.search(r"ExecStart=(.*)", unit)[1].split()
        self.assertEqual(command[1], str(self.app / "lockin.py"))
        r = self.run_(*command)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("enable --now lockin-notify.timer", (self.home.dir / "systemctl.log").read_text())

    def test_updating_keeps_the_tasks(self):
        self.run_(str(INSTALL))
        self.run_(str(self.command), "add", "Kept")
        r = self.run_(str(INSTALL))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Kept", self.run_(str(self.command), "ls").stdout)

    def test_without_reminders(self):
        r = self.run_(str(INSTALL), "--no-timer")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.home.dir / ".config/systemd").exists())
        self.assertIn("Reminders off", r.stdout)

    def test_a_wrong_option_is_refused(self):
        r = self.run_(str(INSTALL), "--nonsense")
        self.assertEqual(r.returncode, 2)
        self.assertFalse(self.app.exists())


BINDINGS = '''-- Your own keybindings
o.bind("SUPER + SHIFT + R", "SSH", "xdg-terminal-exec -e ssh your-server")
'''
TAKEN = "SUPER SHIFT + A                     → ChatGPT\nSUPER + L                           → Cycle workspace layout\n"


class OnOmarchy(Base):
    """Omarchy's commands are stand-ins here that only note what they're asked (see terminal_driver.Home)."""

    def setUp(self):
        super().setUp()
        (self.home.dir / ".config/omarchy").mkdir(parents=True)
        self.bindings = self.home.dir / ".config/hypr/bindings.lua"
        self.bindings.parent.mkdir(parents=True)
        self.bindings.write_text(BINDINGS)
        (self.home.dir / "keybindings.txt").write_text(TAKEN)
        self.plugin = self.home.dir / ".config/omarchy/plugins/lockin.today"

    def asked(self, name="omarchy"):
        log = self.home.dir / f"{name}.log"
        return log.read_text().splitlines() if log.exists() else []

    def ours(self):
        return [ln for ln in self.bindings.read_text().splitlines() if "LockIN" in ln]

    def test_launcher_key_and_bar(self):
        r = self.run_(str(INSTALL))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"tui install LockIN {self.command} tile {self.app / 'lockin.png'}", self.asked())
        self.assertTrue(self.bindings.read_text().startswith(BINDINGS))  # theirs kept as it was
        self.assertEqual(self.ours(), [f'o.bind("SUPER + SHIFT + L", "LockIN", {{ tui = "{self.command}", focus = true }})'
                                       "  -- added by LockIN's install.sh"])
        self.assertEqual((self.bindings.parent / "bindings.lua.lockin-backup").read_text(), BINDINGS)
        self.assertIn("reload", self.asked("hyprctl"))
        widget = (self.plugin / "BarWidget.qml").read_text()
        self.assertIn(f'readonly property string lockin: "{self.command}"', widget)
        self.assertNotIn("@LOCKIN@", widget)
        self.assertTrue((self.plugin / "manifest.json").exists() and (self.plugin / "i18n/en.json").exists())
        self.assertIn(f"plugin validate {self.plugin}", self.asked())
        self.assertIn("shell rescanPlugins", self.asked("omarchy-shell"))       # the running shell finds it
        self.assertIn("plugin enable lockin.today --section right", self.asked())  # added by hand: it starts disabled
        for said in ("In the app launcher", "Opens with SUPER + SHIFT + L", "On the bar"):
            self.assertIn(said, r.stdout)

    def test_its_icon_in_the_theme_colours(self):
        self.run_(str(INSTALL))
        for icon_set in ("papercraft", "arcade"):
            drawn = self.home.dir / f".config/omarchy/icons/{icon_set}/lockin.svg.tpl"
            self.assertEqual(drawn.read_text(), (ROOT / f"terminal/omarchy/icons/{icon_set}/lockin.svg.tpl").read_text())
        self.assertEqual((self.home.dir / "icons.log").read_text(), "redraw\n")   # drawn at once, not at the next theme
        self.run_(str(INSTALL), "--no-launcher", "--no-key", "--no-bar")
        self.assertEqual((self.home.dir / "icons.log").read_text(), "redraw\n")   # not without the launcher

    def test_again_keeps_one_key_and_another_key_replaces_it(self):
        self.run_(str(INSTALL))
        self.run_(str(INSTALL))
        self.assertEqual(len(self.ours()), 1)
        r = self.run_(str(INSTALL), "--key", "super+ctrl+t")
        self.assertIn("Opens with SUPER + CTRL + T", r.stdout)
        self.assertEqual(len(self.ours()), 1)
        self.assertIn('"SUPER + CTRL + T"', self.ours()[0])

    def test_its_own_key_isnt_taken_by_itself(self):
        (self.home.dir / "keybindings.txt").write_text(TAKEN + "SUPER SHIFT + L                     → LockIN\n")
        r = self.run_(str(INSTALL))
        self.assertIn("Opens with SUPER + SHIFT + L", r.stdout)

    def test_a_key_thats_taken_is_left_alone(self):
        (self.home.dir / "keybindings.txt").write_text(TAKEN + "SUPER SHIFT + L                     → Something else\n")
        r = self.run_(str(INSTALL))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("SUPER + SHIFT + L is already used: SUPER SHIFT + L → Something else", r.stdout)
        self.assertEqual(self.bindings.read_text(), BINDINGS)
        r = self.run_(str(INSTALL), "--key", "shift + super + a")
        self.assertIn("already used: SUPER SHIFT + A → ChatGPT", r.stdout)
        self.assertEqual(self.bindings.read_text(), BINDINGS)

    def test_on_the_bar_already_it_stays_where_it_was_put(self):
        (self.home.dir / "plugin-list.txt").write_text("lockin.today                     enabled   third-party bar-widget  LockIN\n")
        r = self.run_(str(INSTALL))
        self.assertIn("On the bar", r.stdout)
        self.assertIn("bar put lockin.today", self.asked())
        self.assertFalse(any(a.startswith("plugin enable") for a in self.asked()))

    def test_not_a_key(self):
        for key in ("l", "super+", "meta+l", "super+shift+l+k"):
            r = self.run_(str(INSTALL), "--key", key)
            self.assertIn("isn't a key combination", r.stdout, key)
        self.assertEqual(self.bindings.read_text(), BINDINGS)

    def test_hyprland_refuses_it_and_the_file_goes_back(self):
        (self.home.dir / "hypr-breaks").write_text("bindings.lua:3: something went wrong\n")
        r = self.run_(str(INSTALL))
        self.assertIn("Hyprland didn't take the key, so bindings.lua is as it was. Its error: bindings.lua:3:", r.stdout)
        self.assertEqual(self.bindings.read_text(), BINDINGS)

    def test_each_part_can_be_left_out(self):
        r = self.run_(str(INSTALL), "--no-launcher", "--no-key", "--no-bar")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([a for a in self.asked() if not a.startswith("menu")], [])
        self.assertEqual(self.bindings.read_text(), BINDINGS)
        self.assertFalse(self.plugin.exists())
        self.run_(str(INSTALL))
        r = self.run_(str(INSTALL), "--no-key")
        self.assertIn("A key from an earlier install is still in", r.stdout)

    def test_a_part_that_fails_doesnt_stop_the_rest(self):
        (self.home.dir / "omarchy-fails").write_text("tui install\nplugin enable\n")
        r = self.run_(str(INSTALL))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Couldn't add LockIN to the app launcher", r.stdout)
        self.assertIn("Couldn't put LockIN on the bar", r.stdout)
        self.assertEqual(len(self.ours()), 1)

    def test_asking_in_a_terminal(self):
        import os, pty, select, time
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(str(INSTALL), [str(INSTALL), "--no-timer"], self.home.env())
        out = b""

        def until(text, seconds=10):
            nonlocal out
            end = time.monotonic() + seconds
            while text not in out and time.monotonic() < end:
                if select.select([fd], [], [], 0.2)[0]:
                    try:
                        out += os.read(fd, 4096)
                    except OSError:
                        break
        try:
            until(b"Open LockIN with SUPER + SHIFT + L? [Y/n]")
            os.write(fd, b"n\r")
            until(b"Another key")
            os.write(fd, b"super + shift + a\r")                 # taken: it says so, and asks again
            until(b"already used")
            until(b"Another key")
            os.write(fd, b"super+shift+t\r")
            until(b"Put LockIN on the bar")
            os.write(fd, b"n\r")
            until(b"$$never$$", 2)
        finally:
            os.close(fd)
            os.waitpid(pid, 0)
        self.assertIn('"SUPER + SHIFT + T"', self.ours()[0], out.decode(errors="replace"))
        self.assertFalse(self.plugin.exists())


class NotOmarchy(Base):
    def test_in_the_app_menu_and_a_suggested_key(self):
        r = self.run_(str(INSTALL))
        entry = (self.home.dir / ".local/share/applications/lockin.desktop").read_text()
        self.assertIn(f"Exec={self.command}\n", entry)
        self.assertIn("Terminal=true\n", entry)
        self.assertIn(f"Icon={self.app / 'lockin.png'}\n", entry)
        self.assertIn("super + shift + l is a good choice", r.stdout)
        self.assertFalse((self.home.dir / "omarchy.log").exists())  # Omarchy's commands weren't used
        r = self.run_(str(INSTALL), "--no-launcher", "--no-key")
        self.assertNotIn("keyboard settings", r.stdout)


class OnOmarchyLinked(OnOmarchy):
    """bindings.lua linked from a dotfiles folder: it stays a link, and the folder's file gets the key."""

    def setUp(self):
        super().setUp()
        dotfiles = self.home.dir / "dotfiles"
        dotfiles.mkdir()
        (dotfiles / "bindings.lua").write_text(BINDINGS)
        self.bindings.unlink()
        self.bindings.symlink_to(dotfiles / "bindings.lua")

    def test_still_linked(self):
        self.run_(str(INSTALL))
        self.assertTrue(self.bindings.is_symlink())
        self.assertIn("LockIN", (self.home.dir / "dotfiles/bindings.lua").read_text())
