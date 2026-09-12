"""Hallucination guard for engines prone to runaway/garbled generation (M5).

Plan: bound `duration_s` against `chars / 30` .. `chars / 4` (same heuristic
used by the contract test in `tests/contract/test_engine_contract.py`); for
aligned engines, also require alignment coverage >= 85%. On failure, retry
synthesis with a new seed up to 2 times, then mark the result `degraded` in
`SynthesizeMeta` so the caller (the API's scheduler) can surface it but still
use the audio rather than blocking the pipeline.

Not implemented in M0 — Kokoro is not prone to this failure mode and has no
guard wired in yet.
"""

from __future__ import annotations


def duration_in_bounds(duration_s: float, n_chars: int) -> bool:
    """Cheap sanity bound also used directly by the engine contract test."""
    if n_chars <= 0:
        return duration_s == 0
    return (n_chars / 30) <= duration_s <= (n_chars / 4)


def alignment_coverage_ok(coverage: float, threshold: float = 0.85) -> bool:
    return coverage >= threshold
