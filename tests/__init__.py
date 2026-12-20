"""All of LockIN's tests. Run from the repo's folder: python3 -m unittest
One file: python3 -m unittest tests.test_lockin_core"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHARED = ROOT / "shared"
sys.path[:0] = [str(SHARED), str(ROOT / "terminal")]
