"""Hallucination guard for engines prone to runaway/garbled generation (M5).

Plan: reject a synthesis attempt when `duration_s > len(text)/6` (too slow —
runaway repetition/silence) or `duration_s < len(text)/60` (too fast —
garbled/truncated output), or — for engines whose word timings come from
forced alignment (`timing_source="aligned"`) — when the aligned words cover
less than 85% of the source text's characters (a symptom of the aligner
giving up partway through, itself usually a sign the audio doesn't match
the text). On a bad attempt, retry synthesis with a new random seed up to
`max_retries` (2) times; if every attempt is still bad, return the best of
the attempts made, marked `degraded=True` in `SynthesizeMeta` so the caller
can surface it without blocking the pipeline.

`synthesize_with_guard` is engine-agnostic: it drives an `attempt_fn`
callback (`common/server.py` wires this to `backend.synth`) and never
imports torch, so it's plain-Python testable.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Callable, Protocol

MAX_S_PER_CHAR = 1 / 6
MIN_S_PER_CHAR = 1 / 60
DEFAULT_COVERAGE_THRESHOLD = 0.85


def duration_in_bounds(duration_s: float, n_chars: int) -> bool:
    """Plan bounds: reject if slower than 1/6 s/char or faster than 1/60 s/char."""
    if n_chars <= 0:
        return duration_s == 0
    return (n_chars * MIN_S_PER_CHAR) <= duration_s <= (n_chars * MAX_S_PER_CHAR)


def alignment_coverage_ok(coverage: float, threshold: float = DEFAULT_COVERAGE_THRESHOLD) -> bool:
    return coverage >= threshold


class _HasCharSpan(Protocol):
    char_start: int
    char_end: int


def word_coverage(words: list[_HasCharSpan] | None, n_chars: int) -> float:
    """Fraction of `[0, n_chars)` covered by the union of word char spans.

    Used as a stand-in for "the aligner found a home for most of the text"
    without needing per-token confidence scores wired through the wire
    contract — a partial/garbled alignment naturally leaves large gaps.
    """
    if n_chars <= 0:
        return 1.0
    if not words:
        return 0.0
    spans = sorted((max(0, w.char_start), min(n_chars, w.char_end)) for w in words)
    spans = [s for s in spans if s[1] > s[0]]
    if not spans:
        return 0.0
    covered = 0
    cur_start, cur_end = spans[0]
    for s, e in spans[1:]:
        if s <= cur_end:
            cur_end = max(cur_end, e)
        else:
            covered += cur_end - cur_start
            cur_start, cur_end = s, e
    covered += cur_end - cur_start
    return covered / n_chars


@dataclass
class SynthAttempt:
    """Minimal shape `synthesize_with_guard` needs from one synth attempt —
    duck-typed so it works directly against `common.backend.SynthResult`
    without importing it (avoids a hard torch-adjacent dependency here)."""

    audio_len: int
    sample_rate: int
    words: list[_HasCharSpan] | None


@dataclass
class GuardOutcome:
    result: object  # whatever `attempt_fn` returned as its first element
    gen_time_s: float
    degraded: bool
    retries: int
    duration_s: float
    coverage: float | None


def _score(dur_ok: bool, coverage: float | None) -> float:
    return (1.0 if dur_ok else 0.0) + (coverage if coverage is not None else 1.0)


def synthesize_with_guard(
    attempt_fn: Callable[[int | None], tuple[object, float, SynthAttempt]],
    text: str,
    timing_source: str,
    seed: int | None = None,
    max_retries: int = 2,
    coverage_threshold: float = DEFAULT_COVERAGE_THRESHOLD,
    rng: random.Random | None = None,
) -> GuardOutcome:
    """Runs `attempt_fn(seed)` up to `1 + max_retries` times.

    `attempt_fn` must return `(result, gen_time_s, attempt)` where `attempt`
    is a `SynthAttempt` describing just enough of the result to evaluate the
    guard. Returns the first attempt that passes, or the best-scoring
    attempt (marked `degraded=True`) if none do.
    """
    n_chars = len(text)
    rng = rng or random.SystemRandom()
    current_seed = seed

    best: GuardOutcome | None = None
    best_score = -1.0
    attempts_made = 1 + max_retries

    for attempt_idx in range(attempts_made):
        result, gen_time_s, attempt = attempt_fn(current_seed)
        duration_s = attempt.audio_len / attempt.sample_rate if attempt.sample_rate else 0.0
        dur_ok = duration_in_bounds(duration_s, n_chars)

        coverage: float | None = None
        cov_ok = True
        if timing_source == "aligned":
            coverage = word_coverage(attempt.words, n_chars)
            cov_ok = alignment_coverage_ok(coverage, coverage_threshold)

        ok = dur_ok and cov_ok
        outcome = GuardOutcome(
            result=result,
            gen_time_s=gen_time_s,
            degraded=not ok,
            retries=attempt_idx,
            duration_s=duration_s,
            coverage=coverage,
        )

        score = _score(dur_ok, coverage)
        if best is None or score > best_score:
            best, best_score = outcome, score

        if ok:
            return outcome

        current_seed = rng.randint(0, 2**31 - 1)

    assert best is not None
    return best
