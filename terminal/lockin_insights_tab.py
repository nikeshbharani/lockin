"""LockIN's terminal Insights tab: a year of days as GitHub-style squares, pale to bright green by how much of each
day's list got done, the figures under it, and what needs a look (stuck tasks, then how each routine is holding up). The numbers come from
shared/lockin_insights.py.

Two areas take the arrow keys, one at a time. On the days, ↑↓ move a day (up and down a week's column, as it looks)
and ←→ a week. ↑↓ go round one loop: down the week's column, off its bottom into the list, off the list's bottom
back to the column's top (and the other way with ↑). Insights opens on the list if something in it needs a look."""
from __future__ import annotations

import curses
from datetime import date, timedelta

from lockin_forms import Colors, Mouse, cp, fit, put, vlen
from lockin_pictures import Pictures, cell_size, grid
from lockin_insights import HEALTH_DAYS, WEEKS, Health, Insights, change_stamp, day_text, month_marks, plural, trend_text, visible_weeks

LABEL_W = 5   # "Mon  " left of the squares
CELL_W = 2    # a square and the gap after it
# the shades in a picture: nothing due, none done, then GitHub's own greens
DARK = ("#2b2d31", "#50535a", "#0e4429", "#006d32", "#26a641", "#39d353")
LIGHT = ("#ebedf0", "#c6cbd1", "#9be9a8", "#40c463", "#30a14e", "#216e39")  # for a light background
RING, RING_LIGHT, RING_QUIET = "#af87ff", "#875faf", "#808080"  # round the day picked; quiet while the list has the arrow keys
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
    # ... and on a routine
    HEALTH_HINTS = ["␣ pause", "e edit", "d delete", "↑ days", "q quit"]
    PICKED_DROP = ["↑ days", "e edit"]

    def __init__(self, store):
        self.store = store
        self.key = "all"            # the filter: all, routines, tasks, routine:<id>
        self.cursor: date | None = None  # the day the line under the grid tells about; None: today
        self.right = None           # the week shown furthest right (0 = the grid's first week); None: this week
        self.sel: int | None = None  # the item picked in "Needs a look"; None: the days have the arrow keys
        self.drawn = None           # the id of the picked item as last drawn: what the next key is for
        self.scroll = 0             # first line shown below the day line, when it doesn't all fit
        self._cache = None

    # ---------- data ----------
    def data(self, today: date) -> Insights:
        """Read once per change to the database or the day, not on every key."""
        stamp = change_stamp(self.store, today)
        if not self._cache or self._cache[0] != stamp:
            self._cache = (stamp, Insights(self.store, today))
        return self._cache[1]

    def filters(self, ins: Insights) -> list[tuple[str, str]]:
        fs = ins.filters()
        if self.key not in dict(fs):
            self.key = "all"  # its routine was deleted
        return fs

    def items(self, today: date) -> list:
        """The list under the figures: the stuck tasks (Stuck), then the routines (Health)."""
        return self.data(today).listed

    def selected(self, today: date):
        """The item picked in the list, or None."""
        items = self.items(today)
        if self.sel is None or not items:
            self.sel = None
            return None
        self.sel = max(0, min(self.sel, len(items) - 1))
        return items[self.sel]

    def settle(self, today: date) -> bool:
        """Before a key: if the list changed since it was drawn (midnight, another LockIN), stay on the item that
        was picked on screen. False if that one is gone, so the key doesn't hit whatever took its place."""
        if self.sel is None or self.drawn is None:
            return True
        ids = [it.id for it in self.items(today)]
        if self.drawn not in ids:
            return False
        self.sel = ids.index(self.drawn)
        return True

    def opened(self, today: date) -> None:
        """Coming to the tab: on the first stuck task or weak routine if there is one, or else on today."""
        self.cursor, self.right, self.drawn = today, None, None
        self.sel = 0 if self.data(today).needs_look else None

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
            else:  # nothing listed: round the column itself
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

    # ---------- the mouse ----------
    def pick(self, n: int, item, double: bool):
        self.sel, self.drawn = n, item.id
        return "\n" if double else None

    def pick_day(self, d: date) -> None:
        self.cursor, self.sel = d, None

    def show(self, key: str) -> None:
        self.key = key

    def wheel(self, turn: int, today: date) -> None:
        """Through the list: down into it from the days, and up out of it."""
        n = len(self.items(today))
        if self.sel is None:
            self.sel = 0 if turn > 0 and n else None
        else:
            self.sel = self.sel + turn if 0 <= self.sel + turn < n else self.sel if turn > 0 else None

    def hints(self, width: int, today: date) -> str:
        picked = self.selected(today)
        hints = list(self.HINTS if picked is None else self.HEALTH_HINTS if isinstance(picked, Health) else self.STUCK_HINTS)
        for h in self.DROP if picked is None else self.PICKED_DROP:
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
        self.drawn = picked.id if picked else None

        # The squares and the day line stay put; what's under them scrolls when it doesn't all fit, following
        # the item picked in the list. Blank lines go first when the window is short.
        lines: list[tuple] = [("totals",), ("gap",)]
        lines += [("goal", *fact) for fact in ins.goal_facts(self.key)]
        lines.append(("stat", "Streak", f"{plural(f.streak, 'day')} · longest {f.longest}"))
        if f.rate is not None:
            trend = trend_text(f)
            lines.append(("stat", "30 days", f"{f.rate}% of what was due got done" + (f" · {trend}" if trend else "")))
        lines.append(("stat", "This week", f"{f.week_done} of {f.week_due} done" if f.week_due else "nothing due yet"))
        if f.best:
            lines.append(("stat", "Weekdays", f"best {f.best[0]} {f.best[1]}% · toughest {f.toughest[0]} {f.toughest[1]}%"))
        if f.usual:
            lines.append(("stat", "Usual day", f"{f.usual} done"))
        if f.half_by:
            lines.append(("stat", "Timing", f"half your tasks done by {f.half_by}"))
        lines.append(("gap",))
        lines.append(("head", "Needs a look", ins.look_text() or "nothing right now"))
        lines += [("stuck", i, it) for i, it in enumerate(ins.stuck)]
        if ins.health:
            lines += [("gap",), ("head", "Routines", f"last {HEALTH_DAYS} due days, weakest first")]
            for i, h in enumerate(ins.health, len(ins.stuck)):
                lines += [("health", i, h)] + ([("hint", h.hint)] if h.hint else [])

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
        at = next((n for n, ln in enumerate(lines) if ln[0] in ("stuck", "health") and ln[1] == self.sel), None)
        if at is None:
            self.scroll = 0
        else:  # keep the picked one on screen, with its hint below it and, for the first ones, its heading
            end = at + (lines[at + 1:at + 2] != [] and lines[at + 1][0] == "hint")
            start = at - (lines[at - 1][0] == "head")
            self.scroll = min(max(min(self.scroll, start), end - rows + 1), at)
        self.scroll = max(0, min(self.scroll, len(lines) - rows))
        for n, ln in enumerate(lines[self.scroll:self.scroll + rows]):
            y = top + n
            if ln[0] in ("stuck", "health"):
                Mouse.on(y, 0, W, lambda dx, double, ln=ln: self.pick(ln[1], ln[2], double))
            if ln[0] == "totals":
                self.draw_totals(scr, y, W, f)
            elif ln[0] == "stat":
                put(scr, y, 2, ln[1], cp(Colors.DIM))
                put(scr, y, 13, fit(ln[2], max(0, W - 15)))
            elif ln[0] == "goal":
                _, label, title, text, late = ln
                put(scr, y, 2, label, cp(Colors.DIM))
                room = W - 15
                title = fit(title, max(8, room - vlen(text) - 2)) if title else ""
                put(scr, y, 13, title)
                x = 13 + vlen(title) + 2 * bool(title)
                put(scr, y, x, fit(text, max(0, W - 2 - x)), cp(Colors.HIGH) if late else cp(Colors.DIM) if title else 0)
            elif ln[0] == "head":
                put(scr, y, 2, ln[1], cp(Colors.ACCENT) | curses.A_BOLD)
                put(scr, y, 2 + len(ln[1]), fit(f" · {ln[2]}", max(0, W - 4 - len(ln[1]))), cp(Colors.DIM))
            elif ln[0] == "stuck":
                self.draw_stuck(scr, y, W, ln[2], ln[2] is picked)
            elif ln[0] == "health":
                self.draw_health(scr, y, W, ln[2], ln[2] is picked)
            elif ln[0] == "hint":
                put(scr, y, 8, fit(ln[1], max(0, W - 13)), cp(Colors.MED))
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

    def draw_health(self, scr, y: int, W: int, h: Health, selected: bool) -> None:
        """  ⟳   Read 20 pages  Every day at 21:30                  38% · 11 of 29 days"""
        r = h.routine
        sel = cp(Colors.SEL) if selected else 0
        quiet = sel if selected else cp(Colors.DIM)
        if selected:
            put(scr, y, 0, " " * W, sel)
        put(scr, y, 4, "⟳", quiet)
        text = h.text()
        x_text = max(8 + 12, W - 5 - len(text))
        title = fit(r.title, max(4, x_text - 2 - 8))
        put(scr, y, 8, title, sel)
        x = 8 + vlen(title) + 2
        when = r.describe().replace(" (reminder)", "")
        if x + vlen(when) + 2 <= x_text:  # its days and time, when there's room for them whole
            put(scr, y, x, when, quiet)
        put(scr, y, x_text, fit(text, max(0, W - 5 - x_text)), sel if selected else cp(Colors.HIGH if h.weak else Colors.DIM))

    def draw_filters(self, scr, y: int, W: int, fs: list[tuple[str, str]]) -> None:
        """Show  All  Routines  Tasks  Goals  ⟳ Gym 1/3. f goes on to one routine, then one goal, at a time."""
        chips = [f for f in fs if ":" not in f[0]]
        what = self.key.partition(":")[0]
        ones = {w: [k for k, _ in fs if k.startswith(w + ":")] for w in ("routine", "goal")}
        if ":" in self.key:
            mark = "⟳" if what == "routine" else "◎"
            chips.append((self.key, f"{mark} {dict(fs)[self.key]}  {ones[what].index(self.key) + 1}/{len(ones[what])}"))
        elif len(fs) > len(chips):
            chips.append(("", "one " + " or ".join(w for w in ("routine", "goal") if ones[w])))
        x = 2
        put(scr, y, x, "Show", cp(Colors.DIM))
        x += 6
        if ":" in self.key and x + sum(vlen(label) + 3 for _, label in chips) > W:
            chips = chips[-1:]  # no room for them all: the one picked matters
        for k, label in chips:
            text = f" {label} "
            room = W - 2 - x
            if room < 6:
                break
            text = fit(text, room)
            put(scr, y, x, text, (curses.A_REVERSE | curses.A_BOLD | cp(Colors.ACCENT)) if k == self.key else cp(Colors.DIM))
            singles = [key for key, _ in fs if ":" in key]
            if ":" in k:  # one routine or goal: on to the next
                k = singles[(singles.index(k) + 1) % len(singles)]
            Mouse.on(y, x, vlen(text), lambda dx, double, k=k or singles[0]: self.show(k))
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
        cell = cell_size() if Pictures.on and Colors.heat_colours else None
        if cell:
            levels = [d.level for d in days[:(today - ins.start).days + 1]]
            colours = LIGHT if Colors.light else DARK
            shades = [colours[0 if lv is None else lv + 1] for lv in levels]
            weeks = [shades[w * 7:w * 7 + 7] if w >= 0 else [] for w in range(first, last + 1)]
            week, wd = divmod((cursor - ins.start).days, 7)
            Pictures.want(y, x0 - 1, 7, shown * CELL_W + 2,
                          grid(weeks, cell, (week - first, wd), RING_QUIET if self.sel is not None else RING_LIGHT if Colors.light else RING, margin=1))
        for w in range(max(0, first), last + 1):
            for wd in range(7):
                d = ins.start + timedelta(weeks=w, days=wd)
                if d > today:
                    break
                glyph, attr = heat_cell(days[(d - ins.start).days].level)
                x = x0 + (w - first) * CELL_W
                if not cell:
                    put(scr, y + wd, x, glyph, attr)
                Mouse.on(y + wd, x, CELL_W, lambda dx, double, d=d: self.pick_day(d))
                if d == cursor and not cell:  # in the gaps on either side, so the square keeps its own colour
                    mark = (cp(Colors.DIM) if self.sel is not None else cp(Colors.ACCENT)) | curses.A_BOLD
                    put(scr, y + wd, x - 1, "[", mark)
                    put(scr, y + wd, x + 1, "]", mark)
        if first > 0:
            put(scr, y + 3, x0 - 2, "‹", cp(Colors.DIM))  # more to the left
            Mouse.on(y, x0 - 3, 2, lambda dx, double: self.pick_day(max(ins.start, ins.start + timedelta(weeks=first - shown // 2))), 7)
        return y + 7

    def draw_totals(self, scr, y: int, W: int, f) -> None:
        """'312 done in the past year · on 120 days' and, on the right, the key to the shades."""
        text = f"{f.total} done in the past year" + (f" · on {plural(f.active_days, 'day')}" if f.total else "")
        cell = cell_size() if Pictures.on and Colors.heat_colours else None
        legend_w = len("Less ") + 5 * CELL_W + bool(cell) + len("More")
        lx = W - 2 - legend_w
        if lx < 2 + len(text) + 3:  # no room for both: the words matter more
            put(scr, y, 2, fit(text, W - 4))
            return
        put(scr, y, 2, text)
        put(scr, y, lx, "Less", cp(Colors.DIM))
        x = lx + len("Less ")
        if cell:
            Pictures.want(y, x, 1, 5 * CELL_W, grid([[c] for c in (LIGHT if Colors.light else DARK)[1:]], cell))
            x += 5 * CELL_W + 1
        for lv in () if cell else (0, 1, 2, 3, 4):
            put(scr, y, x, *heat_cell(lv))
            x += CELL_W
        put(scr, y, x, "More", cp(Colors.DIM))
