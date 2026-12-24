"""LockIN's terminal Insights tab: a year of days as GitHub-style squares, pale to bright green by how much of each
day's list got done, the figures under it, and what needs a look (stuck tasks). The numbers come from
shared/lockin_insights.py.

Two areas take the arrow keys, one at a time. On the days, ↑↓ move a day (up and down a week's column, as it looks)
and ←→ a week. ↑↓ go round one loop: down the week's column, off its bottom into the list, off the list's bottom
back to the column's top (and the other way with ↑). Insights opens on the first stuck task, if there is one."""
from __future__ import annotations

import curses
from datetime import date, timedelta

from lockin_forms import Colors, cp, fit, put, vlen
from lockin_insights import WEEKS, Insights, day_text, month_marks, plural, trend_text, visible_weeks

LABEL_W = 5   # "Mon  " left of the squares
CELL_W = 2    # a square and the gap after it
# Without 256 colours the shade is in the glyph: nothing due, none done, then a third, two thirds, most, all
GLYPHS = ("·", "□", "░", "▒", "▓", "█")
WEEKDAY_LABELS = {0: "Mon", 2: "Wed", 4: "Fri"}
PRI_SHORT = {1: "!!!", 2: "!! ", 3: "!  "}
PRI_COLOR = {1: Colors.HIGH, 2: Colors.MED, 3: Colors.LOW}


def heat_cell(level: int | None) -> tuple[str, int]:
    """The glyph and attribute for a square of this shade."""
    i = 0 if level is None else level + 1
    glyph = "■" if Colors.heat_colours else GLYPHS[i]
    if Colors.mono:
        return glyph, curses.A_DIM if i < 2 else 0
    attr = cp(Colors.HEAT[i])
    if not Colors.heat_colours and i >= 4:
        attr |= curses.A_BOLD
    return glyph, attr


class InsightsTab:
    KEYS_UPDOWN = {curses.KEY_UP: -1, "k": -1, curses.KEY_DOWN: 1, "j": 1}
    KEYS_WEEK = {curses.KEY_LEFT: -7, curses.KEY_RIGHT: 7, curses.KEY_PPAGE: -28, curses.KEY_NPAGE: 28}
    HINTS = ["↑↓ day", "←→ week", "f filter", "h history", "Tab today", "? keys", "q quit"]
    DROP = ["Tab today", "h history", "←→ week", "↑↓ day"]
    # on a stuck task picked in the list
    STUCK_HINTS = ["␣ done", "t tomorrow", "e edit", "d drop", "w keep it a week", "↑ days", "q quit"]
    STUCK_DROP = ["↑ days", "e edit"]

    def __init__(self, store):
        self.store = store
        self.key = "all"            # the filter: all, routines, tasks, routine:<id>
        self.cursor: date | None = None  # the day the line under the grid tells about; None: today
        self.right = None           # the week shown furthest right (0 = the grid's first week); None: this week
        self.sel: int | None = None  # the item picked in "Needs a look"; None: the days have the arrow keys
        self.scroll = 0             # first line shown below the day line, when it doesn't all fit
        self._cache = None

    # ---------- data ----------
    def data(self, today: date) -> Insights:
        """Read once per change to the database or the day, not on every key."""
        # another process's save changes the stamp; this one's own changes show in the tasks and routines
        st = self.store
        stamp = (st.log.stamp(), today, hash(tuple((t.id, t.title, t.done, t.date, t.priority) for t in st.tasks)),
                 hash(tuple((r.id, r.title, r.time, r.priority) for r in st.routines)), str(st.settings.get("kept")))
        if not self._cache or self._cache[0] != stamp:
            self._cache = (stamp, Insights(self.store, today))
        return self._cache[1]

    def filters(self, ins: Insights) -> list[tuple[str, str]]:
        fs = ins.filters()
        if self.key not in dict(fs):
            self.key = "all"  # its routine was deleted
        return fs

    def items(self, today: date) -> list:
        """What's listed under "Needs a look": the stuck tasks."""
        return self.data(today).stuck

    def selected(self, today: date):
        """The item picked in the list, or None."""
        items = self.items(today)
        if self.sel is None or not items:
            self.sel = None
            return None
        self.sel = max(0, min(self.sel, len(items) - 1))
        return items[self.sel]

    def opened(self, today: date) -> None:
        """Coming to the tab: on the first stuck task if there is one, or else on today."""
        self.cursor, self.right = today, None
        self.sel = 0 if self.items(today) else None

    def day(self, today: date) -> date:
        start = self.data(today).start
        self.cursor = max(start, min(self.cursor or today, today))
        return self.cursor

    # ---------- keys ----------
    def key_press(self, ch, today: date) -> bool:
        """True if the key was for this tab."""
        d = self.day(today)
        n = len(self.items(today))
        if self.selected(today) is not None:  # the list has the arrow keys
            if ch in self.KEYS_UPDOWN:
                step = self.KEYS_UPDOWN[ch]
                if step < 0 and self.sel == 0:
                    self.sel = None  # ↑ on the first: up to the days, on the day picked
                elif step > 0 and self.sel == n - 1:
                    self.sel = None  # ↓ on the last: round to the top of the days (that week's Monday)
                    self.cursor = max(self.data(today).start, d - timedelta(days=d.weekday()))
                else:
                    self.sel += step
                return True
            if ch == "\x1b":
                self.sel = None
                return True
            if ch in self.KEYS_WEEK or ch in (curses.KEY_HOME, curses.KEY_END, "g", "G", "f", "F"):
                self.sel = None  # a key for the days: they take it from here
            else:
                return False
        if ch in self.KEYS_UPDOWN:
            step = self.KEYS_UPDOWN[ch]
            monday = d - timedelta(days=d.weekday())
            bottom = min(monday + timedelta(days=6), today)  # Sunday, or today in this week
            if step < 0 and d > monday:
                self.cursor = d - timedelta(days=1)
            elif step > 0 and d < bottom:
                self.cursor = d + timedelta(days=1)
            elif n:  # off the column's top or bottom: round into the list, at its last or first
                self.sel = n - 1 if step < 0 else 0
            else:  # nothing stuck: round the column itself
                self.cursor = bottom if step < 0 else monday
            self.day(today)
        elif ch in self.KEYS_WEEK:
            self.cursor = d + timedelta(days=self.KEYS_WEEK[ch])
            self.day(today)  # (kept within the year and not past today)
        elif ch in (curses.KEY_HOME, "g"):
            self.cursor = self.data(today).start
        elif ch in (curses.KEY_END, "G"):
            self.cursor = today
        elif ch in ("f", "F"):
            fs = [k for k, _ in self.filters(self.data(today))]
            self.key = fs[(fs.index(self.key) + (1 if ch == "f" else -1)) % len(fs)]
        else:
            return False
        return True

    def hints(self, width: int, today: date) -> str:
        picked = self.selected(today) is not None
        hints = list(self.STUCK_HINTS if picked else self.HINTS)
        for h in self.STUCK_DROP if picked else self.DROP:
            if len("  ".join(hints)) <= width:
                break
            hints.remove(h)
        return "  ".join(hints)

    # ---------- drawing ----------
    def draw(self, scr, top: int, bottom: int, W: int, today: date) -> None:
        ins = self.data(today)
        rows = bottom - top
        if rows < 9 or W < 24:
            msg = "Make the window bigger to see Insights"
            put(scr, top + max(0, rows // 2 - 1), max(1, (W - len(msg)) // 2), fit(msg, W - 2), cp(Colors.DIM))
            return
        fs = self.filters(ins)
        days = ins.days(self.key)
        f = ins.figures(self.key)
        cursor = self.day(today)
        picked = self.selected(today)

        # The squares and the day line stay put; what's under them scrolls when it doesn't all fit, following
        # the item picked in the list. Blank lines go first when the window is short.
        lines: list[tuple] = [("totals",), ("gap",)]
        lines.append(("stat", "Streak", f"{plural(f.streak, 'day')} · longest {f.longest}"))
        if f.rate is not None:
            trend = trend_text(f)
            lines.append(("stat", "30 days", f"{f.rate}% of what was due got done" + (f" · {trend}" if trend else "")))
        lines.append(("stat", "This week", f"{f.week_done} of {f.week_due} done" if f.week_due else "nothing due yet"))
        if f.best:
            lines.append(("stat", "Weekdays", f"best {f.best[0]} {f.best[1]}% · toughest {f.toughest[0]} {f.toughest[1]}%"))
        if f.half_by:
            lines.append(("stat", "Timing", f"half your tasks done by {f.half_by}"))
        items = self.items(today)
        lines.append(("gap",))
        lines.append(("head", "Needs a look", plural(len(items), "stuck task") if items else "nothing right now"))
        lines += [("stuck", i, it) for i, it in enumerate(items)]

        spare = rows - (1 + 8 + 1)  # filters, months and days, the day line
        gaps = 3 if spare >= 3 + 6 else 1 if spare >= 1 + 5 else 0  # (keep room for the figures)
        y = top
        self.draw_filters(scr, y, W, fs)
        y += 1 + (gaps >= 3)
        y = self.draw_grid(scr, y, W, ins, days, cursor, today)
        y += gaps >= 3
        x = ins.day(self.key, cursor)
        line = day_text(x, today, ins.since)
        name, _, rest = line.partition(" · ")
        dim = picked is not None  # the list has the keys now
        put(scr, y, 2, fit(name, W - 4), cp(Colors.DIM) if dim else cp(Colors.ACCENT) | curses.A_BOLD)
        if rest:
            put(scr, y, 2 + vlen(name), fit(" · " + rest, max(0, W - 4 - vlen(name))), cp(Colors.DIM))
        y += 1 + (gaps >= 1)
        self.draw_below(scr, y, bottom, W, lines, f, picked)

    def draw_below(self, scr, top: int, bottom: int, W: int, lines: list[tuple], f, picked) -> None:
        rows = bottom - top
        if rows <= 0:
            return
        at = next((n for n, ln in enumerate(lines) if ln[0] == "stuck" and ln[1] == self.sel), None)
        if at is None:
            self.scroll = 0
        else:  # keep the picked one on screen, with its heading when that fits
            head = next(n for n, ln in enumerate(lines) if ln[0] == "head")
            if at - head < rows and (self.scroll > head or self.sel == 0):
                self.scroll = min(self.scroll, head)
            if at < self.scroll:
                self.scroll = at
            elif at >= self.scroll + rows:
                self.scroll = at - rows + 1
        self.scroll = max(0, min(self.scroll, len(lines) - rows))
        for n, ln in enumerate(lines[self.scroll:self.scroll + rows]):
            y = top + n
            if ln[0] == "totals":
                self.draw_totals(scr, y, W, f)
            elif ln[0] == "stat":
                put(scr, y, 2, ln[1], cp(Colors.DIM))
                put(scr, y, 13, fit(ln[2], max(0, W - 15)))
            elif ln[0] == "head":
                put(scr, y, 2, ln[1], cp(Colors.ACCENT) | curses.A_BOLD)
                put(scr, y, 2 + len(ln[1]), fit(f" · {ln[2]}", max(0, W - 4 - len(ln[1]))), cp(Colors.DIM))
            elif ln[0] == "stuck":
                self.draw_stuck(scr, y, W, ln[2], ln[2] is picked)
        if self.scroll > 0:
            put(scr, top, W - 3, "▲", cp(Colors.DIM))
        if self.scroll + rows < len(lines):
            put(scr, bottom - 1, W - 3, "▼", cp(Colors.DIM))

    def draw_stuck(self, scr, y: int, W: int, s, selected: bool) -> None:
        """  !!  Plan the trip                               waiting 12 days · moved 3 times"""
        t = s.task
        sel = cp(Colors.SEL) if selected else 0
        if selected:
            put(scr, y, 0, " " * W, sel)
        put(scr, y, 4, PRI_SHORT[t.priority], (sel if selected else cp(PRI_COLOR[t.priority])) | curses.A_BOLD)
        why = s.text()
        x_why = max(8 + 12, W - 5 - len(why))
        put(scr, y, 8, fit(t.title, max(4, x_why - 2 - 8)), sel)
        put(scr, y, x_why, fit(why, max(0, W - 5 - x_why)), sel if selected else cp(Colors.HIGH if s.waiting >= 7 else Colors.DIM))

    def draw_filters(self, scr, y: int, W: int, fs: list[tuple[str, str]]) -> None:
        """Show  All  Routines  Tasks  ⟳ Gym 1/3. One routine at a time: f goes through them after Tasks."""
        routines = fs[3:]
        chips = [(k, label) for k, label in fs[:3]]
        if self.key.startswith("routine:"):
            i = [k for k, _ in routines].index(self.key)
            chips.append((self.key, f"⟳ {dict(fs)[self.key]}  {i + 1}/{len(routines)}"))
        elif routines:
            chips.append(("", "⟳ one routine"))
        x = 2
        put(scr, y, x, "Show", cp(Colors.DIM))
        x += 6
        for k, label in chips:
            text = f" {label} "
            room = W - 2 - x
            if room < 6:
                break
            text = fit(text, room)
            put(scr, y, x, text, (curses.A_REVERSE | curses.A_BOLD | cp(Colors.ACCENT)) if k == self.key else cp(Colors.DIM))
            x += vlen(text) + 1

    def draw_grid(self, scr, y: int, W: int, ins: Insights, days, cursor: date, today: date) -> int:
        """Month names, then a row per weekday (Monday on top) and a column per week. Returns the line after."""
        x0 = 2 + LABEL_W
        shown = max(1, min(WEEKS, (W - x0 - 2) // CELL_W))
        first, self.right = visible_weeks(ins.start, today, cursor, self.right, shown)
        last = first + shown - 1
        for w, month in month_marks(ins.start, first, last):
            put(scr, y, x0 + (w - first) * CELL_W, month, cp(Colors.DIM))
        y += 1
        for wd, label in WEEKDAY_LABELS.items():
            put(scr, y + wd, 2, label, cp(Colors.DIM))
        for w in range(max(0, first), last + 1):
            for wd in range(7):
                d = ins.start + timedelta(weeks=w, days=wd)
                if d > today:
                    break
                glyph, attr = heat_cell(days[(d - ins.start).days].level)
                if d == cursor:  # the day the line below tells about: its shade is in that line
                    glyph, attr = "▣", (cp(Colors.DIM) if self.sel is not None else cp(Colors.ACCENT)) | curses.A_BOLD
                put(scr, y + wd, x0 + (w - first) * CELL_W, glyph, attr)
        if first > 0:
            put(scr, y + 3, x0 - 2, "‹", cp(Colors.DIM))  # more to the left
        return y + 7

    def draw_totals(self, scr, y: int, W: int, f) -> None:
        """'312 done in the past year · on 120 days' and, on the right, the key to the shades."""
        text = f"{f.total} done in the past year" + (f" · on {plural(f.active_days, 'day')}" if f.total else "")
        legend_w = len("Less ") + 5 * CELL_W + len("More")
        lx = W - 2 - legend_w
        if lx < 2 + len(text) + 3:  # no room for both: the words matter more
            put(scr, y, 2, fit(text, W - 4))
            return
        put(scr, y, 2, text)
        put(scr, y, lx, "Less", cp(Colors.DIM))
        x = lx + len("Less ")
        for lv in (0, 1, 2, 3, 4):
            put(scr, y, x, *heat_cell(lv))
            x += CELL_W
        put(scr, y, x, "More", cp(Colors.DIM))
