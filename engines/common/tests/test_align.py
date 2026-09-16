"""Unit tests for `engines/common/align.py`.

Run from the repo root:
    PYTHONPATH=engines uv run --python 3.12 --with pytest --with pydantic \\
        --with numpy pytest engines/common/tests

The real forced-alignment path needs torch + a GPU (and the
`ctc-forced-aligner` git dependency, which pulls in `uroman`/`transformers`),
none of which are available here — see `align.py`'s module docstring for how
`torch`/`ctc_forced_aligner` imports are kept lazy so this module imports
cleanly under just pytest/pydantic/numpy. These tests instead exercise the
pure pre-filter / index-mapping / interpolation / invariant-enforcement
helpers directly, with `_alignable` monkeypatched to a small stand-in that
reproduces the *observed* real behaviour of `ctc_forced_aligner`'s
`text_normalize` + wav2vec2's letters-only vocab for the specific words
these tests care about (verified against the real library beforehand):
lower-case, keep only `a-z` and apostrophe, drop everything else (digits,
punctuation, symbols, em dashes, ...) — which is exactly why a pure number
("1999"), a number-with-punctuation ("2012,"), a currency amount
("$12,345.67") and a bare dash ("—") all normalize to "" (dropped), while
"3D" survives as "d" (kept, partial) and ordinary words pass through
unchanged apart from case.

This is the *bug regression* suite for the "2012," incident: a chunk of
real Chatterbox output had, right after a correctly-aligned "2012" entry
(chars 30-34), a second, malformed entry spanning chars 30-79 whose `w`
field was the literal text of the next nine words concatenated with
spaces ("2012, the whole town gathered to hear the story. ") — i.e. one
entry too many, with an overlapping/wrong char_end. That shape is
impossible to reproduce from the current `align()` (word spans/text are
always taken from a fixed `\\S+` scan, one `WordTiming` per original word,
never from the aligner's own text) but the tests here still pin every
invariant the bug report cares about, plus the two hardening changes made
alongside the investigation: `_map_aligned_results` discards the whole
aligned-results mapping (rather than partially trusting a shifted one) on
any length mismatch, and `_enforce_invariants` is a last-resort defensive
pass that forward-clamps away any overlap a future aligner quirk might
still produce.
"""

from __future__ import annotations

import os
import re
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import common.align as align  # noqa: E402
from common.schemas import WordTiming  # noqa: E402

_WORD_RE = re.compile(r"\S+")


def _fake_alignable(word: str, allowed: set[str]) -> str:  # noqa: ARG001
    """Stand-in for `align._alignable` matching its real, observed
    behaviour for these tests' words: lower-case, keep only letters and
    apostrophe. `allowed` is accepted (to match the real signature so
    `_prefilter` can call it unmodified) but unused."""
    return "".join(ch for ch in word.lower() if ch.isalpha() or ch == "'")


@pytest.fixture(autouse=True)
def _patch_alignable(monkeypatch):
    """Every test in this file exercises `_prefilter`'s own logic (the
    index bookkeeping, not the third-party `text_normalize` it delegates
    to), so swap in the deterministic stand-in for the whole module."""
    monkeypatch.setattr(align, "_alignable", _fake_alignable)


def _words_and_spans(text: str) -> tuple[list[str], list[tuple[int, int]]]:
    matches = list(_WORD_RE.finditer(text))
    return [m.group(0) for m in matches], [(m.start(), m.end()) for m in matches]


def _assert_wordlist_invariants(words: list[WordTiming], text: str, n_expected: int) -> None:
    assert len(words) == n_expected
    prev_char_end = 0
    prev_e = 0.0
    for w in words:
        assert text[w.char_start:w.char_end] == w.w
        assert w.char_start >= prev_char_end, f"char overlap at {w!r}"
        assert w.char_end > w.char_start or w.w == ""
        assert w.s <= w.e
        assert w.s >= prev_e - 1e-9, f"time overlap at {w!r}"
        prev_char_end = w.char_end
        prev_e = w.e


# -- _prefilter --------------------------------------------------------------


def test_prefilter_drops_number_with_trailing_comma():
    words_raw, _ = _words_and_spans("in 2012, the")
    align_idx, tokens, text_pieces = align._prefilter(words_raw, allowed=set())
    assert "2012," not in text_pieces
    assert align_idx == [0, 2]  # "in" and "the"; "2012," (index 1) dropped
    assert tokens == ["i n", "t h e"]
    assert text_pieces == ["in", "the"]


def test_prefilter_drops_bare_number():
    words_raw, _ = _words_and_spans("in 1999 to begin")
    align_idx, tokens, text_pieces = _prefilter_with_fake(words_raw)
    assert "1999" not in text_pieces
    assert align_idx == [0, 2, 3]


def test_prefilter_drops_currency_amount():
    words_raw, _ = _words_and_spans("It cost $12,345.67 total")
    align_idx, tokens, text_pieces = _prefilter_with_fake(words_raw)
    assert "$12,345.67" not in text_pieces
    assert align_idx == [0, 1, 3]


def test_prefilter_keeps_partial_alphanumeric():
    words_raw, _ = _words_and_spans("a 3D model here")
    align_idx, tokens, text_pieces = _prefilter_with_fake(words_raw)
    # "3D" survives as "d" - partial content, not dropped.
    assert 1 in align_idx
    j = align_idx.index(1)
    assert text_pieces[j] == "3D"
    assert tokens[j] == "d"


def test_prefilter_drops_bare_dash():
    words_raw, _ = _words_and_spans("wait — really")
    align_idx, tokens, text_pieces = _prefilter_with_fake(words_raw)
    assert "—" not in text_pieces
    assert align_idx == [0, 2]


def test_prefilter_strips_leading_trailing_punctuation():
    words_raw, _ = _words_and_spans('She said "hello," softly.')
    align_idx, tokens, text_pieces = _prefilter_with_fake(words_raw)
    assert text_pieces == ["She", "said", '"hello,"', "softly."]
    assert tokens == ["s h e", "s a i d", "h e l l o", "s o f t l y"]


def test_prefilter_plain_sentence_keeps_every_word():
    words_raw, _ = _words_and_spans("the cat sat on the mat")
    align_idx, tokens, text_pieces = _prefilter_with_fake(words_raw)
    assert align_idx == list(range(len(words_raw)))
    assert text_pieces == words_raw


def _prefilter_with_fake(words_raw):
    return align._prefilter(words_raw, allowed=set())


# -- _map_aligned_results ------------------------------------------------


def test_map_aligned_results_matching_length():
    align_idx = [0, 2, 3]
    results = [
        {"start": 0.0, "end": 0.2},
        {"start": 0.2, "end": 0.5},
        {"start": 0.5, "end": 0.8},
    ]
    aligned_s, aligned_e = align._map_aligned_results(align_idx, results)
    assert aligned_s == {0: 0.0, 2: 0.2, 3: 0.5}
    assert aligned_e == {0: 0.2, 2: 0.5, 3: 0.8}


def test_map_aligned_results_mismatched_length_discards_everything():
    """The historically-suspicious path: if the aligner ever returns a
    different number of segments than words were sent to it, a naive
    positional zip would silently attribute real timing to the wrong
    words for everything past the divergence point. We must discard the
    whole mapping instead of partially trusting it."""
    align_idx = [0, 1, 2, 3]
    results = [{"start": 0.0, "end": 0.2}, {"start": 0.2, "end": 0.5}]  # too few
    aligned_s, aligned_e = align._map_aligned_results(align_idx, results)
    assert aligned_s == {}
    assert aligned_e == {}


def test_map_aligned_results_too_many_also_discards():
    align_idx = [0, 1]
    results = [
        {"start": 0.0, "end": 0.2},
        {"start": 0.2, "end": 0.5},
        {"start": 0.5, "end": 0.8},
    ]
    aligned_s, aligned_e = align._map_aligned_results(align_idx, results)
    assert aligned_s == {}
    assert aligned_e == {}


# -- _interpolate ---------------------------------------------------------


def test_interpolate_single_word_gap_produces_one_entry():
    """The "2012," shape: "in" (0) and "the" (2) aligned, "2012," (1)
    dropped. Must yield exactly one interpolated entry for index 1, sitting
    cleanly between the two real neighbours - never two, never overlapping."""
    words_raw, spans = _words_and_spans("in 2012, the")
    aligned_s = {0: 1.0, 2: 2.0}
    aligned_e = {0: 1.2, 2: 2.2}
    words = align._interpolate(words_raw, spans, aligned_s, aligned_e, duration_s=3.0)
    assert len(words) == 3
    assert [w.w for w in words] == ["in", "2012,", "the"]
    gap = words[1]
    assert (gap.char_start, gap.char_end) == spans[1]
    assert aligned_e[0] <= gap.s <= gap.e <= aligned_s[2]


def test_interpolate_no_alignment_spreads_proportionally():
    words_raw, spans = _words_and_spans("the cat sat")
    words = align._interpolate(words_raw, spans, {}, {}, duration_s=3.0)
    assert [w.w for w in words] == ["the", "cat", "sat"]
    assert words[0].s == 0.0
    assert words[-1].e == 3.0
    for a, b in zip(words, words[1:]):
        assert a.e <= b.s


def test_interpolate_full_alignment_passthrough():
    words_raw, spans = _words_and_spans("the cat sat")
    aligned_s = {0: 0.0, 1: 0.5, 2: 1.0}
    aligned_e = {0: 0.5, 1: 1.0, 2: 1.5}
    words = align._interpolate(words_raw, spans, aligned_s, aligned_e, duration_s=1.5)
    for i, w in enumerate(words):
        assert w.s == aligned_s[i]
        assert w.e == aligned_e[i]
        assert (w.char_start, w.char_end) == spans[i]


# -- _enforce_invariants ----------------------------------------------------


def test_enforce_invariants_noop_on_clean_input():
    words = [
        WordTiming(w="the", s=0.0, e=0.2, char_start=0, char_end=3),
        WordTiming(w="cat", s=0.2, e=0.4, char_start=4, char_end=7),
    ]
    fixed = align._enforce_invariants(words)
    assert fixed == words


def test_enforce_invariants_clamps_reported_bug_shape():
    """Reproduces the exact shape from the field report: after a correct
    "2012" entry (chars 30-34), a malformed entry starting at the *same*
    char_start (30) and running to char 79 (swallowing nine more words),
    followed by the next real word "the" at 36-39. The defensive pass must
    forward-clamp the malformed entry so it no longer overlaps its
    predecessor, and must never let anything after it start before it
    ends."""
    words = [
        WordTiming(w="2012", s=1.34, e=1.64, char_start=30, char_end=34),
        WordTiming(
            w="2012, the whole town gathered to hear the story. ",
            s=1.64, e=2.14, char_start=30, char_end=79,
        ),
        WordTiming(w="the", s=2.14, e=2.36, char_start=36, char_end=39),
        WordTiming(w="whole", s=2.36, e=2.6, char_start=40, char_end=45),
    ]
    fixed = align._enforce_invariants(words)
    for a, b in zip(fixed, fixed[1:]):
        assert b.char_start >= a.char_end, f"still overlapping: {a!r} {b!r}"
        assert b.s >= a.e - 1e-9, f"still overlapping in time: {a!r} {b!r}"
    # Forward-clamped, never widened backwards past its own original start.
    assert fixed[1].char_start >= words[1].char_start
    assert fixed[0] == words[0]  # the first (correct) entry is untouched


def test_enforce_invariants_clamps_non_monotonic_times():
    words = [
        WordTiming(w="a", s=0.0, e=1.0, char_start=0, char_end=1),
        WordTiming(w="b", s=0.5, e=0.8, char_start=2, char_end=3),  # starts before `a` ends
    ]
    fixed = align._enforce_invariants(words)
    assert fixed[0].s <= fixed[0].e <= fixed[1].s <= fixed[1].e


# -- end-to-end: the exact reported sentence --------------------------------


def test_end_to_end_reported_sentence_no_overlap_one_entry_per_word():
    text = (
        "When they finally returned in 2012, the whole town gathered "
        "to hear the story."
    )
    words_raw, spans = _words_and_spans(text)
    align_idx, tokens, text_pieces = _prefilter_with_fake(words_raw)

    # Only "2012," (index 5) should be dropped.
    dropped = [i for i in range(len(words_raw)) if i not in align_idx]
    assert dropped == [5]

    # Fake plausible, monotonically increasing per-word aligned times for
    # every kept word (as the real CTC aligner would return).
    aligned_s, aligned_e = {}, {}
    t = 0.0
    for i in align_idx:
        aligned_s[i] = t
        t += 0.2
        aligned_e[i] = t

    words = align._interpolate(words_raw, spans, aligned_s, aligned_e, duration_s=t + 0.5)
    words = align._enforce_invariants(words)

    _assert_wordlist_invariants(words, text, n_expected=len(words_raw))
    # Exactly one entry for "2012," - never split, never duplicated.
    twenty_twelve = [w for w in words if w.w == "2012,"]
    assert len(twenty_twelve) == 1
