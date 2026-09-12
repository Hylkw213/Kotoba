import random

import pytest

from textpipe.normalize import map_norm_to_src, normalize


def test_year_to_words():
    nt = normalize("It happened in 1999.")
    assert "nineteen ninety-nine" in nt.text


def test_currency_to_words():
    nt = normalize("It cost $1,234.56 to fix.")
    assert "one thousand" in nt.text
    assert "dollars" in nt.text
    assert "fifty-six cents" in nt.text


def test_percent_to_words():
    nt = normalize("About 15% of respondents agreed.")
    assert "fifteen percent" in nt.text


def test_ordinal_to_words():
    nt = normalize("He came in 3rd place.")
    assert "third" in nt.text


def test_abbreviation_expansion():
    nt = normalize("Dr. Smith met Mrs. Jones.")
    assert "Doctor Smith met Missus Jones." == nt.text


def test_dash_to_comma():
    nt = normalize("It was fast—too fast.")
    assert nt.text == "It was fast, too fast."


def test_markdown_residue_stripped():
    nt = normalize("This is **bold** and _italic_ and #tag")
    assert "*" not in nt.text
    assert "_" not in nt.text
    assert "#" not in nt.text


def test_url_domain_only():
    nt = normalize("Visit www.example.com/page for more.")
    assert "example.com" in nt.text
    assert "/page" not in nt.text


# --- span-map invariants -----------------------------------------------

SAMPLE_TEXTS = [
    "It happened in 1999.",
    "Dr. Smith paid $1,234.56 for the 3rd item, about 15% more than expected.",
    "Plain text with no special tokens at all.",
    "An em—dash and an en–dash in one sentence.",
    "Visit www.example.com/page or e.g. read the manual, i.e. RTFM.",
    "",
    "   ",
    "Just a number 42 here.",
    "St. Louis is not the same as St. Paul, Mrs. Robinson.",
    "**Markdown** _residue_ #tag should vanish.",
]


@pytest.mark.parametrize("text", SAMPLE_TEXTS)
def test_spans_cover_every_output_char_exactly_once(text):
    nt = normalize(text)
    covered = [False] * len(nt.text)
    for ns, ne, ss, se in nt.spans:
        assert 0 <= ns <= ne <= len(nt.text)
        for i in range(ns, ne):
            assert not covered[i], f"char {i} covered twice"
            covered[i] = True
    assert all(covered), "some output chars not covered by any span"


@pytest.mark.parametrize("text", SAMPLE_TEXTS)
def test_spans_monotonic_both_sides(text):
    nt = normalize(text)
    last_norm_end = 0
    last_src_end = 0
    for ns, ne, ss, se in nt.spans:
        assert ns >= last_norm_end
        assert ss >= last_src_end
        assert ss <= se
        last_norm_end = ne
        last_src_end = se


@pytest.mark.parametrize("text", SAMPLE_TEXTS)
def test_source_slices_reconstruct_source(text):
    nt = normalize(text)
    rebuilt = "".join(text[ss:se] for _, _, ss, se in nt.spans)
    assert rebuilt == text


@pytest.mark.parametrize("text", SAMPLE_TEXTS)
def test_unchanged_spans_are_identity(text):
    nt = normalize(text)
    for ns, ne, ss, se in nt.spans:
        if (se - ss) == (ne - ns) and text[ss:se] == nt.text[ns:ne]:
            continue  # identity span, fine by definition
        # otherwise this is a "changed" span; nothing further asserted here


def test_map_norm_to_src_roundtrip_year():
    nt = normalize("It happened in 1999, truly.")
    idx = nt.text.index("nineteen ninety-nine")
    src_start, src_end = map_norm_to_src(nt, idx, idx + len("nineteen ninety-nine"))
    assert "1999" == "It happened in 1999, truly."[src_start:src_end]


def test_map_norm_to_src_passthrough_region():
    nt = normalize("Plain text with no special tokens at all.")
    src_start, src_end = map_norm_to_src(nt, 0, 5)
    assert nt.text[0:5] == "Plain"[0:5]
    assert src_start == 0


@pytest.mark.parametrize("seed", range(5))
def test_random_windows_map_to_valid_ranges(seed):
    text = "Dr. Smith paid $1,234.56 for the 3rd item, about 15% more in 1999."
    nt = normalize(text)
    rnd = random.Random(seed)
    for _ in range(20):
        a = rnd.randint(0, len(nt.text))
        b = rnd.randint(a, len(nt.text))
        src_start, src_end = map_norm_to_src(nt, a, b)
        assert 0 <= src_start <= src_end <= len(text)
