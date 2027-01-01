"""Run from the repo's folder: python3 -m unittest tests.test_lockin_report

LockIN's version, the latest crash, and the report link."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

import lockin_report as r


def fields(url: str) -> dict:
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)


class Version(Base):
    def test_a_release_is_just_the_number(self):
        self.assertEqual(r.version_text({}), f"LockIN {r.VERSION}")

    def test_a_copy_from_git_says_its_commit(self):
        self.assertEqual(r.version_text({"commit": "acda044", "dirty": False}), f"LockIN {r.VERSION}+acda044")
        self.assertEqual(r.version_text({"commit": "acda044", "dirty": True, "installed": "2027-01-01T14:02"}),
                         f"LockIN {r.VERSION}+acda044 (uncommitted changes, installed 1 Jan 14:02)")

    def test_the_version_is_a_semantic_version(self):
        self.assertRegex(r.VERSION, r"^\d+\.\d+\.\d+$")

    def checkout(self) -> Path:
        if not shutil.which("git"):
            self.skipTest("needs git")
        repo = self.dir / "repo"
        repo.mkdir()
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        (repo / "a.txt").write_text("1")
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "a.txt"], check=True)
        subprocess.run([*git, "commit", "-qm", "one"], check=True)
        return repo

    def test_install_stamps_the_commit_and_whether_it_had_changes(self):
        repo = self.checkout()
        app = self.dir / "app"
        r.stamp(app, checkout=repo)
        info = r.build(app)
        self.assertRegex(info["commit"], r"^[0-9a-f]{7,}$")
        self.assertFalse(info["dirty"])
        self.assertIn("installed", info)

        (repo / "a.txt").write_text("2")                             # a change not committed yet
        r.stamp(app, checkout=repo)
        self.assertTrue(r.build(app)["dirty"])
        (repo / "a.txt").write_text("1")
        (repo / "new.txt").write_text("x")                           # files git doesn't know don't count
        r.stamp(app, checkout=repo)
        self.assertFalse(r.build(app)["dirty"])

    def test_a_copy_installed_without_git_is_a_release(self):
        app = self.dir / "app"
        r.stamp(app, checkout=self.dir)                              # not a checkout
        self.assertEqual(r.build(app), {})
        self.assertEqual(r.version_text(r.build(app)), f"LockIN {r.VERSION}")

    def test_a_damaged_stamp_is_a_release(self):
        (self.dir / "lockin_build.py").write_text("BUILD = {oops")
        self.assertEqual(r.build(self.dir), {})

    def test_a_folder_inside_someone_elses_git_repo_is_not_taken_for_lockins(self):
        self.assertEqual(r.build(self.dir / "app"), {})              # no stamp, and no .git beside it


class Crashes(Base):
    def crash(self):
        try:
            raise ValueError(f"no such file: {Path.home()}/notes.txt")
        except ValueError as e:
            return r.save_crash(self.dir, e, "terminal")

    def test_a_crash_is_kept_without_the_home_folder(self):
        text = self.crash().read_text()
        self.assertIn("ValueError: no such file: ~/notes.txt", text)
        self.assertNotIn(str(Path.home()), text)
        self.assertTrue(text.startswith(f"{r.version_text()} · terminal · "))
        self.assertIn("Traceback", text)

    def test_once_reported_it_isnt_brought_up_again(self):
        self.crash()
        opened = []
        url, ok, had = r.report(self.dir, opener=lambda u: opened.append(u) or True)
        self.assertTrue(ok and had)
        self.assertIn("ValueError", fields(url)["crash"])
        self.assertEqual(r.unreported_crash(self.dir), "")
        self.assertTrue((self.dir / r.REPORTED).exists())
        url, ok, had = r.report(self.dir, opener=lambda u: True)
        self.assertFalse(had)
        self.assertNotIn("crash", fields(url))

    def test_if_the_browser_didnt_open_the_crash_stays_for_next_time(self):
        self.crash()
        _url, ok, had = r.report(self.dir, opener=lambda u: False)
        self.assertFalse(ok)
        self.assertTrue(had)
        self.assertNotEqual(r.unreported_crash(self.dir), "")

    def test_nowhere_to_save_it(self):
        blocked = self.dir / "file"
        blocked.write_text("")
        try:
            raise RuntimeError("x")
        except RuntimeError as e:
            self.assertIsNone(r.save_crash(blocked / "sub", e, "terminal"))


class Link(Base):
    def test_the_form_is_filled_in(self):
        form = fields(r.report_url("Version: LockIN 0.1.0", "LockIN 0.1.0 · terminal · when\nTraceback\nKeyError: 'x'\n"))
        self.assertEqual(form["template"], "bug.yml")
        self.assertEqual(form["system"], "Version: LockIN 0.1.0")
        self.assertEqual(form["title"], "Crash: KeyError: 'x'")
        self.assertIn("Traceback", form["crash"])

    def test_a_long_crash_keeps_its_end_where_the_error_is(self):
        crash = "LockIN 0.1.0 · terminal · when\n" + '  File "x.py", line 1, in f\n    f()\n' * 3000 + "RecursionError: too deep\n"
        url = r.report_url(r.system(), crash)
        self.assertLessEqual(len(url), r.URL_ROOM)
        form = fields(url)
        self.assertTrue(form["crash"].startswith("LockIN 0.1.0 · terminal · when\n…\n"))
        self.assertTrue(form["crash"].endswith("RecursionError: too deep\n"))
        self.assertEqual(form["title"], "Crash: RecursionError: too deep")

    def test_the_form_on_github_has_the_fields_the_link_fills_in(self):
        form = (Path(__file__).resolve().parent.parent / ".github" / "ISSUE_TEMPLATE" / "bug.yml").read_text()
        for field in ("system", "crash"):
            self.assertIn(f"id: {field}\n", form)

    def test_the_system_details_hold_nothing_of_the_users(self):
        text = r.system({"Terminal": "foot"})
        self.assertNotIn(str(Path.home()), text)
        self.assertNotIn(os.environ.get("USER", "\0"), text.replace("Version", ""))
        self.assertIn("Terminal: foot", text)
        self.assertNotIn("Empty:", r.system({"Empty": ""}))

    def test_no_desktop_no_browser(self):
        with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "", "DISPLAY": ""}), \
                mock.patch.object(r.sys, "platform", "linux"), mock.patch.object(r.subprocess, "Popen") as run:
            self.assertFalse(r.open_link("https://example.invalid"))
        run.assert_not_called()

    def linux_desktop(self):
        for p in (mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"}), mock.patch.object(r.sys, "platform", "linux")):
            p.start()
            self.addCleanup(p.stop)

    def test_no_xdg_open(self):
        self.linux_desktop()
        with mock.patch.object(r.subprocess, "Popen", side_effect=FileNotFoundError):
            self.assertFalse(r.open_link("https://example.invalid"))

    def test_a_browser_that_keeps_running_opened_it(self):
        self.linux_desktop()
        slow = mock.Mock(**{"wait.side_effect": r.subprocess.TimeoutExpired("xdg-open", 2)})
        with mock.patch.object(r.subprocess, "Popen", return_value=slow):
            self.assertTrue(r.open_link("https://example.invalid"))


if __name__ == "__main__":
    unittest.main()
