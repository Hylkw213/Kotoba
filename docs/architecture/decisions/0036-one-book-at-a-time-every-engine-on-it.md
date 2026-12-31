# 36. One book at a time, every engine on it

Date: 2026-12-02

## Status

Accepted, amended 2026-12-13 (see the end). Supersedes ADR 11's "every other replica claims exactly one
queued document at a time" and the engine scaler's "one engine per queued
book".

## Context

Preparing a book ran one Kokoro engine per queued book. A single book was
always made by one engine, however much GPU was free.

Measured on the maintainer's RX 7900 (gfx1100, ROCm 6.4, torch 2.9.1),
~300-character chunks, the size the api sends:

- The CPU phase (G2P, `prepare`) is ~5 ms per chunk. The GPU phase
  (`synth_prepared`) is ~300 ms. One engine makes about **45x realtime**,
  so a 10-hour book takes ~13 minutes.
- The GPU is not saturated. Kokoro runs at batch 1, and MIOpen runs its
  LSTMs one timestep at a time (~11,000 tiny GEMM launches per few chunks)
  and its convolutions through im2col + GEMM.
- Making one engine faster didn't help. fp16/bf16 autocast was no faster.
  PyTorch's native LSTM instead of MIOpen's was slower, and so was turning
  MIOpen off. `MIOPEN_FIND_MODE=NORMAL` spent 287 s searching on first use
  and was then 5x slower.
- Parallel processes do help. Total speed with N engines synthesizing at
  once, measured over the same window: 1 -> 45x, 2 -> 68x, 4 -> 107x,
  6 -> 105x realtime. Each engine peaks at ~2 GB of VRAM and uses about a
  CPU core.

## Decision

The pool prepares one queued book at a time, and every engine works on it.

- `claim_next_document` gives every instance that asks the top-ranked
  queued book (not playing, not stuck on failed parts), whether or not
  other instances already work on it. `_claimed_docs` maps a doc id to
  the *set* of instances on it.
- Two instances never get the same chunk. `QueueSelector.first_eligible`
  skips any key that is in flight on *any* instance (`Scheduler._reserved`),
  not only the caller's. It checks again after its last `await`, and the
  caller adds the key to its own set with no `await` in between.
- The scaler's `want` is the engines-per-book limit while a book is
  queued, otherwise 1. The limit is `settings.parallel_prepare`, now
  "engines per book" (NULL = no limit; at most 24). There is no fixed
  default count: how many engines run is decided by the existing scaler,
  which adds them while there is free VRAM above the reserve (it no longer
  learns which size held before: removed in #342, it keeps no history). The Queue page shows how many
  engines are running.
- The playing book is unchanged. Replica 0 serves its priority and
  position work, and the other instances leave it alone.

## Consequences

- A single book is prepared ~2.4x faster on the measured GPU when the
  VRAM is there. When it isn't, the pool shrinks as before and the book
  just takes longer. Live on the same machine, 4 engines made ~460 parts a
  minute and 3 made ~435, with the GPU ~96% busy, so engines past ~4 add
  VRAM use rather than speed there. The VRAM reserve, not a fixed count,
  is what stops the pool growing (it settled at 4 with a 4 GB reserve).
- Books finish in queue order instead of several advancing slowly at
  once. Waiting books start later, but each one is ready sooner.
- Near the end of a book, instances with nothing left to dispatch release
  and re-claim it every `IDLE_POLL_S` until it completes. That is a few
  seconds of idle tail per book.
- The scaler grows one engine per `up_hold_s` (60 s) until the learned
  size is known, so the first book after a fresh install reaches four
  engines after ~3 minutes.
- The setting's number now means engines, not books. A stored value keeps
  working: it caps the pool just as before. Empty still means no limit.

## Source

`apps/api/app/services/scheduler/instance_loop.py` (`claim_next_document`),
`apps/api/app/services/scheduler/queue_selection.py` (`first_eligible`),
`apps/api/app/services/engine_scaler.py` (`_count_want`),
`apps/web/src/components/QueueTab.tsx` (engine count)

## Amendment (2026-12-13): across engine types, and a fixed count

- **One book at a time across all voice models.** With several models
  (ADR 38) every model's first process ran its own work loop, and each
  ranked only its own model's books. A Zonos book and a Kokoro book were
  then prepared at once. Now only the engine of the book being prepared
  (`QueueSelector.current_book`: first in queue order, not playing, not
  stuck, on a running engine) is offered queued books
  (`QueueSelector.docs_for_engine`). The others serve only the playing
  book. The scaler follows the same book.
- **"Engines per book" is Automatic or a fixed number.** Empty (the
  default) is the automatic pool above. A number is no longer a ceiling for
  it: it means exactly that many engines while a book waits. They're
  started at once, and the free-VRAM, learning, throughput-ceiling and
  game rules don't apply. The CPU per-engine limit doesn't either. It's
  still 1 with nothing queued, with downloads paused, and on the CPU
  (`EngineScaler._tick_fixed`). And one fewer, each time they
  put the card over its limit by speaking at once (ADR 56), for half an hour or
  until other apps leave room for what they held then: kept at that
  number, they stopped and started without end. A value stored before now means that many
  engines, where it used to mean "up to".

## Amendment (2026-12-31): the queued book being listened to goes first

"The playing book is unchanged" above meant that listening to a queued book
made it slower: replica 0 alone went on with it, from the reading position,
and every other engine left for the next book in the queue. What lay before
the position waited until nothing else was queued.

Now a queued book that is being listened to is the current book, wherever it
is in the queue (`QueueSelector.listened_book`). Every engine works on it,
from the reading position on and then what lies before it, and the other
books, also those of another voice model, wait until it is done. Replica 0
still tries what the listener asked for first. When the listener pauses, queue
order counts again. Unchanged: a stream/save book only gets its buffer (ADR
33), and "Pause all downloads" keeps the pool off the playing book too.

The same goes for a book moved to the top of the queue: an instance lets go of
its claim as soon as its book isn't the current one (`QueueSelector.may_claim`),
where it used to finish that book first.

## Amendment (2026-12-31): "Prepare now"

Someone hours ahead in what they listen to wants the next book made, not the
rest of this one. "Prepare now" (`POST /api/generation/now/{doc_id}`,
`QueueSelector.forced_book`) puts a book first, also before the one being
listened to. That one then gets the same buffer as a stream/save book (ADR 33):
replica 0 refills it to 15 minutes when it falls below 5, before anything else,
and the other engines stay on the book asked for. So the buffer doesn't run out
and needs no warning; with one engine that engine does both, the listener first.

On the CPU the book listened to is prepared alone: a second one would take the
processor from what is heard next. The button is off there while listening, and
a book asked for earlier waits for a pause. Putting another book at the top of
the queue takes "Prepare now" back. "Prepare next" doesn't: it puts a book right after the
one being prepared. "On the CPU" means a voice that stays there, not one that
only starts there before it moves to the graphics card (ADR 56). It isn't stored: after a restart the book is
still at the top of the queue.

Two things keep the engines from changing books for nothing: a queued book still
goes first for a minute after a pause, while nothing else is played
(`LISTENING_GRACE_S`), and a voice that hasn't answered for half a minute
(`ENGINE_DOWN_S`) is passed over, so the books of another voice go on.
