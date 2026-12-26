"""Which phonemes are which word (`common/spoken_words.py`). The phonemes are
espeak-ng's, written down here: it isn't needed.

    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        pytest engines/common/tests/test_spoken_words.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common.spoken_words import Token, ranges, tokens, word_timings  # noqa: E402


def _tokens(text: str, phonemes: str, alone: dict[str, str]) -> list[Token]:
    out = tokens(text, phonemes, lambda words: [alone.get(w, w) for w in words])
    # Nothing is lost: the durations are counted by these.
    assert "".join(t.phonemes + t.whitespace for t in out) == phonemes
    return out


def test_words_and_marks():
    out = _tokens(
        "“Hola”, dijo él.", "“ˈola”, dˈixo ˈel.", {"“Hola”,": "“ˈola”,", "dijo": "dˈixo", "él.": "ˈel."}
    )
    assert [(t.text, t.phonemes) for t in out] == [
        ("“", "“"), ("Hola", "ˈola"), ("”,", "”,"), ("dijo", "dˈixo"), ("él", "ˈel"), (".", "."),
    ]


def test_words_said_as_one():
    out = _tokens("sobre la mesa", "sˌoβɾela mˈesa", {"sobre": "sˈoβɾe", "la": "la", "mesa": "mˈesa"})
    assert [(t.text, t.phonemes, t.whitespace) for t in out] == [
        ("sobre", "sˌoβɾe", ""), ("la", "la", " "), ("mesa", "mˈesa", ""),
    ]


def test_a_number_is_one_word_however_many_it_is_said_in():
    out = _tokens("en 1999 fue", "en mˈil noβjˈentos nˈueβe fwˈe", {"en": "ˈen", "1999": "mˈil noβeθjˈentos nˈueβe", "fue": "fwˈe"})
    assert [t.phonemes for t in out] == ["en", "mˈil noβjˈentos nˈueβe", "fwˈe"]


def test_a_dash_parts_words_and_a_sound_can_be_new():
    out = _tokens("vez—dijo", "bˈeθ—ðˈixo", {"vez": "bˈeθ", "dijo": "dˈixo"})
    assert [(t.text, t.phonemes) for t in out] == [("vez", "bˈeθ"), ("—", "—"), ("dijo", "ðˈixo")]
    # French says the t of "haut" before a vowel only.
    assert [t.phonemes for t in _tokens("très haut au", "tʁɛ ˈot o", {"très": "tʁˈɛ", "haut": "ˈo", "au": "ˈo"})] == [
        "tʁɛ", "ˈot", "o",
    ]


def test_stress_goes_with_the_sound_after_it():
    assert ranges(["la", "ˈuna"], "laˈuna") == [(0, 2), (2, 6)]


def test_a_word_nobody_says_has_no_phonemes():
    out = _tokens("a ☺ b", "a b", {"☺": ""})
    assert [t.phonemes for t in out] == ["a", "", "b"]


def test_hindi_vowel_signs_stay_with_their_word():
    out = _tokens("यह है।", "jˌəh hɛː.", {"यह": "jˈəh", "है।": "hɛː."})
    assert [t.text for t in out] == ["यह", "है", "।"]


def test_word_timings_have_their_place_in_the_text():
    text = "No, no — no."
    toks = [Token("No", "no", "", 0.1, 0.3), Token(",", ",", " "), Token("no", "no", " ", 0.4, 0.6),
            Token("—", "—", " "), Token("no", "no", "", 0.8, 1.0), Token(".", ".", "")]
    words, cursor = word_timings(text, toks, 1.2, 2.0, 0)
    assert [(w.w, w.char_start, w.char_end) for w in words] == [("No", 0, 2), ("no", 4, 6), ("no", 9, 11)]
    assert all(text[w.char_start : w.char_end] == w.w for w in words)
    assert (words[0].s, words[-1].e, cursor) == (2.1, 3.0, 12)
