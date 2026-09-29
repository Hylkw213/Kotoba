# 24. The server makes 1.0x audio only; speed belongs to the player

Date: 2026-09-28

## Status

Accepted

Supersedes ADR 8's derivation of non-1.0 speeds, the last part of it still
in force.

## Context

ADR 8 had engines synthesize at 1.0x and derived every other speed from that
file with `ffmpeg -af atempo`. ADR 9 then moved live playback speed into the
browser (`element.playbackRate`), and the client has requested 1.0x audio for
every chunk ever since (`PLAYBACK_AUDIO_SPEED` in `apps/web/src/api/client.ts`).
Exports were already fixed at 1.0x.

The scheduler was never updated to match. It still keyed each job on the
document's configured `speed`, so a book set to 1.5x got its 1.0x base
synthesized **and** an atempo re-encode of every chunk into a `1.5/`
directory. Nothing read those files. The cost was one ffmpeg decode and
encode per chunk plus double the disk space for any book not at 1.0x.

The same stale key sat in `GET /docs/{id}/chunks`: its `readiness` map was
computed at the document's speed, so a 1.5x book reported chunks as not
ready even when the 1.0x audio the player actually fetches was on disk.

## Decision

Audio is produced at `audio_store.BASE_SPEED` (1.0) and nowhere else. The
document's `speed` column is a playback preference for the client, and the
server does not use it to decide which audio to produce or report.

- `Scheduler._first_eligible` keys every job on `BASE_SPEED`, not
  `doc["speed"]`.
- `GET /docs/{id}/chunks` reports readiness at `BASE_SPEED`.
- The derivation path is deleted: `audio_store.derive_speed_variant`,
  `apply_atempo_opus` and `_atempo_factors`, and
  `Scheduler._ensure_base_speed`.

## Consequences

- A 1.5x book costs the same to generate and store as a 1.0x book, and the
  scheduler's job path has one branch instead of two.
- The engine's `supports_speed` field stays in the wire contract as
  informational metadata. Nothing schedules on it.
- `audio_store.status()` keeps its `derived_from` check. Non-1.0 directories
  written before this change can still exist on disk, and the check is what
  tells a genuine old derivation from even older native-speed Kokoro output.
- Those old directories are not cleaned up automatically. `just prune` keeps
  a speed directory while `chunk_audio` lists it as `ready` or `degraded`,
  so it will not reclaim that space as it stands.
- A client that requests audio at a speed other than 1.0 now gets
  `404 pending` indefinitely, since nothing will ever produce that file. The
  current web app never does this, and the mobile PWA that could have cached
  an older client was removed (ADR 23).

## Source

`apps/api/app/services/scheduler.py`, `apps/api/app/services/audio_store.py`,
`apps/api/app/routers/documents.py`, `apps/web/src/api/client.ts`
