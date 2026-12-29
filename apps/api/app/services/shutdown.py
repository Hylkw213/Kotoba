"""Process-shutdown flag and child-process helpers shared by the ffmpeg
spawners (export.py, audio_store.py).

The desktop app stops the api by SIGTERM-ing its whole process group, so
children spawned normally die at the same instant as uvicorn -- before the
lifespan gets to cancel tasks -- and their callers see a spurious failure.
Children are therefore spawned with `start_new_session=True` (they don't
get the group signal) and killed/reaped explicitly when the awaiting task
is cancelled. `mark_shutting_down()` is set at the very start of lifespan
shutdown so any failure after that point is treated as an interruption.

The extraction workers do get the group signal. uvicorn first waits for open
requests before the lifespan ends, so `watch_signals()` sets the flag at the
signal itself: a worker that dies with it isn't taken for a damaged book."""
from __future__ import annotations

import asyncio
import signal
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

_shutting_down = False
_on_shutdown: set[Callable[[], object]] = set()


def mark_shutting_down() -> None:
    """Can run in a signal handler, so what it calls must be quick."""
    global _shutting_down
    _shutting_down = True
    for callback in list(_on_shutdown):
        callback()


@contextmanager
def on_shutdown(callback: Callable[[], object]) -> Iterator[None]:
    """While in it, `callback` is called when the shutdown starts (at once if
    it has started)."""
    _on_shutdown.add(callback)
    try:
        if _shutting_down:
            callback()
        yield
    finally:
        _on_shutdown.discard(callback)


def reset() -> None:
    global _shutting_down
    _shutting_down = False


def watch_signals() -> Callable[[], object]:
    """Marks the shutdown as soon as the server is told to stop, then lets its
    own handler do the rest. Returns what puts that handler back."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    previous = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        handler = signal.getsignal(sig)
        if not callable(handler) or handler is signal.default_int_handler:
            continue  # not under uvicorn

        def mark(signum, frame, handler=handler):
            mark_shutting_down()
            handler(signum, frame)

        previous[sig] = handler
        signal.signal(sig, mark)

    def restore() -> None:
        for sig, handler in previous.items():
            signal.signal(sig, handler)

    return restore


def is_shutting_down() -> bool:
    return _shutting_down


async def kill_and_reap(proc: asyncio.subprocess.Process) -> None:
    """Kill `proc` if still running and wait for it. Shielded so a second
    cancellation can't skip the reap."""
    if proc.returncode is not None:
        return
    try:
        proc.kill()
    except ProcessLookupError:
        pass
    await asyncio.shield(proc.wait())
