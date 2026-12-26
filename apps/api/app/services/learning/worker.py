"""One heavy job at a time in a process of its own.

Matching two books loads a 500 MB model and translating one a 3 GB model.
A process that ends with the job gives that memory back, can be stopped
halfway (a thread can't), and leaves the api's event loop alone.
"""

from __future__ import annotations

import asyncio
import errno
import multiprocessing
import os
import socket
import sys
import traceback
from collections.abc import Awaitable, Callable
from typing import Any

from app.services.child_process import exit_with_parent

_NICE = 5


class JobFailed(RuntimeError):
    """The job raised; the message is what it said."""


_OFFLINE = (socket.gaierror, ConnectionError, TimeoutError)


def failure_text(exc: BaseException) -> str:
    """What went wrong, for the user. Download libraries wrap the cause, and
    what the system says ("[Errno -2] Name or service not known") helps nobody."""
    import httpx

    seen: BaseException | None = exc
    for _ in range(20):
        if seen is None:
            break
        if isinstance(seen, (*_OFFLINE, httpx.TransportError)):
            return "No internet connection, or the site is down"
        if isinstance(seen, OSError) and seen.errno == errno.ENOSPC:
            return "The disk is full"
        seen = seen.__cause__ or seen.__context__
    return str(exc) or type(exc).__name__


def _main(conn: Any, fn: Callable[..., Any], args: tuple) -> None:
    exit_with_parent()
    if sys.platform != "win32":
        os.nice(_NICE)  # the voice being listened to comes first
    try:
        conn.send(("done", fn(*args, lambda *event: conn.send(("event", event)))))
    except BaseException as exc:  # noqa: BLE001 -- reported to the api
        traceback.print_exc()
        conn.send(("failed", failure_text(exc)))
    finally:
        conn.close()


async def run(fn: Callable[..., Any], *args: Any, on_event: Callable[..., Awaitable[None]] | None = None) -> Any:
    """Runs `fn(*args, report)` in a new process and returns what it returns.
    What it passes to `report(...)` goes to `on_event(...)` here. Cancelling
    this ends the process."""
    ctx = multiprocessing.get_context("spawn")
    ours, theirs = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_main, args=(theirs, fn, args), daemon=True)
    starting = asyncio.create_task(asyncio.to_thread(process.start))
    try:
        await asyncio.shield(starting)
    except asyncio.CancelledError:
        await starting  # the thread goes on: nobody would stop its process
        theirs.close()
        process.terminate()
        await asyncio.to_thread(process.join, 5)
        raise
    theirs.close()
    try:
        while True:
            try:
                kind, value = await asyncio.to_thread(ours.recv)
            except EOFError:
                raise JobFailed("it stopped unexpectedly (out of memory?)") from None
            if kind == "done":
                return value
            if kind == "failed":
                raise JobFailed(value)
            if on_event is not None:
                await on_event(*value)
    finally:
        # Also wakes a `recv` that a cancelled wait left behind: its pipe ends.
        if process.is_alive():
            process.terminate()
        await asyncio.shield(asyncio.to_thread(process.join, 5))
