"""LockIN for Windows (desktop).

Run:   pythonw lockin_desktop.pyw            (main window)
       pythonw lockin_desktop.pyw --widget   (start as the small desktop widget)
Build: see build.bat (PyInstaller, single .exe)
"""
from __future__ import annotations

import subprocess
import sys
import tkinter as tk
import tkinter.font as tkfont
from datetime import date, datetime
from pathlib import Path
from tkinter import messagebox

HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
for p in (HERE, HERE.parent / "shared"):
    if (p / "lockin_core.py").exists():
        sys.path.insert(0, str(p))
        break

from lockin_core import (DAY_NAMES, PRIORITIES, REPEAT_LABELS, Routine, Store,  # noqa: E402
                         Task, date_example, parse_time, plan_date, reminder_text,
                         upcoming_heading)

IS_WIN = sys.platform.startswith("win")

# ── dark theme ──
BG = "#0f1115"
SURF = "#171a21"
SURF2 = "#1f232c"
HOVER = "#252a35"
BORDER = "#2a2f3a"
TEXT = "#e6e8ee"
MUTED = "#8b93a5"
ACCENT = "#8b7cf6"
OK = "#34d399"
PRI_COL = {1: "#f87171", 2: "#fbbf24", 3: "#60a5fa"}


def pick_font() -> str:
    fams = set(tkfont.families())
    for f in ("Segoe UI Variable Text", "Segoe UI", "Inter", "Cantarell", "DejaVu Sans"):
        if f in fams:
            return f
    return tkfont.nametofont("TkDefaultFont").actual("family")


class UI:
    font = "TkDefaultFont"

    @classmethod
    def f(cls, size=10, weight="normal"):
        return (cls.font, size, weight)


def label(parent, text="", size=10, weight="normal", fg=TEXT, bg=None, **kw):
    return tk.Label(parent, text=text, font=UI.f(size, weight), fg=fg, bg=bg or parent["bg"], **kw)


def button(parent, text, command, primary=False, size=10, padx=14, pady=6, bg=None):
    base = ACCENT if primary else (bg or SURF2)
    hover = "#9d90f8" if primary else HOVER
    b = tk.Label(parent, text=text, font=UI.f(size, "bold" if primary else "normal"),
                 fg="#ffffff" if primary else TEXT, bg=base, padx=padx, pady=pady, cursor="hand2")
    b.bind("<Button-1>", lambda e: command())
    b.bind("<Enter>", lambda e: b.config(bg=hover))
    b.bind("<Leave>", lambda e: b.config(bg=base))
    return b


class Segmented(tk.Frame):
    """Pill-style toggle: [ Priority | Time ]"""

    def __init__(self, parent, options: list[tuple[str, str]], value: str, on_change, size=9):
        super().__init__(parent, bg=SURF2, padx=2, pady=2)
        self.on_change, self.value, self.btns = on_change, value, {}
        for key, text in options:
            b = tk.Label(self, text=text, font=UI.f(size), padx=10, pady=3, cursor="hand2")
            b.pack(side="left")
            b.bind("<Button-1>", lambda e, k=key: self.set(k, notify=True))
            self.btns[key] = b
        self.set(value)

    def set(self, key, notify=False):
        self.value = key
        for k, b in self.btns.items():
            b.config(bg=ACCENT if k == key else SURF2, fg="#ffffff" if k == key else MUTED)
        if notify:
            self.on_change(key)


class ScrollList(tk.Frame):
    def __init__(self, parent):
        super().__init__(parent, bg=BG)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0, bd=0)
        self.inner = tk.Frame(self.canvas, bg=BG)
        self.win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.pack(fill="both", expand=True)
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.win, width=e.width))
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.canvas.bind_all(seq, self._wheel, add="+")

    def _wheel(self, e):
        if not str(e.widget).startswith(str(self)):
            return
        if self.inner.winfo_height() <= self.canvas.winfo_height():
            return
        step = -1 if (getattr(e, "num", 0) == 4 or e.delta > 0) else 1
        self.canvas.yview_scroll(step * 2, "units")

    def clear(self):
        for w in self.inner.winfo_children():
            w.destroy()
        self.canvas.yview_moveto(0)


def check_circle(parent, done: bool, color: str, on_click, size=22, bg=SURF):
    c = tk.Canvas(parent, width=size, height=size, bg=bg, highlightthickness=0, cursor="hand2")
    pad = 3
    if done:
        c.create_oval(pad, pad, size - pad, size - pad, fill=OK, outline=OK)
        c.create_line(size * .3, size * .52, size * .45, size * .66, size * .72, size * .36, fill=BG, width=2.2)
    else:
        c.create_oval(pad, pad, size - pad, size - pad, outline=color, width=2)
    c.bind("<Button-1>", lambda e: on_click())
    return c


# ═════════════════════════ editor dialog ═════════════════════════

class Editor(tk.Toplevel):
    """One dialog for tasks and routines. kind = 'task' | 'routine'."""

    def __init__(self, app: "App", kind: str, item=None, title_prefill: str = ""):
        super().__init__(app.root)
        self.app, self.kind, self.item = app, kind, item
        self.configure(bg=SURF, padx=22, pady=18)
        self.title(("Edit " if item else "New ") + kind)
        self.resizable(False, False)
        self.transient(app.root)
        self.attributes("-topmost", True)

        label(self, ("Edit " if item else "New ") + kind, 14, "bold").pack(anchor="w")
        if kind == "task" and item and item.routine_id:
            label(self, "From a routine: changes here apply to today only.", 9, fg=MUTED).pack(anchor="w")

        self.title_var = tk.StringVar(value=item.title if item else title_prefill)
        self._section("What")
        e = tk.Entry(self, textvariable=self.title_var, font=UI.f(12), bg=SURF2, fg=TEXT,
                     insertbackground=TEXT, relief="flat", highlightthickness=1,
                     highlightbackground=BORDER, highlightcolor=ACCENT, width=34)
        e.pack(fill="x", ipady=6)
        e.focus_set()
        e.icursor("end")

        self._section("Priority")
        self.pri = Segmented(self, [(1, "  High  "), (2, " Medium "), (3, "  Low  ")],
                             item.priority if item else 2, lambda k: None, size=10)
        self.pri.pack(anchor="w")

        if kind == "routine":
            self._section("Repeat")
            self.repeat = tk.StringVar(value=item.repeat if item else "daily")
            rep = tk.Frame(self, bg=SURF)
            rep.pack(fill="x")
            self.repeat_seg = Segmented(rep, [("daily", "Every day"), ("weekdays", "Weekdays"),
                                              ("weekends", "Weekends"), ("days", "Pick days"),
                                              ("once", "One date")],
                                        self.repeat.get(), self._repeat_changed, size=9)
            self.repeat_seg.pack(anchor="w")
            self.extra = tk.Frame(self, bg=SURF)
            self.extra.pack(fill="x", pady=(8, 0))
            self.days = set(item.days if item and item.days else [0, 2, 4])
            self.once_shown = item.date if item and item.date else ""
            self.once_var = tk.StringVar(value=self.once_shown)
            self._repeat_changed(self.repeat.get())
        else:
            self._section("Day")
            today = date.today().isoformat()
            # empty for today's (and overdue) tasks; left empty when editing, an overdue task keeps its date
            self.date_shown = "" if not item or item.date <= today else item.date
            self.date_var = tk.StringVar(value=self.date_shown)
            self._entry(self.date_var, f"today · tomorrow · fri · {date_example(app.store.date_order)} · 2026-12-25")

        self._section("Time (optional)")
        self.time_var = tk.StringVar(value=(item.time or "") if item else "")
        self._entry(self.time_var, "e.g. 7:30, 19:00 or 6pm")

        default_remind = item.remind if item else (kind == "routine")
        self.remind = tk.BooleanVar(value=default_remind)
        rf = tk.Frame(self, bg=SURF)
        rf.pack(fill="x", pady=(12, 0))
        tk.Checkbutton(rf, text="  Remind me at this time", variable=self.remind, font=UI.f(10),
                       bg=SURF, fg=TEXT, selectcolor=SURF2, activebackground=SURF,
                       activeforeground=TEXT, highlightthickness=0, bd=0).pack(anchor="w")
        if kind == "routine":
            self.active = tk.BooleanVar(value=item.active if item else True)
            tk.Checkbutton(rf, text="  Active (uncheck to pause)", variable=self.active, font=UI.f(10),
                           bg=SURF, fg=TEXT, selectcolor=SURF2, activebackground=SURF,
                           activeforeground=TEXT, highlightthickness=0, bd=0).pack(anchor="w")

        self.err = label(self, "", 9, fg=PRI_COL[1])
        self.err.pack(anchor="w", pady=(8, 0))

        bar = tk.Frame(self, bg=SURF)
        bar.pack(fill="x", pady=(8, 0))
        button(bar, "Save", self.save, primary=True).pack(side="right")
        button(bar, "Cancel", self.destroy).pack(side="right", padx=8)
        if item:
            button(bar, "Delete", self.delete, bg=SURF).pack(side="left")
        self.bind("<Return>", lambda e: self.save())
        self.bind("<Escape>", lambda e: self.destroy())
        self.update_idletasks()
        x = app.root.winfo_rootx() + (app.root.winfo_width() - self.winfo_width()) // 2
        y = app.root.winfo_rooty() + 40
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.grab_set()

    def _section(self, text):
        label(self, text.upper(), 8, "bold", fg=MUTED).pack(anchor="w", pady=(12, 4))

    def _entry(self, var, hint, parent=None):
        parent = parent or self
        e = tk.Entry(parent, textvariable=var, font=UI.f(11), bg=SURF2, fg=TEXT, insertbackground=TEXT,
                     relief="flat", highlightthickness=1, highlightbackground=BORDER,
                     highlightcolor=ACCENT, width=34)
        e.pack(fill="x", ipady=4)
        label(parent, hint, 8, fg=MUTED).pack(anchor="w")
        return e

    def _repeat_changed(self, key):
        self.repeat.set(key)
        for w in self.extra.winfo_children():
            w.destroy()
        if key == "days":
            row = tk.Frame(self.extra, bg=SURF)
            row.pack(anchor="w")
            self.day_btns = []
            for i, n in enumerate(DAY_NAMES):
                b = tk.Label(row, text=n, font=UI.f(9, "bold"), width=4, pady=4, cursor="hand2")
                b.pack(side="left", padx=2)
                b.bind("<Button-1>", lambda e, i=i: self._toggle_day(i))
                self.day_btns.append(b)
            self._paint_days()
        elif key == "once":
            self._entry(self.once_var, f"e.g. 2026-12-25 · {date_example(self.app.store.date_order)} · fri · +3",
                        parent=self.extra)
        else:
            label(self.extra, {"daily": "Shows up on your board every morning.",
                               "weekdays": "Monday to Friday.",
                               "weekends": "Saturday and Sunday."}[key], 9, fg=MUTED).pack(anchor="w")

    def _toggle_day(self, i):
        self.days ^= {i}
        self._paint_days()

    def _paint_days(self):
        for i, b in enumerate(self.day_btns):
            on = i in self.days
            b.config(bg=ACCENT if on else SURF2, fg="#ffffff" if on else MUTED)

    def save(self):
        try:
            title = self.title_var.get().strip()
            if not title:
                raise ValueError("Give it a name first")
            tm = parse_time(self.time_var.get())
            remind = self.remind.get()
            if remind and not tm:
                if self.kind == "routine" or self.time_var.get().strip():
                    raise ValueError("A reminder needs a time (or untick the reminder)")
                remind = False
            pri = self.pri.value
            if self.kind == "task":
                data = dict(title=title, priority=pri, time=tm, remind=remind,
                            date=plan_date(self.date_var.get(), current=self.item.date, shown=self.date_shown,
                                           order=self.app.store.date_order)
                            if self.item else plan_date(self.date_var.get(), order=self.app.store.date_order))
                if self.item:
                    self.app.store.update_task(self.item.id, **data)
                else:
                    self.app.store.add_task(**data)
            else:
                rep = self.repeat.get()
                data = dict(title=title, priority=pri, time=tm, remind=remind, repeat=rep,
                            active=self.active.get(), days=sorted(self.days) if rep == "days" else [],
                            date=None)
                if rep == "days" and not self.days:
                    raise ValueError("Pick at least one day")
                if rep == "once":
                    if not self.once_var.get().strip():
                        raise ValueError("Pick the date")
                    order = self.app.store.date_order
                    data["date"] = plan_date(self.once_var.get(), current=self.item.date, shown=self.once_shown,
                                             order=order) if self.item else plan_date(self.once_var.get(), order=order)
                    if data["active"] and data["date"] < date.today().isoformat():
                        raise ValueError("That date has passed: pick a new one, or untick Active")
                if self.item:
                    self.app.store.update_routine(self.item.id, **data)
                else:
                    self.app.store.add_routine(**data)
        except ValueError as e:
            self.err.config(text=str(e))
            return
        self.destroy()
        self.app.render()

    def delete(self):
        if self.kind == "task":
            self.app.store.delete_task(self.item.id)
        else:
            if not messagebox.askyesno("Delete routine", f"Delete “{self.item.title}”?\n"
                                       "Its unfinished task on today's board goes too.", parent=self):
                return
            self.app.store.delete_routine(self.item.id)
        self.destroy()
        self.app.render()


# ═════════════════════════ main window ═════════════════════════

class App:
    def __init__(self, start_widget=False):
        self.store = Store(source="desktop")
        self.store.refresh_day()
        self.day = date.today()
        self.root = tk.Tk()
        UI.font = pick_font()
        self.root.title("LockIN")
        self.root.configure(bg=BG)
        self.root.geometry("460x680")
        self.root.minsize(380, 480)
        self._set_icon()
        self.tab = "today"
        self.show_later = False  # the "Coming up" section under Today's tasks is open
        self.widget: Widget | None = None
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        # header
        head = tk.Frame(self.root, bg=BG, padx=20, pady=16)
        head.pack(fill="x")
        top = tk.Frame(head, bg=BG)
        top.pack(fill="x")
        label(top, "LockIN", 20, "bold", fg=ACCENT).pack(side="left")
        icons = tk.Frame(top, bg=BG)
        icons.pack(side="right")
        button(icons, "Settings", self.open_settings, padx=8, pady=2, bg=BG, size=9).pack(side="right")
        button(icons, "Widget", self.show_widget, padx=8, pady=2, bg=BG, size=9).pack(side="right", padx=4)
        self.date_lbl = label(head, "", 11, fg=MUTED)
        self.date_lbl.pack(anchor="w")
        self.prog = tk.Canvas(head, height=6, bg=SURF2, highlightthickness=0)
        self.prog.pack(fill="x", pady=(10, 0))
        self.prog_lbl = label(head, "", 9, fg=MUTED)
        self.prog_lbl.pack(anchor="e")

        # tabs
        tabs = tk.Frame(self.root, bg=BG, padx=20)
        tabs.pack(fill="x")
        self.tabs = Segmented(tabs, [("today", "   Today   "), ("routines", "  Routines  ")],
                              "today", self.switch_tab, size=10)
        self.tabs.pack(side="left")
        self.sort_seg = Segmented(tabs, [("priority", "Priority"), ("time", "Time")],
                                  self.store.settings.get("sort", "priority"), self.set_sort)
        self.sort_lbl = label(tabs, "Sort", 9, fg=MUTED)

        # add bar
        self.addbar = tk.Frame(self.root, bg=BG, padx=20, pady=12)
        self.addbar.pack(fill="x")
        self.quick = tk.StringVar()
        self.quick_entry = tk.Entry(self.addbar, textvariable=self.quick, font=UI.f(11), bg=SURF,
                                    fg=TEXT, insertbackground=TEXT, relief="flat",
                                    highlightthickness=1, highlightbackground=BORDER,
                                    highlightcolor=ACCENT)
        self.quick_entry.pack(side="left", fill="x", expand=True, ipady=7)
        self.quick_entry.bind("<Return>", lambda e: self.quick_add())
        self.quick_entry.bind("<FocusIn>", lambda e: self._placeholder(False))
        self.quick_entry.bind("<FocusOut>", lambda e: self._placeholder(True))
        self.add_btn = button(self.addbar, "+", self.open_add, primary=True, size=12, padx=12, pady=3)
        self.add_btn.pack(side="left", padx=(8, 0))

        self.list = ScrollList(self.root)
        self.list.pack(fill="both", expand=True, padx=20, pady=(0, 6))
        self.hint = label(self.root, "", 8, fg=MUTED)
        self.hint.pack(pady=(0, 8))

        self.root.bind("<Control-n>", lambda e: self.open_add())
        self.root.bind("<Control-Key-1>", lambda e: self.tabs.set("today", True))
        self.root.bind("<Control-Key-2>", lambda e: self.tabs.set("routines", True))
        self.root.bind("<Control-s>", lambda e: self.set_sort(
            "time" if self.store.settings.get("sort") == "priority" else "priority", repaint_seg=True))

        self._placeholder(True)
        self.render()
        self.tick()
        if start_widget:
            self.show_widget()

    def _set_icon(self):
        here = Path(__file__).resolve().parent if not hasattr(sys, "_MEIPASS") else HERE
        try:
            if (here / "lockin.png").exists():
                self._icon = tk.PhotoImage(file=str(here / "lockin.png"))
                self.root.iconphoto(True, self._icon)
            if IS_WIN and (here / "lockin.ico").exists():
                self.root.iconbitmap(default=str(here / "lockin.ico"))
        except tk.TclError:
            pass

    def _placeholder(self, show):
        text = "Add a task for today…  (Enter)" if self.tab == "today" else "New routine name…  (Enter)"
        if show and not self.quick.get():
            self.quick_entry.config(fg=MUTED)
            self.quick.set(text)
            self._ph = True
        elif not show and getattr(self, "_ph", False):
            self.quick.set("")
            self.quick_entry.config(fg=TEXT)
            self._ph = False

    def quick_text(self):
        return "" if getattr(self, "_ph", False) else self.quick.get().strip()

    # ── actions ──
    def quick_add(self):
        text = self.quick_text()
        if not text:
            return self.open_add()
        if self.tab == "today":
            self.store.add_task(text)
            self.quick.set("")
            self.render()
        else:
            self.quick.set("")
            Editor(self, "routine", title_prefill=text)

    def open_add(self):
        text = self.quick_text()
        self.quick.set("")
        self._placeholder(self.root.focus_get() is not self.quick_entry)
        Editor(self, "task" if self.tab == "today" else "routine", title_prefill=text)

    def switch_tab(self, key):
        self.tab = key
        self.quick.set("")
        self._ph = False
        self._placeholder(self.root.focus_get() is not self.quick_entry)
        self.render()

    def set_sort(self, key, repaint_seg=False):
        self.store.set_sort(key)
        if repaint_seg:
            self.sort_seg.set(key)
        self.render()

    def toggle(self, t: Task):
        self.store.toggle(t.id)
        self.render()

    def toggle_routine(self, r: Routine):
        if not r.active and r.passed():  # its one date is over: turning it on needs a new date
            Editor(self, "routine", r)
            return
        self.store.update_routine(r.id, active=not r.active)
        self.render()

    # ── rendering ──
    def render(self):
        today = date.today()
        self.date_lbl.config(text=today.strftime("%A, %d %B"))
        tasks = self.store.today_tasks()
        done = sum(t.done for t in tasks)
        self.prog.update_idletasks()
        w = self.prog.winfo_width() or 400
        self.prog.delete("all")
        if tasks:
            self.prog.create_rectangle(0, 0, w * done / len(tasks), 6, fill=OK if done == len(tasks) else ACCENT, width=0)
        self.prog_lbl.config(text=("All done. Locked in." if tasks and done == len(tasks)
                                   else f"{done} of {len(tasks)} done") if tasks else "")
        if self.tab == "today":
            self.sort_seg.pack(side="right")
            self.sort_lbl.pack(side="right", padx=(0, 6))
            self.sort_seg.set(self.store.settings.get("sort", "priority"))
        else:
            self.sort_seg.pack_forget()
            self.sort_lbl.pack_forget()
        self.list.clear()
        if self.tab == "today":
            self.render_today(tasks, today)
            self.hint.config(text="Click the circle to finish · click a task to edit · Ctrl+N new")
        else:
            self.render_routines()
            self.hint.config(text="Routines drop onto Today automatically on the days you choose")
        if self.widget:
            self.widget.render()

    def render_today(self, tasks, today):
        later = self.store.upcoming(today)
        if not tasks:
            box = tk.Frame(self.list.inner, bg=BG, pady=60 if not later else 30)
            box.pack(fill="x")
            label(box, "Nothing on today", 13, "bold", fg=MUTED).pack()
            label(box, "Type above and press Enter, or set up a routine.", 10, fg=MUTED).pack(pady=4)
        for t in tasks:
            self.task_row(t, today)
        if later:
            self.render_later(later, today)

    def render_later(self, days, today):
        """Tasks scheduled for later days, under Today's: a "Coming up (N)" line that opens a list by day."""
        n = sum(len(ts) for _, ts in days)
        head = label(self.list.inner, f"{'▾' if self.show_later else '▸'}  Coming up ({n})", 10, "bold",
                     fg=ACCENT, anchor="w", bg=BG, cursor="hand2")
        head.pack(fill="x", pady=(14, 2))
        head.bind("<Button-1>", lambda e: self.toggle_later())
        if not self.show_later:
            return
        for iso, ts in days:
            name, how = upcoming_heading(iso, today)
            day = tk.Frame(self.list.inner, bg=BG)
            day.pack(fill="x", pady=(8, 0))
            label(day, name, 9, "bold", fg=TEXT, bg=BG).pack(side="left")
            if how:
                label(day, how, 9, fg=MUTED, bg=BG).pack(side="right")
            for t in ts:
                self.task_row(t, today, later=True)

    def toggle_later(self):
        self.show_later = not self.show_later
        self.render()

    def task_row(self, t: Task, today, later=False):
        """A task on Today, or (later=True) one scheduled for a later day: it can't be ticked before then."""
        row = tk.Frame(self.list.inner, bg=SURF, cursor="hand2")
        row.pack(fill="x", pady=3)
        tk.Frame(row, bg=PRI_COL[t.priority] if not t.done else BORDER, width=4).pack(side="left", fill="y")
        if later:
            circle = check_circle(row, t.done, BORDER, lambda: None)
            circle.config(cursor="arrow")
        else:
            circle = check_circle(row, t.done, PRI_COL[t.priority], lambda: self.toggle(t))
        circle.pack(side="left", padx=(10, 8), pady=10)
        body = tk.Frame(row, bg=SURF)
        body.pack(side="left", fill="x", expand=True, pady=8)
        f = UI.f(11)
        if t.done:
            f = tkfont.Font(family=UI.font, size=11, overstrike=True)
        title = label(body, t.title, fg=MUTED if t.done else TEXT, anchor="w", justify="left", wraplength=300)
        title.config(font=f)
        title.pack(fill="x")
        meta = []
        if t.date < today.isoformat() and not t.done:
            meta.append("overdue")
        if t.routine_id:
            meta.append("routine")
        meta.append(PRIORITIES[t.priority])
        if t.remind and t.time and not t.done:
            meta.append("reminder")
        label(body, " · ".join(meta), 8, fg=PRI_COL[1] if "overdue" in meta else MUTED, anchor="w").pack(fill="x")
        right = tk.Frame(row, bg=SURF)
        right.pack(side="right", padx=12)
        if t.time:
            label(right, t.time, 10,
                  "bold" if not t.done else "normal", fg=MUTED if t.done else TEXT).pack()
        widgets = [row, body, title, right] + list(body.winfo_children()) + list(right.winfo_children())

        def hover(on):
            circle.config(bg=HOVER if on else SURF)
            for w in widgets:
                try:
                    w.config(bg=HOVER if on else SURF)
                except tk.TclError:
                    pass
        for w in widgets:
            w.bind("<Enter>", lambda e: hover(True))
            w.bind("<Leave>", lambda e: hover(False))
            w.bind("<Button-1>", lambda e, t=t: Editor(self, "task", t))
            w.bind("<Button-3>", lambda e, t=t: self.task_menu(e, t, later))

    def task_menu(self, e, t: Task, later=False):
        m = tk.Menu(self.root, tearoff=0, bg=SURF2, fg=TEXT, activebackground=ACCENT, bd=0)
        if not later:  # a task for a later day can't be ticked yet
            m.add_command(label="Mark not done" if t.done else "Mark done", command=lambda: self.toggle(t))
        m.add_command(label="Edit…", command=lambda: Editor(self, "task", t))
        pm = tk.Menu(m, tearoff=0, bg=SURF2, fg=TEXT, activebackground=ACCENT)
        for p, n in PRIORITIES.items():
            pm.add_command(label=n, command=lambda p=p: (self.store.update_task(t.id, priority=p), self.render()))
        m.add_cascade(label="Priority", menu=pm)
        m.add_separator()
        m.add_command(label="Delete", command=lambda: (self.store.delete_task(t.id), self.render()))
        m.tk_popup(e.x_root, e.y_root)

    def render_routines(self):
        rs = sorted(self.store.routines, key=lambda r: (not r.active, r.time or "99", r.title.lower()))
        if not rs:
            box = tk.Frame(self.list.inner, bg=BG, pady=50)
            box.pack(fill="x")
            label(box, "No routines yet", 13, "bold", fg=MUTED).pack()
            label(box, "A routine puts a task on your Today board\non the days you pick, e.g. "
                       "“One LeetCode problem”\nevery day at 7:00 with a reminder.", 10, fg=MUTED,
                  justify="center").pack(pady=6)
            button(box, "+ New routine", lambda: Editor(self, "routine"), primary=True).pack(pady=8)
            return
        for r in rs:
            row = tk.Frame(self.list.inner, bg=SURF, cursor="hand2")
            row.pack(fill="x", pady=3)
            tk.Frame(row, bg=PRI_COL[r.priority] if r.active else BORDER, width=4).pack(side="left", fill="y")
            body = tk.Frame(row, bg=SURF)
            body.pack(side="left", fill="x", expand=True, padx=12, pady=8)
            label(body, r.title, 11, fg=TEXT if r.active else MUTED, anchor="w").pack(fill="x")
            label(body, r.describe(), 9, fg=MUTED, anchor="w").pack(fill="x")
            sw = tk.Label(row, text="On" if r.active else "Paused", font=UI.f(9, "bold"), padx=10, pady=3,
                          bg=OK if r.active else SURF2, fg=BG if r.active else MUTED, cursor="hand2")
            sw.pack(side="right", padx=12)
            sw.bind("<Button-1>", lambda e, r=r: self.toggle_routine(r))
            for w in [row, body] + list(body.winfo_children()):
                w.bind("<Button-1>", lambda e, r=r: Editor(self, "routine", r))

    # ── reminders + day rollover ──
    def tick(self):
        try:
            changed = self.store.reload_if_changed()
            if date.today() != self.day:
                self.day = date.today()
                self.store.refresh_day()
                changed = True
            due = self.store.due_reminders()
            if due:
                self.store.mark_reminded(due)
                for t in due:
                    Reminder(self, t)
            if changed:
                self.render()
        finally:
            self.root.after(20_000, self.tick)

    # ── widget / window ──
    def show_widget(self):
        if not self.widget:
            self.widget = Widget(self)
        self.widget.win.deiconify()
        self.widget.render()
        self.root.withdraw()

    def show_main(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self.render()

    def on_close(self):
        if self.store.settings.get("close_to_widget", True):
            self.show_widget()
        else:
            self.root.destroy()

    def quit(self):
        self.root.destroy()

    def open_settings(self):
        Settings(self)

    def run(self):
        self.store.record("app", "desktop", "opened")
        try:
            self.root.mainloop()
        finally:
            self.store.record("app", "desktop", "closed")


class Reminder(tk.Toplevel):
    """Always-on-top popup plus a Windows toast, so a reminder can't be missed."""

    def __init__(self, app: App, t: Task):
        super().__init__(app.root)
        self.app, self.t = app, t
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg=ACCENT, padx=2, pady=2)
        inner = tk.Frame(self, bg=SURF, padx=18, pady=14)
        inner.pack()
        label(inner, f"REMINDER  ·  {t.time}  ·  {PRIORITIES[t.priority]} priority", 9, fg=MUTED).pack(anchor="w")
        label(inner, t.title, 13, "bold", wraplength=300, justify="left").pack(anchor="w", pady=(4, 10))
        bar = tk.Frame(inner, bg=SURF)
        bar.pack(fill="x")
        button(bar, "Mark done", self.done, primary=True).pack(side="right")
        button(bar, "Got it", self.destroy).pack(side="right", padx=8)
        self.update_idletasks()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        n = sum(isinstance(w, Reminder) for w in app.root.winfo_children()) - 1
        self.geometry(f"+{sw - self.winfo_width() - 24}+{sh - (self.winfo_height() + 12) * (n + 1) - 60}")
        self.bell()
        toast(*reminder_text(t))

    def done(self):
        self.app.store.update_task(self.t.id, done=True)  # set, not toggle: it may be ticked elsewhere already
        self.app.render()
        self.destroy()


class Widget:
    """Small always-on-top desktop widget: today's unfinished tasks, tick them off in place."""

    def __init__(self, app: App):
        self.app = app
        w = self.win = tk.Toplevel(app.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        try:
            w.attributes("-alpha", 0.95)
        except tk.TclError:
            pass
        w.configure(bg=BORDER, padx=1, pady=1)
        self.frame = tk.Frame(w, bg=BG, padx=14, pady=10)
        self.frame.pack(fill="both", expand=True)
        pos = app.store.settings.get("widget_pos")
        sw = w.winfo_screenwidth()
        w.geometry(f"280x10+{pos[0]}+{pos[1]}" if pos else f"280x10+{sw - 300}+40")
        self._drag = None

    def render(self):
        for c in self.frame.winfo_children():
            c.destroy()
        tasks = self.app.store.today_tasks()
        left = [t for t in tasks if not t.done]
        head = tk.Frame(self.frame, bg=BG, cursor="fleur")
        head.pack(fill="x")
        label(head, "LockIN", 11, "bold", fg=ACCENT).pack(side="left")
        label(head, f"  {len(tasks) - len(left)}/{len(tasks)}", 9, fg=MUTED).pack(side="left")
        for txt, cmd in (("×", self.hide), ("open", self.app.show_main)):
            b = label(head, txt, 9 if txt == "open" else 12, fg=MUTED, cursor="hand2", padx=4)
            b.pack(side="right")
            b.bind("<Button-1>", lambda e, c=cmd: c())
        for wdg in (head,) + tuple(head.winfo_children()[:2]):
            wdg.bind("<ButtonPress-1>", self._start)
            wdg.bind("<B1-Motion>", self._move)
            wdg.bind("<ButtonRelease-1>", self._stop)
            wdg.bind("<Double-Button-1>", lambda e: self.app.show_main())
        tk.Frame(self.frame, bg=BORDER, height=1).pack(fill="x", pady=(6, 6))
        if not left:
            label(self.frame, "All clear for today" if tasks else "Nothing on today", 10, fg=OK if tasks else MUTED).pack(anchor="w", pady=4)
        for t in left[:10]:
            r = tk.Frame(self.frame, bg=BG)
            r.pack(fill="x", pady=1)
            check_circle(r, False, PRI_COL[t.priority], lambda t=t: self.app.toggle(t), size=18, bg=BG).pack(side="left")
            label(r, t.title if len(t.title) < 30 else t.title[:29] + "…", 10, anchor="w").pack(side="left", padx=6)
            if t.time:
                label(r, t.time, 9, fg=MUTED).pack(side="right")
        if len(left) > 10:
            label(self.frame, f"+{len(left) - 10} more", 9, fg=MUTED).pack(anchor="w")
        self.win.update_idletasks()
        h = self.frame.winfo_reqheight() + 2
        x, y = self.win.winfo_x(), self.win.winfo_y()
        self.win.geometry(f"280x{h}+{x}+{y}")

    def hide(self):
        # never leave LockIN with no visible window: hiding the widget brings the main window back
        self.win.withdraw()
        self.app.show_main()

    def _start(self, e):
        self._drag = (e.x_root - self.win.winfo_x(), e.y_root - self.win.winfo_y())

    def _move(self, e):
        if self._drag:
            self.win.geometry(f"+{e.x_root - self._drag[0]}+{e.y_root - self._drag[1]}")

    def _stop(self, e):
        if self._drag:
            self.app.store.settings["widget_pos"] = [self.win.winfo_x(), self.win.winfo_y()]
            self.app.store.save()
        self._drag = None


class Settings(tk.Toplevel):
    def __init__(self, app: App):
        super().__init__(app.root)
        self.app = app
        self.title("Settings")
        self.configure(bg=SURF, padx=22, pady=18)
        self.transient(app.root)
        self.resizable(False, False)
        label(self, "Settings", 14, "bold").pack(anchor="w", pady=(0, 10))
        self.close_w = tk.BooleanVar(value=app.store.settings.get("close_to_widget", True))
        self.startup = tk.BooleanVar(value=startup_enabled())
        for text, var, sub in (
            ("Closing the window shows the widget", self.close_w,
             "Keeps LockIN running so reminders always pop up."),
            ("Start with Windows (as the widget)", self.startup,
             "Your board is on screen as soon as you log in."),
        ):
            tk.Checkbutton(self, text="  " + text, variable=var, font=UI.f(10), bg=SURF, fg=TEXT,
                           selectcolor=SURF2, activebackground=SURF, activeforeground=TEXT,
                           highlightthickness=0, bd=0, state="normal" if (IS_WIN or var is not self.startup) else "disabled"
                           ).pack(anchor="w")
            label(self, sub, 9, fg=MUTED).pack(anchor="w", padx=(26, 0), pady=(0, 8))
        label(self, f"Data file: {app.store.path}", 8, fg=MUTED, wraplength=360, justify="left").pack(anchor="w", pady=(6, 10))
        bar = tk.Frame(self, bg=SURF)
        bar.pack(fill="x")
        button(bar, "Save", self.save, primary=True).pack(side="right")
        button(bar, "Quit LockIN", self.app.quit, bg=SURF).pack(side="left")
        self.grab_set()

    def save(self):
        self.app.store.settings["close_to_widget"] = self.close_w.get()
        self.app.store.save()
        if IS_WIN:
            set_startup(self.startup.get())
        self.destroy()


# ═════════════════════════ OS helpers ═════════════════════════

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def launch_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --widget'
    pyw = Path(sys.executable).with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else sys.executable}" "{Path(__file__).resolve()}" --widget'


def startup_enabled() -> bool:
    if not IS_WIN:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, "LockIN")
            return True
    except OSError:
        return False


def set_startup(on: bool) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, "LockIN", 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(k, "LockIN")
            except OSError:
                pass


def _xml(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;"))


def toast(title: str, body: str) -> None:
    """Native notification: Windows toast via PowerShell (no extra packages), notify-send elsewhere."""
    try:
        if IS_WIN:
            xml = (f'<toast scenario="reminder"><visual><binding template="ToastGeneric"><text>{_xml(title)}</text>'
                   f'<text>{_xml(body)}</text></binding></visual><actions><action content="OK" arguments="ok"/></actions>'
                   f'<audio src="ms-winsoundevent:Notification.Reminder"/></toast>')
            ps = (
                "[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]|Out-Null;"
                "[Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime]|Out-Null;"
                "$d=New-Object Windows.Data.Xml.Dom.XmlDocument;$d.LoadXml($env:LOCKIN_TOAST);"
                "$t=[Windows.UI.Notifications.ToastNotification]::new($d);"
                "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
                "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show($t)"
            )
            import os
            subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                             env={**os.environ, "LOCKIN_TOAST": xml},
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            subprocess.Popen(["notify-send", "-a", "LockIN", title, body])
    except OSError:
        pass  # the in-app popup is still shown


def main():
    App(start_widget="--widget" in sys.argv).run()


if __name__ == "__main__":
    main()
