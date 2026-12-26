"""LockIN for Windows, the parts that talk to Windows: reminders and notifications, the desktop widget, starting with
Windows, one LockIN at a time, window styling and high-DPI screens."""
from __future__ import annotations

import ctypes
import hashlib
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from typing import TYPE_CHECKING

from lockin_core import Task, default_data_dir, reminder_text
from lockin_widgets import Btn, Pal, clip, mix, px, rgb, rrect, ui, vc

if TYPE_CHECKING:  # (only for the type hints: the main window's file imports this one)
    from lockin_desktop import App


IS_WIN = sys.platform.startswith("win")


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
        left, late, done = self.app.store.board()
        tasks = left + done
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
        if late:
            cv.create_text(pad, y + px(12), text=f"{len(late.tasks)} long overdue", font=f.small, fill=p.high, anchor="w")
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
APP_SCRIPT = Path(__file__).resolve().with_name("lockin_desktop.pyw")  # what "Start with Windows" runs (from source)


def launch_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --widget'
    pyw = Path(sys.executable).with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else sys.executable}" "{APP_SCRIPT}" --widget'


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
