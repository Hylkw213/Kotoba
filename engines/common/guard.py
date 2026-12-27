"""Hallucination guard for engines prone to runaway/garbled generation (M5).

Plan: reject a synthesis attempt when `duration_s > len(text)/6` (too slow —
runaway repetition/silence) or `duration_s < len(text)/60` (too fast —
garbled/truncated output), or when too few of the text's words came back
timed: for native-timing engines (Kokoro) the words the model produced,
for aligned engines (Kitten, Zonos, VoxCPM2; `common/align.py`) the words
a speech recognizer heard in the audio, which must also reach the end of
the text (`SynthAttempt.complete`): Zonos 3 and VoxCPM2 sometimes stop a
sentence early, well within the duration bounds. On a bad attempt, retry synthesis with a new
random seed up to `max_retries` (2) times; if every attempt is still bad,
return the best of the attempts made, marked `degraded=True` in
`SynthesizeMeta` so the caller can surface it without blocking the
pipeline.

Note on the coverage check specifically: a forced aligner
assigns a char span to *every* word it emits (falling back to
interpolation rather than dropping words outright), so `word_coverage`
mostly only drops below threshold when alignment failed badly enough to
fall back to interpolation across large gaps or produced no words at all
— the duration-bounds check above remains the primary hallucination
signal; coverage is a secondary net for alignment-specific failure modes.

`synthesize_with_guard` is engine-agnostic: it drives an `attempt_fn`
callback (`common/server.py` wires this to `backend.synth`) and never
imports torch, so it's plain-Python testable.
"""

from __future__ import annotations

import random
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

MAX_S_PER_CHAR = 1 / 6
MIN_S_PER_CHAR = 1 / 60
# A word or two take longer per letter, and have silence around them: up to
# this many seconds is never too slow. Without it every "Yes." and page number
# was made three times and called degraded. The api has the same number
# (`GUARD_SHORT_S`).
SHORT_S = 2.0
DEFAULT_COVERAGE_THRESHOLD = 0.85
# Native-timing engines: share of the words the engine received that must
# come back timed (i.e. were actually synthesized). A chunk missing a stretch
# of audio (a dropped/over-long phoneme segment) fails this even when its
# duration is within bounds. Tiny chunks are exempt to avoid flakiness.
WORD_COUNT_THRESHOLD = 0.8
WORD_COUNT_MIN_WORDS = 8


def words_coverage_ok(
    n_words: int,
    expected_words: int | None,
    threshold: float = WORD_COUNT_THRESHOLD,
    min_words: int = WORD_COUNT_MIN_WORDS,
) -> bool:
    """True when enough of the expected words were timed. `expected_words`
    None (no native timings, e.g. the espeak path) or below `min_words`
    skips the check."""
    if expected_words is None or expected_words < min_words:
        return True
    return n_words >= threshold * expected_words


# Chinese and Japanese characters: each takes about as long to say as 2.5
# letters (textpipe's `_budget` sizes chunks by the same number).
_CJK_RE = re.compile(r"[\u3005-\u3007\u3041-\u309f\u30a1-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
LETTERS_PER_CJK_CHAR = 2.5


def spoken_length(text: str) -> float:
    """How long `text` is to say, in letters."""
    return len(text) + (LETTERS_PER_CJK_CHAR - 1) * len(_CJK_RE.findall(text))


def duration_in_bounds(duration_s: float, n_chars: float) -> bool:
    """Plan bounds: reject if slower than 1/6 s/char (and over `SHORT_S`) or
    faster than 1/60 s/char."""
    if n_chars <= 0:
        return duration_s == 0
    return (n_chars * MIN_S_PER_CHAR) <= duration_s <= max(n_chars * MAX_S_PER_CHAR, SHORT_S)


def alignment_coverage_ok(coverage: float, threshold: float = DEFAULT_COVERAGE_THRESHOLD) -> bool:
    return coverage >= threshold


class _HasCharSpan(Protocol):
    char_start: int
    char_end: int


def word_coverage(words: Sequence[_HasCharSpan] | None, text: str) -> float:
    """Fraction of `text`'s *non-whitespace* characters covered by the
    union of word char spans.

    Word char spans (from forced alignment) never include the whitespace
    *between* words, so measuring coverage against every character of
    `text` (spaces and punctuation included) makes even a perfectly
    aligned sentence score well under 1.0 purely from inter-word spacing —
    that was a false-positive bug, not a real signal. Counting only
    non-whitespace characters, on both the numerator (covered) and
    denominator (total), fixes that: a fully-aligned sentence now scores
    1.0 regardless of spacing/punctuation, while a partial/garbled
    alignment (which leaves large gaps with no word spans at all) still
    scores well below 1.0.

    Used as a stand-in for "the aligner found a home for most of the text"
    without needing per-token confidence scores wired through the wire
    contract.
    """
    n_chars = len(text)
    total_countable = sum(1 for c in text if not c.isspace())
    if total_countable == 0:
        return 1.0
    if not words:
        return 0.0
    spans = sorted((max(0, w.char_start), min(n_chars, w.char_end)) for w in words)
    spans = [s for s in spans if s[1] > s[0]]
    if not spans:
        return 0.0

    def _count_non_ws(start: int, end: int) -> int:
        return sum(1 for c in text[start:end] if not c.isspace())

    covered_countable = 0
    cur_start, cur_end = spans[0]
    for s, e in spans[1:]:
        if s <= cur_end:
            cur_end = max(cur_end, e)
        else:
            covered_countable += _count_non_ws(cur_start, cur_end)
            cur_start, cur_end = s, e
    covered_countable += _count_non_ws(cur_start, cur_end)
    return covered_countable / total_countable


@dataclass
class SynthAttempt:
    """Minimal shape `synthesize_with_guard` needs from one synth attempt —
    duck-typed so it works directly against `common.backend.SynthResult`
    without importing it (avoids a hard torch-adjacent dependency here)."""

    audio_len: int
    sample_rate: int
    words: Sequence[_HasCharSpan] | None
    expected_words: int | None = None
    # Aligned engines: False when the recognizer heard the speech stop well
    # before the end of the text (a truncated take, see `common/align.py`).
    complete: bool = True


@dataclass
class GuardOutcome[R]:
    result: R  # whatever `attempt_fn` returned as its first element
    gen_time_s: float
    degraded: bool
    retries: int
    duration_s: float
    coverage: float | None


def _score(dur_ok: bool, coverage: float | None) -> float:
    return (1.0 if dur_ok else 0.0) + (coverage if coverage is not None else 1.0)


def synthesize_with_guard[R](
    attempt_fn: Callable[[int | None], tuple[R, float, SynthAttempt]],
    text: str,
    timing_source: str,
    seed: int | None = None,
    max_retries: int = 2,
    coverage_threshold: float = DEFAULT_COVERAGE_THRESHOLD,
    rng: random.Random | None = None,
) -> GuardOutcome[R]:
    """Runs `attempt_fn(seed)` up to `1 + max_retries` times.

    `attempt_fn` must return `(result, gen_time_s, attempt)` where `attempt`
    is a `SynthAttempt` describing just enough of the result to evaluate the
    guard. Returns the first attempt that passes, or the best-scoring
    attempt (marked `degraded=True`) if none do.
    """
    n_chars = spoken_length(text)
    rng = rng or random.SystemRandom()
    current_seed = seed

    best: GuardOutcome[R] | None = None
    best_score = -1.0
    attempts_made = 1 + max_retries

    for attempt_idx in range(attempts_made):
        result, gen_time_s, attempt = attempt_fn(current_seed)
        duration_s = attempt.audio_len / attempt.sample_rate if attempt.sample_rate else 0.0
        dur_ok = duration_in_bounds(duration_s, n_chars)

        coverage: float | None = None
        words_ok = True
        if attempt.expected_words:
            n_words = len(attempt.words or [])
            coverage = n_words / attempt.expected_words
            words_ok = words_coverage_ok(n_words, attempt.expected_words)

        ok = dur_ok and words_ok and attempt.complete
        outcome = GuardOutcome(
            result=result,
            gen_time_s=gen_time_s,
            degraded=not ok,
            retries=attempt_idx,
            duration_s=duration_s,
            coverage=coverage,
        )

        score = _score(ok, coverage)
        if best is None or score > best_score:
            best, best_score = outcome, score

        if ok:
            return outcome

        current_seed = rng.randint(0, 2**31 - 1)

    assert best is not None
    # `retries` says how many retries ran, not which take was best (the
    # first one often is, which logged "degraded after 0 retries").
    best.retries = attempts_made - 1
    return best
