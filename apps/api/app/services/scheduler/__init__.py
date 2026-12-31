"""The synthesis scheduler.

One `asyncio.Task` per engine-pool instance pulls jobs from a *derived*
queue: the chunks lacking ready audio for their document's active
`(engine, voice, speed)`. The queue is recomputed from `documents` +
`chunk_audio` + the on-disk cache on every dispatch, never persisted as
its own list, so nothing is lost on restart.

Priority order
--------------
1. Explicit `POST .../synthesis/priority` requests, most recent first.
2. Forward fill from the reading position of the top-ranked document, for
   its own `(engine, voice, speed)`.
3. Export jobs (none exist yet).
4. Other eligible documents, ranked by `queue_selection.QueueSelector.
   doc_rank_key`: a document being *played* outranks the queue (ties break
   by touch recency); every other eligible document is a *queued* one
   (`documents.background_synthesis = 1`), ordered by
   `documents.queue_position` ascending.
5. Within one document, chunks that are skippable and currently skipped
   (caption/footnote/metadata/table whose `skip_*` setting is on) go last,
   so they need no resynthesis if the setting later changes.

A queued document drains completely, skipped chunks included, before the
next queued document's backlog starts.

Pool-aware dispatch
-------------------
An engine id can back onto several containers (`services/engines.py`,
"Replica pools"; Kokoro does). Each instance (`EngineInstance.instance_id`:
the bare engine id for replica 0, `f"{engine_id}#N"` for the rest) runs its
own dispatch loop (`instance_loop.InstanceDispatcher.run`) with its own
concurrency budget (`ENGINE_CONCURRENCY`, per instance), dispatch backoff,
in-flight set and wake event, so one instance being backed off or mid-
synthesis never blocks another.

The pool has two roles:

- The RESERVED instance is replica 0. It tries tier 1 and 2 (priority,
  position forward-fill) first on every dispatch slot and re-checks them
  before each new slot, so that work never waits behind already-queued
  background work (it does not preempt a chunk already in flight). In a
  pool of 1 its fallback is the whole-queue drain; in a larger pool it
  joins the queued book being prepared, like a background instance.
- Every other instance is a BACKGROUND instance: it claims the top-ranked
  queued document (`claim_next_document` / `_claimed_docs`) and drains only
  that document's chunks, never a second document at once. A queued book
  that is being listened to goes first, from the reading position on
  (`QueueSelector.listened_book`); the other books wait until it is done.

One book at a time, every engine on it (ADR 36): all instances claim the
SAME top-ranked book, so a single book is prepared by the whole pool (one
Kokoro process at batch 1 leaves most of a GPU idle). `_claimed_docs` (doc
id -> claiming instance ids) records who works on what; two instances
never dispatch the same chunk because `QueueSelector.first_eligible` skips
a key in flight on ANY instance (`_reserved`), checked after its last
await. A claim is released when its instance finds nothing left to
dispatch (the rest is in flight elsewhere, done, or permanently failed),
the document is deleted or dequeued, another queued book starts being
played (that one goes first), or its instance backs off. A shrinking pool slows the
queue down but never stalls it.

How far ahead a playing document is filled is its own `audio_mode` (ADR
33): "stream"/"save" keep `LOOKAHEAD_BUFFER_S` of audio ahead of the
playhead, refilling in one burst once it falls below
`LOOKAHEAD_REFILL_BELOW_S`; "full" forward-fills without limit, and every
queued document is drained. `EngineManager.vram_pressure` stops all
dispatch but the playing document's lookahead, when its engine can do that on
the CPU (ADR 56); "Pause all downloads" (`downloads_paused`) stops queue work but
not the playing document's lookahead. (A global `gpu_mode` used to gate
this too; ADR 35 removed it.)

Layout
------
- `queue_selection`: the derived queue (candidate generators, ranking,
  caches) with explicit dependencies, usable without a running scheduler.
- `instance_loop`: per-instance dispatch loops, claiming, backoff, wake.
- `job_runner`: running one job, failure classification, transient re-arm.
- `completion`: "queued document fully synthesized" check and listeners.
- `core`: the `Scheduler` facade that owns the state and the public API.

Tunables are module-level names here and are read through this module at
call time by the submodules, so monkeypatching `app.services.scheduler.X`
takes effect everywhere.
"""

from __future__ import annotations

DEFAULT_CONCURRENCY = 1
# An engine overlaps one request's CPU phases with another's GPU phase
# (separate locks in `engines/common/server.py`), so it wants one more
# in-flight request than it has phases, or the GPU waits on the CPU. Kokoro:
# G2P, GPU. Kitten: G2P, GPU, then the aligner listening on the CPU. Zonos
# and VoxCPM2: GPU, then the aligner (their GPU phase is long, so one
# request waiting behind it is enough). At 1 a Kitten book went GPU, CPU,
# GPU, CPU... with the GPU ~35% busy.
ENGINE_CONCURRENCY = {"kokoro": 3, "kitten": 3, "zonos": 2, "voxcpm": 2}
MAX_ATTEMPTS = 3
IDLE_POLL_S = 2.0

# A document is eligible for synthesis only while it is being played
# (`priority()`/`resume()` mark it, `pause()` unmarks it) or has
# `documents.background_synthesis = 1`. The playing mark expires after this
# long without a refresh (a playing client re-posts priority every chunk).
PLAYING_TTL_S = 15 * 60
# A queued book keeps going first this long after a pause, while nothing else
# is played: a short break doesn't send the engines to another book, whose
# voice model may have to be started for it.
LISTENING_GRACE_S = 60.0
# A voice that doesn't answer for this long is passed over for the other
# queued books. Shorter is a restart.
ENGINE_DOWN_S = 30.0
# The same for a voice model whose process is being started
# (`VoiceModels.need` waits about this long for it).
ENGINE_START_S = 150.0

# A "stream"/"save" book forward-fills this much audio ahead of the playhead,
# then stops until the buffer plays down below `LOOKAHEAD_REFILL_BELOW_S`,
# then refills all the way back in one burst. The gap lets the GPU go idle
# long enough for `IDLE_UNLOAD_S` (services/engines.py) to unload
# the engine. Measured in estimated seconds of *listening* (speech length
# divided by the document's playback speed), not chunks.
LOOKAHEAD_BUFFER_S = 15 * 60.0
LOOKAHEAD_REFILL_BELOW_S = 5 * 60.0
# Speech-rate estimate for a chunk not synthesized yet:
# `len(normalized_text) / this` seconds (Kokoro at 1.0x is ~14-16 chars/s).
ESTIMATED_CHARS_PER_S = 15.0
ESTIMATED_CJK_CHARS_PER_S = 6.0

# A failed/pending `chunk_audio.error` is tagged with this prefix when the
# failure was engine-side (unreachable, or a reachable engine erroring)
# rather than a permanent bad-input 4xx. `reset_failed_for_engine` and
# `routers/audio.py`'s 404-vs-410 branch key off it to decide whether a
# `failed` row may be resurrected. Untagged failures never auto-retry.
TRANSIENT_ERROR_PREFIX = "[transient] "

# Per-instance dispatch backoff (capped exponential) after an
# unreachable/erroring engine failure.
ENGINE_BACKOFF_BASE_S = 2.0
ENGINE_BACKOFF_CAP_S = 30.0

# How long every instance waits before trying again after a part's audio
# couldn't be saved (a full or read-only disk, #243). Not the engine's
# fault, so not its backoff: a fixed, short wait, so preparing goes on soon
# after space is freed.
STORAGE_RETRY_S = 10.0

# Per-chunk re-arm of `[transient]`-failed chunks (capped exponential) and
# the number of rounds before giving up for good. Covers `/health` staying
# fine while `/synthesize` keeps failing, which no health transition would
# ever heal. `REARM_BASE_DELAY_S` matches the `Retry-After` that
# `routers/audio.py` sends for an unscheduled chunk.
REARM_BASE_DELAY_S = 2.0
REARM_CAP_DELAY_S = 30.0
MAX_REARM_ROUNDS = 3

# `recent_chunk_rate` reports None with fewer than this many completions in
# the window, or when the newest is older than `RATE_STALE_S`.
MIN_RATE_SAMPLES = 2
RATE_STALE_S = 5 * 60.0
# The rate's window starts after the last pause: a gap between completions
# over `RATE_GAP_S` that is also `RATE_GAP_FACTOR` times the run's typical
# interval (so a slow CPU engine's long but steady intervals don't count).
RATE_GAP_S = 60.0
RATE_GAP_FACTOR = 5.0

# `active_doc_ids` keeps reporting a document active this long after its
# last chunk landed, bridging the gap between one chunk's reservation being
# released and the next being reserved so the generation panel doesn't
# flicker. Sized as a few multiples of `IDLE_POLL_S`.
ACTIVE_DOC_GRACE_S = 3 * IDLE_POLL_S

# Duration guard: a chunk whose audio is wildly too slow or too fast
# relative to its text is marked `degraded`. Bounded against
# `normalized_text` (what the engine receives), not the source `text`:
# number/abbreviation expansion can make it 2-3x longer.
GUARD_MAX_S_PER_CHAR = 1 / 6
GUARD_MIN_S_PER_CHAR = 1 / 60
# Never too slow up to here, however short the text (engines/common/guard.py).
GUARD_SHORT_S = 2.0

# The submodules read the tunables above through this package, so they must
# be imported after the names are defined.
from app.services.scheduler.core import Scheduler  # noqa: E402
from app.services.scheduler.job_runner import (  # noqa: E402
    _duration_guard_degraded as _duration_guard_degraded,
    reclassify_stale_degraded_chunks,
    reconcile_stale_synthesizing,
)
from app.services.scheduler.queue_selection import _ReadyCache as _ReadyCache  # noqa: E402

__all__ = [
    "Scheduler",
    "reclassify_stale_degraded_chunks",
    "reconcile_stale_synthesizing",
    "TRANSIENT_ERROR_PREFIX",
    "MAX_ATTEMPTS",
    "MAX_REARM_ROUNDS",
    "GUARD_MAX_S_PER_CHAR",
    "GUARD_MIN_S_PER_CHAR",
    "GUARD_SHORT_S",
]
