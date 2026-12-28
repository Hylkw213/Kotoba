"""Every filesystem call on the library folder, off the event loop and with
a timeout (#251).

The library folder can be on a network share. One that stops answering
(Wi-Fi gone, NAS asleep, a hard NFS/SMB mount) blocks a `stat()` in the
kernel for as long as it likes, and a call like that on the event loop
froze the whole api, `/api/health` too, so Kotoba couldn't even start.

`run` runs a blocking function in a thread of its own and gives up with
`LibraryUnreachable` when it makes no progress for `STALL_TIMEOUT_S`. A
long job (a scan, copying a big book) passes `progress=True` and calls the
`progress()` it is given now and then, so only a stall counts, not its
length. Errors that mean the share has dropped (ENOTCONN, EIO, ...) become
`LibraryUnreachable` as well, the same plain message instead of a 500.

A thread stuck in the kernel can't be stopped: it is a daemon thread, so it
never holds up the api's exit, and it ends by itself when the share answers
again. At most `MAX_STUCK` are left waiting like that; past that `run`
fails at once without starting another.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app import config
from app.db import Reads
from app.services import library_scan
from app.services.library_scan import LibraryUnreachable

_log = logging.getLogger(__name__)

# No sign of life for this long and the folder counts as not answering. A
# share that is merely slow (tens of ms a stat) is far from it.
STALL_TIMEOUT_S = 30.0
# Calls left stuck in the kernel before `run` stops starting new ones.
MAX_STUCK = 4

# errno values that mean the share is gone, not that one file is bad.
_UNREACHABLE_ERRNOS = {
    getattr(errno, name)
    for name in (
        "ENOTCONN",
        "EIO",
        "ESTALE",
        "EHOSTDOWN",
        "EHOSTUNREACH",
        "ETIMEDOUT",
        "ENETDOWN",
        "ENETUNREACH",
        "ENETRESET",
        "ECONNABORTED",
        "ECONNRESET",
        "ECONNREFUSED",
        "ENOLINK",
        "ECOMM",
        "EREMOTEIO",
    )
    if hasattr(errno, name)
}
# The same on Windows (`OSError.winerror`): ERROR_BAD_NETPATH,
# ERROR_UNEXP_NET_ERR, ERROR_NETNAME_DELETED, ERROR_BAD_NET_NAME,
# ERROR_SEM_TIMEOUT, ERROR_NETWORK_UNREACHABLE, ERROR_HOST_UNREACHABLE.
_UNREACHABLE_WINERRORS = {53, 59, 64, 67, 121, 1231, 1232}

_stuck = 0
_stuck_lock = threading.Lock()


def is_unreachable_error(exc: BaseException) -> bool:
    """True for an OSError that says the share is gone."""
    if not isinstance(exc, OSError):
        return False
    return exc.errno in _UNREACHABLE_ERRNOS or getattr(exc, "winerror", None) in _UNREACHABLE_WINERRORS


def stuck_calls() -> int:
    """How many calls on the folder are still waiting in the kernel."""
    return _stuck


class Progress:
    """Handed to a long job: call it to show it is still getting on."""

    def __init__(self) -> None:
        self.last = time.monotonic()

    def __call__(self) -> None:
        self.last = time.monotonic()


async def run(folder: Path | str, fn: Callable[..., Any], *args: Any, progress: bool = False) -> Any:
    """`fn(*args)` (with `progress=<Progress>` when `progress`) in a thread.
    Raises `LibraryUnreachable` naming `folder` when it stalls for
    `STALL_TIMEOUT_S` or fails with an error of a dropped share; any other
    exception of `fn` is raised as is."""
    global _stuck
    timeout = STALL_TIMEOUT_S
    with _stuck_lock:
        if _stuck >= MAX_STUCK:
            raise LibraryUnreachable(folder)
    loop = asyncio.get_running_loop()
    done: asyncio.Future[None] = loop.create_future()
    ticker = Progress()
    # Shared with the thread, under `_stuck_lock`.
    state: dict[str, Any] = {"finished": False, "abandoned": False, "ok": False, "value": None}

    def wake() -> None:
        if not done.done():
            done.set_result(None)

    def work() -> None:
        global _stuck
        try:
            value = fn(*args, progress=ticker) if progress else fn(*args)
            ok = True
        except BaseException as exc:  # handed to the caller below
            value, ok = exc, False
        with _stuck_lock:
            state.update(finished=True, ok=ok, value=value)
            if state["abandoned"]:
                _stuck -= 1
                _log.info("a call on the library folder %s answered after all", folder)
                return
        try:
            loop.call_soon_threadsafe(wake)
        except RuntimeError:
            pass  # the loop is closed: nobody is waiting any more

    threading.Thread(target=work, name="library-io", daemon=True).start()

    try:
        while not done.done():
            left = ticker.last + timeout - time.monotonic()
            if left <= 0:
                break
            await asyncio.wait({done}, timeout=left)
    finally:
        with _stuck_lock:
            if not state["finished"]:
                # Timed out, or the caller was cancelled: leave it behind.
                state["abandoned"] = True
                _stuck += 1
        finished = state["finished"]
    if not finished:
        _log.warning("the library folder %s isn't answering (no progress for %.0f s)", folder, timeout)
        raise LibraryUnreachable(folder)
    value = state["value"]
    if state["ok"]:
        return value
    if is_unreachable_error(value):
        raise LibraryUnreachable(folder) from value
    raise value


async def resolve_configured_library(db: Reads) -> Path:
    """Fetches `settings.library_folder_path` (id=1) and resolves it
    against the host's home directory -- the same "not configured"/
    `LibraryScanError` semantics `routers/library.py` and `routers/
    settings.py` have always used."""
    cur = await db.execute("SELECT library_folder_path FROM settings WHERE id = 1")
    row = await cur.fetchone()
    configured_path = row["library_folder_path"] if row else None
    if not configured_path:
        raise library_scan.LibraryScanError(
            "Library folder path is not configured -- set it in Settings first"
        )
    return await run(
        configured_path, library_scan.resolve_library_path, configured_path, config.get_host_home_dir()
    )
