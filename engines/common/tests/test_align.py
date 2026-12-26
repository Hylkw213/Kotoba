"""Unit tests for `engines/common/align.py`'s pure matching (no recognizer).

Run from the repo root:
    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        pytest engines/common/tests/test_align.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from common import align  # noqa: E402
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


def _heard(*words):
    return [_Recognized(w, i * 1.0, i + 1.0) for i, w in enumerate(words)]


@pytest.fixture
def words_cut(monkeypatch):
    """The word list of jieba or fugashi, without either."""
    return lambda *words: monkeypatch.setattr(align, "_cut_words", lambda *_: list(words))


def test_chinese_is_timed_per_word(words_cut):
    text = "明天早上，我们见面。"
    words_cut("明天", "早上", "，", "我们", "见面", "。")
    # The recognizer cuts elsewhere, and hears one character wrong.
    a = match_words(text, _heard("明", "天早上", "我門", "见面"), 4.0, "zh")
    assert [w.w for w in a.words] == ["明天", "早上", "我们", "见面"]
    assert all(text[w.char_start : w.char_end] == w.w for w in a.words)
    assert a.complete and (a.heard, a.total) == (4, 4)
    assert a.words[0].s == 0.0 and a.words[2].s == 2.0 and a.words[3].e == 4.0


def test_a_chinese_take_cut_short_is_not_complete(words_cut):
    words_cut("明天", "早上", "我们", "在", "东门", "见面")
    a = match_words("明天早上我们在东门见面", _heard("明天", "早上"), 2.0, "zh")
    assert not a.complete and a.heard < 0.8 * a.total


def test_a_number_and_a_name_in_japanese_stay_whole(words_cut):
    text = "1,999年にAliceと"
    words_cut("1", ",", "999", "年", "に", "Alice", "と")
    a = match_words(text, _heard("1999", "年", "に", "Alice", "と"), 5.0, "ja")
    assert [w.w for w in a.words] == ["1,999", "年", "に", "Alice", "と"]
    assert a.heard == a.total == 5


def test_characters_are_timed_without_a_word_list(words_cut):
    words_cut(*"你好")
    assert [w.w for w in match_words("你好", _heard("你好"), 1.0, "zh").words] == ["你", "好"]


def test_words_are_placed_by_the_pieces_they_are_made_of():
    text = "“Kom, binnen” 1250"
    words = match_words(text, [], 4.0).words
    late = align.LATE_S
    # What Whisper cuts it in: a word can be several pieces, a mark is one.
    pieces = [(0, 1, 0.0), (1, 4, 0.5), (4, 5, 1.0), (5, 9, 1.5), (9, 12, 1.7), (12, 13, 2.0), (13, 18, 2.5)]
    out = align.place_words(words, pieces, 4.0)
    assert [(w.s, w.e) for w in out] == [
        (0.5 + late, 1.0 + late),  # without the pause at the comma
        (1.5 + late, 2.0 + late),
        (2.5 + late, 4.0),
    ]
    _check_invariants(text, out, 4.0)


def test_pieces_out_of_order_or_missing_keep_the_words_in_order():
    text = "een twee drie vier"
    words = match_words(text, [], 2.0).words
    out = align.place_words(words, [(0, 3, 1.0), (3, 8, 0.4), (8, 13, 1.99)], 2.0)
    _check_invariants(text, out, 2.0)
    assert out[-1].s == out[-1].e == 2.0


def test_the_text_itself_is_timed_when_something_was_heard(monkeypatch):
    monkeypatch.setattr(align, "recognize", lambda *_: _rec("Siku", "mbaya"))
    monkeypatch.setattr(align, "_piece_times", lambda *_: [(0, 4, 0.2), (4, 9, 0.7)])
    out = align.align("Siku moja", np.zeros(16000), 16000, "sw")
    assert [w.s for w in out.words] == [0.253, 0.753]

    def broken(*_):
        raise RuntimeError

    monkeypatch.setattr(align, "_piece_times", broken)
    assert align.align("Siku moja", np.zeros(16000), 16000, "sw").words[1].s == 0.5
    monkeypatch.setattr(align, "recognize", lambda *_: [])
    assert align.align("Siku moja", np.zeros(16000), 16000, "sw").heard == 0
