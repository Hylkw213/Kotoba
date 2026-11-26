"""Over-long phoneme segment splitting + word-coverage guard (no torch needed
for the split; engine import is lazy)."""

import os
import sys
from dataclasses import dataclass

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common.guard import SynthAttempt, synthesize_with_guard, words_coverage_ok  # noqa: E402
from kokoro import engine as eng  # noqa: E402


@dataclass
class Tok:
    text: str
    phonemes: str
    whitespace: str = " "


def _toks(n, ph_len=40):
    return [Tok(f"word{i}", "a" * ph_len) for i in range(n)]


def test_long_segment_split_keeps_all_tokens():
    toks = _toks(30)  # 30 * 41 = 1230 phoneme chars
    phonemes = " ".join(t.phonemes for t in toks)
    pieces = eng._split_segment("g", phonemes, toks)
    assert len(pieces) >= 3
    assert all(len(p) <= eng.MAX_PHONEMES for _, p, _ in pieces)
    assert [t for _, _, g in pieces for t in g] == toks
    assert "".join(p for _, p, _ in pieces).replace(" ", "") == phonemes.replace(" ", "")


def test_split_without_tokens_splits_at_spaces():
    phonemes = " ".join(["b" * 40] * 30)
    pieces = eng._split_segment("g", phonemes, [])
    assert len(pieces) >= 3
    assert all(len(p) <= eng.MAX_PHONEMES and not p.startswith(" ") for _, p, _ in pieces)
    assert sum(p.count("b" * 40) for _, p, _ in pieces) == 30


def test_words_coverage_ok_cases():
    assert words_coverage_ok(100, 100)
    assert not words_coverage_ok(50, 100)
    assert words_coverage_ok(0, 3)  # tiny chunk exempt
    assert words_coverage_ok(0, None)  # no native timings: skipped


def _attempt(n_words, expected, secs=10.0):
    words = [object()] * n_words
    return ("r", 0.1, SynthAttempt(audio_len=int(secs * 24000), sample_rate=24000,
                                   words=words, expected_words=expected))


def test_guard_retries_then_degrades_on_low_coverage():
    calls = []

    def fn(seed):
        calls.append(seed)
        return _attempt(10, 40)

    out = synthesize_with_guard(fn, "x" * 300, "native")
    assert len(calls) == 3 and out.degraded and out.coverage == 0.25


def test_guard_passes_on_good_or_skipped_coverage():
    assert not synthesize_with_guard(lambda s: _attempt(38, 40), "x" * 300, "native").degraded
    assert not synthesize_with_guard(lambda s: _attempt(0, None), "x" * 300, "native").degraded
