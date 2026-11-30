"""Running one synthesis job, classifying its failure, and healing
transient failures.

`JobRunner` holds no state of its own: the per-chunk re-arm bookkeeping,
backoff maps, deleted-doc set and completion telemetry live on the owning
`Scheduler`, which the tests and the other components read directly.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import TYPE_CHECKING, Any

import aiosqlite
import httpx

from app.services import audio_retention, audio_store, chunk_store, timings
from app.services import scheduler as tunables  # tunables are read at call time
from app.services.engines import EngineUnreachableError

if TYPE_CHECKING:
    from app.services.scheduler.core import Scheduler

logger = logging.getLogger(__name__)


def _rearm_delay_s(rounds: int) -> float:
    return min(tunables.REARM_BASE_DELAY_S * (2**rounds), tunables.REARM_CAP_DELAY_S)


def _duration_guard_degraded(text: str, duration_s: float) -> bool:
    """Whether `duration_s` is implausible for `text`. Shared by
    `Scheduler._guard_degraded`, `export._is_degraded` and
    `reclassify_stale_degraded_chunks`. `text` must be the chunk's
    `normalized_text` (see the GUARD_* comment in the package)."""
    if not audio_store.has_speakable_text(text):
        return False  # silent filler clip (see `audio_store.silent_synth`)
    n = max(len(text), 1)
    return duration_s > n * tunables.GUARD_MAX_S_PER_CHAR or duration_s < n * tunables.GUARD_MIN_S_PER_CHAR


def _is_engine_unreachable_exc(exc: Exception) -> bool:
    """True when we could not talk to the engine at all: DNS/connection
    failure, or `EngineManager`'s `EngineUnreachableError` (couldn't
    `/load` it, it never warmed up, or `/synthesize` 503'd until the
    manager gave up). Never the chunk's fault, so it must not burn
    `MAX_ATTEMPTS` into a permanent `failed` (see
    `JobRunner.record_transient_failure`)."""
    return isinstance(exc, (httpx.ConnectError, httpx.TimeoutException, EngineUnreachableError))


def _is_engine_side_exc(exc: Exception) -> bool:
    """Broader than `_is_engine_unreachable_exc`: also a *reachable* engine
    responding 5xx after the manager's own retries. Tagged
    `TRANSIENT_ERROR_PREFIX` and backs the instance off, but (unlike a pure
    connectivity failure) can still exhaust `MAX_ATTEMPTS` into `failed`."""
    if _is_engine_unreachable_exc(exc):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and exc.response is not None and exc.response.status_code >= 500


async def reclassify_stale_degraded_chunks(db: aiosqlite.Connection) -> int:
    """Idempotent startup migration: re-checks every `degraded` `chunk_audio`
    row's sidecar against the duration guard (bounded against
    `normalized_text`) and flips it to `ready` when the engine's own
    `meta.degraded` was not the reason and the guard now passes. Cheap: one
    query plus one cached `chunks.json` read per affected document, no
    re-synthesis. Called once from `app.main`'s lifespan before the
    scheduler starts. Returns the number of rows flipped."""
    cur = await db.execute(
        "SELECT doc_id, chunk_id, engine_id, voice_id, speed FROM chunk_audio WHERE status = 'degraded'"
    )
    rows = await cur.fetchall()
    if not rows:
        return 0

    chunk_cache: dict[str, dict[str, dict[str, Any]]] = {}

    def _chunks_for(doc_id: str) -> dict[str, dict[str, Any]]:
        if doc_id not in chunk_cache:
            try:
                chunk_cache[doc_id] = chunk_store.chunk_index_sync(doc_id)
            except (OSError, ValueError):
                chunk_cache[doc_id] = {}
        return chunk_cache[doc_id]

    fixed = 0
    for row in rows:
        doc_id, chunk_id, engine_id, voice_id, speed = (
            row["doc_id"], row["chunk_id"], row["engine_id"], row["voice_id"], row["speed"],
        )
        sidecar = audio_store.read_sidecar(doc_id, engine_id, voice_id, speed, chunk_id)
        if sidecar is None:
            continue
        if (sidecar.get("meta") or {}).get("degraded"):
            continue  # the engine itself flagged this one; still degraded
        duration_s = sidecar.get("duration_s")
        if duration_s is None:
            continue
        chunk = _chunks_for(doc_id).get(chunk_id)
        if chunk is None:
            continue
        normalized_text = chunk.get("normalized_text") or chunk.get("text") or ""
        if _duration_guard_degraded(normalized_text, duration_s):
            continue  # still legitimately out of bounds
        await audio_store.set_status(
            db, doc_id, chunk_id, engine_id, voice_id, speed, "ready",
            duration_s=duration_s, timing_source=sidecar.get("timing_source"),
        )  # set_status already commits
        fixed += 1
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
        try:
            # A document deleted while this job was queued/running must not
            # have its result written back into the deleted directory.
            if doc_id in s._deleted_docs:
                logger.debug("discarding synthesis result for deleted document %s", doc_id)
                return
            # `next_job` stops handing out jobs while paused / under VRAM
            # pressure; this covers a job already dispatched when that
            # flipped, so it doesn't reload the engine `set_gpu_mode` just
            # unloaded.
            if s.engines.gpu_mode == "paused" or s.engines.vram_pressure:
                logger.debug(
                    "discarding job for %s/%s: gpu_mode=%s vram_pressure=%s",
                    doc_id, chunk_id, s.engines.gpu_mode, s.engines.vram_pressure,
                )
                return

            await audio_store.set_status(s.db, doc_id, chunk_id, engine_id, voice_id, speed, "synthesizing")
            if audio_store.has_speakable_text(chunk["normalized_text"]):
                await s.engines.acquire_instance(instance_id)
                synth = await s.engines.synthesize_instance(
                    instance_id, chunk["normalized_text"], voice_id, speed
                )
            else:
                # Nothing to say (e.g. a `* * *` scene break): the engine
                # would 400, so complete it as a short silent clip.
                synth = audio_store.silent_synth()
            # Re-check if document was deleted while synthesize was running
            if doc_id in s._deleted_docs:
                logger.debug("discarding synthesis result for deleted document %s", doc_id)
                return
            words, timing_source_out = timings.compute_words(
                chunk_text=chunk["text"],
                chunk_normalized_text=chunk["normalized_text"],
                engine_words=[w.model_dump() for w in synth.words] if synth.words else None,
                engine_timing_source=synth.timing_source,
                duration_s=synth.duration_s,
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
                return
            duration_s = synth.duration_s

            final_status = "degraded" if degraded else "ready"
            # Re-check if document was deleted right before the final status update/publish
            if doc_id in s._deleted_docs:
                logger.debug("discarding status update and publish for deleted document %s", doc_id)
                return
            await audio_store.set_status(
                s.db, doc_id, chunk_id, engine_id, voice_id, speed, final_status,
                duration_s=duration_s, timing_source=timing_source_out, path=str(opath),
            )
            s._ready_cache.add((doc_id, chunk_id, engine_id, voice_id, speed))
            await audio_retention.touch(s.db, doc_id)
            # A chunk that landed starts any future failure's re-arm round
            # count fresh.
            rearm_key = (doc_id, chunk_id, engine_id, voice_id, speed)
            s._rearm_rounds.pop(rearm_key, None)
            s._rearm_next_at.pop(rearm_key, None)
            # Throughput / activity telemetry for `recent_chunk_rate` and
            # `active_doc_ids`: every chunk of every doc, queued or playing.
            s._chunk_completions.append(time.monotonic())
            s._last_active[doc_id] = time.monotonic()
            await s.bus.publish(
                f"doc:{doc_id}", "chunk.ready",
                {
                    "chunk_id": chunk_id, "engine_id": engine_id, "voice_id": voice_id,
                    "speed": speed, "duration_s": duration_s, "degraded": degraded,
                },
            )
            # A queued document (per the `doc` row the job was dispatched
            # with; fine if slightly stale) that just ran out of non-ready
            # chunks leaves the queue via the completion listeners.
            #
            # Kept in its own try/except: the chunk already landed and its
            # status is committed, so a failure here must not fall through
            # to the handlers below, which would re-record THIS chunk as a
            # transient failure and clobber that status.
            try:
                if doc["background_synthesis"] and await s._doc_fully_synthesized(
                    doc_id, engine_id, voice_id
                ):
                    await s._notify_doc_complete(doc_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("generation-queue completion check failed for doc %s", doc_id)
        except asyncio.CancelledError:
            if instance_id in s._retired_instances:
                await self._requeue_cancelled(doc_id, chunk_id, engine_id, voice_id, speed)
            raise
        except audio_store.DocumentDeleted:
            # Document was deleted while this job was in-flight; discard the result
            logger.debug("synthesis result discarded for deleted document %s", doc_id)
        except httpx.HTTPStatusError as exc:
            # `EngineManager.synthesize` already retries 503s, connection
            # errors and 5xx, so a 4xx here means the *input* is the problem
            # (e.g. normalized_text grew past the engine's max_chars).
            # Retrying identical input against a deterministic engine cannot
            # succeed, so give up at once. A repeated 5xx takes the
            # attempts-based path.
            permanent = exc.response is not None and exc.response.status_code < 500
            if permanent:
                logger.error("synthesis permanently failed for %s/%s: %s", doc_id, chunk_id, exc)
                await audio_store.set_status(
                    s.db, doc_id, chunk_id, engine_id, voice_id, speed, "failed",
                    error=str(exc), attempts=tunables.MAX_ATTEMPTS,
                )
                await s.bus.publish(
                    f"doc:{doc_id}", "chunk.failed",
                    {"chunk_id": chunk_id, "engine_id": engine_id, "voice_id": voice_id, "speed": speed, "error": str(exc)},
                )
            else:
                await self.record_transient_failure(doc_id, chunk_id, instance_id, voice_id, speed, exc)
        except Exception as exc:  # noqa: BLE001
            logger.exception("synthesis failed for %s/%s", doc_id, chunk_id)
            await self.record_transient_failure(doc_id, chunk_id, instance_id, voice_id, speed, exc)
        finally:
            reserved.discard(job["key"])
            s._wake_instance(instance_id)

    async def _requeue_cancelled(
        self, doc_id: str, chunk_id: str, engine_id: str, voice_id: str, speed: float
    ) -> None:
        """A job cancelled because its engine instance was deliberately
        removed (scale-down): put the chunk back to `pending` WITHOUT
        touching its attempt counter, so another instance simply redoes it."""
        try:
            await asyncio.shield(
                audio_store.set_status(self._s.db, doc_id, chunk_id, engine_id, voice_id, speed, "pending")
            )
        except BaseException:  # noqa: BLE001 - best effort during cancellation/shutdown
            pass

    async def record_transient_failure(
        self, doc_id: str, chunk_id: str, instance_id: str, voice_id: str, speed: float, exc: Exception
    ) -> None:
        """Attempts-counter path for failures that might succeed later
        (repeated 5xx, connection errors, guard/derive issues).

        Engine-side failures (`_is_engine_side_exc`) back `instance_id`'s
        queue off and are tagged `TRANSIENT_ERROR_PREFIX` so
        `reset_failed_for_engine` and `routers/audio.py`'s 404-vs-410
        branch can tell them from permanent failures. A pure connectivity
        failure never reaches `MAX_ATTEMPTS`: it was never the chunk's
        fault, so it stays `pending` (paced by the backoff). Anything else
        keeps the untagged, eventually-permanent behavior and must not
        auto-resurrect just because the engine came back."""
        s = self._s
        engine_id = instance_id.split("#", 1)[0]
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
        error_text = f"{tunables.TRANSIENT_ERROR_PREFIX}{exc}" if engine_side else str(exc)
        if attempts >= tunables.MAX_ATTEMPTS:
            await audio_store.set_status(
                s.db, doc_id, chunk_id, engine_id, voice_id, speed, "failed", error=error_text
            )
            await s.bus.publish(
                f"doc:{doc_id}", "chunk.failed",
                {"chunk_id": chunk_id, "engine_id": engine_id, "voice_id": voice_id, "speed": speed, "error": error_text},
            )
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
