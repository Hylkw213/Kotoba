# 35. Drop the global GPU mode

Date: 2026-11-30

## Status

Accepted. Supersedes the `gpu_mode` layer of ADR 10 and the "speed is
governed by the global `gpu_mode`" part of ADR 33.

## Context

`settings.gpu_mode` (`full` / `balanced` / `paused`, earlier `shared`) was
the app's "how hard may I use the GPU" switch, from before anything else
could answer that. Since then, four other mechanisms have taken over each
of its jobs:

- **How far ahead the playing book is made** is the book's own audio mode
  (ADR 33): stream/save keep a ~15 min lookahead, full makes the whole book.
- **How many books are prepared at once** is the engine pool scaler
  (`services/engine_scaler.py`): it adds an engine when there is spare
  VRAM, gives one back as soon as another app needs it. (It also learned
  which pool size held before, `pool_history.py`; that was removed in #342:
  it decides from the free VRAM of the moment and keeps no history.)
- **Giving VRAM back to a game** is the VRAM governor (reserve, admission,
  pressure shedding, `vram_pressure`) plus the scaler's scale-down.
- **Stopping background work** is "Pause all downloads"
  (`settings.downloads_paused`) on the Queue page.

What was left for the mode was getting in the way: "balanced", the
default, kept queued books from being prepared at all and turned the
scaler off. The Prepare button's toast had to say "they'll start in Full
GPU mode", the Queue page had a "Waiting for Full GPU mode" state with a
"Use Full mode" button, and there were two pause switches in two places.

## Decision

Remove `gpu_mode` entirely: the setting, the Settings group, the player
bar's Full/Balanced/Paused pills, the paused banner, and every scheduler
and scaler branch on it. The app always behaves as "full" did, limited by
each book's audio mode, the pool scaler and the VRAM governor.

- Balanced's one unique behavior, unloading an idle engine after ~60 s
  (`IDLE_UNLOAD_S`, `EngineManager._idle_unload_loop`), now always runs,
  for every engine replica. Stream/save books refill in bursts, so the
  engine is mostly unloaded while you listen to one.
- "Pause all downloads" is the only user pause. It stops queue work but not
  the lookahead for the book you are listening to.
- Schema 35 drops `settings.gpu_mode`; a stored `paused` becomes
  `downloads_paused = 1`. `PUT /api/settings` ignores a `gpu_mode` field
  from an old client like any unknown field; `GET /api/settings` and
  `GET /api/generation` no longer return it.
- `priority(background=True)` (the phone's download manager) is accepted
  and ignored. In "full" it already was: the phone queues the book through
  `synthesis/all` first, so the queue order covers it.

## Consequences

- One fewer global concept. A book is made ahead because of its own audio
  mode or because it is in the queue, never because of a hidden global
  switch.
- There is no longer a one-click "stop even the book I'm playing" switch.
  The governor stops all dispatch on its own when other apps leave too
  little VRAM. ADR 10's caveat still holds: none of this is a reservation,
  and a synthesis call that is running competes with a game for compute.
- Users who had picked "full" lose nothing. Users on "balanced" (the
  default) now see queued books being prepared. Before, those books sat
  waiting.
