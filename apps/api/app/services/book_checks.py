"""The worker process of the one-time checks of all books (bad scans, where a
book starts, its language, how its text is spoken: `app.startup`).

In a thread they would share Python's lock with every database query, which then
takes seconds: each row waits for it. And not one of the import workers
(`extraction_pool`): when a worker dies, `concurrent.futures` fails everything
its pool was doing, so a book that kills its check would fail an import, and the
other way round.

One process, for one book at a time. It starts with the first book that needs it
and ends with the last check (`with_worker`). It never loads the sentence model,
which is most of an import worker's memory."""

from __future__ import annotations

import asyncio
import functools
import multiprocessing
from collections.abc import Awaitable, Callable
from concurrent.futures import Executor, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any, ParamSpec, TypeVar

from app.services.extraction_pool import start_worker

P = ParamSpec("P")
T = TypeVar("T")

_pool: Executor | None = None
_turn: asyncio.Lock | None = None
_users = 0


class NoAnswer(RuntimeError):
    """The worker died or couldn't start. By this book or by a lack of memory:
    nothing tells which. So nothing is stored, and the next start checks the
    book again. One that does it every time costs a process or two per start, which is
    better than a wrong answer that stays."""


def _new_pool() -> Executor:
    return ProcessPoolExecutor(
        max_workers=1, mp_context=multiprocessing.get_context("spawn"), initializer=start_worker
    )


def with_worker(check: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    """For a function that calls `run` for many books: the process stays until
    the last of those functions is done, or cancelled."""

    @functools.wraps(check)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        global _users
        _users += 1
        try:
            return await check(*args, **kwargs)
        finally:
            _users -= 1
            if _users == 0:
                _close()

    return wrapper


def _close() -> None:
    global _pool, _turn
    pool, _pool, _turn = _pool, None, None
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)


async def run(fn: Callable[..., Any], *args: Any) -> Any:
    """`fn(*args)` in the worker. Raises what it raises, or `NoAnswer`. Only
    inside a function with `with_worker`."""
    global _pool, _turn
    if _turn is None:
        _turn = asyncio.Lock()
    async with _turn:
        try:
            if _pool is None:
                _pool = _new_pool()
            pool = _pool
            work = pool.submit(fn, *args)
        except (BrokenProcessPool, OSError) as exc:  # it died since the last book, or there is no memory
            _forget(_pool)
            raise NoAnswer("no worker process for it") from exc
        try:
            return await asyncio.wrap_future(work)
        except BrokenProcessPool as exc:
            _forget(pool)
            raise NoAnswer("its worker process died") from exc


def _forget(pool: Executor | None) -> None:
    """The next book gets a new process."""
    global _pool
    if pool is not None and _pool is pool:
        _pool = None
        pool.shutdown(wait=False, cancel_futures=True)
