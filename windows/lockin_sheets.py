"""LockIN for Windows, the sheets that slide over the board: add/edit, Confirm, "Done back then", Settings,
Shortcuts, and the small pop-up menu (Popover)."""
from __future__ import annotations

import os
import tkinter as tk
from datetime import date, timedelta
from pathlib import Path
from tkinter import filedialog

from lockin_copy import here, load_copy, new_name, read_copy, save_copy
from lockin_core import Task, clean_title
from lockin_report import version_text
from lockin_dates import DAY_NAMES, date_example, day_name, days_ago, effect_text, fmt_stamp, parse_time, plan_date
from lockin_goals import STEP_REPEATS
from lockin_system import IS_WIN, set_startup, startup_enabled
from lockin_widgets import THEME_NAMES, Btn, DayPicker, Field, Segmented, Switch, mix, px, rrect, ui, vc



# ═════════════════════════ in-app sheets ═════════════════════════

class Sheet:
    """A card in the middle of the window, over the dimmed board. One taller than the window scrolls: with the
    wheel, PgUp and PgDn, and by itself to the field you're in."""
    WIDTH = 440
    dismissable = True  # a click outside closes it

    def __init__(self, app: "App"):
        self.app = app
        app.open_modal(self)
        self.p = app.theme
        self.pal = lambda: self.p
        self.cv = tk.Canvas(app.root, bg=app.p.bg, highlightthickness=0, bd=0, takefocus=0)
        self.view = tk.Canvas(self.cv, bg=self.p.surf, highlightthickness=0, bd=0, takefocus=0)  # (clips the body)
        self.body = tk.Frame(self.view, bg=self.p.surf)
        self.top = self.over = 0  # how far it's scrolled, and can be
        self.build(self.body)
        self.layout()
        self._reveal_on_focus(self.body)
        self.cv.place(relx=0.5, rely=0.5, anchor="center")
        tk.Misc.lift(self.cv)
        self.focus_first()

    # building blocks
    def label(self, parent, text, font=None, fg=None, **kw):
        return tk.Label(parent, text=text, font=font or ui.f.body, fg=fg or self.p.text, bg=parent["bg"],
                        bd=0, padx=0, pady=0, justify="left", anchor="w", **kw)

    def section(self, parent, text, top=16):
        self.label(parent, text.upper(), ui.f.tiny, self.p.muted).pack(anchor="w", pady=(px(top), px(6)))

    def hint(self, parent, text):
        lbl = self.label(parent, text, ui.f.small, self.p.faint, wraplength=px(self.WIDTH - 60))
        lbl.pack(anchor="w", pady=(px(5), 0))
        return lbl

    def switch_row(self, parent, title, sub, value, on_change=None, top=12):
        row = tk.Frame(parent, bg=parent["bg"])
        row.pack(fill="x", pady=(px(top), 0))
        sw = Switch(row, self.pal, value, on_change)
        sw.pack(side="right", padx=(px(12), 0))
        txt = tk.Frame(row, bg=parent["bg"])
        txt.pack(side="left", fill="x", expand=True)
        self.label(txt, title, ui.f.body).pack(anchor="w")
        if sub:
            self.label(txt, sub, ui.f.small, self.p.muted, wraplength=px(self.WIDTH - 130)).pack(anchor="w")
        for w in (txt,) + tuple(txt.winfo_children()):
            w.bind("<Button-1>", lambda e: (sw.focus_set(), sw.toggle()))
        return sw

    def buttons(self, parent):
        bar = tk.Frame(parent, bg=parent["bg"])
        bar.pack(fill="x", pady=(px(20), 0))
        return bar

    def layout(self):
        root = self.app.root
        W, H = root.winfo_width(), root.winfo_height()
        pad = px(24)
        w = min(px(self.WIDTH), W - px(24))
        self.view.delete("all")
        self.view.create_window(0, 0, window=self.body, anchor="nw", width=w - 2 * pad, tags="body")
        self.body.update_idletasks()
        need = self.body.winfo_reqheight()
        h = min(need + 2 * pad, H - px(24))
        self.over = max(0, need - (h - 2 * pad))
        self.cv.config(width=w, height=h, bg=self.app.p.bg)
        self.size = (w, h, need)
        self.scroll(0)

    def scroll(self, by):
        """Move the body by this many pixels, as far as it goes, and draw the card (and the scroll bar) around it."""
        self.top = max(0, min(self.top + by, self.over))
        pad, (w, h, need) = px(24), self.size
        self.view.coords("body", 0, -self.top)
        self.cv.delete("all")
        rrect(self.cv, 0, 0, w, h, px(16), self.p.surf, self.app.p.bg, outline=self.p.line, bw=1)
        self.cv.create_window(pad, pad, window=self.view, anchor="nw", width=w - 2 * pad, height=h - 2 * pad)
        if self.over:
            track = h - 2 * pad
            thumb = max(px(30), track * track / need)
            y = pad + (track - thumb) * self.top / self.over
            rrect(self.cv, w - px(12), y, w - px(8), y + thumb, px(2), mix(self.p.surf, self.p.text, .25), self.p.surf)

    def wheel(self, delta):
        if self.over:
            self.scroll(-delta / 120 * px(70))

    def _reveal_on_focus(self, widget):
        widget.bind("<FocusIn>", lambda e: self.reveal(e.widget), add="+")
        for w in widget.winfo_children():
            self._reveal_on_focus(w)

    def reveal(self, widget):
        """Scroll until this control is in view."""
        if not self.over:
            return
        y = widget.winfo_rooty() - self.body.winfo_rooty()
        room = self.size[1] - 2 * px(24)
        if y - px(30) < self.top:  # (its label is above it)
            self.scroll(y - px(30) - self.top)
        elif y + widget.winfo_height() + px(10) > self.top + room:
            self.scroll(y + widget.winfo_height() + px(10) - self.top - room)

    def focus_first(self):
        self.cv.focus_set()

    def close(self):
        self.cv.destroy()
        self.app.close_modal(self)

    def key(self, e):
        if e.keysym == "Escape":
            self.close()
            return "break"
        if e.keysym in ("Return", "KP_Enter"):
            self.submit()
            return "break"
        if e.keysym in ("Prior", "Next") and self.over:
            self.scroll((-1 if e.keysym == "Prior" else 1) * (self.size[1] - 2 * px(24) - px(40)))
            return "break"
        return None

    def submit(self):
        self.close()

    def build(self, body):
        raise NotImplementedError


def edit_date(iso: str) -> str:
    """How an existing task's date shows in the form: today/tomorrow in words, else the ISO date."""
    today = date.today()
    if iso <= today.isoformat():
        return "" if iso == today.isoformat() else iso
    if iso == (today + timedelta(days=1)).isoformat():
        return "tomorrow"
    return iso


class Editor(Sheet):
    """Add or edit a task (kind 'task') or a routine (kind 'routine')."""
    dismissable = False

    def __init__(self, app, kind, item=None, prefill_date=""):
        self.kind, self.item, self.prefill_date = kind, item, prefill_date
        super().__init__(app)

    def build(self, body):
        p, item, kind = self.p, self.item, self.kind
        self.label(body, ("Edit " if item else "New ") + kind, ui.f.h).pack(anchor="w")
        if kind == "task" and item and (item.routine_id or item.goal_id):
            self.label(body, "From a routine: changes here apply to today only." if item.routine_id else
                       f"A step of ◎ {self.app.names.get(item.goal_id, 'a goal')}", ui.f.small, p.muted).pack(anchor="w")

        self.section(body, "Task" if kind == "task" else "Routine", 14)
        self.title = Field(body, self.pal, item.title if item else "",
                           "What do you need to do?" if kind == "task" else "e.g. One LeetCode problem")
        self.title.pack(fill="x")

        self.section(body, "Priority")
        self.pri = Segmented(body, self.pal, [(1, "High"), (2, "Medium"), (3, "Low")], item.priority if item else 2,
                             dots={1: p.high, 2: p.med, 3: p.low})
        self.pri.pack(fill="x")

        order = self.app.store.date_order
        if kind == "routine":
            self.section(body, "Repeat")
            self.repeat = Segmented(body, self.pal, [("daily", "Daily"), ("weekdays", "Weekdays"),
                                                     ("weekends", "Weekends"), ("days", "Pick days"),
                                                     ("once", "One date")],
                                    item.repeat if item else "daily", self._repeat_changed)
            self.repeat.pack(fill="x")
            self.extra = tk.Frame(body, bg=p.surf)
            self.extra.pack(fill="x", pady=(px(8), 0))
            self.days = DayPicker(self.extra, self.pal, set(item.days if item and item.days else [0, 2, 4]))
            self.once = tk.Frame(self.extra, bg=p.surf)
            self.once_field = Field(self.once, self.pal, (item.date or "") if item else "", "Which day?")
            self.once_field.pack(fill="x")
            self.hint(self.once, f"tomorrow · fri · +3 · {date_example(order)} · 2026-12-25")
            self.repeat_hint = self.label(self.extra, "", ui.f.small, p.faint)
            self._repeat_changed(self.repeat.value, relayout=False)
            self.section(body, "Time (optional)")
            self.time = Field(body, self.pal, (item.time or "") if item else "", "Any time")
            self.time.pack(fill="x")
            self.hint(body, "7 · 7:30 · 0730 · 19:00 · 6pm")
        else:
            grid = tk.Frame(body, bg=p.surf)
            grid.pack(fill="x")
            grid.columnconfigure(0, weight=1, uniform="c")
            grid.columnconfigure(1, weight=1, uniform="c")
            left, right = tk.Frame(grid, bg=p.surf), tk.Frame(grid, bg=p.surf)
            left.grid(row=0, column=0, sticky="nsew", padx=(0, px(6)))
            right.grid(row=0, column=1, sticky="nsew", padx=(px(6), 0))
            self.section(left, "Day")
            self.date_shown = edit_date(item.date) if item else self.prefill_date
            self.date = Field(left, self.pal, self.date_shown, "Today")
            self.date.pack(fill="x")
            self.section(right, "Time")
            self.time = Field(right, self.pal, (item.time or "") if item else "", "Any time")
            self.time.pack(fill="x")
            self.hint(body, f"Day: tomorrow · fri · +3 · {date_example(order)}     Time: 7:30 · 19:00 · 6pm")

        default_remind = item.remind if item else (kind == "routine")
        self.remind = self.switch_row(body, "Remind me", "A notification at the set time", default_remind, top=16)
        if kind == "routine":
            self.active = self.switch_row(body, "Active", "Off pauses it: no tasks until you turn it back on",
                                          item.active if item else True)
        if kind == "task" and item:
            self.label(body, f"Added {fmt_stamp(item.created)}", ui.f.small, p.faint).pack(anchor="w", pady=(px(12), 0))

        self.err = self.label(body, "", ui.f.small_b, p.high, wraplength=px(self.WIDTH - 60))
        self.err.pack(anchor="w", pady=(px(10), 0))
        bar = self.buttons(body)
        Btn(bar, self.pal, "Save", self.submit, "primary").pack(side="right")
        Btn(bar, self.pal, "Cancel", self.close, "ghost").pack(side="right", padx=(0, px(8)))
        if item:
            Btn(bar, self.pal, "Delete", self.delete, "danger").pack(side="left")

    def _repeat_changed(self, key, relayout=True):
        for w in (self.days, self.once, self.repeat_hint):
            w.pack_forget()
        if key == "days":
            self.days.pack(fill="x")
        elif key == "once":
            self.once.pack(fill="x")
        else:
            self.repeat_hint.config(text={"daily": "Lands on your board every morning.",
                                          "weekdays": "Monday to Friday.",
                                          "weekends": "Saturday and Sunday."}[key])
            self.repeat_hint.pack(anchor="w")
        if relayout:
            self.layout()

    def focus_first(self):
        self.title.focus()

    def submit(self):
        store = self.app.store
        order = store.date_order
        try:
            title = clean_title(self.title.get())
            if not title:
                raise ValueError("Give it a name first")
            tm = parse_time(self.time.get())
            remind = self.remind.value
            pri = self.pri.value
            if self.kind == "task":
                day = plan_date(self.date.get(), current=self.item.date, shown=self.date_shown, order=order) \
                    if self.item else plan_date(self.date.get(), order=order)
                data = dict(title=title, priority=pri, time=tm, date=day, remind=bool(remind and tm))
            else:
                rep = self.repeat.value
                data = dict(title=title, priority=pri, time=tm, remind=remind, repeat=rep,
                            active=self.active.value, days=sorted(self.days.days) if rep == "days" else [], date=None)
                if rep == "days" and not self.days.days:
                    raise ValueError("Pick at least one day")
                if rep == "once":
                    text = self.once_field.get()
                    if not text.strip():
                        raise ValueError("Pick the date")
                    data["date"] = plan_date(text, current=self.item.date, shown=self.item.date or "", order=order) \
                        if self.item else plan_date(text, order=order)
                    if data["active"] and data["date"] < date.today().isoformat():
                        raise ValueError("That date has passed: pick a new one, or turn Active off")
                if remind and not tm:
                    raise ValueError("A reminder needs a time (or turn Remind me off)")
        except ValueError as e:
            self.err.config(text=str(e))
            self.layout()
            return
        self.close()
        self.app.save_item(self.kind, self.item, data)

    def delete(self):
        self.close()
        if self.kind == "task":
            self.app.delete_task(self.item)
        else:
            self.app.ask_delete_routine(self.item)


class GoalEditor(Sheet):
    """Add or edit a goal (kind 'goal') or a step of one ('step'). `heading`: a step with steps under it, which is only
    a name and dates. on_save(fields) keeps it; a ValueError from it shows in the form, which stays open."""
    dismissable = False

    def __init__(self, app, kind, on_save, item=None, under="", heading=False, on_delete=None):
        self.kind, self.on_save, self.item, self.under = kind, on_save, item, under
        self.heading, self.on_delete = heading, on_delete
        super().__init__(app)

    def _dates(self, body, *fields):
        """Optional dates side by side: (attribute, label, what an empty one says)."""
        grid = tk.Frame(body, bg=self.p.surf)
        grid.pack(fill="x")
        self.shown = {}
        for i, (key, label, empty) in enumerate(fields):
            grid.columnconfigure(i, weight=1, uniform="c")
            cell = tk.Frame(grid, bg=self.p.surf)
            cell.grid(row=0, column=i, sticky="nsew", padx=(px(6) * (i > 0), px(6) * (i < len(fields) - 1)))
            self.section(cell, label)
            iso = getattr(self.item, key) if self.item else None
            today = date.today()
            self.shown[key] = "" if not iso else "today" if iso == today.isoformat() else \
                "tomorrow" if iso == (today + timedelta(days=1)).isoformat() else iso
            field = Field(cell, self.pal, self.shown[key], empty)
            field.pack(fill="x")
            setattr(self, key, field)

    def build(self, body):
        p, item, step = self.p, self.item, self.kind == "step"
        self.label(body, ("Edit " if item else "New ") + self.kind, ui.f.h).pack(anchor="w")
        if self.under:
            self.label(body, f"In “{self.under}”", ui.f.small, p.muted, wraplength=px(self.WIDTH - 60)).pack(anchor="w")
        self.section(body, self.kind, 14)
        self.title = Field(body, self.pal, item.title if item else "", "e.g. Read chapter 1" if step else "e.g. Learn Rust")
        self.title.pack(fill="x")
        does = step and not self.heading
        if does:
            self.section(body, "Repeat")
            self.repeat = Segmented(body, self.pal, [("", "Once"), ("daily", "Daily"), ("weekdays", "Weekdays"),
                                                     ("weekends", "Weekends"), ("days", "Pick days")],
                                    (item.repeat or "") if item else "", self._repeat_changed)
            self.repeat.pack(fill="x")
            self.extra = tk.Frame(body, bg=p.surf)
            self.extra.pack(fill="x")
            self.days = DayPicker(self.extra, self.pal, set(item.days if item and item.days else [0, 2, 4]))
            self.count = tk.Frame(self.extra, bg=p.surf)
            self.times = Field(self.count, self.pal, str(item.times or "") if item else "", "How many times?")
            self.times.pack(fill="x")
            self.hint(self.count, "The next step comes once it's been done that many times.")
            self._repeat_changed(self.repeat.value, relayout=False)
            self.section(body, "Priority")
            self.pri = Segmented(body, self.pal, [(1, "High"), (2, "Medium"), (3, "Low")], item.priority if item else 2,
                                 dots={1: p.high, 2: p.med, 3: p.low})
            self.pri.pack(fill="x")
        self._dates(body, ("start", "Not before" if step else "Start", "Any day" if step else "Today"),
                    ("deadline", "Deadline", "None"))
        self.hint(body, f"fri · +10 · {date_example(self.app.store.date_order)} · 2026-12-25")
        if does:
            self.section(body, "Time (optional)")
            self.time = Field(body, self.pal, (item.time or "") if item else "", "Any time")
            self.time.pack(fill="x")
            self.remind = self.switch_row(body, "Remind me", "A notification at the set time", item.remind if item else False)
        if item:
            self.label(body, f"Added {fmt_stamp(item.created)}", ui.f.small, p.faint).pack(anchor="w", pady=(px(12), 0))
        self.err = self.label(body, "", ui.f.small_b, p.high, wraplength=px(self.WIDTH - 60))
        self.err.pack(anchor="w", pady=(px(10), 0))
        bar = self.buttons(body)
        Btn(bar, self.pal, "Save", self.submit, "primary").pack(side="right")
        Btn(bar, self.pal, "Cancel", self.close, "ghost").pack(side="right", padx=(0, px(8)))
        if item and self.on_delete:
            Btn(bar, self.pal, "Delete", lambda: (self.close(), self.on_delete()), "danger").pack(side="left")

    def _repeat_changed(self, key, relayout=True):
        self.days.pack_forget()
        self.count.pack_forget()
        if key == "days":
            self.days.pack(fill="x", pady=(px(8), 0))
        if key:
            self.count.pack(fill="x", pady=(px(8), 0))
        self.extra.config(height=1)  # (an emptied frame keeps its old height otherwise)
        if relayout:
            self.layout()

    def focus_first(self):
        self.title.focus()

    def fields(self) -> dict:
        order = self.app.store.date_order

        def day(key):
            text = getattr(self, key).get()
            return plan_date(text, current=getattr(self.item, key) if self.item else None,
                             shown=self.shown[key] or None, order=order) if text.strip() else None
        out = dict(title=self.title.get(), start=day("start"), deadline=day("deadline"))
        if self.kind == "goal" or self.heading:
            return out
        rep, tm, times = self.repeat.value, parse_time(self.time.get()), self.times.get().strip()
        assert not rep or rep in STEP_REPEATS
        if self.remind.value and not tm:
            raise ValueError("A reminder needs a time (or turn Remind me off)")
        return {**out, "repeat": rep or None, "days": sorted(self.days.days) if rep == "days" else [],
                "times": (int(times) if times.isascii() and times.isdigit() else 0) if rep else None,
                "priority": self.pri.value, "time": tm, "remind": bool(self.remind.value and tm)}

    def submit(self):
        try:
            done = self.on_save(self.fields())
        except ValueError as e:
            self.err.config(text=str(e))
            self.layout()
            self.reveal(self.err)
            return
        self.close()
        if done:
            done()


class Confirm(Sheet):
    WIDTH = 380

    def __init__(self, app, title, text, ok_label, on_ok, danger=False):
        self.t, self.text, self.ok_label, self.on_ok, self.danger = title, text, ok_label, on_ok, danger
        super().__init__(app)

    def build(self, body):
        self.label(body, self.t, ui.f.h).pack(anchor="w")
        self.label(body, self.text, ui.f.body, self.p.muted, wraplength=px(self.WIDTH - 60)).pack(anchor="w", pady=(px(6), 0))
        bar = self.buttons(body)
        self.ok = Btn(bar, self.pal, self.ok_label, self.submit, "primary")
        self.ok.pack(side="right")
        Btn(bar, self.pal, "Cancel", self.close, "ghost").pack(side="right", padx=(0, px(8)))

    def focus_first(self):
        self.ok.focus_set()

    def key(self, e):
        if e.char in ("y", "Y"):
            self.submit()
            return "break"
        if e.char in ("n", "N"):
            self.close()
            return "break"
        return super().key(e)

    def submit(self):
        self.close()
        self.on_ok()


class DoneBack(Sheet):
    """"Done back then" (Backspace on a task): which day was it finished? The same keys as in the terminal app:
    ←→ a day, ↑↓ a week, or type a date."""
    WIDTH = 420

    def __init__(self, app, t: Task):
        self.t, self.today = t, date.today()
        self.first = app.store.first_done_day(t)
        self.day = self.today - timedelta(days=1)  # the late-night task: Backspace, Enter
        super().__init__(app)

    def build(self, body):
        p = self.p
        self.label(body, "Done back then", ui.f.h).pack(anchor="w")
        self.label(body, self.t.title, ui.f.body, p.muted, wraplength=px(self.WIDTH - 60)).pack(anchor="w", pady=(px(4), 0))
        self.section(body, "Done on")
        row = tk.Frame(body, bg=p.surf)
        row.pack(fill="x")
        Btn(row, self.pal, "‹", lambda: self.move(-1), "ghost").pack(side="left")
        Btn(row, self.pal, "›", lambda: self.move(1), "ghost").pack(side="right")
        self.name = self.label(row, "", ui.f.bold)
        self.name.config(anchor="center", justify="center")
        self.name.pack(side="left", fill="x", expand=True)
        week = tk.Frame(body, bg=p.surf)
        week.pack(fill="x", pady=(px(8), px(10)))
        self.cells = []
        for i in range(7):
            week.columnconfigure(i, weight=1, uniform="d")
            c = tk.Label(week, font=ui.f.small, bg=p.surf, pady=px(4), bd=0)
            c.grid(row=0, column=i, sticky="ew")
            c.bind("<Button-1>", lambda e, i=i: self.pick(i))
            self.cells.append(c)
        self.field = Field(body, self.pal, "", "Or type a date")
        self.field.pack(fill="x")
        self.hint(body, f"yesterday · -5 · mon · 17 · {date_example(self.app.store.date_order)}")
        self.effect = []
        grid = tk.Frame(body, bg=p.surf)
        grid.pack(fill="x", pady=(px(14), 0))
        for i in range(2):
            k, v = self.label(grid, "", ui.f.small, p.muted), self.label(grid, "", ui.f.small_b)
            k.grid(row=i, column=0, sticky="w", pady=px(2))
            v.grid(row=i, column=1, sticky="w", padx=(px(16), 0))
            self.effect.append((k, v))
        self.err = self.label(body, "", ui.f.small_b, p.high, wraplength=px(self.WIDTH - 60))
        self.err.pack(anchor="w", pady=(px(8), 0))
        bar = self.buttons(body)
        Btn(bar, self.pal, "Save", self.submit, "primary").pack(side="right")
        Btn(bar, self.pal, "Cancel", self.close, "ghost").pack(side="right", padx=(0, px(8)))
        self.show()
        self.field.var.trace_add("write", lambda *_: self.typed())

    def show(self):
        p = self.p
        self.name.config(text=f"{day_name(self.day, self.today)} · {days_ago(self.day, self.today)}")
        monday = self.day - timedelta(days=self.day.weekday())
        for i, c in enumerate(self.cells):
            d = monday + timedelta(days=i)
            can, on = self.first <= d <= self.today, d == self.day
            c.config(text=f"{DAY_NAMES[i]}\n{d.day}", bg=p.accent if on else p.surf, cursor="hand2" if can else "",
                     fg=p.on_accent if on else p.text if can else p.faint)
        effect = effect_text(self.day, self.app.store.done_on_effect(self.t, self.day, self.today), self.today)
        for (k, v), (name, text) in zip(self.effect, effect):
            k.config(text=name)
            v.config(text=text, fg=p.ok if "→" in text else p.text)

    def move(self, days):
        self.day = max(self.first, min(self.today, self.day + timedelta(days=days)))
        self.clear()

    def pick(self, i):
        d = self.day - timedelta(days=self.day.weekday() - i)
        if self.first <= d <= self.today:
            self.day = d
            self.clear()

    def clear(self):
        """The day was picked, not typed."""
        self.field.var.set("")
        self.err.config(text="")
        self.show()

    def typed(self):
        """Follow what's typed so far, when it reads as a day that will do."""
        if not self.field.get().strip():
            return
        self.err.config(text="")
        try:
            self.day = self.app.store.check_done_on(self.t, self.field.get(), self.today)
        except ValueError:
            return
        self.show()

    def focus_first(self):
        self.field.focus()

    def key(self, e):
        step = {"Up": -7, "Down": 7}.get(e.keysym)
        if not self.field.get():  # (while typing, ←→ move in the text)
            step = {"Left": -1, "Right": 1, "Home": -10 ** 5, "End": 10 ** 5}.get(e.keysym, step)
        if step:
            self.move(step)
            return "break"
        return super().key(e)

    def submit(self):
        if self.field.get().strip():
            try:
                self.day = self.app.store.check_done_on(self.t, self.field.get(), self.today)
            except ValueError as e:
                self.err.config(text=str(e))
                self.layout()
                return
        self.close()
        self.app.finish_on(self.t, self.day)


class Settings(Sheet):
    def build(self, body):
        p, app = self.p, self.app
        s = app.store.settings
        self.label(body, "Settings", ui.f.h).pack(anchor="w")

        self.section(body, "Appearance")
        Segmented(body, self.pal, THEME_NAMES, s.get("theme", "system"), self._theme).pack(fill="x")
        self.hint(body, "System follows Windows. Black is pure black, made for OLED screens.")

        self.section(body, "Typed dates")
        current = s.get("date_order", "auto")
        Segmented(body, self.pal, [("auto", "Auto"), ("dmy", "Day first"), ("mdy", "Month first"),
                                   ("ymd", "Year first")], current, self._order).pack(fill="x")
        self.order_hint = self.hint(body, self._order_text())

        self.section(body, "Window")
        self.switch_row(body, "Closing the window shows the widget",
                        "Off: the X quits LockIN (if the widget is on screen, it stays). "
                        "On: LockIN keeps running as the widget, so reminders still pop up.",
                        s.get("close_to_widget", False), self._close_to_widget, top=0)
        self.switch_row(body, "Start with Windows", "Opens as the widget when you log in.",
                        startup_enabled(), self._startup)

        self.section(body, "Data")
        self.label(body, str(app.store.path.parent), ui.f.small, p.muted, wraplength=px(self.WIDTH - 60)).pack(anchor="w")
        row = tk.Frame(body, bg=p.surf)
        row.pack(fill="x", pady=(px(8), 0))
        for text, act in (("Save a copy…", self._save_copy), ("Load a copy…", self._load_copy)):
            Btn(row, self.pal, text, act).pack(side="left", padx=(0, px(8)))
        Btn(row, self.pal, "Open folder", self._open_folder, "ghost").pack(side="left")
        self.data_hint = self.hint(body, "One file with everything: a backup, or to move to another computer.")

        self.section(body, "Problems")
        row = tk.Frame(body, bg=p.surf)
        row.pack(fill="x")
        Btn(row, self.pal, "Report a problem…", app.report_problem).pack(side="left")
        self.hint(body, "Opens a GitHub issue with your system details, and the last crash if there was one. "
                        "Nothing is sent until you send it.")
        self.label(body, version_text(), ui.f.small, p.faint).pack(anchor="w", pady=(px(10), 0))
        bar = self.buttons(body)
        Btn(bar, self.pal, "Done", self.close, "primary").pack(side="right")
        Btn(bar, self.pal, "Shortcuts", lambda: Shortcuts(app), "ghost").pack(side="right", padx=(0, px(8)))
        Btn(bar, self.pal, "Quit", app.quit, "danger").pack(side="left")

    def _order_text(self):
        order = self.app.store.date_order
        return (f"25 December is typed {date_example(order)} (or {date_example(order, year=True)}). "
                "Words like tomorrow, fri or +3 always work.")

    def _theme(self, key):
        self.app.set_setting("theme", key)
        self.app.apply_theme()
        Settings(self.app)  # again, in the new colours

    def _order(self, key):
        self.app.store.set_date_order(key)
        self.order_hint.config(text=self._order_text())

    def _close_to_widget(self, on):
        self.app.set_setting("close_to_widget", on)

    def _startup(self, on):
        if IS_WIN:
            set_startup(on)

    FILES = [("LockIN copy", "*.db"), ("All files", "*.*")]

    def _problem(self, text):
        self.data_hint.config(text=text, fg=self.p.high)
        self.layout()
        self.scroll(self.over)

    def _save_copy(self):
        name = new_name(self._documents())
        path = filedialog.asksaveasfilename(parent=self.app.root, title="Save a copy", initialdir=str(name.parent),
                                            initialfile=name.name, defaultextension=".db", filetypes=self.FILES)
        if not path:
            return
        try:
            done = save_copy(self.app.store, Path(path), replace=True)  # (Windows has asked about replacing one)
        except ValueError as e:
            self._problem(str(e))
            return
        self.close()
        self.app.flash(f"Saved a copy: {done.name}")

    def _load_copy(self):
        path = filedialog.askopenfilename(parent=self.app.root, title="Load a copy", initialdir=str(self._documents()),
                                          filetypes=self.FILES)
        if not path:
            return
        app = self.app
        try:
            copy, now = read_copy(app.store, Path(path)), here(app.store)
        except ValueError as e:
            self._problem(str(e))
            return
        used = lambda c: f"last used {c.last}" if c.last else "never used"
        Confirm(app, "Replace everything here?",
                f"Here now: {now.what}, {used(now)}\n\nThe copy: {copy.what}, {used(copy)}\n\n"
                "What's here now is kept, so you can go back.", "Load", lambda: self._load(copy))

    def _load(self, copy):
        try:
            kept = load_copy(self.app.store, copy.path)
        except ValueError as e:  # (the file has changed or gone since)
            self.app.flash(str(e))
            return
        self.app.loaded()
        self.app.flash(f"Loaded {copy.what}" + (f". Before: {kept.name}" if kept else ""))

    @staticmethod
    def _documents():
        docs = Path.home() / "Documents"
        return docs if docs.is_dir() else Path.home()

    def _open_folder(self):
        try:
            os.startfile(self.app.store.path.parent)  # noqa: S606 - Windows only
        except (AttributeError, OSError):
            pass


SHORTCUTS = [
    ("Anywhere", [
        ("A  ·  N  ·  Ctrl+N", "New task (a routine on Routines, a goal or step on Goals)"),
        ("1  2  3  4  ·  Tab  ·  Shift+Tab", "Today · Routines · Goals · Insights"),
        ("I", "Insights"),
        ("R", "Routines (again: back to Today)"),
        ("U", "Upcoming: tasks for later days (again or Esc: back)"),
        ("H", "History: the last 30 days (again or Esc: back)"),
        ("Ctrl+Z", "Undo (last 5 changes)"),
        ("Ctrl+Y  ·  Ctrl+Shift+Z", "Redo"),
        ("S", "Sort Today or Routines by priority ↔ time"),
        ("W", "Switch to the desktop widget"),
        ("Ctrl+,", "Settings"),
        ("?  ·  F1", "This list (again: close it)"),
        ("Q  ·  Ctrl+W", "Close the window"),
        ("Ctrl+Q", "Quit LockIN"),
    ]),
    ("On the selected item", [
        ("↑ ↓  ·  J K", "Move  (Home/End, G/Shift+G: first/last)"),
        ("Space  ·  X", "Done ↔ not done · pause/resume · reopen or mark done"),
        ("Backspace", "Done on an earlier day"),
        ("Enter  ·  E", "Edit"),
        ("D  ·  Delete", "Delete"),
        ("P", "Next priority"),
        ("M", "Overdue: move it to today (on the Long overdue line, all of them)"),
    ]),
    ("On Goals", [
        ("Enter  ·  Esc", "Open a goal · back to the list"),
        ("Space", "The step on Today is done"),
        ("A  ·  B", "Add a step after this one · break this one down"),
        ("Shift+↑ ↓  ·  K J (capital)", "Move it up · down"),
        ("← →", "Fold · unfold"),
        ("E  ·  D", "Edit · delete"),
    ]),
    ("On Insights", [
        ("↑ ↓", "The day before · after, going round through Needs a look"),
        ("← →", "A week back · on  (PgUp/PgDn: 4 weeks)"),
        ("Home  ·  End", "The first day · today"),
        ("F  ·  Shift+F", "Next · previous filter: all, routines, tasks, goals, then one at a time"),
        ("Esc", "From Needs a look back to the days"),
        ("T  ·  W", "On a stuck task: tomorrow · keep it a week"),
        ("Space  ·  E  ·  D", "On a routine: pause · edit · delete"),
    ]),
    ("In a form", [
        ("Tab", "Next field   ← →  change a choice"),
        ("Space", "Flip a switch or a day"),
        ("Enter  ·  Esc", "Save · cancel"),
    ]),
]


class Shortcuts(Sheet):
    WIDTH = 460

    def build(self, body):
        p = self.p
        self.label(body, "Keyboard shortcuts", ui.f.h).pack(anchor="w")
        for title, keys in SHORTCUTS:
            self.section(body, title, 14)
            grid = tk.Frame(body, bg=p.surf)
            grid.pack(fill="x")
            grid.columnconfigure(1, weight=1)
            for i, (k, what) in enumerate(keys):
                tk.Label(grid, text=k, font=ui.f.small_b, fg=p.text, bg=p.surf2, padx=px(8), pady=px(2)).grid(
                    row=i, column=0, sticky="w", pady=px(2))
                self.label(grid, what, ui.f.small, p.muted).grid(row=i, column=1, sticky="w", padx=(px(12), 0))
        bar = self.buttons(body)
        Btn(bar, self.pal, "Got it", self.close, "primary").pack(side="right")

    def key(self, e):
        if e.char == "?" or e.keysym == "F1":  # the key that opened it closes it too
            self.close()
            return "break"
        if e.keysym in ("Up", "Down"):  # nothing to pick here, so they scroll
            self.scroll(px(-40) if e.keysym == "Up" else px(40))
            return "break"
        return super().key(e)


class Popover:
    """A small menu at the mouse (right-click on a row)."""

    def __init__(self, app, x, y, items):
        self.app, self.items, self.hover = app, [i for i in items if i], None
        p = app.p
        f = ui.f.body
        self.ih = px(34)
        w = max(f.measure(label) for label, *_ in self.items) + px(44)
        h = len(self.items) * self.ih + px(12)
        self.cv = tk.Canvas(app.root, width=w, height=h, bg=p.bg, highlightthickness=0, bd=0, takefocus=0,
                            cursor="hand2")
        self.w, self.h = w, h
        self.cv.bind("<Motion>", lambda e: self._hover(self._at(e.y)))
        self.cv.bind("<Leave>", lambda e: self._hover(None))
        self.cv.bind("<Button-1>", self._click)
        W, H = app.root.winfo_width(), app.root.winfo_height()
        self.cv.place(x=min(x, W - w - px(8)), y=min(y, H - h - px(8)))
        tk.Misc.lift(self.cv)
        self.draw()

    def _at(self, y):
        i = int((y - px(6)) // self.ih)
        return i if 0 <= i < len(self.items) else None

    def _hover(self, i):
        if i != self.hover:
            self.hover = i
            self.draw()

    def draw(self):
        p, cv = self.app.p, self.cv
        cv.delete("all")
        rrect(cv, 0, 0, self.w, self.h, px(10), p.surf2, p.bg, outline=p.line, bw=1)
        for i, (label, _cmd, color) in enumerate(self.items):
            y = px(6) + i * self.ih
            if i == self.hover:
                rrect(cv, px(5), y, self.w - px(5), y + self.ih, px(7), mix(p.surf2, p.text, .08), p.surf2)
            cv.create_text(px(16), y + self.ih / 2 - vc(ui.f.body), text=label, anchor="w", font=ui.f.body, fill=color or p.text)

    def _click(self, e):
        i = self._at(e.y)
        self.app.close_popover()
        if i is not None:
            self.items[i][1]()
        return "break"

    def close(self):
        self.cv.destroy()
