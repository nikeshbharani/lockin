"""End to end: terminal/install.sh, into a throwaway home. Run: python3 -m unittest tests.e2e_install

systemctl is a stand-in that only logs what it's asked, so no real timer is set up."""
import re
import subprocess
import unittest

from tests.terminal_driver import ROOT, Home

INSTALL = ROOT / "terminal" / "install.sh"


class Install(unittest.TestCase):
    def setUp(self):
        self.home = Home(systemd=True)
        self.addCleanup(self.home.cleanup)
        self.app = self.home.data / "app"
        self.command = self.home.dir / ".local" / "bin" / "lockin"

    def run_(self, *args, **kw):
        return subprocess.run(args, env=self.home.env(), capture_output=True, text=True, cwd=kw.get("cwd", "/"))

    def test_install_then_use(self):
        r = self.run_(str(INSTALL))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "")
        want = [p.name for p in (ROOT / "shared").glob("lockin_*.py")] + ["lockin.png"]
        want += [p.name for p in (ROOT / "terminal").glob("lockin*.py")]
        self.assertEqual(sorted(p.name for p in self.app.iterdir() if p.name != "__pycache__"), sorted(want))
        self.assertTrue(self.command.is_symlink())
        r = self.run_(str(self.command), "add", "From anywhere", cwd=str(self.home.dir))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("From anywhere", self.run_(str(self.command), "ls").stdout)

    def test_the_timer_runs_the_installed_script(self):
        self.run_(str(INSTALL))
        unit = (self.home.dir / ".config/systemd/user/lockin-notify.service").read_text()
        command = re.search(r"ExecStart=(.*)", unit)[1].split()
        self.assertEqual(command[1], str(self.app / "lockin.py"))
        r = self.run_(*command)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("enable --now lockin-notify.timer", (self.home.dir / "systemctl.log").read_text())

    def test_updating_removes_the_old_file_and_keeps_the_tasks(self):
        self.run_(str(INSTALL))
        self.run_(str(self.command), "add", "Kept")
        (self.app / "lockin_history.py").write_text("# the name lockin_db.py had before\n")
        r = self.run_(str(INSTALL))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.app / "lockin_history.py").exists())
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
