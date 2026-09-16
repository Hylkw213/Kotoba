"""Unit tests for `engines/common/guard.py`.

Run from the repo root:
    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        pytest engines/common/tests

`common` is a plain top-level package under `engines/` (no `engines/`
`__init__.py`, no pyproject) — `pytest`'s rootdir-relative import plus
`PYTHONPATH=engines` makes `import common...` resolve the same way it does
inside the engine containers (`COPY engines/common /app/common`, `WORKDIR
/app`). `tests/contract` and `scripts/contract-test.sh` don't need this
because they talk to a running engine over HTTP instead of importing
`common` directly.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common.guard import (  # noqa: E402
    GuardOutcome,
    duration_in_bounds,
    synthesize_with_guard,
    word_coverage,
)


@dataclass
class _Word:
    char_start: int
    char_end: int


def _words_for(text: str) -> list[_Word]:
    """Word spans for every whitespace-delimited token in `text`, the way
    a forced aligner would emit them (spans never include the separating
    whitespace)."""
    words = []
    i = 0
    for tok in text.split(" "):
        start = text.index(tok, i)
        end = start + len(tok)
        words.append(_Word(char_start=start, char_end=end))
        i = end
    return words


SENTENCE = "The quick brown fox jumps over the lazy dog, and then it runs away into the forest."


def test_word_coverage_full_alignment_is_1_0_despite_spaces_and_punctuation():
    words = _words_for(SENTENCE)
    coverage = word_coverage(words, SENTENCE)
    assert coverage == 1.0


def test_word_coverage_half_words_missing_is_about_half():
    words = _words_for(SENTENCE)
    half = words[: len(words) // 2]
    coverage = word_coverage(half, SENTENCE)
    # Roughly half of the non-whitespace characters are covered; allow
    # some slack since word lengths vary.
    assert 0.35 <= coverage <= 0.65


def test_word_coverage_no_words_is_0_0():
    assert word_coverage([], SENTENCE) == 0.0
    assert word_coverage(None, SENTENCE) == 0.0


def test_word_coverage_empty_text_is_1_0_trivially():
    assert word_coverage([], "") == 1.0
    assert word_coverage(None, "") == 1.0


def test_word_coverage_whitespace_only_text_is_1_0():
    # No countable (non-whitespace) characters at all -> trivially "fully
    # covered" regardless of words, matching the empty-text case.
    assert word_coverage(None, "   \t\n  ") == 1.0


def test_word_coverage_ignores_gaps_that_are_pure_whitespace():
    text = "hello world"
    words = [_Word(char_start=0, char_end=5), _Word(char_start=6, char_end=11)]
    assert word_coverage(words, text) == 1.0


def test_word_coverage_overlapping_spans_merge_correctly():
    text = "abcdefghij"
    words = [_Word(char_start=0, char_end=6), _Word(char_start=4, char_end=10)]
    assert word_coverage(words, text) == 1.0


def test_word_coverage_clamps_out_of_range_spans():
    text = "abc"
    words = [_Word(char_start=-5, char_end=100)]
    assert word_coverage(words, text) == 1.0


def test_duration_in_bounds_unaffected_by_coverage_fix():
    n_chars = len(SENTENCE)
    ok_duration = n_chars / 10  # comfortably within [1/60, 1/6] s/char
    assert duration_in_bounds(ok_duration, n_chars)
    assert not duration_in_bounds(n_chars / 3, n_chars)  # too slow
    assert not duration_in_bounds(n_chars / 100, n_chars)  # too fast


def test_synthesize_with_guard_clean_aligned_sentence_not_degraded():
    """Regression test for the false-positive bug: a clean, fully-aligned
    sentence must not be marked degraded just because of coverage."""
    n_chars = len(SENTENCE)
    sample_rate = 24000
    duration_s = n_chars / 10  # within bounds
    audio_len = int(duration_s * sample_rate)
    words = _words_for(SENTENCE)

    def attempt_fn(seed):
        class _Attempt:
            pass

        a = _Attempt()
        a.audio_len = audio_len
        a.sample_rate = sample_rate
        a.words = words
        return ("result", 0.5, a)

    outcome: GuardOutcome = synthesize_with_guard(
        attempt_fn, SENTENCE, timing_source="aligned", seed=1, max_retries=2
    )
    assert outcome.degraded is False
    assert outcome.retries == 0
    assert outcome.coverage == 1.0


def test_synthesize_with_guard_bad_alignment_marks_degraded():
    n_chars = len(SENTENCE)
    sample_rate = 24000
    duration_s = n_chars / 10
    audio_len = int(duration_s * sample_rate)

    def attempt_fn(seed):
        class _Attempt:
            pass

        a = _Attempt()
        a.audio_len = audio_len
        a.sample_rate = sample_rate
        a.words = []  # aligner produced nothing -> coverage 0.0
        return ("result", 0.5, a)

    outcome: GuardOutcome = synthesize_with_guard(
        attempt_fn, SENTENCE, timing_source="aligned", seed=1, max_retries=2
    )
    assert outcome.degraded is True
    assert outcome.coverage == 0.0
