"""Tiny helper shared by routers that need to fire-and-forget a coroutine
(tracked on `app.state.background_tasks` so the lifespan can cancel it
cleanly on shutdown) without making the request wait for it.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import Request

logger = logging.getLogger(__name__)


def track_background(request: Request, coro) -> None:
    task = asyncio.create_task(coro)
    tasks: set = request.app.state.background_tasks
    tasks.add(task)
    task.add_done_callback(tasks.discard)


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
    engines_mgr = request.app.state.engines
    track_background(request, _swallow(engines_mgr.acquire(engine_id), f"acquire({engine_id!r})"))
