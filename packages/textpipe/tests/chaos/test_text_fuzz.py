"""Chaos level 1 (textpipe): generated, messy text through the pure text
stages, checking the contracts their docstrings promise. Marked `chaos`, so
`just test` leaves it out; `just chaos` runs it. `CHAOS_EXAMPLES` sets how
many examples hypothesis tries per test (default 300).
"""

from __future__ import annotations

import os

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from textpipe.chunk import split_long_text
from textpipe.clean import clean_box_text, join_lines
from textpipe.normalize import map_norm_to_src, normalize
from textpipe.sentences import split_sentences

pytestmark = pytest.mark.chaos

EXAMPLES = int(os.environ.get("CHAOS_EXAMPLES", "300"))
fuzz = settings(
    max_examples=EXAMPLES, deadline=2000, derandomize=False,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)

# Bits of real-book text that each trip a different normalizer rule, plus
# the characters PDFs and EPUBs really carry: soft hyphens, zero-width
# joiners, BOMs, ligatures, RTL marks, combining accents, odd spaces.
_TOKENS = [
    "the", "Dr.", "Mr.", "St.", "e.g.", "i.e.", "U.S.A.", "1984", "1,000,000", "3.14", "$5", "£12.50",
    "50%", "1st", "22nd", "1990s", "'90s", "10:30", "1/2", "½", "Henry VIII", "Chapter IV", "--", "—",
    "–", "...", "…", "http://example.com/a?b=c", "www.x.org", "*", "**bold**", "_it_", "[12]", "(3)",
    "don't", "rock 'n' roll", "O'Neill", "‘quoted’", "“dq”", "­", "​", "‍", "﻿",
    "ﬁ", "ﬂ", "‮", "‏", "é", "é", " ", "　", "\t", "\n", "\n\n", " ", "  ",
    "№", "°C", "−5", "1e10", "0x1F", "2:3", "A.D.", "B.C.", "vs.", "etc.", "?", "!", "?!", ";", ":",
    "日本語", "العربية", "Ελληνικά", "😀", "🇳🇱",
]
messy_text = st.one_of(
    st.lists(st.sampled_from(_TOKENS), max_size=60).map(" ".join),
    st.lists(st.sampled_from(_TOKENS), max_size=60).map("".join),
    st.text(max_size=400),
    st.text(alphabet=st.characters(codec="utf-8"), max_size=200),
)
languages = st.sampled_from([None, "en", "en-US", "nl", "de", "fr", "ja", "xx", ""])


@fuzz
@given(messy_text, languages)
def test_normalize_spans_partition_both_sides(text, language):
    nt = normalize(text, language)
    norm_pos = src_pos = 0
    for ns, ne, ss, se in nt.spans:
        assert ns == norm_pos, f"norm side has a gap/overlap at {ns} (expected {norm_pos}): {nt.spans}"
        assert ss >= src_pos, f"src side goes backwards at {ss}: {nt.spans}"
        assert ne >= ns and se >= ss
        assert 0 <= ss <= se <= len(text)
        norm_pos, src_pos = ne, se
    assert norm_pos == len(nt.text), f"spans cover {norm_pos} of {len(nt.text)} normalized chars"


@fuzz
@given(messy_text, languages, st.data())
def test_map_norm_to_src_stays_in_the_source(text, language, data):
    nt = normalize(text, language)
    n = len(nt.text)
    start = data.draw(st.integers(0, n))
    end = data.draw(st.integers(start, n))
    ss, se = map_norm_to_src(nt, start, end)
    assert 0 <= ss <= se <= len(text)


@fuzz
@given(messy_text)
def test_split_sentences_contract(text):
    spans = split_sentences(text)
    prev = 0
    for s, e in spans:
        assert prev <= s < e <= len(text), f"bad span {(s, e)} after {prev} in {len(text)}: {spans}"
        assert text[s:e] == text[s:e].strip(), f"span {(s, e)} not trimmed: {text[s:e]!r}"
        prev = e
    if text.strip():
        assert spans, "non-blank text produced no sentences"


@fuzz
@given(messy_text, st.integers(1, 400))
def test_split_long_text_tiles_and_respects_max(text, max_len):
    ranges = split_long_text(text, max_len)
    pos = 0
    for s, e in ranges:
        assert s == pos, f"ranges don't tile: {ranges}"
        assert e - s <= max_len, f"range {(s, e)} longer than {max_len}"
        pos = e
    assert pos == len(text)


@fuzz
@given(st.lists(messy_text, max_size=12))
def test_clean_stages_never_raise(lines):
    join_lines(lines)
    clean_box_text(lines)


@pytest.mark.xfail(strict=False, reason="known: F-8 split_long_text recursion (docs/chaos-findings-2026-12-14.md)")
@pytest.mark.parametrize("words", [
    "the quick brown fox jumps over the lazy dog",
    "Doctor Smith met Mister Jones on Main Street",
    "of the and a to in",
])
@pytest.mark.parametrize("n_chars", [20_000, 100_000, 250_000])
def test_one_huge_sentence_splits_in_time(words, n_chars):
    """A whole chapter with no sentence punctuation (OCR output, a poem,
    a PDF whose periods were lost) reaches `split_long_text` as one
    sentence: it must still split, quickly. Chaos finding: it recurses once
    per 350-char piece, so it is quadratic and dies with RecursionError
    from ~170k chars (and much sooner on runs of function words)."""
    import time

    text = ((words + " ") * (n_chars // (len(words) + 1) + 1))[:n_chars]
    t0 = time.monotonic()
    ranges = split_long_text(text, 350)
    elapsed = time.monotonic() - t0
    assert ranges[-1][1] == len(text)
    assert elapsed < 5, f"{n_chars} chars took {elapsed:.1f}s"
