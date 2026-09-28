# 3. The synthesis queue is derived every tick, never persisted

Date: 2026-09-12

## Status

Accepted

## Context

Something has to decide which chunk to synthesize next, across several
documents, a reading position that moves, explicit priority requests, and
whole books queued for background generation. A persisted work queue would
need to survive restarts, stay consistent with the audio cache, and be
repaired whenever a document's engine/voice/speed changed underneath it.

## Decision

The scheduler holds no queue. On every tick it **recomputes** the set of
chunks lacking ready audio for their document's current
`(engine, voice, speed)`, from `documents` + `chunk_audio` + the on-disk
cache, and picks the highest-priority one.

## Consequences

- Restarts, crashes and mid-flight settings changes need no recovery logic:
  the next tick simply computes the right answer.
- Changing a document's voice or speed instantly retargets all pending work
  with no invalidation pass.
- There is no queue to inspect, and no way for the queue to drift from
  reality — the two classic failure modes are gone by construction.
- The cost is recomputation per tick, bounded by the number of open/queued
  documents; re-evaluating after every completed chunk is also what lets a
  seek retarget within a single chunk's synthesis time.

## Source

`apps/api/app/services/scheduler.py`
