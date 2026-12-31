"""The `Scheduler` facade: owns the shared state and the public control API,
and composes the queue selector, instance dispatcher, job runner and
completion listeners (see the package docstring)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any, Awaitable, Callable


from app.db import Database
from app.services import audio_store, chunk_store, early_text, text_checks
from app.services import scheduler as tunables  # tunables are read at call time
from app.services.background import start_task
from app.services.engines import EngineManager
from app.services.events import EventBus
from app.services.scheduler.completion import CompletionListeners, doc_fully_synthesized, doc_settled_with_failures
from app.services.scheduler.instance_loop import InstanceDispatcher
from app.services.scheduler.job_runner import JobRunner, _duration_guard_degraded, repair_landed_rows
from app.services.scheduler.queue_selection import QueueSelector

logger = logging.getLogger(__name__)

# `heal_drained_claim` re-checks a drained book at most this often.
HEAL_INTERVAL_S = 30.0


class Scheduler:
    def __init__(self, db: Database, bus: EventBus, engines: EngineManager) -> None:
        self.db = db
        self.bus = bus
        self.engines = engines

        # Dispatch tasks. `_tasks` holds each engine's RESERVED instance
        # (replica 0) keyed by bare engine id; `_background_tasks` holds the
        # other replicas keyed by instance id.
        self._tasks: dict[str, asyncio.Task] = {}
        self._background_tasks: dict[str, asyncio.Task] = {}
        # Keyed by INSTANCE id (the bare engine id for replica 0).
        self._wake: dict[str, asyncio.Event] = {}
        self._reserved: dict[str, set[tuple]] = {}  # instance_id -> in-flight job keys
        self._priority: dict[str, list[str]] = {}  # doc_id -> chunk_ids, most-recent-first
        # doc_id -> time.monotonic() of the last priority()/resume(): the
        # "currently playing" mark (see PLAYING_TTL_S).
        self._playing: dict[str, float] = {}
        # doc_id -> time.monotonic() of its last pause (see `is_listening`).
        self._paused_at: dict[str, float] = {}
        # Called with a doc id when it newly becomes the playing doc (see
        # `add_activation_listener`).
        self._activation_listeners: list[Callable[[str], None]] = []
        self._active_order: list[str] = []  # doc_ids, most-recently-touched first
        # doc_id -> the instances currently draining it as their claimed
        # document (every background instance works on the same top-ranked
        # book; see `InstanceDispatcher.claim_next_document`). Never holds
        # an empty set; always empty for a pool of 1.
        self._claimed_docs: dict[str, set[str]] = {}
        # Instance ids removed from the pool at runtime (engine scaling): a
        # job cancelled on one of them is a deliberate scale-down, not a
        # failure (see `JobRunner.run_job`).
        self._retired_instances: set[str] = set()
        # In-flight job key -> its task, and the keys cancelled because their
        # document switched voice (see `cancel_outdated_jobs`).
        self._job_tasks: dict[tuple, asyncio.Task] = {}
        self._outdated_jobs: set[tuple] = set()
        self._last_heal: dict[str, float] = {}  # doc_id -> monotonic, see heal_drained_claim

        self._queue = QueueSelector(
            db, engines,
            is_playing=self.is_playing,
            is_listening=self.is_listening,
            priority=self._priority,
            active_order=self._active_order,
            claimed_docs=self._claimed_docs,
            reserved_by_instance=self._reserved,
            is_deleted=lambda doc_id: doc_id in self._deleted_docs,
        )
        self._ready_cache = self._queue.ready_cache
        self._dispatcher = InstanceDispatcher(self)
        self._runner = JobRunner(self)
        self._completion = CompletionListeners()
        # Fired when a document's last non-ready part fails (see
        # `completion.doc_settled_with_failures`), so the queue republishes.
        self._stuck = CompletionListeners()

        # Insertion-ordered (dict used as an ordered set) so eviction is oldest-first.
        self._deleted_docs: dict[str, None] = {}
        self._stopping = False
        # Per-instance dispatch backoff (see `note_engine_unreachable`).
        self._engine_backoff_until: dict[str, float] = {}
        self._engine_backoff_delay: dict[str, float] = {}
        # Until when no instance dispatches, after audio couldn't be saved
        # (see `note_storage_failure`): the disk is shared by all of them.
        self._storage_wait_until: float = 0.0
        # Per-chunk re-arm bookkeeping, keyed by (doc_id, chunk_id,
        # engine_id, voice_id, speed): rounds already spent, and the
        # `time.monotonic()` deadline of the next re-arm. In-memory only;
        # losing it on restart just resets a chunk's round count.
        self._rearm_rounds: dict[tuple, int] = {}
        self._rearm_next_at: dict[tuple, float] = {}
        # `(time.monotonic(), engine_id)` of each chunk that landed
        # ready/degraded (backs `recent_chunk_rate`), and the time of the
        # last such chunk per doc (backs `active_doc_ids`).
        self._chunk_completions: deque[tuple[float, str]] = deque(maxlen=64)
        self._last_active: dict[str, float] = {}
        self._last_instance: dict[str, str] = {}  # which engine made it
        # Seconds of audio each engine has made since start (backs
        # `audio_seconds_made`, the engine pool's throughput measure).
        self._audio_made: dict[str, float] = {}

        # `EngineManager` calls this back when `engine_id`'s merged
        # availability recovers from unreachable/error.
        self.engines.add_recovery_listener(self.reset_failed_for_engine)

    # -- lifecycle -----------------------------------------------------

    async def start(self) -> None:
        """Restores persisted `vram_reserve_mb` (the engine
        manager otherwise starts from its in-memory defaults on every
        restart) and creates dispatch tasks for every engine already
        referenced by a document. Reads the `settings` row directly since
        `routers/settings.py` only runs in response to a request."""
        cur = await self.db.execute("SELECT vram_reserve_mb, skip_credits, start_at_body, downloads_paused FROM settings WHERE id = 1")
        row = await cur.fetchone()
        if row is not None:
            self._queue.skip_credits = bool(row["skip_credits"])
            self._queue.start_at_body = bool(row["start_at_body"])
            self._queue.downloads_paused = bool(row["downloads_paused"])
        if row is not None and row["vram_reserve_mb"] != self.engines.vram_reserve_mb:
            self.engines.set_vram_reserve_mb(row["vram_reserve_mb"])

        await self._runner.heal_normalizer_mismatch_failures()

        cur = await self.db.execute("SELECT DISTINCT engine_id FROM documents WHERE engine_id IS NOT NULL")
        for row in await cur.fetchall():
            self._ensure_engine_task(row["engine_id"])

    async def stop(self) -> None:
        self._stopping = True
        for ev in self._wake.values():
            ev.set()
        tasks = list(self._tasks.values()) + list(self._background_tasks.values())
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # The parts being made still record how they ended: before the caller
        # closes the database. Bounded: one can be in a slow disk write.
        jobs = list(self._job_tasks.values())
        for t in jobs:
            if not t.cancelling():  # a second one would cut that recording short
                t.cancel()
        if jobs:
            await asyncio.wait(jobs, timeout=5.0)

    # -- external API (called from routers) -----------------------------

    def touch(self, doc_id: str) -> None:
        """Marks `doc_id` as the most recently interacted-with document --
        used to rank it above other open docs targeting the same engine."""
        if doc_id in self._active_order:
            self._active_order.remove(doc_id)
        self._active_order.insert(0, doc_id)

    def priority(self, doc_id: str, chunk_ids: list[str], background: bool = False) -> None:
        """Marks `chunk_ids` as wanted next. `background=True` (the phone's
        download manager, for a book it already queued via `synthesis/all`)
        is ignored: the queue order already covers it, and marking the doc
        playing or touched would let it outrank the queue."""
        if background:
            return
        # An explicit request must never be skipped because of a stale
        # "already ready" memo (the file may be gone).
        for cid in chunk_ids:
            self.forget_chunk(doc_id, cid)
        lst = self._priority.setdefault(doc_id, [])
        for cid in reversed(chunk_ids):
            if cid in lst:
                lst.remove(cid)
            lst.insert(0, cid)
        self._mark_playing(doc_id)
        self.touch(doc_id)
        self.retarget(doc_id)

    def add_activation_listener(self, cb: Callable[[str], None]) -> None:
        """`cb(doc_id)` fires (synchronously, inside the request) when a doc
        newly becomes the playing doc -- it held no playing mark before.
        Used to purge 'stream'-mode audio of the book that was left
        (`audio_retention.purge_stream_docs`)."""
        self._activation_listeners.append(cb)

    def _mark_playing(self, doc_id: str) -> None:
        newly = not self.is_playing(doc_id)
        self._playing[doc_id] = time.monotonic()
        if newly:
            for cb in self._activation_listeners:
                try:
                    cb(doc_id)
                except Exception:  # noqa: BLE001 - a listener must never break playback
                    logger.warning("activation listener failed", exc_info=True)

    def pause(self, doc_id: str) -> None:
        """The client stopped playing `doc_id`: drop its playing mark. A doc
        opted into background synthesis keeps going regardless."""
        if self.is_playing(doc_id):
            self._paused_at = {doc_id: time.monotonic()}  # only the last one counts
        self._playing.pop(doc_id, None)

    def resume(self, doc_id: str) -> None:
        """The client started playing `doc_id`: mark it playing and wake its
        engine."""
        self._mark_playing(doc_id)
        self.touch(doc_id)
        self.retarget(doc_id)

    def is_playing(self, doc_id: str) -> bool:
        """Whether `doc_id` currently holds an unexpired playing mark."""
        at = self._playing.get(doc_id)
        if at is None:
            return False
        if time.monotonic() - at > tunables.PLAYING_TTL_S:
            self._playing.pop(doc_id, None)
            return False
        return True

    def is_listening(self, doc_id: str) -> bool:
        """Playing, or paused less than `LISTENING_GRACE_S` ago with nothing
        else playing since."""
        if self.is_playing(doc_id):
            return True
        at = self._paused_at.get(doc_id)
        return (
            at is not None
            and time.monotonic() - at <= tunables.LISTENING_GRACE_S
            and self.playing_doc_id() is None
        )

    def playing_doc_id(self) -> str | None:
        """The doc being listened to right now, if any -- a *global* notion
        (unlike the per-engine eligibility list), used for the generation
        panel's `playing_doc_id`. Most recently touched first; falls back to
        scanning `_playing` directly so a playing doc missing from
        `_active_order` is never silently reported as "nothing playing"."""
        for doc_id in self._active_order:
            if self.is_playing(doc_id):
                return doc_id
        for doc_id in list(self._playing.keys()):
            if self.is_playing(doc_id):
                return doc_id
        return None

    def invalidate_doc(self, doc_id: str) -> None:
        self._queue.invalidate_doc(doc_id)
        self._priority.pop(doc_id, None)
        if doc_id in self._active_order:
            self._active_order.remove(doc_id)
        self._rearm_rounds = {k: v for k, v in self._rearm_rounds.items() if k[0] != doc_id}
        self._rearm_next_at = {k: v for k, v in self._rearm_next_at.items() if k[0] != doc_id}
        self._last_active.pop(doc_id, None)
        self._last_instance.pop(doc_id, None)

    def _evict_deleted_docs(self) -> None:
        """Caps `_deleted_docs` at 256 entries by evicting the oldest ones
        that have no in-flight jobs."""
        if len(self._deleted_docs) <= 256:
            return
        reserved_doc_ids: set[str] = set()
        for reserved in self._reserved.values():
            reserved_doc_ids.update(k[0] for k in reserved)
        # `_deleted_docs` is an insertion-ordered dict, so this evicts oldest first.
        to_evict = [doc_id for doc_id in self._deleted_docs if doc_id not in reserved_doc_ids]
        for doc_id in to_evict:
            if len(self._deleted_docs) <= 256:
                break
            self._deleted_docs.pop(doc_id, None)

    def stop_document(self, doc_id: str) -> None:
        """Marks a document as deleted so in-flight synthesis jobs discard
        their results instead of writing to the deleted directory, and
        clears its reservations and any instance claim on it."""
        # Re-adding moves it to the newest position.
        self._deleted_docs.pop(doc_id, None)
        self._deleted_docs[doc_id] = None
        self._playing.pop(doc_id, None)
        self._paused_at.pop(doc_id, None)
        self._evict_deleted_docs()
        self.invalidate_doc(doc_id)
        for reserved in self._reserved.values():
            reserved -= {k for k in reserved if k[0] == doc_id}
        self._claimed_docs.pop(doc_id, None)

    def resume_document(self, doc_id: str) -> None:
        """Reverses `stop_document`'s deletion mark for a document that was
        only paused. `POST .../reextract` calls `stop_document` first so
        in-flight jobs don't race the rewrite of `chunks.json` / `text.json`,
        then this once the new files are in place. Invalidates the caches
        again, since anything that queried the doc while it was paused may
        have repopulated them from the old files."""
        self._deleted_docs.pop(doc_id, None)
        self.invalidate_doc(doc_id)
        self.retarget(doc_id)

    def forget_chunk(self, doc_id: str, chunk_id: str) -> None:
        """Drops the ready memo for one chunk so it is re-synthesized if
        requested again (cached audio deleted manually or by prune)."""
        self._queue.forget_chunk(doc_id, chunk_id)

    def forget_audio(self, doc_id: str) -> None:
        """`forget_chunk` for all of the book, in every voice: some of its
        audio was deleted. A part remembered as ready is never made again,
        so a book back in a voice that was deleted stayed at what was left."""
        self._queue.ready_cache.discard_doc(doc_id)

    async def rearm_failed_for_priority(
        self, doc_id: str, chunk_ids: list[str], engine_id: str, voice_id: str, speed: float = audio_store.BASE_SPEED
    ) -> int:
        return await self._runner.rearm_failed_for_priority(doc_id, chunk_ids, engine_id, voice_id, speed)

    async def reset_failed_for_engine(self, engine_id: str) -> None:
        await self._runner.reset_failed_for_engine(engine_id)

    def transient_retry_after_s(
        self, doc_id: str, chunk_id: str, engine_id: str, voice_id: str, speed: float
    ) -> int:
        return self._runner.transient_retry_after_s(doc_id, chunk_id, engine_id, voice_id, speed)

    async def _maybe_rearm_transient_failures(self, engine_id: str) -> bool:
        return await self._runner.maybe_rearm_transient_failures(engine_id)

    def retarget(self, doc_id: str) -> None:
        """Called after a settings change (or priority/resume): ensures the
        target engine's worker tasks exist, cancels the document's in-flight
        jobs for a previous engine/voice and wakes the workers. The new
        voice is dispatched at once; an engine can't interrupt a part it is
        already generating, so it starts after at most one old part."""
        start_task(self._retarget_async(doc_id))

    async def _retarget_async(self, doc_id: str) -> None:
        cur = await self.db.execute("SELECT engine_id, voice_id FROM documents WHERE id = ?", (doc_id,))
        row = await cur.fetchone()
        if row is None or row["engine_id"] is None:
            return
        if row["voice_id"] is not None:
            self.cancel_outdated_jobs(doc_id, row["engine_id"], row["voice_id"])
        self._ensure_engine_task(row["engine_id"])
        self._wake_engine(row["engine_id"])

    def text_changed(self, doc_id: str) -> None:
        """The book's chunks were rewritten in place: its language changed,
        so some parts are spoken differently (#226). Forgets what was read
        from the old chunks, cancels the book's parts being made (they go
        back to `pending` without counting an attempt, as after a voice
        switch) and dispatches again from the new ones. A job that slips
        through is caught by `JobRunner._text_changed`."""
        self.invalidate_doc(doc_id)
        for key, task in list(self._job_tasks.items()):
            if key[0] == doc_id and not task.done():
                self._outdated_jobs.add(key)
                task.cancel()
        self.retarget(doc_id)

    def cancel_outdated_jobs(self, doc_id: str, engine_id: str, voice_id: str) -> int:
        """Cancels `doc_id`'s in-flight jobs for any other engine/voice: the
        listener switched, and their audio would only hold up the new
        voice. They go back to `pending` without counting an attempt (see
        `JobRunner.run_job`). Other documents' jobs are left alone. Returns
        how many were cancelled."""
        n = 0
        for key, task in list(self._job_tasks.items()):
            if key[0] == doc_id and key[2:4] != (engine_id, voice_id) and not task.done():
                self._outdated_jobs.add(key)
                task.cancel()
                n += 1
        return n

    # -- dispatch (see instance_loop.InstanceDispatcher) -----------------

    def _ensure_engine_task(self, engine_id: str) -> None:
        self._dispatcher.ensure_engine_task(engine_id)

    async def sync_pool(self, engine_id: str, removed_instance_ids: list[str]) -> None:
        """Applies a runtime pool change (`EngineManager.set_pool_sockets`):
        cancels the loops of removed instances (their in-flight chunks are
        cancelled without counting an attempt; their claimed book goes back
        to the queue) and starts loops for new ones."""
        tasks = []
        for iid in removed_instance_ids:
            self._retired_instances.add(iid)
            task = self._background_tasks.pop(iid, None)
            if task is not None:
                task.cancel()
                tasks.append(task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for iid in removed_instance_ids:
            # Belt and braces: a claim still pointing at a dead instance
            # would make that book unclaimable.
            for doc_id in [d for d, owners in self._claimed_docs.items() if iid in owners]:
                self._dispatcher.release_claim(doc_id, iid)
            for d in (self._wake, self._reserved, self._engine_backoff_until, self._engine_backoff_delay):
                d.pop(iid, None)
        # An index can be reused by a later instance: it is live again.
        for inst in self.engines._pool(self.engines.configs[engine_id]):
            self._retired_instances.discard(inst.instance_id)
        self._ensure_engine_task(engine_id)
        self._dispatcher.wake_all()

    def _wake_instance(self, instance_id: str) -> None:
        self._dispatcher.wake_instance(instance_id)

    def _wake_engine(self, engine_id: str) -> None:
        self._dispatcher.wake_engine(engine_id)

    def wake_all_engines(self) -> None:
        """Wakes every existing instance loop, reserved and background, for
        every engine, so a settings change takes effect within one tick. A no-op for an engine
        with no task yet; `retarget()` creates one on demand."""
        self._dispatcher.wake_all()

    def set_skip_credits(self, value: bool) -> None:
        """Updates the cached global `skip_credits` setting and wakes every
        instance loop so the queue is re-ranked within one tick."""
        self._queue.skip_credits = bool(value)
        self._dispatcher.wake_all()

    @property
    def downloads_paused(self) -> bool:
        """Whether "Pause all downloads" is on (cached `settings.downloads_
        paused`); read by `services/generation.py::queue_state`."""
        return self._queue.downloads_paused

    def prepare_now(self, doc_id: str | None) -> None:
        """Puts a queued book before everything, also before the one being
        listened to, which then only keeps its buffer
        (`QueueSelector.forced_book`). None: the usual order again. In memory
        only: after a restart its place at the top of the queue is left."""
        self._queue.forced_doc_id = doc_id
        self._dispatcher.wake_all()

    @property
    def forced_doc_id(self) -> str | None:
        return self._queue.forced_doc_id

    def set_downloads_paused(self, value: bool) -> None:
        """Updates the cached global `downloads_paused` setting and wakes
        every loop: pausing stops background dispatch within one tick,
        resuming restarts the queued books' synthesis without waiting out
        `IDLE_POLL_S`. (An in-flight chunk finishes; nothing new starts.)"""
        self._queue.downloads_paused = bool(value)
        self._dispatcher.wake_all()

    def set_start_at_body(self, value: bool) -> None:
        """Updates the cached global `start_at_body` setting and re-ranks."""
        self._queue.start_at_body = bool(value)
        self._dispatcher.wake_all()

    def _release_claim(self, doc_id: str, instance_id: str) -> None:
        self._dispatcher.release_claim(doc_id, instance_id)

    async def _claim_next_document(self, engine_id: str, instance_id: str) -> str | None:
        return await self._dispatcher.claim_next_document(engine_id, instance_id)

    def _note_engine_unreachable(self, instance_id: str) -> None:
        self._dispatcher.note_engine_unreachable(instance_id)

    def _note_storage_failure(self) -> None:
        self._dispatcher.note_storage_failure()

    async def _instance_loop(self, engine_id: str, instance_id: str) -> None:
        await self._dispatcher.run(engine_id, instance_id)

    # -- queue (see queue_selection.QueueSelector) -----------------------

    async def _next_job(
        self,
        instance_id: str,
        reserved: set[tuple],
        *,
        assigned_doc_id: str | None = None,
        priority_position_only: bool = False,
    ) -> dict[str, Any] | None:
        return await self._queue.next_job(
            instance_id, reserved,
            assigned_doc_id=assigned_doc_id, priority_position_only=priority_position_only,
        )

    # -- running a job and completion (see job_runner, completion) ------------

    @staticmethod
    def _guard_degraded(text: str, duration_s: float) -> bool:
        return _duration_guard_degraded(text, duration_s)

    async def _run_job(self, instance_id: str, job: dict[str, Any], reserved: set[tuple]) -> None:
        await self._runner.run_job(instance_id, job, reserved)

    def add_completion_listener(self, cb: Callable[[str], Awaitable[object]]) -> None:
        """Registers `cb` to be awaited the moment a *queued* document's own
        (engine, voice, speed) has no non-ready chunk left. Wired in
        `app/startup.py`'s lifespan to `services/generation.py::
        handle_doc_complete`, which dequeues the document and publishes the
        panel's SSE event."""
        self._completion.add(cb)

    def add_stuck_listener(self, cb: Callable[[str], Awaitable[object]]) -> None:
        """`cb(doc_id)` is awaited when a document ends up with failed parts
        and nothing left to synthesize (it will show as "failed" in the
        generation queue)."""
        self._stuck.add(cb)

    async def _notify_doc_stuck_if_settled(self, doc_id: str, engine_id: str, voice_id: str) -> None:
        try:
            chunks = await self._wanted_chunks(doc_id)
            if await doc_settled_with_failures(self.db, chunks, doc_id, engine_id, voice_id):
                await self._stuck.notify(doc_id)
        except Exception:
            logger.exception("stuck-document check failed for doc %s", doc_id)

    async def _doc_fully_synthesized(self, doc_id: str, engine_id: str, voice_id: str) -> bool:
        if early_text.is_open(doc_id):
            return False  # more chunks are coming
        if text_checks.waits(doc_id):
            return False  # some may have to be made again
        chunks = await self._wanted_chunks(doc_id)
        return await doc_fully_synthesized(self.db, chunks, doc_id, engine_id, voice_id)

    async def _wanted_chunks(self, doc_id: str) -> list[dict[str, Any]]:
        """The chunks preparing `doc_id` covers: all, or those from the
        point it was queued at on (`documents.prepare_from_sentence_id`)."""
        chunks, _block_kind = self._queue.load_doc_data(doc_id)
        cur = await self.db.execute("SELECT prepare_from_sentence_id FROM documents WHERE id = ?", (doc_id,))
        row = await cur.fetchone()
        return chunk_store.chunks_from(chunks, row["prepare_from_sentence_id"] if row else None)

    async def _notify_doc_complete(self, doc_id: str) -> None:
        await self._completion.notify(doc_id)

    async def complete_finished_queued_docs(self) -> list[str]:
        """Fires completion for every queued document whose chunks are all
        `ready`/`degraded` already. Completion is normally triggered by a
        chunk landing, so a book that became complete any other way (a
        status repaired at startup) would otherwise never leave the queue.
        Called once from `app.startup` after the completion listeners are
        registered. Returns the doc ids completed."""
        cur = await self.db.execute(
            "SELECT id FROM documents WHERE background_synthesis = 1 AND deleted_at IS NULL"
        )
        done = [row["id"] for row in await cur.fetchall() if await self.complete_if_finished(row["id"])]
        if done:
            logger.info("completed %d already-prepared queued book(s)", len(done))
        return done

    async def complete_if_finished(self, doc_id: str) -> bool:
        """Fires completion for `doc_id` if it is queued and every chunk is
        already there in its current voice: e.g. a downloaded book switched
        back to a voice it is still fully stored in, where no chunk will
        ever land to trigger it. Returns whether it fired. Never raises."""
        try:
            if not await self.queued_and_finished(doc_id):
                return False
            await self._notify_doc_complete(doc_id)
            return True
        except Exception:  # noqa: BLE001 - one bad doc must not stop a sweep
            logger.exception("completion check failed for doc %s", doc_id)
            return False

    async def queued_and_finished(self, doc_id: str) -> bool:
        """Whether `doc_id` is queued with every part it was queued for made,
        in the voice it has now. Not while its text is being read: a book
        without chunks yet has nothing missing either."""
        cur = await self.db.execute(
            "SELECT engine_id, voice_id FROM documents WHERE id = ? AND background_synthesis = 1 "
            "AND deleted_at IS NULL AND status = 'ready' AND engine_id IS NOT NULL AND voice_id IS NOT NULL",
            (doc_id,),
        )
        row = await cur.fetchone()
        return row is not None and await self._doc_fully_synthesized(doc_id, row["engine_id"], row["voice_id"])

    async def heal_drained_claim(self, doc_id: str) -> bool:
        """An instance's claimed queued book had nothing left to dispatch.
        Normally it is complete (its last chunk's landing already fired
        completion) or stuck on failed parts. If instead a row says
        `pending` while its audio is on disk, the book would sit at the
        head of the queue forever, claimed and released by every engine:
        repair those rows. Then complete the book if it is all there, also
        when nothing needed repair: its completion can have been missed.
        At most once per `HEAL_INTERVAL_S` per book. Returns whether the
        book completed. Never raises."""
        now = time.monotonic()
        if now - self._last_heal.get(doc_id, -HEAL_INTERVAL_S) < HEAL_INTERVAL_S:
            return False
        self._last_heal[doc_id] = now
        try:
            cur = await self.db.execute(
                "SELECT engine_id, voice_id FROM documents WHERE id = ? AND background_synthesis = 1 "
                "AND deleted_at IS NULL AND engine_id IS NOT NULL AND voice_id IS NOT NULL",
                (doc_id,),
            )
            row = await cur.fetchone()
            if row is None:
                return False
            chunks, _kinds = self._queue.load_doc_data(doc_id)
            await repair_landed_rows(self.db, chunks, doc_id, row["engine_id"], row["voice_id"])
        except Exception:  # noqa: BLE001 - best effort; the next drain retries
            logger.exception("repairing drained queued doc %s failed", doc_id)
            return False
        if await self.complete_if_finished(doc_id):
            return True
        # Not all there, and still nothing to hand out: it may only be
        # remembered as ready (audio deleted by hand, say). Looked at afresh
        # the next time round.
        self.forget_audio(doc_id)
        return False

    async def heal_queued(self, engine_id: str) -> bool:
        """`heal_drained_claim` for every queued book of `engine_id`, once
        there is nothing left to dispatch for any of them. Returns whether
        one completed."""
        if self.downloads_paused:
            return False
        cur = await self.db.execute(
            "SELECT id FROM documents WHERE background_synthesis = 1 AND deleted_at IS NULL AND engine_id = ?",
            (engine_id,),
        )
        healed = False
        for row in await cur.fetchall():
            healed = await self.heal_drained_claim(row["id"]) or healed
        return healed

    # -- observed state, for the generation panel --------------------------

    def active_doc_ids(self) -> set[str]:
        """The doc_ids the scheduler is ACTUALLY synthesizing for right now,
        or was within the last `ACTIVE_DOC_GRACE_S` seconds -- the observed
        ground truth behind `services/generation.py::queue_state`'s per-item
        `state`, rather than a guess from queue position.

        `_reserved`'s in-flight keys are the answer for this instant; the
        `_last_active` grace window bridges the gap between one chunk's
        reservation being released and the next being made.

        While the graphics card is full (`books_wait`) only what `next_job` still hands out counts, the
        book that is listened to and read on the CPU (ADR 56), so a queue slot
        never reads "generating" after dispatch has actually stopped."""
        now = time.monotonic()
        active = {(key[0], instance_id) for instance_id, reserved in self._reserved.items() for key in reserved}
        active |= {
            (doc_id, self._last_instance.get(doc_id, ""))
            for doc_id, at in self._last_active.items() if now - at <= tunables.ACTIVE_DOC_GRACE_S
        }
        active = {
            (d, i) for d, i in active
            if not self.engines.books_wait(i) or (self.is_playing(d) and self.engines.listener_goes_on(i))
        }
        return {doc_id for doc_id, _ in active}

    async def held(self) -> bool:
        """Whether the queue waits for room on the graphics card: with the voice
        of the book whose turn it is."""
        book = await self._queue.current_book()
        if book is None:  # nothing to prepare, or the one that is listened to
            rows = await self.db.execute_fetchall(
                "SELECT engine_id FROM documents WHERE queue_position IS NOT NULL AND deleted_at IS NULL "
                "ORDER BY queue_position, rowid LIMIT 1"
            )
            if not rows:
                return self.engines.vram_pressure
            book = rows[0]
        return self.engines.books_wait(book["engine_id"] or "")

    async def playing_waits(self) -> bool:
        """Whether who listens gets no new audio because the voice needs room on
        the graphics card. Not when all they will hear soon is made."""
        doc_id = self.playing_doc_id()
        if doc_id is None:
            return False
        rows = await self.db.execute_fetchall(
            "SELECT * FROM documents WHERE id = ? AND deleted_at IS NULL "
            "AND engine_id IS NOT NULL AND voice_id IS NOT NULL",
            (doc_id,),
        )
        if not rows:
            return False
        engine_id = rows[0]["engine_id"]
        if not self.engines.books_wait(engine_id) or self.engines.listener_goes_on(engine_id):
            return False
        return await self._queue.misses_ahead(rows[0])

    def audio_seconds_made(self, engine_id: str) -> float:
        """Seconds of audio `engine_id` has made since start: the pool's
        throughput measure (engine_scaler.py). Audio, not parts, so long
        and short parts weigh what they cost."""
        return self._audio_made.get(engine_id, 0.0)

    def recent_chunk_rate(self) -> float | None:
        """Chunks/second for the panel's ETA, over the current run only: the
        newest completions back to the first one that came from another
        engine or before a pause (a gap over `RATE_GAP_S` and several times
        the run's own typical interval). Without that cut, parts of the
        previous book or model an hour ago stretch the window and the ETA
        reads days. None -- never a fabricated number -- when the run has
        fewer than `MIN_RATE_SAMPLES` completions, the newest is older than
        `RATE_STALE_S`, or all samples landed at the same instant."""
        samples = list(self._chunk_completions)
        if len(samples) < tunables.MIN_RATE_SAMPLES:
            return None
        newest, engine = samples[-1]
        if time.monotonic() - newest > tunables.RATE_STALE_S:
            return None
        run = [newest]
        gaps: list[float] = []
        for at, eng in reversed(samples[:-1]):
            if eng != engine:
                break
            gap = run[-1] - at
            if not gaps:
                # Nothing to compare the first interval with yet.
                if gap > tunables.RATE_STALE_S:
                    break
            elif gap > tunables.RATE_GAP_S and gap > tunables.RATE_GAP_FACTOR * sorted(gaps)[len(gaps) // 2]:
                break
            gaps.append(gap)
            run.append(at)
        if len(run) < tunables.MIN_RATE_SAMPLES:
            return None
        elapsed = run[0] - run[-1]
        if elapsed <= 0:
            return None
        return (len(run) - 1) / elapsed
