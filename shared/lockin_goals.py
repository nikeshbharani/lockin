"""LockIN's goals: a goal, its steps broken down up to four levels, and which step is on Today.

A goal and its steps are all Goal items, linked by parent_id. A step with smaller steps under it is only a heading:
the ones at the bottom are what you do, in the order they're listed.

- One step of a goal is on Today at a time, as an ordinary task. The next is due the day after it was due, and comes
  once it's done: tomorrow, or if the goal has slipped, at once and still overdue. So finishing one overdue step brings
  the next one, until the goal has caught up.
- A step with its own start date waits for that date, however early the one before it was finished.
- A repeating step comes back on its days until it has been done `times` times. Only then does the next step come. A
  day that was missed stays on Today, overdue, and doesn't count until it's done.
- A goal is behind when its step on Today is overdue, or when it would now be finished later than its plan says. The
  plan is one step a day from the start, and moves only when you change the steps, never when a day slips.
- A deadline can't be earlier than the last day its steps need.

What's done is read from the tasks (GoalView), never counted separately, so unticking, undo and "done on an earlier
day" need no care of their own. Store takes its goal methods from GoalEdits.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from lockin_dates import DAY_NAMES, day_name, fmt_day
from lockin_db import scheduled_on
from lockin_values import _hhmm, _iso_date, _named, _new_id, _priority, _stamp, clean_title

MAX_LEVELS = 4    # of steps, under the goal itself
MAX_TIMES = 1000  # a repeating step's count
STEP_REPEATS = ("daily", "weekdays", "weekends", "days")
LAST_YEAR = 3000  # dates past this are nonsense typed into the database


def _near(v) -> str | None:
    d = _iso_date(v, None)
    return d if d and int(d[:4]) < LAST_YEAR else None


def _day_after(d: date) -> date:
    return d + timedelta(days=1) if d.year < LAST_YEAR else d


@dataclass
class Goal:
    """A goal (no parent_id) or a step of one."""
    title: str
    parent_id: str | None = None
    position: int = 0              # its place among the others under the same parent
    start: str | None = None       # not before this date
    deadline: str | None = None
    # what the task it puts on Today gets
    priority: int = 2
    time: str | None = None
    remind: bool = False
    notes: str = ""
    repeat: str | None = None      # None: done once. Otherwise daily | weekdays | weekends | days
    days: list[int] = field(default_factory=list)   # 0=Mon..6=Sun, for "days"
    times: int | None = None       # a repeating step is done after this many times
    id: str = field(default_factory=_new_id)
    created: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    # kept by LockIN
    planned_end: str | None = None   # a goal: the day its steps were planned to be finished
    skipped_on: str | None = None    # a step: the day you took it off Today, which it stays off for that day
    completed: str | None = None     # the day it was finished

    @classmethod
    def from_dict(cls, d: dict) -> "Goal":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        known["title"] = clean_title(str(known.get("title") or "")) or "Untitled"
        known["notes"] = str(known.get("notes") or "")
        known["priority"] = _priority(known.get("priority") or 2)
        known["time"] = _hhmm(known.get("time"))
        known["remind"] = bool(known.get("remind")) and bool(known["time"])
        for k in ("start", "deadline", "planned_end", "skipped_on", "completed"):
            known[k] = _near(known.get(k))
        known["position"] = known["position"] if isinstance(known.get("position"), int) else 0
        known["days"] = sorted({x for x in known.get("days") or [] if isinstance(x, int) and 0 <= x <= 6})
        known["repeat"] = known.get("repeat") if known.get("repeat") in STEP_REPEATS else None
        if known["repeat"] == "days" and not known["days"]:
            known["repeat"] = None
        times = known.get("times")
        known["times"] = max(1, min(times, MAX_TIMES)) if known["repeat"] and isinstance(times, int) else \
            1 if known["repeat"] else None
        known["created"] = _stamp(known.get("created")) or datetime.now().isoformat(timespec="seconds")
        return cls(**known)

    @property
    def needed(self) -> int:
        """How many times it has to be done."""
        return (self.times or 1) if self.repeat else 1


@dataclass
class Progress:
    """Where a goal, or a step with steps under it, stands."""
    done: int                 # steps finished, of the ones you do
    total: int
    end: date | None          # the day it would be finished, doing a step a day from now (None: no steps, or done)
    behind: int = 0           # days (goals only)
    overdue: int = 0          # days its next step is overdue (goals only)
    misses: int = 0           # days past its deadline it would be finished
    first: date | None = None  # the day its next step is due (goals only)

    @property
    def finished(self) -> bool:
        return self.total > 0 and self.done == self.total


class GoalView:
    """The goals as a tree, with what's done and what's next, on one day. A snapshot: after a change, take a new one."""

    def __init__(self, goals: list[Goal], tasks: list, past: dict[str, dict], today: date):
        self.today = today
        self._steps: dict[str, list[Goal]] = {}      # asked for again and again while drawing, so kept
        self._current: dict[str, Goal | None] = {}
        self._ends: dict[str, dict[str, date]] = {}
        self.by_id = {g.id: g for g in goals}
        kids: dict[str | None, list[Goal]] = {}
        for g in goals:
            kids.setdefault(g.parent_id, []).append(g)
        for xs in kids.values():
            xs.sort(key=lambda g: (g.position, g.created, g.id))
        self._kids = kids
        self.goals = kids.get(None, [])
        self.level: dict[str, int] = {}     # 0 for a goal, 1 to 4 for steps (steps whose parent is gone have none)
        self.root: dict[str, Goal] = {}
        for g in self.goals:
            stack = [(g, 0)]
            while stack:
                x, level = stack.pop()
                self.level[x.id], self.root[x.id] = level, g
                stack += [(k, level + 1) for k in kids.get(x.id, [])]
        # step id -> [(the day it was due, the day it was done)], from the board and from tasks that have left it
        self.ticks: dict[str, list[tuple[date, date]]] = {}
        self.open: dict[str, list] = {}     # step id -> its tasks still to do
        on_board = {t.id for t in tasks}
        done = [(t.goal_id, t.date, t.done_on or t.date) for t in tasks if t.goal_id and t.done]
        done += [(p["goal_id"], p["date"], p["done_on"]) for tid, p in past.items() if tid not in on_board]
        for step, due, on in done:
            if _near(due) and _near(on):
                self.ticks.setdefault(step, []).append((date.fromisoformat(due), date.fromisoformat(on)))
        for t in tasks:
            if t.goal_id and not t.done:
                self.open.setdefault(t.goal_id, []).append(t)

    # ---------- the tree ----------
    def children(self, gid: str) -> list[Goal]:
        return self._kids.get(gid, [])

    def path(self, gid: str) -> list[Goal]:
        """From the goal down to this step."""
        out, g = [], self.by_id.get(gid)
        while g is not None and g.id in self.level and len(out) <= self.level[gid]:
            out.append(g)
            g = self.by_id.get(g.parent_id)
        return out[::-1]

    def under(self, gid: str) -> list[Goal]:
        """This one and everything under it, in the order it's shown."""
        out, stack = [], [self.by_id[gid]]
        while stack:
            g = stack.pop()
            out.append(g)
            stack += reversed(self.children(g.id))
        return out

    def steps(self, gid: str) -> list[Goal]:
        """The steps you do: those with nothing under them, in order. (A goal without steps has none.)"""
        if gid not in self._steps:
            self._steps[gid] = [g for g in self.under(gid) if g.parent_id and not self.children(g.id)]
        return self._steps[gid]

    # ---------- what's done, what's next ----------
    def times_done(self, g: Goal) -> int:
        return min(len(self.ticks.get(g.id, [])), g.needed)

    def is_done(self, g: Goal) -> bool:
        steps = self.steps(g.id)
        return bool(steps) and all(self.times_done(s) >= s.needed for s in steps)

    def current(self, goal: Goal) -> Goal | None:
        """The step whose turn it is."""
        if goal.id not in self._current:
            self._current[goal.id] = next((s for s in self.steps(goal.id) if self.times_done(s) < s.needed), None)
        return self._current[goal.id]

    def task(self, step: Goal):
        """Its task on the board, if it has come."""
        return next(iter(self.open.get(step.id, [])), None)

    def _fits(self, step: Goal, d: date) -> date:
        """The first day from d on that the step can be due: not before it was added, nor before a start date (its
        own, or one it's under), and for a repeating step, one of its days."""
        for g in self.path(step.id):
            d = max(d, datetime.fromisoformat(g.created).date())
            if g.start:
                d = max(d, date.fromisoformat(g.start))
        if step.repeat:
            for i in range(7):
                if scheduled_on({"repeat": step.repeat, "days": step.days}, d + timedelta(days=i)):
                    return d + timedelta(days=i)
        return d

    def due(self, step: Goal) -> date:
        """The day the goal's current step is due: its task's, or the day after the last one done was due."""
        t = self.task(step)
        if t is not None:
            return date.fromisoformat(t.date)
        goal = self.root[step.id]
        d = max([_day_after(due) for s in self.steps(goal.id) for due, _ in self.ticks.get(s.id, [])], default=date.min)
        return self._fits(step, d)

    def comes(self, step: Goal) -> bool:
        """Whether the goal's current step belongs on Today: it's due (or overdue), and you haven't taken it off today."""
        return self.due(step) <= self.today and step.skipped_on != self.today.isoformat()

    def ends(self, goal: Goal) -> dict[str, date]:
        """The day each step, and each one with steps under it, would be finished from now on: what's overdue done
        today, the rest on their days. Finished ones are left out."""
        if goal.id in self._ends:
            return self._ends[goal.id]
        out = self._ends[goal.id] = {}
        d = None  # the day the next one is due, at the earliest
        for s in self.steps(goal.id):
            left = s.needed - self.times_done(s)
            for _ in range(left):
                due = self.due(s) if d is None else self._fits(s, d)
                on, d = max(due, self.today), _day_after(due)
                for g in self.path(s.id):
                    out[g.id] = max(out.get(g.id, on), on)
        return out

    def progress(self, g: Goal, ends: dict[str, date] | None = None) -> Progress:
        steps = self.steps(g.id)
        ends = self.ends(self.root[g.id]) if ends is None else ends
        p = Progress(sum(self.times_done(s) >= s.needed for s in steps), len(steps), ends.get(g.id))
        if p.end and g.deadline:
            p.misses = max(0, (p.end - date.fromisoformat(g.deadline)).days)
        if p.end and not g.parent_id:
            p.first = self.due(self.current(g))
            p.overdue = max(0, (self.today - p.first).days)
            late = (p.end - date.fromisoformat(g.planned_end)).days if g.planned_end else 0
            p.behind = max(0, p.overdue, late)
        return p


# ---------- words, the same in both apps ----------
def _day_word(d: date, today: date) -> str:
    return {0: "today", 1: "tomorrow"}.get((d - today).days) or day_name(d, today)


def _days(n: int) -> str:
    return f"{n} day{'s' * (n != 1)}"


def repeat_text(s: Goal) -> str:
    """'Mon, Wed, Fri'"""
    return ", ".join(DAY_NAMES[i] for i in s.days) if s.repeat == "days" else \
        {"daily": "every day", "weekdays": "weekdays", "weekends": "weekends"}[s.repeat]


def pace_text(g: Goal, p: Progress, today: date) -> str:
    """How a goal is doing: '2 days behind · due 31 Jan', '37 days left', 'on track', 'done 14 Dec', 'no steps yet'."""
    if not p.total:
        return "no steps yet"
    if p.finished:
        return f"done {_day_word(date.fromisoformat(g.completed), today)}" if g.completed else "done"
    left = (date.fromisoformat(g.deadline) - today).days if g.deadline else None
    parts = [f"{_days(p.behind)} behind"] if p.behind else []
    if left is None:
        return parts[0] if parts else "starts " + _day_word(p.first, today) if p.first and p.first > today and not p.done \
            else "on track"
    if p.misses:
        parts.append(f"{_days(p.misses)} past its deadline" if left < 0 else f"misses its deadline by {_days(p.misses)}")
    else:
        parts.append(f"due {_day_word(date.fromisoformat(g.deadline), today)}" if parts or left < 2 else f"{left} days left")
    return " · ".join(parts)


def step_text(v: GoalView, s: Goal) -> str:
    """What's worth knowing about a step beside its name: 'on Today', 'overdue 2 days', 'tomorrow', '4 of 12 times'..."""
    parts, kids = [], v.children(s.id)
    if kids:
        p = v.progress(s, v.ends(v.root[s.id]))
        parts.append(f"{p.done} of {p.total}")
    elif s.repeat:
        parts.append(f"{repeat_text(s)} · {v.times_done(s)} of {s.needed} times")
    done = v.is_done(s)
    if not kids and not done:
        if v.current(v.root[s.id]) is s:
            due = v.due(s)
            parts.append("off Today until tomorrow" if v.task(s) is None and due <= v.today else
                         "on Today" if due == v.today else f"overdue {_days((v.today - due).days)}" if due < v.today else
                         f"comes {_day_word(due, v.today)}")
        elif s.start and s.start > v.today.isoformat():
            parts.append(f"from {day_name(date.fromisoformat(s.start), v.today)}")
    if s.deadline and not done:
        parts.append(f"due {_day_word(date.fromisoformat(s.deadline), v.today)}")
    return " · ".join(parts)


def last_tick(tasks: list, s: Goal):
    """The task that finished this step last, if it's still on the board."""
    return max((t for t in tasks if t.goal_id == s.id and t.done), key=lambda t: t.date, default=None)


def cannot_tick(v: GoalView, s: Goal, tasks: list) -> str:
    """Why a step can't be marked done (or, once done, not done) now. '' if it can."""
    if v.is_done(s):
        return "" if last_tick(tasks, s) else "It was finished over 30 days ago, so it stays done"
    now = v.current(v.root[s.id])
    if now is not s:
        return f"Its turn comes after “{now.title}”"
    due = v.due(s)
    if v.task(s) is not None and due <= v.today:
        return ""
    return f"It comes {_day_word(due, v.today)}" if due > v.today else "You took it off Today: it's back tomorrow"


def cannot_break(v: GoalView, s: Goal) -> str:
    """Why a step can't have steps under it. '' if it can."""
    if v.level[s.id] >= MAX_LEVELS:
        return f"Steps go {MAX_LEVELS} levels deep: this is the last"
    if not v.children(s.id) and (s.repeat or v.is_done(s)):
        return f"“{s.title}” {'repeats' if s.repeat else 'is done'}, so it can't be broken down"
    return ""


def done_text(store, s: Goal) -> str:
    """After a step is ticked: what comes now. 'Done · “Read chapter 2” is on Today now'"""
    v = store.goal_view()
    goal = v.root.get(s.id)
    if goal is None:
        return "Done"
    now = v.current(goal)
    if now is None:
        return f"“{goal.title}” is done. Locked in. ✓"
    due = step_text(v, now).split(" · ")
    if v.task(now) is not None:
        late = next((x for x in due if x.startswith("overdue")), "")
        return f"Done · next: “{now.title}”{', ' + late if late else ''}"
    return f"Done · “{now.title}” {next((x for x in due if x.startswith('comes')), 'is next')}"


class GoalEdits:
    """The store's goal methods. (A part of lockin_core.Store, which has the tasks, saving and undo.)"""
    goals: list[Goal]

    def goal_view(self, today: date | None = None) -> GoalView:
        return GoalView(self.goals, self.tasks, self._past_steps, today or date.today())

    # ---------- keeping Today in step ----------
    def _goals_need_work(self, today: date) -> bool:
        """Whether _follow_goals would change anything, without changing it."""
        if not self.goals and not any(t.goal_id and not t.done for t in self.tasks):
            return False
        v = self.goal_view(today)
        if v.open.keys() - v.root.keys():
            return True
        for goal in v.goals:
            s = v.current(goal)
            if s is not None and v.task(s) is None and v.comes(s):
                return True
        return any(self._out_of_turn(v)) or any(g.completed != self._completed(v, g) for g in self.goals)

    @staticmethod
    def _out_of_turn(v: GoalView):
        """Open goal tasks that shouldn't be on the board: it isn't their step's turn (one before it was reopened, or
        the steps were changed)."""
        for step_id, tasks in v.open.items():
            if step_id in v.root:
                now = v.current(v.root[step_id])
                yield from tasks if now is None or now.id != step_id else tasks[1:]

    @staticmethod
    def _completed(v: GoalView, g: Goal) -> str | None:
        if g.id not in v.level or not v.is_done(g):
            return None
        return max(on for s in v.steps(g.id) for _, on in v.ticks[s.id]).isoformat()

    def _follow_goals(self, today: date) -> bool:
        """Bring the board in line with the goals: the step whose turn it is on Today, no other. Changes nothing when
        it already is, so it runs after every change."""
        if not self._goals_need_work(today):
            return False
        v = self.goal_view(today)
        for t in self.tasks:
            if t.goal_id and not t.done and t.goal_id not in v.root:
                t.goal_id = None  # reopened after its step was deleted: an ordinary task from now on
        self._withdraw([t.id for t in self._out_of_turn(v)], "goal changed")
        v = self.goal_view(today)
        for goal in v.goals:
            s = v.current(goal)
            if s is not None and v.task(s) is None and v.comes(s):
                self.tasks.append(self._step_task(s, goal, v.due(s), today))
        for g in self.goals:
            g.completed = self._completed(v, g)
        return True

    def _withdraw(self, task_ids: list[str], reason: str) -> None:
        """Take steps' tasks off the board: it isn't their turn."""
        self._dropped.update(dict.fromkeys(task_ids, reason))  # recorded with the deletion
        self.tasks = [t for t in self.tasks if t.id not in task_ids]

    def _edit_goal_task(self, t, kw: dict) -> None:
        """A step's task was edited on the board. Once it's done it's done, so the step is the same thing and follows;
        a repeating step keeps its own, as a routine does."""
        for g in self.goals:
            if g.id == t.goal_id and not g.repeat:
                for k in kw.keys() & {"title", "priority", "time", "remind", "notes"}:
                    setattr(g, k, kw[k])

    def _goal_task_deleted(self, t) -> None:
        for g in self.goals:
            if g.id == t.goal_id and not t.done:
                g.skipped_on = date.today().isoformat()  # not today, then: it's back tomorrow

    # ---------- editing goals ----------
    @contextmanager
    def _planning(self, gid: str):
        """Change a goal's steps inside this. Its plan moves by as much as the change adds or takes away (days that
        slipped stay slipped), and deadlines are checked. ValueError: nothing was changed."""
        with self.editing():
            v = self.goal_view()
            if gid not in v.root:
                raise ValueError("It was deleted meanwhile")  # (by another LockIN, with a form open here)
            goal = v.root[gid]
            before = v.ends(goal)
            yield v
            if not any(g.id == goal.id for g in self.goals):
                return  # the goal itself was deleted
            v = self.goal_view()
            after = v.ends(goal)
            if goal.id in after:
                end = after[goal.id]
                if goal.id in before and goal.planned_end:
                    end = date.fromisoformat(goal.planned_end) + (end - before[goal.id])
                goal.planned_end = end.isoformat()
            self._check_deadlines(v, goal, before, after)

    def _check_deadlines(self, v: GoalView, goal: Goal, before: dict, after: dict) -> None:
        saved = self._baseline["goals"]
        for g in v.under(goal.id):
            if not g.deadline:
                continue
            by = date.fromisoformat(g.deadline)
            moved = saved.get(g.id, {}).get("deadline") != g.deadline
            end = after.get(g.id)
            if end and by < end and (moved or g.id not in before or end > before[g.id]):
                raise ValueError(f"“{g.title}” needs until {fmt_day(end.isoformat())}, after its deadline "
                                 f"({fmt_day(g.deadline)})")
            if moved and by < v.today:
                raise ValueError(f"The deadline {fmt_day(g.deadline)} has passed")
            over = next((p for p in v.path(g.id)[:-1] if p.deadline and p.deadline < g.deadline), None)
            if over is not None and (moved or saved.get(over.id, {}).get("deadline") != over.deadline):
                raise ValueError(f"“{over.title}” is due {fmt_day(over.deadline)}, before “{g.title}” "
                                 f"({fmt_day(g.deadline)})")

    @staticmethod
    def _checked(kw: dict, step: bool) -> dict:
        """The fields as they'll be kept. ValueError when they don't make sense together."""
        if "title" in kw:
            kw["title"] = _named(kw["title"], "step" if step else "goal")
        if not step:
            extra = kw.keys() - {"title", "notes", "start", "deadline"}
            if extra:
                raise ValueError(f"A goal has no {', '.join(sorted(extra))}: its steps do")
        if "repeat" in kw:
            if kw["repeat"] is None:
                kw["days"], kw["times"] = [], None
            elif kw["repeat"] not in STEP_REPEATS:
                raise ValueError(f"A step can't repeat “{kw['repeat']}”")
            elif kw["repeat"] == "days" and not kw.get("days"):
                raise ValueError("Pick at least one day")
            elif not isinstance(kw.get("times"), int) or not 1 <= kw["times"] <= MAX_TIMES:
                raise ValueError(f"Say how many times, from 1 to {MAX_TIMES}")
            elif kw["repeat"] != "days":
                kw["days"] = []
        return kw

    def _renumber(self, parent_id: str | None, order: list[Goal]) -> None:
        for i, g in enumerate(order):
            g.parent_id, g.position = parent_id, i

    def add_goal(self, title: str, **kw) -> Goal:
        kw = self._checked({"title": title, **kw}, step=False)
        if kw.get("deadline") and kw["deadline"] < date.today().isoformat():
            raise ValueError(f"The deadline {fmt_day(kw['deadline'])} has passed")
        with self.editing():
            g = Goal(**kw)
            others = self.goal_view().goals
            self.goals.append(g)
            self._renumber(None, others + [g])
        return g

    def add_step(self, parent_id: str, title: str, after: str | None = None, **kw) -> Goal:
        """A step under a goal or another step: last, or right after the step `after`."""
        kw = self._checked({"title": title, **kw}, step=True)
        with self._planning(parent_id) as v:
            parent = v.by_id[parent_id]
            siblings = list(v.children(parent_id))
            if v.level[parent_id] >= MAX_LEVELS:
                raise ValueError(f"Steps go {MAX_LEVELS} levels deep")
            if parent.parent_id and not siblings:
                if parent.repeat:
                    raise ValueError(f"“{parent.title}” repeats, so it can't have steps under it")
                if v.is_done(parent):
                    raise ValueError(f"“{parent.title}” is done already")
            g = Goal(**kw)
            at = next((i + 1 for i, s in enumerate(siblings) if s.id == after), len(siblings))
            self.goals.append(g)
            self._renumber(parent_id, siblings[:at] + [g] + siblings[at:])
        return g

    def update_goal(self, gid: str, **kw) -> None:
        """Edit a goal or a step. Its task on Today, if it's there, follows."""
        with self._planning(gid) as v:
            g = v.by_id[gid]
            kw = self._checked(kw, step=bool(g.parent_id))
            if kw.get("repeat") and v.children(gid):
                raise ValueError(f"“{g.title}” has steps under it, so it can't repeat")
            when = {"start", "repeat", "days"}
            rescheduled = any(k in when and getattr(g, k) != x for k, x in kw.items())
            for k, x in kw.items():
                setattr(g, k, x)
            t = v.task(g)
            if t is not None:
                for k in kw.keys() & {"title", "priority", "time", "remind", "notes"}:
                    setattr(t, k, kw[k])
                    t.reminded = False
            if rescheduled:  # the task on Today, of this step or one under it, goes and comes again for its new day
                self._withdraw([t.id for s in v.under(gid) for t in v.open.get(s.id, [])], "goal changed")

    def move_goal(self, gid: str, by: int) -> bool:
        """Up (-1) or down (1) among the others under the same parent. False at the end."""
        with self._planning(gid) as v:
            g = v.by_id[gid]
            order = list(v.goals if g.parent_id is None else v.children(g.parent_id))
            i = order.index(g)
            if not 0 <= i + by < len(order):
                return False
            order.insert(i + by, order.pop(i))
            self._renumber(g.parent_id, order)
        return True

    def delete_goal(self, gid: str) -> None:
        """A goal or a step, with everything under it. What was done stays in History."""
        with self._planning(gid) as v:
            gone = {g.id for g in v.under(gid)}
            self._withdraw([t.id for i in gone for t in v.open.get(i, [])], "goal deleted")
            self.goals = [g for g in self.goals if g.id not in gone]
