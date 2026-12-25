"""LockIN's terminal Goals tab: every goal with how far it is and what's next, and inside a goal its steps, up to
four levels deep. Which step is on Today, and every rule, is in shared/lockin_goals.py."""
from __future__ import annotations

import curses
from datetime import date

from lockin_forms import (Colors, cp, fit, goal_form, put, step_form, strike, validate_goal, validate_step, vlen)
from lockin_goals import MAX_LEVELS, Goal, GoalView, pace_text, step_text

BAR_W = 12
PRI_SHORT = {1: "!!!", 2: "!! ", 3: "!  "}
PRI_COLOR = {1: Colors.HIGH, 2: Colors.MED, 3: Colors.LOW}


def brief(text: str, room: int, title: str, first: bool = True) -> str:
    """The details beside a title, with some left out when both don't fit in `room`: the title matters more. They go
    from the front (a step's days and count, before when it's due), or from the back (a goal's deadline)."""
    parts = text.split(" · ")
    while len(parts) > 1 and vlen(title) + 2 + vlen(" · ".join(parts)) > room:
        parts.pop(0 if first else -1)
    return " · ".join(parts)


class GoalsTab:
    HINTS = ["a add goal", "⏎ open", "e edit", "d delete", "u/r undo/redo", "Tab insights", "? keys", "q quit"]
    DROP = ["Tab insights", "u/r undo/redo", "e edit", "d delete"]
    INSIDE = ["␣ done", "a add step", "b break down", "e edit", "d delete", "⇧↑↓ move", "u/r undo/redo", "Esc back", "? keys",
              "q quit"]
    INSIDE_DROP = ["u/r undo/redo", "⇧↑↓ move", "e edit", "d delete", "q quit", "b break down"]
    MOVES = {curses.KEY_SR: -1, "K": -1, curses.KEY_SF: 1, "J": 1}  # (Shift+↑ ↓)
    ENTER = ("\n", "\r", curses.KEY_ENTER)

    def __init__(self, app):
        self.app, self.store = app, app.store
        self.inside: str | None = None  # the goal that's open; None: the list of goals
        self.sel: str | None = None     # the goal, or the step inside one, that's picked
        self.at = 0                     # its row, for when it's gone
        self.folded: set[str] = set()
        self.scroll = 0

    # ---------- what's shown ----------
    def rows(self, v: GoalView) -> list[Goal]:
        """The rows that can be picked: the goals (finished ones last), or the open goal's steps that aren't folded."""
        if self.inside not in v.by_id:
            self.inside = None  # it was deleted
        if self.inside is None:
            return sorted(v.goals, key=v.is_done)
        out, hidden = [], set()
        for g in v.under(self.inside)[1:]:
            if g.parent_id in hidden:
                hidden.add(g.id)
                continue
            out.append(g)
            if g.id in self.folded:
                hidden.add(g.id)
        return out

    def picked(self, rows: list[Goal]) -> Goal | None:
        i = next((n for n, g in enumerate(rows) if g.id == self.sel), None)
        self.at = max(0, min(self.at, len(rows) - 1)) if i is None else i
        self.sel = rows[self.at].id if rows else None
        return rows[self.at] if rows else None

    def show(self, gid: str) -> None:
        """Open the goal a step is in, on that step."""
        v = self.store.goal_view()
        path = v.path(gid)
        if path:
            self.inside, self.sel = (path[0].id, gid) if len(path) > 1 else (None, gid)
            self.folded -= {g.id for g in path[:-1]}

    # ---------- drawing ----------
    def info(self) -> str:
        """The header's right-hand side."""
        n = len(self.store.goal_view().goals)
        return f"{n} goal{'s' * (n != 1)}" if n and not self.inside else ""

    def hints(self, width: int) -> str:
        hints, drop = (list(self.INSIDE), self.INSIDE_DROP) if self.inside else (list(self.HINTS), self.DROP)
        for h in drop:
            if len("  ".join(hints)) <= width:
                break
            hints.remove(h)
        return "  ".join(hints)

    def draw(self, scr, top: int, bottom: int, W: int, today: date) -> None:
        v = self.store.goal_view(today)
        rows = self.rows(v)
        cur = self.picked(rows)
        if self.inside is None:
            if not rows:
                self.empty(scr, top, bottom, W, "No goals yet. Press  a  to add one, then give it steps.")
                return
            lines = [("gap",)]
            for g in rows:
                lines += [("goal", g), ("next", g), ("gap",)]
        else:
            goal = v.by_id[self.inside]
            self.draw_goal(scr, top, W, v, goal, False)
            top += 2
            if not rows:
                self.empty(scr, top, bottom, W, "No steps yet. Press  a  to add the first: it goes on Today.")
                return
            lines = [("step", g) for g in rows]
        n = bottom - top
        if n <= 0:
            return
        at = [i for i, ln in enumerate(lines) if len(ln) > 1 and ln[1] is cur]
        self.scroll = max(0, min(max(min(self.scroll, at[0] - (at[0] == 1)), at[-1] - n + 1), at[0], len(lines) - n)
                          if n > 1 else at[0])
        for y, ln in enumerate(lines[self.scroll:self.scroll + n], top):
            if ln[0] == "goal":
                self.draw_goal(scr, y, W, v, ln[1], ln[1] is cur)
            elif ln[0] == "next":
                self.draw_next(scr, y, W, v, ln[1])
            elif ln[0] == "step":
                self.draw_step(scr, y, W, v, ln[1], ln[1] is cur)
        if self.scroll > 0:
            put(scr, top, W - 2, "↑", cp(Colors.DIM))
        if self.scroll + n < len(lines):
            put(scr, bottom - 1, W - 2, "↓", cp(Colors.DIM))

    @staticmethod
    def empty(scr, top, bottom, W, text) -> None:
        put(scr, min(top + 1, max(top, bottom - 1)), max(1, (W - vlen(text)) // 2), text, cp(Colors.DIM))

    def draw_goal(self, scr, y: int, W: int, v: GoalView, g: Goal, selected: bool) -> None:
        """  ◎ Learn Rust                    █████░░░░░░░  5 of 12 · 37 days left"""
        p = v.progress(g)
        sel = cp(Colors.SEL) if selected else 0
        if selected:
            put(scr, y, 0, " " * W, sel)
        late = p.behind or p.misses
        quiet = sel if selected else cp(Colors.DIM)
        put(scr, y, 2, "◎", sel if selected else cp(Colors.OK if p.finished else Colors.ACCENT))
        pace = pace_text(g, p, v.today)
        count = f"{p.done} of {p.total}" if p.total else ""
        pace = brief(pace, W - 8 - vlen(count) - 3 * bool(count), g.title, first=False)
        right = " · ".join(x for x in (count, pace) if x)
        x_right = max(4 + 10, W - 4 - vlen(right))
        x_bar = x_right - BAR_W - 2
        bar = p.total and x_bar >= 4 + 16  # (narrow: the numbers say it)
        put(scr, y, 4, fit(g.title, max(4, (x_bar if bar else x_right) - 2 - 4)), sel | (0 if p.finished else curses.A_BOLD))
        if bar:
            full = round(BAR_W * p.done / p.total)
            full = max(full, 1) if p.done else full
            full = min(full, BAR_W - 1) if not p.finished else full  # (full means done)
            put(scr, y, x_bar, "█" * full, cp(Colors.OK_SEL if selected else Colors.OK))
            put(scr, y, x_bar + full, "░" * (BAR_W - full), quiet)
        put(scr, y, x_right, fit(count + (" · " if count else ""), max(0, W - 2 - x_right)), quiet)
        x = x_right + vlen(count) + (3 if count else 0)
        put(scr, y, x, fit(pace, max(0, W - 2 - x)), sel if selected else cp(Colors.HIGH if late else Colors.OK if p.finished else Colors.DIM))

    @staticmethod
    def draw_next(scr, y: int, W: int, v: GoalView, g: Goal) -> None:
        s = v.current(g)
        if s is None:
            return
        where = brief(step_text(v, s), W - 8, f"Next: {s.title}")
        x = max(4 + 12, W - 4 - vlen(where))
        put(scr, y, 4, fit(f"Next: {s.title}", max(4, x - 2 - 4)), cp(Colors.DIM))
        put(scr, y, x, fit(where, max(0, W - 2 - x)), cp(Colors.HIGH if v.due(s) < v.today else Colors.DIM))

    def draw_step(self, scr, y: int, W: int, v: GoalView, s: Goal, selected: bool) -> None:
        """  ▾ Basics                                   2 of 3
            [ ] !!  Read chapter 3                 on Today"""
        sel = cp(Colors.SEL) if selected else 0
        quiet = sel if selected else cp(Colors.DIM)
        if selected:
            put(scr, y, 0, " " * W, sel)
        kids, done = v.children(s.id), v.is_done(s)
        now = v.current(v.root[s.id]) is s
        x = 2 + 3 * (v.level[s.id] - 1)
        if kids:
            put(scr, y, x, "▸" if s.id in self.folded else "▾", quiet)
            x += 2
        elif done:
            put(scr, y, x, "[✓]", (cp(Colors.OK_SEL if selected else Colors.OK)) | curses.A_BOLD)
            x += 4
        else:
            put(scr, y, x, "[ ]", (sel | curses.A_BOLD) if now else quiet)
            x += 4
            if s.priority != 2:
                put(scr, y, x, PRI_SHORT[s.priority], (sel if selected else cp(PRI_COLOR[s.priority])) | curses.A_BOLD)
                x += 4
        text = brief(step_text(v, s), W - 4 - x, s.title)
        x_text = max(x + 6, W - 4 - vlen(text))
        title = fit(s.title, max(4, x_text - 2 - x))
        put(scr, y, x, strike(title) if done else title,
            (sel | curses.A_DIM if selected else cp(Colors.DIM)) if done else sel | (curses.A_BOLD if kids or now else 0))
        late = now and v.due(s) < v.today
        put(scr, y, x_text, fit(text, max(0, W - 2 - x_text)),
            sel if selected else cp(Colors.HIGH if late else Colors.OK if now and v.task(s) is not None else Colors.DIM))

    # ---------- keys ----------
    def key(self, ch) -> None:
        app = self.app
        v = self.store.goal_view()
        rows = self.rows(v)
        cur = self.picked(rows)
        H = app.scr.getmaxyx()[0]
        page = max(1, (H - 8) // (1 if self.inside else 3))
        to = None
        if ch in (curses.KEY_UP, curses.KEY_DOWN):
            to = app.arrows.step(ch, self.at, len(rows))
        elif ch in ("j", "k"):
            to = (self.at + (1 if ch == "j" else -1)) % max(1, len(rows))
        elif ch in (curses.KEY_HOME, "g"):
            to = 0
        elif ch in (curses.KEY_END, "G"):
            to = len(rows) - 1
        elif ch in (curses.KEY_NPAGE, curses.KEY_PPAGE):
            to = max(0, min(self.at + (page if ch == curses.KEY_NPAGE else -page), len(rows) - 1))
        if to is not None:
            if rows:
                self.at, self.sel = to, rows[to].id
        elif ch == "\x1b" and self.inside:
            self.sel, self.inside, self.scroll = self.inside, None, 0
        elif ch in ("a", "n", "+"):
            self.add(v, cur)
        elif cur is None:
            pass
        elif ch in ("e",) or ch in self.ENTER and self.inside:
            self.edit(v, cur)
        elif ch in ("d", curses.KEY_DC):
            self.delete(v, cur)
        elif ch in self.MOVES:
            if not self.change(f"move “{cur.title}”", lambda: self.store.move_goal(cur.id, self.MOVES[ch])):
                return
        elif self.inside is None:
            if ch in self.ENTER or ch in (" ", "x", curses.KEY_RIGHT):
                self.open(v, cur)
        elif ch == "b":
            self.add(v, cur, under=True)
        elif ch in (" ", "x"):
            self.tick(v, cur)
        elif ch in (curses.KEY_LEFT, curses.KEY_RIGHT):
            if v.children(cur.id) and (cur.id in self.folded) == (ch == curses.KEY_RIGHT):
                self.folded ^= {cur.id}
            elif ch == curses.KEY_LEFT and cur.parent_id != self.inside:
                self.sel = cur.parent_id  # up to what it's under

    def open(self, v: GoalView, g: Goal) -> None:
        """Into a goal, on the step whose turn it is."""
        s = v.current(g) or next(iter(v.children(g.id)), None)
        self.inside, self.scroll, self.at = g.id, 0, 0
        self.sel = s.id if s else None
        if s:
            self.show(s.id)

    def change(self, label: str, action) -> bool:
        """A change that can be refused (a deadline in the way, say): then it says why."""
        try:
            self.app.do(label, action)
            return True
        except ValueError as e:
            self.app.msg, self.app.msg_bad = str(e), True
            return False

    def add(self, v: GoalView, cur: Goal | None, under: bool = False) -> None:
        """A goal in the list. Inside one, a step after the picked one, or with `under`, one it's broken down into."""
        app, store, order = self.app, self.store, self.store.date_order
        made = []
        if self.inside is None:
            def save(values):  # (saved by the form, so that it stays open and says why if it can't be)
                kw = validate_goal(values, order=order)
                app.do(f"add goal “{kw['title'].strip()}”", lambda: made.append(store.add_goal(**kw)))
                return kw
            if goal_form(None, order).run(app.scr, save):
                self.open(store.goal_view(), made[0])
                app.msg = f"Added “{made[0].title}”: now its first step (a)"
            return
        if under and v.level[cur.id] >= MAX_LEVELS:
            app.msg = f"Steps go {MAX_LEVELS} levels deep: this is the last"
            return
        parent = v.by_id[cur.id if under else cur.parent_id if cur else self.inside]
        if under and not v.children(cur.id) and (cur.repeat or v.is_done(cur)):
            app.msg = f"“{cur.title}” {'repeats' if cur.repeat else 'is done'}, so it can't be broken down"
            return

        def save(values):
            kw = validate_step(values, order=order)
            app.do(f"add “{kw['title'].strip()}”", lambda: made.append(
                store.add_step(parent.id, after=None if under or not cur else cur.id, **kw)))
            return kw
        if step_form(None, parent.title, order=order).run(app.scr, save):
            self.show(made[0].id)
            now = store.goal_view()
            here = now.task(now.by_id[made[0].id]) is not None
            app.msg = f"Added “{made[0].title}”" + (": it's on Today" if here else "")

    def edit(self, v: GoalView, g: Goal) -> None:
        app, store, order = self.app, self.store, self.store.date_order
        step = bool(g.parent_id)

        def save(values):
            kw = (validate_step if step else validate_goal)(values, g, order)
            app.do(f"edit “{g.title}”", lambda: store.update_goal(g.id, **kw))
            return kw
        form = step_form(g, "", bool(v.children(g.id)), order) if step else goal_form(g, order)
        if form.run(app.scr, save):
            app.msg = f"{'Step' if step else 'Goal'} updated"

    def delete(self, v: GoalView, g: Goal) -> None:
        n = len(v.steps(g.id)) if v.children(g.id) else 0

        def go():
            if self.change(f"delete “{g.title}”", lambda: self.store.delete_goal(g.id)):
                self.app.msg = f"Deleted “{g.title}”  (u to undo)"
        if g.parent_id and not n:
            go()  # one step: undo is enough, as for a task
        else:
            self.app.confirm = (f"Delete “{g.title}”" + (f" and its {n} step{'s' * (n != 1)}" if n else "") + "?", go)

    def tick(self, v: GoalView, s: Goal) -> None:
        """Space: the step on Today is done. On a finished step: not done after all."""
        app, now = self.app, v.current(v.root[s.id])
        if v.children(s.id):
            self.folded ^= {s.id}
        elif v.is_done(s):
            t = max((t for t in self.store.tasks if t.goal_id == s.id and t.done), key=lambda t: t.date, default=None)
            if t is None:
                app.msg = "It was finished over 30 days ago, so it stays done"
            else:
                app.do(f"reopen “{s.title}”", lambda: self.store.toggle(t.id))
                app.msg = f"Reopened “{s.title}”  (u to undo)"
        elif now is not s:
            app.msg = f"Its turn comes after “{now.title}”"
        elif v.task(s) is None:
            app.msg = f"It {step_text(v, s).split(' · ')[-1]}" if v.due(s) > v.today else "You took it off Today: it's back tomorrow"
        else:
            t = v.task(s)
            app.do(f"tick “{s.title}”", lambda: self.store.toggle(t.id))
            app.msg = done_text(self.store, s)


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
