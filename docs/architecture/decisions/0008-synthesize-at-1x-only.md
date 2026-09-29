# 8. Engines synthesize at 1.0x only; every other speed is derived

Date: 2026-09-12

## Status

Superseded by ADR 24 (2026-09-28): nothing derives non-1.0 speeds any more.
The first half still holds (engines are only ever asked for 1.0x); the
atempo derivation described below was deleted once ADR 9 had made the
player the only place speed is applied.

## Context

Playback speed is a per-document setting the user changes freely. Caching
audio per `(engine, voice, speed)` means a speed change could invalidate an
entire book's cache, and some engines can synthesize natively at a rate
while others cannot.

## Decision

Engines are only ever asked for 1.0x. Other speeds are derived from that
base file with `ffmpeg -af atempo`, written into the speed's own cache
directory and tagged `derived_from` in the sidecar so a genuine derivation
is distinguishable from stale audio left by an older scheme (Kokoro used to
synthesize up to 1.5x natively).

## Consequences

- The expensive artifact — GPU output — is generated once per
  `(engine, voice)` and reused at every speed.
- Exports take the same rule further and are always assembled at 1.0x:
  cheaper, lossless, and every audiobook player has its own speed control.
  `POST .../exports` still accepts a `speed` field, which the router
  ignores, purely for older web clients.
- This decision was later superseded for *live playback* by ADR 9, which
  moved speed to the client entirely, and the derivation path itself was
  removed by ADR 24 once nothing needed a file at any other rate.

## Source

`apps/api/app/services/audio_store.py`, `apps/api/app/services/export.py`
