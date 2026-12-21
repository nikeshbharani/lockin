"""LockIN's dates and times: reading what's typed, and showing it.

Pure standard library.
"""
from __future__ import annotations

import calendar
import functools
import locale
import os
import sys
from datetime import date, datetime, timedelta
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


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
        if len(t) == 8 and t.isdigit():  # 20261202 (Python 3.10's fromisoformat doesn't read this)
            return date(int(t[:4]), int(t[4:6]), int(t[6:])).isoformat()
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
