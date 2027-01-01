#!/usr/bin/env python3
"""LockIN for the Linux terminal.

  lockin                      open today's board (interactive)
  lockin ls                   print today's tasks
  lockin add "Title" [-p high|med|low] [-t 7:30] [-d tomorrow] [-r]
  lockin done N               tick task number N from `lockin ls`
  lockin upcoming             print tasks scheduled for later days
  lockin mouse [on|off]                  off: LockIN leaves the mouse to the terminal (default: on)
  lockin date-order [auto|dmy|mdy|ymd]   how typed dates like 5/12 are read (default: your region)
  lockin save [FILE]          save a copy of everything to one file (default: a dated one in this folder)
  lockin load FILE            replace everything with a saved copy (asks first; -y doesn't)
  lockin history              print the last 30 days
  lockin routines             list routines
  lockin routine "Title" [--daily|--weekdays|--weekends|--days mon,wed|--on DATE] [-t 7:00] [-p high]
  lockin notify               send due reminders (run by the systemd timer)
  lockin install-timer        turn reminders on (install.sh does this for you)
  lockin remove-timer         turn reminders off
  lockin waybar               one-line JSON for a waybar custom module
  lockin report               report a problem: a GitHub issue with your system details and the last crash
  lockin --version            which LockIN this is
"""
from __future__ import annotations

import argparse
import html
import json
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
for p in (HERE, HERE.parent / "shared"):
    if (p / "lockin_core.py").exists():
        sys.path.insert(0, str(p))
        break

from lockin_board import PRI_SHORT, day_count, day_label, history_summary, open_board  # noqa: E402
from lockin_copy import Exists, here, load_copy, new_name, read_copy, save_copy, short, typed_path  # noqa: E402
from lockin_core import Store, default_data_dir  # noqa: E402
from lockin_dates import ORDER_NAMES, date_example, detect_date_order, parse_time, plan_date, upcoming_heading  # noqa: E402
from lockin_goals import pace_text, step_text  # noqa: E402
from lockin_db import Damaged, NewerVersion, StorageError  # noqa: E402
from lockin_report import report, save_crash, system, unreported_crash, version_text  # noqa: E402
from lockin_settings import terminal_details  # noqa: E402
from lockin_timer import (UNIT_DIR, install_timer, notify, notify_trouble, remove_timer,  # noqa: E402
                          reminders_running)

PRI_ARG = {"high": 1, "h": 1, "1": 1, "medium": 2, "med": 2, "m": 2, "2": 2, "low": 3, "l": 3, "3": 3}


def print_today(store: Store) -> None:
    tasks = store.today_tasks()
    today = date.today()
    tty = sys.stdout.isatty()
    c = (lambda code, s: f"\033[{code}m{s}\033[0m") if tty else (lambda code, s: s)
    print(c("1;35", "LockIN") + " · " + today.strftime("%A %d %B") +
          c("2", f"   sorted by {store.settings.get('sort', 'priority')}"))
    if not tasks:
        print(c("2", "  Nothing on today."))
    pc = {1: "1;31", 2: "1;33", 3: "1;36"}
    names = store.goal_names()
    for i, t in enumerate(tasks, 1):
        box = c("32", "[✓]") if t.done else "[ ]"
        extra = []
        if t.time:
            extra.append(t.time)
        if t.routine_id:
            extra.append("⟳")
        if t.goal_id:
            extra.append(f"◎ {names.get(t.goal_id, '')}".rstrip())
        if t.date < today.isoformat() and not t.done:
            extra.append(c("31", "overdue"))
        title = c("2", t.title) if t.done else t.title
        print(f"{i:>3}. {box} {c(pc[t.priority], PRI_SHORT[t.priority])} {title}  {c('2', ' '.join(extra))}")
    n = len(store.upcoming_tasks(today))
    if n:
        print(c("2", f"  {n} coming up on later days: lockin upcoming"))


def print_date_order(store: Store) -> None:
    order = store.date_order
    detected, where = detect_date_order()
    set_by = "your setting" if store.settings.get("date_order") else where
    print(f"Dates are read {ORDER_NAMES[order]}: {date_example(order)} is 25 Dec, "
          f"{date_example(order, year=True)} with the year (from {set_by}).")
    if store.settings.get("date_order"):
        print(f"Without that setting it would be {ORDER_NAMES[detected]}, from {where}. "
              "`lockin date-order auto` goes back to it.")
    else:
        print("Change it with: lockin date-order dmy | mdy | ymd")


def print_upcoming(store: Store) -> None:
    today = date.today()
    days = store.upcoming(today)
    tty = sys.stdout.isatty()
    c = (lambda code, s: f"\033[{code}m{s}\033[0m") if tty else (lambda code, s: s)
    print(c("1;35", "LockIN") + " · upcoming")
    if not days:
        print(c("2", "  Nothing scheduled. Add one with: lockin add \"Title\" -d tomorrow"))
    pc = {1: "1;31", 2: "1;33", 3: "1;36"}
    names = store.goal_names()
    for iso, tasks in days:
        name, how = upcoming_heading(iso, today)
        print("\n" + c("1;35", name) + (c("2", f"  {how}") if how else ""))
        for t in tasks:
            extra = " ".join(x for x in (t.time, "◷" if t.remind and t.time else None, "⟳" if t.routine_id else None,
                                     f"◎ {names.get(t.goal_id, '')}" if t.goal_id else None) if x)
            box = c("32", "[✓]") if t.done else "[ ]"
            print(f"  {box} {c(pc[t.priority], PRI_SHORT[t.priority])} {t.title}  {c('2', extra)}".rstrip())


def print_history(store: Store) -> None:
    today = date.today()
    days = store.history(today)
    tty = sys.stdout.isatty()
    c = (lambda code, s: f"\033[{code}m{s}\033[0m") if tty else (lambda code, s: s)
    print(c("1;35", "LockIN") + " · history   " + c("2", history_summary(days, store.streak(today))))
    if not any(r.entries for r in days):
        print(c("2", "  Nothing here yet: finished tasks will show up by day."))
    pc = {1: "1;31", 2: "1;33", 3: "1;36"}
    names = store.goal_names()
    for rec in days:
        if not rec.entries and not rec.today:
            continue
        print("\n" + c("1;35", day_label(rec.day, today)) + c("2", f"  {day_count(rec)}"))
        for e in rec.entries:
            extra = " ".join(x for x in (e.time, "⟳" if e.routine else None,
                                         f"◎ {names.get(e.goal_id, '')}" if e.goal_id else None) if x)
            if e.outcome == "done":
                print(f"  {c('32', '[✓]')} {c(pc[e.priority], PRI_SHORT[e.priority])} {e.title}  {c('2', extra)}")
            else:
                mark, label = ("[✗]", "missed") if e.outcome == "missed" else ("[→]", "carried")
                print(c("2", f"  {mark} {PRI_SHORT[e.priority]} {e.title}  {label}  {extra}".rstrip()))


def print_goals(store: Store) -> None:
    v = store.goal_view()
    if not v.goals:
        print("No goals yet. Add one on the Goals tab: lockin, then 3")
    for g in v.goals:
        p = v.progress(g)
        print(f"◎ {g.title}  " + " · ".join(x for x in (f"{p.done} of {p.total}" if p.total else "", pace_text(g, p, v.today)) if x))
        s = v.current(g)
        if s:
            print(f"    Next: {s.title}  ({step_text(v, s)})")


def waybar(store: Store) -> None:
    store.refresh_day()
    tasks = store.today_tasks()
    left, late, _ = store.board()  # (the long overdue ones are only in the tooltip)
    nxt = next(iter(left), None)
    done, planned = store.progress()
    text = f"🔒 {done}/{planned}" + (f" · {nxt.title[:24]}" if nxt else "")
    tip = "\n".join(f"{'✓' if t.done else '•'} {t.time or '     '}  {t.title}"
                    + ("  (long overdue)" if late and t in late.tasks else "") for t in tasks) or "Nothing today"
    text, tip = html.escape(text, quote=False), html.escape(tip, quote=False)  # Waybar reads both as Pango markup
    print(json.dumps({"text": text, "tooltip": tip, "class": "done" if not left else "pending"}))


def bar(store: Store) -> None:
    """Today's tasks as JSON, for a bar widget (the Omarchy plugin): what's to do first, then the long overdue ones,
    then what's done. `done` and `planned` count as the board's top bar does."""
    store.refresh_day()
    todo, late, done = store.board()
    shown, planned = store.progress()
    row = lambda t, long: {"id": t.id, "title": t.title, "time": t.time, "done": t.done, "long_overdue": long,  # noqa: E731
                           "priority": t.priority}
    tasks = [row(t, False) for t in todo] + [row(t, True) for t in (late.tasks if late else [])] + [row(t, False) for t in done]
    print(json.dumps({"done": shown, "planned": planned, "tasks": tasks}, ensure_ascii=False))


def ask(question: str) -> bool:
    try:
        return input(f"{question} (y/n) ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def save(store: Store, file: str | None) -> None:
    path = typed_path(file) if file else new_name(Path.cwd())
    try:
        done = save_copy(store, path)
    except Exists as e:
        if not sys.stdin.isatty():
            raise
        if not ask(f"{e}. Replace it?"):
            sys.exit("Nothing was saved.")
        done = save_copy(store, path, replace=True)
    print(f"Saved to {short(done)}")


def load(store: Store, file: str, yes: bool) -> None:
    copy, now = read_copy(store, typed_path(file)), here(store)
    if not yes:
        print(f"Here now:  {now.what}, {f'last used {now.last}' if now.last else 'never used'}\n"
              f"The copy:  {copy.what}, {f'last used {copy.last}' if copy.last else 'never used'}")
        if not sys.stdin.isatty():
            sys.exit("Nothing was changed. Add -y to load it without being asked.")
        if not ask("Replace everything here with the copy?"):
            sys.exit("Nothing was changed.")
    kept = load_copy(store, copy.path)
    print(f"Loaded {copy.what}" + (f"\nWhat was here is kept in {short(kept)}" if kept else ""))


def parse_days(text: str) -> list[int]:
    """'mon,wed,fri' -> [0, 2, 4]. Longer names work too: 'Monday', 'tues', 'sundays'."""
    names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    days = set()
    for part in text.lower().split(","):
        if not part.strip():
            continue
        word = part.strip().rstrip("s")  # tues, sundays
        day = next((i for i, n in enumerate(names) if len(word) >= 3 and n.startswith(word)), None)
        if day is None:
            raise ValueError(f"Can't read day '{part.strip()}'. Use days like mon,wed,fri")
        days.add(day)
    if not days:
        raise ValueError("Pick at least one day. Use days like mon,wed,fri")
    return sorted(days)


class Version(argparse.Action):
    """--version, worked out only when asked for (a copy run from git asks git)."""
    def __init__(self, option_strings, dest, **kw):
        super().__init__(option_strings, dest, nargs=0, help="say which LockIN this is")

    def __call__(self, parser, namespace, values, option_string=None):
        print(version_text())
        parser.exit()


def settings_or_none() -> dict:
    """The settings, for a report; {} if the tasks can't be read (a report is still worth sending then)."""
    try:
        return Store(source="cli").settings
    except Exception:  # noqa: BLE001 (whatever is wrong, the report goes ahead)
        return {}


def print_report() -> None:
    data = default_data_dir()
    crash = unreported_crash(data)
    details = terminal_details(settings_or_none())
    url, opened, _ = report(data, details)
    print("Your report. Nothing is sent until you send it on GitHub.\n")
    print(system(details))
    if crash:
        print(f"\nThe last crash is in it too ({crash.splitlines()[0].rsplit(' · ', 1)[-1]}).")
    print("\nOpened in your browser." if opened else f"\nOpen this link to report it:\n{url}")


def crashed(e: Exception, cmd: str | None) -> None:
    """Something LockIN didn't expect: keep the details, and offer to report them. The terminal is back to
    normal by now (curses puts it back on the way out)."""
    data = default_data_dir()
    saved = save_crash(data, e, "terminal" + (f", lockin {cmd}" if cmd else ""))
    print(f"LockIN crashed, sorry ({type(e).__name__}). " + ("Details saved." if saved else "The details couldn't be saved."),
          file=sys.stderr)
    if cmd == "notify":  # the reminder timer: nobody is watching this terminal
        notify_trouble("LockIN's reminders hit a problem. Run `lockin report` to report it.")
    elif saved and sys.stdin.isatty() and sys.stderr.isatty():
        try:
            yes = input("Report it now? It opens a GitHub issue you can read before sending. [y/N] ")
        except (EOFError, KeyboardInterrupt):
            yes = ""
        if yes.strip().lower() in ("y", "yes"):
            url, opened, _ = report(data, terminal_details(settings_or_none()))
            print("Opened in your browser." if opened else f"Open this link to report it:\n{url}", file=sys.stderr)
    elif saved:
        print("Run `lockin report` to report it.", file=sys.stderr)
    sys.exit(1)


def main(argv=None) -> None:
    cmd = None
    try:
        args = parse(argv)
        cmd = args.cmd
        start(args)
    except Exception as e:  # noqa: BLE001 (a crash: anything not expected)
        crashed(e, cmd)


def parse(argv=None):
    ap = argparse.ArgumentParser(prog="lockin", description="LockIN: today's tasks and routines.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="Run with no arguments for the interactive board.")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("ls", help="print today's tasks")
    a = sub.add_parser("add", help="add a task")
    a.add_argument("title", nargs="+")
    a.add_argument("-p", "--priority", default="med", choices=sorted(PRI_ARG))
    a.add_argument("-t", "--time")
    a.add_argument("-d", "--date", default="today")
    a.add_argument("-r", "--remind", action="store_true")
    d = sub.add_parser("done", help="tick (or untick) task N from `lockin ls`")
    d.add_argument("n", type=int, nargs="?")
    d.add_argument("--id", help="the task's id instead of its number (as `lockin bar` gives it)")
    sub.add_parser("history", help="print what you finished in the last 30 days")
    sub.add_parser("upcoming", help="print tasks scheduled for later days")
    do = sub.add_parser("date-order", help="how typed dates like 5/12 are read: auto (your region), dmy, mdy or ymd")
    do.add_argument("order", nargs="?", choices=["auto", "dmy", "mdy", "ymd"])
    mo = sub.add_parser("mouse", help="whether the board takes clicks (on), or leaves the mouse to the terminal (off)")
    mo.add_argument("state", nargs="?", choices=["on", "off"])
    sv = sub.add_parser("save", help="save a copy of everything to one file")
    sv.add_argument("file", nargs="?", help="the file, or a folder for it (default: a dated file in this folder)")
    ld = sub.add_parser("load", help="replace everything with a saved copy")
    ld.add_argument("file")
    ld.add_argument("-y", "--yes", action="store_true", help="don't ask first")
    sub.add_parser("routines", help="list routines")
    sub.add_parser("goals", help="list goals: how far each is, and its next step")
    r = sub.add_parser("routine", help="add a routine")
    r.add_argument("title", nargs="+")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--daily", action="store_const", dest="repeat", const="daily")
    g.add_argument("--weekdays", action="store_const", dest="repeat", const="weekdays")
    g.add_argument("--weekends", action="store_const", dest="repeat", const="weekends")
    g.add_argument("--days", help="e.g. mon,wed,fri")
    g.add_argument("--on", help="one specific date")
    r.add_argument("-t", "--time")
    r.add_argument("-p", "--priority", default="med", choices=sorted(PRI_ARG))
    r.add_argument("--no-remind", action="store_true")
    sub.add_parser("notify", help="send due reminders (for cron/systemd)")
    sub.add_parser("install-timer", help="turn reminders on (systemd user timer, done by install.sh)")
    sub.add_parser("remove-timer", help="turn reminders off")
    sub.add_parser("waybar", help="JSON status for a waybar custom module")
    sub.add_parser("bar", help="today's tasks as JSON, for a bar widget (the Omarchy plugin)")
    sub.add_parser("report", help="report a problem: opens a GitHub issue with your system details and the last crash")
    x = sub.add_parser("export", help="write out the whole database (lockin.db) as JSON or CSV")
    x.add_argument("--year", type=int, help="only this year's events and board days")
    x.add_argument("--csv", metavar="FOLDER", type=Path, help="one CSV file per table in FOLDER (default: JSON to stdout)")
    ap.add_argument("--version", action=Version)
    return ap.parse_args(argv)


def start(args) -> None:
    if args.cmd == "report":
        return print_report()
    if args.cmd is None and sys.stdout.isatty() and sys.stdin.isatty():
        try:
            return open_board()
        except StorageError as e:
            sys.exit(str(e))
    try:
        run_command(args)
    except Damaged as e:
        if args.cmd == "notify":
            notify_trouble(f"Couldn't load your tasks: {e}. Open LockIN to fix it.")
        sys.exit(f"Couldn't load your tasks: {e}. Run `lockin` to fix it.")
    except StorageError as e:
        if args.cmd == "notify" and isinstance(e, NewerVersion):
            notify_trouble(str(e))
        sys.exit(str(e))


def run_command(args) -> None:
    store = Store(source="timer" if args.cmd == "notify" else "cli")
    if store.log.notice:
        print(store.log.notice, file=sys.stderr)
    was_on = args.cmd == "install-timer" and reminders_running()  # re-running install.sh isn't "turned on"
    try:
        if args.cmd is None:
            store.refresh_day()
            print_today(store)
        elif args.cmd == "ls":
            store.refresh_day()
            print_today(store)
        elif args.cmd == "add":
            tm = parse_time(args.time) if args.time else None
            t = store.add_task(" ".join(args.title), priority=PRI_ARG[args.priority], time=tm,
                               date=plan_date(args.date, order=store.date_order), remind=args.remind and bool(tm))
            when = "today" if t.date == date.today().isoformat() else upcoming_heading(t.date)[0].split(" · ")[-1]
            print(f"Added: {t.title} ({when}{' ' + t.time if t.time else ''})")
        elif args.cmd == "done":
            store.refresh_day()
            tasks = store.today_tasks()
            if args.id is not None:
                t = next((t for t in tasks if t.id == args.id), None)
                if t is None:
                    sys.exit("No such task on today's board. Run `lockin ls` to see them.")
            elif args.n is None:
                sys.exit("Which task? `lockin done N`, with N from `lockin ls`.")
            elif not 1 <= args.n <= len(tasks):
                sys.exit(f"No task {args.n}. Run `lockin ls` to see numbers.")
            else:
                t = tasks[args.n - 1]
            was_done = t.done
            store.toggle(t.id)
            print(f"{'Not done' if was_done else 'Done'}: {t.title}")
        elif args.cmd == "history":
            print_history(store)
        elif args.cmd == "save":
            save(store, args.file)
        elif args.cmd == "load":
            load(store, args.file, args.yes)
        elif args.cmd == "mouse":
            if args.state:
                store.set_setting("mouse", False if args.state == "off" else None)
            print("The mouse is off: dragging selects text, and only keys work the board." if store.settings.get("mouse") is False
                  else "The mouse is on. Hold Shift to select text. Turn it off with: lockin mouse off")
        elif args.cmd == "date-order":
            if args.order:
                store.set_date_order(args.order)
            print_date_order(store)
        elif args.cmd == "upcoming":
            store.refresh_day()
            print_upcoming(store)
        elif args.cmd == "goals":
            store.refresh_day()
            print_goals(store)
        elif args.cmd == "routines":
            if not store.routines:
                print("No routines yet. Example: lockin routine \"One LeetCode problem\" --daily -t 7:00")
            for rt in store.sorted_routines():
                print(f"{'●' if rt.active else '○'} {PRI_SHORT[rt.priority]} {rt.title}  —  {rt.describe()}")
        elif args.cmd == "routine":
            tm = parse_time(args.time) if args.time else None
            kw = dict(repeat=args.repeat or "daily", priority=PRI_ARG[args.priority],
                      time=tm, remind=not args.no_remind and bool(tm))  # no time, nothing to remind at
            if args.days is not None:
                kw["repeat"], kw["days"] = "days", parse_days(args.days)
            if args.on is not None:
                if not args.on.strip():
                    raise ValueError("Pick a date for a one-date routine")
                kw["repeat"], kw["date"] = "once", plan_date(args.on, order=store.date_order)
            rt = store.add_routine(" ".join(args.title), **kw)
            print(f"Routine saved: {rt.title} — {rt.describe()}")
            timer = UNIT_DIR / "lockin-notify.timer"
            if rt.remind and rt.time and not timer.exists():
                print("Tip: reminders aren't on yet. Run `lockin install-timer` so they pop up.")
        elif args.cmd == "notify":
            notify(store)
        elif args.cmd == "install-timer":
            on = install_timer()
            if on and not was_on:
                store.record("settings", "reminders", "reminders_on")
            sys.exit(0 if on else 1)
        elif args.cmd == "remove-timer":
            if remove_timer():
                store.record("settings", "reminders", "reminders_off")
        elif args.cmd == "export":
            if args.csv:
                for p in store.log.export_csv(args.csv, args.year):
                    print(p)
            else:
                json.dump(store.log.export(args.year), sys.stdout, indent=2, ensure_ascii=False)
                print()
        elif args.cmd == "bar":
            bar(store)
        elif args.cmd == "waybar":
            waybar(store)
    except ValueError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
