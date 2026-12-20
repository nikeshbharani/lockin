"""LockIN for Windows (desktop).

Run:   pythonw lockin_desktop.pyw            (main window)
       pythonw lockin_desktop.pyw --widget   (start as the small desktop widget)
Build: see build.bat (PyInstaller, single .exe)

Only one LockIN runs at a time: starting it again brings the open one to the front.
The UI is drawn on Tk canvases, with antialiased shapes rendered into images, so it is sharp on high-DPI
screens, follows the Windows light/dark theme and scrolls smoothly. Standard library only.
"""
from __future__ import annotations

import ctypes
import hashlib
import math
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import tkinter.messagebox as messagebox
import types
from dataclasses import dataclass, fields, replace
from datetime import date, timedelta
from pathlib import Path

HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
for p in (HERE, HERE.parent / "shared"):
    if (p / "lockin_core.py").exists():
        sys.path.insert(0, str(p))
        break

from lockin_core import (PRIORITIES, DayEntry, DayRecord, Routine, Store, Task, clean_title,  # noqa: E402
                         default_data_dir, reminder_text)
from lockin_core import History as UndoHistory  # noqa: E402
from lockin_dates import (DAY_NAMES, date_example, day_name, days_ago, effect_text, fmt_stamp,  # noqa: E402
                          parse_time, plan_date, upcoming_heading)
from lockin_db import Damaged, NewerVersion, StorageError  # noqa: E402

IS_WIN = sys.platform.startswith("win")

# ═════════════════════════ look ═════════════════════════


def rgb(h: str) -> tuple[int, int, int]:
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


def mix(a: str, b: str, t: float) -> str:
    """a moved t of the way towards b."""
    (r1, g1, b1), (r2, g2, b2) = rgb(a), rgb(b)
    return "#%02x%02x%02x" % (round(r1 + (r2 - r1) * t), round(g1 + (g2 - g1) * t), round(b1 + (b2 - b1) * t))


@dataclass(frozen=True)
class Pal:
    dark: bool
    bg: str
    surf: str       # cards, sheets
    surf2: str      # fields, tracks
    hover: str      # a card under the mouse
    sel: str        # the card picked with the keyboard
    line: str
    text: str
    muted: str
    faint: str
    accent: str
    accent_hi: str
    on_accent: str
    ok: str
    high: str
    med: str
    low: str

    def pri(self, p: int) -> str:
        return {1: self.high, 2: self.med, 3: self.low}[p]

    def dimmed(self) -> "Pal":
        """Everything behind an open sheet."""
        amt = 0.6 if self.dark else 0.42
        return replace(self, **{f.name: mix(getattr(self, f.name), "#000000", amt)
                                for f in fields(self) if f.name != "dark"})


_COMMON = dict(accent="#8b7cf6", accent_hi="#a094fa", on_accent="#ffffff", ok="#34d399",
               high="#f87171", med="#fbbf24", low="#60a5fa")
THEMES = {
    "dark": Pal(True, bg="#121318", surf="#1b1d24", surf2="#262932", hover="#22252d", sel="#24223a",
                line="#2e323d", text="#eceef3", muted="#9097a8", faint="#5f6677", **_COMMON),
    "black": Pal(True, bg="#000000", surf="#0f1014", surf2="#1b1d23", hover="#16181d", sel="#1a1830",
                 line="#24272f", text="#eceef3", muted="#9097a8", faint="#5a6070", **_COMMON),
    "light": Pal(False, bg="#f3f4f7", surf="#ffffff", surf2="#eceef3", hover="#f8f8fc", sel="#f0eeff",
                 line="#dcdfe7", text="#17191f", muted="#626979", faint="#a0a6b3", accent="#6c5ce7",
                 accent_hi="#7d6fee", on_accent="#ffffff", ok="#0d9f75", high="#dc2626", med="#c98000",
                 low="#2563eb"),
}
THEME_NAMES = [("system", "System"), ("light", "Light"), ("dark", "Dark"), ("black", "Black")]

ui = types.SimpleNamespace(S=1.0, f=None, art=None)


def px(n: float) -> int:
    """Design pixels (at 100% scaling) to screen pixels."""
    return int(round(n * ui.S))


class Fonts:
    def __init__(self, root: tk.Misc):
        fams = set(tkfont.families(root))

        def pick(*names):
            return next((n for n in names if n in fams), None)

        text = pick("Segoe UI Variable Text", "Segoe UI", "Inter", "Cantarell", "DejaVu Sans") or "TkDefaultFont"
        semi = pick("Segoe UI Variable Text Semibold", "Segoe UI Semibold")
        disp = pick("Segoe UI Variable Display Semib", "Segoe UI Semibold")
        icons = pick("Segoe Fluent Icons", "Segoe MDL2 Assets")

        def font(fam, size, bold=False, **kw):
            if fam is None:  # no semibold face: the regular one, bold
                return tkfont.Font(root, family=text, size=size, weight="bold", **kw)
            return tkfont.Font(root, family=fam, size=size, weight="bold" if bold else "normal", **kw)

        self.title = font(disp, 20)
        self.stat = font(disp, 18)
        self.h = font(semi, 13)
        self.body = font(text, 11)
        self.strike = font(text, 11, overstrike=1)
        self.field = font(text, 11)
        self.bold = font(semi, 10)
        self.tab = font(semi, 10)
        self.small = font(text, 9)
        self.small_b = font(semi, 9)
        self.tiny = font(semi, 8)
        self.icon = tkfont.Font(root, family=icons, size=12) if icons else None


_VC: dict[str, int] = {}


def vc(font: tkfont.Font) -> int:
    """How far to lift text drawn centred on a point so its letters look centred.

    Tk centres the font's whole line (ascent + descent), and Segoe UI has much more room above its letters
    than below, so centred text sits low. This centres capital letters instead (cap height ≈ 0.7 em)."""
    key = str(font)
    if key not in _VC:
        asc, desc = font.metrics("ascent"), font.metrics("descent")
        em = abs(font.actual("size")) * ui.S * 96 / 72
        _VC[key] = round((asc - desc) / 2 - 0.7 * em / 2)
    return _VC[key]


def clip(text: str, font: tkfont.Font, width: int) -> str:
    if font.measure(text) <= width:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.measure(text[:mid] + "…") <= width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "…"


# ── antialiased shapes: rendered once into images (Tk's canvas doesn't antialias), blended onto a known bg ──

def _seg_dist(px_, py_, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px_ - ax) * dx + (py_ - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px_ - ax - t * dx, py_ - ay - t * dy)


class Art:
    def __init__(self, master: tk.Misc):
        self.master = master
        self.cache: dict = {}

    def raster(self, key, w: int, h: int, bg: str, layers) -> tk.PhotoImage:
        """layers: [(colour, signed distance fn(x, y))] painted in order over bg, 1px soft edges."""
        img = self.cache.get(key)
        if img is not None:
            return img
        base = rgb(bg)
        cols = [(rgb(c), f) for c, f in layers]
        rows = []
        for y in range(h):
            py_ = y + 0.5
            row = []
            for x in range(w):
                px_ = x + 0.5
                r, g, b = base
                for (cr, cg, cb), f in cols:
                    d = f(px_, py_)
                    if d < 0.5:
                        a = 1.0 if d <= -0.5 else 0.5 - d
                        r += (cr - r) * a
                        g += (cg - g) * a
                        b += (cb - b) * a
                row.append("#%02x%02x%02x" % (round(r), round(g), round(b)))
            rows.append("{" + " ".join(row) + "}")
        img = tk.PhotoImage(master=self.master, width=w, height=h)
        img.put(" ".join(rows))
        self.cache[key] = img
        return img

    def corner(self, r, fill, bg, which, outline=None, bw=0):
        cx = r if which in ("nw", "sw") else 0
        cy = r if which in ("nw", "ne") else 0
        dist = lambda x, y: math.hypot(x - cx, y - cy)  # noqa: E731
        if outline:
            layers = [(outline, lambda x, y: dist(x, y) - r), (fill, lambda x, y: dist(x, y) - (r - bw))]
        else:
            layers = [(fill, lambda x, y: dist(x, y) - r)]
        return self.raster(("corner", r, fill, bg, which, outline, bw), r, r, bg, layers)

    def disc(self, size, color, bg):
        c = size / 2
        return self.raster(("disc", size, color, bg), size, size, bg,
                           [(color, lambda x, y: math.hypot(x - c, y - c) - c + 0.5)])

    def ring(self, size, color, bg, width, preview=None):
        """An empty tick circle; preview: the colour of a faint tick shown on hover."""
        c = size / 2
        rad = c - width / 2 - 0.5
        layers = [(color, lambda x, y: abs(math.hypot(x - c, y - c) - rad) - width / 2)]
        if preview:
            layers.append((preview, self._tick_fn(size)))
        return self.raster(("ring", size, color, bg, width, preview), size, size, bg, layers)

    def _tick_fn(self, s):
        pts = [(s * .29, s * .52), (s * .44, s * .66), (s * .72, s * .37)]
        w = max(1.6, s * .095)
        return lambda x, y: min(_seg_dist(x, y, *pts[0], *pts[1]), _seg_dist(x, y, *pts[1], *pts[2])) - w / 2

    def tick(self, size, fill, mark, bg):
        c = size / 2
        return self.raster(("tick", size, fill, mark, bg), size, size, bg,
                           [(fill, lambda x, y: math.hypot(x - c, y - c) - c + 0.5), (mark, self._tick_fn(size))])

    def glyph(self, size, kind, color, bg, width):
        """A ring with a cross (missed) or an arrow (carried over) inside."""
        c = size / 2
        rad = c - width / 2 - 0.5
        k = size * .2
        if kind == "cross":
            segs = [(c - k, c - k, c + k, c + k), (c - k, c + k, c + k, c - k)]
        else:
            segs = [(c - k * 1.2, c, c + k * 1.2, c), (c + k * .2, c - k, c + k * 1.2, c), (c + k * .2, c + k, c + k * 1.2, c)]
        return self.raster(("glyph", size, kind, color, bg, width), size, size, bg, [
            (color, lambda x, y: abs(math.hypot(x - c, y - c) - rad) - width / 2),
            (color, lambda x, y: min(_seg_dist(x, y, *s) for s in segs) - width / 2)])


def rrect(cv: tk.Canvas, x0, y0, x1, y1, r, fill, bg, outline=None, bw=0, tags=()):
    """A rounded rectangle with antialiased corners. bg: the colour around it."""
    x0, y0, x1, y1 = round(x0), round(y0), round(x1), round(y1)
    r = int(max(1, min(r, (x1 - x0) // 2, (y1 - y0) // 2)))
    art = ui.art
    if outline and bw:
        cv.create_rectangle(x0 + r, y0, x1 - r, y1, fill=outline, width=0, tags=tags)
        cv.create_rectangle(x0, y0 + r, x1, y1 - r, fill=outline, width=0, tags=tags)
        cv.create_rectangle(x0 + r, y0 + bw, x1 - r, y1 - bw, fill=fill, width=0, tags=tags)
        cv.create_rectangle(x0 + bw, y0 + r, x1 - bw, y1 - r, fill=fill, width=0, tags=tags)
    else:
        outline = None
        cv.create_rectangle(x0 + r, y0, x1 - r, y1, fill=fill, width=0, tags=tags)
        cv.create_rectangle(x0, y0 + r, x1, y1 - r, fill=fill, width=0, tags=tags)
    for which, x, y in (("nw", x0, y0), ("ne", x1 - r, y0), ("sw", x0, y1 - r), ("se", x1 - r, y1 - r)):
        cv.create_image(x, y, anchor="nw", image=art.corner(r, fill, bg, which, outline, bw), tags=tags)


def draw_switch(cv, x0, y0, on, p: Pal, bg, focus=False, tags=()):
    """An on/off switch, drawn as one antialiased image."""
    w, h = px(42), px(24)
    track = p.accent if on else (p.line if p.dark else mix(p.line, p.muted, .25))
    knob = "#ffffff" if on or not p.dark else p.muted
    r = h / 2
    gap = max(2.0, ui.S * 3)
    kr = r - gap
    kx = w - r if on else r

    def pill(x, y, inset=0.0):
        cx = min(max(x, r), w - r)
        return math.hypot(x - cx, y - r) - (r - inset)

    layers = []
    if focus:
        ring = max(1.0, ui.S * 1.5)
        layers += [(p.text if on else p.accent, pill), (track, lambda x, y: pill(x, y, ring))]
    else:
        layers.append((track, pill))
    layers.append((knob, lambda x, y: math.hypot(x - kx, y - r) - kr))
    img = ui.art.raster(("switch", w, h, on, track, knob, bg, focus), w, h, bg, layers)
    cv.create_image(x0, y0, anchor="nw", image=img, tags=tags)
    return w, h


# ═════════════════════════ controls (used in sheets) ═════════════════════════

class Control(tk.Canvas):
    def __init__(self, parent, pal, width, height, focusable=False):
        super().__init__(parent, width=width, height=height, bg=parent["bg"], highlightthickness=0, bd=0,
                         takefocus=1 if focusable else 0)
        self.pal = pal
        self.hot = False
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<Enter>", lambda e: self._hot(True))
        self.bind("<Leave>", lambda e: self._hot(False))
        if focusable:
            self.bind("<FocusIn>", lambda e: self.draw())
            self.bind("<FocusOut>", lambda e: self.draw())

    def _hot(self, on):
        self.hot = on
        self.draw()

    def focused(self) -> bool:
        try:
            return self.focus_get() is self
        except (KeyError, tk.TclError):
            return False

    def size(self):
        w, h = self.winfo_width(), self.winfo_height()
        if w <= 1:
            w, h = int(self["width"]), int(self["height"])
        return w, h

    def draw(self):
        pass


class Btn(Control):
    def __init__(self, parent, pal, text, command, kind="secondary", focusable=True):
        self.text, self.command, self.kind = text, command, kind
        font = ui.f.bold
        super().__init__(parent, pal, font.measure(text) + px(36), px(38), focusable)
        self.config(cursor="hand2")
        self.bind("<Button-1>", lambda e: self.command())
        for k in ("<Return>", "<space>"):
            self.bind(k, lambda e: (self.command(), "break")[1])

    def draw(self):
        p, (w, h), bg = self.pal(), self.size(), self["bg"]
        self.delete("all")
        if self.kind == "primary":
            fill, fg = (p.accent_hi if self.hot else p.accent), p.on_accent
        elif self.kind == "danger":
            fill, fg = (mix(bg, p.high, .14) if self.hot else bg), p.high
        elif self.kind == "ghost":
            fill, fg = (p.surf2 if self.hot else bg), (p.text if self.hot else p.muted)
        else:
            fill, fg = (mix(p.surf2, p.text, .07) if self.hot else p.surf2), p.text
        focus = self.focused()
        rrect(self, 0, 0, w, h, px(10), fill, bg, outline=(p.text if self.kind == "primary" else p.accent) if focus else None,
              bw=max(1, px(1.5)))
        self.create_text(w / 2, h / 2 - vc(ui.f.bold), text=self.text, font=ui.f.bold, fill=fg)


class Segmented(Control):
    """[ High | Medium | Low ]: one choice. ←→ change it when focused."""

    def __init__(self, parent, pal, options, value, on_change=None, height=36, focusable=True, font=None,
                 dots=None, width=10):
        self.options, self.value, self.on_change = options, value, on_change
        self.font, self.dots, self.hover = font or ui.f.small_b, dots, None
        super().__init__(parent, pal, width, px(height), focusable)
        self.config(cursor="hand2")
        self.bind("<Button-1>", self._click)
        self.bind("<Motion>", self._motion)
        self.bind("<Left>", lambda e: self._step(-1))
        self.bind("<Right>", lambda e: self._step(1))

    def _index_at(self, x):
        w, _ = self.size()
        return max(0, min(len(self.options) - 1, int((x - px(3)) / max(1, (w - 2 * px(3)) / len(self.options)))))

    def _click(self, e):
        if str(self["takefocus"]) == "1":
            self.focus_set()
        self.set(self.options[self._index_at(e.x)][0], notify=True)

    def _motion(self, e):
        i = self._index_at(e.x)
        if i != self.hover:
            self.hover = i
            self.draw()

    def _hot(self, on):
        if not on:
            self.hover = None
        super()._hot(on)

    def _step(self, d):
        keys = [k for k, _ in self.options]
        i = (keys.index(self.value) + d) % len(keys) if self.value in keys else 0
        self.set(keys[i], notify=True)
        return "break"

    def set(self, key, notify=False):
        self.value = key
        self.draw()
        if notify and self.on_change:
            self.on_change(key)

    def set_options(self, options):
        if options != self.options:
            self.options = options
            self.draw()

    def draw(self):
        p, (w, h), bg = self.pal(), self.size(), self["bg"]
        self.delete("all")
        track = p.surf2 if bg != p.surf2 else p.line
        rrect(self, 0, 0, w, h, px(10), track, bg, outline=p.accent if self.focused() else None, bw=max(1, px(1.5)))
        ins = px(3)
        segw = (w - 2 * ins) / len(self.options)
        # nothing chosen (e.g. History is open over the tabs): give each option its own
        # faint pill, so the bar still reads as separate tabs rather than one grey strip
        loose = self.value not in [k for k, _ in self.options]
        gap = px(2) if loose else 0
        idle = mix(track, p.text, .045)
        for i, (k, label) in enumerate(self.options):
            x0 = ins + i * segw
            on = k == self.value
            if on:
                rrect(self, x0, ins, x0 + segw, h - ins, px(8), p.accent, track)
            elif self.hover == i:
                rrect(self, x0 + gap, ins, x0 + segw - gap, h - ins, px(8), mix(track, p.text, .1 if loose else .07), track)
            elif loose:
                rrect(self, x0 + gap, ins, x0 + segw - gap, h - ins, px(8), idle, track)
            fg = p.on_accent if on else (p.text if self.hover == i else p.muted)
            cx = x0 + segw / 2
            if self.dots:
                d = px(8)
                tw = self.font.measure(label)
                left = cx - (d + px(6) + tw) / 2
                under = p.accent if on else (mix(track, p.text, .07) if self.hover == i else (idle if loose else track))
                self.create_image(left, h / 2, anchor="w", image=ui.art.disc(d, self.dots[k], under))
                self.create_text(left + d + px(6), h / 2 - vc(self.font), text=label, font=self.font, fill=fg, anchor="w")
            else:
                self.create_text(cx, h / 2 - vc(self.font), text=label, font=self.font, fill=fg)


class Switch(Control):
    def __init__(self, parent, pal, value: bool, on_change=None):
        self.value, self.on_change = value, on_change
        super().__init__(parent, pal, px(42), px(24), True)
        self.config(cursor="hand2")
        self.bind("<Button-1>", lambda e: self.toggle())
        self.bind("<space>", lambda e: (self.toggle(), "break")[1])

    def toggle(self):
        self.value = not self.value
        self.draw()
        if self.on_change:
            self.on_change(self.value)

    def draw(self):
        self.delete("all")
        draw_switch(self, 0, 0, self.value, self.pal(), self["bg"], self.focused())


class DayPicker(Control):
    """Mon..Sun chips; several can be on. ←→ move, Space toggles."""

    def __init__(self, parent, pal, days: set[int]):
        self.days, self.cursor, self.hover = set(days), 0, None
        super().__init__(parent, pal, 10, px(38), True)
        self.config(cursor="hand2")
        self.bind("<Button-1>", self._click)
        self.bind("<Motion>", lambda e: self._set_hover(self._at(e.x)))
        self.bind("<Leave>", lambda e: self._set_hover(None), add="+")
        self.bind("<Left>", lambda e: self._move(-1))
        self.bind("<Right>", lambda e: self._move(1))
        self.bind("<space>", lambda e: (self._toggle(self.cursor), "break")[1])

    def _at(self, x):
        w, _ = self.size()
        return max(0, min(6, int(x / (w / 7))))

    def _set_hover(self, i):
        self.hover = i
        self.draw()

    def _click(self, e):
        self.focus_set()
        self.cursor = self._at(e.x)
        self._toggle(self.cursor)

    def _move(self, d):
        self.cursor = (self.cursor + d) % 7
        self.draw()
        return "break"

    def _toggle(self, i):
        self.days ^= {i}
        self.draw()

    def draw(self):
        p, (w, h), bg = self.pal(), self.size(), self["bg"]
        self.delete("all")
        cw = w / 7
        focus = self.focused()
        for i, n in enumerate(DAY_NAMES):
            on = i in self.days
            fill = p.accent if on else (mix(p.surf2, p.text, .07) if self.hover == i else p.surf2)
            x0 = i * cw + px(2)
            rrect(self, x0, 0, x0 + cw - px(4), h, px(10), fill, bg,
                  outline=(p.text if on else p.accent) if focus and i == self.cursor else None, bw=max(1, px(1.5)))
            self.create_text(x0 + (cw - px(4)) / 2, h / 2 - vc(ui.f.small_b), text=n, font=ui.f.small_b,
                             fill=p.on_accent if on else p.muted)


class Field(tk.Canvas):
    """A rounded text box: the text sits inset from the border, with a placeholder and a focus ring."""

    def __init__(self, parent, pal, value="", placeholder="", font=None):
        self.pal = pal
        p = pal()
        super().__init__(parent, height=px(42), bg=parent["bg"], highlightthickness=0, bd=0, takefocus=0)
        self.var = tk.StringVar(value=value)
        self.entry = tk.Entry(self, textvariable=self.var, font=font or ui.f.field, bd=0, relief="flat",
                              bg=p.surf2, fg=p.text, insertbackground=p.text, insertwidth=max(1, px(1.6)),
                              selectbackground=p.accent, selectforeground=p.on_accent, highlightthickness=0,
                              disabledbackground=p.surf2)
        self.ph = tk.Label(self, text=placeholder, font=font or ui.f.field, bg=p.surf2, fg=p.faint, bd=0,
                           padx=0, pady=0, cursor="xterm")
        self.ph.bind("<Button-1>", lambda e: self.entry.focus_set())
        self.bind("<Button-1>", lambda e: self.entry.focus_set())
        self.bind("<Configure>", lambda e: self.draw())
        self.entry.bind("<FocusIn>", lambda e: self.draw(), add="+")
        self.entry.bind("<FocusOut>", lambda e: self.draw(), add="+")
        self.var.trace_add("write", lambda *a: self._placeholder())
        # what Windows text boxes do and Tk's entry doesn't: undo/redo, select all, delete a word
        self._hist, self._pos, self._last, self._restoring = [value], 0, 0.0, False
        self.var.trace_add("write", lambda *a: self._record())
        for seq, fn in (("<Control-z>", self.undo), ("<Control-y>", self.redo), ("<Control-Z>", self._shift_z),
                        ("<Control-a>", self._select_all), ("<Control-BackSpace>", self._delete_word)):
            self.entry.bind(seq, lambda e, fn=fn: (fn(e) if fn in (self._shift_z,) else fn(), "break")[1])

    def get(self) -> str:
        return self.var.get()

    def _record(self):
        """Keep the text after each change; typing in one go (no pause, no space) is one undo step."""
        if self._restoring:
            return
        text, now = self.var.get(), time.monotonic()
        if text == self._hist[self._pos]:
            return
        del self._hist[self._pos + 1:]
        typing_on = self._pos > 0 and now - self._last < 1.0 and not text.endswith(" ") \
            and abs(len(text) - len(self._hist[self._pos])) == 1
        if typing_on:
            self._hist[self._pos] = text
        else:
            self._hist.append(text)
            self._pos += 1
            self._hist = self._hist[-100:]
            self._pos = len(self._hist) - 1
        self._last = now

    def _restore(self, pos):
        self._pos = pos
        self._restoring = True
        self.var.set(self._hist[pos])
        self._restoring = False
        self.entry.icursor("end")
        self.entry.selection_clear()
        self._last = 0.0  # the next keystroke starts a new step

    def undo(self):
        if self._pos > 0:
            self._restore(self._pos - 1)

    def redo(self):
        if self._pos < len(self._hist) - 1:
            self._restore(self._pos + 1)

    def _shift_z(self, e):
        # Ctrl+Shift+Z is redo; a capital Z with Caps Lock on (no Shift) is still undo
        (self.redo if e.state & 0x1 else self.undo)()

    def _select_all(self):
        self.entry.select_range(0, "end")
        self.entry.icursor("end")

    def _delete_word(self):
        i = self.entry.index("insert")
        text = self.var.get()
        j = i
        while j > 0 and text[j - 1] == " ":
            j -= 1
        while j > 0 and text[j - 1] != " ":
            j -= 1
        self._last = 0.0
        self.entry.delete(j, i)

    def focus(self):
        self.entry.focus_set()
        self.entry.icursor("end")
        self.entry.select_range(0, "end")

    def _placeholder(self):
        if self.var.get():
            self.ph.place_forget()
        else:
            pad = px(14)
            self.ph.place(x=pad + px(3), rely=0.5, anchor="w")

    def draw(self):
        p = self.pal()
        w, h = self.winfo_width(), self.winfo_height()
        if w <= 1:
            return
        self.delete("all")
        try:
            focus = self.focus_get() is self.entry
        except (KeyError, tk.TclError):
            focus = False
        rrect(self, 0, 0, w, h, px(10), p.surf2, self["bg"], outline=p.accent if focus else p.line,
              bw=max(1, px(1.5) if focus else px(1)))
        pad = px(14)
        self.create_window(pad, h // 2, window=self.entry, anchor="w", width=w - 2 * pad)
        self._placeholder()


# ═════════════════════════ in-app sheets ═════════════════════════

class Sheet:
    """A card in the middle of the window, over the dimmed board."""
    WIDTH = 440
    dismissable = True  # a click outside closes it

    def __init__(self, app: "App"):
        self.app = app
        app.open_modal(self)
        self.p = app.theme
        self.pal = lambda: self.p
        self.cv = tk.Canvas(app.root, bg=app.p.bg, highlightthickness=0, bd=0, takefocus=0)
        self.body = tk.Frame(self.cv, bg=self.p.surf)
        self.build(self.body)
        self.layout()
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
        self.cv.delete("all")
        self.cv.create_window(pad, pad, window=self.body, anchor="nw", width=w - 2 * pad)
        self.body.update_idletasks()
        h = min(self.body.winfo_reqheight() + 2 * pad, H - px(24))
        self.cv.config(width=w, height=h, bg=self.app.p.bg)
        rrect(self.cv, 0, 0, w, h, px(16), self.p.surf, self.app.p.bg, outline=self.p.line, bw=1)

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
        if kind == "task" and item and item.routine_id:
            self.label(body, "From a routine: changes here apply to today only.", ui.f.small, p.muted).pack(anchor="w")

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
        bar = self.buttons(body)
        Btn(bar, self.pal, "Done", self.close, "primary").pack(side="right")
        Btn(bar, self.pal, "Shortcuts", lambda: Shortcuts(app), "ghost").pack(side="right", padx=(0, px(8)))
        Btn(bar, self.pal, "Open folder", self._open_folder, "ghost").pack(side="right", padx=(0, px(8)))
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

    def _open_folder(self):
        try:
            os.startfile(self.app.store.path.parent)  # noqa: S606 - Windows only
        except (AttributeError, OSError):
            pass


SHORTCUTS = [
    ("Anywhere", [
        ("A  ·  N  ·  Ctrl+N", "New task (a routine on Routines)"),
        ("1  2  ·  ← →  ·  Tab", "Today · Routines"),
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


# ═════════════════════════ main window ═════════════════════════

@dataclass
class Row:
    kind: str                # task, later, entry, routine | head, note, stats, empty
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

    @property
    def selectable(self) -> bool:
        return self.kind in ("task", "later", "entry", "routine")


TABS = [("today", "Today"), ("routines", "Routines")]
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
            sys.excepthook(kind, e, tb)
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
        left = sum(1 for x in self.store.today_tasks() if not x.done)
        if just:
            self.flash("All done for today. Locked in. ✓" if left == 0 else f"Done · {left} to go", True)
        else:
            self.flash(f"Reopened “{title}”", True)
        self.render()

    def delete_task(self, t: Task):
        tid = t.id
        self.do(f"delete “{t.title}”", lambda: self.store.delete_task(tid), f"Deleted “{t.title}”")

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
        self.view = v
        self.tabs.set(v)
        self.scroll = self.target = 0
        self.hover = None
        self.render()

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
            tasks = self.store.today_tasks()
            open_ = [t for t in tasks if not t.done]
            done = [t for t in tasks if t.done]
            if not tasks:
                rows.append(Row("empty", text="Nothing on today",
                                sub="Add a task, or set up a routine\nthat lands here by itself.", right="+  New task"))
                return rows
            sort = self.store.settings.get("sort", "priority")
            rows.append(Row("head", text=f"To do  ·  {len(open_)}", right=f"Sort: {sort.title()}  ⇅",
                            action=self.toggle_sort))
            if not open_:
                rows.append(Row("note", text="All done for today. Locked in. ✓", color=p.ok))
            rows += [Row("task", t) for t in open_]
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
        tasks = self.store.today_tasks()
        done = sum(t.done for t in tasks)
        left = len(tasks) - done
        if not tasks:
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
        if tasks and done:
            fw = max(bh, (W - 2 * mx) * done / len(tasks))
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
        label = "+  New routine" if self.view == "routines" else "+  New task"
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
            y = row.y1 + (px(8) if row.selectable or row.kind in ("stats", "empty") else 0)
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
        today = date.today().isoformat()
        # the ring's colour already shows the priority: only High is named, so it stands out
        meta = [("High", p.faint if t.done else p.high)] if t.priority == 1 else []
        if t.date < today and not t.done:
            meta.append(("Overdue", p.high))
        if t.routine_id:
            meta.append(("Routine", p.faint if t.done else p.muted))
        if t.remind and t.time and not t.done:
            meta.append(("Reminder", p.muted))
        return meta

    def draw_task(self, row, y, tag, state, zone):
        return self._task_card(row, y, tag, state, zone, later=False)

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
        if row.kind == "routine":
            return "switch" if x > x1 - px(76) else "body"
        if row.kind == "entry":
            return "body"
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
                     ("Edit…", lambda: self.edit(it), None)]
            items += [(("✓  " if it.priority == k else "     ") + f"{n} priority",
                       lambda k=k: self.set_priority(it, k), None) for k, n in PRIORITIES.items()]
            items.append(("Delete", lambda: self.delete_task(it), p.high))
        elif row.kind == "routine":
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
        if self.modal or self.popover:
            return
        self.wheel(e.delta)

    def poll_wheel(self):
        """Scroll by whatever the wheel hook has gathered since the last look (every 8 ms)."""
        d = self.wheel_hook.take()
        if d and not self.modal and not self.popover:
            self.wheel(d)
        self.root.after(8, self.poll_wheel)

    def wheel(self, delta):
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
                      "1": lambda: self.set_view("today"), "2": lambda: self.set_view("routines")}.get(low)
            if action:
                action()
                return "break"
            return None
        if ks in ("Tab", "ISO_Left_Tab", "Left", "Right"):
            keys = [k for k, _ in TABS]
            back = shift or ks in ("ISO_Left_Tab", "Left")
            self.set_view(keys[(keys.index(self.view if self.view in keys else self.back) + (-1 if back else 1)) % len(keys)])
            return "break"
        cur = self.current()
        simple = {
            "a": self.add, "n": self.add, "+": self.add,
            "1": lambda: self.set_view("today"), "t": lambda: self.set_view("today"),
            "2": lambda: self.set_view("routines"),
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
            if self.view in ("history", "upcoming"):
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


class Reminder:
    """Always-on-top card in the corner plus a Windows notification, so a reminder can't be missed."""

    def __init__(self, app: App, t: Task):
        self.app, self.t = app, t
        p = app.theme
        pal = lambda: app.theme  # noqa: E731
        w = self.win = tk.Toplevel(app.root)
        w.withdraw()
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.configure(bg=p.surf)
        body = tk.Frame(w, bg=p.surf, padx=px(20), pady=px(16))
        body.pack(fill="both", expand=True)
        lab = lambda text, font, fg, **kw: tk.Label(body, text=text, font=font, fg=fg, bg=p.surf, bd=0,  # noqa: E731
                                                    justify="left", anchor="w", **kw)
        lab(f"REMINDER  ·  {t.time}", ui.f.tiny, p.accent).pack(anchor="w")
        lab(t.title, ui.f.h, p.text, wraplength=px(300)).pack(anchor="w", pady=(px(6), px(2)))
        lab(reminder_text(t)[1], ui.f.small, p.muted).pack(anchor="w")
        bar = tk.Frame(body, bg=p.surf)
        bar.pack(fill="x", pady=(px(14), 0))
        Btn(bar, pal, "Mark done", self.done, "primary").pack(side="right")
        Btn(bar, pal, "Dismiss", self.close, "ghost").pack(side="right", padx=(0, px(8)))
        w.update_idletasks()
        app.reminders.append(self)
        n = len(app.reminders) - 1
        ww, wh = max(px(340), w.winfo_reqwidth()), w.winfo_reqheight()
        sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
        w.geometry(f"{ww}x{wh}+{sw - ww - px(20)}+{sh - (wh + px(12)) * (n + 1) - px(56)}")
        w.deiconify()
        style_window(w, p, popup=True)
        w.bell()
        toast(*reminder_text(t))

    def done(self):
        self.app.store.update_task(self.t.id, done=True)  # set, not toggle: it may be ticked elsewhere already
        self.app.render()
        self.close()

    def close(self):
        if self in self.app.reminders:
            self.app.reminders.remove(self)
        self.win.destroy()


class Widget:
    """Small always-on-top desktop widget: today's open tasks; click one to tick it off."""
    WIDTH = 300
    MAX = 10

    def __init__(self, app: App):
        self.app = app
        w = self.win = tk.Toplevel(app.root)
        w.withdraw()
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        self.cv = tk.Canvas(w, highlightthickness=0, bd=0, width=px(self.WIDTH), height=px(80))
        self.cv.pack(fill="both", expand=True)
        self.cv.bind("<Motion>", self._motion)
        self.cv.bind("<Leave>", lambda e: self._set_hover(None))
        self.cv.bind("<ButtonPress-1>", self._press)
        self.cv.bind("<B1-Motion>", self._drag_move)
        self.cv.bind("<ButtonRelease-1>", self._release)
        self.cv.bind("<Double-Button-1>", lambda e: self._zone(e.y, e.x) == "drag" and app.show_main())
        self.zones: list[tuple] = []
        self.hover = None
        self._drag = None
        self._moved = False
        sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
        pos = app.store.settings.get("widget_pos")
        if not (isinstance(pos, list) and len(pos) == 2 and 0 <= pos[0] < sw - px(60) and 0 <= pos[1] < sh - px(60)):
            pos = [sw - px(self.WIDTH) - px(24), px(40)]
        self.pos = pos

    def visible(self) -> bool:
        return self.win.state() == "normal"

    def show(self):
        self.render()
        self.win.deiconify()
        self.win.lift()
        self.restyle()

    def restyle(self):
        style_window(self.win, self.app.theme, popup=True)
        if self.visible():
            self.render()

    def render(self):
        p, f, cv = self.app.theme, ui.f, self.cv
        cv.delete("all")
        cv.configure(bg=p.bg)
        W = px(self.WIDTH)
        pad = px(16)
        self.zones = []
        tasks = self.app.store.today_tasks()
        left = [t for t in tasks if not t.done]
        y = px(12)
        hh = px(30)
        cv.create_text(pad, y + hh / 2 - vc(f.bold), text="LockIN", font=f.bold, fill=p.accent, anchor="w")
        cv.create_text(pad + f.bold.measure("LockIN") + px(10), y + hh / 2 - vc(f.small),
                       text=f"{len(tasks) - len(left)}/{len(tasks)} done" if tasks else "", font=f.small,
                       fill=p.muted, anchor="w")
        x = W - pad + px(6)
        for key, glyph, alt in (("close", "", "✕"), ("open", "", "↗")):
            bx0 = x - hh
            if self.hover == key:
                rrect(cv, bx0, y, x, y + hh, px(8), p.surf2, p.bg)
            cv.create_text(bx0 + hh / 2, y + hh / 2, text=glyph if f.icon else alt,
                           font=(f.icon.actual("family"), 9) if f.icon else f.small_b,
                           fill=p.text if self.hover == key else p.muted)
            self.zones.append((bx0, y, x, y + hh, key))
            x = bx0 - px(2)
        self.zones.append((0, 0, x, y + hh, "drag"))
        y += hh + px(8)
        cv.create_line(pad, y, W - pad, y, fill=p.line)
        y += px(6)
        if not left:
            cv.create_text(pad, y + px(14), text="All clear for today ✓" if tasks else "Nothing on today",
                           font=f.small_b if tasks else f.small, fill=p.ok if tasks else p.muted, anchor="w")
            y += px(30)
        rh = px(36)
        for t in left[:self.MAX]:
            key = ("task", t.id)
            hot = self.hover == key
            fill = p.surf if hot else p.bg
            if hot:
                rrect(cv, px(8), y, W - px(8), y + rh, px(8), fill, p.bg)
            size = px(18)
            ring = p.pri(t.priority)
            cv.create_image(pad + size / 2, y + rh / 2,
                            image=ui.art.ring(size, ring, fill, max(1.4, ui.S * 1.7), mix(ring, fill, .45) if hot else None))
            right = W - pad
            if t.time:
                cv.create_text(right, y + rh / 2 - vc(f.small), text=t.time, font=f.small, fill=p.muted, anchor="e")
                right -= f.small.measure(t.time) + px(10)
            tx = pad + size + px(10)
            cv.create_text(tx, y + rh / 2 - vc(f.small), text=clip(t.title, f.small, right - tx), font=f.small,
                           fill=p.text, anchor="w")
            self.zones.append((0, y, W, y + rh, key))
            y += rh
        if len(left) > self.MAX:
            cv.create_text(pad, y + px(12), text=f"+{len(left) - self.MAX} more · open LockIN to see them",
                           font=f.small, fill=p.muted, anchor="w")
            y += px(26)
        y += px(10)
        cv.configure(width=W, height=y)
        self.win.geometry(f"{W}x{y}+{self.pos[0]}+{self.pos[1]}")

    def _zone(self, y, x=0):
        for x0, y0, x1, y1, key in self.zones:
            if x0 <= x < x1 and y0 <= y < y1:
                return key
        return None

    def _motion(self, e):
        if not self._drag:
            self._set_hover(self._zone(e.y, e.x))

    def _set_hover(self, key):
        key = None if key == "drag" else key
        if key != self.hover:
            self.hover = key
            self.cv.configure(cursor="hand2" if key else "fleur")
            self.render()

    def _press(self, e):
        self._moved = False
        if self._zone(e.y, e.x) == "drag":
            self._drag = (e.x_root - self.win.winfo_x(), e.y_root - self.win.winfo_y())

    def _drag_move(self, e):
        if self._drag:
            self._moved = True
            self.pos = [e.x_root - self._drag[0], e.y_root - self._drag[1]]
            self.win.geometry(f"+{self.pos[0]}+{self.pos[1]}")

    def _release(self, e):
        if self._drag:
            self._drag = None
            if self._moved:
                self.app.set_setting("widget_pos", self.pos)
            return
        key = self._zone(e.y, e.x)
        if key == "close":
            self.hide()
        elif key == "open":
            self.app.show_main()
        elif isinstance(key, tuple):
            t = next((t for t in self.app.store.tasks if t.id == key[1]), None)
            if t:
                self.app.toggle(t)

    def hide(self):
        self.win.withdraw()
        self.app.widget_closed()


# ═════════════════════════ OS helpers ═════════════════════════

def dpi_aware():
    """Draw at the screen's real resolution instead of being stretched (blurry) by Windows."""
    if not IS_WIN:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per monitor
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass
    try:  # its own taskbar button and icon, not Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("LockIN.Desktop")
    except (AttributeError, OSError):
        pass


class WheelHook:
    """The mouse wheel / touchpad, step by step.

    Tk 8.6 on Windows only reports the wheel in whole notches (delta 120): the small steps a touchpad or a
    free-spinning wheel sends are held back until they add up to a notch, so slow scrolling stalls and then
    jumps. This hook reads each WM_MOUSEWHEEL as it's taken off the queue, keeps its delta for the app to
    use, and hides the message from Tk."""

    def __init__(self):
        self.pending = 0
        self.hook = None
        if not IS_WIN:
            return
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            hookproc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t)
            user32.SetWindowsHookExW.restype = ctypes.c_void_p
            user32.SetWindowsHookExW.argtypes = [ctypes.c_int, hookproc, ctypes.c_void_p, ctypes.c_ulong]
            user32.CallNextHookEx.restype = ctypes.c_ssize_t
            user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t]

            class MSG(ctypes.Structure):
                _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint), ("wParam", ctypes.c_size_t),
                            ("lParam", ctypes.c_ssize_t), ("time", ctypes.c_ulong), ("x", ctypes.c_long),
                            ("y", ctypes.c_long)]

            def proc(code, wparam, lparam):
                try:
                    if code >= 0 and wparam == 1:  # HC_ACTION, PM_REMOVE: the message is being handled now
                        m = MSG.from_address(lparam)
                        if m.message == 0x020A:  # WM_MOUSEWHEEL
                            self.pending += ctypes.c_short((m.wParam >> 16) & 0xFFFF).value
                            m.message = 0  # WM_NULL: Tk doesn't get it
                except Exception:  # noqa: BLE001 - never let an error escape into Windows
                    pass
                return user32.CallNextHookEx(None, code, wparam, lparam)

            self._proc = hookproc(proc)  # kept alive as long as the hook
            # WH_GETMESSAGE, for this (the UI) thread only
            self.hook = user32.SetWindowsHookExW(3, self._proc, None, ctypes.windll.kernel32.GetCurrentThreadId())
        except (AttributeError, OSError):
            self.hook = None

    def take(self) -> int:
        d, self.pending = self.pending, 0
        return d


def system_dark() -> bool:
    if not IS_WIN:
        return True
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return True


def _colorref(h: str) -> int:
    r, g, b = rgb(h)
    return r | (g << 8) | (b << 16)


def style_window(win: tk.Misc, p: Pal, popup=False):
    """Title bar in the app's colours (dark or light, matching), rounded corners for the popups (Windows 11)."""
    if not IS_WIN:
        return
    try:
        win.update_idletasks()
        hwnd = int(win.wm_frame(), 16)
        dwm = ctypes.windll.dwmapi

        def attr(n, v):
            val = ctypes.c_int(v)
            return dwm.DwmSetWindowAttribute(hwnd, n, ctypes.byref(val), ctypes.sizeof(val))

        if popup:
            attr(33, 2)  # DWMWA_WINDOW_CORNER_PREFERENCE: round
        else:
            if attr(20, 1 if p.dark else 0) != 0:  # DWMWA_USE_IMMERSIVE_DARK_MODE
                attr(19, 1 if p.dark else 0)       # (its number before Windows 10 20H1)
            attr(35, _colorref(p.bg))    # caption colour (Windows 11)
            attr(36, _colorref(p.text))  # caption text
        attr(34, _colorref(p.line))      # border
        # SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED: repaint the frame now
        ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x37)
    except (AttributeError, OSError, ValueError, tk.TclError):
        pass


class SingleInstance:
    """One LockIN at a time. A second start hands its request ("show" / "widget") to the running one."""

    def __init__(self):
        folder = default_data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        self.file = folder / "instance.port"
        self.q: queue.Queue[str] = queue.Queue()
        self.sock: socket.socket | None = None
        self.mutex = None
        self.name = "Local\\LockIN-" + hashlib.sha1(str(folder.resolve()).lower().encode()).hexdigest()[:16]

    def hand_off(self, cmd: str) -> bool:
        """True if another LockIN is running and took the request: this one should exit."""
        if IS_WIN:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.restype = ctypes.c_void_p
            self.mutex = k32.CreateMutexW(None, False, self.name)
            if ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS: no, we're the first
                return False
            for _ in range(20):  # it may still be starting up
                if self._send(cmd):
                    return True
                time.sleep(0.25)
            return False
        return self._send(cmd)

    def _send(self, cmd: str) -> bool:
        try:
            port = int(self.file.read_text().strip())
        except (OSError, ValueError):
            return False
        try:
            if IS_WIN:
                ctypes.windll.user32.AllowSetForegroundWindow(-1)  # let it come to the front
            with socket.create_connection(("127.0.0.1", port), timeout=1) as s:
                s.sendall(f"LOCKIN {cmd}\n".encode())
                return s.recv(8).startswith(b"OK")
        except OSError:
            return False

    def serve(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(("127.0.0.1", 0))
            s.listen(4)
            self.sock = s
            self.file.write_text(str(s.getsockname()[1]))
            threading.Thread(target=self._loop, daemon=True).start()
        except OSError:
            self.sock = None

    def _loop(self):
        while self.sock:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            with c:
                try:
                    c.settimeout(1)
                    data = c.recv(64)
                    if data.startswith(b"LOCKIN "):
                        cmd = data[7:].strip().decode(errors="ignore")
                        if cmd in ("show", "widget"):
                            self.q.put(cmd)
                            c.sendall(b"OK")
                except OSError:
                    pass

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None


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
            subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                             env={**os.environ, "LOCKIN_TOAST": xml},
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            subprocess.Popen(["notify-send", "-a", "LockIN", "--", title, body])
    except OSError:
        pass  # the in-app popup is still shown


def main():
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
