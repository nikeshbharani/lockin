"""All of LockIN's tests. Run from the repo's folder: python3 -m unittest
One file: python3 -m unittest tests.test_lockin_core"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHARED = ROOT / "shared"
sys.path[:0] = [str(SHARED), str(ROOT / "terminal")]


def close_databases():
    """Close every lockin.db a test left open. Windows can't delete a file that's open, so a test's temporary
    folder can only be removed after this (Linux doesn't mind either way)."""
    import gc
    from lockin_db import HistoryLog
    for obj in gc.get_objects():
        if isinstance(obj, HistoryLog):
            obj.close()
