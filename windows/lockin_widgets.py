"""LockIN for Windows, the look: colours and themes, fonts, drawing, and the controls (buttons, switches, fields)."""
from __future__ import annotations

import math
import time
import tkinter as tk
import tkinter.font as tkfont
import types
from dataclasses import dataclass, fields, replace

from lockin_dates import DAY_NAMES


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

    def square(self, size, radius, fill, bg, outline=None, bw=0.0):
        """A rounded square (an Insights day), optionally ringed in another colour (the day picked)."""
        c, h = size / 2, size / 2

        def dist(x, y, inset=0.0):  # signed distance to the rounded square, shrunk by `inset`
            k = h - inset - radius
            dx, dy = max(abs(x - c) - k, 0), max(abs(y - c) - k, 0)
            inside = min(max(abs(x - c) - k, abs(y - c) - k), 0)
            return math.hypot(dx, dy) + inside - radius

        layers = [(outline, dist), (fill, lambda x, y: dist(x, y, bw))] if outline else [(fill, dist)]
        return self.raster(("square", size, radius, fill, bg, outline, bw), size, size, bg, layers)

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
