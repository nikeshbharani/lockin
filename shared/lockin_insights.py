"""LockIN's Insights: how each day went, as the shades of a GitHub-style grid of squares, and the figures under it.

Both apps draw from this, so they always agree. Everything comes from what LockIN already records: each day's
outcome for every task (lockin.db's task_days), and today's board for the day still going.

What counts:
- A day's share is the tasks done out of the tasks due that day. A paused routine wasn't due, so it never counts
  against you. A one-off task left open counts as not done on each day it waited.
- Days the computer was off are worked out from your routines (as History does): their routines count as missed.
- Days before LockIN kept full records only know what was finished, so they get a middle shade.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import median

from lockin_dates import day_name
from lockin_goals import pace_text

WEEKS = 53  # how far back the grid goes: a year, in whole weeks (Monday first)
DAY_NAMES_LONG = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
KINDS = [("all", "All"), ("routines", "Routines"), ("tasks", "Tasks"), ("goals", "Goals")]  # (Goals once there are any)
MOST_GOALS = 5  # listed one by one under the Goals filter
MIN_WEEKS_FOR_WEEKDAYS = 3  # each weekday needs this many days with something due before it's compared
MIN_TIMES = 5               # finished tasks with a time before "half done by" is worked out
MIN_DAYS_FOR_USUAL = 7      # days with something due, of the last 30, before "Usual day" is worked out
STUCK_DAYS = 3              # a one-off task still open this many days after its date is stuck
STUCK_MOVES = 3             # ... and so is one moved to a later date this many times
KEEP_DAYS = 7               # "Keep it" takes a stuck task off the list for this long
HEALTH_DAYS = 30            # a routine's health is about its last 30 due days
HEALTH_MIN = 7              # ... and says nothing until it has been due this many times
WEAK = 50                   # under this %, a routine needs a look


@dataclass
class Day:
    """One square: what was due that day and what got done, for the filter it was worked out for."""
    day: date
    done: int = 0
    due: int = 0               # 0: nothing was due
    known: bool = True         # False: before full records, when only finished tasks were kept
    estimated: bool = False    # LockIN wasn't running that day; worked out from the routines
    today: bool = False        # still going
    left: list[str] = field(default_factory=list)  # titles not done (missed, carried, or still open today)

    @property
    def level(self) -> int | None:
        """The shade: None for nothing due, 0 for none done, 1 to 4 for a third, two thirds, most, and all done."""
        if not self.due and not self.done:
            return None
        if not self.known:
            return 2  # finished tasks are known, what was planned isn't
        if not self.done:
            return None if self.today else 0  # today isn't over: nothing done yet isn't a miss yet
        share = self.done / max(self.due, self.done)
        return 4 if share >= 1 else 3 if share > 2 / 3 else 2 if share > 1 / 3 else 1


@dataclass
class Figures:
    """The numbers under the grid, for one filter."""
    streak: int = 0            # days in a row with something done; today not counting yet doesn't break it
    longest: int = 0
    total: int = 0             # finished in the grid's year
    active_days: int = 0       # days in that year with something done
    rate: int | None = None    # % of what was due that got done, in the last 30 days (today left out)
    rate_before: int | None = None  # the same for the 30 days before those, for the trend
    week_done: int = 0         # this week, Monday to today
    week_due: int = 0
    best: tuple[str, int] | None = None     # the weekday with the highest share, and its %
    toughest: tuple[str, int] | None = None  # the lowest
    usual: int | None = None   # tasks finished on a usual day, for "all": None when it's too soon to say, or none
    half_by: str | None = None  # by this time of day, half of the finished tasks were done


def pct(done: int, due: int) -> int | None:
    return round(100 * done / due) if due else None


def grid_start(today: date) -> date:
    """The Monday the grid starts on: WEEKS whole weeks, ending with this one."""
    return today - timedelta(days=today.weekday()) - timedelta(weeks=WEEKS - 1)


def change_stamp(store, today: date) -> tuple:
    """Differs whenever Insights would: another process's save changes the log's stamp, and this one's own
    changes show in the tasks, the routines and the "kept" setting. The apps read Insights again when it does."""
    return (store.log.stamp(), today,
            hash(tuple((t.id, t.title, t.done, t.date, t.priority, t.time) for t in store.tasks)),
            hash(tuple((r.id, r.title, r.time, r.priority, r.active, r.repeat, tuple(r.days), r.date)
                       for r in store.routines)),
            hash(tuple((g.id, g.title, g.parent_id, g.position, g.start, g.deadline, g.repeat, tuple(g.days), g.times,
                        g.planned_end, g.skipped_on, g.completed) for g in store.goals)), str(store.settings.get("kept")))


def _top(gid: str, parents: dict[str, str | None]) -> str:
    """The goal a step is in: up its parents to the last one."""
    seen = set()
    while parents.get(gid) in parents and gid not in seen:
        seen.add(gid)
        gid = parents[gid]
    return gid


class Insights:
    """Read once, then ask for any filter. A filter is "all", "routines", "tasks", "goals", "routine:<id>" or
    "goal:<id>"."""

    def __init__(self, store, today: date | None = None):
        self.store = store
        self.today = today or date.today()
        self.start = grid_start(self.today)
        with store.log.guard("read your history"):
            self.rows = store.log.day_rows(self.start.isoformat(), (self.today - timedelta(days=1)).isoformat())
            self.since = store.log.recording_since()
            self.times = store.log.done_times(self.start.isoformat())
            parents = {gid: parent for gid, (_, parent) in store.log.goal_rows().items()}
        # goal step -> its goal, deleted ones too: what was done for a step since deleted was still done for the goal
        self.goal_of = {gid: _top(gid, parents) for gid in parents}
        self.goals = store.goal_view(self.today)
        self.board = store.today_tasks(self.today)
        self.stuck = stuck_tasks(store, self.today)
        self.health = routine_health(store.routines, self.rows, self.since)
        self._days: dict[str, list[Day]] = {}

    # ---------- goals: on pace? ----------
    def goal_facts(self, key: str) -> list[tuple[str, str, str, bool]]:
        """For the Goals filter, or one goal's: (label, goal, text, late) lines. How far, and when it would be done.
        Nothing for the other filters."""
        v = self.goals
        if key == "goals":
            all_ = [(g, v.progress(g)) for g in v.goals]
            going = sorted(((g, p) for g, p in all_ if not p.finished), key=lambda x: -max(x[1].behind, x[1].misses))
            behind, done = sum(1 for _, p in going if p.behind or p.misses), len(all_) - len(going)
            text = " · ".join(f"{n} {what}" for n, what in ((len(going), "in progress"), (behind, "behind"), (done, "finished")) if n)
            out = [("Goals", "", text, False)]  # (the ones behind say so themselves)
            out += [("", g.title, (f"{p.done} of {p.total} · " if p.total else "") + pace_text(g, p, self.today),
                     bool(p.behind or p.misses)) for g, p in going[:MOST_GOALS]]
            more = len(going) - MOST_GOALS
            return out + ([("", "", f"and {more} more", False)] if more > 0 else [])
        g = v.by_id.get(key[5:]) if key.startswith("goal:") else None
        if g is None:
            return []
        p = v.progress(g)
        out = [("Goal", "", (f"{p.done} of {plural(p.total, 'step')} · " if p.total else "") + pace_text(g, p, self.today),
                bool(p.behind or p.misses))]
        if p.finished and g.completed:
            took = (date.fromisoformat(g.completed) - datetime.fromisoformat(g.created).date()).days + 1
            out.append(("Took", "", plural(max(1, took), "day"), False))
        elif p.end:
            text = f"{day_name(p.end, self.today)}, doing each step on its day from now"
            if g.deadline and not p.misses:
                spare = (date.fromisoformat(g.deadline) - p.end).days
                text = f"{day_name(p.end, self.today)} · " + (f"{plural(spare, 'day')} to spare" if spare else "right on its deadline")
            elif p.misses:
                text = f"{day_name(p.end, self.today)} · {plural(p.misses, 'day')} too late"
            out.append(("Finish", "", text, bool(p.misses)))
        return out

    # ---------- needs a look ----------
    @property
    def listed(self) -> list:
        """The list under the figures, in the order it's shown: stuck tasks, then the routines' health."""
        return self.stuck + self.health

    @property
    def needs_look(self) -> bool:
        """Something is stuck or a routine is weak, so Insights opens on the list (whose first row it then is)."""
        return bool(self.stuck) or any(h.weak for h in self.health)

    def look_text(self) -> str:
        """'2 stuck tasks · 1 routine under 50%', or ''."""
        weak = sum(h.weak for h in self.health)
        parts = [plural(len(self.stuck), "stuck task")] if self.stuck else []
        return " · ".join(parts + ([f"{plural(weak, 'routine')} under {WEAK}%"] if weak else []))

    # ---------- filters ----------
    def filters(self) -> list[tuple[str, str]]:
        """(key, label): All, Routines, Tasks, Goals, then each routine and each goal on its own."""
        return KINDS[:4 if self.goals.goals else 3] + self.singles("routine") + self.singles("goal")

    def singles(self, what: str) -> list[tuple[str, str]]:
        """The filters for one "routine" or one "goal"."""
        return [(f"{what}:{x.id}", x.title) for x in
                (self.store.sorted_routines() if what == "routine" else self.goals.goals)]

    def matches(self, key: str, kind: str, routine_id: str | None, goal_id: str | None) -> bool:
        if key == "all":
            return True
        if key == "routines":
            return bool(routine_id) or kind == "routine"
        if key == "tasks":
            return kind == "task" and not routine_id
        if key.startswith("routine:"):
            return routine_id == key[8:]
        if key == "goals":
            return bool(goal_id)
        if key.startswith("goal:"):
            return bool(goal_id) and self.goal_of.get(goal_id) == key[5:]
        return False

    # ---------- the squares ----------
    def days(self, key: str = "all") -> list[Day]:
        """Every day from the grid's first Monday to today, in order."""
        if key not in self._days:
            self._days[key] = self._work_out(key)
        return self._days[key]

    def _work_out(self, key: str) -> list[Day]:
        out = {}
        d = self.start
        while d <= self.today:
            out[d.isoformat()] = Day(d, known=bool(self.since) and d.isoformat() >= self.since, today=d == self.today)
            d += timedelta(days=1)
        for r in self.rows:
            if r["outcome"] == "paused" or not self.matches(key, r["kind"], r["routine_id"], r["goal_id"]):
                continue
            day = out.get(r["day"])
            if day is None:
                continue
            day.due += 1
            if r["outcome"] == "done":
                day.done += 1
            else:
                day.left.append((r["priority"], r["time"] or "99", r["title"]))
            day.estimated = day.estimated or bool(r["estimated"])
        now = out[self.today.isoformat()]
        now.known = True
        for t in self.board:
            if not self.matches(key, "goal" if t.goal_id else "routine" if t.routine_id else "task", t.routine_id,
                                t.goal_id):
                continue
            now.due += 1
            if t.done:
                now.done += 1
            else:
                now.left.append((t.priority, t.time or "99", t.title))
        for day in out.values():  # most important first, as History lists them
            day.left = [title for *_, title in sorted(day.left)]
        return list(out.values())

    def day(self, key: str, d: date) -> Day | None:
        i = (d - self.start).days
        days = self.days(key)
        return days[i] if 0 <= i < len(days) else None

    # ---------- the figures ----------
    def figures(self, key: str = "all") -> Figures:
        days = self.days(key)
        f = Figures()
        f.total = sum(x.done for x in days)
        f.active_days = sum(1 for x in days if x.done)

        # streaks: a day with something done keeps it going. "All" breaks on any day with nothing done, as the
        # top bar does; a filter skips days when nothing of its kind was due (a Mon/Wed/Fri routine's Tuesdays).
        def counts(x: Day) -> bool | None:  # True: keeps it going, False: breaks it, None: skipped
            if x.done:
                return True
            return None if key != "all" and not x.due else False

        run = 0
        for x in days:
            c = counts(x)
            if c is None:
                continue
            run = run + 1 if c else 0
            f.longest = max(f.longest, run)
        if key == "all":
            f.streak = self.store.streak(self.today)  # the top bar's own figure, which also sees older days
        else:
            for x in reversed(days):
                c = counts(x)
                if x.today and not c:
                    continue  # not done yet today: the streak isn't broken
                if c is None:
                    continue
                if not c:
                    break
                f.streak += 1
        f.longest = max(f.longest, f.streak)

        past = [x for x in days if not x.today and x.known]
        last30 = [x for x in past if (self.today - x.day).days <= 30]
        before = [x for x in past if 30 < (self.today - x.day).days <= 60]
        f.rate = pct(sum(x.done for x in last30), sum(x.due for x in last30))
        enough = sum(1 for x in before if x.due) >= 7  # a trend from a couple of days says nothing
        f.rate_before = pct(sum(x.done for x in before), sum(x.due for x in before)) if enough else None

        if key == "all":  # (one routine's would always be 0 or 1)
            # the median, so one great or lost day doesn't move it; what was done on days LockIN didn't run isn't known
            counts30 = [x.done for x in last30 if x.due and not x.estimated]
            if len(counts30) >= MIN_DAYS_FOR_USUAL:
                f.usual = int(median(counts30) + 0.5) or None

        monday = self.today - timedelta(days=self.today.weekday())
        week = [x for x in days if x.day >= monday]
        f.week_done, f.week_due = sum(x.done for x in week), sum(x.due for x in week)

        by_wd: dict[int, list[Day]] = {}
        for x in past:
            if x.due:
                by_wd.setdefault(x.day.weekday(), []).append(x)
        shares = {wd: pct(sum(x.done for x in xs), sum(x.due for x in xs))
                  for wd, xs in by_wd.items() if len(xs) >= MIN_WEEKS_FOR_WEEKDAYS}
        if len(shares) >= 2 and max(shares.values()) != min(shares.values()):
            hi = max(shares, key=lambda wd: (shares[wd], -wd))
            lo = min(shares, key=lambda wd: (shares[wd], wd))
            f.best, f.toughest = (DAY_NAMES_LONG[hi], shares[hi]), (DAY_NAMES_LONG[lo], shares[lo])

        times = sorted(t for kind, rid, gid, t in self.times if self.matches(key, kind, rid, gid))
        if len(times) >= MIN_TIMES:
            f.half_by = times[(len(times) - 1) // 2]
        return f


# ---------- needs a look ----------
@dataclass
class Stuck:
    """A one-off task that keeps not getting done: still open days after its date, or moved again and again."""
    task: object               # the Task
    waiting: int               # days since its date (0 if it isn't due yet)
    moved: int                 # times its date was changed to a later one

    @property
    def id(self) -> str:
        return self.task.id

    def text(self) -> str:
        """'waiting 12 days · moved 3 times'"""
        parts = [f"waiting {plural(self.waiting, 'day')}"] if self.waiting >= STUCK_DAYS else []
        if self.moved >= STUCK_MOVES or (parts and self.moved):
            parts.append(f"moved {plural(self.moved, 'time')}")
        return " · ".join(parts)


def kept(store, today: date) -> dict[str, str]:
    """Tasks taken off the list with "Keep it", and the day each comes back: only those still to come back."""
    raw = store.settings.get("kept")
    return {k: v for k, v in raw.items() if isinstance(v, str) and v > today.isoformat()} \
        if isinstance(raw, dict) else {}


def stuck_tasks(store, today: date | None = None) -> list[Stuck]:
    """The stuck one-off tasks, the longest stuck first. Routine tasks are left out: a routine that keeps being
    missed shows in the routines' health instead. So are goals' steps: the goal shows how far behind it is."""
    today = today or date.today()
    open_ = [t for t in store.tasks if not t.done and not t.routine_id and not t.goal_id]
    with store.log.guard("read your history"):
        moves = store.log.date_moves([t.id for t in open_])
    hidden = kept(store, today)
    out = []
    for t in open_:
        try:
            waiting = max(0, (today - date.fromisoformat(t.date)).days)
        except ValueError:
            continue
        moved = moves.get(t.id, 0)
        if (waiting >= STUCK_DAYS or moved >= STUCK_MOVES) and t.id not in hidden:
            out.append(Stuck(t, waiting, moved))
    return sorted(out, key=lambda s: (-s.waiting, -s.moved, s.task.priority, s.task.title.lower()))


def keep_for_now(store, task_id: str, today: date | None = None) -> date:
    """"Keep it": the task is still on, so it leaves the list for KEEP_DAYS. Returns the day it comes back."""
    today = today or date.today()
    back = today + timedelta(days=KEEP_DAYS)
    still = {t.id for t in store.tasks if not t.done}
    marks = {k: v for k, v in kept(store, today).items() if k in still}  # (finished or deleted ones go)
    marks[task_id] = back.isoformat()
    store.set_setting("kept", marks)
    return back


@dataclass
class Health:
    """How a routine is holding up over its last HEALTH_DAYS due days (today, still going, left out)."""
    routine: object            # the Routine
    done: int
    due: int
    hint: str = ""             # what its days suggest changing, weak or not (see weekend_hint)

    @property
    def id(self) -> str:
        return self.routine.id

    @property
    def rate(self) -> int | None:
        return pct(self.done, self.due) if self.due >= HEALTH_MIN else None

    @property
    def weak(self) -> bool:
        return self.due >= HEALTH_MIN and 100 * self.done < WEAK * self.due

    def text(self) -> str:
        """'38% · 11 of 29 days', or while it's too new to say: 'new · 2 of 3 days so far'"""
        if not self.due:
            return "new · no days yet"
        if self.rate is None:
            return f"new · {self.done} of {plural(self.due, 'day')} so far"
        return f"{self.rate}% · {self.done} of {self.due} days"


def weekend_hint(days: list[tuple[date, bool]]) -> str:
    """'80% on weekdays, 12% at weekends: drop the weekends?' (or the other way round), when a routine does well
    on one and badly on the other. Single weekdays aren't compared: four or so of each would be mostly chance."""
    week = [done for d, done in days if d.weekday() < 5]
    end = [done for d, done in days if d.weekday() >= 5]
    if len(week) < 4 or len(end) < 4:
        return ""
    a, b = pct(sum(week), len(week)), pct(sum(end), len(end))
    if a >= 60 and b <= 30:
        return f"{a}% on weekdays, {b}% at weekends: drop the weekends?"
    if b >= 60 and a <= 30:
        return f"{b}% at weekends, {a}% on weekdays: drop the weekdays?"
    return ""


def routine_health(routines: list, rows: list[dict], since: str | None) -> list[Health]:
    """The running routines (not one-date ones), weakest first and those too new to say last. Only days the
    routine's present schedule has are counted, so dropping its weekends also drops their misses."""
    by_id = {r.id: r for r in routines if r.active and r.repeat != "once"}
    days: dict[str, dict[date, bool]] = {rid: {} for rid in by_id}
    for row in rows:
        r = by_id.get(row["routine_id"])
        if r is None or row["outcome"] == "paused" or not since or row["day"] < since:
            continue  # (before full records only finished days are known, which would flatter it)
        d = date.fromisoformat(row["day"])
        if r.occurs_on(d):
            days[r.id][d] = days[r.id].get(d, False) or row["outcome"] == "done"
    out = []
    for rid, seen in days.items():
        last = sorted(seen.items())[-HEALTH_DAYS:]
        out.append(Health(by_id[rid], sum(done for _, done in last), len(last), weekend_hint(last)))
    return sorted(out, key=lambda h: (h.rate is None, h.done / h.due if h.due else 0, h.routine.priority,
                                      h.routine.title.lower()))


# ---------- the grid's layout, the same in both apps ----------
def visible_weeks(start: date, today: date, cursor: date, right: int | None, shown: int) -> tuple[int, int | None]:
    """Which weeks fit: (the first week shown, what to remember as `right` next time). Weeks count from the
    grid's first Monday. `right` is the week shown last (None: this week, so new weeks come into view by
    themselves); the cursor's week is always shown."""
    this_week = (today - start).days // 7
    cur = (cursor - start).days // 7
    last = this_week if right is None else right
    if cur > last:
        last = cur
    elif cur < last - shown + 1:
        last = cur + shown - 1
    last = max(min(shown, this_week + 1) - 1, min(last, this_week))
    return last - shown + 1, None if last == this_week else last


def month_marks(start: date, first: int, last: int, min_gap: int = 2) -> list[tuple[int, str]]:
    """(week, "Jan") for each month name over the grid: over the week holding the month's 1st, and over the
    first week shown too, unless that would run into the next name (closer than `min_gap` weeks)."""
    marks = []
    for w in range(max(0, first), last + 1):
        monday = start + timedelta(weeks=w)
        sunday = monday + timedelta(days=6)
        if sunday.day <= 7:  # the 1st is in this week
            marks.append((w, sunday.strftime("%b")))
        elif w == max(0, first):
            marks.append((w, monday.strftime("%b")))
    if len(marks) > 1 and marks[0][0] == max(0, first) and marks[1][0] - marks[0][0] < min_gap:
        marks.pop(0)
    return marks


# ---------- words, the same in both apps ----------
def day_text(x: Day | None, today: date, since: str | None) -> str:
    """The line under the grid for the day the cursor is on: 'Tue 15 Dec · 4 of 6 done · not done: Gym, Water'."""
    if x is None:
        return ""
    name = "Today" if x.day == today else "Yesterday" if (today - x.day).days == 1 else f"{x.day:%a} {x.day.day} {x.day:%b}"
    if x.day > today:
        return name
    if not x.due and not x.done:
        if not x.known and (not since or x.day.isoformat() < since):
            return f"{name} · before LockIN's records"
        return f"{name} · nothing due"
    if not x.known:
        return f"{name} · {x.done} done (only finished tasks were kept then)"
    parts = [name, f"{x.done} of {x.due} {'so far' if x.today else 'done'}"]
    if x.left:
        parts.append(("open: " if x.today else "not done: ") + ", ".join(x.left))
    if x.estimated:
        parts.append("worked out: LockIN wasn't open")
    return " · ".join(parts)


def trend_text(f: Figures) -> str:
    """'up 6 points on the 30 days before', or '' when there's nothing to compare with."""
    if f.rate is None or f.rate_before is None:
        return ""
    d = f.rate - f.rate_before
    return "the same as the 30 days before" if d == 0 else \
        f"{'up' if d > 0 else 'down'} {abs(d)} point{'s' * (abs(d) != 1)} on the 30 days before"


def plural(n: int, what: str) -> str:
    return f"{n} {what}{'s' * (n != 1)}"
