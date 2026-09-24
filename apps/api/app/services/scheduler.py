"""The synthesis scheduler: one `asyncio.Task` per engine id, pulling from a
*derived* queue (chunks lacking ready audio for their doc's active
`(engine, voice, speed)`) — nothing is lost on restart since the queue is
recomputed from `documents` + `chunk_audio` + the on-disk cache every tick,
never persisted as its own list.

Priority, per the plan, the M3 brief, and the M11 generation-queue spec,
in order:
  1. explicit `POST .../synthesis/priority` requests (most recent first)
  2. forward fill from the doc's reading position, for the doc's own
     (engine, voice, speed)
  3. export jobs (stub: none exist yet)
  4. other open docs with settings set, ranked by `_doc_rank_key`: the doc
     actually being *played* right now always outranks the queue (ties
     among several simultaneously-playing docs break by `_active_order`,
     most-recently-touched first -- the old ranking, kept as a tiebreak
     only); every other eligible doc is a *queued* one (`documents.
     background_synthesis = 1`), ordered by `documents.queue_position`
     ascending -- explicit, user-controlled intent (see `app/services/
     generation.py`), not touch recency.

Within a single doc's own chunks, ones that are "skippable and currently
skipped" (caption/footnote/metadata/table whose `skip_*` is on --
metadata keys off `skip_front_matter`, footnote off `skip_footnotes`) are
deprioritized to the very end of THAT doc's own queue, not excluded — so
they don't need to be resynthesized should skip settings later change.
And a queued doc is drained to 100% -- including its own skipped chunks --
before the next queued doc's backlog starts at all: "generate this book"
means the whole book, so a book the user explicitly queued must not sit
at 90% forever while several other queued books' front matter/footnotes
(skipped by default) trickle along beside it. See `_next_job`'s per-tier
candidate generators below for exactly how.

Re-evaluated after every completed chunk (or on an explicit wake) so a seek
retargets within one in-flight chunk's synth time.

`EngineManager.gpu_mode` ("full"|"shared"|"paused", see `services/
engines.py`) gates dispatch in `_next_job`: "paused" hands out no jobs at
all, "shared" caps forward-fill to `SHARED_MODE_MAX_LOOKAHEAD` chunks and
only for the actively-playing document (rank_doc 0), "full" is today's
unbounded-forward-fill-for-every-open-doc behavior.

`EngineManager.vram_pressure` (the VRAM governor's "some other process
alone exceeds the VRAM budget, even with every engine unloaded" flag) gates
`_next_job`/`_run_job` the same way "paused" does, independent of the
user's stored `gpu_mode` — see `services/engines.py`'s module docstring for
the governor's admission/shedding policy.

`active_doc_ids()` (below) is the OBSERVED (not guessed) answer to "what is
this scheduler actually synthesizing right now" -- ground truth from
`_reserved` plus a short anti-flicker grace window (`ACTIVE_DOC_GRACE_S`).
`app/services/generation.py::queue_state` uses it to set each queued item's
`state` and the panel's `active_doc_id`/`playing_item`, so the generation
panel reports what the GPU is doing rather than inferring it from queue
position -- see that module for the bug this replaced.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import shutil
import time
from bisect import bisect_left
from collections import deque
from typing import Any, Awaitable, Callable

import aiosqlite
import httpx

from app.config import get_docs_dir, get_scheduler_lookahead
from app.services import audio_store, timings
from app.services.engines import EngineManager, EngineUnreachableError
from app.services.events import EventBus

logger = logging.getLogger(__name__)

DEFAULT_CONCURRENCY = 1
# Kokoro overlaps one request's CPU phase (G2P) with another's GPU phase --
# see `engines/common/server.py`'s two locks -- so it wants one more
# in-flight request than there are phases to keep the GPU fed while the
# next chunk is being phonemized and the previous one encoded.
ENGINE_CONCURRENCY = {"kokoro": 3}
MAX_ATTEMPTS = 3
IDLE_POLL_S = 2.0

# A document is *eligible* for synthesis only while it's being played
# (`priority()`/`resume()` mark it playing, `pause()` un-marks it) or has
# `documents.background_synthesis = 1` ("Generate" on its library card).
# Merely opening a book, or having it in the library, never starts the
# GPU. The playing mark expires on its own after this long without a
# refresh (a playing client re-posts priority every chunk; a tab that
# vanished without pausing shouldn't keep a forward-fill going forever).
PLAYING_TTL_S = 15 * 60

# `gpu_mode="shared"` (see `EngineManager.set_gpu_mode`) caps forward-fill
# lookahead to "just enough chunks ahead to keep playback gapless" — the
# smaller of this hard cap and the (previously unused) `SCHEDULER_LOOKAHEAD`
# env var, so an operator can tighten it further but never loosen it past
# what "shared" is supposed to mean. "full" mode is unaffected (unbounded
# forward-fill, today's behavior).
SHARED_MODE_MAX_LOOKAHEAD = 2

# A failed/pending chunk_audio row's `error` is tagged with this prefix when
# the failure was engine-side (unreachable, or a reachable engine erroring)
# rather than a permanent bad-input 4xx — `reset_failed_for_engine` and
# `routers/audio.py`'s 404-vs-410 branch both key off this tag to decide
# whether a `failed` row is safe to resurrect once the engine is reachable
# again. A plain (untagged) `failed` error means either a permanent 4xx or
# an unexpected internal bug — neither should auto-retry just because the
# engine came back.
TRANSIENT_ERROR_PREFIX = "[transient] "

# Per-engine dispatch backoff (capped exponential) applied by `_engine_loop`
# after an unreachable/erroring engine failure — see `_note_engine_
# unreachable`. Keeps a dead container from being hammered with a fresh
# `/load` + `/synthesize` attempt every dispatch tick (the observed live
# bug: 3 chunk attempts within seconds of `docker compose stop`).
ENGINE_BACKOFF_BASE_S = 2.0
ENGINE_BACKOFF_CAP_S = 30.0

# `_maybe_rearm_transient_failures`'s per-chunk re-arm delay (capped
# exponential, same shape as the engine backoff above but tracked per
# chunk key rather than per engine) and the number of times it will
# re-arm the same chunk before giving up for good. Covers the bug where
# `/health` stays fine while `/synthesize` keeps 500ing: `reset_failed_
# for_engine` only fires on an unreachable/error -> reachable *health*
# transition, so a chunk that gave up while the engine looked reachable
# the whole time would otherwise never come back. `REARM_BASE_DELAY_S`
# deliberately matches the `Retry-After` `routers/audio.py` has always
# sent for this case (a plain "2") so a chunk that hasn't been scheduled
# for a re-arm yet still gets a sensible header value from `Scheduler.
# transient_retry_after_s`.
REARM_BASE_DELAY_S = 2.0
REARM_CAP_DELAY_S = 30.0
MAX_REARM_ROUNDS = 3


def _rearm_delay_s(rounds: int) -> float:
    return min(REARM_BASE_DELAY_S * (2**rounds), REARM_CAP_DELAY_S)


# `recent_chunk_rate`'s honesty thresholds (see its docstring): fewer than
# this many completions in the rolling window can't support an average at
# all, and a window whose newest sample is older than this many seconds
# describes a burst of synthesis that's already over, not "now" -- either
# case reports None (the generation panel's ETA) rather than a stale or
# statistically meaningless number.
MIN_RATE_SAMPLES = 2
RATE_STALE_S = 5 * 60.0

# `active_doc_ids`' anti-flicker grace window (see its docstring): there is
# a real, if brief, gap between one chunk's `_reserved` entry being
# discarded (`_run_job`'s `finally`) and the next chunk for the SAME doc
# being reserved by `_next_job`'s next call -- a dispatch tick, an
# `IDLE_POLL_S` wait, engine concurrency limits all make that gap longer
# than "instant". Without a grace window, the generation panel (which
# polls `GET /api/generation` every few seconds, see `GenerationPanel.tsx`)
# would see a book flicker "generating" -> "queued" -> "generating" every
# few chunks, which is exactly the kind of "is it actually doing
# something?" doubt this whole feature exists to remove. Sized to
# comfortably outlast that gap (a few multiples of `IDLE_POLL_S`) while
# still dropping a doc that's genuinely stopped -- finished, paused,
# dequeued, or lost its engine slot to a higher-priority doc -- within a
# handful of seconds, not indefinitely.
ACTIVE_DOC_GRACE_S = 3 * IDLE_POLL_S

# Guard bounds (plan "Risks -> Chatterbox hallucination", generalized): a
# chunk whose audio is wildly too slow or too fast relative to its text
# length is marked `degraded` rather than served as ready. Bound against
# `normalized_text` (what's actually sent to the engine, see
# `_guard_degraded` callers below), NOT `text` (the source) -- number/
# abbreviation expansion can make normalized_text run ~2-3x longer than
# the source for number-heavy chunks ("$12,345.67" -> "twelve thousand,
# three hundred and forty-five dollars, sixty-seven cents"), and bounding
# against the shorter source text was flagging those as false-positive
# `degraded`. Kokoro is deterministic, so a guard hit there is never
# retried.
GUARD_MAX_S_PER_CHAR = 1 / 6
GUARD_MIN_S_PER_CHAR = 1 / 60


def _duration_guard_degraded(text: str, duration_s: float) -> bool:
    """Shared implementation behind `Scheduler._guard_degraded` /
    `export._is_degraded` (kept there as thin wrappers so call sites don't
    change) and `reclassify_stale_degraded_chunks`'s startup migration.
    `text` must be the chunk's `normalized_text` -- see the GUARD_* comment
    above."""
    n = max(len(text), 1)
    return duration_s > n * GUARD_MAX_S_PER_CHAR or duration_s < n * GUARD_MIN_S_PER_CHAR


def _is_engine_unreachable_exc(exc: Exception) -> bool:
    """True for errors that mean "we could not talk to the engine at all"
    — DNS/connection failure, or `EngineManager`'s own `EngineUnreachableError`
    (couldn't `/load` it, it errored while warming up, it never warmed up in
    time, or `/synthesize` 503'd until `EngineManager` gave up retrying). A
    chunk that fails this way is never the chunk's own fault, so it must
    never burn `MAX_ATTEMPTS` into a permanent `failed` (see
    `_record_transient_failure`) — unlike a reachable engine responding
    with a genuine 5xx, which still counts against `MAX_ATTEMPTS` (just
    tagged the same way so it heals identically once the engine recovers)."""
    return isinstance(exc, (httpx.ConnectError, httpx.TimeoutException, EngineUnreachableError))


def _is_engine_side_exc(exc: Exception) -> bool:
    """Broader than `_is_engine_unreachable_exc`: also covers a *reachable*
    engine responding with a server error (5xx, after `EngineManager`'s own
    internal synth retries are exhausted) — still not the chunk's fault,
    so it's tagged `TRANSIENT_ERROR_PREFIX` and backs the engine's whole
    queue off, but (unlike a pure connectivity failure) can still exhaust
    `MAX_ATTEMPTS` into a `failed` row if the engine keeps erroring."""
    if _is_engine_unreachable_exc(exc):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and exc.response is not None and exc.response.status_code >= 500


async def reclassify_stale_degraded_chunks(db: aiosqlite.Connection) -> int:
    """One-off, idempotent startup migration for the "guard bounded against
    the wrong text" bug: chunks the guard flagged `degraded` while it was
    still comparing duration against the (much shorter) source `text`
    instead of `normalized_text` can now read as legitimately in-bounds.
    Re-checks every `degraded` `chunk_audio` row's sidecar against the
    fixed heuristic and flips it back to `ready` when (a) the engine's own
    `meta.degraded` was never the reason -- that must stick regardless --
    and (b) the recomputed guard against `normalized_text` now passes.
    Cheap (one query + one `chunks.json` read per affected document,
    cached; no re-synthesis). Called once from `app.main`'s lifespan,
    before the scheduler starts. Returns the number of rows flipped, purely
    for the caller to log."""
    cur = await db.execute(
        "SELECT doc_id, chunk_id, engine_id, voice_id, speed FROM chunk_audio WHERE status = 'degraded'"
    )
    rows = await cur.fetchall()
    if not rows:
        return 0

    chunk_cache: dict[str, dict[str, dict[str, Any]]] = {}

    def _chunks_for(doc_id: str) -> dict[str, dict[str, Any]]:
        if doc_id not in chunk_cache:
            path = get_docs_dir() / doc_id / "chunks.json"
            try:
                chunks = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                chunks = []
            chunk_cache[doc_id] = {c["id"]: c for c in chunks}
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


class Scheduler:
    def __init__(self, db: aiosqlite.Connection, bus: EventBus, engines: EngineManager) -> None:
        self.db = db
        self.bus = bus
        self.engines = engines

        self._tasks: dict[str, asyncio.Task] = {}
        self._wake: dict[str, asyncio.Event] = {}
        self._priority: dict[str, list[str]] = {}  # doc_id -> chunk_ids, most-recent-first
        # doc_id -> time.monotonic() of the last priority()/resume() -- the
        # "currently playing" mark (see PLAYING_TTL_S / `_docs_for_engine`).
        self._playing: dict[str, float] = {}
        self._active_order: list[str] = []  # doc_ids, most-recently-touched first
        self._doc_cache: dict[str, tuple[list[dict[str, Any]], dict[str, str]]] = {}
        # id -> chunk lookup for `_priority_candidates` (only ever built for
        # a doc that actually has a live priority list -- see
        # `_chunk_by_id`), invalidated in lockstep with `_doc_cache`.
        self._chunk_by_id_cache: dict[str, dict[str, dict[str, Any]]] = {}
        self._reserved: dict[str, set[tuple]] = {}  # engine_id -> in-flight job keys
        # Chunk keys (doc_id, chunk_id, engine_id, voice_id, speed) already
        # confirmed `"ready"` by `audio_store.status()` — memoizes the
        # per-chunk disk stat+JSON-parse `_next_job` would otherwise redo
        # on *every* dispatch call for every already-ready chunk in the
        # doc (O(ready-count) per call, O(chunks^2) cumulative over a
        # whole synthesis run), which was blocking the event loop for
        # extended stretches on large documents.
        self._ready_cache: set[tuple] = set()
        self._deleted_docs: set[str] = set()
        self._stopping = False
        # Per-engine dispatch backoff — see `_note_engine_unreachable`/
        # `reset_failed_for_engine` and `_engine_loop`'s use of these.
        self._engine_backoff_until: dict[str, float] = {}
        self._engine_backoff_delay: dict[str, float] = {}
        # Per-chunk re-arm bookkeeping for `_maybe_rearm_transient_failures`
        # — keyed by (doc_id, chunk_id, engine_id, voice_id, speed).
        # `_rearm_rounds` counts re-arms already spent on this chunk key;
        # `_rearm_next_at` is the `time.monotonic()` deadline for the next
        # one (absent while the chunk isn't currently a scheduled-but-not-
        # due failure). In-memory only — `chunk_audio` has no timestamp
        # column to persist this against (see schema.sql), and losing this
        # bookkeeping on restart just resets a chunk's round count, which
        # is harmless.
        self._rearm_rounds: dict[tuple, int] = {}
        self._rearm_next_at: dict[tuple, float] = {}
        # Rolling window of `time.monotonic()` timestamps, one per chunk
        # that landed ready/degraded, appended in `_run_job` -- backs
        # `recent_chunk_rate`'s chunks/second estimate for the generation
        # panel's ETA (`app/services/generation.py::queue_state`).
        # In-memory only, like the backoff/rearm bookkeeping above: a
        # restart just loses the estimate until enough new chunks land.
        self._chunk_completions: deque[float] = deque(maxlen=64)
        # doc_id -> time.monotonic() of the last chunk that landed
        # ready/degraded for it -- `active_doc_ids`' anti-flicker grace
        # window (see ACTIVE_DOC_GRACE_S and that method's docstring).
        # Updated in `_run_job`, alongside `_chunk_completions` above.
        # In-memory only, like everything else in this block: a restart
        # just means every doc reads "not recently active" until its next
        # chunk, which is harmless (a restart re-derives the whole queue
        # from `documents`/`chunk_audio` anyway, see the module docstring).
        self._last_active: dict[str, float] = {}
        # Fired (from `_run_job`) when a *queued* document's own (engine,
        # voice, speed) has no non-ready chunk left -- see
        # `add_completion_listener`/`_notify_doc_complete` below.
        self._completion_listeners: list[Callable[[str], Awaitable[None]]] = []

        # `EngineManager` calls this back the moment `engine_id`'s merged
        # availability recovers from unreachable/error — see `_refresh` in
        # services/engines.py and `reset_failed_for_engine` below.
        self.engines.add_recovery_listener(self.reset_failed_for_engine)

    # -- lifecycle -----------------------------------------------------

    async def start(self) -> None:
        """Picks up any document that already has settings from a previous
        run (the queue is derived from `documents`/`chunk_audio`/the on-disk
        cache, never persisted as its own list, so a restart just needs its
        per-engine worker tasks re-created). Also restores `gpu_mode` from
        the persisted `settings` row -- `EngineManager.gpu_mode` otherwise
        always starts back at `"full"` in memory on every process restart,
        which would silently drop a user's "paused"/"shared" choice (and,
        for "paused", start dispatching jobs again) across a routine
        `docker compose up`/crash/restart, not just an explicit `PUT
        /api/settings`. Read directly here (not via `routers/settings.py`)
        since that router only runs in response to a request."""
        cur = await self.db.execute("SELECT gpu_mode, vram_reserve_mb FROM settings WHERE id = 1")
        row = await cur.fetchone()
        if row is not None and row["gpu_mode"] != self.engines.gpu_mode:
            await self.engines.set_gpu_mode(row["gpu_mode"])
        # Same reasoning as gpu_mode above: `EngineManager.vram_reserve_mb`
        # otherwise always starts back at its env-var default in memory on
        # every process restart, silently dropping a user's Settings-UI
        # edit across a routine `docker compose up`/crash/restart.
        if row is not None and row["vram_reserve_mb"] != self.engines.vram_reserve_mb:
            self.engines.set_vram_reserve_mb(row["vram_reserve_mb"])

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
        self._playing[doc_id] = time.monotonic()
        self.touch(doc_id)
        self.retarget(doc_id)

    def pause(self, doc_id: str) -> None:
        """The client stopped playing `doc_id`: drop its playing mark. A doc
        opted into background synthesis keeps going regardless -- pausing
        playback must not cancel a "Generate" the user asked for."""
        self._playing.pop(doc_id, None)

    def resume(self, doc_id: str) -> None:
        """The client started playing `doc_id`: mark it playing (see
        `_docs_for_engine`) and wake its engine."""
        self._playing[doc_id] = time.monotonic()
        self.touch(doc_id)
        self.retarget(doc_id)

    def is_playing(self, doc_id: str) -> bool:
        """Whether `doc_id` currently holds an unexpired playing mark."""
        at = self._playing.get(doc_id)
        if at is None:
            return False
        if time.monotonic() - at > PLAYING_TTL_S:
            self._playing.pop(doc_id, None)
            return False
        return True

    def playing_doc_id(self) -> str | None:
        """The doc being listened to right now, if any -- used by
        `services/generation.py::queue_state` for the panel's
        `playing_doc_id` field (a *global* notion, unlike `_docs_for_
        engine`'s per-engine eligibility list: the panel is a single view
        across every engine). Most-recently-touched first via
        `_active_order`, same tiebreak as everywhere else a "which one, if
        several" choice comes up; falls back to scanning `_playing`
        directly in the (normally-impossible) case a playing doc somehow
        isn't in `_active_order` -- `priority()`/`resume()` always call
        `touch()`, but this must never silently report "nothing playing"
        just because that invariant broke somewhere."""
        for doc_id in self._active_order:
            if self.is_playing(doc_id):
                return doc_id
        for doc_id in list(self._playing.keys()):
            if self.is_playing(doc_id):
                return doc_id
        return None

    def invalidate_doc(self, doc_id: str) -> None:
        self._doc_cache.pop(doc_id, None)
        self._chunk_by_id_cache.pop(doc_id, None)
        self._priority.pop(doc_id, None)
        if doc_id in self._active_order:
            self._active_order.remove(doc_id)
        self._ready_cache = {k for k in self._ready_cache if k[0] != doc_id}
        self._rearm_rounds = {k: v for k, v in self._rearm_rounds.items() if k[0] != doc_id}
        self._rearm_next_at = {k: v for k, v in self._rearm_next_at.items() if k[0] != doc_id}
        self._last_active.pop(doc_id, None)

    def _evict_deleted_docs(self) -> None:
        """Evicts entries from `_deleted_docs` that have no in-flight jobs and
        are beyond the 256-entry limit. Prevents unbounded growth of the set
        over long runs with many document deletions."""
        if len(self._deleted_docs) <= 256:
            return
        # Find all doc_ids with in-flight jobs
        reserved_doc_ids: set[str] = set()
        for reserved in self._reserved.values():
            reserved_doc_ids.update(k[0] for k in reserved)
        # Evict oldest-added entries that have no reserved jobs
        # (LRU-ish: Python 3.7+ sets maintain insertion order)
        to_evict = [doc_id for doc_id in self._deleted_docs if doc_id not in reserved_doc_ids]
        for doc_id in to_evict:
            if len(self._deleted_docs) <= 256:
                break
            self._deleted_docs.discard(doc_id)

    def stop_document(self, doc_id: str) -> None:
        """Marks a document as deleted so in-flight synthesis jobs will
        discard their results instead of writing to the deleted directory."""
        self._deleted_docs.add(doc_id)
        self._playing.pop(doc_id, None)
        self._evict_deleted_docs()
        self.invalidate_doc(doc_id)
        # Clear any reserved jobs for this doc (so _next_job won't re-add them)
        for engine_id, reserved in self._reserved.items():
            to_remove = {k for k in reserved if k[0] == doc_id}
            reserved -= to_remove

    def resume_document(self, doc_id: str) -> None:
        """Reverses `stop_document`'s permanent-deletion mark for a document
        that was only paused, not actually deleted -- used by `POST
        .../reextract` (see `routers/documents.py`): `stop_document` is
        called first so any in-flight synthesis job discards its result
        instead of racing the rewrite of `chunks.json`/`text.json`, then
        this once the new files are safely in place, so future synthesis
        jobs for the document aren't silently discarded forever.

        Also invalidates the doc/chunk/ready caches again (on top of
        whatever `stop_document` already cleared) -- `_load_doc_data` may
        have repopulated them from the *old* `chunks.json` if anything
        queried this doc_id while it was paused, and those entries would
        otherwise still look valid (same doc_id, no size/mtime check) even
        though they no longer match what's on disk."""
        self._deleted_docs.discard(doc_id)
        self.invalidate_doc(doc_id)
        self.retarget(doc_id)

    def forget_chunk(self, doc_id: str, chunk_id: str) -> None:
        """Invalidates _ready_cache entries for a specific chunk, so it will
        be re-synthesized if requested again (e.g., when cached audio files
        are deleted manually or via prune)."""
        self._ready_cache = {k for k in self._ready_cache if not (k[0] == doc_id and k[1] == chunk_id)}

    async def reset_failed_for_engine(self, engine_id: str) -> None:
        """Wired to `EngineManager.add_recovery_listener` in `__init__`:
        called when `engine_id`'s merged availability transitions from
        unreachable/error back to reachable. Clears this engine's dispatch
        backoff immediately (rather than waiting out whatever exponential
        delay was in progress) and re-queues any chunk that gave up with a
        *transient* (engine-side, `TRANSIENT_ERROR_PREFIX`-tagged) error
        while the engine was down — permanent 4xx-input failures (and
        untagged internal-bug failures) are left alone, since retrying
        identical input against a fixed engine can't succeed.

        Also clears `_maybe_rearm_transient_failures`'s per-chunk
        bookkeeping for every row it resurrects here — this health-based
        recovery and that idle-poll-based one are two paths to the same
        outcome (a transiently-failed chunk becoming pending again), and a
        chunk resurrected via this path should start its re-arm round
        count fresh if it ever fails again."""
        self._engine_backoff_delay.pop(engine_id, None)
        self._engine_backoff_until.pop(engine_id, None)

        cur = await self.db.execute(
            "SELECT doc_id, chunk_id, voice_id, speed FROM chunk_audio "
            "WHERE engine_id = ? AND status = 'failed' AND error LIKE ?",
            (engine_id, f"{TRANSIENT_ERROR_PREFIX}%"),
        )
        rows = await cur.fetchall()
        doc_ids: set[str] = set()
        for row in rows:
            await audio_store.set_status(
                self.db, row["doc_id"], row["chunk_id"], engine_id, row["voice_id"], row["speed"],
                "pending", attempts=0, error=None,
            )
            self.forget_chunk(row["doc_id"], row["chunk_id"])
            key = (row["doc_id"], row["chunk_id"], engine_id, row["voice_id"], row["speed"])
            self._rearm_rounds.pop(key, None)
            self._rearm_next_at.pop(key, None)
            doc_ids.add(row["doc_id"])

        if rows:
            logger.info(
                "engine %r reachable again; re-queued %d chunk(s) that failed transiently while it was down",
                engine_id, len(rows),
            )
        self._wake_engine(engine_id)
        for doc_id in doc_ids:
            self.retarget(doc_id)

    def transient_retry_after_s(
        self, doc_id: str, chunk_id: str, engine_id: str, voice_id: str, speed: float
    ) -> int:
        """`Retry-After` (whole seconds, >=1) for `routers/audio.py`'s
        404-pending response to a `[transient]`-tagged `failed` chunk
        whose engine is currently reachable — matches whatever
        `_maybe_rearm_transient_failures` is actually waiting out for this
        chunk, so the client's poll cadence tracks reality instead of a
        fixed guess. Falls back to the (not-yet-scheduled) next round's
        delay if the idle poll hasn't reached this chunk yet."""
        key = (doc_id, chunk_id, engine_id, voice_id, speed)
        next_at = self._rearm_next_at.get(key)
        if next_at is not None:
            return max(1, math.ceil(next_at - time.monotonic()))
        rounds = self._rearm_rounds.get(key, 0)
        return max(1, math.ceil(_rearm_delay_s(rounds)))

    async def _maybe_rearm_transient_failures(self, engine_id: str) -> bool:
        """Called from `_engine_loop`'s idle-wait branch: the companion to
        `reset_failed_for_engine` for the case that method can never see —
        `/health` stays fine the whole time (so no unreachable/error ->
        reachable transition ever fires) while `/synthesize` keeps
        500ing, so a chunk exhausts `MAX_ATTEMPTS` into `failed`+
        transient and would otherwise sit there forever (with `routers/
        audio.py::_not_ready_response` telling the client to keep polling,
        since the engine still reads reachable).

        For each `[transient]`-tagged `failed` row on this (reachable,
        not dispatch-backed-off) engine, waits out a capped-exponential
        per-chunk delay (`_rearm_rounds`/`_rearm_next_at` — see their
        `__init__` docstring) and then resets it to `pending` with
        `attempts=0` for another `MAX_ATTEMPTS`. After `MAX_REARM_ROUNDS`
        such re-arms without the chunk ever landing `ready` (each one
        must have failed all `MAX_ATTEMPTS` times again to still be here),
        gives up for good: strips `TRANSIENT_ERROR_PREFIX` so `routers/
        audio.py` reads it as a genuinely permanent failure (410).

        Returns True if any chunk was just re-armed (a hint to the caller
        to skip the rest of its idle wait and dispatch immediately)."""
        if self._engine_backoff_until.get(engine_id, 0.0) > time.monotonic():
            return False  # let the dispatch backoff run out first
        cached = self.engines.get_cached(engine_id)
        if not cached or cached.get("availability") in ("unreachable", "error"):
            return False

        cur = await self.db.execute(
            "SELECT doc_id, chunk_id, voice_id, speed, error FROM chunk_audio "
            "WHERE engine_id = ? AND status = 'failed' AND error LIKE ?",
            (engine_id, f"{TRANSIENT_ERROR_PREFIX}%"),
        )
        rows = await cur.fetchall()
        if not rows:
            return False

        now = time.monotonic()
        rearmed_doc_ids: set[str] = set()
        for row in rows:
            key = (row["doc_id"], row["chunk_id"], engine_id, row["voice_id"], row["speed"])
            rounds = self._rearm_rounds.get(key, 0)

            if rounds >= MAX_REARM_ROUNDS:
                stripped = (row["error"] or "")[len(TRANSIENT_ERROR_PREFIX):]
                await audio_store.set_status(
                    self.db, row["doc_id"], row["chunk_id"], engine_id, row["voice_id"], row["speed"],
                    "failed", error=stripped,
                )
                await self.bus.publish(
                    f"doc:{row['doc_id']}", "chunk.failed",
                    {
                        "chunk_id": row["chunk_id"], "engine_id": engine_id, "voice_id": row["voice_id"],
                        "speed": row["speed"], "error": stripped,
                    },
                )
                logger.warning(
                    "chunk %s/%s gave up permanently after %d re-arm round(s) against engine %r",
                    row["doc_id"], row["chunk_id"], MAX_REARM_ROUNDS, engine_id,
                )
                self._rearm_rounds.pop(key, None)
                self._rearm_next_at.pop(key, None)
                continue

            next_at = self._rearm_next_at.get(key)
            if next_at is None:
                # First time we've seen this chunk as failed+transient —
                # schedule its next re-arm attempt rather than firing
                # immediately, so a chunk isn't hammered the instant it
                # fails (mirrors the engine dispatch backoff's shape).
                self._rearm_next_at[key] = now + _rearm_delay_s(rounds)
                continue
            if now < next_at:
                continue

            await audio_store.set_status(
                self.db, row["doc_id"], row["chunk_id"], engine_id, row["voice_id"], row["speed"],
                "pending", attempts=0, error=None,
            )
            self.forget_chunk(row["doc_id"], row["chunk_id"])
            self._rearm_rounds[key] = rounds + 1
            self._rearm_next_at.pop(key, None)
            rearmed_doc_ids.add(row["doc_id"])

        if rearmed_doc_ids:
            logger.info(
                "engine %r reachable; re-armed %d chunk(s) whose /synthesize kept failing "
                "with no health transition to trigger reset_failed_for_engine",
                engine_id, len(rearmed_doc_ids),
            )
            # No `retarget()`/`_wake_engine()` here, deliberately: this
            # method only ever runs from inside `engine_id`'s own
            # `_engine_loop` iteration (see its call site), which already
            # `continue`s straight back to the dispatch block when this
            # returns True — spinning up another task for the very loop
            # already running us would just race it (the same footgun
            # `retarget()`'s other callers, e.g. `priority()`, avoid in
            # tests by not calling it from inside a manually-driven
            # `_next_job`/`_run_job` sequence).
        return bool(rearmed_doc_ids)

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

    def wake_all_engines(self) -> None:
        """Wakes every engine worker task that currently exists — called by
        `PUT /api/settings` right after a `gpu_mode` change so the new mode
        (capped lookahead, no dispatch at all, or a return to unbounded
        prefetch) takes effect within one `IDLE_POLL_S` tick instead of
        waiting it out. A no-op for an engine with no task yet (nothing
        queued for it); `retarget()`/`_ensure_engine_task` create one on
        demand the next time a document targets it."""
        for engine_id in list(self._wake.keys()):
            self._wake_engine(engine_id)

    def add_completion_listener(self, cb: Callable[[str], Awaitable[None]]) -> None:
        """Registers `cb` to be awaited (from `_run_job`, see
        `_notify_doc_complete`) the moment a *queued* document's own
        (engine, voice, speed) has no non-ready chunk left -- the
        generation-queue spec's A3.4. Wired in `app/main.py`'s lifespan to
        `services/generation.py::handle_doc_complete`, which dequeues the
        finished document and publishes the panel's SSE event. A plain
        callback list (same shape as `EngineManager.add_recovery_
        listener` / `reset_failed_for_engine` above) rather than an import
        so this module never needs to know `generation.py` exists --
        `generation.py` is the one with an `app: FastAPI` to act on;
        `Scheduler` only ever holds `db`/`bus`/`engines`."""
        self._completion_listeners.append(cb)

    async def _engine_loop(self, engine_id: str) -> None:
        concurrency = ENGINE_CONCURRENCY.get(engine_id, DEFAULT_CONCURRENCY)
        wake = self._wake[engine_id]
        reserved = self._reserved[engine_id]
        inflight: set[asyncio.Task] = set()
        try:
            while not self._stopping:
                # While backed off (see `_note_engine_unreachable`), don't
                # dispatch fresh jobs at this dead/erroring engine — just
                # wait out the remaining delay (or an early wake, e.g. from
                # `reset_failed_for_engine` clearing it). Already-inflight
                # jobs are still awaited below as normal.
                backoff_remaining = self._engine_backoff_until.get(engine_id, 0.0) - time.monotonic()
                if backoff_remaining > 0 and not inflight:
                    wake.clear()
                    try:
                        await asyncio.wait_for(wake.wait(), timeout=min(IDLE_POLL_S, backoff_remaining))
                    except asyncio.TimeoutError:
                        pass
                    continue

                while len(inflight) < concurrency and self._engine_backoff_until.get(engine_id, 0.0) <= time.monotonic():
                    job = await self._next_job(engine_id, reserved)
                    if job is None:
                        break
                    reserved.add(job["key"])
                    inflight.add(asyncio.create_task(self._run_job(engine_id, job, reserved)))

                if not inflight:
                    if await self._maybe_rearm_transient_failures(engine_id):
                        # Something just came back to `pending` — loop
                        # straight back to the dispatch block above instead
                        # of waiting out the rest of `IDLE_POLL_S`.
                        continue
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
        # `_next_job`'s tier-1 (position forward-fill) candidate generator
        # binary-searches this list by `index` and relies on ascending
        # order to know it can stop early -- textpipe always writes chunks
        # index-ascending already, so this is normally a no-op scan, but
        # guard against it anyway rather than silently misbehaving on a
        # chunks.json that isn't.
        if chunks and any(chunks[i]["index"] > chunks[i + 1]["index"] for i in range(len(chunks) - 1)):
            chunks = sorted(chunks, key=lambda c: c["index"])
        block_kind: dict[str, str] = {}
        if text_path.exists():
            text_doc = json.loads(text_path.read_text(encoding="utf-8"))
            for b in text_doc.get("blocks", []):
                block_kind[b["id"]] = b["kind"]
        result = (chunks, block_kind)
        self._doc_cache[doc_id] = result
        return result

    def _chunk_by_id(self, doc_id: str) -> dict[str, dict[str, Any]]:
        """Memoized `chunk_id -> chunk` lookup for `_priority_candidates`,
        which needs to resolve a handful of explicit chunk ids without
        scanning the whole (potentially huge) chunks list -- built lazily
        (only for a doc that actually has a live priority list) and cached
        alongside `_doc_cache`/invalidated with it."""
        cached = self._chunk_by_id_cache.get(doc_id)
        if cached is not None:
            return cached
        chunks, _block_kind = self._load_doc_data(doc_id)
        result = {c["id"]: c for c in chunks}
        self._chunk_by_id_cache[doc_id] = result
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
        if kind == "metadata":
            return bool(doc_row["skip_front_matter"])
        if kind == "table":
            return bool(doc_row["skip_tables"])
        return False

    def _doc_rank_key(self, doc: aiosqlite.Row) -> tuple[int, int]:
        """Where `doc` sits in `_next_job`'s per-engine dispatch order
        (spec A3.1) -- `_docs_for_engine` guarantees every doc reaching
        here is either playing, queued, or both, so there's nothing to
        rank beyond these two tiers:

          (0, active_rank): currently *playing* (`is_playing`) -- never
              let the queue starve what the user is actually listening to.
              Ties among several simultaneously-playing docs break by
              `_active_order` (most-recently-touched first), the same
              tiebreak this used to be the ONLY ranking signal for.
          (1, queue_position): everything else, i.e. queued
              (`documents.background_synthesis = 1`) and not currently
              playing -- ordered by `documents.queue_position` ascending,
              explicit user intent (see `services/generation.py`), not
              touch recency. A queued doc somehow missing its position
              (shouldn't happen once that module's invariant holds, but
              never worth crashing dispatch over) sorts last.
        """
        doc_id = doc["id"]
        if self.is_playing(doc_id):
            try:
                active_rank = self._active_order.index(doc_id)
            except ValueError:
                active_rank = 10**9
            return (0, active_rank)
        queue_position = doc["queue_position"]
        return (1, queue_position if queue_position is not None else 10**9)

    async def _docs_for_engine(self, engine_id: str) -> list[aiosqlite.Row]:
        """The docs this engine may synthesize for right now: those opted
        into background synthesis, plus whichever are currently playing
        (see PLAYING_TTL_S). Everything else -- every other book in the
        library, a doc someone merely opened -- is left alone. A
        soft-deleted doc (`deleted_at` set, see routers/documents.py's
        `delete_document`) is excluded outright -- it shouldn't keep
        burning GPU time while it sits in the trash."""
        cur = await self.db.execute(
            "SELECT * FROM documents WHERE engine_id = ? AND voice_id IS NOT NULL AND deleted_at IS NULL",
            (engine_id,),
        )
        rows = await cur.fetchall()
        return [r for r in rows if r["background_synthesis"] or self.is_playing(r["id"])]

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

    # -- tier candidate generators ----------------------------------------
    #
    # `_next_job` used to scan *every* chunk of *every* doc for the engine,
    # compute a `tier` tuple per chunk, and keep the min -- with ~250k
    # pending chunks that's ~500k `audio_store.status` stat syscalls (2
    # stats, +1 sidecar JSON parse for ready ones) per call, and
    # `_engine_loop` calls this after every finished job.
    #
    # Since Python tuples compare lexicographically, generating candidates
    # in exactly ascending priority order and returning the first
    # *eligible* one (not reserved, not failed, not ready) yields the
    # identical job the old min-scan picked -- without ever visiting a
    # chunk ranked worse than the winner. The generators below yield
    # `(doc, chunk)` pairs in ascending-priority order:
    #
    #   tier 0: explicit priority, any doc, in `_priority`'s own order
    #   tier 1: `docs[0]` only (see `_doc_rank_key`) forward-fill from its
    #           reading position, ascending index
    #   then, for each doc in `_doc_rank_key` order in turn: that doc's own
    #           backlog (docs[0]'s own backlog is only what's BEHIND its
    #           reading position -- ahead of it is already tier 1; every
    #           other doc's backlog is everything non-priority/non-skipped),
    #           immediately followed by that SAME doc's own skippable-and-
    #           currently-skipped chunks, before moving on to the next doc.
    #
    # That per-document drain -- finish one doc's backlog and skipped
    # chunks completely before even looking at the next doc's backlog -- is
    # a DELIBERATE change (spec A3.2) from the old global tier order (every
    # doc's backlog first, THEN every doc's skipped chunks, i.e. the
    # skipped-candidates loop below used to run once across every doc,
    # after ALL of them had had their backlog drained). The generation
    # queue (`documents.queue_position`, see `services/generation.py`) is
    # explicit user intent -- "generate this book" means the WHOLE book --
    # so a queued book should reach 100% before the scheduler even starts
    # the next one, rather than every queued book's front matter/footnotes
    # (skipped by default, and previously always deferred to the very end
    # of the GLOBAL queue) grinding along together while none of them
    # finish. This is the actual fix for "it doesn't really start
    # generating" -- see the spec's "What's actually wrong today" #3.
    #
    # Tier 1, and every doc's backlog/skipped pass, are dead in
    # `gpu_mode="shared"` (a non-priority chunk on a queued-but-not-playing
    # doc is skipped entirely there, and docs[0]'s own backlog/skipped
    # chunks are speculative work "shared" doesn't do -- only explicit
    # priority and a capped forward-fill for the actively-played doc
    # happen in that mode).

    def _priority_candidates(self, docs: list[aiosqlite.Row]):
        for doc in docs:
            doc_id = doc["id"]
            pri_list = self._priority.get(doc_id, [])
            if not pri_list:
                continue
            chunk_by_id = self._chunk_by_id(doc_id)
            for chunk_id in pri_list:  # already most-recent-first == ascending pri_index
                chunk = chunk_by_id.get(chunk_id)
                if chunk is not None:
                    yield doc, chunk

    def _position_candidates(
        self, docs: list[aiosqlite.Row], shared_lookahead: int | None, pos_index0: int | None
    ):
        """rank_doc 0 only -- forward-fill from the doc's reading position,
        ascending index (capped in `gpu_mode="shared"`)."""
        if not docs or pos_index0 is None:
            return
        doc = docs[0]
        chunks, block_kind = self._load_doc_data(doc["id"])
        if not chunks:
            return
        pri_list = self._priority.get(doc["id"], [])
        limit = pos_index0 + shared_lookahead if shared_lookahead is not None else None
        start = bisect_left(chunks, pos_index0, key=lambda c: c["index"])
        for chunk in chunks[start:]:
            if limit is not None and chunk["index"] >= limit:
                break  # chunks is ascending by index -- nothing past here can qualify either
            if chunk["id"] in pri_list:
                continue  # already tier 0
            if self._is_skipped(chunk, block_kind, doc):
                continue  # tier 999 takes this one instead
            yield doc, chunk

    def _skipped_candidates(self, doc: aiosqlite.Row):
        """`doc`'s own skippable-and-currently-skipped chunks, deprioritized
        to the very end of THIS doc's queue rather than excluded. Called
        once per doc from `_next_job`'s per-document drain loop (see the
        module-level comment above) -- always immediately after that same
        doc's own `_backlog_candidates`, never interleaved with another
        doc's. Dead in `gpu_mode="shared"` (caller doesn't invoke this
        there)."""
        doc_id = doc["id"]
        chunks, block_kind = self._load_doc_data(doc_id)
        if not chunks:
            return
        pri_list = self._priority.get(doc_id, [])
        for chunk in chunks:
            if chunk["id"] in pri_list:
                continue  # already tier 0
            if self._is_skipped(chunk, block_kind, doc):
                yield doc, chunk

    def _backlog_candidates(self, doc: aiosqlite.Row, pos_index0: int | None):
        """`doc`'s own non-priority, non-skipped chunks. `pos_index0` is
        only ever passed (non-None) for `docs[0]` (see `_doc_rank_key`) --
        the chunks at/after that position are tier 1's job
        (`_position_candidates`), so they're excluded here to avoid
        yielding them twice; every other doc has no reading position to be
        "behind", so it gets its full backlog. Called once per doc from
        `_next_job`'s per-document drain loop -- see the module-level
        comment above `_priority_candidates`. Dead in `gpu_mode="shared"`
        (caller doesn't invoke this there)."""
        doc_id = doc["id"]
        chunks, block_kind = self._load_doc_data(doc_id)
        if not chunks:
            return
        pri_list = self._priority.get(doc_id, [])
        for chunk in chunks:
            if chunk["id"] in pri_list:
                continue  # already tier 0
            if self._is_skipped(chunk, block_kind, doc):
                continue  # this doc's own _skipped_candidates pass takes it
            if pos_index0 is not None and chunk["index"] >= pos_index0:
                continue  # tier 1 takes this one instead
            yield doc, chunk

    async def _next_job(self, engine_id: str, reserved: set[tuple]) -> dict[str, Any] | None:
        # gpu_mode="paused" (see `EngineManager.set_gpu_mode`): no synthesis
        # at all. `set_gpu_mode` already unloads every loaded engine right
        # away; this is what keeps them unloaded (nothing ever calls
        # `acquire()`/`synthesize()` again while paused).
        gpu_mode = self.engines.gpu_mode
        if gpu_mode == "paused":
            return None
        # `EngineManager.vram_pressure` (the VRAM governor's "some OTHER
        # process alone exceeds the budget, even with every engine
        # unloaded" flag -- see services/engines.py) gates dispatch the
        # same way "paused" does, WITHOUT touching the user's stored
        # `gpu_mode` -- it clears itself automatically once VRAM frees up,
        # at which point dispatch resumes with no user action needed.
        if self.engines.vram_pressure:
            return None

        docs = await self._docs_for_engine(engine_id)
        if not docs:
            return None

        docs = sorted(docs, key=self._doc_rank_key)

        # gpu_mode="shared": cap how many chunks past the reading position
        # get speculatively synthesized -- "just enough to keep playback
        # gapless", not a full-document background render.
        shared_lookahead = min(SHARED_MODE_MAX_LOOKAHEAD, get_scheduler_lookahead()) if gpu_mode == "shared" else None

        # Only rank_doc 0 (the actively-touched doc) ever needs its reading
        # position -- computed once here, a single linear scan of one doc's
        # chunks, instead of the old code's redundant per-doc computation
        # for every doc on every call.
        pos_index0: int | None = None
        chunks0, _block_kind0 = self._load_doc_data(docs[0]["id"])
        if chunks0:
            pos_index0 = self._position_index(docs[0]["position_sentence_id"], chunks0)

        def candidates():
            yield from self._priority_candidates(docs)
            yield from self._position_candidates(docs, shared_lookahead, pos_index0)
            if gpu_mode != "shared":
                # Per-document drain (spec A3.2): doc 0's own backlog+
                # skipped, fully, before doc 1's even starts -- see the
                # comment above `_priority_candidates` for why this
                # deliberately replaced the old global backlog-then-
                # skipped tier order.
                for rank_doc, doc in enumerate(docs):
                    yield from self._backlog_candidates(doc, pos_index0 if rank_doc == 0 else None)
                    yield from self._skipped_candidates(doc)

        # `_failed_chunk_ids` is a DB query -- loaded at most once per doc
        # per call, and only for a doc a candidate actually comes from.
        failed_ids_cache: dict[str, set[str]] = {}

        for doc, chunk in candidates():
            doc_id = doc["id"]
            voice_id, speed = doc["voice_id"], doc["speed"]
            key = (doc_id, chunk["id"], engine_id, voice_id, speed)
            if key in reserved:
                continue
            if doc_id not in failed_ids_cache:
                failed_ids_cache[doc_id] = await self._failed_chunk_ids(doc_id, engine_id, voice_id, speed)
            if chunk["id"] in failed_ids_cache[doc_id]:
                continue
            if key in self._ready_cache:
                continue
            if audio_store.status(chunk, doc_id, engine_id, voice_id, speed) == "ready":
                self._ready_cache.add(key)
                continue
            return {"key": key, "doc": doc, "chunk": chunk, "voice_id": voice_id, "speed": speed}

        return None

    # -- running one job --------------------------------------------------

    @staticmethod
    def _guard_degraded(text: str, duration_s: float) -> bool:
        return _duration_guard_degraded(text, duration_s)

    async def _run_job(self, engine_id: str, job: dict[str, Any], reserved: set[tuple]) -> None:
        doc = job["doc"]
        chunk = job["chunk"]
        doc_id, chunk_id, voice_id, speed = doc["id"], chunk["id"], job["voice_id"], job["speed"]
        try:
            # If the document was deleted while this job was queued/running,
            # discard the result instead of writing it back to a deleted directory.
            if doc_id in self._deleted_docs:
                logger.debug("discarding synthesis result for deleted document %s", doc_id)
                return
            # gpu_mode flipped to "paused" between this job being dispatched
            # and now (e.g. the user hit "Paused" mid-dispatch) -- discard
            # rather than reload/acquire the engine `set_gpu_mode` just
            # unloaded. `_next_job` is the primary guard (stops handing out
            # new jobs at all); this covers the narrow race window for one
            # already in flight.
            if self.engines.gpu_mode == "paused" or self.engines.vram_pressure:
                logger.debug(
                    "discarding job for %s/%s: gpu_mode=%s vram_pressure=%s",
                    doc_id, chunk_id, self.engines.gpu_mode, self.engines.vram_pressure,
                )
                return

            await audio_store.set_status(self.db, doc_id, chunk_id, engine_id, voice_id, speed, "synthesizing")
            await self.engines.acquire(engine_id)

            # Every engine synthesizes only at the 1.0 base speed; every
            # other requested speed is derived via ffmpeg atempo from that
            # base (see `audio_store.derive_speed_variant`) — this used to
            # be gated on the engine's own `supports_speed` (Kokoro
            # synthesized non-1.0 speeds natively), but Kokoro's native
            # speed control turned out to be inaccurate past ~1.5x (see
            # CLAUDE.md/the hybrid-speed bug report), so the API now
            # ignores `supports_speed` entirely for scheduling purposes —
            # it stays in the wire contract (`engine_schemas.py`) purely as
            # informational engine metadata, unused here.
            if speed != 1.0:
                await self._ensure_base_speed(engine_id, doc, chunk)
                # Re-check if document was deleted while _ensure_base_speed was running
                if doc_id in self._deleted_docs:
                    logger.debug("discarding speed-variant derivation result for deleted document %s", doc_id)
                    return
                opath = await audio_store.derive_speed_variant(
                    doc_id=doc_id, chunk_id=chunk_id, engine_id=engine_id, voice_id=voice_id,
                    from_speed=1.0, to_speed=speed,
                )
                # Re-check if document was deleted while derive_speed_variant was running
                if doc_id in self._deleted_docs:
                    logger.debug("discarding derived speed audio for deleted document %s", doc_id)
                    shutil.rmtree(get_docs_dir() / doc_id, ignore_errors=True)
                    return
                sidecar = audio_store.read_sidecar(doc_id, engine_id, voice_id, speed, chunk_id) or {}
                duration_s = sidecar.get("duration_s", 0.0)
                degraded = bool(sidecar.get("degraded"))
                timing_source_out = sidecar.get("timing_source", "none")
            else:
                synth = await self.engines.synthesize(engine_id, chunk["normalized_text"], voice_id, speed)
                # Re-check if document was deleted while synthesize was running
                if doc_id in self._deleted_docs:
                    logger.debug("discarding synthesis result for deleted document %s", doc_id)
                    return
                words, timing_source_out = timings.compute_words(
                    chunk_text=chunk["text"],
                    chunk_normalized_text=chunk["normalized_text"],
                    engine_words=[w.model_dump() for w in synth.words] if synth.words else None,
                    engine_timing_source=synth.timing_source,
                    duration_s=synth.duration_s,
                )
                degraded = synth.meta.degraded or self._guard_degraded(
                    chunk["normalized_text"], synth.duration_s
                )
                opath = await audio_store.write(
                    doc_id=doc_id, chunk_id=chunk_id, engine_id=engine_id, voice_id=voice_id, speed=speed,
                    synth=synth, words=words, timing_source=timing_source_out,
                    text_hash=chunk["text_hash"], degraded=degraded,
                )
                # Re-check if document was deleted while write was running
                if doc_id in self._deleted_docs:
                    logger.debug("discarding written audio for deleted document %s", doc_id)
                    shutil.rmtree(get_docs_dir() / doc_id, ignore_errors=True)
                    return
                duration_s = synth.duration_s

            final_status = "degraded" if degraded else "ready"
            # Re-check if document was deleted right before the final status update/publish
            if doc_id in self._deleted_docs:
                logger.debug("discarding status update and publish for deleted document %s", doc_id)
                return
            await audio_store.set_status(
                self.db, doc_id, chunk_id, engine_id, voice_id, speed, final_status,
                duration_s=duration_s, timing_source=timing_source_out, path=str(opath),
            )
            self._ready_cache.add((doc_id, chunk_id, engine_id, voice_id, speed))
            # A chunk that just landed ready/degraded should start any
            # future failure's re-arm round count fresh (see
            # `_maybe_rearm_transient_failures`) rather than inheriting
            # whatever it had accumulated the last time it was failing.
            rearm_key = (doc_id, chunk_id, engine_id, voice_id, speed)
            self._rearm_rounds.pop(rearm_key, None)
            self._rearm_next_at.pop(rearm_key, None)
            # Feeds `recent_chunk_rate`'s ETA estimate -- appended for
            # every chunk of every doc (queued or just playing), not only
            # queued ones, since the panel's ETA cares about actual
            # recent throughput regardless of what happened to earn it.
            self._chunk_completions.append(time.monotonic())
            # Feeds `active_doc_ids`' anti-flicker grace window -- see
            # ACTIVE_DOC_GRACE_S. Also per-doc, also unconditional on
            # queued-vs-playing, for the same reason as the line above.
            self._last_active[doc_id] = time.monotonic()
            await self.bus.publish(
                f"doc:{doc_id}", "chunk.ready",
                {
                    "chunk_id": chunk_id, "engine_id": engine_id, "voice_id": voice_id,
                    "speed": speed, "duration_s": duration_s, "degraded": degraded,
                },
            )
            # A3.4: a *queued* document (`background_synthesis`, read from
            # the `doc` row `_next_job` handed this job -- fine even if
            # it's gone slightly stale mid-job) that just ran out of
            # non-ready chunks for its own (engine, voice) leaves the
            # queue on its own, via `_notify_doc_complete` below.
            #
            # Wrapped in its own try/except, deliberately OUTSIDE the
            # chunk's own success path above: the chunk already landed
            # ready/degraded and its status is already committed by this
            # point, so a failure here must never fall through to this
            # function's own `except Exception` below, which would
            # wrongly re-record THIS chunk as a transient failure and
            # clobber the status it just wrote.
            try:
                if doc["background_synthesis"] and await self._doc_fully_synthesized(
                    doc_id, engine_id, voice_id
                ):
                    await self._notify_doc_complete(doc_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("generation-queue completion check failed for doc %s", doc_id)
        except asyncio.CancelledError:
            raise
        except audio_store.DocumentDeleted:
            # Document was deleted while this job was in-flight; discard the result
            logger.debug("synthesis result discarded for deleted document %s", doc_id)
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

    # -- throughput / ETA, and the generation-queue completion hook -------

    def active_doc_ids(self) -> set[str]:
        """The set of doc_ids the scheduler is ACTUALLY synthesizing for
        right now (or was within the last `ACTIVE_DOC_GRACE_S` seconds) --
        ground truth for `services/generation.py::queue_state`'s per-item
        `state` field. This is the fix for the bug where `state`/
        `active_doc_id` used to be GUESSED (playing-doc-in-queue-or-else-
        queue-front) instead of observed: a playing-but-unqueued doc was
        invisible while some other, un-dispatched queued doc falsely
        claimed "generating", and a paused/vram-pressured scheduler still
        labelled queue position 0 as "generating" even though nothing was
        being dispatched at all.

        `_reserved`'s in-flight job keys (key[0] is a doc_id, see
        `__init__`) ARE that ground truth for "this exact instant" -- but
        checking only that flickers, since there's a real gap between one
        chunk's reserved entry being discarded and the next one for the
        same doc being reserved (see `ACTIVE_DOC_GRACE_S`). `_last_active`
        (updated in `_run_job` on every chunk that lands ready/degraded)
        papers over exactly that gap.

        Deliberately returns an empty set outright while paused/under
        vram_pressure (the same condition `_next_job` itself gates
        dispatch on) rather than letting the grace window keep reporting a
        doc as "generating" after dispatch has actually stopped -- a
        book's queue slot must read "generating" only while the GPU is
        truly working on it, not for a few more seconds into a pause the
        user just asked for."""
        if self.engines.gpu_mode == "paused" or self.engines.vram_pressure:
            return set()
        now = time.monotonic()
        active = {key[0] for reserved in self._reserved.values() for key in reserved}
        active |= {doc_id for doc_id, at in self._last_active.items() if now - at <= ACTIVE_DOC_GRACE_S}
        return active

    def recent_chunk_rate(self) -> float | None:
        """Chunks/second averaged over `_chunk_completions`' rolling
        window (appended to in `_run_job` on every ready/degraded chunk,
        across every doc, not just queued ones) -- feeds `services/
        generation.py::queue_state`'s ETA. Returns None -- never a
        fabricated number -- when there aren't at least `MIN_RATE_SAMPLES`
        completions yet, or when the newest one is more than
        `RATE_STALE_S` old (synthesis has been idle/paused/starved for a
        while; whatever rate was seen minutes ago says nothing honest
        about right now)."""
        if len(self._chunk_completions) < MIN_RATE_SAMPLES:
            return None
        now = time.monotonic()
        newest = self._chunk_completions[-1]
        if now - newest > RATE_STALE_S:
            return None
        elapsed = newest - self._chunk_completions[0]
        if elapsed <= 0:
            # All samples landed at effectively the same instant (a burst
            # of very fast/cached completions) -- can't derive a rate from
            # zero elapsed time; not worth fabricating one either.
            return None
        return (len(self._chunk_completions) - 1) / elapsed

    async def _doc_fully_synthesized(self, doc_id: str, engine_id: str, voice_id: str) -> bool:
        """Whether every chunk of `doc_id` has landed `ready`/`degraded`
        for `(engine_id, voice_id)` at `audio_store.BASE_SPEED` -- the
        completion condition `_run_job` dequeues a queued document on
        (A3.4). Base-speed readiness is the right check regardless of the
        doc's own configured speed -- see `routers/audio.py::
        get_synthesis_progress`'s docstring ("base-speed readiness IS has
        this chunk been generated, independent of playback speed"): a
        non-1.0 job always synthesizes the 1.0 base before deriving the
        requested speed (the `speed != 1.0` branch above), so base-speed
        completion implies the doc's own speed is done too.

        Deliberately NOT `audio_store.synthesis_summary` (what `GET
        /docs/{id}/synthesis` and `services/generation.py::queue_state`
        use): that always re-reads and re-parses `chunks.json` from disk,
        which is fine called occasionally per-document but not from here,
        which runs after EVERY completed chunk of a queued doc -- on a
        large book (~7k chunks) that would re-parse a multi-MB JSON file
        thousands of times over one document's generation. Reuses
        `_load_doc_data`'s already-cached chunk list instead (populated by
        `_next_job`'s own candidate scan, no extra disk read) plus one
        indexed `chunk_audio` query."""
        chunks, _block_kind = self._load_doc_data(doc_id)
        if not chunks:
            return True
        cur = await self.db.execute(
            "SELECT chunk_id, status FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=?",
            (doc_id, engine_id, voice_id, audio_store.BASE_SPEED),
        )
        db_status = {row["chunk_id"]: row["status"] for row in await cur.fetchall()}
        return all(db_status.get(c["id"], "pending") in ("ready", "degraded") for c in chunks)

    async def _notify_doc_complete(self, doc_id: str) -> None:
        """Awaits every `add_completion_listener` callback for `doc_id` --
        see that method's docstring. A listener raising is logged, not
        propagated: one broken listener must not stop `_run_job` from
        finishing its own bookkeeping, and must not stop any OTHER
        registered listener from running."""
        for cb in self._completion_listeners:
            try:
                await cb(doc_id)
            except Exception:
                logger.exception("generation-queue completion listener failed for doc %s", doc_id)

    def _note_engine_unreachable(self, engine_id: str) -> None:
        """Advances `engine_id`'s dispatch backoff (capped exponential —
        `ENGINE_BACKOFF_BASE_S` doubling up to `ENGINE_BACKOFF_CAP_S`) so
        `_engine_loop` stops hammering a down/erroring engine with a fresh
        `/load` + `/synthesize` attempt every dispatch tick. Cleared
        immediately by `reset_failed_for_engine` once `EngineManager`
        reports the engine reachable again."""
        prev_delay = self._engine_backoff_delay.get(engine_id)
        delay = min(prev_delay * 2, ENGINE_BACKOFF_CAP_S) if prev_delay else ENGINE_BACKOFF_BASE_S
        self._engine_backoff_delay[engine_id] = delay
        self._engine_backoff_until[engine_id] = time.monotonic() + delay
        logger.warning(
            "engine %r unreachable/erroring; backing off its synthesis queue for %.1fs", engine_id, delay
        )

    async def _record_transient_failure(
        self, doc_id: str, chunk_id: str, engine_id: str, voice_id: str, speed: float, exc: Exception
    ) -> None:
        """Shared attempts-counter path for failures that *might* succeed
        on a later try (repeated 5xx, connection errors, guard/derive
        issues).

        Engine-side failures (`_is_engine_side_exc` — unreachable, or a
        reachable engine erroring) back the whole engine's queue off (see
        `_note_engine_unreachable`) instead of retrying within seconds, and
        are tagged `TRANSIENT_ERROR_PREFIX` so `reset_failed_for_engine`
        (and `routers/audio.py`'s 404-vs-410 branch) can tell them apart
        from a permanent 4xx/internal-bug failure once the engine is
        reachable again. A pure connectivity failure
        (`_is_engine_unreachable_exc`) never even reaches `MAX_ATTEMPTS` —
        it was never the chunk's fault, so it stays `pending` forever
        (paced by the backoff) rather than becoming a dead-end `failed`.
        Anything else (guard/derive bugs, unexpected errors) keeps the
        original untagged, eventually-permanent behavior — those aren't
        about engine reachability, so they must NOT auto-resurrect just
        because the engine came back."""
        engine_side = _is_engine_side_exc(exc)
        if engine_side:
            self._note_engine_unreachable(engine_id)

        if _is_engine_unreachable_exc(exc):
            await audio_store.increment_attempts(self.db, doc_id, chunk_id, engine_id, voice_id, speed)
            await audio_store.set_status(
                self.db, doc_id, chunk_id, engine_id, voice_id, speed, "pending",
                error=f"{TRANSIENT_ERROR_PREFIX}{exc}",
            )
            return

        attempts = await audio_store.increment_attempts(self.db, doc_id, chunk_id, engine_id, voice_id, speed)
        error_text = f"{TRANSIENT_ERROR_PREFIX}{exc}" if engine_side else str(exc)
        if attempts >= MAX_ATTEMPTS:
            await audio_store.set_status(
                self.db, doc_id, chunk_id, engine_id, voice_id, speed, "failed", error=error_text
            )
            await self.bus.publish(
                f"doc:{doc_id}", "chunk.failed",
                {"chunk_id": chunk_id, "engine_id": engine_id, "voice_id": voice_id, "speed": speed, "error": error_text},
            )
        else:
            await audio_store.set_status(
                self.db, doc_id, chunk_id, engine_id, voice_id, speed, "pending", error=error_text
            )

    async def _ensure_base_speed(self, engine_id: str, doc: aiosqlite.Row, chunk: dict[str, Any]) -> None:
        doc_id, chunk_id, voice_id = doc["id"], chunk["id"], doc["voice_id"]
        if audio_store.status(chunk, doc_id, engine_id, voice_id, 1.0) == "ready":
            return
        synth = await self.engines.synthesize(engine_id, chunk["normalized_text"], voice_id, 1.0)
        # Re-check if document was deleted while synthesize was running
        if doc_id in self._deleted_docs:
            logger.debug("discarding base-speed synthesis result for deleted document %s", doc_id)
            return
        words, timing_source_out = timings.compute_words(
            chunk_text=chunk["text"],
            chunk_normalized_text=chunk["normalized_text"],
            engine_words=[w.model_dump() for w in synth.words] if synth.words else None,
            engine_timing_source=synth.timing_source,
            duration_s=synth.duration_s,
        )
        degraded = synth.meta.degraded or self._guard_degraded(
            chunk["normalized_text"], synth.duration_s
        )
        opath = await audio_store.write(
            doc_id=doc_id, chunk_id=chunk_id, engine_id=engine_id, voice_id=voice_id, speed=1.0,
            synth=synth, words=words, timing_source=timing_source_out,
            text_hash=chunk["text_hash"], degraded=degraded,
        )
        # Re-check if document was deleted while write was running
        if doc_id in self._deleted_docs:
            logger.debug("discarding base-speed written audio for deleted document %s", doc_id)
            shutil.rmtree(get_docs_dir() / doc_id, ignore_errors=True)
            return
        # Re-check if document was deleted right before the final status update
        if doc_id in self._deleted_docs:
            logger.debug("discarding base-speed status update for deleted document %s", doc_id)
            return
        await audio_store.set_status(
            self.db, doc_id, chunk_id, engine_id, voice_id, 1.0,
            "degraded" if degraded else "ready",
            duration_s=synth.duration_s, timing_source=timing_source_out, path=str(opath),
        )
        self._ready_cache.add((doc_id, chunk_id, engine_id, voice_id, 1.0))
