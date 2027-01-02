"""A full disk, or a data folder Kotoba can't write to, said in plain words
(#243, #244).

When the disk holding Kotoba's data folder fills up, every write that needs
room fails with ENOSPC (or EDQUOT, over a quota). That is nobody's fault in
Kotoba: not the engine's, not the part's. This module

- tells such an error from others (`is_disk_full`), also when ffmpeg is the
  one that couldn't write and only its stderr says so;
- remembers that the disk is full (`report_full`), until a part's audio is
  saved again (`report_ok`), and tells its listeners when that changes, so
  the player and the Queue page hear of it from the `generation.queue`
  event (wired in `app/startup.py`);
- gives the text the user sees (`describe`), with the space that is free.

A data folder Kotoba can't write to (a read-only mount, a disk Linux
remounted read-only after an error, another user's folder: #244) goes the
same way, as `kind="not_writable"`: `is_not_writable`, `report_not_writable`,
and `check_writable` at start.

Writes that fail are retried by whoever made them (the scheduler waits
`STORAGE_RETRY_S` and tries again), so preparing goes on by itself once
there is room. A disk-full state nobody has seen again for `STALE_S` reads
as cleared: nothing writing means nothing is waiting on room."""

from __future__ import annotations

import errno
import logging
import os
import shutil
import sqlite3
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from app.config import get_data_dir, get_docs_dir
from app.models import DiskFull
from app.services import audio_locations

if TYPE_CHECKING:
    from app.db import Database

Kind = Literal["full", "not_writable"]

_log = logging.getLogger(__name__)

DISK_FULL_ERRNOS = frozenset({errno.ENOSPC, errno.EDQUOT})
# What ffmpeg (or another program) writes to stderr when it couldn't write.
_STDERR_MARKERS = (
    "No space left on device",
    "Disk quota exceeded",
    "Not enough space on the disk",  # Windows
)

NOT_WRITABLE_ERRNOS = frozenset({errno.EROFS, errno.EACCES, errno.EPERM})
# SQLite's own words (`sqlite3.OperationalError` carries no errno).
_SQLITE_FULL = ("database or disk is full",)
_SQLITE_READONLY = ("attempt to write a readonly database",)

GOAL = "for Kotoba to go on preparing audio"
MESSAGE = f"The disk is full: free some space {GOAL}"

# A full disk not seen again for this long reads as cleared (see the module
# docstring). The scheduler sees it again every `STORAGE_RETRY_S` while
# parts are waiting, well within this.
STALE_S = 120.0


def is_disk_full(exc: BaseException | None) -> bool:
    """True when `exc`, or an exception it was raised from, is a write that
    failed for want of room."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, OSError) and exc.errno in DISK_FULL_ERRNOS:
            return True
        if isinstance(exc, RuntimeError) and any(m in str(exc) for m in _STDERR_MARKERS):
            return True
        if isinstance(exc, sqlite3.OperationalError) and any(m in str(exc) for m in _SQLITE_FULL):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def is_not_writable(exc: BaseException | None) -> bool:
    """True when `exc`, or an exception it was raised from, is a write that
    failed because the place can't be written to: a read-only disk or
    database, or a folder that isn't Kotoba's to write."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, OSError) and exc.errno in NOT_WRITABLE_ERRNOS:
            return True
        if isinstance(exc, sqlite3.OperationalError) and any(m in str(exc) for m in _SQLITE_READONLY):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def is_storage_error(exc: BaseException | None) -> bool:
    """A write that failed because of where it writes, not what: nobody's
    fault in Kotoba, and every other write would fail the same way."""
    return is_disk_full(exc) or is_not_writable(exc)


def disk_full_error(stderr: str) -> OSError | None:
    """An ENOSPC `OSError` when a program's `stderr` says the disk is full,
    else None: for the ffmpeg helpers, so a full disk reads the same
    whichever process hit it."""
    if any(m in stderr for m in _STDERR_MARKERS):
        return OSError(errno.ENOSPC, f"No space left on device: {stderr.strip()[-300:]}")
    return None


def free_bytes(folder: Path | None = None) -> int | None:
    """Free space on `folder`'s disk, else on the one that was written to last
    without success (the data folder's, or another storage location's), or None
    if unknown."""
    path: Path = folder or _state.folder or get_docs_dir()
    while not path.exists() and path.parent != path:
        path = path.parent
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def _size(n: int) -> str:
    if n >= 1024**3:
        return f"{n / 1024**3:.1f} GB"
    return f"{max(n // 1024**2, 0)} MB"


def describe(
    free: int | None = None, kind: Kind = "full", folder: Path | None = None, then: str = GOAL
) -> str:
    """The text the user sees, with the free space when it is known. `folder`:
    where, if it isn't about the last failure."""
    place = folder or _state.folder
    drive = audio_locations.location_at(Path(os.path.realpath(place))) if place else None
    if kind == "not_writable":
        where = f"{drive.name} ({drive.path})" if drive else f"its data folder ({get_data_dir()})"
        return (
            f"Kotoba can't write to {where}: the disk may be read-only, "
            "or the folder may belong to another user. Check the disk or the folder's owner."
        )
    if free is None:
        free = free_bytes(folder)
    message = f"{drive.name if drive else 'The disk'} is full: free some space {then}"
    return message if free is None else f"{message} ({_size(free)} free)."


def describe_at(exc: BaseException, folder: Path, then: str) -> str:
    """`describe` for a storage error of something that writes to `folder`."""
    return describe(kind="full" if is_disk_full(exc) else "not_writable", folder=folder, then=then)


def _location(folder: Path | None) -> str | None:
    """The id of the storage location a problem there is about: other books go
    on. None: it is about everything."""
    if not audio_locations.state().locations or folder is None:
        return None
    if drive := audio_locations.location_at(folder):
        return drive.id
    own = folder.is_relative_to(os.path.realpath(get_data_dir()))
    return audio_locations.INTERNAL if own else ""  # "": of a drive that was removed


class _State:
    since: float | None = None  # monotonic time it was first seen
    last_seen: float = 0.0
    kind: Kind = "full"
    folder: Path | None = None


_states: dict[str | None, _State] = {}  # by `_location`
_state = _State()  # the last one seen
_listeners: list[Callable[[], Awaitable[object]]] = []


def reset() -> None:
    """Forgets the state and the listeners (each app lifespan starts fresh)."""
    global _state
    _state = _State()
    _states.clear()
    _listeners.clear()


def add_listener(listener: Callable[[], Awaitable[object]]) -> None:
    """`listener()` is awaited whenever the disk becomes full, or has room
    again."""
    _listeners.append(listener)


async def _notify() -> None:
    for listener in list(_listeners):
        try:
            await listener()
        except Exception:  # noqa: BLE001 - a listener must not break a write's error path
            _log.exception("disk-space listener failed")


def _current(state: _State) -> bool:
    return state.since is not None and time.monotonic() - state.last_seen <= STALE_S


def is_full() -> bool:
    """Whether a storage problem (either kind) is current."""
    return any(map(_current, _states.values()))


async def _report(kind: Kind, folder: Path | None) -> None:
    global _state
    _state = state = _states.setdefault(_location(folder), _State())
    changed = not _current(state) or state.kind != kind
    now = time.monotonic()
    if state.since is None or changed:
        state.since = now
    state.last_seen, state.kind, state.folder = now, kind, folder
    if changed:
        if kind == "full":
            _log.warning("%s", describe())
        else:
            _log.error("%s", describe(kind=kind))
        await _notify()


async def report_full() -> None:
    """A write just failed for want of room."""
    await _report("full", None)


async def report_not_writable() -> None:
    """A write just failed: the data folder (or the database) can't be
    written to."""
    await _report("not_writable", None)


async def report_storage_error(exc: BaseException) -> bool:
    """Reports `exc` if it is a storage error; says whether it was."""
    if not is_storage_error(exc):
        return False
    folder = getattr(exc, "folder", None)
    # Of the drive itself: the book can be moved meanwhile.
    await _report(
        "full" if is_disk_full(exc) else "not_writable", Path(os.path.realpath(folder)) if folder else None
    )
    return True


def _same_disk(a: Path, b: Path) -> bool:
    try:
        return a.stat().st_dev == b.stat().st_dev
    except OSError:
        return True  # can't tell


async def report_ok(folder: Path | None = None) -> None:
    """Audio was saved (in `folder`): there is room again, and the folder can
    be written. Cheap when nothing was wrong. Another drive than the full one
    says nothing about that."""
    was = is_full()
    for state in _states.values():
        if folder is None or state.folder is None or _same_disk(folder, state.folder):
            state.since = None
    if was and not is_full():
        _log.info("Kotoba can save audio again; preparing goes on")
    if was:
        await _notify()


class _Probe(Exception):
    """Rolls the start check's test write back."""


async def check_writable(db: Database, data_dir: Path | None = None) -> str | None:
    """At start (#244): can Kotoba write to its data folder and its
    database? A read-only folder used to go unnoticed until every write
    failed. Returns what went wrong (and reports it), or None. Writes a
    file (removed again) and the database's own `user_version`, unchanged
    and rolled back."""
    data_dir = data_dir or get_data_dir()
    probe = data_dir / f".write-test-{uuid.uuid4().hex}"
    try:
        probe.write_bytes(b"")
        probe.unlink()
        async with db.transaction() as tx:
            rows = await tx.execute_fetchall("PRAGMA user_version")
            await tx.execute(f"PRAGMA user_version = {int(rows[0][0])}")
            raise _Probe
    except _Probe:
        return None
    except (OSError, sqlite3.Error) as exc:
        if not is_storage_error(exc):
            raise
        await report_storage_error(exc)
        return f"{describe(kind='full' if is_disk_full(exc) else 'not_writable')} ({exc})"


def _told(state: _State) -> DiskFull:
    folder = state.folder or get_docs_dir()
    free = free_bytes(folder) if state.kind == "full" else None
    return DiskFull(kind=state.kind, message=describe(free, state.kind, folder), free_bytes=free)


def problems() -> dict[str | None, DiskFull]:
    """By storage location; None: about everything."""
    return {at: _told(state) for at, state in _states.items() if _current(state)}


def current() -> DiskFull | None:
    """What to tell the user, or None."""
    return next(iter(problems().values()), None)
