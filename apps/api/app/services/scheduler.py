"""The synthesis scheduler: one `asyncio.Task` per engine id, pulling from a
*derived* queue (chunks lacking ready audio for their doc's active
`(engine, voice, speed)`) — nothing is lost on restart since the queue is
recomputed from `documents` + `chunk_audio` + the on-disk cache every tick,
never persisted as its own list.

Priority, per the plan and the M3 brief, in order:
  1. explicit `POST .../synthesis/priority` requests (most recent first)
  2. forward fill from the doc's reading position, for the doc's own
     (engine, voice, speed)
  3. export jobs (stub: none exist yet)
  4. other open docs with settings set

Chunks that are "skippable and currently skipped" (caption/footnote/table
whose `skip_*` is on) are deprioritized to the very end of the queue for
their engine, not excluded — so they don't need to be resynthesized should
skip settings later change.

Re-evaluated after every completed chunk (or on an explicit wake) so a seek
retargets within one in-flight chunk's synth time.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import aiosqlite
import httpx

from app.config import get_docs_dir
from app.services import audio_store, timings
from app.services.engines import EngineManager
from app.services.events import EventBus

logger = logging.getLogger(__name__)

DEFAULT_CONCURRENCY = 1
ENGINE_CONCURRENCY = {"kokoro": 2}
MAX_ATTEMPTS = 3
IDLE_POLL_S = 2.0

# Guard bounds (plan "Risks -> Chatterbox hallucination", generalized): a
# chunk whose audio is wildly too slow or too fast relative to its source
# text length is marked `degraded` rather than served as ready. Kokoro is
# deterministic, so a guard hit there is never retried.
GUARD_MAX_S_PER_CHAR = 1 / 6
GUARD_MIN_S_PER_CHAR = 1 / 60


class Scheduler:
    def __init__(self, db: aiosqlite.Connection, bus: EventBus, engines: EngineManager) -> None:
        self.db = db
        self.bus = bus
        self.engines = engines

        self._tasks: dict[str, asyncio.Task] = {}
        self._wake: dict[str, asyncio.Event] = {}
        self._priority: dict[str, list[str]] = {}  # doc_id -> chunk_ids, most-recent-first
        self._paused: set[str] = set()
        self._active_order: list[str] = []  # doc_ids, most-recently-touched first
        self._doc_cache: dict[str, tuple[list[dict[str, Any]], dict[str, str]]] = {}
        self._reserved: dict[str, set[tuple]] = {}  # engine_id -> in-flight job keys
        self._stopping = False

    # -- lifecycle -----------------------------------------------------

    async def start(self) -> None:
        """Picks up any document that already has settings from a previous
        run (the queue is derived from `documents`/`chunk_audio`/the on-disk
        cache, never persisted as its own list, so a restart just needs its
        per-engine worker tasks re-created)."""
        cur = await self.db.execute("SELECT DISTINCT engine_id FROM documents WHERE engine_id IS NOT NULL")
        for row in await cur.fetchall():
            self._ensure_engine_task(row["engine_id"])

    async def stop(self) -> None:
        self._stopping = True
        for ev in self._wake.values():
            ev.set()
        tasks = list(self._tasks.values())
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # -- external API (called from routers) -----------------------------

    def touch(self, doc_id: str) -> None:
        """Marks `doc_id` as the most recently interacted-with document —
        used to rank it above other open docs targeting the same engine."""
        if doc_id in self._active_order:
            self._active_order.remove(doc_id)
        self._active_order.insert(0, doc_id)

    def priority(self, doc_id: str, chunk_ids: list[str]) -> None:
        lst = self._priority.setdefault(doc_id, [])
        for cid in reversed(chunk_ids):
            if cid in lst:
                lst.remove(cid)
            lst.insert(0, cid)
        self.touch(doc_id)
        self.retarget(doc_id)

    def pause(self, doc_id: str) -> None:
        self._paused.add(doc_id)

    def resume(self, doc_id: str) -> None:
        self._paused.discard(doc_id)
        self.retarget(doc_id)

    def invalidate_doc(self, doc_id: str) -> None:
        self._doc_cache.pop(doc_id, None)
        self._priority.pop(doc_id, None)
        self._paused.discard(doc_id)
        if doc_id in self._active_order:
            self._active_order.remove(doc_id)

    def retarget(self, doc_id: str) -> None:
        """Called after a settings change (or priority/resume): ensures the
        target engine's worker task exists and wakes it immediately so the
        new priority takes effect within one in-flight chunk."""
        asyncio.ensure_future(self._retarget_async(doc_id))

    async def _retarget_async(self, doc_id: str) -> None:
        cur = await self.db.execute("SELECT engine_id FROM documents WHERE id = ?", (doc_id,))
        row = await cur.fetchone()
        if row is None or row["engine_id"] is None:
            return
        self._ensure_engine_task(row["engine_id"])
        self._wake_engine(row["engine_id"])

    # -- engine worker loop ----------------------------------------------

    def _ensure_engine_task(self, engine_id: str) -> None:
        if self._stopping:
            return
        task = self._tasks.get(engine_id)
        if task is None or task.done():
            self._wake.setdefault(engine_id, asyncio.Event())
            self._reserved.setdefault(engine_id, set())
            self._tasks[engine_id] = asyncio.create_task(self._engine_loop(engine_id))

    def _wake_engine(self, engine_id: str) -> None:
        ev = self._wake.get(engine_id)
        if ev is not None:
            ev.set()

    async def _engine_loop(self, engine_id: str) -> None:
        concurrency = ENGINE_CONCURRENCY.get(engine_id, DEFAULT_CONCURRENCY)
        wake = self._wake[engine_id]
        reserved = self._reserved[engine_id]
        inflight: set[asyncio.Task] = set()
        try:
            while not self._stopping:
                while len(inflight) < concurrency:
                    job = await self._next_job(engine_id, reserved)
                    if job is None:
                        break
                    reserved.add(job["key"])
                    inflight.add(asyncio.create_task(self._run_job(engine_id, job, reserved)))

                if not inflight:
                    wake.clear()
                    try:
                        await asyncio.wait_for(wake.wait(), timeout=IDLE_POLL_S)
                    except asyncio.TimeoutError:
                        pass
                    continue

                done, pending = await asyncio.wait(
                    inflight, timeout=IDLE_POLL_S, return_when=asyncio.FIRST_COMPLETED
                )
                inflight = pending
                for t in done:
                    exc = t.exception()
                    if exc:
                        logger.exception("scheduler job failed", exc_info=exc)
        except asyncio.CancelledError:
            for t in inflight:
                t.cancel()
            raise

    # -- queue building --------------------------------------------------

    def _load_doc_data(self, doc_id: str) -> tuple[list[dict[str, Any]], dict[str, str]]:
        cached = self._doc_cache.get(doc_id)
        if cached is not None:
            return cached
        chunks_path = get_docs_dir() / doc_id / "chunks.json"
        text_path = get_docs_dir() / doc_id / "text.json"
        if not chunks_path.exists():
            return [], {}
        chunks = json.loads(chunks_path.read_text(encoding="utf-8"))
        block_kind: dict[str, str] = {}
        if text_path.exists():
            text_doc = json.loads(text_path.read_text(encoding="utf-8"))
            for b in text_doc.get("blocks", []):
                block_kind[b["id"]] = b["kind"]
        result = (chunks, block_kind)
        self._doc_cache[doc_id] = result
        return result

    @staticmethod
    def _position_index(position_sentence_id: str | None, chunks: list[dict[str, Any]]) -> int:
        if not position_sentence_id:
            return 0
        for c in chunks:
            if position_sentence_id in c.get("sentence_ids", ()):
                return c["index"]
        return 0

    @staticmethod
    def _is_skipped(chunk: dict[str, Any], block_kind: dict[str, str], doc_row: aiosqlite.Row) -> bool:
        kind = block_kind.get(chunk["block_id"])
        if kind == "caption":
            return bool(doc_row["skip_captions"])
        if kind == "footnote":
            return bool(doc_row["skip_footnotes"])
        if kind == "table":
            return bool(doc_row["skip_tables"])
        return False

    async def _docs_for_engine(self, engine_id: str) -> list[aiosqlite.Row]:
        cur = await self.db.execute(
            "SELECT * FROM documents WHERE engine_id = ? AND voice_id IS NOT NULL", (engine_id,)
        )
        return await cur.fetchall()

    async def _failed_chunk_ids(self, doc_id: str, engine_id: str, voice_id: str, speed: float) -> set[str]:
        """Chunks that hit `MAX_ATTEMPTS` and gave up — `audio_store.status`
        only ever reports ready/pending from the files on disk (there's no
        file for a failed chunk), so without this a permanently-failed
        chunk would be reselected forever."""
        cur = await self.db.execute(
            "SELECT chunk_id FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? "
            "AND status='failed'",
            (doc_id, engine_id, voice_id, speed),
        )
        return {r["chunk_id"] for r in await cur.fetchall()}

    async def _next_job(self, engine_id: str, reserved: set[tuple]) -> dict[str, Any] | None:
        docs = await self._docs_for_engine(engine_id)
        if not docs:
            return None

        def doc_rank(doc_id: str) -> int:
            try:
                return self._active_order.index(doc_id)
            except ValueError:
                return 10**9

        docs = sorted(docs, key=lambda d: doc_rank(d["id"]))

        best: tuple | None = None
        best_job: dict[str, Any] | None = None
        for rank_doc, doc in enumerate(docs):
            doc_id = doc["id"]
            if doc_id in self._paused:
                continue
            chunks, block_kind = self._load_doc_data(doc_id)
            if not chunks:
                continue
            voice_id, speed = doc["voice_id"], doc["speed"]
            pos_index = self._position_index(doc["position_sentence_id"], chunks)
            pri_list = self._priority.get(doc_id, [])
            failed_ids = await self._failed_chunk_ids(doc_id, engine_id, voice_id, speed)

            for chunk in chunks:
                key = (doc_id, chunk["id"], engine_id, voice_id, speed)
                if key in reserved or chunk["id"] in failed_ids:
                    continue
                if audio_store.status(chunk, doc_id, engine_id, voice_id, speed) == "ready":
                    continue

                if chunk["id"] in pri_list:
                    tier = (0, rank_doc, pri_list.index(chunk["id"]))
                elif self._is_skipped(chunk, block_kind, doc):
                    tier = (999, rank_doc, chunk["index"])
                elif rank_doc == 0 and chunk["index"] >= pos_index:
                    tier = (1, chunk["index"] - pos_index, 0)
                else:
                    tier = (3, rank_doc, chunk["index"])

                if best is None or tier < best:
                    best = tier
                    best_job = {"key": key, "doc": doc, "chunk": chunk, "voice_id": voice_id, "speed": speed}

        return best_job

    # -- running one job --------------------------------------------------

    @staticmethod
    def _guard_degraded(text: str, duration_s: float) -> bool:
        n = max(len(text), 1)
        return duration_s > n * GUARD_MAX_S_PER_CHAR or duration_s < n * GUARD_MIN_S_PER_CHAR

    async def _run_job(self, engine_id: str, job: dict[str, Any], reserved: set[tuple]) -> None:
        doc = job["doc"]
        chunk = job["chunk"]
        doc_id, chunk_id, voice_id, speed = doc["id"], chunk["id"], job["voice_id"], job["speed"]
        try:
            await audio_store.set_status(self.db, doc_id, chunk_id, engine_id, voice_id, speed, "synthesizing")
            await self.engines.acquire(engine_id)

            engine_info = self.engines.get_cached(engine_id) or {}
            supports_speed = engine_info.get("supports_speed", True)

            if not supports_speed and speed != 1.0:
                await self._ensure_base_speed(engine_id, doc, chunk)
                opath = await audio_store.derive_speed_variant(
                    doc_id=doc_id, chunk_id=chunk_id, engine_id=engine_id, voice_id=voice_id,
                    from_speed=1.0, to_speed=speed,
                )
                sidecar = audio_store.read_sidecar(doc_id, engine_id, voice_id, speed, chunk_id) or {}
                duration_s = sidecar.get("duration_s", 0.0)
                degraded = bool(sidecar.get("degraded"))
                timing_source_out = sidecar.get("timing_source", "none")
            else:
                synth = await self.engines.synthesize(engine_id, chunk["normalized_text"], voice_id, speed)
                words, timing_source_out = timings.compute_words(
                    chunk_text=chunk["text"],
                    chunk_normalized_text=chunk["normalized_text"],
                    engine_words=[w.model_dump() for w in synth.words] if synth.words else None,
                    engine_timing_source=synth.timing_source,
                    duration_s=synth.duration_s,
                )
                degraded = self._guard_degraded(chunk["text"], synth.duration_s)
                opath = await audio_store.write(
                    doc_id=doc_id, chunk_id=chunk_id, engine_id=engine_id, voice_id=voice_id, speed=speed,
                    synth=synth, words=words, timing_source=timing_source_out,
                    text_hash=chunk["text_hash"], degraded=degraded,
                )
                duration_s = synth.duration_s

            final_status = "degraded" if degraded else "ready"
            await audio_store.set_status(
                self.db, doc_id, chunk_id, engine_id, voice_id, speed, final_status,
                duration_s=duration_s, timing_source=timing_source_out, path=str(opath),
            )
            await self.bus.publish(
                f"doc:{doc_id}", "chunk.ready",
                {
                    "chunk_id": chunk_id, "engine_id": engine_id, "voice_id": voice_id,
                    "speed": speed, "duration_s": duration_s, "degraded": degraded,
                },
            )
        except asyncio.CancelledError:
            raise
        except httpx.HTTPStatusError as exc:
            # `EngineManager.synthesize` already retries 503s/connection
            # errors/5xx internally, so a 4xx getting here means the
            # *input* is the problem — e.g. the chunk's normalized_text
            # grew past the engine's max_chars after number/abbreviation
            # expansion, even though the source text fit under the limit
            # (a known textpipe/engine sizing gap). Retrying identical
            # input against a deterministic engine can't succeed, so give
            # up immediately instead of burning MAX_ATTEMPTS retries on a
            # guaranteed-permanent failure. A repeated 5xx (already retried
            # inside `synthesize`) falls through to the normal
            # attempts-based retry/fail path instead.
            permanent = exc.response is not None and exc.response.status_code < 500
            if permanent:
                logger.error("synthesis permanently failed for %s/%s: %s", doc_id, chunk_id, exc)
                await audio_store.set_status(
                    self.db, doc_id, chunk_id, engine_id, voice_id, speed, "failed",
                    error=str(exc), attempts=MAX_ATTEMPTS,
                )
                await self.bus.publish(
                    f"doc:{doc_id}", "chunk.failed",
                    {"chunk_id": chunk_id, "engine_id": engine_id, "voice_id": voice_id, "speed": speed, "error": str(exc)},
                )
            else:
                await self._record_transient_failure(doc_id, chunk_id, engine_id, voice_id, speed, exc)
        except Exception as exc:  # noqa: BLE001
            logger.exception("synthesis failed for %s/%s", doc_id, chunk_id)
            await self._record_transient_failure(doc_id, chunk_id, engine_id, voice_id, speed, exc)
        finally:
            reserved.discard(job["key"])
            self._wake_engine(engine_id)

    async def _record_transient_failure(
        self, doc_id: str, chunk_id: str, engine_id: str, voice_id: str, speed: float, exc: Exception
    ) -> None:
        """Shared attempts-counter path for failures that *might* succeed
        on a later try (repeated 5xx, connection errors, guard/derive
        issues) — up to `MAX_ATTEMPTS` before giving up."""
        attempts = await audio_store.increment_attempts(self.db, doc_id, chunk_id, engine_id, voice_id, speed)
        if attempts >= MAX_ATTEMPTS:
            await audio_store.set_status(
                self.db, doc_id, chunk_id, engine_id, voice_id, speed, "failed", error=str(exc)
            )
            await self.bus.publish(
                f"doc:{doc_id}", "chunk.failed",
                {"chunk_id": chunk_id, "engine_id": engine_id, "voice_id": voice_id, "speed": speed, "error": str(exc)},
            )
        else:
            await audio_store.set_status(
                self.db, doc_id, chunk_id, engine_id, voice_id, speed, "pending", error=str(exc)
            )

    async def _ensure_base_speed(self, engine_id: str, doc: aiosqlite.Row, chunk: dict[str, Any]) -> None:
        doc_id, chunk_id, voice_id = doc["id"], chunk["id"], doc["voice_id"]
        if audio_store.status(chunk, doc_id, engine_id, voice_id, 1.0) == "ready":
            return
        synth = await self.engines.synthesize(engine_id, chunk["normalized_text"], voice_id, 1.0)
        words, timing_source_out = timings.compute_words(
            chunk_text=chunk["text"],
            chunk_normalized_text=chunk["normalized_text"],
            engine_words=[w.model_dump() for w in synth.words] if synth.words else None,
            engine_timing_source=synth.timing_source,
            duration_s=synth.duration_s,
        )
        degraded = self._guard_degraded(chunk["text"], synth.duration_s)
        opath = await audio_store.write(
            doc_id=doc_id, chunk_id=chunk_id, engine_id=engine_id, voice_id=voice_id, speed=1.0,
            synth=synth, words=words, timing_source=timing_source_out,
            text_hash=chunk["text_hash"], degraded=degraded,
        )
        await audio_store.set_status(
            self.db, doc_id, chunk_id, engine_id, voice_id, 1.0,
            "degraded" if degraded else "ready",
            duration_s=synth.duration_s, timing_source=timing_source_out, path=str(opath),
        )
