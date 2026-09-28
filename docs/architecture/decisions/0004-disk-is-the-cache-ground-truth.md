# 4. The on-disk sidecar is the cache's ground truth, not the database

Date: 2026-09-12

## Status

Accepted

## Context

Audio readiness is recorded in two places: `chunk_audio` rows in SQLite,
and the actual `.opus` + `.json` files. A process killed mid-synthesis
leaves the row saying `synthesizing` forever while the file is absent or
partial. Whichever of the two the scheduler trusts defines how the system
behaves after a crash.

## Decision

`audio_store.status()` — the scheduler's readiness check — reads the
**file's sidecar** and compares its stored `text_hash` against the chunk's
current hash. It returns only `ready` or `pending`, and does not consult
`chunk_audio` at all. The table is kept for the states the filesystem
cannot express: `synthesizing`, `failed`, `degraded`, and the per-chunk
attempt counter the UI and retry policy need.

## Consequences

- A crash mid-synthesis self-heals: the file is missing or its hash no
  longer matches, so the chunk is simply pending again.
- Re-extracting a document silently invalidates exactly the chunks whose
  text changed — no cache-invalidation pass, no version column.
- Two sources of truth coexist on purpose, with a clear rule about which
  answers which question; that rule has to stay stated, because the
  tempting "just read the table, it's faster" change is a regression.

## Source

`apps/api/app/services/audio_store.py`, `apps/api/app/schema.sql`
