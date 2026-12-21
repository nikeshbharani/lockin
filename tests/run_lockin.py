"""Starts LockIN from the repo for the end-to-end tests (see terminal_driver.py). Not a test itself.

If $HOME/fakeday holds a date (2026-12-21), LockIN sees that as today; change the file while it runs to make
midnight pass. If $LOCKIN_TEST_STEPS names a file, each ↑ ↓ step is written there: where it went from, to and why.
"""
import datetime as real
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "terminal"), str(ROOT / "shared")]

import lockin  # noqa: E402
import lockin_board  # noqa: E402

with open(Path(os.environ["HOME"]) / "pids", "a") as pids:  # (so the test can wait for it to finish)
    pids.write(f"{os.getpid()}\n")

fakeday = Path(os.environ["HOME"]) / "fakeday"
if fakeday.exists():
    def offset() -> real.timedelta:
        for _ in range(50):  # (the test may be rewriting it this instant)
            text = fakeday.read_text().strip()
            if text:
                return real.date.fromisoformat(text) - real.date.today()
            time.sleep(0.01)
        return real.timedelta()

    class date(real.date):
        @classmethod
        def today(cls):
            d = real.date.today() + offset()
            return cls(d.year, d.month, d.day)

    class datetime(real.datetime):
        @classmethod
        def now(cls, tz=None):
            return real.datetime.now(tz) + offset()

    for name, module in list(sys.modules.items()):
        if name.startswith("lockin"):
            if hasattr(module, "date"):
                module.date = date
            if hasattr(module, "datetime"):
                module.datetime = datetime

steps = os.environ.get("LOCKIN_TEST_STEPS")
if steps:
    log = open(steps, "a", buffering=1)
    step = lockin_board.Arrows.step

    def logged(self, ch, i, n):
        to = step(self, ch, i, n)
        down = ch == lockin_board.curses.KEY_DOWN
        what = "round" if n and (to < i if down else to > i) else "stop" if to == i else "move"
        log.write(f"{time.monotonic():.4f} {'down' if down else 'up'} {i} {to} {n} {what}\n")
        return to

    lockin_board.Arrows.step = logged

sys.argv[0] = "lockin"
lockin.main()
