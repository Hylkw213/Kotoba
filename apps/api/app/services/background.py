"""Tiny helper shared by routers that need to fire-and-forget a coroutine
(tracked on `app.state.background_tasks` so the lifespan can cancel it
cleanly on shutdown) without making the request wait for it.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import FastAPI, Request

from app.services import shutdown
from app.services.recording_parts import ENGINE_ID as RECORDING

logger = logging.getLogger(__name__)


_started: set[asyncio.Task] = set()


def start_task(coro) -> asyncio.Task:
    """`asyncio.create_task` for work nobody waits for. The event loop itself
    only keeps a weak reference to a task, so without another one Python may
    clear it away half done."""
    task = asyncio.create_task(coro)
    _started.add(task)
    task.add_done_callback(_started.discard)
    task.add_done_callback(_log_task_failure)
    return task


def running_tasks() -> list[asyncio.Task]:
    """What `start_task` started and is not done, for the shutdown."""
    loop = asyncio.get_running_loop()  # tests run the app in a loop each
    return [t for t in _started if not t.done() and t.get_loop() is loop]


def track_background_task(app: FastAPI, coro) -> None:
    """Same fire-and-forget tracking as `track_background` below, for a
    call site that only has `app` (not a `Request`) -- e.g. `routers/
    documents.py::create_document_from_source`, called both from a request
    handler and from `services/library_sync.py`'s startup/on-demand sync,
    which has no request of its own."""
    task = asyncio.create_task(coro)
    tasks: set = app.state.background_tasks
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    task.add_done_callback(_log_task_failure)


def _log_task_failure(task: asyncio.Task) -> None:
    """Retrieves a finished background task's exception, so asyncio doesn't
    print "Task exception was never retrieved" for it. While the api shuts
    down, a task cut off mid-way (an extraction whose Manager process just
    stopped) fails as a matter of course: that's only worth a debug line."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is None:
        return
    if shutdown.is_shutting_down():
        logger.debug("background task %s ended during shutdown: %r", task.get_name(), exc)
    else:
        logger.error("background task %s failed", task.get_name(), exc_info=exc)


def track_background(request: Request, coro) -> None:
    track_background_task(request.app, coro)


async def _swallow(coro, what: str) -> None:
    try:
        await coro
    except Exception:  # noqa: BLE001 - this is a fire-and-forget background attempt
        logger.warning("background %s failed", what, exc_info=True)


def track_acquire(request: Request, engine_id: str) -> None:
    """Fires `EngineManager.acquire(engine_id)` in the background (e.g. an
    unreachable engine during local dev/tests) without turning it into an
    unhandled-task-exception warning — callers (PATCH settings, POST
    engines/{id}/load) watch `engine.status` for the outcome, not this
    call's result."""
    if engine_id == RECORDING:
        return  # nothing makes its parts when they are asked for
    engines_mgr = request.app.state.engines
    track_background(request, _swallow(engines_mgr.acquire(engine_id), f"acquire({engine_id!r})"))
