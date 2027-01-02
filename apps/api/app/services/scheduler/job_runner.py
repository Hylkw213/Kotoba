"""Running one synthesis job, classifying its failure, and healing
transient failures.

`JobRunner` holds no state of its own: the per-chunk re-arm bookkeeping,
backoff maps, deleted-doc set and completion telemetry live on the owning
`Scheduler`, which the tests and the other components read directly.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import math
import shutil
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import httpx

from textpipe.language import spoken_length

from app.db import Database
from app.services import audio_locations, audio_store, chunk_store, disk_space, mixed_voices, timings
from app.services import scheduler as tunables  # tunables are read at call time
from app.services.engines import EngineBadResponseError, EngineTooBigError, EngineUnreachableError

if TYPE_CHECKING:
    from app.services.scheduler.core import Scheduler

logger = logging.getLogger(__name__)


def _chunk_index_lookup() -> Callable[[str], dict[str, dict[str, Any]]]:
    """A lookup doc id -> its chunks by id that reads each book once (for
    one pass over many rows); a book that can't be read has none."""
    cache: dict[str, dict[str, dict[str, Any]]] = {}

    def lookup(doc_id: str) -> dict[str, dict[str, Any]]:
        if doc_id not in cache:
            try:
                cache[doc_id] = chunk_store.chunk_index_sync(doc_id)
            except (OSError, ValueError):
                cache[doc_id] = {}
        return cache[doc_id]

    return lookup


def describe_exc(exc: BaseException) -> str:
    """What the failed-parts list and the copied report show: the exception
    type and message, plus (for an HTTP error from the engine) the status and
    the start of the response body, which is where the engine's own error
    detail lives."""
    text = f"{type(exc).__name__}: {exc}"
    response = getattr(exc, "response", None)
    if isinstance(exc, httpx.HTTPStatusError) and response is not None:
        try:
            body = response.text.strip()
        except Exception:  # noqa: BLE001 - streaming response, already closed
            body = ""
        if body:
            text += f" | engine said: {body[:500]}"
    return text


def _rearm_delay_s(rounds: int) -> float:
    return min(tunables.REARM_BASE_DELAY_S * (2**rounds), tunables.REARM_CAP_DELAY_S)


def _duration_guard_degraded(text: str, duration_s: float) -> bool:
    """Whether `duration_s` is implausible for `text`. Shared by
    `Scheduler._guard_degraded`, `export._is_degraded` and
    `reclassify_stale_degraded_chunks`. `text` must be the chunk's
    `normalized_text` (see the GUARD_* comment in the package)."""
    if not audio_store.has_speakable_text(text):
        return False  # silent filler clip (see `audio_store.silent_synth`)
    n = max(spoken_length(text), 1)
    longest = max(n * tunables.GUARD_MAX_S_PER_CHAR, tunables.GUARD_SHORT_S)
    return duration_s > longest or duration_s < n * tunables.GUARD_MIN_S_PER_CHAR


def _is_engine_unreachable_exc(exc: Exception) -> bool:
    """True when we could not talk to the engine, or lost it mid-answer:
    any httpx transport error (refused connection, timeout, but also
    `RemoteProtocolError`/`ReadError` when the engine process dies while
    answering: a GPU fault, the OOM killer, the desktop restarting it), or
    `EngineManager`'s `EngineUnreachableError` (couldn't `/load` it, it
    never warmed up, or `/synthesize` 503'd until the manager gave up).
    Never the chunk's fault, so it must not burn `MAX_ATTEMPTS` into a
    permanent `failed` (see `JobRunner.record_transient_failure`)."""
    return isinstance(exc, (httpx.TransportError, EngineUnreachableError))


def _is_engine_side_exc(exc: Exception) -> bool:
    """Broader than `_is_engine_unreachable_exc`: also a *reachable* engine
    responding 5xx after the manager's own retries, or answering garbage
    (`EngineBadResponseError`: an answer that doesn't parse, no audio;
    `audio_store.AudioDecodeError`: audio ffmpeg can't read). Tagged
    `TRANSIENT_ERROR_PREFIX` and backs the instance off, but (unlike a pure
    connectivity failure) can still exhaust `MAX_ATTEMPTS` into `failed`,
    which the re-arm rounds then retry."""
    if _is_engine_unreachable_exc(exc):
        return True
    if isinstance(exc, (EngineBadResponseError, audio_store.AudioDecodeError)):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and exc.response is not None and exc.response.status_code >= 500


async def reclassify_stale_degraded_chunks(db: Database) -> int:
    """Idempotent startup migration: re-checks every `degraded` `chunk_audio`
    row's sidecar against the duration guard (bounded against
    `normalized_text`) and flips it to `ready` when the guard now passes and
    the engine's own `meta.degraded` was not the reason. Cheap: one
    query plus one cached `chunks.json` read per affected document, no
    re-synthesis. Called once from `app.startup`'s lifespan before the
    scheduler starts. Returns the number of rows flipped."""
    rows = await db.execute_fetchall(
        "SELECT doc_id, chunk_id, engine_id, voice_id, speed FROM chunk_audio WHERE status = 'degraded'"
    )
    if not rows:
        return 0

    _chunks_for = _chunk_index_lookup()

    fixed = 0
    for row in rows:
        doc_id, chunk_id, engine_id, voice_id, speed = (
            row["doc_id"], row["chunk_id"], row["engine_id"], row["voice_id"], row["speed"],
        )
        sidecar = audio_store.read_sidecar(doc_id, engine_id, voice_id, speed, chunk_id)
        if sidecar is None:
            continue
        by_engine = bool((sidecar.get("meta") or {}).get("degraded"))
        duration_s = sidecar.get("duration_s")
        if duration_s is None:
            continue
        chunk = _chunks_for(doc_id).get(chunk_id)
        if chunk is None:
            continue
        normalized_text = chunk.get("normalized_text") or chunk.get("text") or ""
        # The engine itself flagged this one; still degraded. Not a word or two:
        # its guard found all of those too slow (`GUARD_SHORT_S`).
        if by_engine and spoken_length(normalized_text) * tunables.GUARD_MAX_S_PER_CHAR >= tunables.GUARD_SHORT_S:
            continue
        if _duration_guard_degraded(normalized_text, duration_s):
            continue  # still legitimately out of bounds
        await audio_store.set_status(
            db, doc_id, chunk_id, engine_id, voice_id, speed, "ready",
            duration_s=duration_s, timing_source=sidecar.get("timing_source"),
        )  # set_status already commits
        fixed += 1
    return fixed


def _landed_from_disk(
    chunk: dict[str, Any], doc_id: str, engine_id: str, voice_id: str, speed: float
) -> dict[str, Any] | None:
    """The final status a chunk whose audio is already on disk (and
    current) should be recorded with, read from its sidecar by the same
    rules as a landed job; None when its audio isn't there."""
    sidecar = audio_store.read_sidecar(doc_id, engine_id, voice_id, speed, chunk["id"])
    duration_s = (sidecar or {}).get("duration_s")
    if sidecar is None or duration_s is None:
        return None
    if audio_store.status(chunk, doc_id, engine_id, voice_id, speed) != "ready":
        return None
    normalized_text = chunk.get("normalized_text") or chunk.get("text") or ""
    degraded = bool((sidecar.get("meta") or {}).get("degraded")) or _duration_guard_degraded(
        normalized_text, duration_s
    )
    return {
        "status": "degraded" if degraded else "ready",
        "duration_s": duration_s,
        "timing_source": sidecar.get("timing_source"),
        "path": str(audio_store.opus_path(doc_id, engine_id, voice_id, speed, chunk["id"])),
    }


async def reconcile_stale_synthesizing(db: Database) -> tuple[int, int]:
    """Idempotent startup repair: at startup nothing is being synthesized,
    so every `synthesizing` row is left over from a job the previous
    process never finished recording (app closed, or a job cancelled
    mid-flight). If the chunk's audio is on disk and current, the row
    becomes `ready`/`degraded` (from the sidecar, same rules as a landed
    job); otherwise `pending`, so the scheduler picks it up again. Without
    this a book whose audio is all on disk shows 100% yet never completes
    (completion reads the DB, progress reads the files). Called once from
    `app.startup`'s lifespan before the scheduler starts.

    `pending` rows whose audio is on disk are repaired the same way: a job
    cancelled by a scale-down right after its audio was written used to be
    put back to `pending` (see `JobRunner._requeue_cancelled`), and the
    scheduler never redoes a chunk whose file exists. A `pending` row
    without audio is left alone. Returns (marked ready/degraded,
    `synthesizing` reset to pending)."""
    cur = await db.execute(
        "SELECT doc_id, chunk_id, engine_id, voice_id, speed, status FROM chunk_audio "
        "WHERE status IN ('synthesizing', 'pending')"
    )
    rows = await cur.fetchall()
    if not rows:
        return (0, 0)

    _chunks_for = _chunk_index_lookup()

    landed = reset = 0
    for row in rows:
        doc_id, chunk_id, engine_id, voice_id, speed = (
            row["doc_id"], row["chunk_id"], row["engine_id"], row["voice_id"], row["speed"],
        )
        chunk = _chunks_for(doc_id).get(chunk_id)
        on_disk = _landed_from_disk(chunk, doc_id, engine_id, voice_id, speed) if chunk else None
        if on_disk is not None:
            await audio_store.set_status(
                db, doc_id, chunk_id, engine_id, voice_id, speed, on_disk["status"],
                duration_s=on_disk["duration_s"], timing_source=on_disk["timing_source"], path=on_disk["path"],
            )
            landed += 1
        elif row["status"] == "synthesizing":
            await audio_store.set_status(db, doc_id, chunk_id, engine_id, voice_id, speed, "pending")
            reset += 1
    if landed or reset:
        logger.info(
            "repaired %d stale 'synthesizing' chunk(s): %d had audio (now ready), %d reset to pending",
            landed + reset, landed, reset,
        )
    return (landed, reset)


async def repair_landed_rows(
    db: Database, chunks: list[dict[str, Any]], doc_id: str, engine_id: str, voice_id: str
) -> int:
    """`reconcile_stale_synthesizing` for one document, at runtime: every
    base-speed chunk of `chunks` whose row is `pending` (or missing) while
    its current audio is on disk gets the row it should have had. The
    scheduler never redoes such a chunk, and completion reads the rows, so
    without this the book stays queued at 100% and, at the head of the
    queue, every engine claims it and finds nothing to do. `synthesizing`
    rows are left alone: their job may still be running. Returns the number
    of rows repaired."""
    speed = audio_store.BASE_SPEED
    rows = await db.execute_fetchall(
        "SELECT chunk_id FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? "
        "AND status IN ('ready','degraded','failed','synthesizing')",
        (doc_id, engine_id, voice_id, speed),
    )
    settled = {r["chunk_id"] for r in rows}
    fixed = 0
    for chunk in chunks:
        if chunk["id"] in settled:
            continue
        on_disk = _landed_from_disk(chunk, doc_id, engine_id, voice_id, speed)
        if on_disk is None:
            continue
        await audio_store.set_status(
            db, doc_id, chunk["id"], engine_id, voice_id, speed, on_disk["status"],
            duration_s=on_disk["duration_s"], timing_source=on_disk["timing_source"], path=on_disk["path"],
        )
        fixed += 1
    if fixed:
        logger.warning("doc %s: %d chunk row(s) said pending with their audio on disk; repaired", doc_id, fixed)
    return fixed


class JobRunner:
    def __init__(self, sched: Scheduler) -> None:
        self._s = sched

    # -- running one job --------------------------------------------------

    async def run_job(self, instance_id: str, job: dict[str, Any], reserved: set[tuple]) -> None:
        """Synthesizes one chunk on the replica `instance_id` names. The DB
        and `audio_store` key on the logical engine id (the part before
        `#`): replicas of an engine are interchangeable."""
        s = self._s
        engine_id = instance_id.split("#", 1)[0]
        doc = job["doc"]
        chunk = job["chunk"]
        doc_id, chunk_id, voice_id, speed = doc["id"], chunk["id"], job["voice_id"], job["speed"]
        # Set once the audio is on disk: the final status this chunk gets.
        # A cancel after that point must still record it (see the
        # CancelledError handler), or the row says "synthesizing" while the
        # file says ready, and the book can never complete.
        landed: dict[str, Any] | None = None
        try:
            # A document deleted while this job was queued/running must not
            # have its result written back into the deleted directory.
            if doc_id in s._deleted_docs:
                logger.debug("discarding synthesis result for deleted document %s", doc_id)
                return
            # `next_job` stops handing out jobs under VRAM pressure; this
            # covers a job already dispatched when that flipped, so it
            # doesn't reload the engine the governor just unloaded.
            if s.engines.books_wait(instance_id) and not (s.is_playing(doc_id) and s.engines.listener_goes_on(instance_id)):
                logger.debug("discarding job for %s/%s: the graphics card is full", doc_id, chunk_id)
                return

            if await self._text_changed(doc_id, chunk, engine_id, voice_id, speed):
                return
            await audio_store.set_status(s.db, doc_id, chunk_id, engine_id, voice_id, speed, "synthesizing")
            if audio_store.has_speakable_text(chunk["normalized_text"]):
                await s.engines.acquire_instance(instance_id)
                synth = await s.engines.synthesize_instance(
                    instance_id, chunk["normalized_text"], voice_id, speed
                )
                if not synth.duration_s or synth.duration_s <= 0:
                    # The engine's output was all silence (`trim_silence`
                    # cut it to nothing): saving it would drop this
                    # sentence from the book for good.
                    raise EngineBadResponseError("the engine returned no audio for this text")
            else:
                # Nothing to say (e.g. a `* * *` scene break): the engine
                # would 400, so complete it as a short silent clip.
                synth = audio_store.silent_synth()
            # Re-check if document was deleted while synthesize was running
            if doc_id in s._deleted_docs:
                logger.debug("discarding synthesis result for deleted document %s", doc_id)
                # The book may come back from the trash: without this its
                # part would say `synthesizing` with nobody making it.
                await self._requeue_cancelled(doc_id, chunk, engine_id, voice_id, speed)
                return
            if await self._text_changed(doc_id, chunk, engine_id, voice_id, speed):
                return
            words, timing_source_out = timings.compute_words(
                chunk_text=chunk["text"],
                chunk_normalized_text=chunk["normalized_text"],
                engine_words=[w.model_dump() for w in synth.words] if synth.words else None,
                engine_timing_source=synth.timing_source,
                duration_s=synth.duration_s,
                language=chunk.get("language"),
            )
            if not audio_store.has_speakable_text(chunk["normalized_text"]):
                words = []  # no words to highlight in a silent clip
            degraded = synth.meta.degraded or s._guard_degraded(
                chunk["normalized_text"], synth.duration_s
            )
            opath = await audio_store.write(
                doc_id=doc_id, chunk_id=chunk_id, engine_id=engine_id, voice_id=voice_id, speed=speed,
                synth=synth, words=words, timing_source=timing_source_out,
                text_hash=chunk["text_hash"], degraded=degraded,
            )
            # Re-check if document was deleted while write was running
            if doc_id in s._deleted_docs:
                logger.debug("discarding written audio for deleted document %s", doc_id)
                # Remove only this chunk's own files: the doc dir may be
                # merely soft-deleted / mid re-extraction, and the trash
                # purge deletes it for real.
                audio_store._remove_pair(
                    opath, audio_store.json_path(doc_id, engine_id, voice_id, speed, chunk_id)
                )
                await self._requeue_cancelled(doc_id, chunk, engine_id, voice_id, speed)
                return
            duration_s = synth.duration_s

            final_status = "degraded" if degraded else "ready"
            landed = {
                "status": final_status, "duration_s": duration_s,
                "timing_source": timing_source_out, "path": str(opath),
            }
            # Re-check if document was deleted right before the final status update/publish
            if doc_id in s._deleted_docs:
                logger.debug("discarding status update and publish for deleted document %s", doc_id)
                await self._requeue_cancelled(doc_id, chunk, engine_id, voice_id, speed)
                return
            await audio_store.set_status(
                s.db, doc_id, chunk_id, engine_id, voice_id, speed, final_status,
                duration_s=duration_s, timing_source=timing_source_out, path=str(opath),
            )
            # Its text can have changed since it was written. Looked at after its
            # row: whoever changes the text goes through the rows after that.
            if await self._text_changed(doc_id, chunk, engine_id, voice_id, speed):
                landed = None
                return
            s._ready_cache.add((doc_id, chunk_id, engine_id, voice_id, speed))
            # A chunk that landed starts any future failure's re-arm round
            # count fresh.
            rearm_key = (doc_id, chunk_id, engine_id, voice_id, speed)
            s._rearm_rounds.pop(rearm_key, None)
            s._rearm_next_at.pop(rearm_key, None)
            # This instance works again: a later failure backs off from the
            # start, not from wherever an earlier run of failures left it.
            s._engine_backoff_delay.pop(instance_id, None)
            # Audio was saved: if the disk was full, there is room again.
            await disk_space.report_ok(opath.parent)
            # Throughput / activity telemetry for `recent_chunk_rate` and
            # `active_doc_ids`: every chunk of every doc, queued or playing.
            s._chunk_completions.append((time.monotonic(), engine_id))
            s._audio_made[engine_id] = s._audio_made.get(engine_id, 0.0) + (duration_s or 0.0)
            s._last_active[doc_id] = time.monotonic()
            s._last_instance[doc_id] = instance_id
            await s.bus.publish(
                f"doc:{doc_id}", "chunk.ready",
                {
                    "chunk_id": chunk_id, "engine_id": engine_id, "voice_id": voice_id,
                    "speed": speed, "duration_s": duration_s, "degraded": degraded,
                    "synth_speed_x": s.engines.synth_speed_x(engine_id),
                },
            )
            # A queued document that just ran out of non-ready chunks leaves
            # the queue via the completion listeners. Read again, not from
            # the `doc` row the job was dispatched with: the book can have
            # been queued, or got another voice, while this part was made.
            # Never raises: a failure here must not re-record THIS chunk,
            # which already landed, as a transient failure.
            await s.complete_if_finished(doc_id)
        except asyncio.CancelledError:
            if landed is not None:
                # The audio is already written: record it as landed rather
                # than requeueing (the scheduler sees the file and would
                # never redo the chunk, leaving it pending forever).
                await self._record_landed_on_cancel(doc_id, chunk_id, engine_id, voice_id, speed, landed)
            elif instance_id in s._retired_instances or job["key"] in s._outdated_jobs:
                await self._requeue_cancelled(doc_id, chunk, engine_id, voice_id, speed)
            raise
        except audio_store.TextChanged:
            # Just now, while the audio was being encoded.
            if not await self._text_changed(doc_id, chunk, engine_id, voice_id, speed):
                await self._requeue_cancelled(doc_id, chunk, engine_id, voice_id, speed)
        except audio_store.DocumentDeleted:
            # Document was deleted while this job was in-flight; discard the result
            logger.debug("synthesis result discarded for deleted document %s", doc_id)
            await self._requeue_cancelled(doc_id, chunk, engine_id, voice_id, speed)
        except httpx.HTTPStatusError as exc:
            # `EngineManager.synthesize` already retries 503s, connection
            # errors and 5xx, so a 4xx here means the *input* is the problem
            # (e.g. normalized_text grew past the engine's max_chars).
            # Retrying identical input against a deterministic engine cannot
            # succeed, so give up at once. A repeated 5xx takes the
            # attempts-based path.
            permanent = exc.response is not None and exc.response.status_code < 500
            if permanent:
                error_text = describe_exc(exc)
                logger.warning(
                    "part failed permanently: doc=%s chunk=%s engine=%s voice=%s: %s",
                    doc_id, chunk_id, engine_id, voice_id, error_text,
                )
                await audio_store.set_status(
                    s.db, doc_id, chunk_id, engine_id, voice_id, speed, "failed",
                    error=error_text, attempts=tunables.MAX_ATTEMPTS,
                )
                await s.bus.publish(
                    f"doc:{doc_id}", "chunk.failed",
                    {"chunk_id": chunk_id, "engine_id": engine_id, "voice_id": voice_id, "speed": speed, "error": error_text},
                )
                await s._notify_doc_stuck_if_settled(doc_id, engine_id, voice_id)
            else:
                await self.record_transient_failure(doc_id, chunk_id, instance_id, voice_id, speed, exc)
        except EngineTooBigError as exc:
            # Trying again won't help, nor would any other part of the book: no
            # backoff, so that whoever waits hears it now. Until the voice does
            # fit (`_rearm_too_big`).
            await self._fail(doc_id, chunk_id, engine_id, voice_id, speed, str(exc))
        except audio_store.MissingProgramError as exc:
            # The same: until it is installed (`_rearm_missing_program`).
            await self._fail(doc_id, chunk_id, engine_id, voice_id, speed, str(exc))
        except audio_store.AudioWriteError as exc:
            # Disk full / read-only: not this part's fault (see
            # `record_transient_failure`), so no traceback.
            logger.warning("couldn't save audio for %s/%s: %s", doc_id, chunk_id, exc)
            await self.record_transient_failure(doc_id, chunk_id, instance_id, voice_id, speed, exc)
        except Exception as exc:  # noqa: BLE001
            if disk_space.is_storage_error(exc):
                # A read-only database or folder (#244): no traceback per try.
                logger.warning("couldn't record %s/%s: %s", doc_id, chunk_id, exc)
            else:
                logger.exception("synthesis failed for %s/%s", doc_id, chunk_id)
            await self.record_transient_failure(doc_id, chunk_id, instance_id, voice_id, speed, exc)
        finally:
            try:
                # Parts of this book may change voice while they are made:
                # the row says what is there in the end (#161). Also after a
                # job that didn't land, in any book: a cancel that arrives
                # while a failure is recorded left it `synthesizing`. And one
                # cancelled because its text changed, just after it landed.
                if speed == audio_store.BASE_SPEED and (
                    landed is None or job["key"] in s._outdated_jobs or mixed_voices.has_mix(doc_id)
                ):
                    if not await asyncio.shield(
                        mixed_voices.settle_row(s.db, doc_id, chunk_id, (engine_id, voice_id), unmark=True)
                    ):
                        s.forget_chunk(doc_id, chunk_id)
            finally:
                reserved.discard(job["key"])
                if landed is None:
                    # The part is free again: a sibling replica that is
                    # fine takes it now, not after its idle poll. Else a
                    # replica that fails fast keeps grabbing it back before
                    # the healthy one ever looks (#248's flaky test).
                    s._dispatcher.wake_siblings(instance_id)
                s._wake_instance(instance_id)

    async def _text_changed(
        self, doc_id: str, chunk: dict[str, Any], engine_id: str, voice_id: str, speed: float
    ) -> bool:
        """Whether the part's spoken text changed since this job was handed
        out (its book's language was changed, #226): its audio would say the
        old text. Saved, it was deleted as stale by the next check against
        the new chunks, the row still said `ready` (the player looped on a
        part with no file) and the scheduler made it again, without end and
        ahead of every other book. Not made then: the scheduler reads the
        book's chunks again, and the part goes back to `pending` with an
        attempt counted, so a part whose text never settles fails instead.
        A part no longer in the book, or a book without chunks, is left to
        the paths that handle those."""
        try:
            current = await chunk_store.chunk_by_id(doc_id, chunk["id"])
        except (FileNotFoundError, ValueError):
            return False
        if current is None or current.get("text_hash") == chunk.get("text_hash"):
            return False
        s = self._s
        chunk_id = chunk["id"]
        logger.info("part %s/%s changed while it was made; making it again from its new text", doc_id, chunk_id)
        s.invalidate_doc(doc_id)
        attempts = await audio_store.increment_attempts(s.db, doc_id, chunk_id, engine_id, voice_id, speed)
        if attempts >= tunables.MAX_ATTEMPTS:
            error_text = "the text of this part kept changing while it was made"
            await audio_store.set_status(
                s.db, doc_id, chunk_id, engine_id, voice_id, speed, "failed", error=error_text
            )
            await s.bus.publish(
                f"doc:{doc_id}", "chunk.failed",
                {"chunk_id": chunk_id, "engine_id": engine_id, "voice_id": voice_id, "speed": speed, "error": error_text},
            )
            await s._notify_doc_stuck_if_settled(doc_id, engine_id, voice_id)
        else:
            await audio_store.set_status(s.db, doc_id, chunk_id, engine_id, voice_id, speed, "pending")
        return True

    async def _requeue_cancelled(
        self, doc_id: str, chunk: dict[str, Any], engine_id: str, voice_id: str, speed: float
    ) -> None:
        """A job cancelled because its engine instance was deliberately
        removed (scale-down) or its book switched to another voice, or
        dropped because its book went to the trash: put the chunk back to `pending` WITHOUT
        touching its attempt counter, so another instance simply redoes it.

        Unless its audio made it to disk anyway: `audio_store.write` runs in
        a worker thread that a cancel doesn't stop, so the files can land
        after `landed` was last checked. The scheduler never redoes a chunk
        whose file exists, so a `pending` row there would keep its book
        from ever completing; record it as landed instead.

        The revert only undoes this job's own `synthesizing` mark: a second
        job for the same chunk (on another instance) can land between the
        disk check and the write, and its `ready` must win. A blind
        `pending` overwrote it once, and the book's last chunk then stayed
        `pending` with its audio on disk, blocking the whole queue."""
        chunk_id = chunk["id"]
        try:
            on_disk = _landed_from_disk(chunk, doc_id, engine_id, voice_id, speed)
        except Exception:  # noqa: BLE001 - fall back to a plain requeue
            on_disk = None
        if on_disk is not None:
            await self._record_landed_on_cancel(doc_id, chunk_id, engine_id, voice_id, speed, on_disk)
            return

        async def revert() -> None:
            db = self._s.db
            async with db.transaction() as tx:
                await tx.execute(
                    "UPDATE chunk_audio SET status='pending', error=NULL, updated_at=? "
                    "WHERE doc_id=? AND chunk_id=? AND engine_id=? AND voice_id=? AND speed=? "
                    "AND status='synthesizing'",
                    (
                        datetime.datetime.now(datetime.timezone.utc).isoformat(),
                        doc_id, chunk_id, engine_id, voice_id, speed,
                    ),
                )

        try:
            await asyncio.shield(revert())
        except BaseException:  # noqa: BLE001 - best effort during cancellation/shutdown
            pass

    async def _record_landed_on_cancel(
        self, doc_id: str, chunk_id: str, engine_id: str, voice_id: str, speed: float, landed: dict[str, Any]
    ) -> None:
        try:
            await asyncio.shield(
                audio_store.set_status(
                    self._s.db, doc_id, chunk_id, engine_id, voice_id, speed, landed["status"],
                    duration_s=landed["duration_s"], timing_source=landed["timing_source"], path=landed["path"],
                )
            )
        except BaseException:  # noqa: BLE001 - best effort during cancellation/shutdown
            pass

    async def _fail(
        self, doc_id: str, chunk_id: str, engine_id: str, voice_id: str, speed: float, error: str
    ) -> None:
        """Gives a part up until the user tries again."""
        s = self._s
        logger.warning("part failed: doc=%s chunk=%s engine=%s voice=%s: %s", doc_id, chunk_id, engine_id, voice_id, error)
        await audio_store.set_status(s.db, doc_id, chunk_id, engine_id, voice_id, speed, "failed", error=error)
        await s.bus.publish(
            f"doc:{doc_id}", "chunk.failed",
            {"chunk_id": chunk_id, "engine_id": engine_id, "voice_id": voice_id, "speed": speed, "error": error},
        )
        await s._notify_doc_stuck_if_settled(doc_id, engine_id, voice_id)

    async def record_transient_failure(
        self, doc_id: str, chunk_id: str, instance_id: str, voice_id: str, speed: float, exc: Exception
    ) -> None:
        """Attempts-counter path for failures that might succeed later
        (repeated 5xx, connection errors, garbage from the engine, a disk
        that is full or read-only, guard/derive issues).

        Engine-side failures (`_is_engine_side_exc`) back `instance_id`'s
        queue off and are tagged `TRANSIENT_ERROR_PREFIX` so
        `reset_failed_for_engine` and `routers/audio.py`'s 404-vs-410
        branch can tell them from permanent failures. A pure connectivity
        failure never reaches `MAX_ATTEMPTS`: it was never the chunk's
        fault, so it stays `pending` (paced by the backoff). Neither does a
        failed audio write (`audio_store.AudioWriteError`): it stays
        `pending`, and every instance waits `STORAGE_RETRY_S` (not the
        engine's backoff: the engine is fine), so the scheduler carries on by
        itself once there is room. A full disk is also reported to
        `disk_space`, which tells the user. Anything else
        keeps the untagged, eventually-permanent behavior and must not
        auto-resurrect just because the engine came back."""
        s = self._s
        engine_id = instance_id.split("#", 1)[0]
        if isinstance(exc, audio_store.AudioWriteError) or disk_space.is_storage_error(exc):
            # A full or read-only disk: every other part would fail the same
            # way, so the queue waits a while before the next one. Not the
            # engine's fault, so not its backoff (#243). Attempts untouched:
            # once there is room again the part gets its full
            # `MAX_ATTEMPTS` for real failures.
            # Books on another drive go on.
            if not (
                isinstance(exc, audio_store.AudioWriteError)
                and audio_locations.hold(doc_id, tunables.STORAGE_RETRY_S)
            ):
                s._note_storage_failure()
            await disk_space.report_storage_error(exc)
            reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            # Can fail the same way (a read-only database, #244): then the
            # loop's `job_escaped` waits and logs it once.
            await audio_store.set_status(
                s.db, doc_id, chunk_id, engine_id, voice_id, speed, "pending",
                error=f"{tunables.TRANSIENT_ERROR_PREFIX}{reason}",
            )
            return

        engine_side = _is_engine_side_exc(exc)
        if engine_side:
            s._note_engine_unreachable(instance_id)

        if _is_engine_unreachable_exc(exc):
            await audio_store.increment_attempts(s.db, doc_id, chunk_id, engine_id, voice_id, speed)
            await audio_store.set_status(
                s.db, doc_id, chunk_id, engine_id, voice_id, speed, "pending",
                error=f"{tunables.TRANSIENT_ERROR_PREFIX}{exc}",
            )
            return

        attempts = await audio_store.increment_attempts(s.db, doc_id, chunk_id, engine_id, voice_id, speed)
        described = describe_exc(exc)
        error_text = f"{tunables.TRANSIENT_ERROR_PREFIX}{described}" if engine_side else described
        if attempts >= tunables.MAX_ATTEMPTS:
            logger.warning(
                "part failed after %d attempts: doc=%s chunk=%s engine=%s voice=%s: %s",
                attempts, doc_id, chunk_id, engine_id, voice_id, error_text,
            )
            await audio_store.set_status(
                s.db, doc_id, chunk_id, engine_id, voice_id, speed, "failed", error=error_text
            )
            await s.bus.publish(
                f"doc:{doc_id}", "chunk.failed",
                {"chunk_id": chunk_id, "engine_id": engine_id, "voice_id": voice_id, "speed": speed, "error": error_text},
            )
            await s._notify_doc_stuck_if_settled(doc_id, engine_id, voice_id)
        else:
            await audio_store.set_status(
                s.db, doc_id, chunk_id, engine_id, voice_id, speed, "pending", error=error_text
            )

    # -- transient-failure healing ------------------------------------------

    async def rearm_failed_for_priority(
        self, doc_id: str, chunk_ids: list[str], engine_id: str, voice_id: str, speed: float
    ) -> int:
        """An explicit priority request (the player needs this chunk NOW)
        for a `[transient]`-failed chunk resets it to `pending` at once
        instead of waiting for the re-arm timer. Permanently failed rows
        are left alone. Returns the number of chunks re-armed."""
        s = self._s
        if not chunk_ids:
            return 0
        n = 0
        for chunk_id in chunk_ids:
            cur = await s.db.execute(
                "SELECT error FROM chunk_audio WHERE doc_id=? AND chunk_id=? AND engine_id=? AND voice_id=? "
                "AND speed=? AND status='failed'",
                (doc_id, chunk_id, engine_id, voice_id, speed),
            )
            row = await cur.fetchone()
            if row is None or not (row["error"] or "").startswith(tunables.TRANSIENT_ERROR_PREFIX):
                continue
            await audio_store.set_status(
                s.db, doc_id, chunk_id, engine_id, voice_id, speed, "pending", attempts=0, error=None,
            )
            s._rearm_next_at.pop((doc_id, chunk_id, engine_id, voice_id, speed), None)
            n += 1
        if n:
            s._wake_engine(engine_id)
        return n

    async def heal_normalizer_mismatch_failures(self) -> int:
        """One-time (per startup) heal: chunks permanently failed by the old
        "normalize(chunk.text) does not reproduce chunk.normalized_text"
        assertion (a textpipe normalizer change after extraction) no longer
        fail synthesis (`timings.compute_words` interpolates instead), so
        reset them to `pending`. Returns the number of rows reset."""
        s = self._s
        cur = await s.db.execute(
            "SELECT doc_id, chunk_id, engine_id, voice_id, speed FROM chunk_audio "
            "WHERE status = 'failed' AND error LIKE ?",
            ("%does not reproduce chunk.normalized_text%",),
        )
        rows = await cur.fetchall()
        for row in rows:
            await audio_store.set_status(
                s.db, row["doc_id"], row["chunk_id"], row["engine_id"], row["voice_id"], row["speed"],
                "pending", attempts=0, error=None,
            )
            s.forget_chunk(row["doc_id"], row["chunk_id"])
        if rows:
            logger.info("re-queued %d chunk(s) failed by a normalizer mismatch", len(rows))
        return len(rows)

    async def reset_failed_for_engine(self, engine_id: str) -> None:
        """Recovery handler (`EngineManager.add_recovery_listener`), called
        when `engine_id`'s merged availability goes from unreachable/error
        back to reachable. Clears dispatch backoff and re-queues chunks that
        gave up with a `[transient]` error while the engine was down;
        permanent failures are left alone. Re-armed chunks also start their
        re-arm round count fresh.

        The recovery signal is per ENGINE, not per replica, so each
        instance's own current status (`list_instances`) is checked and only
        reachable instances get their backoff cleared. A still-dead replica
        keeps climbing toward `ENGINE_BACKOFF_CAP_S` instead of being
        hammered whenever a sibling recovers."""
        s = self._s
        instances = await s.engines.list_instances(engine_id)
        reachable_ids = {i["instance_id"] for i in instances if i["availability"] not in ("unreachable", "error")}
        for instance_id in reachable_ids:
            s._engine_backoff_delay.pop(instance_id, None)
            s._engine_backoff_until.pop(instance_id, None)

        cur = await s.db.execute(
            "SELECT doc_id, chunk_id, voice_id, speed FROM chunk_audio "
            "WHERE engine_id = ? AND status = 'failed' AND error LIKE ?",
            (engine_id, f"{tunables.TRANSIENT_ERROR_PREFIX}%"),
        )
        rows = await cur.fetchall()
        doc_ids: set[str] = set()
        for row in rows:
            await audio_store.set_status(
                s.db, row["doc_id"], row["chunk_id"], engine_id, row["voice_id"], row["speed"],
                "pending", attempts=0, error=None,
            )
            s.forget_chunk(row["doc_id"], row["chunk_id"])
            key = (row["doc_id"], row["chunk_id"], engine_id, row["voice_id"], row["speed"])
            s._rearm_rounds.pop(key, None)
            s._rearm_next_at.pop(key, None)
            doc_ids.add(row["doc_id"])

        if rows:
            logger.info(
                "engine %r reachable again; re-queued %d chunk(s) that failed transiently while it was down",
                engine_id, len(rows),
            )
        s._wake_engine(engine_id)
        for doc_id in doc_ids:
            s.retarget(doc_id)

    def transient_retry_after_s(
        self, doc_id: str, chunk_id: str, engine_id: str, voice_id: str, speed: float
    ) -> int:
        """`Retry-After` (whole seconds, >=1) for `routers/audio.py`'s
        404-pending response to a `[transient]`-tagged `failed` chunk on a
        reachable engine: whatever `maybe_rearm_transient_failures` is
        actually waiting out, or the next round's delay if it has not
        reached this chunk yet."""
        s = self._s
        key = (doc_id, chunk_id, engine_id, voice_id, speed)
        next_at = s._rearm_next_at.get(key)
        if next_at is not None:
            return max(1, math.ceil(next_at - time.monotonic()))
        rounds = s._rearm_rounds.get(key, 0)
        return max(1, math.ceil(_rearm_delay_s(rounds)))

    async def _rearm_too_big(self, engine_id: str) -> bool:
        """Another try for the parts that failed because their voice was too big
        for the graphics card, once it isn't: Kotoba may use more of it now."""
        if not self._s.engines.fits_now(engine_id):
            return False
        return await self._rearm_failed_with(engine_id, EngineTooBigError.LIKE, "the voice fits on the graphics card now")

    async def _rearm_missing_program(self, engine_id: str) -> bool:
        """Another try for the parts that failed because a program wasn't
        installed, once it is, also when that was before a restart."""
        rearmed = False
        for program, like in audio_store.MissingProgramError.LIKE.items():
            if shutil.which(program) is not None:
                rearmed |= await self._rearm_failed_with(engine_id, like, f"{program} is installed now")
        return rearmed

    async def _rearm_failed_with(self, engine_id: str, like: str, why: str) -> bool:
        """Makes the parts whose error is `like` this `pending` again."""
        s = self._s
        rows = list(await s.db.execute_fetchall(
            "SELECT doc_id, chunk_id, voice_id, speed FROM chunk_audio "
            "WHERE engine_id = ? AND status = 'failed' AND error LIKE ?",
            (engine_id, like),
        ))
        for r in rows:
            await audio_store.set_status(
                s.db, r["doc_id"], r["chunk_id"], engine_id, r["voice_id"], r["speed"], "pending", attempts=0, error=None,
            )
            s.forget_chunk(r["doc_id"], r["chunk_id"])
        if rows:
            logger.info("engine %r: %s; trying %d part(s) again", engine_id, why, len(rows))
        for doc_id in {r["doc_id"] for r in rows}:
            await s._stuck.notify(doc_id)  # it isn't any more: the Queue page is told the same way
        return bool(rows)

    async def maybe_rearm_transient_failures(self, engine_id: str) -> bool:
        """Called from the reserved instance's idle branch. Heals the case
        `reset_failed_for_engine` cannot see: `/health` stays fine (no
        health transition) while `/synthesize` keeps failing, so a chunk
        exhausts `MAX_ATTEMPTS` into `failed`+transient and would stay there
        while `routers/audio.py` tells the client to keep polling.

        For each `[transient]`-tagged `failed` row on this reachable,
        not-backed-off engine, waits out a capped-exponential per-chunk delay
        (`_rearm_rounds` / `_rearm_next_at`) and resets it to `pending` with
        `attempts=0`. After `MAX_REARM_ROUNDS` re-arms without the chunk
        landing, it gives up: the prefix is stripped so `routers/audio.py`
        reads it as permanent (410).

        Returns True if any chunk was re-armed, so the caller skips the rest
        of its idle wait and dispatches immediately."""
        s = self._s
        if s._engine_backoff_until.get(engine_id, 0.0) > time.monotonic():
            return False  # let the dispatch backoff run out first
        cached = s.engines.get_cached(engine_id)
        if not cached or cached.get("availability") in ("unreachable", "error"):
            return False

        if await self._rearm_too_big(engine_id) or await self._rearm_missing_program(engine_id):
            return True

        cur = await s.db.execute(
            "SELECT doc_id, chunk_id, voice_id, speed, error FROM chunk_audio "
            "WHERE engine_id = ? AND status = 'failed' AND error LIKE ?",
            (engine_id, f"{tunables.TRANSIENT_ERROR_PREFIX}%"),
        )
        rows = await cur.fetchall()
        if not rows:
            return False

        now = time.monotonic()
        rearmed_doc_ids: set[str] = set()
        for row in rows:
            key = (row["doc_id"], row["chunk_id"], engine_id, row["voice_id"], row["speed"])
            rounds = s._rearm_rounds.get(key, 0)

            if rounds >= tunables.MAX_REARM_ROUNDS:
                stripped = (row["error"] or "")[len(tunables.TRANSIENT_ERROR_PREFIX):]
                await audio_store.set_status(
                    s.db, row["doc_id"], row["chunk_id"], engine_id, row["voice_id"], row["speed"],
                    "failed", error=stripped,
                )
                await s.bus.publish(
                    f"doc:{row['doc_id']}", "chunk.failed",
                    {
                        "chunk_id": row["chunk_id"], "engine_id": engine_id, "voice_id": row["voice_id"],
                        "speed": row["speed"], "error": stripped,
                    },
                )
                logger.warning(
                    "chunk %s/%s gave up permanently after %d re-arm round(s) against engine %r",
                    row["doc_id"], row["chunk_id"], tunables.MAX_REARM_ROUNDS, engine_id,
                )
                s._rearm_rounds.pop(key, None)
                s._rearm_next_at.pop(key, None)
                continue

            next_at = s._rearm_next_at.get(key)
            if next_at is None:
                # First sighting as failed+transient: schedule the re-arm
                # rather than firing at once.
                s._rearm_next_at[key] = now + _rearm_delay_s(rounds)
                continue
            if now < next_at:
                continue

            await audio_store.set_status(
                s.db, row["doc_id"], row["chunk_id"], engine_id, row["voice_id"], row["speed"],
                "pending", attempts=0, error=None,
            )
            s.forget_chunk(row["doc_id"], row["chunk_id"])
            s._rearm_rounds[key] = rounds + 1
            s._rearm_next_at.pop(key, None)
            rearmed_doc_ids.add(row["doc_id"])

        if rearmed_doc_ids:
            logger.info(
                "engine %r reachable; re-armed %d chunk(s) whose /synthesize kept failing "
                "with no health transition to trigger reset_failed_for_engine",
                engine_id, len(rearmed_doc_ids),
            )
            # No `retarget()` / wake here, deliberately: this only runs from
            # inside the reserved instance's own loop iteration, which
            # `continue`s straight to its dispatch block when this returns
            # True. Spinning up another task for the loop already running us
            # would just race it.
        return bool(rearmed_doc_ids)
