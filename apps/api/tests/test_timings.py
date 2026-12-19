"""`services/timings.py`: mapping engine word offsets (into the normalized
text) back to the chunk's source text, and interpolation when an engine
gives no timing info at all.

Uses `textpipe.normalize.normalize` for real (no engine involved) with
hand-built word lists shaped like a real engine's output (word char ranges
that stop before trailing punctuation, the way Kokoro's tokenizer does —
verified against the live container while building this).
"""

from __future__ import annotations

from textpipe.normalize import normalize

from app.services import timings


def test_year_and_abbreviation_collapse_to_one_source_word_each():
    text = "In the year 1999, Dr. Alvarez began."
    nt = normalize(text)
    assert nt.text == "In the year nineteen ninety-nine, Doctor Alvarez began."

    # Mirrors real engine output: word char ranges exclude trailing
    # punctuation (a comma right after "ninety-nine", a period after
    # "began").
    engine_words = [
        {"w": "In", "s": 0.0, "e": 0.1, "char_start": 0, "char_end": 2},
        {"w": "the", "s": 0.1, "e": 0.2, "char_start": 3, "char_end": 6},
        {"w": "year", "s": 0.2, "e": 0.3, "char_start": 7, "char_end": 11},
        {"w": "nineteen", "s": 0.3, "e": 0.4, "char_start": 12, "char_end": 20},
        {"w": "ninety-nine", "s": 0.4, "e": 0.5, "char_start": 21, "char_end": 32},
        {"w": "Doctor", "s": 0.6, "e": 0.7, "char_start": 34, "char_end": 40},
        {"w": "Alvarez", "s": 0.7, "e": 0.8, "char_start": 41, "char_end": 48},
        {"w": "began", "s": 0.8, "e": 0.9, "char_start": 49, "char_end": 54},
    ]

    mapped = timings.map_words_to_source(engine_words, text, nt.text)
    words_by_text = {w["w"]: w for w in mapped}

    # "nineteen" + "ninety-nine" both map into the single source span for
    # "1999" and must collapse into ONE word entry spanning it.
    assert "1999" in words_by_text
    y = words_by_text["1999"]
    assert (y["char_start"], y["char_end"]) == (12, 16)
    assert y["s"] == 0.3  # min(0.3, 0.4)
    assert y["e"] == 0.5  # max(0.4, 0.5)
    assert text[y["char_start"] : y["char_end"]] == "1999"

    assert "Dr." in words_by_text
    d = words_by_text["Dr."]
    assert (d["char_start"], d["char_end"]) == (18, 21)
    assert text[d["char_start"] : d["char_end"]] == "Dr."

    # Untouched words map straight through.
    assert words_by_text["Alvarez"]["char_start"] == text.index("Alvarez")
    assert words_by_text["began"]["char_start"] == text.index("began")

    # No overlaps/duplicates: exactly one entry per distinct source token.
    assert len(mapped) == len(words_by_text)


def test_map_words_to_source_rejects_mismatched_normalized_text():
    text = "Hello world."
    nt = normalize(text)
    with pytest_raises_assertion():
        timings.map_words_to_source([], text, nt.text + " extra")


def pytest_raises_assertion():
    import pytest

    return pytest.raises(AssertionError)


def test_interpolate_words_splits_on_whitespace_proportional_to_char_length():
    text = "Hi there, general Kenobi"
    words = timings.interpolate_words(text, duration_s=10.0)
    assert [w["w"] for w in words] == ["Hi", "there,", "general", "Kenobi"]
    total_chars = sum(len(w) for w in ["Hi", "there,", "general", "Kenobi"])
    for w in words:
        expected_dur = 10.0 * len(w["w"]) / total_chars
        assert abs((w["e"] - w["s"]) - expected_dur) < 1e-9
    # contiguous, starts at 0, ends at duration_s
    assert words[0]["s"] == 0.0
    assert abs(words[-1]["e"] - 10.0) < 1e-9
    for a, b in zip(words, words[1:]):
        assert a["e"] == b["s"]


def test_interpolate_words_empty_text_returns_no_words():
    assert timings.interpolate_words("   ", 5.0) == []


def test_compute_words_uses_interpolation_when_timing_source_none():
    words, source = timings.compute_words(
        chunk_text="Hello world",
        chunk_normalized_text="Hello world",
        engine_words=None,
        engine_timing_source="none",
        duration_s=2.0,
    )
    assert source == "interpolated"
    assert [w["w"] for w in words] == ["Hello", "world"]


def test_compute_words_maps_native_timing_source():
    text = "Hello world"
    nt = normalize(text)
    engine_words = [
        {"w": "Hello", "s": 0.0, "e": 0.5, "char_start": 0, "char_end": 5},
        {"w": "world", "s": 0.5, "e": 1.0, "char_start": 6, "char_end": 11},
    ]
    words, source = timings.compute_words(
        chunk_text=text,
        chunk_normalized_text=nt.text,
        engine_words=engine_words,
        engine_timing_source="native",
        duration_s=1.0,
    )
    assert source == "native"
    assert [w["w"] for w in words] == ["Hello", "world"]


def test_compute_words_falls_back_to_interpolation_on_normalizer_mismatch(caplog):
    text = "Hello world"
    engine_words = [
        {"w": "Hello", "s": 0.0, "e": 0.5, "char_start": 0, "char_end": 5},
        {"w": "world", "s": 0.5, "e": 1.0, "char_start": 6, "char_end": 11},
    ]
    with caplog.at_level("WARNING"):
        words, source = timings.compute_words(
            chunk_text=text,
            chunk_normalized_text="stale normalized text from an older normalizer",
            engine_words=engine_words,
            engine_timing_source="native",
            duration_s=4.0,
        )
    assert source == "interpolated"
    assert [w["w"] for w in words] == ["Hello", "world"]
    assert abs(words[-1]["e"] - 4.0) < 1e-9
    assert "no longer reproduces" in caplog.text


def test_word_with_a_number_in_it_highlights_as_one_word():
    text = "Drink H2O now."
    nt = normalize(text)
    assert nt.text == "Drink H two O now."
    engine_words = []
    for i, w in enumerate(["Drink", "H", "two", "O", "now"]):
        at = nt.text.index(w)
        engine_words.append({"w": w, "s": float(i), "e": i + 1.0, "char_start": at, "char_end": at + len(w)})
    words = timings.map_words_to_source(engine_words, text, nt.text)
    assert [(w["w"], w["s"], w["e"]) for w in words] == [("Drink", 0.0, 1.0), ("H2O", 1.0, 4.0), ("now", 4.0, 5.0)]
