"""Completion bookkeeping for queued documents: has every chunk landed, and
who gets told when it has."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

import aiosqlite

from app.services import audio_store

logger = logging.getLogger(__name__)


async def doc_fully_synthesized(
    db: aiosqlite.Connection,
    chunks: list[dict[str, Any]],
    doc_id: str,
    engine_id: str,
    voice_id: str,
) -> bool:
    """Whether every chunk in `chunks` (the document's cached chunk list)
    has landed `ready`/`degraded` for `(engine_id, voice_id)` at
    `audio_store.BASE_SPEED`. Base-speed readiness is the right check
    regardless of the doc's configured playback speed: only base-speed jobs
    are ever scheduled.

    Deliberately not `audio_store.synthesis_summary`: that re-parses
    `chunks.json` from disk, and this runs after EVERY completed chunk of a
    queued doc (thousands of times for a large book). It uses the caller's
    cached chunk list plus one indexed `chunk_audio` query."""
    if not chunks:
        return True
    # Fast path: one indexed COUNT. Rows for chunk ids that no longer exist
    # in `chunks.json` (re-extraction keeps them) are counted too, so a
    # count BELOW the chunk total proves "not done", while a count at or
    # above it must be confirmed against the actual chunk ids.
    cur = await db.execute(
        "SELECT COUNT(*) FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? "
        "AND status IN ('ready','degraded')",
        (doc_id, engine_id, voice_id, audio_store.BASE_SPEED),
    )
    (done,) = await cur.fetchone()
    if done < len(chunks):
        return False
    cur = await db.execute(
        "SELECT chunk_id FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? "
        "AND status IN ('ready','degraded')",
        (doc_id, engine_id, voice_id, audio_store.BASE_SPEED),
    )
    done_ids = {row["chunk_id"] for row in await cur.fetchall()}
    return all(c["id"] in done_ids for c in chunks)


async def doc_settled_with_failures(
    db: aiosqlite.Connection,
    chunks: list[dict[str, Any]],
    doc_id: str,
    engine_id: str,
    voice_id: str,
) -> bool:
    """True when every chunk is `ready`/`degraded`/`failed` and at least one
    is `failed`: nothing is left for the scheduler to do, yet the document
    can never complete on its own. Such a queued book is shown as "failed"
    by the generation queue and must not hold an engine claim or count as
    demand for the engine pool."""
    if not chunks:
        return False
    cur = await db.execute(
        "SELECT chunk_id, status FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? "
        "AND status IN ('ready','degraded','failed')",
        (doc_id, engine_id, voice_id, audio_store.BASE_SPEED),
    )
    status = {row["chunk_id"]: row["status"] for row in await cur.fetchall()}
    if not all(c["id"] in status for c in chunks):
        return False
    return any(status[c["id"]] == "failed" for c in chunks)


class CompletionListeners:
    """Callbacks awaited when a queued document finishes. A plain callback
    list so the scheduler never imports `services/generation.py` (which
    owns the `FastAPI` app and acts on completion)."""

    def __init__(self) -> None:
        self._listeners: list[Callable[[str], Awaitable[None]]] = []

    def add(self, cb: Callable[[str], Awaitable[None]]) -> None:
        self._listeners.append(cb)

    async def notify(self, doc_id: str) -> None:
        """Awaits every listener for `doc_id`. A listener raising is logged,
        not propagated: it must not stop the job's own bookkeeping or any
        other listener."""
        for cb in self._listeners:
            try:
                await cb(doc_id)
            except Exception:
                logger.exception("generation-queue completion listener failed for doc %s", doc_id)
