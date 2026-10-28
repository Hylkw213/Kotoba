"""The synthesis scheduler: one `asyncio.Task` per engine-pool INSTANCE (see
"M12 Phase 2" below -- a bare engine id for a non-replicated engine, same
as before that phase), pulling from a *derived* queue (chunks lacking
ready audio for their doc's active `(engine, voice, speed)`) — nothing is
lost on restart since the queue is recomputed from `documents` +
`chunk_audio` + the on-disk cache every tick, never persisted as its own
list.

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

M12 Phase 2: pool-aware dispatch across a replica pool
--------------------------------------------------------
An engine id can back onto more than one running container (see
`services/engines.py`'s "Replica pools" section) -- today only Kokoro
does. Each instance in that pool (`EngineInstance.instance_id` -- the
bare engine id for replica 0, `f"{engine_id}#N"` for the rest) now runs
its OWN dispatch loop (`_instance_loop`, one `asyncio.Task` each, kept in
`_tasks`/`_background_tasks`), with its own concurrency budget
(`ENGINE_CONCURRENCY`, applied per instance -- each replica is an
independent process with its own G2P/GPU locks), its own dispatch backoff
(`_engine_backoff_until`/`_delay`, now keyed by INSTANCE id -- see
`_note_engine_unreachable`), and its own `_reserved`/`_wake` entry -- one
instance being backed off or mid-synthesize never blocks another.

The pool splits into exactly two roles, per the user's own framing of the
policy ("keep one container reserved for whatever's playing, and use
however many are left to generate multiple queued books in parallel"):

  - The RESERVED instance is always replica 0 -- the only one with a host
    port, and the one every pre-M12 test/tool/caller already assumes
    exists. It tries tier 0 (priority) and tier 1 (position forward-fill)
    FIRST on every dispatch slot, falling back to background work only
    once neither has anything to offer, and re-checking both ahead of
    every new slot after that -- so priority/position work is never stuck
    waiting behind an already-dispatched background chunk (it just
    doesn't preempt one already in flight, which is fine -- picking it up
    next dispatch tick, same as pre-M12-Phase-2's single-stream loop, is
    all the spec asks for). See `_instance_loop`'s docstring for exactly
    what its fallback does in a pool of 1 (today's unmodified whole-queue
    drain, byte-for-byte) versus a real multi-replica pool (claims one
    queued doc at a time, same as every background instance).
  - Every OTHER instance is a pure BACKGROUND instance: it claims exactly
    one queued (`background_synthesis=1`, not currently playing) document
    at a time (`_claim_next_document`/`_claimed_docs`) and drains ONLY
    that document's own backlog + skipped chunks (`_next_job`'s
    `assigned_doc_id` path) to completion before claiming the next one --
    never priority, never position, never a second document at once (the
    spec: "strictly one queued document per background instance"; one
    document split across several idle replicas is a possible future
    enhancement, explicitly out of scope here).

`_claimed_docs` (doc_id -> the instance_id currently draining it) is the
only cross-instance coordination this needs: the reserved instance's own
background fallback (once pool_size > 1) and every `_claim_next_document`
call both skip a document already claimed by someone else, so two
instances can never end up dispatching the very same chunk under two
separate `reserved` sets that have no visibility into each other. A claim
is released the moment its document is exhausted (or permanently stuck on
a failed chunk `_next_job` will never re-offer), gets deleted/dequeued out
from under it, starts being played (the reserved instance takes over
immediately), or its owning instance gets backed off (VRAM-governor
eviction, unreachable container) -- see `_instance_loop`'s eviction-
release handling -- so a shrinking pool never leaves a queued book frozen
behind a replica that can't currently do anything, only slower (the
spec's degradation requirement: "must never stall the queue, only slow it
down").

`gpu_mode="balanced"` never dispatches to a background instance at all (see
the `gpu_mode` paragraph below) -- that mode's whole point is a modest GPU
footprint, the opposite of running extra replicas.

Re-evaluated after every completed chunk (or on an explicit wake) so a seek
retargets within one in-flight chunk's synth time.

`EngineManager.gpu_mode` ("full"|"balanced"|"paused", see `services/
engines.py`) gates dispatch in `_next_job`: "paused" hands out no jobs at
all, "balanced" keeps a `BALANCED_BUFFER_S` buffer of audio ahead of the
playhead for only the actively-playing document (rank_doc 0), refilling it
in one burst once it drops below `BALANCED_REFILL_BELOW_S` (see
`_balanced_fill_limit`), and "full" forward-fills unbounded plus drains
every book set to Generate.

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

from app.config import get_docs_dir
from app.models import normalize_gpu_mode
from app.services import audio_store, chunk_store, timings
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

# `gpu_mode="balanced"` (see `EngineManager.set_gpu_mode`) forward-fills a
# buffer of this much audio ahead of the playhead, then stops; it only
# starts again once the buffer has played down below
# `BALANCED_REFILL_BELOW_S`, and then refills all the way back up in one
# burst (see `_balanced_fill_limit`). The gap between the two is what lets
# the GPU go fully idle between bursts -- long enough for
# `BALANCED_IDLE_UNLOAD_S` (services/engines.py) to unload the engine --
# instead of trickling out one chunk every few seconds and keeping the
# model loaded for the whole listening session. Measured in estimated
# seconds of *listening* -- speech length divided by the document's
# playback speed, since the player speeds the 1.0 audio up itself and at
# 1.5x the same chunks last a third less -- not chunks, since chunk length
# varies a lot.
BALANCED_BUFFER_S = 15 * 60.0
BALANCED_REFILL_BELOW_S = 5 * 60.0
# Speech-rate estimate for a chunk not synthesized yet (or not checked):
# `len(normalized_text) / this` seconds. Kokoro at 1.0x speaks English at
# roughly 14-16 characters/second; only used to size the buffer above, so
# being somewhat off just shifts where a burst stops.
ESTIMATED_CHARS_PER_S = 15.0

# A failed/pending chunk_audio row's `error` is tagged with this prefix when
# the failure was engine-side (unreachable, or a reachable engine erroring)
# rather than a permanent bad-input 4xx — `reset_failed_for_engine` and
# `routers/audio.py`'s 404-vs-410 branch both key off this tag to decide
# whether a `failed` row is safe to resurrect once the engine is reachable
# again. A plain (untagged) `failed` error means either a permanent 4xx or
# an unexpected internal bug — neither should auto-retry just because the
# engine came back.
TRANSIENT_ERROR_PREFIX = "[transient] "

# Per-instance dispatch backoff (capped exponential) applied by `_instance_loop`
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

# Guard bounds (plan "Risks -> TTS hallucination"): a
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


class _ReadyCache:
    """Set-like memo of job keys `(doc_id, chunk_id, engine, voice, speed)`
    already confirmed `ready`, bucketed by doc id so dropping a document
    (or one chunk of it) is O(that doc) instead of rebuilding the whole
    set."""

    def __init__(self) -> None:
        self._by_doc: dict[str, set[tuple]] = {}

    def add(self, key: tuple) -> None:
        self._by_doc.setdefault(key[0], set()).add(key)

    def __contains__(self, key: object) -> bool:
        bucket = self._by_doc.get(key[0]) if isinstance(key, tuple) and key else None
        return bucket is not None and key in bucket

    def __len__(self) -> int:
        return sum(len(b) for b in self._by_doc.values())

    def discard(self, key: tuple) -> None:
        bucket = self._by_doc.get(key[0])
        if bucket:
            bucket.discard(key)

    def discard_doc(self, doc_id: str) -> None:
        self._by_doc.pop(doc_id, None)

    def discard_chunk(self, doc_id: str, chunk_id: str) -> None:
        bucket = self._by_doc.get(doc_id)
        if bucket:
            bucket.difference_update({k for k in bucket if k[1] == chunk_id})


class Scheduler:
    def __init__(self, db: aiosqlite.Connection, bus: EventBus, engines: EngineManager) -> None:
        self.db = db
        self.bus = bus
        self.engines = engines

        # Keyed by bare engine id -- the RESERVED instance's (replica 0's)
        # dispatch task. Unchanged shape/key from before M12 Phase 2 on
        # purpose: every existing caller/test that does `engine_id in
        # sched._tasks` keeps working unmodified. Every OTHER instance's
        # task (a pool-backed engine's background replicas) lives in
        # `_background_tasks` instead, keyed by instance_id -- see
        # `_ensure_engine_task`/`_instance_loop`.
        self._tasks: dict[str, asyncio.Task] = {}
        self._background_tasks: dict[str, asyncio.Task] = {}
        # `_wake`/`_reserved` below are keyed by INSTANCE id now (M12 Phase
        # 2) -- for replica 0 (`EngineInstance.instance_id` == the bare
        # engine id), that's exactly the same key every pre-Phase-2
        # caller/test already uses, so nothing keyed off a bare "kokoro"
        # id anywhere in this file or its tests needs to change.
        self._wake: dict[str, asyncio.Event] = {}
        self._priority: dict[str, list[str]] = {}  # doc_id -> chunk_ids, most-recent-first
        # doc_id -> time.monotonic() of the last priority()/resume() -- the
        # "currently playing" mark (see PLAYING_TTL_S / `_docs_for_engine`).
        self._playing: dict[str, float] = {}
        self._active_order: list[str] = []  # doc_ids, most-recently-touched first
        # `gpu_mode="balanced"`: docs whose buffer dropped below
        # `BALANCED_REFILL_BELOW_S` and are being refilled up to
        # `BALANCED_BUFFER_S` -- see `_balanced_fill_limit`.
        self._balanced_refilling: set[str] = set()
        self._doc_cache: dict[str, tuple[list[dict[str, Any]], dict[str, str]]] = {}
        # id -> chunk lookup for `_priority_candidates` (only ever built for
        # a doc that actually has a live priority list -- see
        # `_chunk_by_id`), invalidated in lockstep with `_doc_cache`.
        self._chunk_by_id_cache: dict[str, dict[str, dict[str, Any]]] = {}
        self._reserved: dict[str, set[tuple]] = {}  # instance_id -> in-flight job keys
        # M12 Phase 2: doc_id -> the instance_id currently draining it as
        # its background instance (or the reserved instance, once its own
        # fallback claims one too -- see `_instance_loop`'s docstring).
        # The ONLY cross-instance coordination `_claim_next_document`/
        # `_next_job`'s whole-queue fallback path need to never dispatch
        # the same chunk from two instances at once -- see the module
        # docstring's "M12 Phase 2" section. Always empty for a pool of 1
        # (nothing ever calls `_claim_next_document`), which is exactly
        # what makes that case behave byte-identically to before this
        # phase.
        self._claimed_docs: dict[str, str] = {}
        # Chunk keys (doc_id, chunk_id, engine_id, voice_id, speed) already
        # confirmed `"ready"` by `audio_store.status()` — memoizes the
        # per-chunk disk stat+JSON-parse `_next_job` would otherwise redo
        # on *every* dispatch call for every already-ready chunk in the
        # doc (O(ready-count) per call, O(chunks^2) cumulative over a
        # whole synthesis run), which was blocking the event loop for
        # extended stretches on large documents.
        self._ready_cache = _ReadyCache()
        self._deleted_docs: set[str] = set()
        self._stopping = False
        # Per-engine dispatch backoff — see `_note_engine_unreachable`/
        # `reset_failed_for_engine` and `_instance_loop`'s use of these.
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
        which would silently drop a user's "paused"/"balanced" choice (and,
        for "paused", start dispatching jobs again) across a routine
        `docker compose up`/crash/restart, not just an explicit `PUT
        /api/settings`. Read directly here (not via `routers/settings.py`)
        since that router only runs in response to a request."""
        cur = await self.db.execute("SELECT gpu_mode, vram_reserve_mb FROM settings WHERE id = 1")
        row = await cur.fetchone()
        if row is not None:
            stored_mode = normalize_gpu_mode(row["gpu_mode"])
            if stored_mode != self.engines.gpu_mode:
                await self.engines.set_gpu_mode(stored_mode)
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
        tasks = list(self._tasks.values()) + list(self._background_tasks.values())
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
        # Self-heal: an explicit request for a chunk must never be skipped
        # because of a stale "already ready" memo (its file may be gone).
        for cid in chunk_ids:
            self.forget_chunk(doc_id, cid)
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
        self._ready_cache.discard_doc(doc_id)
        chunk_store.invalidate(doc_id)
        self._rearm_rounds = {k: v for k, v in self._rearm_rounds.items() if k[0] != doc_id}
        self._rearm_next_at = {k: v for k, v in self._rearm_next_at.items() if k[0] != doc_id}
        self._last_active.pop(doc_id, None)
        self._balanced_refilling.discard(doc_id)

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
        # Clear any reserved jobs for this doc (so _next_job won't re-add
        # them), across every instance (`_reserved` is keyed by instance_id
        # since M12 Phase 2 -- iterating `.items()` and ignoring the key
        # still reaches every one of them, same as before).
        for _instance_id, reserved in self._reserved.items():
            to_remove = {k for k in reserved if k[0] == doc_id}
            reserved -= to_remove
        # Also release any M12 Phase 2 background-instance claim on this
        # doc -- `stop_document` can fire mid-drain (a delete while a
        # background instance owns it), and a stale claim on a doc that's
        # about to vanish from `_docs_for_engine` (soft-deleted) would
        # otherwise sit in `_claimed_docs` until that instance's own next
        # idle check notices `_next_job_for_claimed_doc` returns `None`
        # (harmless, but no reason to wait for it).
        self._claimed_docs.pop(doc_id, None)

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
        self._ready_cache.discard_chunk(doc_id, chunk_id)

    def _cached_ready(self, key: tuple) -> bool:
        """`key in _ready_cache`, but self-healing: a memoized-ready chunk
        whose `.opus` file has vanished (cache cleared / pruned / deleted
        by hand) is dropped from the memo and reported not-ready, so it is
        re-synthesized instead of being skipped forever (and counted as
        buffered by the balanced refill)."""
        if key not in self._ready_cache:
            return False
        doc_id, chunk_id, engine_id, voice_id, speed = key
        if audio_store.opus_path(doc_id, engine_id, voice_id, speed, chunk_id).exists():
            return True
        self._ready_cache.discard(key)
        return False

    async def rearm_failed_for_priority(
        self, doc_id: str, chunk_ids: list[str], engine_id: str, voice_id: str, speed: float = audio_store.BASE_SPEED
    ) -> int:
        """An explicit priority request (the player needs this chunk NOW)
        for a `[transient]`-failed chunk resets it to `pending` right away
        instead of waiting for `_maybe_rearm_transient_failures`' timer /
        the loop going idle. Permanently failed rows (no transient tag) are
        left alone. Returns the number of chunks re-armed."""
        if not chunk_ids:
            return 0
        n = 0
        for chunk_id in chunk_ids:
            cur = await self.db.execute(
                "SELECT error FROM chunk_audio WHERE doc_id=? AND chunk_id=? AND engine_id=? AND voice_id=? "
                "AND speed=? AND status='failed'",
                (doc_id, chunk_id, engine_id, voice_id, speed),
            )
            row = await cur.fetchone()
            if row is None or not (row["error"] or "").startswith(TRANSIENT_ERROR_PREFIX):
                continue
            await audio_store.set_status(
                self.db, doc_id, chunk_id, engine_id, voice_id, speed, "pending", attempts=0, error=None,
            )
            self._rearm_next_at.pop((doc_id, chunk_id, engine_id, voice_id, speed), None)
            n += 1
        if n:
            self._wake_engine(engine_id)
        return n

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
        count fresh if it ever fails again.

        M12 Phase 2 / code-review finding #4: this recovery signal is a
        MERGED, per-engine health transition (`EngineManager._recompute_
        merged`/`add_recovery_listener` -- Phase 1 never grew a per-
        INSTANCE recovery listener), so it can't say which specific
        replica came back on its own. It USED to clear backoff for every
        instance in the pool indiscriminately on that assumption -- but
        that's a thundering herd (every replica retries at once even
        though only one recovered) and, worse, resets a persistently-dead
        replica's exponential backoff back to `ENGINE_BACKOFF_BASE_S`
        instead of letting it keep climbing toward `ENGINE_BACKOFF_CAP_S`,
        so a genuinely-still-down replica gets hammered with a fresh
        `/load` every time some OTHER replica of the same engine recovers.
        Fixed by checking each instance's own CURRENT status via
        `list_instances` (the Phase 2 dispatch surface built for exactly
        this -- "is this specific one free/usable right now") and only
        clearing backoff for the ones that actually read reachable now --
        a still-unreachable/error instance keeps whatever backoff it had
        and simply backs off again (unchanged delay, not restarted) on its
        very next failed attempt, exactly as if this recovery signal had
        never fired for it at all."""
        instances = await self.engines.list_instances(engine_id)
        reachable_ids = {i["instance_id"] for i in instances if i["availability"] not in ("unreachable", "error")}
        for instance_id in reachable_ids:
            self._engine_backoff_delay.pop(instance_id, None)
            self._engine_backoff_until.pop(instance_id, None)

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
        """Called from `_instance_loop`'s idle-wait branch: the companion to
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
            # method only ever runs from inside the reserved instance's
            # own `_instance_loop` iteration (see its call site), which already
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
        """Ensures the RESERVED instance's dispatch task exists (unchanged
        key/shape from before M12 Phase 2 -- `engine_id in sched._tasks`
        keeps meaning exactly what it always did), and, for a pool-backed
        engine (Kokoro today), one background-instance task per additional
        replica in `self.engines.configs[engine_id].replica_urls`. Pool
        membership is read directly off the static config -- which
        replicas EXIST doesn't change at runtime; which ones are currently
        usable is an availability question each instance's own loop
        handles itself (backoff + claim release), not a reason to tear
        down or withhold its task."""
        if self._stopping:
            return
        task = self._tasks.get(engine_id)
        if task is None or task.done():
            self._wake.setdefault(engine_id, asyncio.Event())
            self._reserved.setdefault(engine_id, set())
            self._tasks[engine_id] = asyncio.create_task(self._instance_loop(engine_id, engine_id))

        cfg = self.engines.configs.get(engine_id)
        if cfg is None:
            return
        for i in range(1, 1 + len(cfg.replica_urls)):
            instance_id = f"{engine_id}#{i}"
            bg_task = self._background_tasks.get(instance_id)
            if bg_task is None or bg_task.done():
                self._wake.setdefault(instance_id, asyncio.Event())
                self._reserved.setdefault(instance_id, set())
                self._background_tasks[instance_id] = asyncio.create_task(
                    self._instance_loop(engine_id, instance_id)
                )

    def _instance_ids_for_engine(self, engine_id: str) -> list[str]:
        """Every instance id in `engine_id`'s pool (itself for replica 0,
        `f"{engine_id}#i"` for each `replica_urls` entry) -- used wherever
        per-engine bookkeeping that predates pools (dispatch backoff, the
        wake signal) needs to reach every replica now that dispatch is
        pool-aware. Reads the STATIC pool shape straight off `self.engines.
        configs` rather than `list_instances()` (which does a live status
        refresh) -- only "which instance ids exist" is needed here, not
        any instance's current health."""
        cfg = self.engines.configs.get(engine_id)
        if cfg is None:
            return [engine_id]
        return [engine_id] + [f"{engine_id}#{i}" for i in range(1, 1 + len(cfg.replica_urls))]

    def _wake_instance(self, instance_id: str) -> None:
        ev = self._wake.get(instance_id)
        if ev is not None:
            ev.set()

    def _wake_engine(self, engine_id: str) -> None:
        """Wakes every instance loop belonging to `engine_id` -- at minimum
        the reserved instance, which is the one priority/position work
        needs to interrupt promptly (settings changes, `priority()`,
        engine recovery). Waking the background instances too is a cheap
        no-op `asyncio.Event.set()` when they have nothing new to do, and
        it DOES matter for a `gpu_mode` flip (paused/balanced <-> full): a
        background instance needs to notice that and either release its
        claim or start claiming again without waiting out `IDLE_POLL_S`."""
        for instance_id in self._instance_ids_for_engine(engine_id):
            self._wake_instance(instance_id)

    def wake_all_engines(self) -> None:
        """Wakes every instance loop task that currently exists (reserved
        AND background, for every engine) — called by `PUT /api/settings`
        right after a `gpu_mode` change so the new mode (buffered forward-fill,
        no dispatch at all, a return to unbounded prefetch, or background
        instances starting/stopping claiming work) takes effect within one
        `IDLE_POLL_S` tick instead of waiting it out. A no-op for an
        instance with no task yet (nothing queued for its engine);
        `retarget()`/`_ensure_engine_task` create one on demand the next
        time a document targets it. Calls `_wake_instance` directly
        (rather than `_wake_engine`, which re-derives "every instance of
        THIS engine" from a single id) since `self._wake`'s keys already
        ARE every instance of every engine."""
        for instance_id in list(self._wake.keys()):
            self._wake_instance(instance_id)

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

    def _pool_size(self, engine_id: str) -> int:
        """1 + the number of `replica_urls` configured for `engine_id` --
        static config, not a live availability count (see
        `_instance_ids_for_engine`'s docstring for why that distinction
        matters here). Falls back to 1 for an unknown engine id rather than
        raising -- `_instance_loop` reads this purely to decide which
        fallback shape the reserved instance uses, and "behave like a pool
        of 1" is the safe default if the config ever went missing out from
        under a running task."""
        cfg = self.engines.configs.get(engine_id)
        return 1 + len(cfg.replica_urls) if cfg is not None else 1

    def _release_claim(self, doc_id: str, instance_id: str) -> None:
        """Releases `instance_id`'s claim on `doc_id` (see `_claimed_docs`)
        so `_claim_next_document` can hand it to another free instance --
        or back to this very one, next tick, if it's still the best-ranked
        unclaimed document. Guarded on `instance_id` actually holding the
        claim so a stale/duplicate release (e.g. two near-simultaneous
        release paths for the same doc -- exhaustion and a mode/backoff
        change landing on the same tick) can never steal back a claim some
        OTHER instance has since legitimately taken."""
        if self._claimed_docs.get(doc_id) == instance_id:
            del self._claimed_docs[doc_id]

    async def _claim_next_document(self, engine_id: str, instance_id: str) -> str | None:
        """Assigns the next unclaimed queued document (`background_
        synthesis=1`, NOT currently playing -- a playing doc's priority/
        position handling belongs to the reserved instance alone, see the
        module docstring's "M12 Phase 2" section, so it's never eligible
        to be claimed here even if it also happens to be queued) to a free
        `instance_id`, ranked by `_doc_rank_key`'s queue-position ordering
        among queued docs (the same `_doc_rank_key` `_next_job`'s
        whole-queue path uses -- reused rather than reinvented, per the
        spec). Documents already claimed by ANOTHER instance are skipped
        (spec: "strictly one queued document per background instance").
        Returns `None`, leaving `instance_id` idle, when every eligible
        document is already claimed or there simply aren't any -- the
        "more instances than queued books" case (spec #3): extras stay
        idle, no speculative work, no splitting one book across replicas."""
        docs = await self._docs_for_engine(engine_id)
        queued = [d for d in docs if d["background_synthesis"] and not self.is_playing(d["id"])]
        queued.sort(key=self._doc_rank_key)
        for doc in queued:
            doc_id = doc["id"]
            if doc_id in self._claimed_docs:
                continue
            self._claimed_docs[doc_id] = instance_id
            logger.debug("instance %r claimed queued document %r", instance_id, doc_id)
            return doc_id
        return None

    async def _instance_loop(self, engine_id: str, instance_id: str) -> None:
        """One dispatch loop per pool INSTANCE (M12 Phase 2) -- see the
        module docstring's "M12 Phase 2" section for the reserved-vs-
        background role split this implements. `instance_id == engine_id`
        is always the reserved instance (replica 0); this is the only
        thing that distinguishes the two roles below -- everything else
        (concurrency, backoff, `_next_job` itself) is identical machinery
        reused by both.

        Degradation (spec #4, "pool shrinking must never stall the
        queue"): an instance backed off (`_note_engine_unreachable` --
        unreachable, or a VRAM-governor eviction surfacing as a failed
        `acquire_instance`/`synthesize_instance` call in `_run_job`)
        releases any claim it holds IMMEDIATELY, before waiting out the
        backoff -- not once the backoff expires -- so `_claim_next_
        document` can hand that document to a live instance (or, if this
        engine's whole pool has shrunk to one usable instance, back to the
        reserved instance's own fallback below) right away instead of it
        sitting frozen behind a dead replica's timer."""
        is_reserved = instance_id == engine_id
        pool_size = self._pool_size(engine_id)
        concurrency = ENGINE_CONCURRENCY.get(engine_id, DEFAULT_CONCURRENCY)
        wake = self._wake[instance_id]
        reserved = self._reserved[instance_id]
        inflight: set[asyncio.Task] = set()
        # The document this instance currently owns via `_claimed_docs`.
        # Background instances always go through this; the reserved
        # instance only once `pool_size > 1` and it falls back to
        # background work (see below) -- in a pool of 1 it never claims
        # anything, since `_next_job`'s unmodified whole-queue path (no
        # `assigned_doc_id`) already covers every queued doc on its own,
        # exactly as it did before this phase.
        assigned_doc_id: str | None = None
        try:
            while not self._stopping:
                # While backed off (see `_note_engine_unreachable`), don't
                # dispatch fresh jobs at this dead/erroring instance — just
                # wait out the remaining delay (or an early wake, e.g. from
                # `reset_failed_for_engine` clearing it). Already-inflight
                # jobs are still awaited below as normal.
                backoff_remaining = self._engine_backoff_until.get(instance_id, 0.0) - time.monotonic()
                if backoff_remaining > 0 and not inflight:
                    if assigned_doc_id is not None:
                        self._release_claim(assigned_doc_id, instance_id)
                        assigned_doc_id = None
                    wake.clear()
                    try:
                        await asyncio.wait_for(wake.wait(), timeout=min(IDLE_POLL_S, backoff_remaining))
                    except asyncio.TimeoutError:
                        pass
                    continue

                if not is_reserved:
                    # Background instance: no work at all outside "full"
                    # mode. gpu_mode="balanced" caps the WHOLE app to just
                    # the actively-playing doc's buffered forward-fill (see
                    # the module docstring's `gpu_mode` paragraph) -- a
                    # background instance's entire purpose is speculative
                    # queue-draining, which "balanced" explicitly opts out
                    # of; "paused"/`vram_pressure` mirror `_next_job`'s own
                    # top-level gate.
                    if self.engines.gpu_mode in ("paused", "balanced") or self.engines.vram_pressure:
                        if assigned_doc_id is not None:
                            self._release_claim(assigned_doc_id, instance_id)
                            assigned_doc_id = None
                        wake.clear()
                        try:
                            await asyncio.wait_for(wake.wait(), timeout=IDLE_POLL_S)
                        except asyncio.TimeoutError:
                            pass
                        continue
                    if assigned_doc_id is not None and self.is_playing(assigned_doc_id):
                        # The user started listening to this claimed doc --
                        # hand it back to the reserved instance's priority/
                        # position handling now instead of racing it (see
                        # `_next_job`'s claimed-doc exclusion in its
                        # whole-queue path).
                        self._release_claim(assigned_doc_id, instance_id)
                        assigned_doc_id = None
                    if assigned_doc_id is None:
                        assigned_doc_id = await self._claim_next_document(engine_id, instance_id)
                elif pool_size > 1 and assigned_doc_id is not None:
                    if self.is_playing(assigned_doc_id):
                        # Same hand-back, for the reserved instance's OWN
                        # claimed fallback work (only possible once
                        # pool_size > 1 -- see below).
                        self._release_claim(assigned_doc_id, instance_id)
                        assigned_doc_id = None
                    elif self.engines.gpu_mode in ("paused", "balanced") or self.engines.vram_pressure:
                        # A mode/pressure change landed while the reserved
                        # instance's OWN fallback held a claim -- release
                        # it rather than freeze it in a claimed-but-
                        # untouched state (the dispatch loop below already
                        # refuses to touch it either way once one of these
                        # is true, so holding the claim would only ever
                        # withhold the document from re-claiming once
                        # things return to normal, for no benefit).
                        self._release_claim(assigned_doc_id, instance_id)
                        assigned_doc_id = None

                while (
                    len(inflight) < concurrency
                    and self._engine_backoff_until.get(instance_id, 0.0) <= time.monotonic()
                ):
                    if is_reserved:
                        # Priority + position FIRST, always -- see the
                        # module docstring. In a pool of 1 (`pool_size ==
                        # 1`), `priority_position_only=False` reproduces
                        # `_next_job`'s original single-stream algorithm
                        # byte-for-byte (whole eligible queue, one
                        # generator chain) since nothing else could ever
                        # contest a claim. Once `pool_size > 1`, the
                        # reserved instance's own background help goes
                        # through the SAME claim-one-doc protocol as every
                        # other instance instead, so it can never dispatch
                        # a chunk some background instance is already
                        # draining (see `_claimed_docs`).
                        job = await self._next_job(
                            instance_id, reserved, priority_position_only=pool_size > 1
                        )
                        # The claim-based fallback itself must never run in
                        # "paused"/"balanced"/vram_pressure -- `_next_job`
                        # already refuses an `assigned_doc_id` job in all
                        # three (its own top-of-function gate, "balanced"
                        # checked again right where `assigned_doc_id` is
                        # handled), but checking here too avoids wasting a
                        # `_claim_next_document` DB round trip on a claim
                        # attempt that could never be dispatched anyway --
                        # and, for "balanced" specifically, avoids ever
                        # actually holding a claim on a queued document
                        # that mode has no business touching at all (module
                        # docstring's `gpu_mode` paragraph).
                        if (
                            job is None
                            and pool_size > 1
                            and self.engines.gpu_mode not in ("paused", "balanced")
                            and not self.engines.vram_pressure
                        ):
                            if assigned_doc_id is None:
                                assigned_doc_id = await self._claim_next_document(engine_id, instance_id)
                            if assigned_doc_id is not None:
                                # Code-review finding #5: re-check `is_
                                # playing` on EVERY dispatch slot here, not
                                # just once before this inner while loop
                                # started (see the outer-iteration hand-back
                                # check above it, `elif pool_size > 1 and
                                # assigned_doc_id is not None: if self.
                                # is_playing(...)`) -- this inner loop can
                                # fire up to `concurrency` dispatches per
                                # outer iteration without otherwise ever
                                # coming back here, so a `POST .../priority`
                                # landing mid-batch (between two of those
                                # dispatches) would otherwise let this
                                # instance keep handing out a few more
                                # position-UNAWARE backlog chunks for the
                                # very document the reserved instance's own
                                # tier-1 forward-fill is now independently
                                # about to start serving from the reading
                                # position -- two instances' `reserved` sets
                                # have no visibility into each other, so
                                # that's a real duplicate/overlapping-
                                # synthesis risk right when playback
                                # responsiveness matters most. Releasing and
                                # stopping this batch the instant it's
                                # noticed (rather than only at the next
                                # outer iteration) closes that window down
                                # to "at most one already-dispatched chunk",
                                # which the module docstring already
                                # accepts as fine (picked up next tick).
                                if self.is_playing(assigned_doc_id):
                                    self._release_claim(assigned_doc_id, instance_id)
                                    assigned_doc_id = None
                                else:
                                    job = await self._next_job(
                                        instance_id, reserved, assigned_doc_id=assigned_doc_id
                                    )
                    else:
                        if assigned_doc_id is None:
                            break  # nothing claimed -- nothing to dispatch this tick
                        if self.is_playing(assigned_doc_id):
                            # Finding #5, background-instance side of the
                            # same fix -- see the comment in the `is_
                            # reserved` branch above for the full race this
                            # closes. `break` (not `continue`) rather than
                            # looping straight to a re-claim: nothing else
                            # in this inner loop can advance `assigned_
                            # doc_id` mid-batch anyway (only the outer
                            # loop's top-of-iteration checks claim/release),
                            # so there's nothing further this batch can
                            # usefully do once the doc it was dispatching
                            # for just started playing.
                            self._release_claim(assigned_doc_id, instance_id)
                            assigned_doc_id = None
                            break
                        job = await self._next_job(instance_id, reserved, assigned_doc_id=assigned_doc_id)
                    if job is None:
                        break
                    reserved.add(job["key"])
                    inflight.add(asyncio.create_task(self._run_job(instance_id, job, reserved)))

                if not inflight:
                    if assigned_doc_id is not None:
                        # Nothing left to dispatch for the claimed doc
                        # right now, with nothing of ours in flight for it
                        # either -- it's done, or permanently stuck on a
                        # chunk `_next_job_for_claimed_doc` will never
                        # re-offer (see its docstring). Release the claim
                        # so a genuinely-finished doc's slot frees up for
                        # the next queued one right away (production always
                        # dequeues a finished doc via `_notify_doc_complete`
                        # before this is next reached, so the "done" case
                        # never actually re-claims itself here).
                        #
                        # Code-review finding #2: a document stuck on a
                        # permanently-failed chunk (still `background_
                        # synthesis=1`, no completion listener ever fires
                        # for it) is NOT done, though, and stays the
                        # top-ranked candidate -- `_claim_next_document`
                        # would just hand it straight back to this same
                        # instance next iteration with nothing new to
                        # dispatch. This used to `continue` immediately
                        # with no wait at all here (unlike literally every
                        # other "nothing to do" branch in this function,
                        # all of which back off via `wake`/`IDLE_POLL_S`
                        # first) -- an unthrottled tight loop re-claiming
                        # and re-releasing the same stuck doc on every
                        # single event-loop tick, hammering the DB. Back
                        # off the same way those other branches do instead:
                        # a real completion is still picked up within one
                        # `IDLE_POLL_S`/wake (same latency the other
                        # branches already accept), while a stuck doc no
                        # longer spins.
                        self._release_claim(assigned_doc_id, instance_id)
                        assigned_doc_id = None
                        wake.clear()
                        try:
                            await asyncio.wait_for(wake.wait(), timeout=IDLE_POLL_S)
                        except asyncio.TimeoutError:
                            pass
                        continue
                    if is_reserved and await self._maybe_rearm_transient_failures(engine_id):
                        # Something just came back to `pending` — loop
                        # straight back to the dispatch block above instead
                        # of waiting out the rest of `IDLE_POLL_S`. Only the
                        # reserved instance ever runs this sweep (see that
                        # method's callers) -- it operates on `chunk_audio`
                        # rows keyed by the bare ENGINE id, not per
                        # instance, so having every background instance
                        # also poll it would just race the same rows for
                        # no benefit.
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
            if assigned_doc_id is not None:
                self._release_claim(assigned_doc_id, instance_id)
            raise
        except Exception:
            # Code-review finding #3: before this fix, ONLY `CancelledError`
            # released a held claim on the way out -- any other exception
            # (a locked DB, a corrupt `chunks.json` mid-read, anything
            # `_next_job`/`_claim_next_document`/`_run_job`'s own dispatch
            # bookkeeping didn't already catch) propagated straight out of
            # this loop, killing the task and leaving `self._claimed_
            # docs[doc_id]` pointing at a now-dead instance FOREVER -- that
            # document becomes permanently unclaimable (nothing else will
            # ever offer it to a live instance) until a full process
            # restart, which directly contradicts this rewrite's own
            # stated degradation goal ("a shrinking pool must never stall
            # the queue, only slow it down"). Release the claim (if held)
            # here too, so `_claim_next_document` can hand the document to
            # a still-working instance the very next time anything asks --
            # then re-raise so the crash is still visible exactly like it
            # always was (this task simply ends with an exception; nothing
            # currently awaits `_tasks`/`_background_tasks` outside `stop()`,
            # which already tolerates a dead/exception-raising task via
            # `return_exceptions=True`). Deliberately does NOT cancel
            # `inflight` here (unlike the `CancelledError` branch above) --
            # those jobs are independent tasks already past dispatch; letting
            # them run to their own completion is strictly better than
            # discarding in-progress synthesis work just because THIS loop
            # iteration's bookkeeping crashed.
            logger.exception(
                "instance %r dispatch loop crashed; releasing its claim (if any) so the queue isn't stalled",
                instance_id,
            )
            if assigned_doc_id is not None:
                self._release_claim(assigned_doc_id, instance_id)
            raise

    # -- queue building --------------------------------------------------

    def _load_doc_data(self, doc_id: str) -> tuple[list[dict[str, Any]], dict[str, str]]:
        cached = self._doc_cache.get(doc_id)
        if cached is not None:
            return cached
        text_path = get_docs_dir() / doc_id / "text.json"
        try:
            chunks = chunk_store.load_chunks_sync(doc_id)
        except FileNotFoundError:
            return [], {}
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
    # `_instance_loop` calls this after every finished job.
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
    # Every doc's backlog/skipped pass is dead in `gpu_mode="balanced"`, and
    # tier 1 only runs there for a docs[0] that's actually playing, up to
    # `_balanced_fill_limit` (a non-priority chunk on a queued-but-not-
    # playing doc is skipped entirely, and docs[0]'s own backlog/skipped
    # chunks are speculative work "balanced" doesn't do -- only explicit
    # priority and a buffered forward-fill for the actively-played doc
    # happen in that mode).
    #
    # M12 Phase 2: `_backlog_candidates`/`_skipped_candidates` are also the
    # exact building blocks `_next_job_for_claimed_doc` uses for a
    # BACKGROUND instance's single claimed document (with `pos_index0`
    # always `None` there -- a claimed doc is never `docs[0]`'s position-
    # forward-fill target, see the module docstring's "M12 Phase 2"
    # section) -- one doc's own drain rule is identical whether it's
    # reached via this whole-queue chain or a background instance's
    # narrower one.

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
        self, docs: list[aiosqlite.Row], limit: int | None, pos_index0: int | None
    ):
        """rank_doc 0 only -- forward-fill from the doc's reading position,
        ascending index, stopping before chunk index `limit` if given (the
        `gpu_mode="balanced"` buffer, see `_balanced_fill_limit`)."""
        if not docs or pos_index0 is None:
            return
        doc = docs[0]
        chunks, block_kind = self._load_doc_data(doc["id"])
        if not chunks:
            return
        pri_list = self._priority.get(doc["id"], [])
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
        doc's. Dead in `gpu_mode="balanced"` (caller doesn't invoke this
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
        comment above `_priority_candidates`. Dead in `gpu_mode="balanced"`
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

    async def _next_job(
        self,
        instance_id: str,
        reserved: set[tuple],
        *,
        assigned_doc_id: str | None = None,
        priority_position_only: bool = False,
    ) -> dict[str, Any] | None:
        """`instance_id` is `EngineInstance.instance_id` -- a bare engine id
        for replica 0 (every pre-M12-Phase-2 caller/test), `f"{engine_id}
        #N"` for any other replica (M12 Phase 2's background instances,
        and the reserved instance's own claimed-doc dispatch below). The
        logical engine id (what every DB row/`audio_store` call actually
        keys on -- replicas of the same engine produce interchangeable
        output) is always recoverable by splitting on `#`.

        Two mutually exclusive shapes, selected by `assigned_doc_id`:

        - `assigned_doc_id` given (a background instance, or the reserved
          instance's own claimed fallback -- see `_instance_loop`): drains
          ONLY that one document's own priority (if any -- code-review
          finding #1, see `_next_job_for_claimed_doc`'s docstring for why
          this can't be skipped) + backlog + skipped chunks
          (`_next_job_for_claimed_doc`). No POSITION forward-fill --
          that's reserved-instance-only (module docstring), since it needs
          the doc's live reading position.
        - `assigned_doc_id=None` (every pre-M12-Phase-2 call site, and the
          reserved instance's own primary dispatch): the original
          whole-eligible-queue algorithm, byte-for-byte, with exactly one
          M12 Phase 2 addition -- a queued document currently claimed by a
          DIFFERENT instance is excluded before ranking (see the
          `_claimed_docs` filter below). That filter is always a no-op
          when nothing has ever been claimed (a pool of 1, or every
          background instance currently idle/unclaimed), which is what
          makes this path degrade to EXACTLY today's single-stream
          behavior -- the spec's headline degradation requirement.
          `priority_position_only=True` (the reserved instance, once
          `pool_size > 1` -- see `_instance_loop`) stops after tiers 0/1,
          never falling through to the per-document backlog/skipped
          chain -- that fallback goes through `_claim_next_document`/
          `assigned_doc_id` instead, so it can never dispatch a chunk some
          background instance is already draining."""
        engine_id = instance_id.split("#", 1)[0]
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

        if assigned_doc_id is not None:
            # `gpu_mode="balanced"` never does claimed/background work at
            # all (module docstring's `gpu_mode` paragraph -- that mode's
            # whole point is a modest footprint, the opposite of draining
            # extra queued books) -- checked here too, not just by
            # `_instance_loop`'s callers, so this path can never be reached
            # under "balanced" no matter what calls it.
            if gpu_mode == "balanced":
                return None
            return await self._next_job_for_claimed_doc(engine_id, assigned_doc_id, reserved)

        docs = await self._docs_for_engine(engine_id)
        if not docs:
            return None

        # M12 Phase 2: a queued document currently claimed by a DIFFERENT
        # instance (`_claim_next_document`/`_claimed_docs`) is off limits
        # to this whole-queue path -- draining it is that instance's job
        # alone, and duplicating the work here would double-dispatch the
        # same chunk under two instances' own `reserved` sets, which have
        # no visibility into each other. A claimed doc is, by construction,
        # never `is_playing` (see `_claim_next_document`/`_instance_loop`'s
        # hand-back), so this can never accidentally exclude the doc a user
        # is actually listening to.
        docs = [d for d in docs if self.is_playing(d["id"]) or self._claimed_docs.get(d["id"]) is None]
        if not docs:
            return None

        docs = sorted(docs, key=self._doc_rank_key)

        # Only rank_doc 0 (the actively-touched doc) ever needs its reading
        # position -- computed once here, a single linear scan of one doc's
        # chunks, instead of the old code's redundant per-doc computation
        # for every doc on every call.
        pos_index0: int | None = None
        chunks0, _block_kind0 = self._load_doc_data(docs[0]["id"])
        if chunks0:
            pos_index0 = self._position_index(docs[0]["position_sentence_id"], chunks0)

        # gpu_mode="balanced": forward-fill only a buffer ahead of the
        # playhead, with a refill threshold (`_balanced_fill_limit`), and
        # only for a docs[0] that's actually being listened to -- a
        # merely-queued book waits for "full".
        fill_limit: int | None = None
        position_allowed = True
        if gpu_mode == "balanced":
            if pos_index0 is None or not self.is_playing(docs[0]["id"]):
                position_allowed = False
            else:
                fill_limit = await self._balanced_fill_limit(engine_id, docs[0], pos_index0)
                position_allowed = fill_limit is not None

        def candidates():
            yield from self._priority_candidates(docs)
            # `_position_candidates` operates on `docs[0]` UNCONDITIONALLY
            # -- "whichever doc ranks first" (playing, or merely top-of-
            # queue if nothing's playing), not "whichever doc is actually
            # being listened to" -- see `_doc_rank_key`. That's exactly
            # right for the ordinary (`priority_position_only=False`)
            # path, where one dispatch stream handles everything anyway.
            # But when `priority_position_only=True` (the reserved
            # instance's fast pre-check once `pool_size > 1`), docs[0]
            # could be a merely-queued, NOT-currently-playing document --
            # exactly the kind `_claim_next_document` would ALSO hand to a
            # free background instance, since claim eligibility uses the
            # very same "queued, not playing" test. Serving its tier-1
            # forward-fill here unconditionally would let this instance
            # dispatch chunks from a document another instance is
            # independently claiming and draining, unsupervised by
            # `_claimed_docs` -- a real double-dispatch risk. Gating tier 1
            # on `is_playing` ONLY in this mode closes that: a genuinely
            # playing doc is never claimable by anyone else (see
            # `_claim_next_document`'s own `is_playing` exclusion), so
            # there's nothing to race, while a merely-queued docs[0] falls
            # through to the claim-based path below instead, same as every
            # other queued document.
            if position_allowed and (not priority_position_only or (docs and self.is_playing(docs[0]["id"]))):
                yield from self._position_candidates(docs, fill_limit, pos_index0)
            if priority_position_only:
                # The reserved instance's own background fallback (once
                # `pool_size > 1`) goes through `_claim_next_document`/
                # `assigned_doc_id` instead -- see this method's docstring.
                return
            if gpu_mode != "balanced":
                # Per-document drain (spec A3.2): doc 0's own backlog+
                # skipped, fully, before doc 1's even starts -- see the
                # comment above `_priority_candidates` for why this
                # deliberately replaced the old global backlog-then-
                # skipped tier order.
                for rank_doc, doc in enumerate(docs):
                    yield from self._backlog_candidates(doc, pos_index0 if rank_doc == 0 else None)
                    yield from self._skipped_candidates(doc)

        return await self._first_eligible(engine_id, reserved, candidates())

    async def _next_job_for_claimed_doc(
        self, engine_id: str, doc_id: str, reserved: set[tuple]
    ) -> dict[str, Any] | None:
        """Background-instance dispatch (M12 Phase 2): drains ONLY the
        document this instance has claimed (`_claim_next_document`/
        `_claimed_docs`) -- its own priority-tagged chunks (if any --
        see below), then its own backlog, then its own skippable-and-
        currently-skipped chunks (same per-document drain rule as the
        whole-queue path's per-doc loop, `_backlog_candidates`/
        `_skipped_candidates`), completely independent of every other
        instance's dispatch. No POSITION forward-fill -- that's reserved-
        instance-only (module docstring), since it needs the doc's live
        reading position and only makes sense for a doc actually being
        read; a background instance never needs to know anything about
        playback.

        Code-review finding #1 (livelock): this DOES need to serve the
        claimed doc's own `_priority` list, even though ordinarily
        priority is reserved-instance-only. `_priority` is populated by
        `priority()`/`resume()` and only ever CLEARED by `invalidate_doc`
        -- never by the "is this doc currently playing" mark expiring
        (`PLAYING_TTL_S`). So a doc can carry a stale, non-empty
        `_priority` list from an earlier seek/play long after its playing
        mark has lapsed and it's become claimable again as an ordinary
        queued (`background_synthesis=1`) document. `_backlog_candidates`/
        `_skipped_candidates` both explicitly SKIP any chunk id present in
        `_priority` ("tier 0, handled elsewhere") -- and the whole-queue
        path's tier 0 (`_priority_candidates`, in `_next_job`'s
        `candidates()`) never runs for a claimed, non-playing document at
        all (`_next_job` excludes any doc claimed by another instance from
        its whole-queue `docs` list before priority/position/backlog ever
        see it). Without this, those priority-tagged chunk ids become
        invisible to EVERY dispatch path simultaneously: never offered
        here (excluded as "tier 0"), never offered by the whole-queue path
        (doc excluded as claimed) -- the claim never releases (this method
        never reports "nothing to do" while chunks it will never yield
        still sit non-ready) and the document can never reach completion.
        Serving it here -- by the very instance that already owns this
        document's claim -- closes the gap: whichever instance drains a
        claimed doc drains ALL of its non-ready chunks, priority-tagged or
        not, exactly like the reserved instance would for an unclaimed
        one. See `test_claimed_doc_with_stale_priority_list_still_
        completes` below.

        Fetches `doc_id`'s row fresh (one indexed lookup) rather than
        reusing `_docs_for_engine`'s full per-engine scan, since this path
        only ever cares about the ONE document it was told to drain.
        Returns `None` -- telling `_instance_loop` to release the claim --
        if the document is gone, no longer queued (`background_synthesis`
        flipped off, or dequeued via A3.4 out from under the claim), or has
        nothing left in its own priority+backlog+skipped (including the
        case where every remaining chunk is permanently `failed`:
        `_first_eligible` already filters those out via `_failed_chunk_
        ids`, so a document stuck on a dead chunk reads as "nothing to do"
        here too, and the claim is released rather than held forever
        babysitting it)."""
        cur = await self.db.execute(
            "SELECT * FROM documents WHERE id = ? AND engine_id = ? AND voice_id IS NOT NULL AND deleted_at IS NULL",
            (doc_id, engine_id),
        )
        doc = await cur.fetchone()
        if doc is None or not doc["background_synthesis"]:
            return None

        def candidates():
            # Finding #1: this doc's own (possibly stale) priority list
            # first, reusing `_priority_candidates` exactly as the
            # whole-queue path's tier 0 does -- it only ever looks at
            # `self._priority.get(doc["id"])`, so handing it a one-doc
            # list is equivalent to filtering the whole-queue version down
            # to just this document. A no-op generator (yields nothing)
            # for the common case of a claimed doc with no priority list
            # at all.
            yield from self._priority_candidates([doc])
            yield from self._backlog_candidates(doc, None)
            yield from self._skipped_candidates(doc)

        return await self._first_eligible(engine_id, reserved, candidates())

    async def _balanced_fill_limit(
        self, engine_id: str, doc: aiosqlite.Row, pos_index0: int
    ) -> int | None:
        """`gpu_mode="balanced"`'s refill threshold for the playing `doc`:
        the chunk index tier 1 may forward-fill up to (exclusive), or
        `None` for "the buffer is healthy, synthesize nothing ahead right
        now".

        Measures the buffer as the estimated speech length
        (`ESTIMATED_CHARS_PER_S`) of the contiguous run of ready chunks
        starting at the reading position, divided by the doc's playback
        speed so both thresholds are wall-clock listening time -- skipped
        chunks don't count
        (they're never played) and neither do permanently-failed ones
        (they never will be ready, so they mustn't hold the buffer at zero
        forever). At or above `BALANCED_BUFFER_S` the doc stops refilling;
        below `BALANCED_REFILL_BELOW_S` it starts; in between it keeps
        doing whichever it was doing (`_balanced_refilling`). While
        refilling, the limit is wherever `BALANCED_BUFFER_S` of speech
        from the reading position ends, so one burst tops the buffer up
        and then the GPU goes idle. A seek lands on an empty buffer and so
        starts refilling straight away; explicit priority (tier 0) is
        never gated by any of this."""
        doc_id = doc["id"]
        chunks, block_kind = self._load_doc_data(doc_id)
        voice_id, speed = doc["voice_id"], audio_store.BASE_SPEED
        failed_ids = await self._failed_chunk_ids(doc_id, engine_id, voice_id, speed)
        start = bisect_left(chunks, pos_index0, key=lambda c: c["index"])
        playback_speed = doc["speed"] if doc["speed"] and doc["speed"] > 0 else 1.0

        buffered_s = 0.0
        planned_s = 0.0
        limit: int | None = None
        counting = True
        for chunk in chunks[start:]:
            if self._is_skipped(chunk, block_kind, doc):
                continue
            est_s = len(chunk.get("normalized_text") or chunk["text"]) / ESTIMATED_CHARS_PER_S / playback_speed
            if counting and chunk["id"] not in failed_ids:
                key = (doc_id, chunk["id"], engine_id, voice_id, speed)
                if not self._cached_ready(key):
                    if audio_store.status(chunk, doc_id, engine_id, voice_id, speed) == "ready":
                        self._ready_cache.add(key)
                    else:
                        counting = False
                if counting:
                    buffered_s += est_s
            planned_s += est_s
            if limit is None and planned_s >= BALANCED_BUFFER_S:
                limit = chunk["index"] + 1
            if limit is not None and (not counting or buffered_s >= BALANCED_BUFFER_S):
                break

        if buffered_s >= BALANCED_BUFFER_S or (counting and limit is None):
            # Topped up -- or ready all the way to the end of the document.
            self._balanced_refilling.discard(doc_id)
        elif buffered_s < BALANCED_REFILL_BELOW_S:
            self._balanced_refilling.add(doc_id)
        if doc_id not in self._balanced_refilling:
            return None
        return limit if limit is not None else chunks[-1]["index"] + 1

    async def _first_eligible(
        self, engine_id: str, reserved: set[tuple], candidates: Any
    ) -> dict[str, Any] | None:
        """Shared tail of `_next_job`'s two paths (the whole-eligible-queue
        chain, and a single claimed document's backlog+skipped chain) --
        walks `candidates` (already yielded in ascending-priority order,
        see the comment block above `_priority_candidates`) and returns
        the first one that isn't already reserved (`reserved` is always
        the CALLING instance's own in-flight set -- see `_instance_loop` --
        which is all that's needed: two instances never draw candidates
        for the same document at the same time, see `_claimed_docs`),
        permanently failed, or already confirmed ready."""
        # `_failed_chunk_ids` is a DB query -- loaded at most once per doc
        # per call, and only for a doc a candidate actually comes from.
        failed_ids_cache: dict[str, set[str]] = {}

        for doc, chunk in candidates:
            doc_id = doc["id"]
            # Always the base speed, never the document's configured one: the
            # player speeds audio up itself (`element.playbackRate`, M10.3)
            # and only ever fetches 1.0, so a non-1.0 variant would be an
            # ffmpeg re-encode per chunk that nothing plays.
            voice_id, speed = doc["voice_id"], audio_store.BASE_SPEED
            key = (doc_id, chunk["id"], engine_id, voice_id, speed)
            if key in reserved:
                continue
            if doc_id not in failed_ids_cache:
                failed_ids_cache[doc_id] = await self._failed_chunk_ids(doc_id, engine_id, voice_id, speed)
            if chunk["id"] in failed_ids_cache[doc_id]:
                continue
            if chunk["id"] in self._priority.get(doc_id, ()):
                if self._cached_ready(key):  # explicit requests are re-verified on disk
                    continue
            elif key in self._ready_cache:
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

    async def _run_job(self, instance_id: str, job: dict[str, Any], reserved: set[tuple]) -> None:
        """`instance_id` names the REPLICA this job dispatches to
        (`EngineInstance.instance_id` -- a bare engine id for every
        pre-M12-Phase-2 caller/test, which is exactly replica 0); `engine_
        id` (derived below) is the LOGICAL engine every DB row/`audio_
        store` call keys on -- replicas of the same engine are
        interchangeable as far as the resulting audio is concerned, so the
        DB never needs to know which one actually did the work."""
        engine_id = instance_id.split("#", 1)[0]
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
            await self.engines.acquire_instance(instance_id)

            synth = await self.engines.synthesize_instance(instance_id, chunk["normalized_text"], voice_id, speed)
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
                await self._record_transient_failure(doc_id, chunk_id, instance_id, voice_id, speed, exc)
        except Exception as exc:  # noqa: BLE001
            logger.exception("synthesis failed for %s/%s", doc_id, chunk_id)
            await self._record_transient_failure(doc_id, chunk_id, instance_id, voice_id, speed, exc)
        finally:
            reserved.discard(job["key"])
            self._wake_instance(instance_id)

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
        this chunk been generated, independent of playback speed"), and
        `_first_eligible` only ever schedules jobs at that base speed.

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
        # Fast path: one indexed COUNT. `chunk_audio`'s PK makes rows unique
        # per chunk id, but rows for chunk ids that no longer exist in
        # `chunks.json` (re-extraction keeps them) are counted too, so a
        # count BELOW the chunk total proves "not done", while a count at or
        # above it must be confirmed against the actual chunk ids.
        cur = await self.db.execute(
            "SELECT COUNT(*) FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? "
            "AND status IN ('ready','degraded')",
            (doc_id, engine_id, voice_id, audio_store.BASE_SPEED),
        )
        (done,) = await cur.fetchone()
        if done < len(chunks):
            return False
        cur = await self.db.execute(
            "SELECT chunk_id FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? "
            "AND status IN ('ready','degraded')",
            (doc_id, engine_id, voice_id, audio_store.BASE_SPEED),
        )
        done_ids = {row["chunk_id"] for row in await cur.fetchall()}
        return all(c["id"] in done_ids for c in chunks)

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

    def _note_engine_unreachable(self, instance_id: str) -> None:
        """Advances `instance_id`'s dispatch backoff (capped exponential —
        `ENGINE_BACKOFF_BASE_S` doubling up to `ENGINE_BACKOFF_CAP_S`) so
        `_instance_loop` stops hammering a down/erroring/VRAM-evicted
        replica with a fresh `/load` + `/synthesize` attempt every
        dispatch tick. M12 Phase 2: keyed by INSTANCE id, not bare engine
        id -- one replica backing off must never block a sibling replica
        of the same engine (`_instance_loop`'s whole reason for existing
        per instance). Cleared immediately by `reset_failed_for_engine`
        once `EngineManager` reports the ENGINE reachable again (see that
        method's docstring for why it clears every instance in the pool,
        not just this one)."""
        prev_delay = self._engine_backoff_delay.get(instance_id)
        delay = min(prev_delay * 2, ENGINE_BACKOFF_CAP_S) if prev_delay else ENGINE_BACKOFF_BASE_S
        self._engine_backoff_delay[instance_id] = delay
        self._engine_backoff_until[instance_id] = time.monotonic() + delay
        logger.warning(
            "instance %r unreachable/erroring; backing off its synthesis queue for %.1fs", instance_id, delay
        )

    async def _record_transient_failure(
        self, doc_id: str, chunk_id: str, instance_id: str, voice_id: str, speed: float, exc: Exception
    ) -> None:
        """Shared attempts-counter path for failures that *might* succeed
        on a later try (repeated 5xx, connection errors, guard/derive
        issues). `instance_id` is the replica the failing job ran on
        (`_note_engine_unreachable` backs off just that one); `engine_id`
        (derived below) is the logical engine every DB row keys on.

        Engine-side failures (`_is_engine_side_exc` — unreachable, or a
        reachable engine erroring) back that INSTANCE's queue off (see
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
        engine_id = instance_id.split("#", 1)[0]
        engine_side = _is_engine_side_exc(exc)
        if engine_side:
            self._note_engine_unreachable(instance_id)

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
