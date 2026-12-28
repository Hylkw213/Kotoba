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

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common.guard import (  # noqa: E402
    SynthAttempt,
    duration_in_bounds,
    spoken_length,
    synthesize_with_guard,
)


SENTENCE = "The quick brown fox jumps over the lazy dog, and then it runs away into the forest."


def test_duration_in_bounds_unaffected_by_coverage_fix():
    n_chars = len(SENTENCE)
    ok_duration = n_chars / 10  # comfortably within [1/60, 1/6] s/char
    assert duration_in_bounds(ok_duration, n_chars)
    assert not duration_in_bounds(n_chars / 3, n_chars)  # too slow
    assert not duration_in_bounds(n_chars / 100, n_chars)  # too fast



def test_a_very_short_text_takes_longer_per_character():
    """"Yes." is over in half a second, and more with the silence around it."""
    for text, duration_s in (("5.", 0.55), ("Yes.", 1.3), ("Seven.", 1.6)):
        assert duration_in_bounds(duration_s, spoken_length(text)), text
    assert not duration_in_bounds(5.0, spoken_length("Yes."))  # rambling on
    assert not duration_in_bounds(2.5, 12)


def test_incomplete_attempt_is_retried_and_flagged():
    """Aligned engines: an attempt the recognizer heard stop early fails
    even with a plausible duration; a complete one passes."""
    text = "x" * 120
    calls = []

    def attempt(seed):
        calls.append(seed)
        complete = len(calls) == 2
        return ("r", 0.1, SynthAttempt(audio_len=24000 * 6, sample_rate=24000, words=None, complete=complete))

    outcome = synthesize_with_guard(attempt, text, "aligned", seed=1)
    assert len(calls) == 2
    assert not outcome.degraded and outcome.retries == 1

    calls.clear()

    def never(seed):
        calls.append(seed)
        return ("r", 0.1, SynthAttempt(audio_len=24000 * 6, sample_rate=24000, words=None, complete=False))

    outcome = synthesize_with_guard(never, text, "aligned", seed=1)
    assert len(calls) == 3 and outcome.degraded
    assert outcome.retries == 2  # how many ran, not which take was best


def test_chinese_and_japanese_take_longer_per_character():
    text = "他在北京大学的东门等我们。"
    ok = len(text) / 4.5  # a calm reading: 4 to 5 characters a second
    assert not duration_in_bounds(ok, len(text))
    assert duration_in_bounds(ok, spoken_length(text))
    assert spoken_length("Hello, world.") == 13
