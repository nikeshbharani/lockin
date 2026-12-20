"""LockIN core: data model, storage, routine scheduling and sorting.

Shared by the Linux terminal app and the Windows desktop app.
Everything is saved in one SQLite database, lockin.db (see lockin_history.py).
Pure standard library.
"""
from __future__ import annotations

import calendar
import functools
import json
import locale
import os
import re
import sqlite3
import sys
import unicodedata
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from lockin_history import DB_NAME, KEEP_DONE_DAYS, HistoryLog

PRIORITIES = {1: "High", 2: "Medium", 3: "Low"}
REPEATS = ["daily", "weekdays", "weekends", "days", "once"]
REPEAT_LABELS = {
    "daily": "Every day",
    "weekdays": "Weekdays (Mon-Fri)",
    "weekends": "Weekends (Sat-Sun)",
    "days": "Chosen days",
    "once": "One date",
}
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
SORT_MODES = ["priority", "time"]


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def today_str(d: date | None = None) -> str:
    return (d or date.today()).isoformat()


def parse_time(text: str) -> str | None:
    """Accept '7', '7:30', '0730', '19:05', '7pm', '7:30am'. Returns 'HH:MM' or None."""
    t = text.strip().lower().replace(" ", "").replace(".", ":")
    if not t:
        return None
    suffix = None
    if t.endswith(("am", "pm")):
        suffix, t = t[-2:], t[:-2]
    if ":" in t:
        h, _, m = t.partition(":")
    elif len(t) in (3, 4) and t.isdigit():
        h, m = t[:-2], t[-2:]
    else:
        h, m = t, "0"
    if not (h.isdigit() and m.isdigit()):
        raise ValueError(f"Can't read time '{text}'. Try 7:30 or 19:30")
    hh, mm = int(h), int(m)
    if suffix:
        if not 1 <= hh <= 12:
            raise ValueError(f"Can't read time '{text}'")
        hh = hh % 12 + (12 if suffix == "pm" else 0)
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(f"Can't read time '{text}'. Try 7:30 or 19:30")
    return f"{hh:02d}:{mm:02d}"


# ---------- date order: is 5/12 the 5th of December or May 12th? ----------
# dmy: day first (India, UK, most of the world), mdy: month first (US), ymd: year first (Japan, China, Korea...;
# there a date without a year is written month first: 12/5 is 5 Dec). LockIN follows the computer's region
# setting unless the "date_order" setting says otherwise. Shown dates always name the month ("Tue 15 Dec"),
# so only what's typed depends on it.
DATE_ORDERS = ("dmy", "mdy", "ymd")
ORDER_NAMES = {"dmy": "day first", "mdy": "month first", "ymd": "year first"}
# when the region's own format can't be looked up: countries that write the month first, or the year first
_MDY_COUNTRIES = {"US", "PR", "PH", "FM", "MH", "PW", "BZ", "GU", "AS", "VI", "MP", "UM"}
_YMD_COUNTRIES = {"CN", "JP", "KR", "KP", "TW", "HU", "LT", "MN", "IR", "BT"}


def _order_of(pattern: str) -> str | None:
    """'%m/%d/%Y' or 'M/d/yyyy' (Windows) -> 'mdy'. None if the pattern doesn't have all three."""
    p = pattern.replace("%-", "%")
    marks = {"d": ("%d", "%e"), "m": ("%m", "%b", "%B", "%h"), "y": ("%y", "%Y", "%C")} if "%" in p else \
            {"d": ("d",), "m": ("M",), "y": ("y",)}
    pos = {k: min((p.find(x) for x in xs if x in p), default=-1) for k, xs in marks.items()}
    if min(pos.values()) < 0:
        return None
    order = "".join(sorted(pos, key=pos.get))
    return order if order in DATE_ORDERS else None


def _region_name() -> str:
    """The POSIX locale whose dates apply: LC_ALL, else LC_TIME, else LANG ('en_US.UTF-8'), or ''."""
    for var in ("LC_ALL", "LC_TIME", "LANG"):
        if os.environ.get(var):
            return os.environ[var]
    return ""


@functools.lru_cache(maxsize=None)
def detect_date_order() -> tuple[str, str]:
    """(order, where it came from) for this computer's region. Day first when there's no region at all."""
    if sys.platform == "win32":
        try:  # the short date format in Settings > Time & language > Region, e.g. 'dd-MM-yyyy' or 'M/d/yyyy'
            import ctypes
            buf = ctypes.create_unicode_buffer(100)
            if ctypes.windll.kernel32.GetLocaleInfoEx(None, 0x1F, buf, 100):  # LOCALE_SSHORTDATE, user default
                order = _order_of(buf.value)
                if order:
                    return order, f"your Windows region format, {buf.value}"
        except Exception:  # noqa: BLE001
            pass
        return "dmy", "the default, as the Windows region format wasn't found"
    name = _region_name()
    base = name.split(".")[0].split("@")[0]
    if base in ("", "C", "POSIX"):  # no region chosen: C's own format is US-style, but that says nothing about you
        return "dmy", "the default, as no region is set"
    fmt = None
    try:  # the region's own date format, if that locale is installed
        old = locale.setlocale(locale.LC_TIME)
        try:
            locale.setlocale(locale.LC_TIME, name)
            fmt = locale.nl_langinfo(locale.D_FMT)
        finally:
            locale.setlocale(locale.LC_TIME, old)
    except (locale.Error, AttributeError, ValueError):
        pass
    order = _order_of(fmt) if fmt else None
    if order:
        return order, f"your region, {name}"
    country = base.split("_")[1].upper() if "_" in base else ""
    order = "mdy" if country in _MDY_COUNTRIES else "ymd" if country in _YMD_COUNTRIES else "dmy"
    return order, f"your region, {name}"


def date_order(setting: str | None = None) -> str:
    """The order to read typed dates in: the setting if it's one of DATE_ORDERS, else the region's."""
    return setting if setting in DATE_ORDERS else detect_date_order()[0]


def date_example(order: str, year: bool = False) -> str:
    """25 Dec typed the way `order` reads it: '25/12', '12/25', or with the year '2026/12/25'."""
    if year:
        return {"dmy": "25/12/2026", "mdy": "12/25/2026", "ymd": "2026/12/25"}[order]
    return "25/12" if order == "dmy" else "12/25"


def _numeric(d: int, m: int, order: str, y: int | None = None) -> str:
    if y is None:
        return f"{d}/{m}" if order == "dmy" else f"{m}/{d}"
    return {"dmy": f"{d}/{m}/{y}", "mdy": f"{m}/{d}/{y}", "ymd": f"{y}/{m}/{d}"}[order]


def parse_date(text: str, base: date | None = None, order: str = "dmy") -> str:
    """Accept 'today', 'tomorrow', 'YYYY-MM-DD', a day and month ('25/12', or '12/25' when `order` is month or
    year first) with or without a year, '+3' (days from now) and weekday names. The apps pass the user's
    order (Store.date_order); 'dmy' is only the default for code that doesn't say."""
    if order not in DATE_ORDERS:
        order = "dmy"
    try:
        return _parse_date(text, base or date.today(), order)
    except OverflowError:  # '+99999999', or 'tomorrow' on a clock stuck at 9999-12-31: past the last date
        raise ValueError(f"'{text}' is too far ahead") from None


def _parse_date(text: str, base: date, order: str) -> str:
    t = text.strip().lower()
    if t in ("", "today", "t"):
        return base.isoformat()
    if t in ("tomorrow", "tmr", "tm"):
        return (base + timedelta(days=1)).isoformat()
    if t.startswith("+") and t[1:].isdigit():
        return (base + timedelta(days=int(t[1:]))).isoformat()
    for i, n in enumerate(DAY_NAMES):
        if t[:3] == n.lower():
            ahead = (i - base.weekday()) % 7 or 7
            return (base + timedelta(days=ahead)).isoformat()
    try:
        return date.fromisoformat(t).isoformat()
    except ValueError:
        pass
    for sep in ("/", "-", "."):
        parts = t.split(sep)
        if len(parts) in (2, 3) and all(p.isdigit() for p in parts):
            n = [int(p) for p in parts]
            if len(n) == 3 and len(parts[0]) == 4:  # '2026/12/25': a 4-digit year first is clear in any order
                y, m, d = n
            elif len(n) == 3:
                y, m, d = (n[0], n[1], n[2]) if order == "ymd" else \
                          (n[2], n[0], n[1]) if order == "mdy" else (n[2], n[1], n[0])
            else:  # no year: month first unless the order is day first
                (d, m), y = (n if order == "dmy" else n[::-1]), base.year
            if y < 100:
                y += 2000
            try:
                res = date(y, m, d)
            except ValueError:
                if (d, m) == (29, 2) and 1 <= y <= 9999:
                    leap = next((k for k in range(y + 1, y + 9) if calendar.isleap(k)), y + 4)
                    raise ValueError(f"There's no 29 Feb in {y}. Next one: {_numeric(29, 2, order, leap)}") from None
                break
            if len(parts) == 2:
                res = _nearest_day_month(d, m, base, order)
            return res.isoformat()
    raise ValueError(f"Can't read date '{text}'. Try {date_example(order)}, tomorrow or fri")


def parse_past_date(text: str, today: date | None = None, order: str = "dmy") -> str:
    """The day something was finished: like parse_date, but looking back. '' and 'yesterday', 'today', '-5' (days
    ago), 'mon' (the last Monday), '17' (the last 17th), '17/12' (the last 17 Dec), or a full date."""
    today = today or date.today()
    t = text.strip().lower()
    bad = ValueError(f"Can't read '{text.strip()}'. Try -5, mon, 17 or {date_example(order)}")
    try:
        if t in ("", "y", "yesterday"):
            return (today - timedelta(days=1)).isoformat()
        if t[0] == "-" and t[1:].isdecimal():
            return (today - timedelta(days=int(t[1:]))).isoformat()
        for i, n in enumerate(DAY_NAMES):
            if t[:3] == n.lower():
                return (today - timedelta(days=(today.weekday() - i) % 7 or 7)).isoformat()
        parts = next((t.split(sep) for sep in "/-." if sep in t), [t])
        if len(parts) <= 2 and all(p.isdecimal() and len(p) <= 2 for p in parts):
            n = [int(p) for p in parts]
            if len(n) == 1:   # a day of the month: this month's, or the last month that had one
                months = [(today.year * 12 + today.month - 1 - back) for back in range(12)]
                tries = [(m // 12, m % 12 + 1, n[0]) for m in months]
            else:
                d, m = n if order == "dmy" else n[::-1]
                tries = [(today.year - back, m, d) for back in range(9)]
            for ymd in tries:
                try:
                    if (found := date(*ymd)) <= today:
                        return found.isoformat()
                except ValueError:
                    continue  # no such day in that month or year
            raise bad
        return parse_date(t, today, order)
    except OverflowError:
        raise bad from None
    except ValueError as e:
        raise (e if e is bad or "29 Feb" in str(e) else bad) from None


def _nearest_day_month(d: int, m: int, base: date, order: str = "dmy") -> date:
    """The date a day/month typed without a year means: the nearest one, before or after `base`.
    On 13 Dec, '11/11' is last month's (32 days back beats 333 ahead), so plan_date says it has passed,
    while '1/1' is next January's (19 days ahead). If they're equally far, the coming one wins.
    29/2 has no 'next one' in most years: its last one counts only if it was under half a year ago."""
    def on(year: int) -> date | None:
        try:
            return date(year, m, d)
        except ValueError:  # 29/2 outside a leap year, or past year 9999
            return None
    near = [x for x in (on(base.year - 1), on(base.year), on(base.year + 1)) if x]
    past = max((x for x in near if x < base), default=None)
    ahead = min((x for x in near if x >= base), default=None)
    if past and (base - past).days < ((ahead - base).days if ahead else 183):
        return past
    if ahead:
        return ahead
    leap = next((n for n in range(base.year + 1, base.year + 9) if calendar.isleap(n)), base.year + 4)
    raise ValueError(f"There's no {d} {MONTHS[m - 1]} in {base.year + 1}. Add the year, e.g. {_numeric(d, m, order, leap)}")


def upcoming_heading(iso: str, today: date | None = None) -> tuple[str, str]:
    """How a day in the Upcoming list is headed: (name, how far).
    ('Tomorrow · Tue 15 Dec', ''), ('Fri 18 Dec', 'in 4 days'), ('Tue 1 Jun 2027', 'in 6 months').
    The year shows whenever it isn't this year's, so a date read as next year stands out."""
    today = today or date.today()
    d = date.fromisoformat(iso)
    name = f"{DAY_NAMES[d.weekday()]} {d.day} {MONTHS[d.month - 1]}" + (f" {d.year}" if d.year != today.year else "")
    n = (d - today).days
    if n == 1:
        return f"Tomorrow · {name}", ""
    if n < 14:
        how = f"in {n} days"
    elif n < 60:
        how = f"in {n // 7} weeks"
    elif n < 365:
        how = f"in {round(n / 30.44)} months"
    elif n < 548:  # up to a year and a half
        how = "in a year"
    else:
        how = f"in {round(n / 365.25)} years"
    return name, how


MAX_YEARS_AHEAD = 5  # a date further out is almost surely a typo ('1/1/99' read as 2099) or a wrong clock


def fmt_day(iso: str) -> str:
    """'2026-12-12' -> '12 Dec 2026' (how a checked date is named in messages)."""
    d = date.fromisoformat(iso)
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def plan_date(text: str, today: date | None = None, current: str | None = None, shown: str | None = None,
              order: str = "dmy") -> str:
    """Read the date typed for a task (or a one-date routine) and check it's one you can still plan for.

    A date that has passed is refused: that day is over, so a task can't belong to it (it would just show up
    overdue, with no day in the history log). So is a date more than MAX_YEARS_AHEAD years out.
    When editing, pass the item's date as `current` and the text the form first showed as `shown`:
    leaving the field as it was keeps `current` even if it has passed (an overdue task stays overdue,
    and a form left open over midnight doesn't move the task), and typing that same date again is fine too.
    `today` is the local date by the computer's clock: the same day the Today tab is built from.
    """
    today = today or date.today()
    if current is not None and shown is not None and text.strip().lower() == shown.strip().lower():
        return current
    iso = parse_date(text, today, order)
    if iso == current:
        return iso
    if iso < today.isoformat():
        raise ValueError(f"{fmt_day(iso)} has passed: today is {fmt_day(today.isoformat())}")
    if iso > _add_years(today, MAX_YEARS_AHEAD).isoformat():
        # (naming today shows up a wrong clock: "today is 1 Jan 1970")
        raise ValueError(f"{fmt_day(iso)} is over {MAX_YEARS_AHEAD} years away: today is {fmt_day(today.isoformat())}")
    return iso


def _add_years(d: date, years: int) -> date:
    if d.year + years > date.max.year:  # a clock set near year 9999
        return date.max
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # 29 Feb into a non-leap year
        return d.replace(year=d.year + years, day=28)


def fmt_time(hhmm: str | None) -> str:
    return hhmm or "--:--"


def day_name(d: date, today: date | None = None) -> str:
    """'Sat 19 Dec' (the year is added when it isn't this year's)."""
    year = "" if d.year == (today or date.today()).year else f" {d.year}"
    return f"{DAY_NAMES[d.weekday()]} {d.day} {MONTHS[d.month - 1]}{year}"


def days_ago(d: date, today: date | None = None) -> str:
    n = ((today or date.today()) - d).days
    return {0: "today", 1: "yesterday"}.get(n, f"{n} days ago")


def effect_text(day: date, effect: tuple, today: date | None = None) -> list[tuple[str, str]]:
    """Store.done_on_effect() in words: [('Sat 19 Dec', '3 of 5 done  →  4 of 5'), ('Streak', '6 days  →  7 days')]."""
    (done, total), (done2, total2), (streak, streak2) = effect
    plural = lambda n: f"{n} day{'s' * (n != 1)}"  # noqa: E731
    of = lambda a, b: f"{a}" if b is None else f"{a} of {b}"  # noqa: E731
    return [(day_name(day, today), f"{of(done, total)} done  →  {of(done2, total2)}" if (done, total) != (done2, total2)
             else f"{of(done, total)} done"),
            ("Streak", f"{plural(streak)}  →  {plural(streak2)}" if streak != streak2 else plural(streak))]


def ordinal(n: int) -> str:
    """1 -> 1st, 2 -> 2nd, 11 -> 11th, 22 -> 22nd."""
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def fmt_stamp(iso: str | None, today: date | None = None) -> str:
    """'2026-12-05T12:53:10' -> '5th Dec 12:53' (year added when it isn't this year)."""
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    year = "" if dt.year == (today or date.today()).year else f" {dt.year}"
    return f"{ordinal(dt.day)} {dt.strftime('%b')}{year} {dt.strftime('%H:%M')}"


def reminder_text(task: "Task") -> tuple[str, str]:
    """Title and body of a reminder notification: the task name, then '07:00 · High priority · Routine'."""
    parts = [task.time] if task.time else []
    parts.append(f"{PRIORITIES[task.priority]} priority")
    if task.routine_id:
        parts.append("Routine")
    return task.title, " · ".join(parts)


# The database (and, before it, data.json) can be edited by hand: values that don't make sense get a default
# when loaded, instead of crashing the board later
def _iso_date(v, default: str | None) -> str | None:
    try:
        return date.fromisoformat(v).isoformat()
    except (TypeError, ValueError):
        return default


def _hhmm(v) -> str | None:
    try:
        return parse_time(v) if isinstance(v, str) else None
    except ValueError:
        return None


def _priority(v) -> int:
    if isinstance(v, str):
        v = {"high": 1, "medium": 2, "med": 2, "low": 3}.get(v.strip().lower(), v)
    try:
        return int(v) if int(v) in PRIORITIES else 2
    except (TypeError, ValueError, OverflowError):
        return 2


def _stamp(v) -> str | None:
    try:
        datetime.fromisoformat(v)
        return v
    except (TypeError, ValueError):
        return None


@dataclass
class Task:
    title: str
    date: str = field(default_factory=today_str)
    priority: int = 2
    time: str | None = None
    remind: bool = False
    done: bool = False
    routine_id: str | None = None
    notes: str = ""
    id: str = field(default_factory=_new_id)
    created: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    reminded: bool = False
    done_on: str | None = None  # date the task was ticked; None while open (and for tasks saved before this field)

    @classmethod
    def from_dict(cls, d: dict) -> "Task":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        known["date"] = _iso_date(known.get("date"), today_str())
        known["priority"] = _priority(known.get("priority", 2))
        known["time"] = _hhmm(known.get("time"))
        known["remind"] = bool(known.get("remind")) and bool(known["time"])
        known["done"] = bool(known.get("done"))
        known["done_on"] = _iso_date(known.get("done_on"), None) if known["done"] else None
        known["title"] = clean_title(str(known.get("title") or "")) or "Untitled"
        known["notes"] = str(known.get("notes") or "")
        known["reminded"] = bool(known.get("reminded"))
        if "created" in known:
            known["created"] = _stamp(known["created"]) or datetime.now().isoformat(timespec="seconds")
        return cls(**known)


@dataclass
class Routine:
    title: str
    repeat: str = "daily"          # daily | weekdays | weekends | days | once
    days: list[int] = field(default_factory=list)   # 0=Mon..6=Sun, used when repeat == "days"
    date: str | None = None        # used when repeat == "once"
    priority: int = 2
    time: str | None = None
    remind: bool = True
    active: bool = True
    notes: str = ""
    id: str = field(default_factory=_new_id)
    last_spawned: str | None = None  # date this routine last put a task on the board
    created: str | None = None       # when the routine was made; None for routines saved before this field existed

    @classmethod
    def from_dict(cls, d: dict) -> "Routine":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        known["repeat"] = known.get("repeat") if known.get("repeat") in REPEATS else "daily"
        known["days"] = sorted({x for x in known.get("days") or [] if isinstance(x, int) and 0 <= x <= 6})
        known["date"] = _iso_date(known.get("date"), None)
        if known["repeat"] == "once" and not known["date"]:
            known["repeat"] = "daily"
        known["priority"] = _priority(known.get("priority", 2))
        known["time"] = _hhmm(known.get("time"))
        known["remind"] = bool(known.get("remind", True))
        known["active"] = bool(known.get("active", True))
        known["title"] = clean_title(str(known.get("title") or "")) or "Untitled"
        known["notes"] = str(known.get("notes") or "")
        known["last_spawned"] = _iso_date(known.get("last_spawned"), None)
        known["created"] = _stamp(known.get("created"))
        return cls(**known)

    def occurs_on(self, d: date) -> bool:
        if not self.active:
            return False
        wd = d.weekday()
        if self.repeat == "daily":
            return True
        if self.repeat == "weekdays":
            return wd < 5
        if self.repeat == "weekends":
            return wd >= 5
        if self.repeat == "days":
            return wd in self.days
        if self.repeat == "once":
            return self.date == d.isoformat()
        return False

    def passed(self, today: date | None = None) -> bool:
        """A one-date routine whose day is over (refresh_day pauses it; resuming needs a new date)."""
        return self.repeat == "once" and bool(self.date) and self.date < (today or date.today()).isoformat()

    def describe(self) -> str:
        if self.repeat == "days":
            when = ", ".join(DAY_NAMES[i] for i in sorted(self.days)) or "No days chosen"
        elif self.repeat == "once":
            when = f"On {self.date}"
        else:
            when = REPEAT_LABELS[self.repeat]
        if self.time:
            when += f" at {self.time}"
        if self.remind and self.time:
            when += " (reminder)"
        return when

    def next_occurrence(self, after: date) -> date | None:
        for i in range(0, 8):
            d = after + timedelta(days=i)
            if self.occurs_on(d):
                return d
        if self.repeat == "once" and self.date:
            dd = date.fromisoformat(self.date)
            return dd if dd >= after and self.active else None
        return None


@dataclass
class DayEntry:
    """One task's line in History: what became of it that day."""
    title: str
    priority: int
    time: str | None
    outcome: str              # done | missed (a routine task left undone) | carried (a one-off moved on undone)
    task_id: str | None       # None: a routine day LockIN wasn't running for, so no task was ever made
    routine: bool = False
    overdue_days: int = 0
    routine_id: str | None = None

    @classmethod
    def of_task(cls, t: Task, outcome: str) -> "DayEntry":
        return cls(t.title, t.priority, t.time, outcome, t.id, bool(t.routine_id), routine_id=t.routine_id)

    @classmethod
    def of_row(cls, r: dict) -> "DayEntry":
        return cls(clean_title(str(r["title"])) or "Untitled", r["priority"] if r["priority"] in PRIORITIES else 2, r["time"], r["outcome"],
                   r["task_id"], r["kind"] == "routine" or bool(r["routine_id"]), r["overdue_days"] or 0, r["routine_id"])

    def order(self):
        return ({"done": 0, "missed": 1, "carried": 2}.get(self.outcome, 3), self.priority, self.time or "99", self.title)


@dataclass
class DayRecord:
    """One day in History."""
    day: date
    entries: list[DayEntry]
    done: int
    total: int | None         # None: only finished tasks are known (before the history log began)
    estimated: bool = False   # some of it was worked out afterwards (LockIN wasn't running that day)
    today: bool = False       # still going: total is "so far"


def sort_tasks(tasks: list[Task], mode: str = "priority") -> list[Task]:
    """Unfinished first. 'priority': High->Low, then time, then created.
    'time': timed tasks earliest first, untimed after, then priority."""
    def key(t: Task):
        timed = 0 if t.time else 1
        if mode == "time":
            return (t.done, timed, t.time or "", t.priority, t.created)
        return (t.done, t.priority, timed, t.time or "", t.created)
    return sorted(tasks, key=key)


def sort_routines(routines: list[Routine], mode: str = "time") -> list[Routine]:
    """'time': earliest first, untimed after, then priority. 'priority': High->Low, then time. Paused ones keep
    their place among the rest, so pausing or resuming never moves anything."""
    def key(r: Routine):
        timed = (0 if r.time else 1, r.time or "")
        return ((r.priority, *timed) if mode == "priority" else (*timed, r.priority)) + (r.title.lower(), r.id)
    return sorted(routines, key=key)


def clean_title(text: str) -> str:
    """A title as one line of plain text: line breaks and tabs become spaces, and terminal codes and other
    control characters go. (Pasted text and the shell can bring them; they'd garble the board.)"""
    text = _storable(text)
    if not text.isprintable():  # (emoji sequences aren't "printable" either, and come through unchanged)
        text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)             # colours, clear screen...
        text = re.sub(r"\s*[\t\n\v\f\r\x85\u2028\u2029]\s*", " ", text)
        text = "".join(ch for ch in text if unicodedata.category(ch) != "Cc")
    return text.strip()


def _named(text: str, what: str) -> str:
    title = clean_title(text)
    if not title:
        raise ValueError(f"Give the {what} a name")
    return title


def snap(x: "Task | Routine") -> dict:
    """The item's fields as a dict of its own. (dataclasses.asdict does the same, many times slower.)"""
    d = dict(vars(x))
    if "days" in d:
        d["days"] = list(d["days"])
    return d


def _storable(text: str) -> str:
    """text without the broken characters a terminal can pass on (bytes that aren't UTF-8): SQLite refuses them."""
    return text if text.isascii() else text.encode("utf-8", "replace").decode("utf-8")


def read_json(path: Path) -> dict | None:
    """The state in data.json, where LockIN kept the board before lockin.db. None if there's no file, ValueError
    if it's damaged. Hand-edited parts of the wrong shape are skipped, keeping everything else."""
    if not path.exists():
        return None
    try:  # utf-8-sig: Notepad may have put a BOM at the start. (Bytes that aren't UTF-8 are a ValueError too)
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except RecursionError:
        raise ValueError("not LockIN's data") from None
    if not isinstance(raw, dict):
        raise ValueError("not LockIN's data")

    def items(key, cls):
        xs = raw.get(key)
        made = [cls.from_dict(x) for x in (xs if isinstance(xs, list) else []) if isinstance(x, dict)]
        out = {}
        for x in made:
            x.title, x.notes = _storable(x.title), _storable(x.notes)
            if not isinstance(x.id, str) or not x.id or x.id in out:  # two with one ID (a copied entry): keep both
                x.id = _new_id()
            if isinstance(x, Task) and not isinstance(x.routine_id, str):
                x.routine_id = None
            out[x.id] = snap(x)
        return out
    settings = raw.get("settings")
    return {"tasks": items("tasks", Task), "routines": items("routines", Routine),
            "settings": settings if isinstance(settings, dict) else {}}


def default_data_dir() -> Path:
    env = os.environ.get("LOCKIN_HOME")
    if env:
        return Path(env)
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA", Path.home())) / "LockIN"
    xdg = os.environ.get("XDG_DATA_HOME")
    return (Path(xdg) if xdg else Path.home() / ".local" / "share") / "lockin"


class Store:
    """The board in memory, kept in lockin.db, and the routine rules.

    Every change goes through editing(): nobody else can save meanwhile, it starts from the latest saved
    state, and it's saved whole or (StorageError) not at all, leaving the board as it was."""

    def __init__(self, path: Path | None = None, source: str = "app"):
        self.path = Path(path) if path else default_data_dir() / DB_NAME
        self.tasks: list[Task] = []
        self.routines: list[Routine] = []
        self.settings: dict = {"sort": "priority"}
        # what made the changes (tui, cli, desktop, timer; "system" for LockIN's own, "undo" for undo/redo), the
        # state as last read or saved, and tasks leaving the board for a reason other than being deleted
        self.log = HistoryLog(self.path, read_json)
        self.source = source
        self._stamp = None
        self._baseline = self._state()
        self._dropped: dict[str, str] = {}
        self._depth = 0
        self.load()

    def _state(self) -> dict:
        for x in (*self.tasks, *self.routines):
            x.title, x.notes = _storable(x.title), _storable(x.notes)
        return {"tasks": {t.id: snap(t) for t in self.tasks},
                "routines": {r.id: snap(r) for r in self.routines},
                "settings": dict(self.settings)}

    def record(self, entity: str, entity_id: str, action: str, changes: dict | None = None) -> None:
        """Note an event that isn't a change to the board (app opened, reminders off)."""
        self.log.record(entity, entity_id, action, self.source, changes)

    # ---------- persistence ----------
    def load(self) -> None:
        with self.log.guard("open your tasks"):
            self._stamp, board = self.log.board()
        self.tasks = [Task.from_dict(t) for t in board["tasks"]]
        self.routines = [Routine.from_dict(r) for r in board["routines"]]
        self.settings = {"sort": "priority", **board["settings"]}
        self._baseline = self._state()  # changes from here on are this process's own

    def reload_if_changed(self) -> bool:
        """Pick up edits made by another LockIN process (e.g. terminal + notifier)."""
        with self.log.guard("open your tasks"):
            if self.log.stamp() == self._stamp:
                return False
        self.load()
        return True

    @contextmanager
    def editing(self, source: str | None = None, reload: bool = True, day: date | None = None):
        """Change tasks, routines or settings inside this and they're saved at the end, together.
        Inside another editing() it's part of that one; `source` then applies to this part only."""
        was = self.source
        if self._depth:
            self._flush()
            self.source = source or was
            try:
                yield
                self._flush()
            finally:
                self.source = was
            return
        saved = self._baseline
        try:
            with self.log.guard("save"):
                self.log.daily_backup()
                with self.log.transaction():
                    self._depth = 1
                    if reload:
                        self.reload_if_changed()
                        saved = self._baseline
                    self.log.start(day or date.today())
                    self.source = source or was
                    yield
                    self._flush()
        except BaseException:  # nothing was saved: the board goes back to what is
            self.tasks = [Task(**t) for t in saved["tasks"].values()]
            self.routines = [Routine(**{**r, "days": list(r["days"])}) for r in saved["routines"].values()]
            self.settings = dict(saved["settings"])
            self._baseline, self._dropped = saved, {}
            raise
        finally:
            self._depth, self.source = 0, was

    def _flush(self) -> None:
        state = self._state()
        if state != self._baseline:
            self.log.record_changes(self._baseline, state, self.source, self._dropped)
        self._baseline, self._dropped = state, {}

    def save(self) -> None:
        """Save changes made directly to tasks, routines or settings."""
        with self.editing(reload=False):
            pass

    # ---------- daily board ----------
    def refresh_day(self, today: date | None = None) -> bool:
        """Put today's routine tasks on the board and tidy old ones. Safe to call often.

        - Each active routine that occurs today adds exactly one task (tracked by last_spawned,
          so deleting it from today's board doesn't make it come back).
        - Unfinished routine tasks from earlier days are dropped (today's copy replaces them).
        - Unfinished one-off tasks from earlier days carry over (shown as overdue).
        - Finished tasks older than 30 days are cleaned up.
        """
        today = today or date.today()
        if not self._depth:
            self.reload_if_changed()  # pick up edits from other LockIN processes first
        with self.log.guard("open your tasks"):
            if not self._day_needs_work(today):
                return False  # the usual case: the database isn't locked for nothing
        with self.editing("system", day=today):  # LockIN's own changes, not the user's
            changed = self._start_day(today)
        if not self._depth:
            try:
                self.log.yearly_backup(today)  # after closing, so the copy has the year's last day
            except Exception as e:  # noqa: BLE001 - not a reason to stop
                self.log.report(e)
        return changed

    def _day_needs_work(self, today: date) -> bool:
        ts, db = today.isoformat(), self.log.connect()
        return (self.log.meta(db, "board_day") != ts or self.log.meta(db, "year") != str(today.year)
                or any(self._to_spawn(r, today) or self._is_over(r, ts) for r in self.routines)
                or any(self._leaves(t, today) for t in self.tasks))

    def _to_spawn(self, r: Routine, today: date) -> bool:
        # (the last check matters when the date goes back, e.g. flying west: last_spawned has moved on,
        # but that day's task may already be on the board)
        ts = today.isoformat()
        return r.last_spawned != ts and r.occurs_on(today) and \
            not any(t.routine_id == r.id and t.date == ts for t in self.tasks)

    @staticmethod
    def _is_over(r: Routine, ts: str) -> bool:
        """A one-date routine whose date has passed, not yet switched off."""
        return bool(r.repeat == "once" and r.date and r.date < ts and r.active)

    @staticmethod
    def _leaves(t: Task, today: date) -> str | None:
        """Why the task doesn't belong on the board any more, if it doesn't."""
        if t.routine_id and t.date < today.isoformat() and not t.done:
            return "replaced"
        if t.done and (t.done_on or t.date) < (today - timedelta(days=KEEP_DONE_DAYS)).isoformat():
            return "cleanup"  # this long after it was ticked; still in the database
        return None

    def _close_days(self, today: date) -> set[str]:
        """log.close_days(), except that a day that can't be recorded never holds the board back: without its
        record, the board still moves on."""
        with self.log.transaction() as tx:
            tx.execute("SAVEPOINT closing")
            try:
                return self.log.close_days(self._baseline, today)
            except (sqlite3.IntegrityError, ValueError, TypeError, KeyError) as e:
                tx.execute("ROLLBACK TO closing")
                self.log.set_meta(tx, "board_day", today.isoformat())
                self.log.report(e)
                return set()
            finally:
                if tx.in_transaction:  # (a full disk has ended it already)
                    tx.execute("RELEASE closing")

    def _start_day(self, today: date) -> bool:
        ts = today.isoformat()
        changed = False
        missed = self._close_days(today)  # record the day that's ending before its board is cleared
        for r in self.routines:
            if self._to_spawn(r, today):
                # A routine's task counts as added at the start of its day (00:00), except on the
                # day the routine itself was created, when it was really added at that moment.
                created = r.created if r.created and r.created[:10] == ts else f"{ts}T00:00:00"
                self.tasks.append(Task(title=r.title, date=ts, priority=r.priority, time=r.time,
                                       remind=r.remind and bool(r.time), routine_id=r.id,
                                       notes=r.notes, created=created))
                r.last_spawned = ts
                changed = True
            if self._is_over(r, ts):
                r.active = False
                changed = True
        keep = []
        for t in self.tasks:
            why = self._leaves(t, today)
            if why:
                self._dropped[t.id] = "missed" if t.id in missed else why
                changed = True
            else:
                keep.append(t)
        self.tasks = keep
        return changed

    def today_tasks(self, today: date | None = None, mode: str | None = None) -> list[Task]:
        ts = (today or date.today()).isoformat()
        # today's tasks, anything still open from earlier days, and anything ticked today (so a task that
        # carried over and was finished today moves to Done instead of vanishing)
        items = [t for t in self.tasks
                 if t.date == ts or (t.date < ts and not t.done) or (t.done and t.done_on == ts)]
        return sort_tasks(items, mode or self.settings.get("sort", "priority"))

    HISTORY_DAYS = 30

    def done_day(self, t: Task) -> date | None:
        try:
            return date.fromisoformat(t.done_on or t.date)  # tasks ticked before done_on existed: their date
        except ValueError:
            return None

    def history(self, today: date | None = None, days: int = HISTORY_DAYS) -> list["DayRecord"]:
        """The last `days` days (today included), newest first: what was done each day and, from the day
        LockIN started recording days, what wasn't (missed routine tasks, tasks carried over).

        Past days come from the record; today, still going, from the board."""
        today = today or date.today()
        start = today - timedelta(days=days - 1)
        out: list[DayRecord] = []
        board = self.today_tasks(today)
        done_today = [t for t in board if t.done and self.done_day(t) == today]
        if board:
            out.append(DayRecord(today, [DayEntry.of_task(t, "done") for t in done_today],
                                 done=len(done_today), total=len(board), today=True))
        with self.log.guard("read your history"):
            out += self._logged_days(start, today - timedelta(days=1))
        out.sort(key=lambda r: r.day, reverse=True)
        return out

    def _logged_days(self, start: date, end: date) -> list["DayRecord"]:
        if end < start:
            return []
        since = self.log.recording_since() or "9999-12-31"
        by_day: dict[str, list[dict]] = {}
        for row in self.log.day_rows(start.isoformat(), end.isoformat()):
            if row["outcome"] != "paused":  # a paused routine wasn't due, so it's not part of the day
                by_day.setdefault(row["day"], []).append(row)
        records = []
        for d, rows in by_day.items():
            entries = sorted((DayEntry.of_row(r) for r in rows), key=DayEntry.order)
            done = sum(e.outcome == "done" for e in entries)
            # before recording began only finished tasks are known, so there's no "of y"
            total = len(entries) if d >= since else None
            records.append(DayRecord(date.fromisoformat(d), entries, done=done, total=total,
                                     estimated=any(r["estimated"] for r in rows)))
        return records

    def streak(self, today: date | None = None, moved: tuple[str, date] | None = None) -> int:
        """Days in a row with at least one task finished, up to today. Today not counting yet doesn't break it.
        `moved`: as it would be with that task finished on that day."""
        today = today or date.today()
        skip, extra = (moved[0], {moved[1]}) if moved else (None, set())
        days = {self.done_day(t) for t in self.tasks if t.done and t.id != skip} | extra
        with self.log.guard("read your history"):
            days |= {date.fromisoformat(d) for d in self.log.done_days(skip) if _iso_date(d, None)}
        d = today if today in days else today - timedelta(days=1)
        n = 0
        while d in days:
            n += 1
            d -= timedelta(days=1)
        return n

    # ---------- finished on an earlier day ----------
    @staticmethod
    def first_done_day(t: Task) -> date:
        """The earliest day the task can have been finished: when it was added (or, if earlier, its own day)."""
        return date.fromisoformat(min(t.created[:10], t.date))

    def check_done_on(self, t: Task, text: str, today: date | None = None) -> date:
        """Read the day typed for "done back then" and check the task can have been finished on it."""
        today = today or date.today()
        day, first = date.fromisoformat(parse_past_date(text, today, self.date_order)), self.first_done_day(t)
        if day > today:
            raise ValueError(f"{fmt_day(day.isoformat())} hasn't come yet")
        if day < first:
            raise ValueError(f"Added on {fmt_day(first.isoformat())}: it can't be done before that")
        return day

    def done_on_effect(self, t: Task, day: date, today: date | None = None) -> tuple[tuple, tuple, tuple]:
        """What finishing `t` on `day` would change: ((done, total) that day before, after, (streak before, after)).
        total is None for a day before LockIN recorded whole days."""
        today = today or date.today()
        rec = next((r for r in self.history(today, max(1, (today - day).days + 1)) if r.day == day), None)
        mine = next((e for e in rec.entries if e.task_id == t.id), None) if rec else None
        done, total = (rec.done, rec.total) if rec else (0, 0)
        counted = mine is not None or (day == today and any(x.id == t.id for x in self.today_tasks(today)))
        after = (done + (mine is None or mine.outcome != "done"), total if total is None or counted else total + 1)
        return (done, total), after, (self.streak(today), self.streak(today, moved=(t.id, day)))

    def mark_done_on(self, task_id: str, day: date) -> None:
        """The task was finished on `day`, an earlier one: History and the streak follow."""
        with self.editing():
            for t in self.tasks:
                if t.id == task_id:
                    self._finish_on(t, day)

    @staticmethod
    def _finish_on(t: Task, day: date) -> None:
        t.done, t.done_on = True, day.isoformat()
        t.date = min(t.date, t.done_on)  # finished before its day: it doesn't come up any more

    def entry_task(self, e: DayEntry, day: date) -> Task | None:
        """The task behind a "missed" or "carried" line of History. A missed one has left the board, and on a
        day LockIN didn't run there never was one: then it's made. None if it was deleted since."""
        t = next((t for t in self.tasks if t.id == e.task_id), None)
        if t or (e.task_id is None and not e.routine_id):
            return t
        if e.task_id is None:
            return Task(title=e.title, date=day.isoformat(), priority=e.priority, time=e.time,
                        routine_id=e.routine_id, created=f"{day.isoformat()}T00:00:00")
        with self.log.guard("read your history"):
            saved = self.log.task(e.task_id)
        return Task.from_dict(saved) if saved else None

    def mark_entry_done(self, e: DayEntry, day: date) -> None:
        """A "missed" or "carried" line of History was really done that day."""
        with self.editing():
            t = self.entry_task(e, day)
            if t is None:
                return
            if not any(x.id == t.id for x in self.tasks):
                self.tasks.append(t)
            self._finish_on(t, day)

    def upcoming_tasks(self, today: date | None = None) -> list[Task]:
        """Tasks scheduled for a later day, soonest first (then by time, then priority). They join Today on
        their day. (A future-dated task already ticked today, after the clock went back, shows on Today.)"""
        ts = (today or date.today()).isoformat()
        return sorted([t for t in self.tasks if t.date > ts and not (t.done and t.done_on == ts)],
                      key=lambda t: (t.date, t.time or "99", t.priority))

    def upcoming(self, today: date | None = None) -> list[tuple[str, list[Task]]]:
        """upcoming_tasks grouped by day: [(iso date, tasks), ...], soonest first."""
        days: dict[str, list[Task]] = {}
        for t in self.upcoming_tasks(today):
            days.setdefault(t.date, []).append(t)
        return list(days.items())

    # ---------- edits ----------
    def add_task(self, title: str, **kw) -> Task:
        title = _named(title, "task")
        with self.editing():
            t = Task(title=title, **kw)
            self.tasks.append(t)
        return t

    def toggle(self, task_id: str) -> None:
        with self.editing():
            for t in self.tasks:
                if t.id == task_id:
                    t.done = not t.done
                    t.done_on = date.today().isoformat() if t.done else None

    def update_task(self, task_id: str, **kw) -> None:
        if "title" in kw:
            kw["title"] = _named(kw["title"], "task")
        with self.editing():
            for t in self.tasks:
                if t.id == task_id:
                    was_done = t.done
                    for k, v in kw.items():
                        setattr(t, k, v)
                    if "done" in kw and t.done != was_done and "done_on" not in kw:
                        t.done_on = date.today().isoformat() if t.done else None
                    if "time" in kw or "date" in kw:
                        t.reminded = False

    def delete_task(self, task_id: str) -> None:
        with self.editing():
            self.tasks = [t for t in self.tasks if t.id != task_id]

    def add_routine(self, title: str, **kw) -> Routine:
        kw.setdefault("created", datetime.now().isoformat(timespec="seconds"))
        title = _named(title, "routine")
        with self.editing():
            r = Routine(title=title, **kw)
            self.routines.append(r)
            self.refresh_day()
        return r

    def update_routine(self, routine_id: str, **kw) -> None:
        if "title" in kw:
            kw["title"] = _named(kw["title"], "routine")
        with self.editing():
            for r in self.routines:
                if r.id == routine_id:
                    for k, v in kw.items():
                        setattr(r, k, v)
                    # keep today's copy in step with the routine
                    for t in self.tasks:
                        if t.routine_id == r.id and t.date == today_str() and not t.done:
                            t.title, t.priority, t.time, t.notes = r.title, r.priority, r.time, r.notes
                            t.remind = r.remind and bool(r.time)
                            t.reminded = False
                    if not r.occurs_on(date.today()):
                        gone = {t.id for t in self.tasks if t.routine_id == r.id and t.date == today_str() and not t.done}
                        reason = "routine paused" if kw.get("active") is False else "routine changed"
                        self._dropped.update(dict.fromkeys(gone, reason))  # recorded with the deletion
                        self.tasks = [t for t in self.tasks if t.id not in gone]
                        if r.last_spawned == today_str():
                            r.last_spawned = None
            self.refresh_day()

    def delete_routine(self, routine_id: str, remove_today: bool = True) -> None:
        with self.editing():
            self.routines = [r for r in self.routines if r.id != routine_id]
            if remove_today:
                gone = {t.id for t in self.tasks if t.routine_id == routine_id and not t.done}
                self._dropped.update(dict.fromkeys(gone, "routine deleted"))  # recorded with the deletion
                self.tasks = [t for t in self.tasks if t.id not in gone]

    def set_setting(self, key: str, value) -> None:
        """None goes back to the default."""
        with self.editing():
            if value is None:
                self.settings.pop(key, None)
            else:
                self.settings[key] = value

    @property
    def date_order(self) -> str:
        """How typed dates are read: the "date_order" setting (dmy, mdy, ymd), or by default ("auto") the
        computer's region. See detect_date_order."""
        return date_order(self.settings.get("date_order"))

    def set_date_order(self, order: str) -> None:
        if order not in DATE_ORDERS + ("auto",):
            raise ValueError(f"Date order must be auto, dmy, mdy or ymd, not '{order}'")
        self.set_setting("date_order", None if order == "auto" else order)

    @property
    def routine_sort(self) -> str:
        """How Routines is sorted, apart from Today's own "sort" setting: "time" (the default) or "priority"."""
        return "priority" if self.settings.get("routine_sort") == "priority" else "time"

    def sorted_routines(self) -> list[Routine]:
        return sort_routines(self.routines, self.routine_sort)

    def set_routine_sort(self, mode: str) -> None:
        self.set_setting("routine_sort", mode)

    def set_sort(self, mode: str) -> None:
        self.set_setting("sort", mode)

    REMIND_WINDOW = timedelta(minutes=2)

    def due_reminders(self, now: datetime | None = None) -> list[Task]:
        """Tasks whose reminder time is now: within the last REMIND_WINDOW (so a check that runs a
        minute late still catches it). Older, unsent reminders are skipped rather than sent late.

        Compared as real moments (with the UTC offset), not wall-clock times: on the night clocks go
        forward, 02:30 never shows on the clock, but its moment does (as 03:30), so the reminder still comes."""
        now = (now or datetime.now()).astimezone()
        due = []
        for t in self.tasks:
            if not (t.remind and t.time) or t.done or t.reminded:
                continue
            try:
                at = datetime.strptime(f"{t.date} {t.time}", "%Y-%m-%d %H:%M").astimezone()
            except (ValueError, OverflowError, OSError):
                continue
            if now - self.REMIND_WINDOW <= at <= now:
                due.append(t)
        return due

    def mark_reminded(self, tasks: list[Task]) -> None:
        ids = {t.id for t in tasks}
        with self.editing():
            for t in self.tasks:
                if t.id in ids:
                    t.reminded = True


@dataclass
class Change:
    """One thing the user did: every task/routine it touched, as it was before and after.
    `before` None = it was created, `after` None = it was deleted."""
    label: str                                       # e.g. "delete “DSA problem”"
    items: list[tuple[str, str, dict | None, dict | None]]  # (list name, id, before, after)


class History:
    """Undo/redo for the last few changes made through do(). Kept in memory only.

    Only the items (and for edits, only the fields) a change touched are put back, so changes made
    meanwhile by another LockIN process survive an undo."""

    LIMIT = 5
    KINDS = {"tasks": Task, "routines": Routine}

    def __init__(self, store: Store):
        self.store = store
        self.undos: list[Change] = []
        self.redos: list[Change] = []

    def clear(self) -> None:
        self.undos.clear()
        self.redos.clear()

    def _snapshot(self) -> dict:
        return {(kind, x.id): snap(x) for kind in self.KINDS for x in getattr(self.store, kind)}

    def do(self, label: str, action) -> None:
        """Run action() (which edits the store) and remember what it changed."""
        self.store.refresh_day()  # so new-day and other processes' changes aren't counted as the user's
        with self.store.editing():
            before = self._snapshot()
            action()
            after = self._snapshot()
        items = []
        for kind, id_ in {**before, **after}:
            a, b = before.get((kind, id_)), after.get((kind, id_))
            # `reminded` is bookkeeping: saving a form without changing anything may still reset it
            if a and b and all(a[k] == b[k] for k in a if k != "reminded"):
                continue
            items.append((kind, id_, a, b))
        if items:
            self.undos = (self.undos + [Change(label, items)])[-self.LIMIT:]
            self.redos.clear()

    def undo(self) -> tuple[Change, bool] | None:
        """Reverse the last change. Returns it and whether anything could be put back, or None."""
        if not self.undos:
            return None
        change = self.undos[-1]
        ok = self._apply([(kind, id_, b, a) for kind, id_, a, b in change.items])
        self.undos.pop()  # (kept if saving failed)
        if ok:
            self.redos.append(change)
        return change, ok

    def redo(self) -> tuple[Change, bool] | None:
        if not self.redos:
            return None
        change = self.redos[-1]
        ok = self._apply(change.items)
        self.redos.pop()
        if ok:
            self.undos.append(change)
        return change, ok

    def _apply(self, items) -> bool:
        """Move each item from its first state to its second. False if none were there to change."""
        applied = False
        with self.store.editing("undo"):
            for kind, id_, old, new in items:
                things = getattr(self.store, kind)
                found = next((x for x in things if x.id == id_), None)
                if old is None and found is None:    # bring it back
                    things.append(self.KINDS[kind].from_dict(new))
                elif new is None and found:          # take it away
                    things.remove(found)
                    if kind == "tasks" and found.routine_id and found.done and found.date < today_str():
                        self.store._dropped[id_] = "missed"  # it was marked done from History: missed again
                elif old and new and found:          # put the changed fields back
                    fresh = self.KINDS[kind].from_dict(new)
                    for k in new:
                        if old[k] != new[k]:
                            setattr(found, k, getattr(fresh, k))
                else:                                # another process deleted or restored it meanwhile
                    continue
                applied = True
        return applied
