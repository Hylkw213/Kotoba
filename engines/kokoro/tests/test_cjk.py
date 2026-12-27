"""Where the words of Chinese and Japanese text stand in it. Without misaki,
its dictionaries or a model."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from kokoro import cjk  # noqa: E402


def test_every_word_gets_its_own_text():
    text = "他说：你好。"
    tokens = cjk.place([("他", "a"), ("说", "b"), ("：", ":"), ("你好", "c"), ("。", ".")], text)
    assert [t.text for t in tokens] == ["他", "说", "：", "你好", "。"]


def test_a_number_spelled_out_stands_for_its_digits():
    tokens = cjk.place([("在", "a"), ("一九", "b"), ("九九", "c"), ("年", "d"), ("买", "e")], "在1999年买")
    assert [(t.text, t.phonemes) for t in tokens] == [("在", "a"), ("1999", "b c"), ("年", "d"), ("买", "e")]


def test_a_word_from_further_on_is_not_taken_for_the_number_before_it():
    # "一" is also the last word: the spelled-out 1 must not take its place.
    tokens = cjk.place([("一", "x"), ("个", "y"), ("一", "z")], "1个一")
    assert [(t.text, t.phonemes) for t in tokens] == [("1", "x"), ("个", "y"), ("一", "z")]


def test_a_number_at_the_end():
    assert [t.text for t in cjk.place([("在", "a"), ("二", "b")], "在 2")] == ["在", "2"]


def test_marks_have_no_space_on_their_inside():
    tokens = [cjk.Token(w, p) for w, p in [("「", "“"), ("は", "ha"), ("」", "”"), ("と", "to"), ("。", ".")]]
    assert "".join(t.phonemes + t.whitespace for t in cjk._space(tokens)) == "“ha” to. "


def test_a_small_or_circled_digit_is_read_as_that_digit():
    chinese = cjk.Chinese.__new__(cjk.Chinese)  # without its dictionaries
    chinese._numbers = lambda text: text
    chinese._cut = list
    chinese._ipa = lambda word: f"<{word}>"
    chinese._mark = lambda mark: mark
    chinese._english = lambda word: word
    assert [(t.text, t.phonemes) for t in chinese("5m²。①")] == [
        ("5", "<五>"), ("m", "m"), ("²", "<二>"), ("。", "。"), ("①", "<一>"),
    ]
