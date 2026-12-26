"""Chinese and Japanese text: no spaces between words or sentences."""

from __future__ import annotations

import pytest

from textpipe.chunk import chunk_block, split_long_text
from textpipe.language import count_words, is_cjk
from textpipe.sentences import _brackets_with_their_sentence, _split_at_full_stops, split_sentences
from textpipe.types import Block, PipelineOptions, Sentence

ZH = "第二天早上，他起得很早。外面下着大雨！你要去哪里？他没有回答，只是慢慢地走了出去。"
JA = "私は東京へ行った。「ちょっと待って！」と彼女が言った。空は青かった。"


def _block(text: str, spans: list[tuple[int, int]]) -> Block:
    sentences = [Sentence(id=f"b0:s{i}", block_id="b0", char_start=s, char_end=e) for i, (s, e) in enumerate(spans)]
    return Block(id="b0", kind="text", chapter_id="ch-0", page=0, text=text, html=None, char_start=0, char_end=len(text), sentences=sentences)


@pytest.mark.parametrize("text", [ZH, JA])
def test_sentences_end_at_the_full_stops(text):
    parts = [text[s:e] for s, e in split_sentences(text)]
    assert "".join(parts) == text
    assert len(parts) >= 3
    assert all(p[-1] in "。！？」" for p in parts)


def test_a_bracket_stays_with_its_sentence():
    text = "行った。「待って！」と言った。"
    assert _brackets_with_their_sentence(text, [(0, 5), (5, 15)]) == [(0, 4), (4, 15)]
    assert _brackets_with_their_sentence(text, [(0, 9), (9, 15)]) == [(0, 10), (10, 15)]


@pytest.mark.parametrize("text", [ZH, JA])
def test_chunks_are_the_book_s_own_text(text):
    text = text * 12
    chunks = chunk_block(text, _block(text, split_sentences(text)), PipelineOptions(), "zh")
    assert len(chunks) > 1
    for c in chunks:
        assert c.text == text[c.char_start : c.char_end]
        assert len(c.text) <= 120


def test_a_long_sentence_is_cut_at_its_commas():
    text = "他走了很长的路，" * 40
    for s, e in split_long_text(text, 120):
        assert text[s:e].endswith("，")


def test_words_without_spaces_are_counted_by_the_time_they_take():
    assert count_words("one two three") == 3
    assert count_words("中文" * 115) == 100
    assert count_words("He said 你好 twice") == 5 - 1
    assert is_cjk(JA) and not is_cjk("He said 你好 twice")


def test_every_chinese_full_stop_ends_a_sentence():
    text = "1. 子曰:「學而時習之,不亦說乎?有朋自遠方來,不亦樂乎?人不知而不慍,不亦君子乎?」"
    assert [text[s:e] for s, e in _split_at_full_stops(text, [(0, len(text))])] == [
        "1. 子曰:「學而時習之,不亦說乎?", "有朋自遠方來,不亦樂乎?", "人不知而不慍,不亦君子乎?」",
    ]
    text = "“好。”他說。真的嗎？！"
    assert [text[s:e] for s, e in _split_at_full_stops(text, [(0, len(text))])] == ["“好。”", "他說。", "真的嗎？！"]


def test_a_japanese_quotation_stays_in_its_sentence():
    text = "「行った。」と言った。空は青い！ とても。"
    assert [text[s:e] for s, e in _split_at_full_stops(text, [(0, len(text))])] == ["「行った。」と言った。", "空は青い！ とても。"]
    assert _split_at_full_stops("Is it 3.5? Yes.", [(0, 15)]) == [(0, 15)]
