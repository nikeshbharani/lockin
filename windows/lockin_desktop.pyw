"""LockIN for Windows (desktop).

Run:   pythonw lockin_desktop.pyw            (main window)
       pythonw lockin_desktop.pyw --widget   (start as the small desktop widget)
Build: see build.bat (PyInstaller, single .exe)

Only one LockIN runs at a time: starting it again brings the open one to the front.
The UI is drawn on Tk canvases, with antialiased shapes rendered into images, so it is sharp on high-DPI
screens, follows the Windows light/dark theme and scrolls smoothly. Standard library only.
"""
from __future__ import annotations

import math
import queue
import sys
import tkinter as tk
import tkinter.messagebox as messagebox
import traceback
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
for p in (HERE, HERE.parent / "shared"):
    if (p / "lockin_core.py").exists():
        sys.path.insert(0, str(p))
        break

from lockin_core import (PRIORITIES, DayEntry, DayRecord, Routine, Store, Task, all_done_text,  # noqa: E402
                         can_move_to_today, days_late, long_overdue)
from lockin_core import History as UndoHistory  # noqa: E402
from lockin_dates import day_name, upcoming_heading  # noqa: E402
from lockin_goals import (Goal, GoalView, cannot_break, cannot_tick, done_text, last_tick, pace_text,  # noqa: E402
                          step_text)
from lockin_insights import (HEALTH_DAYS, WEEKS, Insights, change_stamp, day_text, keep_for_now, month_marks, trend_text,  # noqa: E402
                             visible_weeks)
from lockin_core import default_data_dir  # noqa: E402
from lockin_db import Damaged, NewerVersion, StorageError  # noqa: E402
from lockin_report import report, save_crash  # noqa: E402
from lockin_sheets import Confirm, DoneBack, Editor, GoalEditor, Popover, Settings, Sheet, Shortcuts  # noqa: E402
from lockin_system import (IS_WIN, Reminder, SingleInstance, WheelHook, Widget, dpi_aware, style_window,  # noqa: E402
                           system_dark)
from lockin_widgets import THEMES, Art, Fonts, Segmented, clip, draw_switch, mix, px, rrect, ui, vc  # noqa: E402


# ═════════════════════════ main window ═════════════════════════

@dataclass
class Row:
    kind: str                # task, overdue, later, entry, routine, stuck, health, goal, step | goalhead, head, note, stats, empty | filters, heat, facts
    item: object = None
    text: str = ""
    right: str = ""
    action: object = None    # head: the right-hand text is a button
    sub: str = ""
    color: str = ""
    y0: int = 0
    y1: int = 0
    hit: tuple = ()          # (x0, y0, x1, y1) of a button drawn in the row
    day: object = None       # entry: the day it's listed under
    view: object = None      # goal, step: the GoalView it was made from

    @property
    def selectable(self) -> bool:
        return self.kind in ("task", "overdue", "later", "entry", "routine", "stuck", "health", "goal", "step")


TABS = [("today", "Today"), ("routines", "Routines"), ("goals", "Goals"), ("insights", "Insights")]
# Insights' squares, GitHub's greens: pale to deep on a light background, deep to bright on a dark one
HEAT = {True: ("#0e4429", "#006d32", "#26a641", "#39d353"), False: ("#9be9a8", "#40c463", "#30a14e", "#216e39")}
# Upcoming and History open from their buttons in the header, not from tabs
VIEWS = TABS + [("upcoming", "Upcoming"), ("history", "History")]


def day_label(d: date, today: date) -> str:
    name = {0: "Today · ", 1: "Yesterday · "}.get((today - d).days, "")
    return f"{name}{d:%a} {d.day} {d:%b}"


def day_count(rec: DayRecord) -> str:
    if rec.total is None:
        text = f"{rec.done} done"
    elif rec.today:
        text = f"{rec.done} of {rec.total} so far"
    else:
        text = f"{rec.done} of {rec.total} done"
    return text + (" · estimated" if rec.estimated else "")


def open_store(root: tk.Tk) -> Store:
    """The saved tasks. If they can't be loaded, ask what to do; SystemExit if the user leaves it as it is."""
    while True:
        try:
            store = Store(source="desktop")
            store.refresh_day()
            return store
        except Damaged as e:
            if e.offer:
                ask, act = f"They can be restored from {e.offer}.\n\nRestore them?", e.restore
            else:
                ask, act = "There's nothing to restore them from.\n\nStart with an empty board?", e.start_empty
            if not messagebox.askyesno("LockIN", f"Couldn't load your tasks: {e}.\n\n{ask}\n\n"
                                       "No closes LockIN and leaves everything as it is.", icon="warning", parent=root):
                raise SystemExit from None
            try:
                act()
            except StorageError as err:
                messagebox.showerror("LockIN", str(err), parent=root)
        except StorageError as e:
            messagebox.showerror("LockIN", str(e), parent=root)
            raise SystemExit from None


class App:
    MSG_MS = 5000
    THEME_POLL_MS = 3000
    _asking = False  # open_store is asking about a damaged file
    _crash_asked = False  # asked once already whether to report a crash: later ones are only saved

    def __init__(self, start_widget=False, instance: "SingleInstance | None" = None):
        self.instance = instance
        self.root = tk.Tk()
        self.root.withdraw()
        self.store = open_store(self.root)
        self.undo = UndoHistory(self.store)
        self.day = date.today()
        self.root.report_callback_exception = self.callback_error
        ui.S = self.root.winfo_fpixels("1i") / 96
        ui.f = Fonts(self.root)
        ui.art = Art(self.root)
        self.root.title("LockIN")
        self._set_icon()
        self.theme = self.p = THEMES["dark"]
        self._system_dark = system_dark()
        self.modal: Sheet | None = None
        self.popover: Popover | None = None
        self.widget: Widget | None = None
        self.reminders: list[Reminder] = []
        self.view, self.back = "today", "today"
        self.sel = {v: 0 for v, _ in VIEWS}
        self.kb = False                 # the selection shows once the keyboard is used
        self.goal_in: str | None = None  # Goals: the goal that's open (None: the list)
        self.goal_folded: set[str] = set()
        self.names: dict[str, str] = {}  # goal step id -> its goal's name
        self.ins_key = "all"            # Insights: the filter (all, routines, tasks, routine:<id>)
        self.ins_cursor: date | None = None  # the day picked (None: today)
        self.ins_right: int | None = None    # the week shown furthest right (None: this week)
        self.ins_hover: date | None = None   # the day under the mouse
        self._ins = None
        self.rows: list[Row] = []
        self.hover: tuple | None = None  # (row index, zone)
        self.head_hover = None
        self.foot_hover = None
        self.msg, self.msg_undo, self._msg_job = "", False, None
        self.scroll = self.target = 0.0
        self.content_h = 0
        self._anim = None
        self._render_job = None
        self._thumb_drag = None
        self.mx = px(20)
        self.W = px(480)

        r = self.root
        r.geometry(f"{px(480)}x{px(780)}")
        r.minsize(px(380), px(540))
        self.head = tk.Canvas(r, highlightthickness=0, bd=0, takefocus=0, height=px(112))
        self.head.pack(fill="x")
        self.tabwrap = tk.Frame(r)
        self.tabwrap.pack(fill="x", padx=self.mx, pady=(0, px(10)))
        self.tabs = Segmented(self.tabwrap, lambda: self.p, TABS, "today", self.set_view, height=38,
                              focusable=False, font=ui.f.tab)
        self.tabs.pack(fill="x")
        self.foot = tk.Canvas(r, highlightthickness=0, bd=0, takefocus=0, height=px(64))
        self.foot.pack(side="bottom", fill="x")
        self.cv = tk.Canvas(r, highlightthickness=0, bd=0, takefocus=0, yscrollincrement=1)
        self.cv.pack(fill="both", expand=True)

        self.cv.bind("<Button-1>", self.on_click)
        self.cv.bind("<B1-Motion>", self.on_drag)
        self.cv.bind("<ButtonRelease-1>", lambda e: setattr(self, "_thumb_drag", None))
        self.cv.bind("<Button-3>", self.on_right_click)
        self.cv.bind("<Motion>", lambda e: self.set_hover(*self.hit(e.x, e.y)))
        self.cv.bind("<Leave>", lambda e: self.set_hover(None, None))
        self.cv.bind("<Configure>", lambda e: self.render_soon())
        self.head.bind("<Motion>", self.on_head_motion)
        self.head.bind("<Leave>", lambda e: self._set_head_hover(None))
        self.head.bind("<Button-1>", self.on_head_click)
        self.foot.bind("<Motion>", self.on_foot_motion)
        self.foot.bind("<Leave>", lambda e: self._set_foot_hover(None))
        self.foot.bind("<Button-1>", self.on_foot_click)
        # a click outside an open sheet or menu only closes it (checked before the click does anything else)
        self.tabs.bind("<Button-1>", lambda e: self._outside_click(e) or self.tabs._click(e))
        r.bind("<Key>", self.on_key)
        r.bind("<MouseWheel>", self.on_wheel)  # (where the hook below isn't available)
        r.bind("<Button-4>", lambda e: self.wheel(120))
        r.bind("<Button-5>", lambda e: self.wheel(-120))
        r.bind("<Configure>", self._root_configure)
        r.protocol("WM_DELETE_WINDOW", self.on_close)
        self.wheel_hook = WheelHook()

        self.apply_theme(render=False)
        self._center()
        self.render()
        self.tick()
        if self.wheel_hook.hook:
            self.poll_wheel()
        self.root.after(self.THEME_POLL_MS, self.poll_theme)
        self.root.after(200, self.poll_instance)
        if start_widget:
            self.show_widget()
        else:
            self.show_main()

    # ── setup ──
    def _set_icon(self):
        try:
            if (HERE / "lockin.png").exists():
                self._icon = tk.PhotoImage(master=self.root, file=str(HERE / "lockin.png"))
                self.root.iconphoto(True, self._icon)
            if IS_WIN and (HERE / "lockin.ico").exists():
                self.root.iconbitmap(default=str(HERE / "lockin.ico"))
        except tk.TclError:
            pass

    def _center(self):
        r = self.root
        r.update_idletasks()
        w, h = px(480), px(780)
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        h = min(h, sh - px(100))
        r.geometry(f"{w}x{h}+{(sw - w) // 2}+{max(0, (sh - h) // 2 - px(20))}")

    def theme_key(self) -> str:
        key = self.store.settings.get("theme", "system")
        if key not in THEMES:
            key = "dark" if self._system_dark else "light"
        return key

    def apply_theme(self, render=True):
        self.theme = THEMES[self.theme_key()]
        self.p = self.theme.dimmed() if self.modal else self.theme
        p = self.p
        for w in (self.root, self.head, self.foot, self.cv, self.tabwrap, self.tabs):
            w.configure(bg=p.bg)
        style_window(self.root, self.theme)
        if self.widget:
            self.widget.restyle()
        if render:
            self.render()

    def poll_theme(self):
        try:
            dark = system_dark()
            if dark != self._system_dark:
                self._system_dark = dark
                if self.store.settings.get("theme", "system") == "system":
                    self.apply_theme()
                    if isinstance(self.modal, Settings):
                        Settings(self)
        finally:
            self.root.after(self.THEME_POLL_MS, self.poll_theme)

    def poll_instance(self):
        try:
            while self.instance:
                cmd = self.instance.q.get_nowait()
                if cmd == "widget" and self.root.state() == "withdrawn":
                    self.show_widget()
                else:
                    self.show_main()
        except queue.Empty:
            pass
        finally:
            self.root.after(200, self.poll_instance)

    def set_setting(self, key, value):
        self.store.set_setting(key, value)

    # ── modal sheets and menus ──
    def open_modal(self, sheet):
        self.close_popover()
        if self.modal:
            self.modal.cv.destroy()
        self.modal = sheet
        self.p = self.theme.dimmed()
        self.hover = self.head_hover = self.foot_hover = None
        self.root.configure(bg=self.p.bg)
        self.render()

    def close_modal(self, sheet):
        if self.modal is sheet:
            self.modal = None
            self.p = self.theme
            self.root.configure(bg=self.p.bg)
            self.render()
            self.root.focus_set()

    def crashed(self, e):
        """Something LockIN didn't expect, in a click or a timer (the window stays open): keep the details,
        and offer once to report them."""
        traceback.print_exception(type(e), e, e.__traceback__)  # (to the console, when run from one)
        saved = save_crash(self.store.path.parent, e, "windows")
        if not saved:
            self.flash("Something went wrong, and its details couldn't be saved")
            return
        if self._crash_asked:
            return
        self._crash_asked = True
        if messagebox.askyesno("LockIN hit a problem", CRASH_QUESTION, parent=self.root):
            self.report_problem()

    def report_problem(self):
        """Settings' Report a problem, or yes after a crash: a GitHub issue to read and send."""
        url, opened, crash = report(self.store.path.parent, windows_details(self.store.settings))
        if opened:
            self.flash(("Opened a GitHub issue with the last crash in it" if crash else "Opened a GitHub issue")
                       + ": read it, then send it")
        else:
            self.root.clipboard_clear()
            self.root.clipboard_append(url)
            self.flash("Couldn't open a browser: the link is copied, paste it into one")

    def close_popover(self):
        if self.popover:
            self.popover.close()
            self.popover = None

    def _outside_click(self, e):
        if self.popover:
            self.close_popover()
            return "break"
        if self.modal and self.modal.dismissable:
            self.modal.close()
            return "break"
        return None

    def _root_configure(self, e):
        if e.widget is self.root and self.modal:
            self.modal.layout()

    def callback_error(self, kind, e, tb):
        """Something couldn't be saved or read (disk full, file damaged): say so; the board shows what is saved."""
        if not isinstance(e, StorageError):
            self.crashed(e)
            return
        if isinstance(e, (Damaged, NewerVersion)):
            if self._asking:
                return  # the question is already on screen; timers go on behind it
            self._asking = True
            try:
                self.store = open_store(self.root)
                self.undo = UndoHistory(self.store)
            except SystemExit:
                self.quit()
                return
            finally:
                self._asking = False
        else:
            self.flash(str(e))
        self.render()

    def loaded(self):
        """Another board has taken this one's place (a copy was loaded)."""
        self.day = date.today()
        self.undo.clear()
        self.view = self.back = "today"
        self.tabs.set("today")
        self.sel, self.kb = {v: 0 for v, _ in VIEWS}, False
        self.goal_in, self.goal_folded = None, set()
        self.ins_key, self.ins_cursor, self.ins_right, self._ins = "all", None, None, None
        self.scroll = self.target = 0.0
        self.apply_theme()

    # ── messages ──
    def flash(self, text, undo=False):
        self.msg, self.msg_undo = text, undo
        if self._msg_job:
            self.root.after_cancel(self._msg_job)
        self._msg_job = self.root.after(self.MSG_MS, self._clear_msg)
        self.render_foot()

    def _clear_msg(self):
        self.msg, self.msg_undo, self._msg_job = "", False, None
        self.render_foot()

    # ── data actions (all through undo, like the terminal app) ──
    def check_day(self):
        if date.today() != self.day:
            self.store.refresh_day()  # first: if it can't be saved, the next check tries again
            self.day = date.today()
            self.undo.clear()

    def do(self, label, action, msg=None, undo=True):
        self.check_day()
        self.undo.do(label, action)
        if msg:
            self.flash(msg, undo)
        self.render()

    def toggle(self, t: Task):
        just = not t.done
        tid, title = t.id, t.title
        self.check_day()
        self.undo.do(f"{'tick' if just else 'untick'} “{title}”", lambda: self.store.toggle(tid))
        todo, late, _ = self.store.board()
        step = next((g for g in self.store.goals if g.id == t.goal_id), None)
        if just:
            self.flash(done_text(self.store, step) if step else
                       f"Done · {len(todo)} to go" if todo else all_done_text(late), True)
        else:
            self.flash(f"Reopened “{title}”", True)
        self.render()

    def toggle_overdue(self):
        self.set_setting("show_long_overdue", not self.store.settings.get("show_long_overdue"))
        self.render()

    def to_today(self, tasks: list[Task]):
        """Overdue tasks that are for today after all."""
        what = f"“{tasks[0].title}”" if len(tasks) == 1 else f"{len(tasks)} overdue tasks"
        ids = [t.id for t in tasks]
        self.do(f"move {what} to today", lambda: self.store.move_to_today(ids), f"Moved {what} to today")

    def delete_task(self, t: Task):
        tid = t.id
        step = not t.done and any(g.id == t.goal_id for g in self.store.goals)
        self.do(f"delete “{t.title}”", lambda: self.store.delete_task(tid),
                f"“{t.title}” is off Today until tomorrow" if step else f"Deleted “{t.title}”")

    def cycle_priority(self, t: Task):
        tid, new = t.id, t.priority % 3 + 1
        self.do(f"priority of “{t.title}”", lambda: self.store.update_task(tid, priority=new),
                f"“{t.title}” is now {PRIORITIES[new]} priority")

    def toggle_routine(self, r: Routine):
        if not r.active and r.passed():
            self.flash("Its date has passed: pick a new one to turn it back on")
            Editor(self, "routine", r)
            return
        resume, rid = not r.active, r.id
        self.do(f"{'resume' if resume else 'pause'} “{r.title}”",
                lambda: self.store.update_routine(rid, active=resume),
                f"{r.title}: {'resumed' if resume else 'paused'}")

    def ask_delete_routine(self, r: Routine):
        rid = r.id
        Confirm(self, "Delete routine?", f"“{r.title}” and its unfinished task on today's board go. "
                                         "You can undo this.", "Delete",
                lambda: self.do(f"delete routine “{r.title}”", lambda: self.store.delete_routine(rid),
                                f"Deleted routine “{r.title}”"))

    def done_back(self, t: Task):
        """Backspace: the task was finished on an earlier day."""
        if self.store.first_done_day(t) >= date.today():
            self.flash("That's today's: for an earlier day's, open History and click it" if t.routine_id else
                       "You added this today, so there's no earlier day")
        else:
            DoneBack(self, t)

    def finish_on(self, t: Task, day: date):
        tid, when = t.id, day_name(day)
        self.do(f"“{t.title}” done on {when}", lambda: self.store.mark_done_on(tid, day), f"“{t.title}” done on {when}")

    def ask_mark_done(self, e: DayEntry, day: date):
        when = day_name(day)
        if self.store.entry_task(e, day) is None:
            self.flash(f"“{e.title}” was deleted since")
            return
        Confirm(self, "Mark as done?", f"“{e.title}” was done on {when}.", "Mark done",
                lambda: self.do(f"“{e.title}” done on {when}", lambda: self.store.mark_entry_done(e, day),
                                f"“{e.title}” done on {when}"))

    def reopen(self, e: DayEntry, day: date):
        """A click (or Space) in History, on a line listed under `day`."""
        t = next((t for t in self.store.tasks if t.id == e.task_id), None)
        if e.outcome != "done":
            self.ask_mark_done(e, day)
        elif t is None:
            self.flash("That task is no longer on the board (finished tasks are cleared after 30 days)")
        elif not t.done:
            self.flash(f"“{t.title}” is already open on Today")
        elif t.routine_id and t.date < date.today().isoformat():
            self.flash("That routine's task for today is already on the board")
        else:
            tid = t.id
            Confirm(self, "Reopen task?", f"“{t.title}” goes back on Today, unticked.", "Reopen",
                    lambda: self.do(f"reopen “{t.title}”", lambda: self.store.toggle(tid),
                                    f"Reopened “{t.title}”: it's back on Today"))

    def save_item(self, kind, item, data):
        if kind == "task":
            today = date.today().isoformat()
            when = upcoming_heading(data["date"])[0].split(" · ")[-1] if data["date"] > today else ""
            if item:
                iid = item.id
                msg = f"Moved to {when}" if when and self.view != "upcoming" else \
                    ("It's on Today now" if not when and self.view == "upcoming" else "Task updated")
                self.do(f"edit “{data['title']}”", lambda: self.store.update_task(iid, **data), msg)
            else:
                self.do(f"add “{data['title']}”", lambda: self.store.add_task(**data),
                        f"Added “{data['title']}”" + (f" for {when}" if when else ""))
        else:
            if item:
                iid = item.id
                self.do(f"edit routine “{data['title']}”", lambda: self.store.update_routine(iid, **data),
                        "Routine updated")
            else:
                self.do(f"add routine “{data['title']}”", lambda: self.store.add_routine(**data),
                        f"Routine saved: {data['title']}")

    def undo_redo(self, redo: bool):
        self.check_day()
        res = self.undo.redo() if redo else self.undo.undo()
        if res is None:
            self.flash("Nothing to redo" if redo else "Nothing to undo")
            return
        change, ok = res
        if not ok:
            self.flash(f"Can't {'redo' if redo else 'undo'} {change.label}: it was changed elsewhere")
            self.render()
            return
        self.flash(f"{'Redid' if redo else 'Undid'} {change.label}")
        if self.view == "goals" and any(kind == "goals" or (a or b).get("goal_id") for kind, _, a, b in change.items):
            back = [id_ for kind, id_, a, b in change.items if kind == "goals" and (a if redo else b) is None]
            self.show_goal(back[0]) if back else self.render()  # (one that wasn't there before: show it)
            return
        if self.view == "insights":  # what was undone shows in its list there
            self.render()
            return
        ids = {id_ for _, id_, *_ in change.items}
        if any(kind == "routines" for kind, *_ in change.items):
            view = "routines"
        elif any(t.id in ids for t in self.store.upcoming_tasks()):
            view = "upcoming"
        else:
            view = "today"
        if view != self.view:
            self.set_view(view)
        else:
            self.render()
        for n, i in enumerate(self.selectable()):
            if getattr(self.rows[i].item, "id", None) in ids:
                self.sel[self.view] = n
                self.render()
                self.ensure_visible()
                break

    def add(self):
        if self.view == "routines":
            Editor(self, "routine")
        elif self.view == "goals":
            self.add_goal()
        else:
            Editor(self, "task", prefill_date="tomorrow" if self.view == "upcoming" else "")

    def edit(self, item):
        Editor(self, "routine" if isinstance(item, Routine) else "task", item)

    # ── views ──
    def set_view(self, v):
        if v == self.view:
            self.tabs.set(v)
            return
        # where Esc (or the same key again) goes back to: History returns to whichever tab it was opened from
        tabs = [k for k, _ in TABS]
        if v not in tabs and self.view in tabs:
            self.back = self.view
        opening = v == "insights" and self.view in tabs  # (not coming back from History or Upcoming)
        self.view = v
        self.tabs.set(v)
        self.scroll = self.target = 0
        self.hover = None
        if opening:  # on the first stuck task or weak routine if there is one, or else on today
            self.ins_cursor = self.ins_right = None
            self.kb = False
        self.render()
        if opening and self.insights_data().needs_look:
            self.list_first()

    def toggle_view(self, v):
        self.set_view(self.back if self.view == v else v)

    def selectable(self) -> list[int]:
        return [i for i, r in enumerate(self.rows) if r.selectable]

    def current(self) -> Row | None:
        sel = self.selectable()
        if not sel:
            return None
        n = self.sel[self.view] = max(0, min(self.sel[self.view], len(sel) - 1))
        return self.rows[sel[n]]

    def move(self, d, absolute=None):
        sel = self.selectable()
        if not sel:
            return
        old = self.sel[self.view]
        n = absolute if absolute is not None else old + d
        if not self.kb:  # first key press: show where the selection is
            n = old if absolute is None else n
        elif absolute is None and abs(d) == 1:  # ↑ on the first row goes to the last, ↓ on the last to the first
            n %= len(sel)
        self.kb = True
        self.sel[self.view] = max(0, min(n, len(sel) - 1))
        self.render_list()
        self.ensure_visible()

    def ensure_visible(self):
        row = self.current()
        if not row:
            return
        vh = self.cv.winfo_height()
        top, bottom = self.target, self.target + vh
        pad = px(12)
        if row.y0 - pad < top:
            self.scroll_to(row.y0 - pad - (px(40) if row is self.rows[self.selectable()[0]] else 0))
        elif row.y1 + pad > bottom:
            self.scroll_to(row.y1 + pad - vh)

    # ── rows ──
    def build_rows(self) -> list[Row]:
        today = date.today()
        p, rows = self.p, []
        if self.view == "today":
            open_, late, done = self.store.board(today)
            if not (open_ or late or done):
                rows.append(Row("empty", text="Nothing on today",
                                sub="Add a task, or set up a routine\nthat lands here by itself.", right="+  New task"))
                return rows
            sort = self.store.settings.get("sort", "priority")
            rows.append(Row("head", text=f"To do  ·  {len(open_)}", right=f"Sort: {sort.title()}  ⇅",
                            action=self.toggle_sort))
            if not open_ and done:
                rows.append(Row("note", text="All done for today. Locked in. ✓", color=p.ok))
            rows += [Row("task", t) for t in open_]
            if late:
                rows.append(Row("overdue", late))
                rows += [Row("task", t) for t in late.tasks] if late.shown else []
            if done:
                shown = self.store.settings.get("show_done", False)
                rows.append(Row("head", text=f"Done  ·  {len(done)}", right="Hide  ▴" if shown else "Show  ▾",
                                action=self.toggle_done, sub="fold"))
                if shown:
                    rows += [Row("task", t) for t in done]
        elif self.view == "upcoming":
            days = self.store.upcoming(today)
            if not days:
                rows.append(Row("empty", text="Nothing scheduled",
                                sub="Give a task a later date (e.g. tomorrow)\nand it waits here until its day.",
                                right="+  Plan a task"))
                return rows
            n = sum(len(ts) for _, ts in days)
            rows.append(Row("note", text=f"{n} task{'s' * (n != 1)} scheduled · each joins Today on its day"))
            for iso, ts in days:
                name, how = upcoming_heading(iso, today)
                rows.append(Row("head", text=name, right=how))
                rows += [Row("later", t) for t in ts]
        elif self.view == "history":
            days = self.store.history(today)
            streak = self.store.streak(today)
            known = [r for r in days if r.total and not r.today]
            pct = f"{round(100 * sum(r.done for r in known) / sum(r.total for r in known))}%" if known else "–"
            rows.append(Row("stats", item=[(str(sum(r.done for r in days)), "done in 30 days"),
                                           (pct, "of planned"), (str(streak), "day streak" if streak == 1 else "day streak")]))
            any_entries = False
            for rec in days:
                if not rec.entries and not rec.today:
                    continue
                rows.append(Row("head", text=day_label(rec.day, today), right=day_count(rec)))
                if not rec.entries:
                    rows.append(Row("note", text="Nothing finished yet today"))
                rows += [Row("entry", e, day=rec.day) for e in rec.entries]
                any_entries = any_entries or bool(rec.entries)
            if not any_entries:
                rows.append(Row("note", text="Finished tasks show up here, by day."))
        elif self.view == "goals":
            return self.goal_rows(self.store.goal_view(today))
        elif self.view == "insights":
            ins = self.insights_data(today)
            fs = ins.filters()
            if self.ins_key not in dict(fs):
                self.ins_key = "all"  # its routine was deleted
            f = ins.figures(self.ins_key)
            rows.append(Row("filters", item=fs))
            rows.append(Row("heat", item=ins))
            rows.append(Row("stats", item=[(f"{f.rate}%" if f.rate is not None else "–", "done · last 30 days"),
                                           (f"{f.week_done}/{f.week_due}", "this week"),
                                           (str(f.streak), "day streak")]))
            facts = [(title or label, text, p.high if late else None)
                     for label, title, text, late in ins.goal_facts(self.ins_key)]
            facts += [("Longest streak", f"{f.longest} day{'s' * (f.longest != 1)}")]
            if trend_text(f):
                facts.append(("Last 30 days", trend_text(f).capitalize()))
            if f.best:
                facts += [("Best day", f"{f.best[0]}  ·  {f.best[1]}%"),
                          ("Toughest day", f"{f.toughest[0]}  ·  {f.toughest[1]}%")]
            if f.usual:
                facts.append(("Usual day", f"{f.usual} done"))
            if f.half_by:
                facts.append(("Half your tasks done by", f.half_by))
            facts.append(("Past year", f"{f.total} done" + (f" on {f.active_days} day{'s' * (f.active_days != 1)}"
                                                              if f.total else "")))
            rows.append(Row("facts", item=facts))
            rows.append(Row("head", text="Needs a look", right=ins.look_text() or "nothing right now"))
            rows += [Row("stuck", st) for st in ins.stuck]
            if ins.health:
                rows.append(Row("head", text="Routines", right=f"last {HEALTH_DAYS} due days, weakest first"))
                rows += [Row("health", h) for h in ins.health]
        else:
            rs = self.store.sorted_routines()  # pausing one doesn't move it
            if not rs:
                rows.append(Row("empty", text="No routines yet",
                                sub="A routine puts a task on Today on the days you pick,\n"
                                    "e.g. “One LeetCode problem” daily at 7:00.", right="+  New routine"))
                return rows
            on = sum(r.active for r in rs)
            rows.append(Row("head", text=f"Active  ·  {on}", right=f"Sort: {self.store.routine_sort.title()}  ⇅",
                            action=self.toggle_sort))
            rows.append(Row("note", text="Each adds a task to Today on its days"))
            rows += [Row("routine", r) for r in rs]
        return rows

    # ── Goals (the rules are in shared/lockin_goals.py) ──
    def goal_rows(self, v: GoalView) -> list[Row]:
        if self.goal_in not in v.by_id:
            self.goal_in = None  # it was deleted
        if self.goal_in is None:
            if not v.goals:
                return [Row("empty", text="No goals yet", sub="Break something big into steps.\nOne at a time lands on Today.",
                            right="+  New goal")]
            rows = []
            for title, some in (("In progress", [g for g in v.goals if not v.is_done(g)]),
                                ("Finished", [g for g in v.goals if v.is_done(g)])):
                if some:
                    rows += [Row("head", text=f"{title}  ·  {len(some)}")] + [Row("goal", g, view=v) for g in some]
            return rows
        rows, hidden = [Row("goalhead", v.by_id[self.goal_in], view=v)], set()
        steps = v.under(self.goal_in)[1:]
        if not steps:
            rows.append(Row("empty", text="No steps yet", sub="The first one goes on Today.", right="+  New step"))
        for s in steps:
            if s.parent_id in hidden or s.parent_id in self.goal_folded:
                hidden.add(s.id)
            else:
                rows.append(Row("step", s, view=v))
        return rows

    def pick(self, gid: str) -> None:
        """Select a goal or step that's shown."""
        self.render()
        for n, i in enumerate(self.selectable()):
            if self.rows[i].item.id == gid:
                self.sel["goals"] = n
                self.render_list()
                self.ensure_visible()

    def show_goal(self, gid: str) -> None:
        """Open the goal a step is in, on that step (or the list, on a goal)."""
        path = self.store.goal_view().path(gid)
        if path:
            self.goal_in = path[0].id if len(path) > 1 else None
            self.goal_folded -= {g.id for g in path[:-1]}
        self.pick(gid)

    def open_goal(self, g: Goal) -> None:
        """Into a goal, on the step whose turn it is."""
        v = self.store.goal_view()
        self.goal_in, self.sel["goals"] = g.id, 0
        self.scroll = self.target = 0
        s = v.current(g) if g.id in v.by_id else None
        self.show_goal(s.id) if s else self.render()

    def close_goal(self) -> None:
        gid, self.goal_in = self.goal_in, None
        self.scroll = self.target = 0
        self.pick(gid)

    def goal_do(self, label, action, msg=None) -> None:
        """A change that can be refused (a deadline in the way, say): then it says why."""
        try:
            self.do(label, action, msg)
        except ValueError as e:
            self.flash(str(e))
            self.render()

    def add_goal(self, cur: Goal | None = None, under=False) -> None:
        """A goal in the list. Inside one, a step: after `cur` (the one picked with the keyboard, if any), or under it."""
        store, made = self.store, []
        if self.goal_in is None:
            def save(kw):
                self.do(f"add goal “{kw['title'].strip()}”", lambda: made.append(store.add_goal(**kw)))
                return lambda: (self.open_goal(made[0]), self.flash(f"Added “{made[0].title}”: now its first step", True))
            GoalEditor(self, "goal", save)
            return
        v = store.goal_view()
        if cur is None and self.kb and self.current():
            cur = self.current().item
        if under and cannot_break(v, cur):
            self.flash(cannot_break(v, cur))
            return
        parent = v.by_id[cur.id if under else cur.parent_id if cur else self.goal_in]
        after = None if under or cur is None else cur.id

        def save(kw):
            self.do(f"add “{kw['title'].strip()}”", lambda: made.append(store.add_step(parent.id, after=after, **kw)))
            now = store.goal_view()
            here = now.task(now.by_id[made[0].id]) is not None
            return lambda: (self.show_goal(made[0].id),
                            self.flash(f"Added “{made[0].title}”" + (": it's on Today" if here else ""), True))
        GoalEditor(self, "step", save, under=parent.title)

    def edit_goal(self, g: Goal) -> None:
        step = bool(g.parent_id)

        def save(kw):
            self.do(f"edit “{g.title}”", lambda: self.store.update_goal(g.id, **kw),
                    f"{'Step' if step else 'Goal'} updated")
        GoalEditor(self, "step" if step else "goal", save, g, heading=step and bool(self.store.goal_view().children(g.id)),
                   on_delete=lambda: self.delete_goal(g))

    def delete_goal(self, g: Goal) -> None:
        v = self.store.goal_view()
        if g.id not in v.by_id:
            return
        n = len(v.steps(g.id)) if v.children(g.id) else 0
        go = lambda: self.goal_do(f"delete “{g.title}”", lambda: self.store.delete_goal(g.id), f"Deleted “{g.title}”")
        if g.parent_id and not n:
            go()  # one step: undo is enough, as for a task
        else:
            Confirm(self, "Delete step?" if g.parent_id else "Delete goal?",
                    f"“{g.title}”" + (f" and its {n} step{'s' * (n != 1)}" if n else "") + " will go. You can undo this.",
                    "Delete", go, danger=True)

    def move_goal(self, g: Goal, by: int) -> None:
        self.goal_do(f"move “{g.title}”", lambda: self.store.move_goal(g.id, by))
        self.pick(g.id)

    def fold(self, s: Goal) -> None:
        self.goal_folded ^= {s.id}
        self.pick(s.id)

    def tick_step(self, s: Goal) -> None:
        v = self.store.goal_view()
        if v.children(s.id):
            self.fold(s)
        elif cannot_tick(v, s, self.store.tasks):
            self.flash(cannot_tick(v, s, self.store.tasks))
        else:
            self.toggle(last_tick(self.store.tasks, s) if v.is_done(s) else v.task(s))

    def goal_key(self, ks, ch, shift) -> bool:
        """Keys on the Goals tab. True if it was one."""
        cur = self.current()
        g = cur.item if cur else None
        inside, enter = self.goal_in is not None, ks in ("Return", "KP_Enter")
        if ks == "Escape" and inside:
            self.close_goal()
        elif g is None:
            return False
        elif shift and ks in ("Up", "Down") or ch in ("K", "J"):
            self.kb = True
            self.move_goal(g, -1 if ks == "Up" or ch == "K" else 1)
        elif ch == "e" or enter and inside:
            self.edit_goal(g)
        elif ch == "d" or ks == "Delete":
            self.delete_goal(g)
        elif not inside:
            if not (enter or ks in ("space", "Right") or ch in (" ", "x")):
                return False
            self.kb = True
            self.open_goal(g)
        elif ch == "b":
            self.add_goal(g, under=True)
        elif ch in (" ", "x") or ks == "space":
            self.kb = True
            self.tick_step(g)
        elif ks in ("Left", "Right"):
            self.kb = True
            if cur.view.children(g.id) and (g.id in self.goal_folded) == (ks == "Right"):
                self.fold(g)
            elif ks == "Left" and g.parent_id != self.goal_in:
                self.pick(g.parent_id)
        else:
            return False
        return True

    def goal_menu(self, row) -> list:
        g, v, high = row.item, row.view, self.p.high
        order = v.goals if g.parent_id is None else v.children(g.parent_id)
        i = order.index(g)
        moves = [("Move up", lambda: self.move_goal(g, -1), None) if i > 0 else None,
                 ("Move down", lambda: self.move_goal(g, 1), None) if i < len(order) - 1 else None]
        if g.parent_id is None:
            return [("Open", lambda: self.open_goal(g), None), ("Edit…", lambda: self.edit_goal(g), None), *moves,
                    ("Delete…", lambda: self.delete_goal(g), high)]
        can = not v.children(g.id) and not cannot_tick(v, g, self.store.tasks)
        return [("Mark not done" if v.is_done(g) else "Mark done", lambda: self.tick_step(g), None) if can else None,
                ("Add a step after…", lambda: self.add_goal(g), None),
                ("Break down…" if not v.children(g.id) else "Add a step inside…", lambda: self.add_goal(g, under=True), None)
                if not cannot_break(v, g) else None,
                ("Edit…", lambda: self.edit_goal(g), None), *moves,
                ("Delete…" if v.children(g.id) else "Delete", lambda: self.delete_goal(g), high)]

    # ── Insights ──
    def insights_data(self, today: date | None = None) -> Insights:
        """Read once per change, not on every hover."""
        today = today or date.today()
        stamp = change_stamp(self.store, today)
        if not self._ins or self._ins[0] != stamp:
            self._ins = (stamp, Insights(self.store, today))
        return self._ins[1]

    def ins_day(self) -> date:
        ins = self.insights_data()
        self.ins_cursor = max(ins.start, min(self.ins_cursor or ins.today, ins.today))
        return self.ins_cursor

    def ins_move(self, days=0, to=None):
        """Move the picked day (the keyboard), and show it."""
        self.ins_cursor = to if to is not None else self.ins_day() + timedelta(days=days)
        self.ins_day()
        self.ins_hover = None
        self.render_list()

    def ins_filter(self, key=None, step=0):
        keys = [k for k, _ in self.insights_data().filters()]
        self.ins_key = key if key is not None else keys[(keys.index(self.ins_key) + step) % len(keys)]
        self.render_list()

    def ins_menu(self, row):
        """The routine or goal to show on its own."""
        fs = [(k, ("⟳  " if k.startswith("routine") else "◎  ") + label) for k, label in row.item if ":" in k]
        x0, y0, x1, y1 = row.hit["chips"]["menu"]
        y = y1 - self.cv.canvasy(0) + self.cv.winfo_y() + px(4)
        items = [(("✓  " if k == self.ins_key else "     ") + clip(label, ui.f.body, int(self.W * .7)), lambda k=k: self.ins_filter(k), None) for k, label in fs]
        self.popover = Popover(self, x0 + self.cv.winfo_x(), y, items)

    def list_first(self, n=0):
        """An item of the list picked (the first, unless told): when Insights opens, and off the top or bottom of the days."""
        self.kb, self.sel["insights"] = True, n
        self.render_list()
        self.ensure_visible()

    def tomorrow(self, t: Task):
        day = (date.today() + timedelta(days=1)).isoformat()
        tid = t.id
        self.do(f"move “{t.title}” to tomorrow", lambda: self.store.update_task(tid, date=day),
                f"“{t.title}” is on tomorrow")

    def keep(self, t: Task):
        """Still on it: off "Needs a look" for a week."""
        tid, back = t.id, []
        self.do(f"keep “{t.title}”", lambda: back.append(keep_for_now(self.store, tid)))
        self.flash(f"Kept “{t.title}”: off this list until {day_name(back[0])}", undo=True)

    def heat_colours(self) -> tuple:
        """Nothing due, none done, then the four greens: dimmed with everything else behind a sheet."""
        p = self.p
        greens = HEAT[self.theme.dark]
        if self.modal:
            greens = tuple(mix(g, "#000000", 0.6 if self.theme.dark else 0.42) for g in greens)
        return (mix(p.surf, p.text, .06), mix(p.surf, p.text, .15)) + greens

    def toggle_done(self):
        self.set_setting("show_done", not self.store.settings.get("show_done", False))
        self.render()

    def toggle_sort(self):
        if self.view == "today":  # Today and Routines each have their own sort
            now, put = self.store.settings.get("sort", "priority"), self.store.set_sort
        elif self.view == "routines":
            now, put = self.store.routine_sort, self.store.set_routine_sort
        else:  # Upcoming and History go by day
            return
        new = "time" if now == "priority" else "priority"
        put(new)
        self.flash(f"Sorted by {new}")
        self.render()

    # ── rendering ──
    def render_soon(self):
        if self._render_job:
            self.root.after_cancel(self._render_job)
        self._render_job = self.root.after(15, self._render_now)

    def _render_now(self):
        self._render_job = None
        self.render()

    def render(self):
        today = date.today()
        try:  # read once per refresh, not on every hover redraw
            self._streak = self.store.streak(today)
        except Exception:  # noqa: BLE001 - the header still draws without it
            self._streak = 0
        self.names = self.store.goal_names()
        self._upcoming_n = len(self.store.upcoming_tasks(today))
        self.render_head()
        # (the tab strip blends its rounded corners into this colour: keep it in step with the theme and
        # with the dimming behind a sheet, or the corners show the old colour)
        for w in (self.tabwrap, self.tabs):
            w.configure(bg=self.p.bg)
        self.tabs.set(self.view)
        self.render_list()
        self.render_foot()
        if self.widget and self.widget.visible():
            self.widget.render()

    HEAD_BUTTONS = (("settings", "\uE713", "⚙"), ("widget", "\uE8A7", "▣"), ("history", "\uE81C", "⟲"),
                    ("upcoming", "\uE787", "▦"))  # right to left

    def render_head(self):
        """Day and date on top (beside the buttons), then how many tasks are left and the streak, then progress."""
        cv, p, f = self.head, self.p, ui.f
        cv.delete("all")
        cv.configure(bg=p.bg)
        W = max(cv.winfo_width(), px(300))
        mx = self.mx
        y = px(14)
        size = px(36)
        # icon buttons; History and Upcoming are lit while open, Upcoming has a count badge
        self._head_btns = {}
        x = W - mx - size + px(6)
        for key, glyph, alt in self.HEAD_BUTTONS:
            hot = self.head_hover == key
            on = key == self.view
            fill = mix(p.surf2, p.accent, .25) if on else p.surf2 if hot else p.bg
            if hot or on:
                rrect(cv, x, y, x + size, y + size, px(10), fill, p.bg)
            cv.create_text(x + size / 2, y + size / 2, text=glyph if f.icon else alt, font=f.icon or f.h,
                           fill=p.accent_hi if on else p.text if hot else p.muted)
            n = getattr(self, "_upcoming_n", 0)
            if key == "upcoming" and n:
                label = str(n) if n < 100 else "99+"
                bh = px(16)
                bw = max(bh, f.tiny.measure(label) + px(9))
                bx0, by0 = x + size + px(1) - bw, y - px(3)
                # one image: the badge over the button's corner (when lit) over the header, so the edges blend
                r_btn, r_b = px(10), bh / 2
                ox, oy = x - bx0, y - by0  # the button in the badge's coordinates

                def btn(px_, py_):
                    qx = max(ox + r_btn - px_, px_ - (ox + size - r_btn), 0)
                    qy = max(oy + r_btn - py_, py_ - (oy + size - r_btn), 0)
                    return math.hypot(qx, qy) - r_btn

                def badge(px_, py_):
                    cx = min(max(px_, r_b), bw - r_b)
                    return math.hypot(px_ - cx, py_ - r_b) - r_b
                badge_fill = p.line if p.dark else mix(p.line, p.bg, .2)  # quiet: a count, not an alert
                layers = ([(fill, btn)] if hot or on else []) + [(badge_fill, badge)]
                img = ui.art.raster(("badge", bw, bh, fill if hot or on else None, badge_fill, p.bg, ox, oy, size),
                                    bw, bh, p.bg, layers)
                cv.create_image(bx0, by0, image=img, anchor="nw")
                cv.create_text(bx0 + bw / 2, by0 + bh / 2 - vc(f.tiny), text=label, font=f.tiny, fill=p.muted)
            self._head_btns[key] = (x, y, x + size, y + size)
            x -= size + px(4)
        left_edge = x + size  # the leftmost button
        today = date.today()
        date_text = clip(f"{today:%A}, {today.day} {today:%B}", f.bold, left_edge - mx - px(8))
        cv.create_text(mx, y + size / 2 - vc(f.bold), text=date_text, font=f.bold, fill=p.muted, anchor="w")

        # tasks left, big; the streak as a pill on the right of the same line
        done, planned = self.store.progress(today)
        left = planned - done
        if not planned:
            big, big_col, small = "Nothing planned", p.text, "Add a task to get going"
        elif left == 0:
            big, big_col, small = "All done", p.ok, f"{done} done · locked in"
        else:
            big, big_col, small = f"{left} to go", p.text, f"{done} done" if done else "Let's get going"
        ty = y + size + px(4)
        cv.create_text(mx - px(1), ty, text=big, font=f.title, fill=big_col, anchor="nw")
        base = ty + f.title.metrics("ascent")  # baseline of the big line
        streak = getattr(self, "_streak", 0)
        pill_text = f"{streak}-day streak" if streak else "No streak yet"
        ph = px(28)
        pw = f.small_b.measure(pill_text) + px(30) + (px(12) if streak else 0)
        px1 = W - mx
        pcy = ty + f.title.metrics("linespace") / 2
        pfill = mix(p.bg, p.accent, .16) if streak else p.surf2
        rrect(cv, px1 - pw, pcy - ph / 2, px1, pcy + ph / 2, ph // 2, pfill, p.bg)
        tx = px1 - pw + px(15)
        if streak:
            cv.create_image(tx + px(3), pcy, image=ui.art.disc(px(7), p.accent_hi, pfill))
            tx += px(12)
        cv.create_text(tx, pcy - vc(f.small_b), text=pill_text, font=f.small_b, fill=p.accent_hi if streak else p.muted, anchor="w")
        sx = mx + f.title.measure(big) + px(10)
        if sx + f.small.measure(small) < px1 - pw - px(10):
            cv.create_text(sx, base + f.small.metrics("descent"), text=small, font=f.small, fill=p.muted, anchor="sw")

        by = ty + f.title.metrics("linespace") + px(10)
        bh = px(6)
        rrect(cv, mx, by, W - mx, by + bh, bh // 2, p.surf2, p.bg)
        if done:
            fw = max(bh, (W - 2 * mx) * done / planned)
            rrect(cv, mx, by, mx + fw, by + bh, bh // 2, p.ok if left == 0 else p.accent, p.bg)
        h = by + bh + px(16)
        if int(cv["height"]) != h:
            cv.configure(height=h)

    def on_head_motion(self, e):
        key = next((k for k, (x0, y0, x1, y1) in getattr(self, "_head_btns", {}).items()
                    if x0 <= e.x < x1 and y0 <= e.y < y1), None)
        self._set_head_hover(key)

    def _set_head_hover(self, key):
        if self.modal:
            key = None
        if key != self.head_hover:
            self.head_hover = key
            self.head.configure(cursor="hand2" if key else "")
            self.render_head()
            self.render_foot()

    def on_head_click(self, e):
        if self._outside_click(e):
            return
        self.on_head_motion(e)
        if self.head_hover == "settings":
            Settings(self)
        elif self.head_hover == "widget":
            self.show_widget()
        elif self.head_hover in ("history", "upcoming"):
            self.toggle_view(self.head_hover)

    def render_foot(self):
        cv, p, f = self.foot, self.p, ui.f
        cv.delete("all")
        cv.configure(bg=p.bg)
        W, H = max(cv.winfo_width(), px(300)), int(cv["height"])
        mx = self.mx
        label = {"routines": "+  New routine", "goals": "+  New step" if self.goal_in else "+  New goal"}.get(
            self.view, "+  New task")
        bw, bh = f.bold.measure(label) + px(36), px(40)
        x1, y0 = W - mx, (H - bh) // 2 - px(2)
        hot = self.foot_hover == "add" and not self.modal
        rrect(cv, x1 - bw, y0, x1, y0 + bh, px(12), p.accent_hi if hot else p.accent, p.bg)
        cv.create_text(x1 - bw / 2, y0 + bh / 2 - vc(f.bold), text=label, font=f.bold, fill=p.on_accent)
        self._foot_btns = {"add": (x1 - bw, y0, x1, y0 + bh)}
        room = x1 - bw - px(16) - mx
        cy = y0 + bh / 2
        tips = {"settings": "Settings  (Ctrl+,)", "widget": "Switch to the desktop widget  (W)",
                "history": "Back  (H or Esc)" if self.view == "history" else "History · the last 30 days  (H)",
                "upcoming": "Back  (U or Esc)" if self.view == "upcoming" else "Upcoming · tasks for later days  (U)"}
        if self.head_hover in tips:
            cv.create_text(mx, cy - vc(f.small), text=tips[self.head_hover], font=f.small, fill=p.muted, anchor="w")
        elif self.msg:
            undo_w = f.small_b.measure("Undo") + px(20) if self.msg_undo else 0
            text = clip(self.msg, f.small, room - undo_w)
            cv.create_text(mx, cy - vc(f.small), text=text, font=f.small, fill=p.text, anchor="w")
            if self.msg_undo:
                ux = mx + f.small.measure(text) + px(14)
                uw = f.small_b.measure("Undo") + px(16)
                if self.foot_hover == "undo":
                    rrect(cv, ux - px(8), cy - px(13), ux - px(8) + uw, cy + px(13), px(8), p.surf2, p.bg)
                cv.create_text(ux, cy - vc(f.small_b), text="Undo", font=f.small_b, fill=p.accent, anchor="w")
                self._foot_btns["undo"] = (ux - px(8), cy - px(13), ux - px(8) + uw, cy + px(13))
        else:
            hint = "?  Shortcuts"
            fg = p.text if self.foot_hover == "help" else p.faint
            cv.create_text(mx, cy - vc(f.small), text=hint, font=f.small, fill=fg, anchor="w")
            self._foot_btns["help"] = (mx - px(4), cy - px(12), mx + f.small.measure(hint) + px(4), cy + px(12))

    def on_foot_motion(self, e):
        key = next((k for k, (x0, y0, x1, y1) in getattr(self, "_foot_btns", {}).items()
                    if x0 <= e.x < x1 and y0 <= e.y < y1), None)
        self._set_foot_hover(key)

    def _set_foot_hover(self, key):
        if self.modal:
            key = None
        if key != self.foot_hover:
            self.foot_hover = key
            self.foot.configure(cursor="hand2" if key else "")
            self.render_foot()

    def on_foot_click(self, e):
        if self._outside_click(e):
            return
        self.on_foot_motion(e)
        if self.foot_hover == "add":
            self.add()
        elif self.foot_hover == "undo":
            self.undo_redo(False)
        elif self.foot_hover == "help":
            Shortcuts(self)

    def render_list(self):
        cv, p = self.cv, self.p
        cv.delete("all")
        cv.configure(bg=p.bg)
        self.W = max(cv.winfo_width(), px(300))
        self.rows = self.build_rows()
        self.current()  # clamp the selection
        y = px(2)
        for i, row in enumerate(self.rows):
            row.y0 = y
            row.y1 = y + self.draw_row(i)
            y = row.y1 + (px(8) if row.selectable or row.kind in ("stats", "empty", "heat", "facts", "goalhead") else 0)
        self.content_h = y + px(12)
        vh = max(1, cv.winfo_height())
        cv.configure(scrollregion=(0, 0, self.W, max(self.content_h, vh)))
        top = self.max_scroll()
        self.target = max(0.0, min(self.target, top))
        self.scroll = max(0.0, min(self.scroll, top))
        self.apply_scroll()
        if self.hover and self.hover[0] >= len(self.rows):
            self.hover = None

    def row_state(self, i):
        if self.modal:
            return ""
        sel = self.selectable()
        if self.kb and sel and sel[max(0, min(self.sel[self.view], len(sel) - 1))] == i:
            return "sel"
        if self.hover and self.hover[0] == i:
            return "hover"
        return ""

    def draw_row(self, i) -> int:
        row = self.rows[i]
        tag = f"r{i}"
        self.cv.delete(tag)
        zone = self.hover[1] if self.hover and self.hover[0] == i and not self.modal else None
        return getattr(self, "draw_" + row.kind)(row, row.y0, tag, self.row_state(i), zone)

    def card_fill(self, state):
        p = self.p
        return p.sel if state == "sel" else p.hover if state == "hover" else p.surf

    def card(self, y0, y1, state, tag):
        p = self.p
        rrect(self.cv, self.mx, y0, self.W - self.mx, y1, px(12), self.card_fill(state), p.bg,
              outline=p.accent if state == "sel" else None, bw=max(1, px(1.5)), tags=(tag, tag + "bg"))
        self.cv.tag_lower(tag + "bg")

    def text_block(self, x, y, width, lines, tag):
        """lines: [(text or [(text, colour)...], font, colour)] stacked; returns the block's height."""
        cv, top = self.cv, y
        for content, font, color in lines:
            if not content:  # nothing to say on this line (e.g. no tags): no gap for it either
                continue
            if isinstance(content, list):
                cx = x
                sep = "   ·   "
                for n, (txt, col) in enumerate(content):
                    if n:
                        cv.create_text(cx, y, text=sep, anchor="nw", font=font, fill=self.p.faint, tags=tag)
                        cx += font.measure(sep)
                    cv.create_text(cx, y, text=txt, anchor="nw", font=font, fill=col, tags=tag)
                    cx += font.measure(txt)
                y += font.metrics("linespace")
            else:
                item = cv.create_text(x, y, text=content, anchor="nw", font=font, fill=color, width=width, tags=tag)
                bb = cv.bbox(item)
                y += (bb[3] - bb[1]) if bb else font.metrics("linespace")
            y += px(2)
        return y - top - px(2)

    def task_meta(self, t: Task, later: bool):
        p = self.p
        today = date.today()
        # the ring's colour already shows the priority: only High is named, so it stands out
        meta = [("High", p.faint if t.done else p.high)] if t.priority == 1 else []
        if long_overdue(t, today):  # it's listed under Long overdue, so how long
            n = days_late(t, today)
            meta.append((f"{n} day{'s' * (n != 1)} late", p.high))
        elif t.date < today.isoformat() and not t.done:
            meta.append(("Overdue", p.high))
        if t.routine_id:
            meta.append(("Routine", p.faint if t.done else p.muted))
        if t.goal_id:
            meta.append((f"◎ {self.names.get(t.goal_id, 'Goal')}", p.faint if t.done else p.muted))
        if t.remind and t.time and not t.done:
            meta.append(("Reminder", p.muted))
        return meta

    def draw_task(self, row, y, tag, state, zone):
        return self._task_card(row, y, tag, state, zone, later=False)

    def draw_overdue(self, row, y, tag, state, zone):
        """The line the long overdue tasks fold into: a click opens or closes it, the button moves them all to today."""
        p, f, cv, late = self.p, ui.f, self.cv, row.item
        x0, x1, h = self.mx, self.W - self.mx, px(44)
        fill = self.card_fill(state)
        self.card(y, y + h, state, tag)
        cy = y + h / 2
        cv.create_text(x0 + px(16), cy - vc(f.small_b), text=f"{'▾' if late.shown else '▸'}  Long overdue  ·  {len(late.tasks)}",
                       font=f.small_b, fill=p.high, anchor="w", tags=tag)
        label = "Move all to today" if len(late.tasks) > 1 else "Move to today"
        bx0, bx1 = x1 - px(12) - f.small_b.measure(label) - px(20), x1 - px(12)
        row.hit = (bx0, bx1)
        rrect(cv, bx0, cy - px(13), bx1, cy + px(13), px(8), mix(fill, p.text, .16 if zone == "move" else .07), fill, tags=tag)
        cv.create_text((bx0 + bx1) / 2, cy - vc(f.small_b), text=label, font=f.small_b, fill=p.text, tags=tag)
        return h

    def draw_later(self, row, y, tag, state, zone):
        return self._task_card(row, y, tag, state, zone, later=True)

    def _task_card(self, row, y, tag, state, zone, later):
        t: Task = row.item
        p, f, cv = self.p, ui.f, self.cv
        x0, x1 = self.mx, self.W - self.mx
        fill = self.card_fill(state)
        right = x1 - px(16)
        pill_w = 0
        if t.time:
            pill_w = f.small_b.measure(t.time) + px(18)
            right -= pill_w + px(10)
        tx = x0 + px(54)
        lines = [(t.title, f.strike if t.done else f.body, p.faint if t.done else p.text),
                 (self.task_meta(t, later), f.small, p.muted)]
        th = self.text_block(tx, y, right - tx, lines, tag)
        h = max(px(62), th + px(26))
        cv.move(tag, 0, (h - th) / 2)
        self.card(y, y + h, state, tag)
        cy = y + h / 2
        size = px(24)
        if t.done:
            img = ui.art.tick(size, p.ok, "#ffffff", fill)
        else:
            ring = p.faint if later else p.pri(t.priority)
            prev = mix(ring, fill, .45) if zone == "check" and not later else None
            img = ui.art.ring(size, ring, fill, max(1.5, ui.S * 2), prev)
        cv.create_image(x0 + px(28), cy, image=img, tags=tag)
        if t.time:
            ph = px(24)
            pfill = mix(fill, p.text, .07)
            rrect(cv, x1 - px(16) - pill_w, cy - ph / 2, x1 - px(16), cy + ph / 2, ph // 2, pfill, fill, tags=tag)
            cv.create_text(x1 - px(16) - pill_w / 2, cy - vc(f.small_b), text=t.time, font=f.small_b,
                           fill=p.faint if t.done else p.text, tags=tag)
        return h

    def draw_entry(self, row, y, tag, state, zone):
        e: DayEntry = row.item
        p, f, cv = self.p, ui.f, self.cv
        x0, x1 = self.mx, self.W - self.mx
        fill = self.card_fill(state)
        done = e.outcome == "done"
        right = x1 - px(16)
        tags_right = []
        if e.time:
            tags_right.append((e.time, p.faint))
        if not done:
            tags_right.insert(0, ("missed" if e.outcome == "missed" else "carried over",
                                  p.high if e.outcome == "missed" else p.muted))
        rw = sum(f.small.measure(s) for s, _ in tags_right) + px(14) * len(tags_right)
        tx = x0 + px(50)
        meta = [("High", p.high if done else p.faint)] if e.priority == 1 else []
        if e.routine:
            meta.append(("Routine", p.muted))
        if e.goal_id:
            meta.append((f"◎ {self.names.get(e.goal_id, 'Goal')}", p.muted))
        if e.overdue_days:
            meta.append((f"{e.overdue_days} day{'s' * (e.overdue_days != 1)} late", p.muted))
        th = self.text_block(tx, y, right - rw - tx, [(e.title, f.body, p.text if done else p.muted),
                                                      (meta, f.small, p.muted)], tag)
        h = max(px(56), th + px(22))
        cv.move(tag, 0, (h - th) / 2)
        self.card(y, y + h, state, tag)
        cy = y + h / 2
        size = px(22)
        if done:
            img = ui.art.tick(size, p.ok, "#ffffff", fill)
        else:
            img = ui.art.glyph(size, "cross" if e.outcome == "missed" else "arrow",
                               p.high if e.outcome == "missed" else p.faint, fill, max(1.4, ui.S * 1.6))
        cv.create_image(x0 + px(26), cy, image=img, tags=tag)
        x = right
        for s, col in reversed(tags_right):
            cv.create_text(x, cy - vc(f.small), text=s, font=f.small, fill=col, anchor="e", tags=tag)
            x -= f.small.measure(s) + px(14)
        return h

    def draw_routine(self, row, y, tag, state, zone):
        r: Routine = row.item
        p, f, cv = self.p, ui.f, self.cv
        x0, x1 = self.mx, self.W - self.mx
        fill = self.card_fill(state)
        sw_x = x1 - px(16) - px(42)
        tx = x0 + px(44)
        desc = r.describe() + ("" if r.active else "  ·  Paused")
        th = self.text_block(tx, y, sw_x - px(14) - tx, [(r.title, f.body, p.text if r.active else p.muted),
                                                         (desc, f.small, p.muted)], tag)
        h = max(px(62), th + px(26))
        cv.move(tag, 0, (h - th) / 2)
        self.card(y, y + h, state, tag)
        cy = y + h / 2
        cv.create_image(x0 + px(22), cy, image=ui.art.disc(px(10), p.pri(r.priority) if r.active else p.faint, fill),
                        tags=tag)
        draw_switch(cv, sw_x, cy - px(12), r.active, p, fill, focus=zone == "switch", tags=tag)
        return h

    def draw_head(self, row, y, tag, state, zone):
        p, f, cv = self.p, ui.f, self.cv
        first = self.rows and self.rows[0] is row
        h = px(34) if first else px(44)
        by = y + h - px(10)
        if row.sub == "fold":  # the whole line opens/closes the section
            row.hit = (self.mx, by - px(26), self.W - self.mx, by + px(6))
            fg =p.text if zone == "action" else p.muted
            cv.create_text(self.mx + px(4), by, text=row.text, font=f.small_b, fill=fg, anchor="sw", tags=tag)
            cv.create_text(self.W - self.mx - px(4), by, text=row.right, font=f.small, fill=fg, anchor="se", tags=tag)
            return h
        cv.create_text(self.mx + px(4), by, text=row.text, font=f.small_b, fill=p.muted, anchor="sw", tags=tag)
        if row.right:
            x1 = self.W - self.mx - px(4)
            if row.action:
                tw = f.small_b.measure(row.right)
                hit = (x1 - tw - px(10), by - px(22), x1 + px(6), by + px(4))
                row.hit = hit
                if zone == "action":
                    rrect(cv, *hit, px(8), p.surf2, p.bg, tags=tag)
                cv.create_text(x1 - px(2), by, text=row.right, font=f.small_b,
                               fill=p.text if zone == "action" else p.muted, anchor="se", tags=tag)
            else:
                cv.create_text(x1, by, text=row.right, font=f.small, fill=p.faint, anchor="se", tags=tag)
        return h

    def draw_note(self, row, y, tag, state, zone):
        p, f = self.p, ui.f
        self.cv.create_text(self.mx + px(4), y + px(8), text=row.text, font=f.small_b if row.color else f.small,
                            fill=row.color or p.faint, anchor="nw", width=self.W - 2 * self.mx, tags=tag)
        return px(30)

    def draw_stats(self, row, y, tag, state, zone):
        p, f, cv = self.p, ui.f, self.cv
        n = len(row.item)
        gap = px(8)
        w = (self.W - 2 * self.mx - gap * (n - 1)) / n
        h = px(78)
        for i, (big, small) in enumerate(row.item):
            x0 = self.mx + i * (w + gap)
            rrect(cv, x0, y + px(6), x0 + w, y + h, px(12), p.surf, p.bg, tags=tag)
            cv.create_text(x0 + px(14), y + px(16), text=big, font=f.stat, anchor="nw",
                           fill=p.accent if i == 2 and big != "0" else p.text, tags=tag)
            cv.create_text(x0 + px(14), y + h - px(10), text=small, font=f.small, anchor="sw", fill=p.muted, tags=tag)
        return h

    def draw_filters(self, row, y, tag, state, zone):
        """All · Routines · Tasks · Goals · one routine or goal ▾"""
        p, f, cv = self.p, ui.f, self.cv
        fs = row.item
        chips = [f for f in fs if ":" not in f[0]]
        if len(fs) > len(chips):
            chips.append(("menu", f"{dict(fs)[self.ins_key] if ':' in self.ins_key else 'Just one'}  ▾"))
        x, h, lines = self.mx, px(30), 1
        hits = {}
        for k, label in chips:
            on = k == self.ins_key or (k == "menu" and ":" in self.ins_key)
            text = clip(label, f.small_b, self.W - 2 * self.mx - px(24))
            w = f.small_b.measure(text) + px(24)
            if x > self.mx and x + w > self.W - self.mx:  # no room left on this line
                x, y, lines = self.mx, y + h + px(6), lines + 1
            hot = zone == f"chip:{k}"
            fill = p.accent if on else (mix(p.surf2, p.text, .07) if hot else p.surf2)
            rrect(cv, x, y + px(4), x + w, y + px(4) + h, h // 2, fill, p.bg, tags=tag)
            cv.create_text(x + w / 2, y + px(4) + h / 2 - vc(f.small_b), text=text, font=f.small_b,
                           fill=p.on_accent if on else (p.text if hot else p.muted), tags=tag)
            hits[k] = (x, y + px(4), x + w, y + px(4) + h)
            x += w + px(8)
        row.hit = {"chips": hits}
        return lines * (h + px(6)) + px(2)

    def draw_heat(self, row, y, tag, state, zone):
        """A year of days as squares, a column a week (Monday on top), pale to bright green by how much of
        each day's list got done; the day picked or under the mouse is told about underneath."""
        p, f, cv = self.p, ui.f, self.cv
        ins: Insights = row.item
        days = ins.days(self.ins_key)
        colours = self.heat_colours()
        x0, x1 = self.mx, self.W - self.mx
        pad, lab = px(16), px(34)
        cell, gap = px(12), px(3)
        pitch = cell + gap
        avail = x1 - pad - (x0 + pad + lab)
        shown = max(1, min(WEEKS, (avail + gap) // pitch))
        cursor = self.ins_day()
        first, self.ins_right = visible_weeks(ins.start, ins.today, cursor, self.ins_right, shown)
        last = first + shown - 1
        gx = x1 - pad - (shown * pitch - gap)  # the squares, right-aligned: this week sits at the edge
        top = y + px(14)
        for w, month in month_marks(ins.start, first, last, min_gap=3):
            cv.create_text(gx + (w - first) * pitch, top, text=month, font=f.small, fill=p.muted, anchor="nw", tags=tag)
        gy = top + px(22)
        for wd, label in ((0, "Mon"), (2, "Wed"), (4, "Fri")):
            cv.create_text(x0 + pad, gy + wd * pitch + cell / 2 - vc(f.tiny), text=label, font=f.tiny, fill=p.faint,
                           anchor="w", tags=tag)
        radius = max(2, px(3))
        for w in range(max(0, first), last + 1):
            for wd in range(7):
                d = ins.start + timedelta(weeks=w, days=wd)
                if d > ins.today:
                    break
                lv = days[(d - ins.start).days].level
                fill = colours[0 if lv is None else lv + 1]
                x, cy = gx + (w - first) * pitch, gy + wd * pitch
                ring = None
                if d == cursor:  # on its edge, so the gaps stay the same; grey while the list has the arrow keys
                    ring = p.muted if self.kb and ins.listed else p.accent
                cv.create_image(x, cy, image=ui.art.square(cell, radius, fill, p.surf, ring, 1.5 * ui.S),
                                anchor="nw", tags=tag)
        grid_bottom = gy + 7 * pitch - gap
        arrows = {}
        if first > 0:
            arrows["prev"] = (x0 + px(4), gy + 3 * pitch - px(6), x0 + pad + px(6), gy + 3 * pitch + cell + px(6))
        if self.ins_right is not None:
            arrows["next"] = (x1 - pad + px(1), gy + 3 * pitch - px(6), x1 - px(2), gy + 3 * pitch + cell + px(6))
        for k, (ax0, ay0, ax1, ay1) in arrows.items():
            cv.create_text((ax0 + ax1) / 2, (ay0 + ay1) / 2 - vc(f.h), text="‹" if k == "prev" else "›", font=f.h,
                           fill=p.text if zone == k else p.faint, tags=tag)
        # the line about one day, and the key to the shades
        line_y = grid_bottom + px(18)
        legend_y = line_y + px(30)
        total = sum(x.done for x in days)
        cv.create_text(x0 + pad, legend_y, text=f"{total} done in the past year", font=f.small, fill=p.muted,
                       anchor="w", tags=tag)
        lx = x1 - pad - f.small.measure("More")
        cv.create_text(lx, legend_y, text="More", font=f.small, fill=p.muted, anchor="w", tags=tag)
        lx -= px(6)
        for c in reversed(colours[1:]):
            lx -= cell
            cv.create_image(lx, legend_y - cell / 2, image=ui.art.square(cell, radius, c, p.surf), anchor="nw", tags=tag)
            lx -= gap
        cv.create_text(lx - px(3), legend_y, text="Less", font=f.small, fill=p.muted, anchor="e", tags=tag)
        h = legend_y + px(20) - y
        rrect(cv, x0, y, x1, y + h, px(12), p.surf, p.bg, tags=(tag, tag + "bg"))
        cv.tag_lower(tag + "bg")
        row.hit = {"grid": (gx, gy, pitch, cell, first, shown), "arrows": arrows, "line": (x0 + pad, line_y, x1 - pad)}
        self.draw_day_line(row, tag)
        return h

    def draw_day_line(self, row, tag):
        """'Tue 15 Dec · 4 of 6 done · not done: Gym' for the day under the mouse, or else the one picked."""
        p, f, cv = self.p, ui.f, self.cv
        cv.delete(tag + "line")
        ins: Insights = row.item
        d = self.ins_hover or self.ins_day()
        text = day_text(ins.day(self.ins_key, d), ins.today, ins.since)
        name, _, rest = text.partition(" · ")
        lx, ly, lx1 = row.hit["line"]
        cv.create_text(lx, ly, text=name, font=f.small_b, fill=p.text, anchor="w", tags=(tag, tag + "line"))
        if rest:
            nx = lx + f.small_b.measure(name)
            cv.create_text(nx, ly, text=clip("  ·  " + rest.replace(" · ", "  ·  "), f.small, lx1 - nx), font=f.small,
                           fill=p.muted, anchor="w", tags=(tag, tag + "line"))

    def heat_day_at(self, row, x, y) -> date | None:
        gx, gy, pitch, cell, first, shown = row.hit["grid"]
        if x < gx or y < gy:
            return None
        col, wd = int((x - gx) // pitch), int((y - gy) // pitch)  # (a gap belongs to the square before it)
        if col >= shown or wd > 6:
            return None
        ins: Insights = row.item
        d = ins.start + timedelta(weeks=first + col, days=wd)
        return d if ins.start <= d <= ins.today else None

    def draw_stuck(self, row, y, tag, state, zone):
        """A stuck task: its ring ticks it off; Tomorrow and Keep it on the right; the rest edits it."""
        st = row.item
        t: Task = st.task
        p, f, cv = self.p, ui.f, self.cv
        x0, x1 = self.mx, self.W - self.mx
        fill = self.card_fill(state)
        buttons, bx = {}, x1 - px(12)
        for key, label in (("keep", "Keep it"), ("tomorrow", "Tomorrow")):
            w = f.small_b.measure(label) + px(20)
            buttons[key] = (bx - w, bx)
            bx -= w + px(6)
        tx = x0 + px(54)
        long_wait = st.waiting >= 7
        why = st.text()
        lines = [(t.title, f.body, p.text), ([(why[0].upper() + why[1:], p.high if long_wait else p.muted)], f.small, p.muted)]
        th = self.text_block(tx, y, bx - px(8) - tx, lines, tag)
        h = max(px(62), th + px(26))
        cv.move(tag, 0, (h - th) / 2)
        self.card(y, y + h, state, tag)
        cy = y + h / 2
        ring = p.pri(t.priority)
        prev = mix(ring, fill, .45) if zone == "check" else None
        cv.create_image(x0 + px(28), cy, image=ui.art.ring(px(24), ring, fill, max(1.5, ui.S * 2), prev), tags=tag)
        hits = {}
        for key, (bx0, bx1) in buttons.items():
            label = "Keep it" if key == "keep" else "Tomorrow"
            hot = zone == key
            bh = px(28)
            if hot:
                rrect(cv, bx0, cy - bh / 2, bx1, cy + bh / 2, px(8), mix(fill, p.text, .08), fill, tags=tag)
            cv.create_text((bx0 + bx1) / 2, cy - vc(f.small_b), text=label, font=f.small_b,
                           fill=p.text if hot else p.muted, tags=tag)
            hits[key] = (bx0, bx1)
        row.hit = hits
        return h

    def draw_health(self, row, y, tag, state, zone):
        """How a routine is holding up: its share in large, and what its days suggest if it's weak. Pause on the
        right; the rest edits it."""
        h = row.item
        r: Routine = h.routine
        p, f, cv = self.p, ui.f, self.cv
        x0, x1 = self.mx, self.W - self.mx
        fill = self.card_fill(state)
        bw = f.small_b.measure("Pause") + px(20)
        bx1 = x1 - px(12)
        bx0 = bx1 - bw
        tx = x0 + px(70)
        _, _, days = h.text().partition(" · ")
        lines = [(r.title, f.body, p.text), ([(r.describe().replace(" (reminder)", ""), p.muted)], f.small, p.muted),
                 ([(days, p.muted)], f.small, p.muted)]
        if h.hint:
            lines.append((h.hint, f.small, p.med))
        th = self.text_block(tx, y, bx0 - px(8) - tx, lines, tag)
        ch = max(px(62), th + px(26))
        cv.move(tag, 0, (ch - th) / 2)
        self.card(y, y + ch, state, tag)
        cy = y + ch / 2
        big = "New" if h.rate is None else f"{h.rate}%"
        cv.create_text(x0 + px(38), cy - vc(f.bold), text=big, font=f.bold, tags=tag,
                       fill=p.muted if h.rate is None else p.high if h.weak else p.text)
        if zone == "pause":
            rrect(cv, bx0, cy - px(14), bx1, cy + px(14), px(8), mix(fill, p.text, .08), fill, tags=tag)
        cv.create_text((bx0 + bx1) / 2, cy - vc(f.small_b), text="Pause", font=f.small_b,
                       fill=p.text if zone == "pause" else p.muted, tags=tag)
        row.hit = {"pause": (bx0, bx1)}
        return ch

    def draw_goal(self, row, y, tag, state, zone):
        """A goal in the list: how far it is, its pace, and what's next."""
        g, v = row.item, row.view
        p, f = self.p, ui.f
        pr, s = v.progress(g), v.current(g)
        x0, x1 = self.mx, self.W - self.mx
        fill = self.card_fill(state)
        pad = px(18)
        lines = [([(clip(g.title, f.h, x1 - x0 - 2 * pad), p.text)], f.h, p.text)]
        th = self.text_block(x0 + pad, y + px(14), x1 - x0 - 2 * pad, lines, tag)
        yy = y + px(14) + th + px(8)
        if pr.total:
            self.progress_bar(x0 + pad, yy, x1 - pad, pr, fill, tag)
            yy += px(14)
        th = self.text_block(x0 + pad, yy, x1 - x0 - 2 * pad, [
            (self.goal_meta(g, pr), f.small, p.muted),
            (f"Next: {s.title}" if s else "", f.small, p.text),
            (step_text(v, s) if s else "", f.small, p.high if s and v.due(s) < v.today else p.muted)], tag)
        h = yy + th + px(14) - y
        self.card(y, y + h, state, tag)
        return h

    def goal_meta(self, g: Goal, pr) -> list:
        p = self.p
        late = pr.behind or pr.misses
        return ([(f"{pr.done} of {pr.total}", p.muted)] if pr.total else []) + [
            (part, p.high if late else p.ok if pr.finished else p.muted)
            for part in pace_text(g, pr, date.today()).split(" · ")]

    def progress_bar(self, x0, y, x1, pr, bg, tag) -> None:
        p, h = self.p, px(6)
        rrect(self.cv, x0, y, x1, y + h, h // 2, mix(bg, p.text, .1), bg, tags=tag)
        if pr.done:
            full = x0 + max(h, (x1 - x0) * pr.done / pr.total)
            rrect(self.cv, x0, y, full, y + h, h // 2, p.ok, bg, tags=tag)

    def draw_goalhead(self, row, y, tag, state, zone):
        """The open goal: back to the list, its name, how far it is, and Edit."""
        g, v = row.item, row.view
        p, f, cv = self.p, ui.f, self.cv
        x0, x1 = self.mx + px(4), self.W - self.mx - px(4)
        pr = v.progress(g)
        row.hit = {}
        for key, text, left in (("back", "‹  All goals", True), ("edit", "Edit", False)):
            w = f.small_b.measure(text) + px(16)
            bx = x0 - px(8) if left else x1 - w + px(8)
            row.hit[key] = (bx, y, bx + w, y + px(28))
            if zone == key:
                rrect(cv, bx, y, bx + w, y + px(28), px(8), p.surf2, p.bg, tags=tag)
            cv.create_text(bx + px(8), y + px(14) - vc(f.small_b), text=text, font=f.small_b, anchor="w",
                           fill=p.text if zone == key else p.muted, tags=tag)
        yy = y + px(34)
        yy += self.text_block(x0, yy, x1 - x0, [(g.title, f.h, p.text)], tag) + px(8)
        if pr.total:
            self.progress_bar(x0, yy, x1, pr, p.bg, tag)
            yy += px(14)
        yy += self.text_block(x0, yy, x1 - x0, [(self.goal_meta(g, pr), f.small, p.muted)], tag)
        return yy + px(12) - y

    def draw_step(self, row, y, tag, state, zone):
        """A step: its ring ticks it when it's its turn. One with steps under it folds. The rest edits it."""
        s, v = row.item, row.view
        p, f, cv = self.p, ui.f, self.cv
        kids, done = v.children(s.id), v.is_done(s)
        now = v.current(v.root[s.id]) is s
        x0 = self.mx + px(18) * (v.level[s.id] - 1)
        x1 = self.W - self.mx
        fill = self.card_fill(state) if state or not kids else p.bg
        text = step_text(v, s)
        parts = text.split(" · ") if text else []
        late = now and v.due(s) < v.today
        meta = [(part, p.high if late and part.startswith("overdue") else p.ok if part == "on Today" else p.muted)
                for part in parts]
        if s.priority == 1 and not kids and not done:
            meta.insert(0, ("High", p.high))
        tx = x0 + px(46)
        # (a repeating step's details can be long: they wrap as one text then)
        long = sum(f.small.measure(t) for t, _ in meta) + f.small.measure("   ·   ") * max(0, len(meta) - 1) > x1 - px(14) - tx
        th = self.text_block(tx, y, x1 - px(14) - tx, [
            (s.title, f.strike if done else f.small_b if kids else f.body, p.faint if done else p.text if now or kids else p.muted),
            (" · ".join(t for t, _ in meta) if long else meta, f.small, p.high if late else p.muted)], tag)
        h = max(px(40) if kids else px(48), th + px(18))
        cv.move(tag, 0, (h - th) / 2)
        rrect(cv, x0, y, x1, y + h, px(12), fill, p.bg, outline=p.accent if state == "sel" else None,
              bw=max(1, px(1.5)), tags=(tag, tag + "bg"))
        cv.tag_lower(tag + "bg")
        cx, cy, size = x0 + px(24), y + h / 2, px(22)
        if kids:
            cv.create_text(cx, cy - vc(f.small_b), text="▸" if s.id in self.goal_folded else "▾", font=f.small_b,
                           fill=p.text if zone == "check" else p.muted, tags=tag)
        elif done:
            cv.create_image(cx, cy, image=ui.art.tick(size, p.ok, "#ffffff", fill), tags=tag)
        else:
            ready = v.task(s) is not None and now
            ring = p.pri(s.priority) if ready else p.faint
            prev = mix(ring, fill, .45) if ready and zone == "check" else None
            cv.create_image(cx, cy, image=ui.art.ring(size, ring, fill, max(1.5, ui.S * 2), prev), tags=tag)
        row.hit = x0
        return h

    def draw_facts(self, row, y, tag, state, zone):
        p, f, cv = self.p, ui.f, self.cv
        x0, x1 = self.mx, self.W - self.mx
        lh = px(30)
        h = len(row.item) * lh + px(16)
        rrect(cv, x0, y, x1, y + h, px(12), p.surf, p.bg, tags=tag)
        for i, (label, value, *colour) in enumerate(row.item):
            label = clip(label, f.small, int((x1 - x0) * .45))  # (a goal's name can be long)
            cy = y + px(8) + i * lh + lh / 2
            if i:
                cv.create_line(x0 + px(16), cy - lh / 2, x1 - px(16), cy - lh / 2, fill=mix(p.surf, p.line, .7), tags=tag)
            cv.create_text(x0 + px(16), cy - vc(f.small), text=label, font=f.small, fill=p.muted, anchor="w", tags=tag)
            vw = x1 - px(16) - (x0 + px(16) + f.small.measure(label) + px(16))
            cv.create_text(x1 - px(16), cy - vc(f.small_b), text=clip(value, f.small_b, vw), font=f.small_b,
                           fill=(colour and colour[0]) or p.text, anchor="e", tags=tag)
        return h

    def draw_empty(self, row, y, tag, state, zone):
        p, f, cv = self.p, ui.f, self.cv
        cx = self.W / 2
        top = y + px(56)
        size = px(56)
        cv.create_image(cx, top + size / 2, image=ui.art.ring(size, p.line, p.bg, max(2, ui.S * 2.5),
                                                              mix(p.line, p.bg, .2)), tags=tag)
        ty = top + size + px(18)
        cv.create_text(cx, ty, text=row.text, font=f.h, fill=p.text, anchor="n", tags=tag)
        ty += f.h.metrics("linespace") + px(6)
        item = cv.create_text(cx, ty, text=row.sub, font=f.small, fill=p.muted, anchor="n", justify="center", tags=tag)
        bb = cv.bbox(item)
        ty = (bb[3] if bb else ty) + px(20)
        bw, bh = f.bold.measure(row.right) + px(36), px(38)
        row.hit = (cx - bw / 2, ty, cx + bw / 2, ty + bh)
        rrect(cv, *row.hit, px(10), mix(p.surf2, p.text, .07) if zone == "cta" else p.surf2, p.bg, tags=tag)
        cv.create_text(cx, ty + bh / 2 - vc(f.bold), text=row.right, font=f.bold, fill=p.text, tags=tag)
        return ty + bh + px(20) - y

    # ── mouse ──
    def hit(self, x, y):
        """(row index, zone) under a point of the list canvas (window coords)."""
        cy = self.cv.canvasy(y)
        for i, row in enumerate(self.rows):
            if row.y0 <= cy < row.y1:
                return i, self.zone(row, x, cy)
        return None, None

    def zone(self, row, x, y):
        x0, x1 = self.mx, self.W - self.mx
        if not (x0 <= x < x1) and row.kind not in ("head", "empty"):
            return None
        if row.kind in ("task", "later"):
            return "check" if x < x0 + px(56) else "body"
        if row.kind == "overdue":
            return "move" if row.hit and row.hit[0] <= x < row.hit[1] else "body"
        if row.kind == "routine":
            return "switch" if x > x1 - px(76) else "body"
        if row.kind == "entry":
            return "body"
        if row.kind == "stuck":
            for key, (bx0, bx1) in (row.hit or {}).items():
                if bx0 <= x < bx1:
                    return key
            return "check" if x < x0 + px(56) else "body"
        if row.kind == "goal":
            return "body"
        if row.kind == "step":
            return None if x < row.hit else "check" if x < row.hit + px(46) else "body"
        if row.kind == "goalhead":
            return next((k for k, (hx0, hy0, hx1, hy1) in (row.hit or {}).items() if hx0 <= x < hx1 and hy0 <= y < hy1), None)
        if row.kind == "health":
            bx0, bx1 = (row.hit or {}).get("pause", (0, 0))
            return "pause" if bx0 <= x < bx1 else "body"
        if row.kind == "filters" and row.hit:
            return next((f"chip:{k}" for k, (hx0, hy0, hx1, hy1) in row.hit["chips"].items()
                         if hx0 <= x < hx1 and hy0 <= y < hy1), None)
        if row.kind == "heat" and row.hit:
            for k, (hx0, hy0, hx1, hy1) in row.hit["arrows"].items():
                if hx0 <= x < hx1 and hy0 <= y < hy1:
                    return k
            d = self.heat_day_at(row, x, y)
            return f"day:{d.isoformat()}" if d else None
        if row.kind in ("head", "empty") and row.hit:
            hx0, hy0, hx1, hy1 = row.hit
            if hx0 <= x < hx1 and hy0 <= y < hy1:
                return "action" if row.kind == "head" else "cta"
        return None

    def set_hover(self, i, zone):
        if self.modal or self._thumb_drag:
            i = zone = None
        new = (i, zone) if i is not None else None
        if new == self.hover:
            return
        old, self.hover = self.hover, new
        heat = next((n for n, r in enumerate(self.rows) if r.kind == "heat"), None)
        if heat is not None:
            day = date.fromisoformat(zone[4:]) if i == heat and zone and zone.startswith("day:") else None
            if day != self.ins_hover:
                self.ins_hover = day
                if old and old[0] == heat and i == heat and (zone or "").startswith("day:") \
                        and (old[1] or "").startswith("day:"):
                    self.draw_day_line(self.rows[heat], f"r{heat}")  # from day to day: only the line changes
                    self.cv.configure(cursor="hand2")
                    return
                if heat not in {old[0] if old else None, i}:
                    self.draw_row(heat)
        for h in {old[0] if old else None, i}:
            if h is not None and h < len(self.rows):
                self.draw_row(h)
        self.cv.configure(cursor="hand2" if zone else "")

    def refresh_hover(self):
        x, y = self.root.winfo_pointerxy()
        cx, cy = x - self.cv.winfo_rootx(), y - self.cv.winfo_rooty()
        if 0 <= cx < self.cv.winfo_width() and 0 <= cy < self.cv.winfo_height():
            self.set_hover(*self.hit(cx, cy))
        else:
            self.set_hover(None, None)

    def on_click(self, e):
        if self._outside_click(e):
            return "break"
        self.root.focus_set()
        if self.max_scroll() > 0 and e.x >= self.cv.winfo_width() - px(14):
            self._thumb_drag = (e.y, self.scroll)
            return "break"
        i, zone = self.hit(e.x, e.y)
        if i is None:
            return None
        row = self.rows[i]
        if row.selectable:
            self.kb = False
            self.sel[self.view] = self.selectable().index(i)
        if row.kind == "task":
            if zone == "check":
                self.toggle(row.item)
            elif zone == "body":
                self.edit(row.item)
        elif row.kind == "overdue":
            if zone == "move":
                self.to_today(row.item.tasks)
            elif zone == "body":
                self.toggle_overdue()
        elif row.kind == "later":
            if zone == "check":
                self.not_due(row.item)
            elif zone == "body":
                self.edit(row.item)
        elif row.kind == "entry":
            self.reopen(row.item, row.day)
        elif row.kind == "routine":
            if zone == "switch":
                self.toggle_routine(row.item)
            elif zone == "body":
                self.edit(row.item)
        elif row.kind == "stuck":
            t = row.item.task
            if zone == "check":
                self.toggle(t)
            elif zone == "tomorrow":
                self.tomorrow(t)
            elif zone == "keep":
                self.keep(t)
            elif zone == "body":
                self.edit(t)
        elif row.kind == "goal":
            self.open_goal(row.item)
        elif row.kind == "goalhead":
            if zone:
                self.close_goal() if zone == "back" else self.edit_goal(row.item)
        elif row.kind == "step":
            if zone == "check":
                self.tick_step(row.item)
            elif zone == "body":
                self.edit_goal(row.item)
        elif row.kind == "health":
            if zone == "pause":
                self.toggle_routine(row.item.routine)
            elif zone == "body":
                self.edit(row.item.routine)
        elif row.kind == "filters" and zone:
            if zone == "chip:menu":
                self.ins_menu(row)
            else:
                self.ins_filter(zone[5:])
        elif row.kind == "heat" and zone:
            if zone.startswith("day:"):
                self.ins_cursor = date.fromisoformat(zone[4:])
                self.kb = False  # the days have the arrow keys now
                self.render_list()
            else:  # ‹ ›: a screenful of weeks
                gx, gy, pitch, cell, first, shown = row.hit["grid"]
                self.ins_move(-7 * shown if zone == "prev" else 7 * shown)
        elif zone == "action":
            row.action()
        elif zone == "cta":
            self.add()
        return "break"

    def not_due(self, t: Task):
        self.flash(f"Not due yet: it joins Today on {upcoming_heading(t.date)[0].split(' · ')[-1]}")

    def on_drag(self, e):
        if not self._thumb_drag:
            return
        y0, s0 = self._thumb_drag
        vh = self.cv.winfo_height()
        thumb = max(px(40), vh * vh / max(1, self.content_h))
        span = max(1, vh - thumb)
        self.scroll = self.target = max(0.0, min(self.max_scroll(), s0 + (e.y - y0) * self.max_scroll() / span))
        self.apply_scroll()

    def on_right_click(self, e):
        if self.modal:
            return
        self.close_popover()
        i, _ = self.hit(e.x, e.y)
        if i is None or not self.rows[i].selectable:
            return
        row = self.rows[i]
        self.sel[self.view] = self.selectable().index(i)
        it, p = row.item, self.p
        if row.kind in ("task", "later"):
            items = [None if row.kind == "later" else
                     ("Mark not done" if it.done else "Mark done", lambda: self.toggle(it), None),
                     None if row.kind == "later" else ("Done on…", lambda: self.done_back(it), None),
                     ("Move to today", lambda: self.to_today([it]), None) if can_move_to_today(it, date.today()) else None,
                     ("Edit…", lambda: self.edit(it), None)]
            items += [(("✓  " if it.priority == k else "     ") + f"{n} priority",
                       lambda k=k: self.set_priority(it, k), None) for k, n in PRIORITIES.items()]
            items.append(("Delete", lambda: self.delete_task(it), p.high))
        elif row.kind == "overdue":
            items = [("Hide" if it.shown else "Show", self.toggle_overdue, None),
                     ("Move all to today", lambda: self.to_today(it.tasks), None)]
        elif row.kind == "stuck":
            t = it.task
            items = [("Mark done", lambda: self.toggle(t), None), ("Tomorrow", lambda: self.tomorrow(t), None),
                     ("Edit…", lambda: self.edit(t), None), ("Keep it a week", lambda: self.keep(t), None),
                     ("Drop", lambda: self.delete_task(t), p.high)]
        elif row.kind in ("goal", "step"):
            items = self.goal_menu(row)
        elif row.kind in ("routine", "health"):
            it = it.routine if row.kind == "health" else it
            items = [("Edit…", lambda: self.edit(it), None),
                     ("Resume" if not it.active else "Pause", lambda: self.toggle_routine(it), None),
                     ("Delete…", lambda: self.ask_delete_routine(it), p.high)]
        else:
            items = [("Reopen on Today…" if it.outcome == "done" else "Mark done that day…",
                      lambda: self.reopen(it, row.day), None)]
        x = e.x_root - self.root.winfo_rootx()
        y = e.y_root - self.root.winfo_rooty()
        self.popover = Popover(self, x, y, items)

    def set_priority(self, t: Task, k: int):
        if t.priority != k:
            tid = t.id
            self.do(f"priority of “{t.title}”", lambda: self.store.update_task(tid, priority=k),
                    f"“{t.title}” is now {PRIORITIES[k]} priority")

    # ── smooth scrolling ──
    def max_scroll(self):
        return max(0, self.content_h - self.cv.winfo_height())

    def on_wheel(self, e):
        self.wheel(e.delta)

    def poll_wheel(self):
        """Scroll by whatever the wheel hook has gathered since the last look (every 8 ms)."""
        d = self.wheel_hook.take()
        if d:
            self.wheel(d)
        self.root.after(8, self.poll_wheel)

    def wheel(self, delta):
        if self.popover:
            return
        if self.modal:
            self.modal.wheel(delta)
            return
        self.scroll_to(self.target - delta / 120 * px(110))

    def scroll_to(self, y):
        self.target = max(0.0, min(float(y), self.max_scroll()))
        if not self._anim:
            self._anim = self.root.after(0, self._animate)

    def _animate(self):
        d = self.target - self.scroll
        if abs(d) < 0.6:
            self.scroll = self.target
            self._anim = None
            self.apply_scroll()
            self.refresh_hover()
            return
        self.scroll += d * 0.28
        self.apply_scroll()
        self._anim = self.root.after(8, self._animate)

    def apply_scroll(self):
        cv = self.cv
        total = max(self.content_h, cv.winfo_height(), 1)
        cv.yview_moveto(self.scroll / total)
        cv.delete("thumb")
        vh = cv.winfo_height()
        if self.content_h > vh > 1:
            thumb = max(px(40), vh * vh / self.content_h)
            top = self.scroll + (vh - thumb) * self.scroll / max(1, self.max_scroll())
            x1 = self.W - px(5)
            rrect(cv, x1 - px(4), top, x1, top + thumb, px(2), mix(self.p.bg, self.p.text, .2), self.p.bg, tags="thumb")

    # ── keyboard (the terminal app's keys, plus the usual Ctrl ones) ──
    def on_key(self, e):
        if self.popover:
            self.close_popover()
            if e.keysym == "Escape":
                return "break"
        if self.modal:
            return self.modal.key(e)
        ks, ch = e.keysym, e.char
        ctrl = bool(e.state & 0x4)
        shift = bool(e.state & 0x1)
        if ctrl:
            low = ks.lower()
            action = {"n": self.add, "z": lambda: self.undo_redo(shift), "y": lambda: self.undo_redo(True),
                      "comma": lambda: Settings(self), "w": self.on_close, "q": self.quit, "s": self.toggle_sort,
                      "1": lambda: self.set_view("today"), "2": lambda: self.set_view("routines"),
                      "3": lambda: self.set_view("goals"), "4": lambda: self.set_view("insights")}.get(low)
            if action:
                action()
                return "break"
            return None
        cur = self.current()
        picked = cur.item.task if cur and cur.kind == "stuck" and self.kb and self.view == "insights" else None
        if picked is not None and not ctrl:  # a stuck task picked: its keys come first (t is tomorrow, w keep it)
            act = {"t": self.tomorrow, "w": self.keep, " ": self.toggle, "x": self.toggle, "e": self.edit,
                   "d": self.delete_task}.get(ch) or {"Return": self.edit, "KP_Enter": self.edit,
                                                       "Delete": self.delete_task}.get(ks)
            if act:
                act(picked)
                self.ensure_visible()
                return "break"
        if cur and cur.kind == "health" and self.kb and self.view == "insights":  # a routine picked
            act = {" ": self.toggle_routine, "x": self.toggle_routine, "e": self.edit,
                   "d": self.ask_delete_routine}.get(ch) or {"Return": self.edit, "KP_Enter": self.edit,
                                                             "Delete": self.ask_delete_routine}.get(ks)
            if act:
                act(cur.item.routine)
                self.ensure_visible()
                return "break"
            if ch == "w":  # it would keep a stuck task, one row up: don't open the widget by surprise
                self.flash("Keep it is for stuck tasks")
                return "break"
        if self.view == "insights" and not ctrl:
            # Two areas take the arrows, one at a time. The days: ↑↓ a day (up and down a week's column, as it
            # looks), ←→ a week. ↑↓ go round one loop: down the column, off its bottom into Needs a look, off the
            # list's bottom back to the column's top (and the other way with ↑).
            ins = self.insights_data()
            up, down = ks == "Up" or ch == "k", ks == "Down" or ch == "j"
            if self.kb and cur is not None and (up or down):
                i, n = self.sel["insights"], len(self.selectable())
                if (up and i == 0) or (down and i == n - 1):
                    self.kb = False  # off the list: up to the day picked, or round to the top of its week
                    if down:
                        d = self.ins_day()
                        self.ins_cursor = d - timedelta(days=d.weekday())
                        self.ins_day()
                    self.render_list()
                    self.scroll_to(0)
                else:
                    self.sel["insights"] = i + (1 if down else -1)
                    self.render_list()
                    self.ensure_visible()
                return "break"
            if up or down:
                d = self.ins_day()
                monday = d - timedelta(days=d.weekday())
                bottom = min(monday + timedelta(days=6), ins.today)  # Sunday, or today in this week
                if up and d > monday:
                    self.ins_move(-1)
                elif down and d < bottom:
                    self.ins_move(1)
                elif ins.listed:  # off the column: round into the list, at its last or first
                    self.list_first(len(ins.listed) - 1 if up else 0)
                else:  # nothing listed: round the column itself
                    self.ins_move(to=bottom if up else monday)
                return "break"
            step = {"Left": -7, "Right": 7, "Prior": -28, "Next": 28}.get(ks)
            if step or ks in ("Home", "End") or ch in ("g", "G", "f", "F"):
                self.kb = False  # a key for the days: they take it from here
            if step:
                self.ins_move(step)
                return "break"
            if ks in ("Home", "End") or ch in ("g", "G"):
                self.ins_move(to=ins.start if ks == "Home" or ch == "g" else ins.today)
                return "break"
            if ch in ("f", "F"):
                self.ins_filter(step=1 if ch == "f" else -1)
                return "break"
        if self.view == "goals" and self.goal_key(ks, ch, shift):
            return "break"
        if ks in ("Tab", "ISO_Left_Tab"):
            keys = [k for k, _ in TABS]
            back = shift or ks == "ISO_Left_Tab"
            self.set_view(keys[(keys.index(self.view if self.view in keys else self.back) + (-1 if back else 1)) % len(keys)])
            return "break"
        cur = self.current()
        simple = {
            "a": self.add, "n": self.add, "+": self.add,
            "1": lambda: self.set_view("today"), "t": lambda: self.set_view("today"),
            "2": lambda: self.set_view("routines"),
            "3": lambda: self.set_view("goals"), "4": lambda: self.set_view("insights"), "i": lambda: self.set_view("insights"),
            "h": lambda: self.toggle_view("history"), "u": lambda: self.toggle_view("upcoming"),
            "r": lambda: self.set_view("today" if self.view == "routines" else "routines"),
            "s": self.toggle_sort, "w": self.show_widget, "q": self.on_close,
            "?": lambda: Shortcuts(self), ",": lambda: Settings(self),
            "j": lambda: self.move(1), "k": lambda: self.move(-1),
            "g": lambda: self.move(0, 0), "G": lambda: self.move(0, 10 ** 6),
        }
        named = {
            "Down": lambda: self.move(1), "Up": lambda: self.move(-1),
            "Home": lambda: self.move(0, 0), "End": lambda: self.move(0, 10 ** 6),
            "Next": lambda: self.move(8), "Prior": lambda: self.move(-8), "F1": lambda: Shortcuts(self),
        }
        if ks == "Escape":
            if self.view == "insights" and self.kb:
                self.kb = False  # back to the days
                self.render_list()
            elif self.view in ("history", "upcoming"):
                self.set_view(self.back)
            elif self.kb:
                self.kb = False
                self.render_list()
            return "break"
        if ks in named:
            named[ks]()
            return "break"
        if ch in simple and ch:
            simple[ch]()
            return "break"
        if cur is None:
            return None
        it = cur.item
        if cur.kind == "overdue":
            if ch in (" ", "x", "e") or ks in ("space", "Return", "KP_Enter"):
                self.kb = True
                self.toggle_overdue()
                self.ensure_visible()
                return "break"
            if ch == "m":
                self.to_today(it.tasks)
                return "break"
            return None
        if ch == "m" and cur.kind == "task":
            if can_move_to_today(it, date.today()):
                self.to_today([it])
            else:
                self.flash("That one isn't overdue" if it.done or it.date >= date.today().isoformat() else
                           "A goal's step keeps its day, so the goal can catch up")
            return "break"
        if ch in (" ", "x") or ks == "space":
            self.kb = True
            if cur.kind == "task":
                self.toggle(it)
            elif cur.kind == "later":
                self.not_due(it)
            elif cur.kind == "entry":
                self.reopen(it, cur.day)
            elif cur.kind == "routine":
                self.toggle_routine(it)
            self.ensure_visible()
            return "break"
        if ks in ("Return", "KP_Enter") or ch == "e":
            if cur.kind == "entry":
                self.reopen(it, cur.day)
            else:
                self.edit(it)
            return "break"
        if ch == "d" or ks == "Delete":
            if cur.kind in ("task", "later"):
                self.delete_task(it)
            elif cur.kind == "routine":
                self.ask_delete_routine(it)
            return "break"
        if ks == "BackSpace" and cur.kind == "task":
            self.done_back(it)
            return "break"
        if ch == "p" and cur.kind in ("task", "later"):
            self.cycle_priority(it)
            return "break"
        return None

    # ── reminders and the new day ──
    def tick(self):
        try:
            changed = self.store.reload_if_changed()
            if date.today() != self.day:
                self.store.refresh_day()
                self.day = date.today()
                self.undo.clear()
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

    # ── window / widget ──
    def show_widget(self):
        self.close_popover()
        if not self.widget:
            self.widget = Widget(self)
        self.widget.show()
        self.root.withdraw()

    def show_main(self):
        r = self.root
        if r.state() != "normal":
            r.deiconify()
        if r.state() == "iconic":
            r.state("normal")
        style_window(r, self.theme)
        r.lift()
        r.attributes("-topmost", True)
        r.after(120, lambda: r.attributes("-topmost", False))
        r.focus_force()
        self.render()

    def on_close(self):
        """The window's X. LockIN quits, unless the widget is on screen (you chose it: it stays, and the
        window just goes away) or Settings says closing should switch to the widget."""
        if self.widget and self.widget.visible():
            self.close_popover()
            self.root.withdraw()
        elif self.store.settings.get("close_to_widget", False):
            self.show_widget()
        else:
            self.quit()

    def widget_closed(self):
        """The widget's X: it goes away. If the window isn't open either, LockIN quits."""
        if self.root.state() == "withdrawn":
            self.quit()

    def quit(self):
        ui.art.cache.clear()  # free the images while Tk is still there
        self.root.destroy()

    def run(self):
        self.store.record("app", "desktop", "opened")
        if self.store.log.notice:
            self.flash(self.store.log.notice)
        try:
            self.root.mainloop()
        finally:
            ui.art.cache.clear()
            self.store.record("app", "desktop", "closed")


CRASH_QUESTION = ("Something went wrong, sorry. The details are saved.\n\n"
                  "Report it now? It opens a GitHub issue you can read before sending.")


def windows_details(settings: dict) -> dict:
    """What a report says about the app beyond the system: how it's run and the settings that change how it looks."""
    return {
        "App": "LockIN.exe" if getattr(sys, "frozen", False) else "from source",
        "Theme": settings.get("theme", "system"),
        "Closing shows the widget": "on" if settings.get("close_to_widget") else "off",
    }


def startup_crash(e: Exception) -> None:
    """LockIN couldn't even open: keep the details and offer to report them, in a window of their own."""
    traceback.print_exception(type(e), e, e.__traceback__)
    data = default_data_dir()
    if not save_crash(data, e, "windows, starting"):
        return
    try:
        root = tk.Tk()
        root.withdraw()
        if messagebox.askyesno("LockIN couldn't open", CRASH_QUESTION, parent=root):
            url, opened, _ = report(data, windows_details({}))
            if not opened:
                messagebox.showinfo("LockIN", f"Couldn't open a browser. Report it here:\n\n{url}", parent=root)
        root.destroy()
    except tk.TclError:
        pass


def main():
    try:
        start()
    except Exception as e:  # noqa: BLE001 (a crash: anything not expected)
        startup_crash(e)
        sys.exit(1)


def start():
    widget = "--widget" in sys.argv
    dpi_aware()
    inst = SingleInstance()
    if inst.hand_off("widget" if widget else "show"):
        return
    inst.serve()
    try:
        App(start_widget=widget, instance=inst).run()
    finally:
        inst.close()


if __name__ == "__main__":
    main()
