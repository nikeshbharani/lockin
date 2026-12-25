"""LockIN's values: what tasks, routines and goals are made of, checked and cleaned. Used by lockin_core.py and
lockin_goals.py."""
from __future__ import annotations

import re
import unicodedata
import uuid
from datetime import date, datetime

from lockin_dates import parse_time

PRIORITIES = {1: "High", 2: "Medium", 3: "Low"}


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


# The database can be edited by hand: values that don't make sense get a default
# when loaded, instead of crashing the board later
def _iso_date(v, default: str | None) -> str | None:
    try:
        return date.fromisoformat(v).isoformat()
    except (TypeError, ValueError):
        return default


def _hhmm(v) -> str | None:
    try:
        return parse_time(v) if isinstance(v, str) else None
    except ValueError:
        return None


def _priority(v) -> int:
    if isinstance(v, str):
        v = {"high": 1, "medium": 2, "med": 2, "low": 3}.get(v.strip().lower(), v)
    try:
        return int(v) if int(v) in PRIORITIES else 2
    except (TypeError, ValueError, OverflowError):
        return 2


def _stamp(v) -> str | None:
    try:
        datetime.fromisoformat(v)
        return v
    except (TypeError, ValueError):
        return None


def clean_title(text: str) -> str:
    """A title as one line of plain text: line breaks and tabs become spaces, and terminal codes and other
    control characters go. (Pasted text and the shell can bring them; they'd garble the board.)"""
    text = _storable(text)
    if not text.isprintable():  # (emoji sequences aren't "printable" either, and come through unchanged)
        text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)             # colours, clear screen...
        text = re.sub(r"\s*[\t\n\v\f\r\x85\u2028\u2029]\s*", " ", text)
        text = "".join(ch for ch in text if unicodedata.category(ch) != "Cc")
    return text.strip()


def _named(text: str, what: str) -> str:
    title = clean_title(text)
    if not title:
        raise ValueError(f"Give the {what} a name")
    return title


def snap(x) -> dict:
    """The item's fields as a dict of its own. (dataclasses.asdict does the same, many times slower.)"""
    d = dict(vars(x))
    if "days" in d:
        d["days"] = list(d["days"])
    return d


def _storable(text: str) -> str:
    """text without the broken characters a terminal can pass on (bytes that aren't UTF-8): SQLite refuses them."""
    return text if text.isascii() else text.encode("utf-8", "replace").decode("utf-8")
