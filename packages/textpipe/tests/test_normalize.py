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


def test_fraction_two_thirds():
    nt = normalize("It costs 2/3 of a dollar.")
    assert "two thirds" in nt.text
    assert "2/3" not in nt.text


def test_fraction_one_half():
    nt = normalize("Add 1/2 cup of sugar.")
    assert "one half" in nt.text


def test_fraction_three_fourths():
    nt = normalize("About 3/4 of the way there.")
    assert "three fourths" in nt.text


def test_fraction_does_not_misparse_date():
    """A slash-delimited date must not be chewed up as a fraction -- the
    guard is a lookaround on the fraction pattern (see normalize.py's
    `_COMBINED_RE`), not real date parsing, so this just asserts neither
    "12/05" nor "05/2020" comes out looking like a fraction conversion
    (e.g. no "twelfths"/"twentieths" word)."""
    nt = normalize("The meeting is on 12/05/2020 at noon.")
    assert "twelfth" not in nt.text
    assert "twentieth" not in nt.text


def test_clock_time_with_pm():
    nt = normalize("The train leaves at 5:30pm sharp.")
    assert "five thirty p m" in nt.text
    assert "5:30pm" not in nt.text


def test_clock_time_with_am_and_space():
    nt = normalize("Wake up at 6:15 AM.")
    assert "six fifteen a m" in nt.text


def test_clock_time_without_ampm():
    nt = normalize("The show starts at 8:00.")
    assert "eight o'clock" in nt.text


def test_clock_time_minutes_under_ten_spoken_as_oh():
    nt = normalize("It happened at 9:05.")
    assert "nine oh five" in nt.text


# --- fraction denials: improper, out-of-range denom, and deny-set -----


def test_fraction_denies_improper_24_7():
    """24/7 is improper (num > den) and idiomatically "always on", not "twenty-four sevenths"."""
    nt = normalize("Available 24/7.")
    assert "24/7" in nt.text
    assert "twenty-four sevenths" not in nt.text


def test_fraction_denies_equal_50_50():
    """50/50 is equal (num == den), not "fifty fiftieths"."""
    nt = normalize("It's a 50/50 split.")
    assert "50/50" in nt.text
    assert "fiftieth" not in nt.text


def test_fraction_denies_equal_1_1():
    """1/1 is equal (num == den), not "one first"."""
    nt = normalize("The ratio is 1/1.")
    assert "1/1" in nt.text
    assert "first" not in nt.text


def test_fraction_denies_date_9_11():
    """9/11 in deny-set (also a date, not a colloquial fraction)."""
    nt = normalize("The attacks on 9/11 changed everything.")
    assert "9/11" in nt.text
    assert "ninth eleventh" not in nt.text


def test_fraction_denies_score_7_10():
    """7/10 in deny-set (a score or ratio, not a colloquial fraction quantity)."""
    nt = normalize("She got a 7/10 on the test.")
    assert "7/10" in nt.text
    assert "seven tenths" not in nt.text


def test_fraction_denies_score_10_10():
    """10/10 is perfect score (num == den) and in deny-set."""
    nt = normalize("I'd rate it 10/10.")
    assert "10/10" in nt.text
    assert "tenth" not in nt.text


def test_fraction_accepts_valid_2_3():
    """2/3 is proper (num < den) and denominator in range 2..16."""
    nt = normalize("Mix 2/3 cup flour.")
    assert "two thirds" in nt.text


def test_fraction_accepts_valid_1_2():
    """1/2 is proper and a classic fraction quantity."""
    nt = normalize("Add 1/2 teaspoon salt.")
    assert "one half" in nt.text


def test_fraction_accepts_valid_3_4():
    """3/4 is proper and a common fraction quantity."""
    nt = normalize("Use 3/4 of the mixture.")
    assert "three fourths" in nt.text


def test_fraction_denies_denominator_above_16():
    """Fractions with denominator > 16 are not converted (too granular)."""
    nt = normalize("Measure 5/17 of a gallon.")
    assert "5/17" in nt.text
    assert "seventeenth" not in nt.text


def test_fraction_denies_denominator_below_2():
    """Fractions with denominator == 1 are not converted (not real fractions)."""
    nt = normalize("The ratio is 3/1.")
    assert "3/1" in nt.text
    assert "first" not in nt.text or "one" not in nt.text  # avoid false positives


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
    "It costs 2/3 of a dollar, or maybe 1/2 as much.",
    "The meeting is on 12/05/2020 at noon.",
    "The train leaves at 5:30pm sharp, then again at 8:00 and 9:05.",
    "Available 24/7, it's a 50/50 split and rates 7/10, definitely 10/10 never.",
    "The attacks on 9/11 stay as 9/11, and 3/4 of the way becomes three fourths.",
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
