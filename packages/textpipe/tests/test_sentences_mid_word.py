"""The sentence splitter never ends a sentence inside a word (chaos finding F-12)."""

from __future__ import annotations

from textpipe import sentences
from textpipe.sentences import split_sentences


def test_a_sentence_never_ends_inside_a_word():
    # Project Gutenberg #40212: wtpsplit cut "tipstaff" into "tips" | "taff"
    text = "To Thomas Gibbons, gentleman, my tipstaff, or any other tipstaff of his Majesty's Court of King's Bench,"
    spans = split_sentences(text)
    for (_, end), (start, _) in zip(spans, spans[1:]):
        assert not (end == start and text[end - 1].isalnum() and text[start].isalnum()), (text[:end], text[start:])


def test_mid_word_cuts_from_the_backend_are_joined(monkeypatch):
    text = "My tipstaff came. He left."
    cut = text.index("taff")
    monkeypatch.setattr(sentences, "_split_backend", lambda t: [(0, cut), (cut, 17), (18, len(text))])
    assert split_sentences(text) == [(0, 17), (18, len(text))]


def test_real_cuts_are_kept(monkeypatch):
    # "Done.Next" abuts but has a non-alphanumeric on one side: a real cut
    text = "Done.Next one."
    monkeypatch.setattr(sentences, "_split_backend", lambda t: [(0, 5), (5, len(text))])
    assert split_sentences(text) == [(0, 5), (5, len(text))]


def test_cuts_between_letters_stay_in_scripts_without_spaces(monkeypatch):
    text = "สวัสดีครับผมชื่อสมชาย"
    monkeypatch.setattr(sentences, "_split_backend", lambda t: [(0, 10), (10, len(text))])
    assert split_sentences(text) == [(0, 10), (10, len(text))]
