# 6. Bad synthesis is detected by bounds, retried by seed, and degraded — never fatal

Date: 2026-09-12

## Status

Accepted

## Context

Neural TTS models fail in ways that return a perfectly valid-looking WAV:
runaway repetition, long silences, garbled or truncated speech. A listener
hits it mid-book. There is no cheap oracle for "does this audio say this
text".

## Decision

Every attempt goes through a guard that rejects it when duration falls
outside 1/60..1/6 seconds per character, or — for engines whose timings
come from forced alignment — when the aligned words cover under 85% of the
non-whitespace source characters. A bad attempt is retried with a fresh
random seed up to twice. If every attempt still fails, the **best** one is
returned, marked `degraded=True`, rather than failing the chunk.

## Consequences

- Cheap, model-agnostic, and plain-Python testable: the guard drives an
  `attempt_fn` callback and never imports torch.
- Playback never stops on a bad chunk; the degraded state is surfaced
  instead of blocking the pipeline.
- The bounds are heuristics and will occasionally be wrong in both
  directions. The duration check is the primary signal; coverage is a
  secondary net for alignment-specific failures.
- Bounding duration against the *source* text rather than the *normalized*
  text mislabelled chunks as degraded — the reason a one-off repair
  (`reclassify_stale_degraded_chunks`) runs at startup.

## Source

`engines/common/guard.py`, `engines/common/tests/test_guard.py`,
`apps/api/app/services/scheduler.py`
