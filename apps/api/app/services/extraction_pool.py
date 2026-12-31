"""The worker processes that read books, and who gets one when.

One module-level `ProcessPoolExecutor`, shared across
requests. It is made on first use and shut down again after `POOL_IDLE_S`
without work, because every worker keeps the sentence-splitting model
loaded (about 1 GB each); see `in_use`. How many workers it gets depends
on the cores and free memory at that moment (`_choose_workers`), plus spare
ones for books the user opens (`_choose_spare`). Another program can take
that memory later, so a further worker only starts while there is still
room for it (`_room_for`); one always may. The
`Manager()` below follows the same rule: made on the first extraction
(`get_manager`; starting it spawns a whole server process), closed with the
pool. Both are
built with an explicit `multiprocessing.get_context("spawn")` instead of
the platform default (`"fork"` on Linux) -- this process is long-lived and
multi-threaded (asyncio's default executor, the progress-drain thread,
aiosqlite's connection thread, etc.), and forking a multi-threaded process
risks the forked child deadlocking if another thread held a lock (malloc
arena, logging, ...) at the exact moment of `fork()`. `"forkserver"` was
tried first (fork from a single-threaded helper instead of this process
directly), but that helper is a long-lived singleton reused for every
worker/`Manager` this process ever spawns, and it was still observed to
hang under the test suite's rapid pool-create/destroy churn -- `spawn`
has no such reused fork source, so it's the one that's actually safe.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import multiprocessing
import os
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from multiprocessing.managers import SyncManager
from typing import Any

from app.services import host_load, import_preview, shutdown
from app.services.child_process import exit_with_parent

_log = logging.getLogger(__name__)

MAX_WORKERS = 4
# Workers on top of those, only for books the user opens while all are busy.
MAX_SPARE = 2
# One worker with the sentence-splitting model loaded and a book in it
# (900 MB idle, 1.2 GB measured while extracting).
WORKER_MEMORY_BYTES = 1_200_000_000
# How long the workers stay after the last import. Long enough that books
# added one after another don't each wait for the model to load again.
POOL_IDLE_S = 180.0
# How long a worker takes to load the model: until then the memory it is going
# to use still counts as free.
WORKER_START_S = 10.0
_pool: ProcessPoolExecutor | None = None
_manager: SyncManager | None = None
# Guards the lazy `Manager()` start in `get_manager`, which runs in executor
# threads -- two extractions starting at once must not start two Managers.
_manager_lock = threading.Lock()


@dataclass(eq=False)
class _Waiting:
    doc_id: str
    turn: asyncio.Future[None]
    opened: bool = False


class _Slots:
    """`count` places, given out in order of arrival, and `extra` more that
    only go to books the user opened: those start at once, or go to the front
    when the extra places are taken too. `room(busy, starting)` says whether
    one more fits next to the `busy` ones, of which `starting` only just began;
    the first place doesn't ask. Event loop only."""

    def __init__(self, count: int, extra: int = 0, room: Callable[[int, int], bool] = lambda busy, starting: True) -> None:
        self.count = count
        self.extra = extra
        self._room = room
        self._given: list[float] = []  # when the latest places were given
        self._free = count  # above 0 while somebody waits: there was no room
        self._extra_used = 0  # only above 0 while `_free` is 0
        self._waiting: list[_Waiting] = []

    @property
    def full(self) -> bool:
        return self._free == 0

    def _take(self) -> bool:
        """Takes a free place, if there is one and room for it."""
        if self._free == 0:
            return False
        now = time.monotonic()
        self._given = [t for t in self._given if now - t < WORKER_START_S]
        busy = self.count - self._free
        if busy and not self._room(busy, len(self._given)):
            return False
        self._given.append(now)
        self._free -= 1
        return True

    def _admit(self) -> None:
        """Lets those who waited for room start, as far as there is any now."""
        while self._waiting:
            if self._waiting[0].turn.done():  # cancelled, and about to leave the line
                self._waiting.pop(0)
            elif self._take():
                self._waiting.pop(0).turn.set_result(None)
            else:
                return

    @contextlib.asynccontextmanager
    async def hold(self, doc_id: str) -> AsyncIterator[None]:
        if self._waiting or not self._take():
            entry = _Waiting(doc_id, asyncio.get_running_loop().create_future())
            self._waiting.append(entry)
            self._admit()
            try:
                await entry.turn
            except asyncio.CancelledError:
                if not entry.turn.cancelled():  # its turn had just come
                    self.release()
                elif entry in self._waiting:
                    self._waiting.remove(entry)
                raise
        try:
            yield
        finally:
            self.release()

    def release(self) -> None:
        while self._waiting:
            first = self._waiting[0]
            if not first.turn.done():  # else cancelled, and about to leave the line
                if self._extra_used and not first.opened:
                    break  # back to `count` at once before the others go on
                self._waiting.pop(0)
                first.turn.set_result(None)
                self._admit()
                return
            self._waiting.pop(0)
        if self._extra_used:
            self._extra_used -= 1
        else:
            self._free += 1

    def open(self, doc_id: str) -> None:
        """The user opened this book; nothing to do if it isn't waiting."""
        entry = next((e for e in self._waiting if e.doc_id == doc_id and not e.turn.done()), None)
        if entry is None:
            return
        self._waiting.remove(entry)
        if self._free:  # it waited for room; the user doesn't
            self._free -= 1
            entry.turn.set_result(None)
        elif self._extra_used < self.extra:
            self._extra_used += 1
            entry.turn.set_result(None)
        else:
            entry.opened = True
            self._waiting.insert(0, entry)


# Admission gate for `run_extraction`: only as many extractions as
# there are workers (the spare ones aside) are "in flight" (job row, `extracting` status, Manager queue, drain thread)
# at once; the rest wait here still marked `uploaded` (the UI shows that as
# "queued"). Without it a 60-book library sync started 60 extractions at
# once, and each one parked a `_drain_progress` thread in the *default*
# asyncio executor (20 threads on a 16-core box) for as long as it sat
# behind the 4-worker process pool -- exhausting that executor and
# stalling every other `run_in_executor(None, ...)` in the api, the
# library sync's own file copies included. Made together with the pool,
# whose size it has.
_slots: _Slots | None = None
_workers = MAX_WORKERS  # the current pool's size, without the spare ones
_spare = 0  # workers on top of those, for books the user opens
_warmed: ProcessPoolExecutor | None = None  # the pool whose spare worker was started
_warming: asyncio.Task[None] | None = None  # kept, or it could be garbage collected


class _Usage:
    """Who is using the pool, from `init_pool` to `shutdown_pool`."""

    def __init__(self) -> None:
        self.users = 0
        self.timer: asyncio.TimerHandle | None = None

    def cancel_timer(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None


_usage: _Usage | None = None


def init_pool() -> None:
    """Allows extractions; the pool itself is made by the first one."""
    global _usage
    if _usage is None:
        _usage = _Usage()


def shutdown_pool() -> None:
    global _pool, _manager, _slots, _usage, _warmed
    if _usage is not None:
        _usage.cancel_timer()
        _usage = None
    import_preview.close()
    if _pool is not None:
        _pool.shutdown(wait=False, cancel_futures=True)
        _pool = None
    if _manager is not None:
        _manager.shutdown()
        _manager = None
    _slots = _warmed = None


def _choose_workers() -> int:
    """One worker per core up to MAX_WORKERS, as long as they fit in half of
    the memory that is free now; at least one."""
    workers = min(MAX_WORKERS, os.cpu_count() or 1)
    free = host_load.available_memory()
    if free is not None:
        workers = min(workers, free // 2 // WORKER_MEMORY_BYTES)
    return max(1, workers)


def _choose_spare(workers: int) -> int:
    """How many spare workers fit next to `workers`, in three quarters of the
    memory that is free now. May be none."""
    free = host_load.available_memory()
    if free is None:
        return 1
    return max(0, min(MAX_SPARE, free * 3 // 4 // WORKER_MEMORY_BYTES - workers))


def _room_for(busy: int, starting: int) -> bool:
    """Whether another book can be read next to `busy` others: by a worker
    that is there already, or a new one that leaves room for one more."""
    if _pool is not None and len(_pool._processes or ()) > busy:
        return True
    free = host_load.available_memory()
    return free is None or free >= (starting + 2) * WORKER_MEMORY_BYTES


def start_worker() -> None:
    # Many books at once (a restored library) use every core: a voice model
    # that is loading or reading goes first.
    if hasattr(os, "nice"):
        os.nice(10)
    exit_with_parent()


def _new_pool() -> ProcessPoolExecutor:
    # It starts its processes one by one, as they are needed.
    return ProcessPoolExecutor(
        max_workers=_workers + _spare, mp_context=multiprocessing.get_context("spawn"), initializer=start_worker
    )


def _ensure_pool() -> None:
    global _pool, _slots, _workers, _spare
    if _usage is None:
        raise RuntimeError("extraction process pool not initialized")
    if _pool is None:
        _workers = _choose_workers()
        _spare = _choose_spare(_workers)
        _pool = _new_pool()
    if _slots is None:
        _slots = _Slots(_workers, _spare, _room_for)


def get_slots() -> _Slots:
    _ensure_pool()
    assert _slots is not None
    return _slots


def read_next(doc_id: str) -> None:
    """The user opened this book: a spare worker starts on it now, or if
    there is none the next free worker does. Nothing to do for a book that
    isn't waiting. Books already being read are never interrupted."""
    if _slots is not None:
        _slots.open(doc_id)


def _load_models() -> None:
    """In a worker: loads what reading a book needs, which takes many times
    longer than reading the first chapters does."""
    from textpipe import pipeline, sentences  # noqa: F401

    sentences.split_sentences("One sentence. And another one.")


def warm_spare() -> None:
    """Starts one spare worker ahead of time, once per pool. Called when a
    book has to wait: the user may open it any moment."""
    global _warmed, _warming
    pool = get_pool()
    if _spare == 0 or _warmed is pool:
        return

    async def warm() -> None:
        try:
            await run_in_pool(_load_models)
        except Exception:
            _log.warning("couldn't start the spare extraction worker", exc_info=True)

    _warmed = pool
    _warming = asyncio.create_task(warm())


def get_pool() -> ProcessPoolExecutor:
    _ensure_pool()
    assert _pool is not None
    return _pool


@contextlib.contextmanager
def in_use() -> Iterator[None]:
    """Keeps the pool while work is running or waiting for it. When the last
    user leaves, the idle countdown starts; the next one stops it. Event
    loop only, like everything that touches `_pool`."""
    usage = _usage
    if usage is None:
        raise RuntimeError("extraction process pool not initialized")
    usage.cancel_timer()
    usage.users += 1
    try:
        yield
    finally:
        usage.users -= 1
        if usage.users == 0 and usage is _usage:
            usage.timer = asyncio.get_running_loop().call_later(POOL_IDLE_S, _retire_pool, usage)


def _retire_pool(usage: _Usage) -> None:
    """Ends the idle workers and the Manager. The module forgets them first,
    with no `await` in between, so an import arriving while they close
    simply starts new ones."""
    global _pool, _slots, _manager, _warmed
    if usage is not _usage or usage.users:
        return
    usage.timer = None
    import_preview.close()
    pool, _pool, _slots, _warmed = _pool, None, None, None
    if pool is not None:
        pool.shutdown(wait=False)
    # Only busy if a cancelled extraction is still starting a Manager; then
    # that one stays until the next time.
    if _manager_lock.acquire(blocking=False):
        try:
            manager, _manager = _manager, None
        finally:
            _manager_lock.release()
        if manager is not None:  # waits for its process: not on the loop
            asyncio.get_running_loop().run_in_executor(None, manager.shutdown)


def _replace_broken_pool(broken: ProcessPoolExecutor) -> None:
    """When one worker process dies (the OOM killer; pdfium is C++ and a bad
    PDF can crash it), `concurrent.futures` marks the whole pool broken and
    every later submit fails with `BrokenProcessPool`. Swap in a fresh pool.
    Only if `broken` is still the current one: several extractions that ran
    in the same broken pool all call this, and only the first replaces it.
    Runs on the event loop with no `await`, so it can't interleave."""
    global _pool
    if _pool is not broken:
        return
    _log.warning("an extraction worker process died; starting a new process pool")
    broken.shutdown(wait=False, cancel_futures=True)
    _pool = _new_pool()


def renew_pool() -> None:
    """The next book gets new processes, with the packages that are there now
    (`later_packages`). The current ones finish what they have."""
    global _pool, _warmed
    old = _pool
    if old is None:
        return
    _pool, _warmed = _new_pool(), None
    old.shutdown(wait=False)


async def run_in_pool(fn: Any, *args: Any) -> Any:
    """`loop.run_in_executor(get_pool(), fn, *args)`, but if the pool is (or
    breaks while running it) broken, replace it and try once more. The
    second `BrokenProcessPool` propagates: then `fn` itself very likely
    killed its worker."""
    with in_use():
        return await _run_in_pool(fn, *args)


async def _run_in_pool(fn: Any, *args: Any) -> Any:
    loop = asyncio.get_running_loop()
    pool = get_pool()
    try:
        return await loop.run_in_executor(pool, fn, *args)
    except BrokenProcessPool:
        if shutdown.is_shutting_down():
            raise
        _replace_broken_pool(pool)
    pool = get_pool()
    try:
        return await loop.run_in_executor(pool, fn, *args)
    except BrokenProcessPool:
        _replace_broken_pool(pool)  # so the next book gets a working pool
        raise


def get_manager() -> SyncManager:
    """The shared Manager, started on first use (and again if its process
    died). Blocks while the Manager process spawns, so call it from an
    executor thread, not the loop."""
    global _manager
    if _usage is None:
        raise RuntimeError("extraction process pool not initialized")
    with _manager_lock:
        process = getattr(_manager, "_process", None)
        if _manager is not None and process is not None and not process.is_alive():
            _log.warning("the extraction progress Manager process died; starting a new one")
            _manager = None
        if _manager is None:
            manager = SyncManager(ctx=multiprocessing.get_context("spawn"))
            manager.start(exit_with_parent)
            _manager = manager
        return _manager
