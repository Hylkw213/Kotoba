# 10. GPU arbitration is three independent mechanisms, stacked

Date: 2026-09-16

## Status

Accepted. The `gpu_mode` layer (2.) is superseded by ADR 35: the mode is
gone, its idle unload now always runs.

## Context

One consumer GPU is shared by several TTS models, the desktop compositor,
and whatever else the user is running — most likely a game. ROCm offers no
QoS, no preemption and no VRAM partitioning to the app.

## Decision

Three separate mechanisms, each with its own scope:

1. **Coresidency** (`engines.yaml`): acquiring a non-coresident engine
   unloads every other non-coresident one. Kokoro is coresident — small
   enough to sit alongside a heavy engine.
2. **`gpu_mode`** (`full` / `balanced` / `paused`): the user-facing switch.
   `balanced` (the default) keeps ~15 min of audio buffered ahead of the
   playing document only, refilling in one burst once it drops below
   ~5 min, uses one replica, and unloads engines after ~60s idle -- which
   the refill threshold leaves room for between bursts; `full` forward-
   fills unbounded and drains books set to Generate on every replica;
   `paused` unloads everything immediately and dispatches nothing.
   (`balanced` replaced an earlier `shared` mode that capped lookahead at
   two chunks -- too little buffer, and a trickle of one call every few
   seconds that kept the engine loaded the whole time.)
3. **The VRAM governor**: reads *whole-card* usage from host sysfs, so it
   sees the compositor and the game, not just this app. It refuses
   admission before a cold load (raising a wait error the scheduler treats
   as a transient backoff, so no chunk burns its attempts) and sheds
   loaded engines LRU-first under pressure.

These stack with each engine container's own idle-unload watchdog, which is
a per-container timer and deliberately not coresidency-aware.

## Consequences

- Each layer is independently testable and independently disableable: if
  sysfs is unreadable the governor no-ops with one logged warning and the
  other two still work.
- The honest limit is documented rather than papered over: none of this is
  a reservation. `balanced` and `full` only control whether a call is
  *issued*; while a call runs it competes for the same compute units. Only
  `paused` guarantees zero contention.
- Four interacting timers/policies is genuinely a lot of surface, which is
  why `GET /api/gpu` exposes the governor's live numbers and every
  governor action publishes a human-readable reason.

## Source

`apps/api/app/services/engines.py`, `apps/api/app/services/vram.py`,
`apps/api/app/engines.yaml`
