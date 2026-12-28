import importlib.util
import time
from pathlib import Path

import pytest

from textpipe import clean


def test_nfkc_ligatures():
    assert clean.nfkc("ﬁle") == "file"  # ﬁle -> file
    assert clean.nfkc("ﬂow") == "flow"  # ﬂow -> flow


def test_strip_soft_hyphens():
    assert clean.strip_soft_hyphens("hy­phen") == "hyphen"


def test_dehyphenate_line_wrap():
    assert clean.dehyphenate_join("This is a para-", "graph about things.") == (
        "This is a paragraph about things."
    )


def test_dehyphenate_keeps_compound_hyphen():
    assert clean.dehyphenate_join("She was self-", "aware of the risk.") == (
        "She was self-aware of the risk."
    )
    assert clean.dehyphenate_join("It was a well-", "known fact.") == (
        "It was a well-known fact."
    )


def test_dehyphenate_only_when_next_starts_lowercase():
    # capitalized next word after a trailing hyphen: likely a real dash use,
    # not a line-wrap break -> don't silently glue words together
    result = clean.dehyphenate_join("End of chapter-", "Chapter Two begins.")
    assert result == "End of chapter- Chapter Two begins."


def test_join_lines_paragraph():
    lines = ["This is line one", "continuing on line two."]
    assert clean.join_lines(lines) == "This is line one continuing on line two."


def test_strip_bracket_citations():
    assert clean.clean_box_text(["A claim [12] and another [3-5]."]) == "A claim and another."
    assert clean.clean_box_text(["Multiple refs [3, 5, 9] here."]) == "Multiple refs here."


def test_strip_author_year_citations():
    text = "This was shown (Smith et al., 2020) to be true (Jones, 2019)."
    result = clean.clean_box_text([text])
    assert "Smith" not in result
    assert "Jones" not in result
    assert "2020" not in result


def test_nfkc_keeps_fractions_and_raised_numbers():
    assert clean.nfkc("2½ cups, 10⁶ and 5 m²; ﬁve H₂O") == "2½ cups, 10⁶ and 5 m²; five H2O"
    assert clean.nfkc("２½，です") == "2½，です"


def test_invisible_characters_are_taken_out():
    line = "zero\u200bwidth, joi\u2060ner\ufeff, soft\u00adly"
    assert clean.clean_box_text([line]) == "zerowidth, joiner, softly"
    assert clean.move_ranges(line, "zerowidth, joiner, softly", [(12, 19, "i")]) == [(11, 17, "i")]


def test_strip_superscript_markers():
    from textpipe.extract import SUPERSCRIPT_END, SUPERSCRIPT_START

    text = f"A claim{SUPERSCRIPT_START}12{SUPERSCRIPT_END} needing support."
    assert clean.strip_superscript_markers(text) == "A claim needing support."


def test_strip_urls():
    text = "See https://example.com/path?x=1 for details."
    assert "https://" not in clean.clean_box_text([text])


def test_should_stitch_cross_page():
    assert clean.should_stitch("the last word of the page was", "continued here.") is True
    assert clean.should_stitch("This sentence ends properly.", "A new one starts.") is False
    assert clean.should_stitch("Trailing text without end", "Capitalized Start") is False


def test_stitch_joins_with_single_space():
    assert clean.stitch("first part", "second part.") == "first part second part."


def test_stitch_joins_a_word_hyphenated_at_the_page_break():
    """Same rule as a word hyphenated at a line wrap (dehyphenate_join)."""
    assert clean.stitch("the creature was named the hydra-", "ulic, and it") == "the creature was named the hydraulic, and it"
    assert clean.stitch("he was very self-", "aware by then") == "he was very self-aware by then"
    assert clean.stitch("it was late --", "and dark") == "it was late -- and dark"


def test_clean_box_text_full_pipeline():
    lines = ["This para-", "graph has a citation [1] and a URL https://x.com/y."]
    result = clean.clean_box_text(lines)
    assert "paragraph" in result
    assert "[1]" not in result
    assert "https://" not in result


def test_strip_urls_keeps_trailing_punctuation():
    assert clean.clean_box_text(["See https://x.org/a. Next"]) == "See . Next"
    assert clean.clean_box_text(["(see https://x.org/a), ok"]) == "(see ), ok"
    assert clean.clean_box_text(["go https://x.org/a?q=1;"]) == "go ;"


@pytest.mark.parametrize(
    "before, after, expected",
    [
        ("pre-", "dicts", "predicts"),
        ("re-", "gression", "regression"),
        ("pro-", "duce", "produce"),
        ("re-", "sponsible", "responsible"),
        ("un-", "like", "unlike"),
        ("inter-", "act", "interact"),
        ("multi-", "ple", "multiple"),
        ("Inter-", "national", "International"),
        ("detec-", "tors", "detectors"),
        # Not in the word list, and "ponentiate" is no word: one word cut in two.
        ("ex-", "ponentiate", "exponentiate"),
        ("self-", "aware", "self-aware"),
        ("non-", "maximal", "non-maximal"),
        ("co-", "adaptation", "co-adaptation"),
        ("multi-", "part", "multi-part"),
        ("ex-", "wife's", "ex-wife's"),
    ],
)
def test_dehyphenate_decides_per_word(before, after, expected):
    assert clean.dehyphenate_join(before, after) == expected
    assert clean.dehyphenate_join(f"It was “{before}", f"{after}” again.") == f"It was “{expected}” again."


def test_dehyphenate_follows_the_documents_own_spelling():
    counts = clean.count_words(["A pre-trained model, and real-time video.", "The nonmaximal one."])
    assert clean.dehyphenate_join("pre-", "trained", counts) == "pre-trained"
    assert clean.dehyphenate_join("Real-", "time", counts) == "Real-time"
    assert clean.dehyphenate_join("non-", "maximal", counts) == "nonmaximal"
    # Without that evidence: the word list and prefix rules.
    assert clean.dehyphenate_join("pre-", "trained") == "pretrained"


def test_dehyphenate_word_written_both_ways_follows_the_more_common_form():
    often_one_word = clean.count_words(["pretrained pretrained pre-trained"])
    assert clean.dehyphenate_join("pre-", "trained", often_one_word) == "pretrained"
    often_hyphenated = clean.count_words(["pretrained pre-trained pre-trained"])
    assert clean.dehyphenate_join("pre-", "trained", often_hyphenated) == "pre-trained"
    # As often one way as the other: no evidence, so the later steps decide.
    tie = clean.count_words(["selfaware self-aware"])
    assert clean.dehyphenate_join("self-", "aware", tie) == "self-aware"


def test_dehyphenate_document_spelling_works_for_other_languages():
    counts = clean.count_words(["Das E-Mail-Konto und die Überprüfung."])
    assert clean.dehyphenate_join("E-Mail-", "konto", counts) == "E-Mail-konto"
    assert clean.dehyphenate_join("Über-", "prüfung", counts) == "Überprüfung"


def test_count_words_ignores_words_cut_at_a_line_end():
    counts = clean.count_words(["The model pre-", "dicts boxes.", "It predicts."])
    assert counts["predicts"] == 1
    assert "pre" not in counts and "dicts" not in counts
    assert counts["boxes"] == 1


def test_stitch_uses_the_documents_own_spelling():
    counts = clean.count_words(["pre-trained"])
    assert clean.stitch("a pre-", "trained model", counts) == "a pre-trained model"


def test_english_words_match_the_engines_dictionary():
    """The list is generated; the dictionary it comes from lives elsewhere."""
    script = Path(__file__).resolve().parents[3] / "scripts" / "gen_english_words.py"
    spec = importlib.util.spec_from_file_location("gen_english_words", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert clean._english_words() == frozenset(module.words())


def test_endless_words_are_fast():
    started = time.perf_counter()
    for text in ("a" * 100_000, "a-" * 50_000):
        clean.count_words([text])
        clean.dehyphenate_join(text + "b-", "c")
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("progression of the disease [3], [4].", "progression of the disease."),
        ("strategies are essential [1]–[3].", "strategies are essential."),
        ("based on [5], [6] patients", "based on patients"),
        ("openCHA [5], an open-source agent", "openCHA, an open-source agent"),
        ("as shown in [3], [4], and [5].", "as shown in."),
        ("a report (Smith, 2020); (Jones & Lee, 2021a), individuals", "a report, individuals"),
        ("glued [3]word and [4](so)", "glued word and (so)"),
    ],
)
def test_citations_take_their_separators_along(text, expected):
    assert clean.clean_box_text([text]) == expected
    assert clean._clean_with_origins(text)[0] == expected


def test_full_width_punctuation_stays_in_chinese_and_japanese():
    assert clean.nfkc("夏天，一只？（是）！：；") == "夏天，一只？（是）！：；"
    assert clean.nfkc("ＡＢ１２％，です") == "AB12%，です"
    assert clean.nfkc("？") == "？"
    assert clean.nfkc("Hello，you？") == "Hello,you?"
    line = "ﬁＡ夏，天？"
    text, origins = clean._clean_with_origins(line)
    assert text == clean.clean_box_text([line]) == "fiA夏，天？"
    assert origins == [0, 0, 1, 2, 3, 4, 5]


def test_japanese_lines_and_pages_are_joined_without_a_space():
    assert clean.join_lines(["言葉は難", "しい、と", "母は言った。"]) == "言葉は難しい、と母は言った。"
    assert clean.join_lines(["この本の", "title は"]) == "この本の title は"
    assert clean.join_lines(["한국어", "문장"]) == "한국어 문장"
    # Over a page break too, unless the sentence is over.
    assert clean.should_stitch("その本はとても", "面白かった。")
    assert clean.stitch("その本はとても", "面白かった。") == "その本はとても面白かった。"
    assert not clean.should_stitch("その本は面白かった。", "次の日、")
    assert not clean.should_stitch("Chapter", "面白かった。")


def test_a_door_in_japanese_is_not_the_chinese_one():
    assert clean.nfkc("井\u2f3eの音") == "井戸の音"
    assert clean.nfkc("門\u2f3e") == "門戶"
