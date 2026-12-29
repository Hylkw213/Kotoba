"""Makes the audio of one part of a book directly through `EngineManager`, for
who has its own list of parts to make: an export, and parts chosen to play in
another voice (`voice_making`). What is played now, and the queue, go through
`scheduler`, which picks the parts itself."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiosqlite

from app.db import Database
from app.services import audio_store, chunk_store, mixed_voices, timings
from app.services.engines import EngineManager
from app.services.scheduler import _duration_guard_degraded
from app.services.scheduler.job_runner import _landed_from_disk

_log = logging.getLogger(__name__)


async def _check_text(doc_id: str, chunk: dict[str, Any]) -> None:
    try:
        current = await chunk_store.chunk_by_id(doc_id, chunk["id"])
    except (OSError, ValueError):
        return
    if current is None or current.get("text_hash") != chunk.get("text_hash"):
        raise audio_store.TextChanged(chunk["id"])


def is_degraded(text: str, duration_s: float) -> bool:
    """`text` must be the chunk's `normalized_text` (what's actually sent to
    the engine), not its source `text` -- number/abbreviation expansion can
    run normalized_text ~2-3x longer than the source for number-heavy
    chunks, and bounding against the shorter source text produces
    false-positive `degraded` flags. Delegates to
    `scheduler._duration_guard_degraded` (also behind
    `Scheduler._guard_degraded`) so both call sites share one guard."""
    return _duration_guard_degraded(text, duration_s)


async def make_part(
    *,
    db: Database,
    engines: EngineManager,
    doc_id: str,
    chunk: dict[str, Any],
    engine_id: str,
    voice_id: str,
    speed: float = 1.0,
    one_voice: bool = False,
) -> None:
    """`one_voice`: also when the part keeps another voice in the book; what
    is made is set aside then (`audio_store._landing_dir`). Raises
    `TextChanged` when `chunk` is not what the book says any more."""
    await _check_text(doc_id, chunk)
    chunk_id = chunk["id"]
    # Its row is about the audio it plays, which stays.
    aside = one_voice and bool(
        (await asyncio.to_thread(mixed_voices.current_mix, doc_id, (engine_id, voice_id), [chunk]))[1]
    )
    # The list of missing parts was made when the export started; the
    # generation queue may have made this one since.
    if not aside and audio_store.status(chunk, doc_id, engine_id, voice_id, speed) == "ready":
        return
    before = await audio_store.get_chunk_audio(db, doc_id, chunk_id, engine_id, voice_id, speed)
    finished = False
    try:
        if not aside:
            await audio_store.set_status(db, doc_id, chunk_id, engine_id, voice_id, speed, "synthesizing")
        silent = not audio_store.has_speakable_text(chunk["normalized_text"])
        if silent:  # e.g. a `* * *` scene break: never sent to the engine
            synth = audio_store.silent_synth()
        else:
            synth = await engines.synthesize(engine_id, chunk["normalized_text"], voice_id, speed)
        words, timing_source_out = timings.compute_words(
            chunk_text=chunk["text"],
            chunk_normalized_text=chunk["normalized_text"],
            engine_words=[w.model_dump() for w in synth.words] if synth.words else None,
            engine_timing_source=synth.timing_source,
            duration_s=synth.duration_s,
            language=chunk.get("language"),
        )
        if silent:
            words = []
        degraded = synth.meta.degraded or is_degraded(chunk["normalized_text"], synth.duration_s)
        opath = await audio_store.write(
            doc_id=doc_id, chunk_id=chunk_id, engine_id=engine_id, voice_id=voice_id, speed=speed,
            synth=synth, words=words, timing_source=timing_source_out, text_hash=chunk["text_hash"],
            degraded=degraded,
        )
        if one_voice:  # the part can have got or lost another voice meanwhile
            await mixed_voices.settle_row(db, doc_id, chunk_id, (engine_id, voice_id))
        else:
            await audio_store.set_status(
                db, doc_id, chunk_id, engine_id, voice_id, speed, "degraded" if degraded else "ready",
                duration_s=synth.duration_s, timing_source=timing_source_out, path=str(opath),
            )
        finished = True
    except audio_store.DocumentDeleted as exc:
        raise ValueError(f"document {doc_id!r} was deleted during synthesis") from exc
    finally:
        if not finished:
            # Cancelled (the user's Cancel button) or failed (engine down,
            # disk full, ...): take back the `synthesizing` mark, or the
            # book's progress counts a part as being made that nobody is
            # making. A part that had failed before keeps that failure.
            await asyncio.shield(_unmark_synthesizing(db, doc_id, chunk, engine_id, voice_id, speed, before))


async def _unmark_synthesizing(
    db: Database,
    doc_id: str,
    chunk: dict[str, Any],
    engine_id: str,
    voice_id: str,
    speed: float,
    before: aiosqlite.Row | None,
) -> None:
    chunk_id = chunk["id"]
    try:
        # Its audio can be there anyway: the write runs in a thread a cancel
        # doesn't stop, and the queue may have made the part meanwhile. The
        # queue never redoes a part with audio, so it must not say `pending`.
        landed = _landed_from_disk(chunk, doc_id, engine_id, voice_id, speed)
        async with db.transaction() as tx:
            row = await audio_store.get_chunk_audio(tx, doc_id, chunk_id, engine_id, voice_id, speed)
            if row is None or row["status"] != "synthesizing":
                return
            if landed is not None:
                await audio_store.set_status_tx(
                    tx, doc_id, chunk_id, engine_id, voice_id, speed, landed["status"],
                    duration_s=landed["duration_s"], timing_source=landed["timing_source"], path=landed["path"],
                )
                return
            if before is not None and before["status"] == "synthesizing":
                return  # someone else (the scheduler) was already making it
            if before is not None and before["status"] == "failed":
                status, error = "failed", before["error"]
            else:
                status, error = "pending", None
            await audio_store.set_status_tx(
                tx, doc_id, chunk_id, engine_id, voice_id, speed, status, error=error
            )
    except Exception:
        _log.warning("could not reset chunk %s of %s after a stopped export", chunk_id, doc_id, exc_info=True)
