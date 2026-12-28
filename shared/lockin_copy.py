"""Saving a copy of everything to one file, and loading one: to move to another computer, or to go back to.

A copy is an ordinary lockin.db. Loading replaces what's here, all of it or nothing: what was here is kept beside it
first, as lockin.before-load-<when>.db. The live file is written into, not swapped, so other LockINs that are open
(a board, the reminder timer) carry on with the new data.
"""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from urllib.parse import unquote

from lockin_core import Store
from lockin_db import BUSY_SECONDS, SCHEMA_VERSION, HistoryLog, StorageError, plural

NAME = re.compile(r"lockin-\d{4}-\d\d-\d\d(-\d+)?\.db")
HEADER = b"SQLite format 3\0"


class Exists(ValueError):
    """There's already a copy with that name: replace=True goes ahead."""


@dataclass
class Copy:
    path: Path
    what: str  # "12 tasks · 3 routines · 1 goal"
    last: str  # "21 Dec 2026, 09:14", or "" if it was never used


# ---------- names ----------
def new_name(folder: Path) -> Path:
    """lockin-2026-12-28.db, or lockin-2026-12-28-2.db if that's taken."""
    stem, n = f"lockin-{date.today().isoformat()}", 1
    while (p := folder / f"{stem}{f'-{n}' if n > 1 else ''}.db").exists():
        n += 1
    return p


def latest(folders: list[Path] | None = None) -> Path | None:
    """The newest copy with a name LockIN gives, in the places one is likely to be: a suggestion to load."""
    found = []
    for folder in folders or [Path.home(), Path.home() / "Downloads", Path.home() / "Documents"]:
        try:
            found += [(p.stat().st_mtime, p) for p in folder.iterdir() if NAME.fullmatch(p.name) and p.is_file()]
        except OSError:
            pass
    return max(found)[1] if found else None


def typed_path(text: str) -> Path:
    """A path as it's typed, pasted or dropped on a terminal: ~, quotes, escaped spaces and file:// all work."""
    text = text.strip()
    if len(text) > 1 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1]
    elif os.name != "nt" and "\\" in text and not Path(text).expanduser().exists():
        text = re.sub(r"\\(.)", r"\1", text)
    if text.startswith("file://"):
        text = unquote(text[7:])
    if not text or "\0" in text:
        raise ValueError("Type where the file is")
    try:
        return Path(os.path.abspath(Path(text).expanduser()))
    except RuntimeError as e:  # ~nobody
        raise ValueError(f"There's no folder {text.split('/')[0]}") from e


def short(p: Path) -> str:
    """The path with ~ for the home folder."""
    try:
        return str(Path("~") / p.relative_to(Path.home()))
    except ValueError:
        return str(p)


# ---------- reading ----------
def _summary(db: sqlite3.Connection) -> tuple[str, str]:
    live = {t: db.execute(f"SELECT count(*) FROM {t} WHERE deleted_at IS NULL{more}").fetchone()[0] for t, more in
            (("tasks", " AND off_board IS NULL"), ("routines", ""), ("goals", " AND parent_id IS NULL"))}
    what = " · ".join(plural(n, t[:-1]) for t, n in live.items() if n or t != "goals")
    # opening the app, or LockIN's own changes at midnight, don't count as using it
    row = db.execute("SELECT at FROM events WHERE entity != 'app' AND source NOT IN ('system', 'timer')"
                     " ORDER BY id DESC LIMIT 1").fetchone()
    try:
        last = f"{datetime.fromisoformat(row[0]):%-d %b %Y, %H:%M}" if os.name != "nt" else \
            f"{datetime.fromisoformat(row[0]):%#d %b %Y, %H:%M}"
    except (TypeError, ValueError):
        last = ""
    return what, last


def here(store: Store) -> Copy:
    """What's on this computer now."""
    with store.log.guard("open your tasks"):
        return Copy(store.path, *_summary(store.log.connect()))


def _is_ours(p: Path) -> bool:
    """A LockIN database, whatever its state."""
    try:
        with open(p, "rb") as f:
            if f.read(16) != HEADER:
                return False
        db = sqlite3.connect(p)
        try:
            return bool(db.execute("SELECT 1 FROM meta WHERE key = 'schema_version'").fetchone())
        finally:
            db.close()
    except (OSError, sqlite3.Error, UnicodeDecodeError):
        return False


@contextmanager
def _working_copy(store: Store, path: Path):
    """The file at `path` copied next to lockin.db, checked and brought up to this version: a HistoryLog on it.
    The file itself is only read. Raises ValueError if it can't be loaded."""
    folder = f"{path.name} is a folder: add the file's name"
    if path.is_dir():
        raise ValueError(folder)
    if not path.exists():
        raise ValueError(f"There's no file {path.name} there")
    if path.exists() and store.path.exists() and os.path.samefile(path, store.path):
        raise ValueError("That's the file LockIN is using now")
    tmp = store.path.with_name(f".lockin-load-{os.getpid()}.tmp")
    log = HistoryLog(tmp)
    try:
        try:
            with open(path, "rb") as f:
                head = f.read(16)
            if head != HEADER:
                raise ValueError("That isn't a LockIN copy")
            shutil.copyfile(path, tmp)
        except OSError as e:
            raise ValueError(f"Couldn't read it: {e.strerror}") from e
        db = sqlite3.connect(tmp)
        try:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            version = str(HistoryLog.meta(db, "schema_version")) if "meta" in tables else ""
            if not version.isdigit():
                raise ValueError("That isn't a LockIN copy")
            if int(version) > SCHEMA_VERSION:
                raise ValueError("It's from a newer LockIN: update this one first")
            if db.execute("PRAGMA integrity_check(1)").fetchone()[0] != "ok":
                raise ValueError("That file is damaged")
            db.execute("PRAGMA journal_mode = DELETE")
        except (sqlite3.Error, UnicodeDecodeError) as e:
            raise ValueError("That file is damaged") from e
        finally:
            db.close()
        try:
            with log.guard("read it"):
                log.board()  # everything a board needs can be read
                for table in ("events", "task_days"):
                    log.connect().execute(f"SELECT * FROM {table} LIMIT 1").fetchall()
        except StorageError as e:
            raise ValueError("That file is damaged") from e
        yield log
    finally:
        log.close()
        for p in (tmp, tmp.with_name(tmp.name + "-journal")):
            p.unlink(missing_ok=True)


def read_copy(store: Store, path: Path) -> Copy:
    """What's in a copy, before loading it. Raises ValueError if it can't be loaded."""
    with _working_copy(store, path) as log:
        return Copy(path, *_summary(log.connect()))


# ---------- saving and loading ----------
def save_copy(store: Store, path: Path, replace: bool = False) -> Path:
    """Copies everything to `path` (a folder: a dated file in it). Fine while LockIN is open elsewhere."""
    if path.is_dir():
        path = new_name(path)
    elif not path.suffix:
        path = path.with_name(path.name + ".db")
    if not path.parent.is_dir():
        raise ValueError(f"There's no folder {short(path.parent)}")
    if path.parent.resolve() == store.path.parent.resolve() and not NAME.fullmatch(path.name):
        raise ValueError("LockIN keeps its own files there: pick another folder")
    if path.exists():
        if not _is_ours(path):
            raise ValueError(f"{path.name} is some other file: pick another name")
        if not replace:
            raise Exists(f"{path.name} is there already")
    with store.log.guard("save the copy"):
        try:
            store.log._copy_to(path)
        except OSError as e:
            raise ValueError(f"Couldn't save it there: {e.strerror}") from e
        except sqlite3.OperationalError as e:
            if "unable to open" in str(e) or "readonly" in str(e):
                raise ValueError("Couldn't save it there: no access to that folder") from e
            raise
    return path


def load_copy(store: Store, path: Path) -> Path | None:
    """Replaces everything here with the copy at `path`, and reads it into `store`. Returns where what was here is
    kept (None: there was nothing). Raises ValueError or StorageError with nothing changed."""
    with _working_copy(store, path) as log, store.log.guard("load the copy"):
        new, now = log.connect(), store.log.connect()
        log.set_meta(new, "backup_day", date.today().isoformat())  # (the backup is made below)
        kept = None
        if any(now.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in ("tasks", "routines", "goals")):
            kept = store.path.with_name(f"lockin.before-load-{datetime.now():%Y%m%d-%H%M%S}.db")
            try:
                store.log._copy_to(kept)
            except OSError as e:
                raise StorageError(f"Couldn't keep what's here now, so nothing was loaded: {e.strerror}") from e
        end = time.monotonic() + BUSY_SECONDS

        def waiting(status, remaining, total):
            if status != 0 and time.monotonic() > end:  # (sqlite3 itself would try for ever)
                raise sqlite3.OperationalError("database is locked")
        try:
            new.backup(now, progress=waiting, sleep=0.05)
        except BaseException:
            store.log.close()  # (drops what was written so far)
            if kept:
                kept.unlink(missing_ok=True)
            raise
        store.log.close()
    store.load()
    store.record("settings", "data", "loaded")
    try:
        store.log._copy_to(store.log.backup)  # the last one was of what was here before
    except (OSError, sqlite3.Error) as e:
        store.log.report(e)
    store.refresh_day()
    return kept
