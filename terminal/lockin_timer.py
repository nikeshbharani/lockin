"""LockIN's reminders on Linux: the notifications, and the systemd timer that sends them."""
from __future__ import annotations

import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

from lockin_core import Store, default_data_dir, reminder_text

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "lockin.py"  # what the timer runs: the real file, not whichever `lockin` is first on PATH

POPUP_MS = 15_000  # how long a Medium/Low reminder stays on screen (notification shells may cap this)


def app_icon() -> Path | None:
    """LockIN's icon: next to the installed script, or in the repo's windows/ folder."""
    for p in (HERE / "lockin.png", HERE.parent / "windows" / "lockin.png"):
        if p.is_file():
            return p
    return None


def notify_trouble(text: str) -> None:
    """The timer can't read the tasks, so no reminders come: say so, once a day rather than every minute."""
    told = default_data_dir() / ".trouble-notified"
    today = date.today().isoformat()
    try:
        if told.exists() and told.read_text() == today:
            return
        told.write_text(today)
    except OSError:
        return  # can't remember having said it: better silent than every minute
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "-a", "LockIN", "-u", "critical", "LockIN reminders have stopped", text], check=False)


def notify(store: Store) -> int:
    """Show the reminders that are due. Returns how many were shown: only those count as sent, so one that
    failed is tried again at the next check (within Store.REMIND_WINDOW)."""
    store.refresh_day()
    due, shown = store.due_reminders(), []
    icon = app_icon()
    for t in due:
        title, body = reminder_text(t)
        if shutil.which("notify-send"):
            if t.priority == 1:  # High: urgent, stays until dismissed
                cmd = ["notify-send", "-a", "LockIN", "-u", "critical"]
            else:
                cmd = ["notify-send", "-a", "LockIN", "-u", "normal", "-t", str(POPUP_MS)]
            if icon:
                cmd += ["-i", str(icon)]  # without it the notification shows a letter "L" placeholder
            # "--": what follows is text, even if it starts with a dash ("-5kg goal")
            r = subprocess.run(cmd + ["--", title, body], stderr=subprocess.PIPE, text=True, errors="replace", check=False)
            if r.returncode:
                store.log.report(RuntimeError(f"reminder “{title}” couldn't be shown: {r.stderr.strip()}"))
                continue
        else:
            print(f"\a⏰ {title} ({body})")
        shown.append(t)
    if shown:
        store.mark_reminded(shown)
    return len(shown)


UNIT_DIR = Path.home() / ".config" / "systemd" / "user"
UNITS = ("lockin-notify.service", "lockin-notify.timer")


def systemd_user_available() -> bool:
    """True if this machine runs systemd and a user session manager we can talk to."""
    if not shutil.which("systemctl") or not Path("/run/systemd/system").is_dir():
        return False
    r = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, check=False)
    return r.returncode == 0


def install_timer() -> bool:
    """Run `lockin notify` every minute via a systemd user timer. Returns True if reminders are on."""
    if not systemd_user_available():
        print("Reminders not enabled: no systemd user session (common on WSL, containers, some distros).\n"
              "To get them anyway, run `lockin notify` every minute, e.g. this cron line:\n"
              f"  * * * * * {sys.executable} {SCRIPT} notify")
        return False
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    (UNIT_DIR / "lockin-notify.service").write_text(
        "[Unit]\nDescription=LockIN reminders\n\n[Service]\nType=oneshot\n"
        f"ExecStart={sys.executable} {SCRIPT} notify\n")
    (UNIT_DIR / "lockin-notify.timer").write_text(
        "[Unit]\nDescription=Check LockIN reminders every minute\n\n[Timer]\n"
        "OnCalendar=*:*:00\nPersistent=true\nAccuracySec=5s\n\n[Install]\nWantedBy=timers.target\n")
    subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, check=False)
    r = subprocess.run(["systemctl", "--user", "enable", "--now", "lockin-notify.timer"],
                       capture_output=True, text=True, check=False)
    if r.returncode != 0:
        print("Reminders not enabled: the timer couldn't start (" + (r.stderr.strip() or "unknown error") + ").\n"
              "To retry: systemctl --user enable --now lockin-notify.timer")
        return False
    print("Reminders on: a desktop pop-up when a task is due (checked every minute).\n"
          "To turn them off: lockin remove-timer")
    if not shutil.which("notify-send"):
        print("Note: `notify-send` isn't installed, so pop-ups can't show yet (install libnotify).")
    return True


def reminders_running() -> bool | None:
    """True/False if the reminder timer is/isn't running; None when we can't tell (no systemd —
    the user may run `lockin notify` from cron instead, so don't claim reminders are off)."""
    if not systemd_user_available():
        return None
    r = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "lockin-notify.timer"], check=False)
    return r.returncode == 0


def remove_timer() -> bool:
    """Returns True if reminders were on (and are now off)."""
    if shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "disable", "--now", "lockin-notify.timer"],
                       capture_output=True, check=False)
    removed = False
    for name in UNITS:
        if (UNIT_DIR / name).exists():
            (UNIT_DIR / name).unlink()
            removed = True
    if shutil.which("systemctl"):
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, check=False)
    print("Reminders off.\nTo turn them back on: lockin install-timer" if removed
          else "Reminders were already off.\nTo turn them on: lockin install-timer")
    return removed
