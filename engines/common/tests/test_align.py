"""Unit tests for `engines/common/align.py`'s pure matching (no recognizer).

Run from the repo root:
    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        pytest engines/common/tests/test_align.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common.align import _Recognized, match_words, normalize  # noqa: E402


def _rec(*words):
    """Recognized words, 0.5 s each, back to back."""
    return [_Recognized(w, i * 0.5, i * 0.5 + 0.4) for i, w in enumerate(words)]


def _check_invariants(text, words, duration):
    prev_e = 0.0
    for w in words:
        assert text[w.char_start : w.char_end] == w.w
        assert 0.0 <= w.s <= w.e <= duration + 1e-9
        assert w.s >= prev_e - 1e-9
        prev_e = w.e


def test_normalize():
    assert normalize("Watson,") == "watson"
    assert normalize("1,250") == "1250"
    assert normalize("“Don’t") == "dont"
    assert normalize("Één") == "één"


def test_exact_match_takes_the_recognizer_times():
    text = "Het was een koude ochtend."
    a = match_words(text, _rec("Het", "was", "een", "koude", "ochtend."), 3.0)
    assert [w.w for w in a.words] == ["Het", "was", "een", "koude", "ochtend."]
    assert [(w.s, w.e) for w in a.words][:2] == [(0.0, 0.4), (0.5, 0.9)]
    assert a.heard == a.total == 5
    assert a.complete
    _check_invariants(text, a.words, 3.0)


def test_misheard_word_keeps_its_slot():
    text = "Siobhan walked into the old house that night."
    a = match_words(text, _rec("Shivan", "walked", "into", "the", "old", "house", "that", "night"), 5.0)
    assert a.words[0].s == 0.0 and a.words[0].e == 0.4
    assert a.heard == 8
    _check_invariants(text, a.words, 5.0)


def test_number_read_as_several_words_is_pinned_at_its_edges():
    text = "She paid 1250 pounds for it."
    rec = _rec("She", "paid", "one", "thousand", "two", "hundred", "fifty", "pounds", "for", "it")
    a = match_words(text, rec, 6.0)
    num = a.words[2]
    assert num.w == "1250"
    assert num.s == 1.0 and num.e == 3.4  # "one" .. "fifty"
    _check_invariants(text, a.words, 6.0)


def test_truncated_take_is_incomplete():
    text = "One two three four five six seven eight nine ten eleven twelve."
    a = match_words(text, _rec("One", "two", "three", "four", "five", "six"), 3.0)
    assert not a.complete
    assert a.heard == 6 and a.total == 12
    # Unheard words still get times (squeezed into what's left).
    assert len(a.words) == 12
    _check_invariants(text, a.words, 3.0)


def test_short_text_is_never_called_incomplete():
    a = match_words("Yes, sir.", [], 1.0)
    assert a.complete
    _check_invariants("Yes, sir.", a.words, 1.0)


def test_nothing_recognized_spreads_words_by_length():
    text = "aaaa bb aaaa bb aaaa bb aaaa"
    a = match_words(text, [], 7.0)
    assert a.heard == 0 and not a.complete
    assert a.words[0].e - a.words[0].s > a.words[1].e - a.words[1].s
    assert abs(a.words[-1].e - 7.0) < 1e-6
    _check_invariants(text, a.words, 7.0)


def test_punctuation_only_tokens_are_timed_but_not_counted():
    text = "Well — he said — no."
    a = match_words(text, _rec("Well", "he", "said", "no"), 3.0)
    assert [w.w for w in a.words] == ["Well", "—", "he", "said", "—", "no."]
    assert a.total == 4
    _check_invariants(text, a.words, 3.0)


def test_a_sentence_heard_as_noise_is_not_heard():
    """A garbled take (Zonos, Dutch, one seed): 30 words, and the
    recognizer heard 7 noise tokens. That is not the sentence."""
    text = (
        "Het was al gestopt met regenen toen ze de haven bereikte. Ergens achter de pakhuizen luidde "
        "een klok twee keer, en de meeuwen stegen tegelijk op in de grijze ochtend."
    )
    a = match_words(text, _rec("R5", "-4", "-C", "-A", "-E", "-N", "-N."), 2.8)
    assert a.heard == 0
    assert not a.complete
    _check_invariants(text, a.words, 2.8)


def test_numbers_heard_as_digits_are_heard():
    """The recognizer writes numbers as digits: a sentence whose numbers
    were spelled out for the voice is still heard in full."""
    text = (
        "At six forty-five on March fourteen, eighteen seventy-nine, Doctor Siobhan Nguyen-Okafor sold two "
        "thousand, three hundred and fifty maps of Worcestershire to Mister Tchaikovsky for seventeen dollars "
        "and fifty cents."
    )
    heard = "At 645 on March 14, 1879, Dr. Shalban Nguyen Okaphora sold 2 ,350 maps of Worcestershire to Mr. Chekovsky for $17 .50."
    rec = [_Recognized(w, i * 0.4, i * 0.4 + 0.3) for i, w in enumerate(heard.split())]
    a = match_words(text, rec, 12.0)
    assert a.heard == a.total
