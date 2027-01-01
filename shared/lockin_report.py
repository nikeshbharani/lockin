"""LockIN's version, and reporting a problem: the latest crash kept in a file, and a GitHub issue filled in with it.

Nothing leaves the computer by itself: a report is a GitHub page the user reads, and sends, or doesn't.

The version is VERSION, raised only for a release. A copy installed from a git checkout also says which commit it
was, so repeated installs while testing can be told apart: install.sh writes that into lockin_build.py
(`python3 lockin_report.py stamp FOLDER`), and when there's no such file, a copy run from the checkout asks git.
"""
from __future__ import annotations

import ast
import os
import platform
import subprocess
import sys
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

VERSION = "0.1.0"
REPO = "https://github.com/nikeshbharani/lockin"
CRASH = "crash.txt"                 # the latest crash, not reported yet
REPORTED = "crash-reported.txt"     # ... and once a report with it was opened
URL_ROOM = 7000                     # browsers and GitHub take links of about 8,000 characters

HERE = Path(__file__).resolve().parent


# ---------- the version ----------
def git_build(folder: Path) -> dict | None:
    """The commit a checkout is on, and whether it has changes not committed yet; None if it isn't one."""
    def git(*args):
        return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, timeout=5, check=True).stdout
    try:
        commit = git("rev-parse", "--short", "HEAD").strip()
        dirty = bool(git("status", "--porcelain", "--untracked-files=no").strip())
    except (OSError, subprocess.SubprocessError):
        return None
    return {"commit": commit, "dirty": dirty} if commit else None


def build(here: Path = HERE) -> dict:
    """{} for a release; for a copy from a git checkout {"commit", "dirty"} and, if installed, "installed"."""
    stamp = here / "lockin_build.py"
    if stamp.exists():
        try:
            text = stamp.read_text(encoding="utf-8")
            found = ast.literal_eval(text.split("BUILD = ", 1)[1].strip())
        except (OSError, UnicodeDecodeError, IndexError, SyntaxError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}
    try:  # PyInstaller's single file keeps the stamp beside the code it unpacks
        import lockin_build  # type: ignore
        return dict(lockin_build.BUILD)
    except ImportError:
        pass
    if (here.parent / ".git").exists():  # run from the checkout itself
        return git_build(here.parent) or {}
    return {}


def version_text(info: dict | None = None) -> str:
    """'LockIN 0.1.0', or for a copy from git 'LockIN 0.1.0+acda044 (uncommitted changes, installed 1 Jan 14:02)'."""
    info = build() if info is None else info
    if not info.get("commit"):
        return f"LockIN {VERSION}"
    notes = []
    if info.get("dirty"):
        notes.append("uncommitted changes")
    if info.get("installed"):
        try:
            when = datetime.fromisoformat(info["installed"])
            notes.append(f"installed {when.day} {when:%b %H:%M}")
        except ValueError:
            pass
    return f"LockIN {VERSION}+{info['commit']}" + (f" ({', '.join(notes)})" if notes else "")


def stamp(folder: Path, checkout: Path = HERE.parent) -> Path:
    """Writes lockin_build.py into an installed copy: the checkout's commit, or nothing for a release."""
    info = git_build(checkout)
    if info:
        info["installed"] = datetime.now().isoformat(timespec="minutes")
    path = Path(folder) / "lockin_build.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'"""Written by install.sh: which build of LockIN this is."""\nBUILD = {info or {}!r}\n', encoding="utf-8")
    return path


# ---------- crashes ----------
def private(text: str) -> str:
    """The home folder's path (with the user's name in it) as ~."""
    home = str(Path.home())
    return text.replace(home, "~") if len(home) > 1 else text


def save_crash(data_dir: Path, e: BaseException, app: str) -> Path | None:
    """Keeps what went wrong in crash.txt, for the next report. None if even that can't be written."""
    lines = traceback.format_exception(type(e), e, e.__traceback__)
    text = (f"{version_text()} · {app} · {datetime.now():%Y-%m-%d %H:%M}\n"
            + private("".join(lines)).rstrip() + "\n")
    path = Path(data_dir) / CRASH
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError:
        return None
    return path


def unreported_crash(data_dir: Path) -> str:
    try:
        return (Path(data_dir) / CRASH).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def reported(data_dir: Path) -> None:
    """The crash went into a report: the next report won't bring it up again."""
    try:
        (Path(data_dir) / CRASH).replace(Path(data_dir) / REPORTED)
    except OSError:
        pass


# ---------- the report ----------
def system(extra: dict | None = None) -> str:
    """What helps to find a problem, and nothing of the user's own: no tasks, names or paths."""
    rows = {
        "Version": version_text(),
        "System": f"{platform.system()} {platform.release()}" + (f" ({distro()})" if distro() else ""),
        "Python": platform.python_version(),
    }
    rows.update(extra or {})
    return "\n".join(f"{k}: {v}" for k, v in rows.items() if v not in (None, ""))


def distro() -> str:
    try:
        return platform.freedesktop_os_release().get("PRETTY_NAME", "")
    except (OSError, AttributeError):
        return ""


def short_crash(crash: str, room: int) -> str:
    """The crash's first line (version, when) and as much of its end, where the error is, as there's room for."""
    if len(crash) <= room:
        return crash
    first, _, rest = crash.partition("\n")
    keep = rest[-(room - len(first) - 10):]
    return f"{first}\n…\n{keep[keep.find(chr(10)) + 1:]}"


def report_url(details: str, crash: str = "") -> str:
    """A new GitHub issue on the bug form, the system details (and the crash) filled in."""
    fields = {"template": "bug.yml", "system": details}
    if crash:
        fields["title"] = "Crash: " + crash.rstrip().splitlines()[-1][:80]
    base = len(f"{REPO}/issues/new?" + urlencode(fields)) + len("&crash=")
    if crash:
        room, text = URL_ROOM - base, crash
        while room > 200:
            text = short_crash(crash, room)
            if base + len(urlencode({"c": text})) - 2 <= URL_ROOM:
                break
            room -= 400
        fields["crash"] = text
    return f"{REPO}/issues/new?" + urlencode(fields)


def open_link(url: str) -> bool:
    """Opens the link in the browser, without the browser writing over the terminal. False if it couldn't."""
    if sys.platform.startswith("linux") and not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return False  # over SSH, say: there's no browser to open
    if sys.platform.startswith("linux"):
        try:
            opener = subprocess.Popen(["xdg-open", url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            return False
        try:  # xdg-open hands the link over and ends; one that fails found no browser
            return opener.wait(timeout=2) == 0
        except subprocess.TimeoutExpired:
            return True  # still going: it runs the browser itself
    try:
        return webbrowser.open(url)
    except webbrowser.Error:
        return False


def report(data_dir: Path, extra: dict | None = None, opener=open_link) -> tuple[str, bool, bool]:
    """Opens a report: (its link, whether the browser opened, whether the latest crash is in it)."""
    crash = unreported_crash(data_dir)
    url = report_url(system(extra), crash)
    opened = opener(url)
    if opened and crash:
        reported(data_dir)
    return url, opened, bool(crash)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "stamp":
        stamp(Path(sys.argv[2]))
    else:
        sys.exit("usage: lockin_report.py stamp FOLDER")
