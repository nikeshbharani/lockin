"""End to end: random keys, window sizes and days. Run: python3 -m unittest tests.e2e_random

Set LOCKIN_E2E_SEED to replay a run, LOCKIN_E2E_SECONDS to make it longer."""
import os
import random
import time

from tests.terminal_driver import E2E, day_after

KEYS = (["Up", "Down", "Left", "Right", "Tab", "Enter", "Escape", "Space", "Home", "End", "PPage", "NPage", "DC",
         "F1", "C-u", "C-w", "S-Left", "S-Right", "S-Home", "S-End"] + ["BSpace"] * 6
        + list("aejkgGhhhlsurpdxy12?yy0/:7-") + list("3i34fF[]bbKJ,,,") + ["S-Up", "S-Down"] + ["é", "日"])
SIZES = [(80, 24), (200, 60), (40, 12), (20, 8), (8, 5), (5, 3)]


class RandomKeys(E2E):
    TODAY = "2026-12-14"

    def test_random_keys_never_crash_or_damage_anything(self):
        seed = int(os.environ.get("LOCKIN_E2E_SEED", random.randrange(10 ** 6)))
        rnd, day = random.Random(seed), self.TODAY
        for _ in range(4):
            self.home.lockin("add", f"task {day}")
            self.home.lockin("routine", f"routine {day}", "--daily")
            day = day_after(day, 2)
            self.home.set_day(day)
        b = self.open(cols=80)
        sent, end = [], time.time() + float(os.environ.get("LOCKIN_E2E_SECONDS", 20))
        while time.time() < end:
            if rnd.random() < 0.05:
                b.resize(*rnd.choice(SIZES))
            if rnd.random() < 0.03:
                day = day_after(day)
                self.home.set_day(day)
                sent.append(f"[day {day}]")
            keys = rnd.choices(KEYS, k=8)
            b.tmux("send-keys", "-t", b.session, *keys)
            sent += keys
            time.sleep(0.03)
            self.assertNotIn("Traceback", b.errors(), f"seed {seed}, last keys {sent[-25:]}")
            if "EXITED 0" in b.screen():  # q quit it: open it again
                b.close()
                b = self.open(cols=80)
        b.close()
        self.assertEqual(self.home.sql("PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(self.home.sql("SELECT count(*) FROM (SELECT 1 FROM task_days WHERE task_id IS NOT NULL"
                                       " GROUP BY day, task_id HAVING count(*) > 1)"), [(0,)], f"seed {seed}")
        self.assertFalse((self.home.data / "lockin_errors.log").exists(), f"seed {seed}")
