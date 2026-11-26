import pytest

from textpipe.sentences import get_backend, split_sentences


def _spans_text(text, spans):
    return [text[s:e] for s, e in spans]


def test_empty_text_returns_no_sentences():
    assert split_sentences("") == []
    assert split_sentences("   ") == []


def test_basic_two_sentences():
    text = "This is one sentence. This is another one."
    spans = split_sentences(text)
    assert len(spans) == 2
    pieces = _spans_text(text, spans)
    assert pieces[0].strip() == "This is one sentence."
    assert pieces[1].strip() == "This is another one."


def test_spans_are_valid_offsets():
    text = "Sentence one. Sentence two! Sentence three?"
    spans = split_sentences(text)
    for s, e in spans:
        assert 0 <= s < e <= len(text)
    # monotonic, non-overlapping
    for (s1, e1), (s2, e2) in zip(spans, spans[1:]):
        assert e1 <= s2


@pytest.mark.parametrize(
    "text",
    [
        "Dr. Smith arrived early.",
        "She lives in the U.S. now.",
        "The value of pi is about 3.14 in most textbooks.",
        "Please read the manual, e.g. chapter three, before continuing.",
    ],
)
def test_does_not_split_inside_abbreviations(text):
    spans = split_sentences(text)
    assert len(spans) == 1, f"expected a single sentence for {text!r}, got {spans}"


def test_does_split_between_real_sentences_after_abbreviation():
    text = "Dr. Smith arrived early. He was pleased."
    spans = split_sentences(text)
    assert len(spans) == 2


def test_backend_is_one_of_expected():
    assert get_backend() in ("wtpsplit", "punkt")


@pytest.mark.parametrize("text", ["�", "\x01", "​", "\x01 \x01"])
def test_text_without_any_token_does_not_crash(text):
    """Blocks made only of characters the model's tokenizer drops (unmapped
    PDF glyphs, zero-width spaces) must not fail the whole import."""
    for s, e in split_sentences(text):
        assert 0 <= s < e <= len(text)


def test_ellipsis_glued_to_capital_is_a_boundary():
    from textpipe.sentences import split_sentences

    text = "He waited for years and years...It was a strange idea. Then he left…Nobody noticed."
    spans = split_sentences(text)
    pieces = [text[s:e] for s, e in spans]
    assert "He waited for years and years..." in pieces
    assert any(p.startswith("It was a strange idea") for p in pieces)
    assert any(p.startswith("Nobody noticed") for p in pieces)
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))
    assert "".join(pieces).replace(" ", "") == text.replace(" ", "")
