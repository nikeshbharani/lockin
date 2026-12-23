"""LockIN's terminal Insights tab: a year of days as GitHub-style squares, pale to bright green by how much of each
day's list got done, and the figures under it. The numbers come from shared/lockin_insights.py."""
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
    KEYS_DAY = {curses.KEY_UP: -1, "k": -1, curses.KEY_DOWN: 1, "j": 1}
    KEYS_WEEK = {"[": -7, "]": 7, curses.KEY_SLEFT: -7, curses.KEY_SRIGHT: 7,
                 curses.KEY_PPAGE: -28, curses.KEY_NPAGE: 28}
    HINTS = ["↑↓ day", "[ ] week", "f filter", "h history", "Tab today", "? keys", "q quit"]
    DROP = ["[ ] week", "Tab today", "h history", "↑↓ day"]

    def __init__(self, store):
        self.store = store
        self.key = "all"            # the filter: all, routines, tasks, routine:<id>
        self.cursor: date | None = None  # the day the line under the grid tells about; None: today
        self.right = None           # the week shown furthest right (0 = the grid's first week); None: this week
        self._cache = None

    # ---------- data ----------
    def data(self, today: date) -> Insights:
        """Read once per change to the database or the day, not on every key."""
        # another process's save changes the stamp; this one's own changes show in the tasks and routines
        stamp = (self.store.log.stamp(), today, hash(tuple((t.id, t.title, t.done, t.date) for t in self.store.tasks)),
                 hash(tuple((r.id, r.title, r.time, r.priority) for r in self.store.routines)))
        if not self._cache or self._cache[0] != stamp:
            self._cache = (stamp, Insights(self.store, today))
        return self._cache[1]

    def filters(self, ins: Insights) -> list[tuple[str, str]]:
        fs = ins.filters()
        if self.key not in dict(fs):
            self.key = "all"  # its routine was deleted
        return fs

    def day(self, today: date) -> date:
        start = self.data(today).start
        self.cursor = max(start, min(self.cursor or today, today))
        return self.cursor

    # ---------- keys ----------
    def key_press(self, ch, today: date) -> bool:
        """True if the key was for this tab."""
        d = self.day(today)
        if ch in self.KEYS_DAY or ch in self.KEYS_WEEK:
            step = self.KEYS_DAY.get(ch) or self.KEYS_WEEK[ch]
            self.cursor = d + timedelta(days=step)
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

    def hints(self, width: int) -> str:
        hints = list(self.HINTS)
        for h in self.DROP:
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

        # what goes under the grid, most useful first; blank lines go before anything is left out
        stats = [("Streak", f"{plural(f.streak, 'day')} · longest {f.longest}")]
        if f.rate is not None:
            trend = trend_text(f)
            stats.append(("30 days", f"{f.rate}% of what was due got done" + (f" · {trend}" if trend else "")))
        stats.append(("This week", f"{f.week_done} of {f.week_due} done" if f.week_due else "nothing due yet"))
        if f.best:
            stats.append(("Weekdays", f"best {f.best[0]} {f.best[1]}% · toughest {f.toughest[0]} {f.toughest[1]}%"))
        if f.half_by:
            stats.append(("Timing", f"half your tasks done by {f.half_by}"))

        # rows: filters, gap, months, 7 days, gap, day line, gap, totals, gap, stats
        need = 1 + 1 + 8 + 1 + 1 + 1 + 1 + 1 + len(stats)
        gaps = max(0, min(4, 4 - (need - rows)))  # how many of the 4 blank lines fit
        y = top
        self.draw_filters(scr, y, W, fs)
        y += 1 + (gaps > 0)
        y = self.draw_grid(scr, y, W, ins, days, cursor, today)
        y += gaps > 1
        x = ins.day(self.key, cursor)
        line = day_text(x, today, ins.since)
        name, _, rest = line.partition(" · ")
        put(scr, y, 2, fit(name, W - 4), cp(Colors.ACCENT) | curses.A_BOLD)
        if rest:
            put(scr, y, 2 + vlen(name), fit(" · " + rest, max(0, W - 4 - vlen(name))), cp(Colors.DIM))
        y += 1 + (gaps > 2)
        if y < bottom:
            self.draw_totals(scr, y, W, f)
            y += 1 + (gaps > 3)
        for label, value in stats:
            if y >= bottom:
                break
            put(scr, y, 2, label, cp(Colors.DIM))
            put(scr, y, 13, fit(value, max(0, W - 15)))
            y += 1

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
                    glyph, attr = "▣", cp(Colors.ACCENT) | curses.A_BOLD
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
