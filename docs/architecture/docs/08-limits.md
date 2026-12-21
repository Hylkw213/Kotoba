## Known limits

Recorded here because they are properties of the design, not bugs waiting
to be filed.

- **GPU arbitration is cooperative, not reserved.** The app decides whether
  to *issue* a synthesis call; one that is running competes for the same
  compute units a game is using. It gives VRAM back under pressure and pauses
  extra engines while a game runs, but there is no switch that also stops the
  book being played (ADR 10, 35).
- **The engine wire schema exists twice.** CI fails when the two copies
  differ (`scripts/check-schema-mirror.sh`), and `just contract` checks a
  running engine, but a change still has to be made in both (ADR 2).
- **Two columns are governed by one module's discipline.** The
  `background_synthesis` / `queue_position` invariant holds only because a
  single module writes them (ADR 18).
- **Skipped content is still synthesized**, spending GPU time and disk on
  audio that may never play — the price of instant toggling (ADR 17).
- **The app can write anywhere the user can.** The library folder is a live
  setting and the purge must delete real files, so nothing outside the app
  limits it (with compose, the bind mount is the whole `$HOME`). The app
  constrains itself to validated paths (ADR 19).
- **Firefox reports the anchor clip's length** in a now-playing scrubber
  rather than the real track position, because it reads duration from the
  element. Display only; the transport controls are correct.
- **One queued book is prepared at a time.** Books later in the queue wait
  for it, also when they use another voice model (ADR 36).
- **Windows has no GPU support and only Kokoro** (ADR 37).
- **Two programs share the engine pool's state.** The api decides how many
  engines should run, and the desktop app starts and stops them and reports
  back (`engine_scaler.py`, `scaler.js`, `voicemodels.js`). Letting the api
  own the processes would end the syncing, but it would then have to handle
  crash cleanup, Windows and package installs. Not worth it yet: at the next
  large change to engine handling, write an ADR first (#165, part 6).
