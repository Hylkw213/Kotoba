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
    assert clean.strip_citations("A claim [12] and another [3-5].") == "A claim  and another ."
    assert clean.strip_citations("Multiple refs [3, 5, 9] here.") == "Multiple refs  here."


def test_strip_author_year_citations():
    text = "This was shown (Smith et al., 2020) to be true (Jones, 2019)."
    result = clean.strip_citations(text)
    assert "Smith" not in result
    assert "Jones" not in result
    assert "2020" not in result


def test_strip_superscript_markers():
    from textpipe.extract import SUPERSCRIPT_END, SUPERSCRIPT_START

    text = f"A claim{SUPERSCRIPT_START}12{SUPERSCRIPT_END} needing support."
    assert clean.strip_superscript_markers(text) == "A claim needing support."


def test_strip_urls():
    text = "See https://example.com/path?x=1 for details."
    assert "https://" not in clean.strip_urls(text)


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
    assert clean.strip_urls("See https://x.org/a. Next") == "See . Next"
    assert clean.strip_urls("(see https://x.org/a), ok") == "(see ), ok"
    assert clean.strip_urls("go https://x.org/a?q=1;") == "go ;"
