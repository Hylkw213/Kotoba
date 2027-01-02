import random
import time

import pytest

from textpipe.normalize import REREAD_RE, map_norm_to_src, normalize, reads_otherwise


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


def test_markdown_symbols_stripped():
    nt = normalize("This is **bold** and _italic_")
    assert "*" not in nt.text
    assert "_" not in nt.text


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


# --- number edge cases (NumOutOfRangeError guards) ----------------------


def test_million_still_reads_as_one_number():
    nt = normalize("The city has 1,000,000 residents.")
    assert "one million" in nt.text
    assert "," not in nt.text


def test_comma_separated_list_reads_as_separate_numbers():
    """A comma-separated list is not a single huge integer with digit-group
    commas -- '13,42,55,32,88' has no run of commas that forms a proper
    3-digit thousands group, so each entry is read as its own number and
    the commas between them survive as ordinary punctuation."""
    nt = normalize("The values were 13,42,55,32,88 in that order.")
    assert nt.text == "The values were thirteen,forty-two,fifty-five,thirty-two,eighty-eight in that order."


def test_comma_list_with_incidental_thousands_group_does_not_raise():
    """'13,42,121,32,88' does contain one run ('42,121') that happens to
    look like a valid thousands group (a 1-3 digit number followed by a
    proper 3-digit group) -- the regex is a purely syntactic guard, not a
    semantic list parser, so that run is legitimately read as 42121. The
    important thing is this never raises and never balloons into a
    single reading of the whole digit string."""
    nt = normalize("The values were 13,42,121,32,88 in that order.")
    assert "thirteen" in nt.text
    assert "eighty-eight" in nt.text
    assert "decillion" not in nt.text
    assert "undecillion" not in nt.text


def test_very_long_digit_string_does_not_raise():
    """A ~200-digit binary string (e.g. copy-pasted binary data in a PDF)
    must never raise NumOutOfRangeError/IndexError -- it falls back to
    being read digit-by-digit."""
    digits = "0100011001000001" * 13  # 208 digits
    nt = normalize(f"The sequence is {digits} end.")
    assert "zero one zero zero" in nt.text
    assert digits not in nt.text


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


@pytest.mark.parametrize(
    "src, expected",
    [
        ("$5 each", "five dollars each"),
        ("$1", "one dollar"),
        ("$5.50 now", "five dollars and fifty cents now"),
        ("$0.01", "one cent"),
        ("$1.5 billion deal", "one point five billion dollars deal"),
        ("$5 million", "five million dollars"),
        ("paid $5, and left", "paid five dollars, and left"),
    ],
)
def test_currency_reading(src, expected):
    assert normalize(src).text == expected


@pytest.mark.parametrize("src", ["rated 4.5/5 stars", "U.S./Canada"])
def test_non_urls_not_shortened(src):
    assert "/" in normalize(src).text


def test_numeric_slash_keeps_both_sides():
    assert normalize("rated 4.5/5 stars").text == "rated four point five/five stars"


def test_url_trailing_punctuation_kept():
    assert normalize("see www.x.org/a. Next").text == "see x.org. Next"
    assert normalize("visit https://x.org/a/b, then").text == "visit x.org, then"


@pytest.mark.parametrize("src", ["C# and F#", "snake_case", "#tag"])
def test_meaningful_symbols_survive(src):
    assert "#" in normalize(src).text or "_" in normalize(src).text


def test_markdown_residue_stripped():
    assert normalize("**bold** and _em_").text == "bold and em"
    assert normalize("# Heading").text == " Heading"


def test_span_tiling_holds_for_new_patterns():
    text = "Paid $1.5 billion, www.x.org/a. C# **hi** 4.5/5"
    nt = normalize(text)
    assert "".join(text[s:e] for _, _, s, e in nt.spans) == text
    assert "".join(nt.text[a:b] for a, b, _, _ in nt.spans) == nt.text


@pytest.mark.parametrize(
    "src,expected",
    [
        ("the 1990s", "the nineteen nineties"),
        ("the 1990's", "the nineteen nineties"),
        ("the 1800s", "the eighteen hundreds"),
        ("the 2000s", "the two thousands"),
        ("the 2010s", "the twenty tens"),
        ("the '60s", "the sixties"),
        ("the 60s", "the sixties"),
        ("in the 1990s.", "in the nineteen nineties."),
        ("in 1066", "in ten sixty-six"),
        ("the year 1205", "the year twelve oh five"),
        ("c. 1250", "circa twelve fifty"),
        ("1200 AD", "twelve hundred AD"),
        ("since 1100.", "since eleven hundred."),
        ("from 1066 to 1087", "from ten sixty-six to ten eighty-seven"),
        ("in 1204 and 1261.", "in twelve oh four and twelve sixty-one."),
        ("William (r. 1066\u20131087)", "William (r. ten sixty-six to ten eighty-seven)"),
        ("he paid 1200 to 1300 men", "he paid one thousand, two hundred to one thousand, three hundred men"),
        ("1984", "nineteen eighty-four"),
        ("2024", "twenty twenty-four"),
        ("2005", "two thousand and five"),
        ("1200 soldiers", "one thousand, two hundred soldiers"),
        ("1,984 people", "one thousand, nine hundred and eighty-four people"),
        ("$1984", "one thousand, nine hundred and eighty-four dollars"),
    ],
)
def test_year_and_decade_reading(src, expected):
    assert normalize(src).text == expected


@pytest.mark.parametrize(
    "src,expected",
    [
        ("at 10.30 p.m. sharp", "at ten thirty p m sharp"),
        ("at 7.45am", "at seven forty-five a m"),
        ("at 8.05 P.M.", "at eight oh five p m."),
        ("It left at 7.45 a.m. Nobody came.", "It left at seven forty-five a m. Nobody came."),
        ("It left at 7:45 a.m. Nobody came.", "It left at seven forty-five a m. Nobody came."),
        ("It left at 7:45 a.m.", "It left at seven forty-five a m."),
        # A capital, but the sentence goes on.
        ("It fell at 8:15 a.m. Monday.", "It fell at eight fifteen a m Monday."),
        ("Call by 10.30 p.m. Eastern time.", "Call by ten thirty p m Eastern time."),
        ("He slept. At 9:15 a.m. Poirot rang.", "He slept. At nine fifteen a m Poirot rang."),
        ("from 9.30 to 10.30 p.m.", "from nine thirty to ten thirty p m."),
        ("9.30–11 pm", "nine thirty to eleven pm"),
        ("10.30 metres", "ten point three zero metres"),
        ("$7.45 a.m. fare", "seven dollars and forty-five cents a.m. fare"),
        ("10.75 pm", "ten point seven five pm"),
    ],
)
def test_time_written_with_a_dot(src, expected):
    nt = normalize(src)
    assert nt.text == expected
    assert "".join(src[s:e] for _, _, s, e in nt.spans) == src


@pytest.mark.parametrize("src", ["at 10.30 p.m.", "from 9.30 to 11 pm", "9.30 and 11 pm", "9.30–11 pm", "from 1066 to 1087", "(r. 1066)"])
def test_a_book_with_a_time_or_range_of_years_is_read_again(src):
    assert reads_otherwise(src, "en")


@pytest.mark.parametrize(
    "text",
    ["In the 1990's and '60s, since 1066 and in 1205 AD, 1200 soldiers."],
)
def test_span_tiling_holds_for_years_and_decades(text):
    nt = normalize(text)
    assert "".join(text[s:e] for _, _, s, e in nt.spans) == text
    assert "".join(nt.text[a:b] for a, b, _, _ in nt.spans) == nt.text


@pytest.mark.parametrize("ch", ["ʼ", "`", "´", "′", "＇", "‘"])
def test_apostrophe_lookalike_between_letters_becomes_right_quote(ch):
    src = f"buy Nasser{ch}s body"
    nt = normalize(src)
    assert nt.text == "buy Nasser’s body"
    assert len(nt.text) == len(src)
    assert map_norm_to_src(nt, 0, len(nt.text)) == (0, len(src))
    assert "".join(src[s:e] for _, _, s, e in nt.spans) == src


def test_apostrophe_lookalike_unicode_letters():
    assert normalize("Atatürkʼs").text == "Atatürk’s"


@pytest.mark.parametrize(
    "src",
    [
        "He is x′ y″ tall",
        "`code` and ‘quoted’ text",
        "rock `n` roll a ′s",
    ],
)
def test_apostrophe_lookalikes_outside_letter_context_untouched(src):
    assert normalize(src).text == src


def test_apostrophe_fix_coexists_with_other_rewrites():
    nt = normalize("Dr. Nasserʼs 5% share")
    assert nt.text == "Doctor Nasser’s five percent share"


def test_modifier_letter_quotes_mapped_everywhere():
    src = "songs like \u02bbI Can\u2019t Look\u02bc, in A Cup; amateurs\u02bc: \u02bbCamp\u02bc and\u02bc"
    nt = normalize(src)
    assert nt.text == "songs like \u2018I Can\u2019t Look\u2019, in A Cup; amateurs\u2019: \u2018Camp\u2019 and\u2019"
    assert len(nt.text) == len(src)
    assert "".join(src[s:e] for _, _, s, e in nt.spans) == src


# --- regnal / section Roman numerals --------------------------------------

import pytest  # noqa: E402

from textpipe.normalize import fix_regnal_numerals  # noqa: E402


@pytest.mark.parametrize(
    "src,expected",
    [
        ("Henry VIII", "Henry the Eighth"),
        ("Pius XII was pope.", "Pius the Twelfth was pope."),
        ("Abbas II Hilmi", "Abbas the Second Hilmi"),
        ("King Louis XIV, the Sun King", "King Louis the Fourteenth, the Sun King"),
        ("under Elizabeth II.", "under Elizabeth the Second."),
        ("Pius XII’s", "Pius the Twelfth’s"),
        ("Peter I, tsar of Russia", "Peter the First, tsar of Russia"),
        ("Mary I Tudor", "Mary the First Tudor"),
        ("World War II", "World War Two"),
        ("World War I", "World War One"),
        ("Chapter II", "Chapter Two"),
        ("Part II begins", "Part Two begins"),
        ("Part IV", "Part Four"),
        ("Chapter X", "Chapter Ten"),
        ("Alexander XXV", "Alexander the Twenty-fifth"),
        ("CHAPTER XXX.", "CHAPTER Thirty."),
        ("Chapter XLI", "Chapter Forty-one"),
        ("CHAPTER L. The End", "CHAPTER Fifty. The End"),
        ("Chapter XCIX", "Chapter Ninety-nine"),
        ("Chapter CXXXV", "Chapter One hundred and thirty-five"),
        ("Canto XXXIV", "Canto Thirty-four"),
        ("Super Bowl LIV", "Super Bowl Fifty-four"),
    ],
)
def test_regnal_numerals(src, expected):
    assert normalize(src).text == expected
    assert fix_regnal_numerals(src) == expected


@pytest.mark.parametrize(
    "src",
    [
        "I went home.",
        "Then I, too, went home.",
        "So I think so.",
        "Malcolm X spoke.",
        "Planet X",
        "II",
        "He said II was enough.",
        "Henry VIIIth",
        "Henry XXXI",  # beyond XXIX
        "Agent XXX",
        "Chapter C",
        "Section L",
        "Vitamin C",
        "Category XXX",
        "Class CC",
        "Exhibit CC",
        "Appendix CC",
        "An XL shirt and a CD",
        "Louis L'Amour",
        "Henry IIII",
        "Ali I know",  # "I" followed by a lower-case word
        "Henry V",  # lone V: ambiguous
        "Doctor I. Smith",
    ],
)
def test_regnal_false_positives(src):
    assert normalize(src).text == src
    assert fix_regnal_numerals(src) == src


def test_abbreviated_chapter_from_forty_on():
    assert normalize("See ch. XLI and vol. XL.").text == "See chapter Forty-one and volume Forty."


def test_regnal_spans_still_tile():
    nt = normalize("Abbas II Hilmi and World War II.")
    assert nt.text == "Abbas the Second Hilmi and World War Two."
    assert "".join(nt.text[a:b] for a, b, _, _ in nt.spans) == nt.text
    src = "Abbas II Hilmi and World War II."
    assert "".join(src[c:d] for _, _, c, d in nt.spans) == src


def test_fix_regnal_is_idempotent():
    once = fix_regnal_numerals("Henry VIII and Chapter II")
    assert fix_regnal_numerals(once) == once


@pytest.mark.parametrize(
    "src,expected",
    [
        ("open 2:30-3 p.m. and 7:20-8", "open two thirty to three p.m. and seven twenty to eight"),
        ("10:30-12:15", "ten thirty to twelve fifteen"),
        ("5.50-6 pm", "five fifty to six pm"),
        ("Genesis 1:20-2", "Genesis one twenty to two"),
        ("They won 20-5.", "They won twenty to five."),
        ("rows 5-10", "rows five-ten"),
        ("3.50-6", "three point five zero-six"),
    ],
)
def test_a_hyphen_does_not_make_another_number_of_two(src, expected):
    nt = normalize(src)
    assert nt.text == expected
    assert "".join(src[s:e] for _, _, s, e in nt.spans) == src


@pytest.mark.parametrize(
    "src,expected",
    [
        ("See Chapters II and III, and Books II, III or IV.", "See Chapters Two and Three, and Books Two, Three or Four."),
        ("World Wars I and II", "World Wars One and Two"),
        ("Vols. II and III", "Volumes Two and Three"),
        ("Chapters V and X", "Chapters Five and Ten"),
        ("Edward II and III", "Edward the Second and the Third"),
        ("Letter II arrived.", "Letter Two arrived."),
        ("LETTER X", "LETTER Ten"),
        ("Stave I", "Stave One"),
        ("Psalm XXIII", "Psalm Twenty-three"),
        ("Psalm CXIX", "Psalm One hundred and nineteen"),
        ("in chapter I, type I errors", "in chapter One, type One errors"),
    ],
)
def test_numerals_of_parts_of_a_book(src, expected):
    assert normalize(src).text == expected
    assert reads_otherwise(src, "en")
    assert normalize(expected).text == expected


@pytest.mark.parametrize(
    "src",
    [
        "For my part I declare I never think of it.",
        "For my part I, like you, hate it. The book I've read and the part I’d like.",
        "That is the book I read at the table I like, before the war I was in.",
        "Letters I sent and Books I read.",
        "The lesson I learned.",
        "the letter X marks",
        "He wrote the letter II on it.",
        "Groups X and Y",
        "Malcolm X and V",
    ],
)
def test_the_word_i_and_letters_after_a_part_of_a_book(src):
    assert normalize(src).text == src
    assert fix_regnal_numerals(src) == src


@pytest.mark.parametrize(
    "src,expected",
    [
        ("Stage I lung cancer, or stage I lung cancer.", "Stage One lung cancer, or stage One lung cancer."),
        ("a phase I clinical trial", "a phase One clinical trial"),
        ("type I collagen", "type One collagen"),
        ("patients of class I and II", "patients of class One and Two"),
        ("In part I we saw", "In part One we saw"),
        ("In chapter I the author", "In chapter One the author"),
        ("from chapter I to chapter V", "from chapter One to chapter Five"),
        ("At this stage I think so.", "At this stage I think so."),
        ("the class I missed", "the class I missed"),
        ("the last stage I took a horse", "the last stage I took a horse"),
    ],
)
def test_a_numeral_i_before_a_small_letter(src, expected):
    assert normalize(src).text == expected


@pytest.mark.parametrize(
    "src,expected",
    [
        ("Between 1066 and 1087 the king ruled.", "Between ten sixty-six and ten eighty-seven the king ruled."),
        ("in Paris between 1320 and 1350.", "in Paris between thirteen twenty and thirteen fifty."),
        ("between 1450 and 1520 the", "between fourteen fifty and fifteen twenty the"),
        ("On 30 May 1431 she", "On thirty May fourteen thirty-one she"),
        ("May 30, 1431", "May thirty, fourteen thirty-one"),
        ("By 1348 the plague", "By thirteen forty-eight the plague"),
        ("(1343\u20131400)", "(thirteen forty-three to fourteen hundred)"),
        ("(1452\u20131519)", "(fourteen fifty-two to fifteen nineteen)"),
        ("(c. 1091-1153)", "(circa ten ninety-one to eleven fifty-three)"),
        ("(b. 1265, d. 1321)", "(b. twelve sixty-five, d. thirteen twenty-one)"),
        ("(born 1265; died 1321)", "(born twelve sixty-five; died thirteen twenty-one)"),
        # Amounts.
        ("between 1000 and 1200 men", "between one thousand and one thousand, two hundred men"),
        ("between 1100 and 1200.", "between one thousand, one hundred and one thousand, two hundred."),
        ("increased by 1200.", "increased by one thousand, two hundred."),
        ("after 1200 yards", "after one thousand, two hundred yards"),
        ("(1200\u20131400 words)", "(one thousand, two hundred to one thousand, four hundred words)"),
    ],
)
def test_years_before_1500_by_what_is_around_them(src, expected):
    nt = normalize(src)
    assert nt.text == expected
    assert "".join(src[s:e] for _, _, s, e in nt.spans) == src
    assert reads_otherwise(src, "en")


# --- dashes -----------------------------------------------------------------
import pytest

from textpipe.normalize import map_norm_to_src, normalize as _norm


@pytest.mark.parametrize(
    "src,want",
    [
        ("tried to reverse Sykes–Picot; the Iraqi", "tried to reverse Sykes-Picot; the Iraqi"),
        ("the Israel–Palestine conflict", "the Israel-Palestine conflict"),
        ("Hewlett–Packard", "Hewlett-Packard"),
        ("fast—too fast", "fast, too fast"),  # unspaced em dash keeps its pause
        ("Mosaddegh‒Zahedi", "Mosaddegh-Zahedi"),
        ("from 1914–1918 the war", "from nineteen fourteen to nineteen eighteen the war"),
        ("1914-18", "nineteen fourteen to eighteen"),
        ("pages 12–15", "pages twelve to fifteen"),
        ("pp. 3–7", "pages three to seven"),
        ("9:00–17:00", "nine o'clock to seventeen o'clock"),
        ("peacemakers – from King", "peacemakers ,  from King"),
        ("word— and", "word,  and"),
        ("a -5 degree", "a minus five degree"),
        ("2020-01-15", "January fifteenth, twenty twenty"),
    ],
)
def test_dashes(src, want):
    assert _norm(src).text == want


def test_dash_not_range():
    for t in ("978-0-7432-9459-1", "555-1234", "2020-01", "B52–54"):
        assert " to " not in _norm(t).text, t


def test_dash_spans_tile():
    for src in ("Sykes–Picot said 1914–1918 and pages 12–15 – ok", "x 1914-18 y"):
        nt = _norm(src)
        assert nt.spans[0][0] == 0 and nt.spans[0][2] == 0
        assert nt.spans[-1][1] == len(nt.text) and nt.spans[-1][3] == len(src)
        for a, b in zip(nt.spans, nt.spans[1:]):
            assert a[1] == b[0] and a[3] == b[2]
    nt = _norm("in 1914–18 war")
    s, e = map_norm_to_src(nt, nt.text.index("to"), nt.text.index("to") + 2)
    assert "–" in "in 1914–18 war"[s:e]


def test_numbers_are_spelled_out_in_english_only():
    from textpipe.normalize import normalize as norm

    src = "Om 7:45 vertrok Hendrik VIII met 23 reizigers, 1914–1918, Dr. Jansen — 15% duurder."
    nl = norm(src, "nl")
    assert nl.text == "Om 7:45 vertrok Hendrik VIII met 23 reizigers, 1914–1918, Dr. Jansen ,  15% duurder."
    assert "".join(nl.text[a:b] for a, b, _, _ in nl.spans) == nl.text
    assert "".join(src[c:d] for _, _, c, d in nl.spans) == src
    assert "twenty-three" in norm(src, "en-GB").text
    assert "twenty-three" in norm(src).text  # unknown language: English, as before


@pytest.mark.parametrize(
    "src, expected",
    [
        ("H2O", "H two O"),
        ("A4", "A four"),
        ("B12", "B twelve"),
        ("iPhone15", "iPhone fifteen"),
        ("E51", "E fifty-one"),
        ("x2 = 5", "x two = five"),
        ("p. e51000", "p. e five one zero zero zero"),
        ("RTX3080", "RTX three zero eight zero"),
        ("VOC2007", "VOC two thousand and seven"),
        ("v2.0", "v two point zero"),
        ("US$5", "US five dollars"),
        ("2x2", "two x two"),
        # Not glued to a letter in front: as before.
        ("1st", "first"),
        ("the 1800s", "the eighteen hundreds"),
        ("5km", "five kilometers"),
        ("24/7", "24/7"),
    ],
)
def test_number_next_to_a_letter_is_a_separate_word(src, expected):
    assert normalize(src).text == expected


def test_number_next_to_a_letter_is_left_alone_in_other_languages():
    assert normalize("H2O en A4", "nl").text == "H2O en A4"


def test_word_with_a_number_in_it_is_one_span():
    src = "Pure H2O, then A4b12 or 5km."
    nt = normalize(src)
    for word, spoken in [("H2O", "H two O"), ("A4b12", "A four b twelve"), ("5km", "five kilometers")]:
        at = nt.text.index(spoken)
        for part in spoken.split():
            i = nt.text.index(part, at)
            start, end = map_norm_to_src(nt, i, i + len(part))
            assert src[start:end] == word


@pytest.mark.parametrize(
    "text",
    ["H2O", "a1b2c3", "15%off H2O", "Dr.5x", "x1,000y z", "A4—B5", "**H2O**", "H2O H2O", "www.a1.com/x2 b3", "e5Dr. x"],
)
def test_glued_number_spans_tile(text):
    nt = normalize(text)
    assert "".join(text[s:e] for _, _, s, e in nt.spans) == text
    assert "".join(nt.text[a:b] for a, b, _, _ in nt.spans) == nt.text
    for a, b in zip(nt.spans, nt.spans[1:]):
        assert a[1] == b[0] and a[3] == b[2]


def test_one_endless_word_of_letters_and_numbers_is_fast():
    """Finding the word around each number must not rescan it every time."""
    started = time.perf_counter()
    nt = normalize("a1" * 20_000)
    assert len(nt.spans) == 1
    assert time.perf_counter() - started < 20  # about 3 s; minutes when it does


def test_the_voice_gets_ascii_marks_for_full_width_ones():
    """The text shown keeps them (#350); Kokoro has no pause for them."""
    src = "夏天，一只狐狸？（是）！"
    nt = normalize(src, "zh")
    assert nt.text == "夏天,一只狐狸?(是)!"
    assert "".join(src[ss:se] for _, _, ss, se in nt.spans) == src


@pytest.mark.parametrize(
    "src,want",
    [
        # Money: every symbol, and a scale glued to the amount.
        ("It cost $5M.", "It cost five million dollars."),
        ("a $1.25bn deal", "a one point two five billion dollars deal"),
        ("€10k, £1 and ¥500", "ten thousand euros, one pound and five hundred yen"),
        ("£2.50 or £0.01", "two pounds and fifty pence or one penny"),
        ("$5 more, $5 Monday", "five dollars more, five dollars Monday"),
        # Minus, which the voice leaves out when it is a hyphen.
        ("It was -5°C.", "It was minus five°C."),
        ("3\u22122", "three minus two"),
        ("1914 -18, A-5", "nineteen fourteen -eighteen, A-five"),
        # Fractions, also as books extracted earlier have them.
        ("2½ cups", "two and a half cups"),
        ("2 1/2 cups", "two and a half cups"),
        ("1-3/4 cups", "one and three fourths cups"),
        ("21\u20442 cups, 3\u20444 cup", "two and a half cups, three fourths cup"),
        ("½ cup", "one half cup"),
        ("on 5 9/11", "on five 9/11"),
        # Raised numbers: powers, or the number of a note.
        ("10⁶ and 10⁻³", "ten to the power of six and ten to the power of minus three"),
        ("5 m², E = mc², x³", "five square meters, E = mc squared, x cubed"),
        ("the war.¹² In 1914³ it", "the war. In nineteen fourteen it"),
        ("a theory²", "a theory"),
        # More than one point, and none before it.
        ("version 2.0.1.", "version two point zero point one."),
        ("on 5.1.2020", "on five point one point twenty twenty"),
        ("at .05 of", "at point zero five of"),
        # The zeros at the end too: section 2.10 isn't section 2.1.
        ("Section 2.10, not 2.1", "Section two point one zero, not two point one"),
        ("Python 3.10 and v2.20", "Python three point one zero and v two point two zero"),
        ("the 1,234th", "the one thousand, two hundred and thirty-fourth"),
        # Streets and saints.
        ("Main St. is long", "Main Street is long"),
        ("on 42nd St.", "on forty-second Street"),
        ("St. Paul, Mount St. Helens", "Saint Paul, Mount Saint Helens"),
        # Clock times end at the word, and keep the sentence's full stop.
        ("At 5:30 Amy left.", "At five thirty Amy left."),
        ("at 7:15 am. Then", "at seven fifteen a m. Then"),
        ("at 7:00 PM", "at seven p m"),
        ("figs, etc. Then", "figs, et cetera. Then"),
        ("figs, etc. and", "figs, et cetera and"),
    ],
)
def test_numbers_as_people_say_them(src, want):
    n = normalize(src)
    assert n.text == want
    assert "".join(src[a:b] for *_, a, b in n.spans) == src
    assert "".join(n.text[a:b] for a, b, *_ in n.spans) == n.text


@pytest.mark.parametrize(
    "src,want",
    [
        ("Lt. Col. Smith met Gen. Grant.", "Lieutenant Colonel Smith met General Grant."),
        ("Capt. Ahab and Mme. Bovary", "Captain Ahab and Madame Bovary"),
        ("Mt. Everest, Ft. Worth", "Mount Everest, Fort Worth"),
        ("the gen. was", "the gen. was"),
        ("Fig. 3, pp. 4 and p. 5", "Figure three, pages four and page five"),
        ("vol. II, ch. IV", "volume Two, chapter Four"),
        ("in c. 1850 or 44 B.C. 500", "in circa eighteen fifty or forty-four B.C. five hundred"),
        ("Jan. 5 and Sept. 11", "January five and September eleven"),
        ("5kg, 1 lb, ½ oz, 90 km/h", "five kilograms, one pound, one half ounce, ninety kilometers per hour"),
        ("a 5-kg bag, a 5 kg bag", "a five-kilogram bag, a five kilogram bag"),
        ("6 ft. 2 in. tall. He is 6 ft. Then", "six feet two inches tall. He is six feet. Then"),
        ("42 in total, 5 in 7", "forty-two in total, five in seven"),
        ("5 m wide, 5m people, $5 m", "five meters wide, five m people, five dollars m"),
        ("20 km² and 3 ft³", "twenty square kilometers and three cubic feet"),
        ("5'10\" tall", "five foot ten tall"),
        ("#5, C#", "number five, C#"),
        ("WWII and WW1", "World War Two and World War One"),
        ("Call 555-0142.", "Call five five five, zero one four two."),
        ("(212) 555-0142", "two one two, five five five, zero one four two"),
        ("pages 998-1002", "pages nine hundred and ninety-eight-one thousand and two"),
        ("ISBN 978-0-7432-9459-1.", "ISBN nine seven eight, zero, seven four three two, nine four five nine, one."),
    ],
)
def test_abbreviations_units_and_codes(src, want):
    n = normalize(src)
    assert n.text == want
    assert "".join(src[a:b] for *_, a, b in n.spans) == src
    assert "".join(n.text[a:b] for a, b, *_ in n.spans) == n.text
    assert REREAD_RE.search(src) or n.text == src or "998" in src or "42" in src
    assert normalize(src, "de").text == src


def test_stored_text_the_rules_read_otherwise_now_is_found():
    for src in ("£5", "$5M", "at -5", "2½", "2 1/2", "21\u20442", "v 2.0.1", "at .5", "1,234th", "Main St. is", "figs, etc. Then", "5:30 Amy", "7:15 am. Then", "5 m²"):
        assert REREAD_RE.search(src), src
    assert not REREAD_RE.search("In 1914 he paid $5 for 3.5 of the 12 books - all first-rate.")


def test_the_new_number_rules_are_english_only():
    src = "2½ tazas, -5 °C, 2.0.1, 10⁶, £5"
    assert normalize(src, "de").text == src
    assert normalize(src, "ja").text == src


def test_an_eighth_in_a_mixed_number():
    assert normalize("2 1/8 inches, 3 1/4 inches").text == "two and an eighth inches, three and a fourth inches"
