## Known limits

Recorded here because they are properties of the design, not bugs waiting
to be filed.

- **GPU arbitration is cooperative, not reserved.** `shared` and `full`
  only control whether the app *issues* a synthesis call; while one runs it
  competes for the same compute units a game is using. Only `paused`
  guarantees zero contention (ADR 10).
- **The engine wire schema is duplicated by hand.** Nothing but the
  contract test and a convention keeps the two copies in step (ADR 2).
- **Two columns are governed by one module's discipline.** The
  `background_synthesis` / `queue_position` invariant holds only because a
  single module writes them (ADR 18).
- **Skipped content is still synthesized**, spending GPU time and disk on
  audio that may never play — the price of instant toggling (ADR 17).
- **The library bind mount is whole-`$HOME`, read-write**, because the
  folder path is a live setting and the purge must delete real files. The
  app constrains itself to validated paths; the mount does not (ADR 19).
- **Hume TADA does not load as shipped**, behind a gated model license.
  Confirmed not to be a ROCm issue. The contract test passes the six checks
  that do not need a loaded model and fails three — the documented state,
  not a regression.
- **Firefox reports the anchor clip's length** in a now-playing scrubber
  rather than the real track position, because it reads duration from the
  element. Display only; the transport controls are correct.
- **One queued book is drained by one replica.** Splitting a single book
  across idle replicas is possible and explicitly out of scope.
- **The Kokoro engine pool (ADR 11) is deployed as a single container.**
  The pool-aware scheduler/engine-manager code that once ran six replicas
  is untouched and still runs — it just iterates over a pool of one now,
  so background generation and playback share the same instance instead
  of getting a dedicated replica each.
