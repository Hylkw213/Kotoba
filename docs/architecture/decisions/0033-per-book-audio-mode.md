# 33. Per-book audio mode: stream, save, full

Date: 2026-11-21

## Status

Accepted.

## Context

Until now how much audio the app made for a book depended on two global
knobs (`gpu_mode` and the audio-retention settings) plus the generation queue
(ADR 18). A user who just wants to read a book should not have to touch
Settings: some books they only want to listen to once (nothing should be
kept), some they want to keep, and a few they want fully generated in the
background. `documents.ephemeral` ("listen only") is a different thing: it
discards the whole *document*, not its audio.

## Decision

A per-document column `documents.audio_mode` (`'stream' | 'save' | 'full'`,
default `'save'`, CHECK-constrained, schema version 20), cycled by an icon in
the reader's top bar (stream, then save, then full, then stream).

- **stream**: the scheduler synthesizes only `BALANCED_BUFFER_S` (15 min) of
  audio ahead of the playhead, refilling below `BALANCED_REFILL_BELOW_S`.
  The audio is not kept: it is deleted (all engines, voices and speeds, via
  `audio_retention.delete_doc_audio`) when another book becomes the playing
  one, at api startup, and in the hourly cleanup pass. Never while the book
  is playing or being exported.
- **save**: the same 15-minute lookahead; the audio is kept under the normal
  retention rules. (Since 2026-12-20: until the user deletes it.)
- **full**: the book is in the generation queue; speed is governed by the
  global `gpu_mode` exactly as for any queued book. (ADR 35 removed
  `gpu_mode`; a queued book is now limited only by the engine pool and the
  VRAM governor.)

The lookahead cap for stream/save is **per book, on top of the global mode**:
`QueueSelector` applies the balanced fill limit to a capped playing book and
leaves it out of the backlog/skipped passes even when `gpu_mode` is "full".
A global "paused" still pauses everything. Stream/save books are never in
the queue.

`full` and the queue are kept in step by `services/generation.py`, the one
owner of `background_synthesis`/`queue_position`: `enqueue` sets `full`, a
user dequeue (Generation panel, library menu, `PATCH .../settings`) sets
`save`. A book that finishes generating leaves the queue but stays `full`.
The migration is additive: the column is added and documents currently in the
queue become `full`, everything else `save`. `POST /api/docs/{id}/audio-mode
{mode}` changes the mode (422 for anything else) and wakes the scheduler.

## Consequences

- One obvious control per book instead of three settings pages.
- Under global "full", only `full` books drain unbounded; a book left on
  `save` no longer generates beyond 15 minutes ahead even with spare GPU.
- "Another book became the playing one" is the only live signal for leaving
  a stream book (there is no close event); a stream book left idle is purged
  by the next playback elsewhere, the hourly pass, or the next start.

## Amendment (2026-12-06): changing a downloaded book's voice

Audio is stored per `(engine, voice)`, so a downloaded book whose voice
changes is no longer downloaded. `PATCH /api/docs/{id}/settings` with a new
engine/voice on a `full` book now re-downloads it (`generation.revoice`):
`prepared_at` is cleared and the book goes back in the queue (keeping its
place if it was still there). The previous voice's audio stays until the
new voice is complete; `handle_doc_complete` then deletes every other
voice of that book (`audio_retention.prune_other_voices`). Switching back
to a voice that is still complete finishes at once
(`Scheduler.complete_if_finished`). A running export defers the deletion;
the hourly pass (`prune_finished_downloads`) retries it, and also cleans up
books whose voice was changed before this existed. A downloaded book
therefore holds one voice, or two while switching. The desktop voice panel
asks before switching a downloaded book.
