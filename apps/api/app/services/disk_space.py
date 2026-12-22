"""A full disk, said in plain words (#243).

When the disk holding Kotoba's data folder fills up, every write that needs
room fails with ENOSPC (or EDQUOT, over a quota). That is nobody's fault in
Kotoba: not the engine's, not the part's. This module

- tells such an error from others (`is_disk_full`), also when ffmpeg is the
  one that couldn't write and only its stderr says so;
- remembers that the disk is full (`report_full`), until a part's audio is
  saved again (`report_ok`), and tells its listeners when that changes, so
  the player and the Queue page hear of it from the `generation.queue`
  event (wired in `app/main.py`);
- gives the text the user sees (`describe`), with the space that is free.

Writes that fail are retried by whoever made them (the scheduler waits
`STORAGE_RETRY_S` and tries again), so preparing goes on by itself once
there is room. A disk-full state nobody has seen again for `STALE_S` reads
as cleared: nothing writing means nothing is waiting on room."""

from __future__ import annotations

import errno
import logging
import shutil
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from app.config import get_docs_dir
from app.models import DiskFull

_log = logging.getLogger(__name__)

DISK_FULL_ERRNOS = frozenset({errno.ENOSPC, errno.EDQUOT})
# What ffmpeg (or another program) writes to stderr when it couldn't write.
_STDERR_MARKERS = (
    "No space left on device",
    "Disk quota exceeded",
    "Not enough space on the disk",  # Windows
)

MESSAGE = "The disk is full: free some space for Kotoba to go on preparing audio"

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
        exc = exc.__cause__ or exc.__context__
    return False


def disk_full_error(stderr: str) -> OSError | None:
    """An ENOSPC `OSError` when a program's `stderr` says the disk is full,
    else None: for the ffmpeg helpers, so a full disk reads the same
    whichever process hit it."""
    if any(m in stderr for m in _STDERR_MARKERS):
        return OSError(errno.ENOSPC, f"No space left on device: {stderr.strip()[-300:]}")
    return None


def free_bytes() -> int | None:
    """Free space on the disk holding the data folder, or None if unknown."""
    path: Path = get_docs_dir()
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


def describe(free: int | None = None) -> str:
    """The text the user sees, with the free space when it is known."""
    if free is None:
        free = free_bytes()
    return MESSAGE if free is None else f"{MESSAGE} ({_size(free)} free)."


class _State:
    since: float | None = None  # monotonic time it was first seen full
    last_seen: float = 0.0


_state = _State()
_listeners: list[Callable[[], Awaitable[object]]] = []


def reset() -> None:
    """Forgets the state and the listeners (each app lifespan starts fresh)."""
    _state.since = None
    _state.last_seen = 0.0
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


def is_full() -> bool:
    return _state.since is not None and time.monotonic() - _state.last_seen <= STALE_S


async def report_full() -> None:
    """A write just failed for want of room."""
    was_full = is_full()
    now = time.monotonic()
    if _state.since is None or not was_full:
        _state.since = now
    _state.last_seen = now
    if not was_full:
        _log.warning("%s (%s free)", MESSAGE, _size(free_bytes() or 0))
        await _notify()


async def report_ok() -> None:
    """Audio was saved: there is room again. Cheap when it was never full."""
    if _state.since is None:
        return
    was_full = is_full()
    _state.since = None
    if was_full:
        _log.info("there is room on the disk again; preparing goes on")
        await _notify()


def current() -> DiskFull | None:
    """`GenerationState.disk_full`: what to tell the user, or None."""
    if not is_full():
        return None
    free = free_bytes()
    return DiskFull(message=describe(free), free_bytes=free)
