"""Text normalization for TTS input, with a source-char span map.

Handles (in priority order, since regex alternation picks the first
matching alternative at a given start position, not the longest):
bare/``www.`` URLs -> domain only, currency (``$1,234.56``, ``$5 million``), percentages
(``15%``), ordinals (``3rd``), 4-digit years (``1999``; 1000-1499 only with context
like ``in 1066``), decades (``1990s``, ``'60s``), simple fractions
(``2/3`` -> "two thirds", ``1/2`` -> "one half" -- guarded against
matching either half of a slash-delimited date like ``12/05/2020``, which
is left untouched), clock times (``5:30pm`` -> "five thirty p m"), other
numbers, an abbreviation dictionary (``Dr.``, ``Mr.``, ``e.g.``, ...),
regnal Roman numerals (``Henry VIII`` -> "Henry the Eighth", ``World War II``
-> "World War Two"), em/en dashes -> ``", "``, and stray markdown residue (``*_#``).

Numbers, money, times, years, the abbreviations and Roman numerals are
spelled out in English, so they are rewritten only for English text (or
text of unknown language): ``normalize(text, language)`` leaves them as
written for any other language, and the voice model reads them in that
language, but for what it gets wrong in Spanish, French, Italian and
Portuguese (`normalize_romance.py`). URLs, dashes and markdown residue are handled for every language.

``normalize(text) -> NormalizedText`` returns the normalized text plus a
list of ``(norm_start, norm_end, src_start, src_end)`` spans that fully
tile *both* sides: concatenating ``text[src_start:src_end]`` for every
span (in order) reconstructs ``text`` exactly, and concatenating
``result.text[norm_start:norm_end]`` for every span reconstructs
``result.text`` exactly. For untouched passthrough regions,
``result.text[norm_start:norm_end] == text[src_start:src_end]``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import lru_cache
from typing import Any, cast

import inflect
from num2words import num2words

from . import normalize_romance
from .types import NormalizedText

_INFLECT = inflect.engine()

_ABBREVIATIONS: dict[str, str] = {
    "Dr.": "Doctor",
    "Mr.": "Mister",
    "Mrs.": "Missus",
    "Ms.": "Miss",
    "Prof.": "Professor",
    "St.": "Saint",
    "Jr.": "Junior",
    "Sr.": "Senior",
    "vs.": "versus",
    "etc.": "et cetera",
    "e.g.": "for example",
    "i.e.": "that is",
}

_ABBREV_ALT = "|".join(re.escape(k) for k in sorted(_ABBREVIATIONS, key=len, reverse=True))

_SCALE_ALT = "thousand|million|billion|trillion"
# Glued to an amount: "$5M", "£2.5bn", "€10k".
_SCALE_LETTERS = {"k": "thousand", "m": "million", "mn": "million", "b": "billion", "bn": "billion", "tn": "trillion"}
_SCALE_LETTER_ALT = r"(?:[kKmMbB]|[mbt]n|BN|MN|TN)(?!\w)"

# Symbol -> (one, more, one of its hundredth part, more).
_CURRENCIES = {
    "$": ("dollar", "dollars", "cent", "cents"),
    "£": ("pound", "pounds", "penny", "pence"),
    "€": ("euro", "euros", "cent", "cents"),
    "¥": ("yen", "yen", "sen", "sen"),
}

# The one-character fractions, which `clean.nfkc` leaves alone.
_VULGAR = {
    "½": "1/2", "⅓": "1/3", "⅔": "2/3", "¼": "1/4", "¾": "3/4", "⅕": "1/5", "⅖": "2/5", "⅗": "3/5", "⅘": "4/5",
    "⅙": "1/6", "⅚": "5/6", "⅐": "1/7", "⅛": "1/8", "⅜": "3/8", "⅝": "5/8", "⅞": "7/8", "⅑": "1/9", "⅒": "1/10",
}
_VULGAR_CLASS = "[" + "".join(_VULGAR) + "]"
_SUPER_DIGITS = "⁰¹²³⁴⁵⁶⁷⁸⁹"
_FROM_SUPER = str.maketrans(_SUPER_DIGITS + "⁻", "0123456789-")
# What is squared and cubed: a letter, a unit, letters that are no word
# ("mc²"). After any other word a raised number is that of a note.
_POWER_UNIT = r"(?:[A-Za-z]|[b-df-hj-np-tv-xzµμ]{2,3}|in|mi|yd)"

_MONTHS = (
    "January February March April May June July August September October November December"
).split()

# Read out only where what follows shows what they are: a name after a title,
# a number after "p." or "Jan.". Kokoro says "L T", "kapt" and "pee pee".
_TITLES = {
    "Gen": "General", "Capt": "Captain", "Lt": "Lieutenant", "Col": "Colonel", "Sgt": "Sergeant", "Maj": "Major",
    "Cpl": "Corporal", "Pvt": "Private", "Cmdr": "Commander", "Adm": "Admiral", "Rev": "Reverend", "Hon": "Honorable",
    "Gov": "Governor", "Sen": "Senator", "Rep": "Representative", "Mme": "Madame", "Mlle": "Mademoiselle",
    "Mt": "Mount", "Ft": "Fort",
}
_REFERENCES = {
    "p": "page", "pp": "pages", "fig": "figure", "figs": "figures", "vol": "volume", "vols": "volumes",
    "ch": "chapter", "eq": "equation", "c": "circa", "ca": "circa",
}
_MONTH_ALT = "Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec"
_ROMAN_AHEAD = r"(?=\s?(?:\d|[IVX]+\b))"

# Unit -> (one, more). "m" and "in" are told apart from words in `_UNIT_ALT`.
_UNITS = {
    "km/h": ("kilometer per hour", "kilometers per hour"), "m/s": ("meter per second", "meters per second"),
    "kg": ("kilogram", "kilograms"), "mg": ("milligram", "milligrams"), "g": ("gram", "grams"),
    "km": ("kilometer", "kilometers"), "cm": ("centimeter", "centimeters"), "mm": ("millimeter", "millimeters"),
    "m": ("meter", "meters"), "ml": ("milliliter", "milliliters"), "ft": ("foot", "feet"), "in": ("inch", "inches"),
    "lb": ("pound", "pounds"), "lbs": ("pound", "pounds"), "oz": ("ounce", "ounces"),
}
# The full stop of "6 ft. tall" goes; that of a sentence stays.
_UNIT_DOT = r"(?:\.(?=\s[a-z\d]))"
_UNIT_ALT = (
    r"(?:[ \u00a0-]?(?:km/h|m/s|kg|mg|g|km|cm|mm|ml|ft|lbs?|oz)" + _UNIT_DOT + r"?"
    r"|[ \u00a0-]m|[ \u00a0-]?(?:km|cm|mm|m|ft|in)[²³]"
    r"|[ \u00a0-]?in" + _UNIT_DOT + r")(?![\w/²³])"
)

# A URL body that stops before trailing sentence punctuation (and a closing
# paren), so "see www.x.org." keeps its period (and the sentence boundary).
_URL_TAIL = r"[^\s)]*[^\s).,;:!?\"']"

# Roman numerals 1-30 as a whole token (see `_regnal_replacement`).
_REGNAL_PATTERN = r"(?<![\w.'’\-])(?=[IVX])X{0,2}(?:IX|IV|V?I{0,3})(?![\w\-])"

_COMBINED_RE = re.compile(
    r"(?P<url>https?://" + _URL_TAIL + r"|\bwww\." + _URL_TAIL
    # Bare domain/path: the final label must be letters-only (>= 2), so
    # "4.5/5" and "U.S./Canada" aren't mistaken for URLs.
    + r"|\b[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.[a-zA-Z]{2,}/(?:[^\s)]*[^\s).,;:!?\"'])?)"
    r"|(?P<currency>[$£€¥]\s?(?:\d{1,3}(?:,\d{3})+|\d+)"
    r"(?:\.\d+(?=\s(?:" + _SCALE_ALT + r")\b|" + _SCALE_LETTER_ALT + r")|\.\d{1,2})?"
    r"(?:\s(?:" + _SCALE_ALT + r")\b|" + _SCALE_LETTER_ALT + r")?)"
    # "-5", not "10 -5", "A-5" or a list's "- 5"; U+2212 is always a minus.
    r"|(?P<minus>(?<![^\s(\[\"'“‘])(?<!\d\s)-(?=[$£€¥]?\.?\d)|\u2212\s?(?=[$£€¥]?\.?\d))"
    r"|(?P<isodate>(?<![\w-])\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])(?![\w-]))"
    # "2½", "2 1/2", "2-1/2", and "21⁄2" (U+2044), which NFKC made of "2½" in
    # books extracted before `clean.nfkc` left the fraction alone.
    r"|(?P<mixed>(?<![\w.,/])\d{1,3}(?:\s?" + _VULGAR_CLASS + r"|[ -]\d{1,2}/\d{1,2}(?![\d/]))|(?<![\w.,/])\d{1,5}\u2044\d{1,2}(?!\d))"
    r"|(?P<vulgar>" + _VULGAR_CLASS + r")"
    r"|(?P<raised>⁻?[" + _SUPER_DIGITS + r"]+)"
    r"|(?P<title>\b(?:" + "|".join(_TITLES) + r")\.(?=\s[A-Z]))"
    r"|(?P<ref>(?<![\w.])(?:[Ff]igs?|[Vv]ols?|[Cc]h|pp?|[Ee]q)\." + _ROMAN_AHEAD + r"|(?<![\w.])ca?\.(?=\s?\d{3,4}\b))"
    r"|(?P<month>\b(?:" + _MONTH_ALT + r")\.(?=\s\d))"
    r"|(?P<unit>(?<=[\d" + _VULGAR_CLASS[1:-1] + r"])" + _UNIT_ALT + r")"
    r"|(?P<worldwar>\bWW(?:II?|[12])\b)"
    r"|(?P<numbersign>(?<![\w#&])#(?=\d))"
    # 5'10", also with primes (NFKC makes two of the double one).
    r"|(?P<height>(?<![\w'’′.])\d['’′]\s?\d{1,2}(?:[\"”″]|''|’’|′′)(?!\w))"
    # (212) 555-1234, 1-800-555-0199, 555-1234; ISBN 978-0-7432-9459-1
    r"|(?P<phone>(?<![\w-])(?:\+?\d{1,3}[- ])?(?:\(\d{3}\)\s?|\d{3}[-.])\d{3}[-.]\d{4}(?![\w-])|(?<![\w.,-])\d{3}-\d{4}(?![\w-]|[.,]\d))"
    r"|(?P<isbn>(?<![\w-])97[89]-(?:\d+-){3}\d(?![\w-])|(?<=ISBN )[\d-]{9,16}[\dX](?![\w-])|(?<=ISBN: )[\d-]{9,16}[\dX](?![\w-]))"
    # Versions, sections, addresses: "2.0.1".
    r"|(?P<dotted>(?<![\d.,])\d+(?:\.\d+){2,}(?![\d]))"
    r"|(?P<point>(?<![\w.,$£€¥)\]])\.\d+)"
    r"|(?P<percent>\d+(?:\.\d+)?\s?%)"
    r"|(?P<ordinal>(?:\d{1,3}(?:,\d{3})+|\d+)(?:st|nd|rd|th)\b)"
    # Decades: "1990s", "1990's", "'60s", "the 60s" (two-digit form needs a
    # non-word, non-digit char before it so "1990s" isn't matched twice).
    r"|(?P<decade>(?<![\w$.,])(?:(?:1[1-9]|20)\d0['’]?s|['’]?[1-9]0s)\b)"
    r"|(?P<year>\b(?:1[5-9]\d{2}|20\d{2})(?:\b|(?=[" + _SUPER_DIGITS + r"])))"
    # 1000-1499 are only years given context (see _year_context); else counts.
    r"|(?P<oldyear>(?<![\d.,$])1[0-4]\d{2}(?![\d]|[.,]\d))"
    r"|(?P<fraction>(?<![\d/])\d{1,2}/\d{1,2}(?![\d/]))"
    r"|(?P<time>\b\d{1,2}:\d{2}(?:\s?(?:[AaPp]\.[Mm]\b\.?|[AaPp][Mm]\b))?)"
    r"|(?P<number>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"|(?P<abbr>" + _ABBREV_ALT + r")"
    r"|(?P<regnal>" + _REGNAL_PATTERN + r")"
    r"|(?P<rdash>(?<=\d)[\u2013\u2012-](?=\d))"
    r"|(?P<ldash>(?<=[^\W\d_])[\u2012\u2013\u2015\u2212](?=[^\W\d_]))"
    r"|(?P<dash>[—–])"
    # Only clear markdown residue: emphasis markers at a word edge and
    # heading `#`s at line start -- not "C#", "snake_case" or "#1".
    r"|(?P<md>(?<![\w*_])[*_]+|[*_]+(?![\w*_])|(?m:^)#+(?=[ \t]))"
)


def _strip_commas(s: str) -> str:
    return s.replace(",", "")


_DIGIT_WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]

# inflect's number_to_words raises NumOutOfRangeError above ~10**36 and
# (worse) IndexError above ~10**100 -- there's no scale name for either.
# Rather than propagate either exception and lose the whole document/chunk,
# any digit string long enough to be at risk (or that trips inflect for any
# other reason) is read out digit-by-digit instead ("one two three ...").
_MAX_INFLECT_DIGITS = 15


def _digits_one_by_one(numstr: str) -> str:
    return " ".join(_DIGIT_WORDS[int(c)] for c in numstr if c.isdigit())


@lru_cache(maxsize=4096)  # inflect is slow, and a book repeats its numbers
def _number_to_words(numstr: str) -> str:
    numstr = _strip_commas(numstr)
    digit_count = sum(1 for c in numstr if c.isdigit())
    if digit_count > _MAX_INFLECT_DIGITS:
        return _digits_one_by_one(numstr)
    value: int | float = float(numstr) if "." in numstr else int(numstr)
    try:
        # A string without `group`, `wantlist`: the types don't say so.
        return cast(str, _INFLECT.number_to_words(cast(Any, value), andword="and"))
    except Exception:
        return _digits_one_by_one(numstr)


_SPOKEN_YEAR_RE = re.compile(r"1[5-9]\d{2}|20\d{2}")


def _number_after_letter_to_words(numstr: str) -> str:
    """A number glued to the letter before it. From four digits on that is a
    code ("e51000", "RTX3080"), read digit by digit, or a year ("VOC2007");
    shorter ones are read as numbers ("A4", "B12", "v2.0")."""
    if numstr.isdigit() and len(numstr) >= 4:
        if _SPOKEN_YEAR_RE.fullmatch(numstr):
            return _year_to_words(numstr)
        return _digits_one_by_one(numstr)
    return _number_to_words(numstr)


_AMOUNT_RE = re.compile(r"([$£€¥])\s?([\d,]+)(\.\d+)?\s?([A-Za-z]+)?")


def _currency_to_words(text: str) -> str:
    m = _AMOUNT_RE.fullmatch(text)
    assert m
    one, more, small_one, small_more = _CURRENCIES[m[1]]
    whole, frac, scale = _strip_commas(m[2]), m[3] or "", m[4]
    if scale:
        # "$1.5 billion", "$1.5bn" -> "one point five billion dollars"
        return f"{_number_to_words(whole + frac)} {_SCALE_LETTERS.get(scale.lower(), scale)} {more}"
    units = int(whole)
    hundredths = int(frac[1:].ljust(2, "0")) if frac else 0
    out = []
    if units or not hundredths:
        out.append(f"{_number_to_words(whole)} {one if units == 1 else more}")
    if hundredths:
        out.append(f"{_number_to_words(str(hundredths))} {small_one if hundredths == 1 else small_more}")
    return " and ".join(out)


def _percent_to_words(text: str) -> str:
    numstr = text.rstrip("% ").rstrip("%").strip()
    return f"{_number_to_words(numstr)} percent"


def _ordinal_to_words(text: str) -> str:
    m = re.match(r"(\d+)(st|nd|rd|th)", _strip_commas(text))
    assert m
    return num2words(int(m.group(1)), to="ordinal")


def _year_to_words(text: str) -> str:
    # "nineteen oh-five" -> "nineteen oh five" (clearer for TTS)
    return num2words(int(text), to="year").replace("oh-", "oh ")


_YEAR_PREFIX_RE = re.compile(
    r"(?:\b(?:in|year|since|until|till|from|around|circa|ca\.|AD|A\.D\.)|\bc\.)\s*$",
    re.IGNORECASE,
)
_YEAR_SUFFIX_RE = re.compile(r"\s*(?:AD|A\.D\.|BC|B\.C\.|CE|BCE)(?!\w)")


def _has_year_context(m: re.Match) -> bool:
    return bool(
        _YEAR_PREFIX_RE.search(m.string[: m.start()])
        or _YEAR_SUFFIX_RE.match(m.string, m.end())
    )


def _plural_decade_word(tens: int) -> str:
    """20 -> "twenties", 10 -> "tens", 90 -> "nineties"."""
    w = num2words(tens)
    return w[:-1] + "ies" if w.endswith("y") else w + "s"


def _decade_to_words(text: str) -> str:
    digits = re.sub(r"\D", "", text)
    if len(digits) == 2:  # "'60s" -> "sixties"
        return _plural_decade_word(int(digits))
    year = int(digits)
    century, rest = divmod(year, 100)
    if rest:  # 1990s -> "nineteen nineties"
        return f"{num2words(century)} {_plural_decade_word(rest)}"
    if century % 10 == 0:  # 2000s -> "two thousands"
        return f"{num2words(century // 10)} thousands"
    return f"{num2words(century)} hundreds"  # 1800s -> "eighteen hundreds"


def _fraction_to_words(text: str) -> str:
    numstr, denstr = text.split("/", 1)
    num = int(numstr)
    den = int(denstr)

    # Reject improper fractions (num >= den), out-of-range denominators,
    # and specific problematic cases (24/7, 50/50, 9/11, 7/10, 10/10).
    _DENY_SET = {(24, 7), (50, 50), (9, 11), (7, 10), (10, 10)}
    if num >= den or den < 2 or den > 16 or (num, den) in _DENY_SET:
        return text

    if den == 2:
        den_word = "half" if num == 1 else "halves"
    else:
        den_word = num2words(den, to="ordinal")
        if num != 1:
            den_word = _INFLECT.plural(den_word)
    return f"{_number_to_words(numstr)} {den_word}"


def _iso_date_to_words(text: str) -> str:
    """"2020-01-15" -> "January fifteenth, twenty twenty"."""
    year, month, day = text.split("-")
    spoken = _year_to_words(year) if int(year) >= 1000 else _number_to_words(year)
    return f"{_MONTHS[int(month) - 1]} {num2words(int(day), to='ordinal')}, {spoken}"


_MIXED_RE = re.compile(r"(\d+)[ -]?(?:(" + _VULGAR_CLASS + r")|(\d{1,2})/(\d{1,2}))")


def _mixed_to_words(text: str) -> str:
    """"2½", "2 1/2" and "21⁄2" -> "two and a half"."""
    if "\u2044" in text:
        left, den = text.split("\u2044")
        if len(left) == 1 or int(left) < int(den):
            return _fraction_to_words(f"{left}/{den}")
        text = f"{left[:-1]} {left[-1]}/{den}"
    m = _MIXED_RE.fullmatch(text.replace("\u00a0", " "))
    if not m:
        return text
    fraction = _VULGAR[m[2]] if m[2] else f"{m[3]}/{m[4]}"
    spoken = _fraction_to_words(fraction)
    if spoken == fraction:  # "5 9/11" is no fraction
        return f"{_number_to_words(m[1])} {fraction}"
    return f"{_number_to_words(m[1])} and {re.sub('^one ', 'a ', spoken)}"


_POWER_UNIT_RE = re.compile(r"(?<![^\W_])" + _POWER_UNIT + r"$")
_POWER_BASE_RE = re.compile(r"(?<![\d.,])(?!(?:1[5-9]|20)\d\d$)[\d.,]*\d$")


def _raised_to_words(m: re.Match) -> str:
    """"m²" -> "m squared", "10⁶" -> "ten to the power of six". Anything
    else that is raised ("the war.¹", "in 1914²") is the number of a note,
    which isn't read."""
    before, exponent = m.string[max(0, m.start() - 40) : m.start()], m[0].translate(_FROM_SUPER)
    if exponent == "1" or not (_POWER_UNIT_RE.search(before) or _POWER_BASE_RE.search(before)):
        return ""
    if exponent in ("2", "3"):
        return " squared" if exponent == "2" else " cubed"
    sign = "minus " if exponent[0] == "-" else ""
    return f" to the power of {sign}{_number_to_words(exponent.lstrip('-') or '0')}"


def _dotted_to_words(text: str) -> str:
    """"2.0.1" -> "two point zero point one"; the year of "5.1.2020" as one."""
    groups = text.split(".")
    words = [_digits_one_by_one(g) if g[0] == "0" else _number_to_words(g) for g in groups]
    if _SPOKEN_YEAR_RE.fullmatch(groups[-1]):
        words[-1] = _year_to_words(groups[-1])
    return " point ".join(words)


_STREET_BEFORE_RE = re.compile(r"(?:\b[A-Z][a-z]+|\d(?:st|nd|rd|th)) $")
_NAME_AFTER_RE = re.compile(r"[\s-]*[A-Z]")
_SENTENCE_END_RE = re.compile(r"[\"”’')\]]*(?:\s+[\"“‘'(\[]*[A-Z]|\s*$)")


def _abbreviation_to_words(m: re.Match) -> str:
    abbr = m[0]
    # "Main St. is long", not "St. Paul" or "Mount St. Helens".
    if abbr == "St." and _STREET_BEFORE_RE.search(m.string[: m.start()]) and not _NAME_AFTER_RE.match(m.string, m.end()):
        return "Street"
    # Its full stop also ended the sentence: "apples, etc. Then".
    if abbr == "etc." and _SENTENCE_END_RE.match(m.string, m.end()):
        return _ABBREVIATIONS[abbr] + "."
    return _ABBREVIATIONS[abbr]


def _abbreviated(m: re.Match, words: dict[str, str]) -> str:
    short = m[0].rstrip(".")
    word = words[short.lower()]
    return word.capitalize() if short[0].isupper() else word


_ONE_BEFORE_RE = re.compile(
    r"(?:(?<![\d.,/])1|(?<![\d/ ])\s?\d/\d{1,2}|(?<!\d)" + _VULGAR_CLASS + r"|\b[Aa]n? [\d.,]+)$"
)
_MONEY_BEFORE_RE = re.compile(r"[$£€¥]\s?[\d.,]+$")


def _unit_to_words(m: re.Match) -> str:
    """"5 kg" -> "five kilograms", "a 5-kg bag" -> "a five-kilogram bag"."""
    before = m.string[max(0, m.start() - 30) : m.start()]
    if _MONEY_BEFORE_RE.search(before):
        return m[0]
    join, unit = re.fullmatch(r"([ \u00a0-]?)(.+?)\.?", m[0]).groups()  # pyright: ignore[reportOptionalMemberAccess] -- the rule matched
    power = {"²": "square ", "³": "cubic "}.get(unit[-1], "")
    one, more = _UNITS[unit.rstrip("²³")]
    return join + power + (one if join == "-" or _ONE_BEFORE_RE.search(before) else more)


def _height_to_words(text: str) -> str:
    feet, inches = re.findall(r"\d+", text)
    return f"{_number_to_words(feet)} foot {_number_to_words(inches)}"


_PHONE_BEFORE_RE = re.compile(r"(?i)\b(?:call(?:ed)?|phone|telephone|tel|dial(?:led|ed)?|fax|rang|ring)\b[^!?]*$")


def _digit_groups_to_words(text: str) -> str:
    """A phone number or ISBN: digit by digit, with a pause between groups."""
    groups = re.findall(r"[\dX]+", text)
    return ", ".join(" ".join("X" if c == "X" else _DIGIT_WORDS[int(c)] for c in g) for g in groups)


_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})(\s?([AaPp])\.?([Mm])\.?)?")


def _time_to_words(text: str) -> str:
    m = _TIME_RE.match(text)
    assert m
    hour = int(m.group(1))
    minute = int(m.group(2))
    hour_word = num2words(hour)
    if minute == 0:
        minute_word = "o'clock"
    elif minute < 10:
        minute_word = "oh " + num2words(minute)
    else:
        minute_word = num2words(minute)
    result = f"{hour_word} {minute_word}"
    if m.group(3):
        if minute == 0:
            result = hour_word  # "seven p m"
        result += f" {m.group(4).lower()} {m.group(5).lower()}"
    return result


def _shorten_url(url: str) -> str:
    u = re.sub(r"^https?://", "", url)
    u = re.sub(r"^www\.", "", u)
    domain = re.split(r"[/?#]", u, maxsplit=1)[0]
    return domain


_RANGE_SPLIT_RE = re.compile(r"[-\u2012\u2013]")
_YEAR_LEFT_RE = re.compile(r"(?:1[5-9]|20)\d\d")


def _is_number_range(s: str, i: int) -> bool:
    """True if the unspaced dash/hyphen at s[i] (digit on both sides) joins
    the two ends of a numeric range ("1914-18", "12\u201315", "9:00\u201317:00")
    rather than being part of an ISBN / phone number / ISO date / code."""
    a = i
    while a > 0 and (s[a - 1].isdigit() or s[a - 1] in ":.,-\u2012\u2013"):
        a -= 1
    b = i + 1
    while b < len(s) and (s[b].isdigit() or s[b] in ":.,-\u2012\u2013"):
        b += 1
    chain = s[a:b].strip(":.,-\u2012\u2013")
    if a > 0 and (s[a - 1].isalnum() or s[a - 1] == "_"):
        return False  # "B52-54", "ISO-9001-2": part of a code
    groups = _RANGE_SPLIT_RE.split(chain)
    if len(groups) != 2:
        return False  # 3+ groups: ISBN, date, phone
    left, right = groups
    if not left or not right or not left[-1].isdigit() or not right[0].isdigit():
        return False
    if s[i] == "-":
        # Hyphen only for year ranges: 1914-18, 1914-1918 (right > left).
        if not _YEAR_LEFT_RE.fullmatch(left) or not right.isdigit():
            return False
        if len(right) == 2:
            return int(right) > int(left[2:])
        return len(right) == 4 and int(right) > int(left)
    return True


def _letter_before(m: re.Match) -> bool:
    return m.start() > 0 and m.string[m.start() - 1].isalpha()


def _transform(m: re.Match) -> str:
    gd = m.groupdict()
    if gd.get("url"):
        return _shorten_url(gd["url"])
    if gd.get("currency"):
        return _currency_to_words(gd["currency"])
    if gd.get("minus"):
        return "minus " if m.start() == 0 or not m.string[m.start() - 1].isalnum() else " minus "
    if gd.get("isodate"):
        return _iso_date_to_words(gd["isodate"])
    if gd.get("mixed"):
        return _mixed_to_words(gd["mixed"])
    if gd.get("vulgar"):
        return _fraction_to_words(_VULGAR[gd["vulgar"]])
    if gd.get("raised"):
        return _raised_to_words(m)
    if gd.get("title"):
        return _TITLES[gd["title"][:-1]]
    if gd.get("ref"):
        return _abbreviated(m, _REFERENCES)
    if gd.get("month"):
        return next(name for name in _MONTHS if name.startswith(gd["month"][:3]))
    if gd.get("unit"):
        return _unit_to_words(m)
    if gd.get("worldwar"):
        return "World War " + ("Two" if gd["worldwar"][2:] in ("II", "2") else "One")
    if gd.get("numbersign"):
        return "number "
    if gd.get("height"):
        return _height_to_words(gd["height"])
    if gd.get("phone") or gd.get("isbn"):
        if len(m[0]) == 8 and not _PHONE_BEFORE_RE.search(m.string[max(0, m.start() - 40) : m.start()]):
            return "-".join(map(_number_to_words, m[0].split("-")))  # "pages 998-1002"
        return _digit_groups_to_words(m[0])
    if gd.get("dotted"):
        return _dotted_to_words(gd["dotted"])
    if gd.get("point"):
        return "point " + _digits_one_by_one(gd["point"])
    if gd.get("percent"):
        return _percent_to_words(gd["percent"])
    if gd.get("ordinal"):
        return _ordinal_to_words(gd["ordinal"])
    if gd.get("decade"):
        return _decade_to_words(gd["decade"])
    if gd.get("year"):
        return _year_to_words(gd["year"])
    if gd.get("oldyear"):
        if _has_year_context(m):
            return _year_to_words(gd["oldyear"])
        return _number_to_words(gd["oldyear"])
    if gd.get("fraction"):
        return _fraction_to_words(gd["fraction"])
    if gd.get("time"):
        return _time_to_words(gd["time"])
    if gd.get("number"):
        if _letter_before(m):
            return _number_after_letter_to_words(gd["number"])
        return _number_to_words(gd["number"])
    if gd.get("abbr"):
        return _abbreviation_to_words(m)
    if gd.get("regnal"):
        return _regnal_replacement(m)
    if gd.get("rdash") is not None:
        return " to " if _is_number_range(m.string, m.start()) else m.group(0)
    if gd.get("ldash") is not None:
        return "-"
    if gd.get("dash") is not None:
        return ", "
    if gd.get("md") is not None:
        return ""
    return m.group(0)


# Apostrophe lookalikes that EPUBs/OCR use inside words ("Nasser\u02bcs",
# "don`t", "Nasser\u2018s"). Kokoro's G2P (misaki) treats U+02BC and
# backticks as letters/junk, so the word goes out-of-vocabulary and is
# spelled letter by letter; U+2019 is read correctly. Only mapped BETWEEN two
# letters, so feet/minute primes ("5\u2032 9\u2033"), quote marks and stray
# backticks are left alone. Every mapping is 1 char -> 1 char, so offsets and
# the span map are unaffected.
_APOS_LOOKALIKES = "`\u00b4\u2032\uff07\u2018"
_APOS_BETWEEN_LETTERS_RE = re.compile(
    r"(?<=[^\W\d_])[" + _APOS_LOOKALIKES + r"](?=[^\W\d_])"
)


def fix_apostrophes(text: str) -> str:
    """Map apostrophe/quote lookalikes to the curly quotes G2P handles (same
    length). U+02BC -> U+2019 and U+02BB -> U+2018 everywhere (modifier
    letters are never needed as letters in English TTS text, and G2P spells
    them out whether they are apostrophes or closing/opening quotes); the
    other lookalikes only between two letters."""
    text = text.replace("\u02bc", "\u2019").replace("\u02bb", "\u2018")
    return _APOS_BETWEEN_LETTERS_RE.sub("\u2019", text)

# --- Roman numerals after a name ("Henry VIII", "Abbas II Hilmi") ----------
# Kokoro reads "II" as the letter "I" twice. A capitalised word followed by a
# numeral token II-XXX becomes "<Name> the Second ..."; after section words
# ("Chapter II", "World War II") it becomes a plain cardinal ("Two"). Single
# "V"/"X" are never regnal ("Malcolm X", "Planet X"), and "I" only when it is
# unmistakably a regnal "I" (followed by , . ) ] or another capitalised name,
# after a capitalised word that is not a common sentence opener).

_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10}
_SECTION_WORDS = frozenset(
    "war chapter part book volume vol act scene section article appendix table "
    "figure plate canto stanza phase stage bowl class type level grade tier "
    "round series season episode title group division schedule annex exhibit "
    "category".split()
)
# Capitalised words that open sentences/clauses: "Then I, too, ..." is not
# "Then the First".
_NOT_NAMES = frozenset(
    "then and but so when while if as since because yet or now here there thus "
    "perhaps maybe yes no well oh still also even only that what where who how "
    "why after before though although until once whether instead meanwhile "
    "finally suddenly today tomorrow yesterday indeed anyway however therefore "
    "both either neither whatever whenever wherever for nor not just like "
    "with without within upon into onto over under again later soon never "
    "always often sometimes first second third last next one two three "
    "mr mrs ms dr sir lady lord miss mister missus doctor".split()
)
_PREV_WORD_RE = re.compile(r"([A-Za-z][A-Za-z'’\-]*) $")
_SECTION_ABBR_RE = re.compile(r"\b(?:[Vv]ol|[Cc]h|[Ff]ig)\. $")
_NAME_RE = re.compile(r"[A-Z][a-z]+")
_REGNAL_I_AFTER_RE = re.compile(r"\s*[,.)\]]|\s+[A-Z][a-z]+")


def _roman_value(tok: str) -> int:
    total = 0
    for i, ch in enumerate(tok):
        v = _ROMAN_VALUES[ch]
        total += -v if i + 1 < len(tok) and _ROMAN_VALUES[tok[i + 1]] > v else v
    return total


def _regnal_replacement(m: re.Match) -> str:
    tok = m.group(0)
    n = _roman_value(tok)
    if not 1 <= n <= 30:
        return tok
    pm = _PREV_WORD_RE.search(m.string[: m.start()])
    if _SECTION_ABBR_RE.search(m.string, max(0, m.start() - 6), m.start()):
        return num2words(n).capitalize()
    if not pm:
        return tok
    prev = pm.group(1)
    if prev.lower() in _SECTION_WORDS:
        return num2words(n).capitalize()
    if not _NAME_RE.fullmatch(prev) or prev.lower() in _NOT_NAMES:
        return tok
    if n == 1:
        if not _REGNAL_I_AFTER_RE.match(m.string, m.end()):
            return tok
    elif len(tok) == 1:
        return tok  # "Malcolm X", "Planet X", "Vitamin V"
    return "the " + num2words(n, to="ordinal").capitalize()


_REGNAL_RE = re.compile(_REGNAL_PATTERN)


def fix_regnal_numerals(text: str) -> str:
    """Apply only the regnal/section Roman-numeral rewrite to `text`
    (already-normalized text, e.g. a stored chunk). Idempotent: the output
    contains no Roman numerals the rule would still rewrite."""
    return _REGNAL_RE.sub(_regnal_replacement, text)


_LDASH_RE = re.compile(r"(?<=[^\W\d_])[\u2012\u2013\u2015\u2212](?=[^\W\d_])")


def fix_dashes(text: str) -> str:
    """Letter-en/figure-dash-letter ("Sykes\u2013Picot") -> plain hyphen, same length, so
    the compound is read without a pause. Idempotent; spaced dashes and
    em dashes (unspaced "fast\u2014too" is an ordinary
    clause break in English prose, so it keeps its pause) are left alone. (Number ranges change length and are
    handled in `normalize`.)"""
    return _LDASH_RE.sub("-", text)


# Rules that write English words; skipped for other languages.
_ENGLISH_ONLY = frozenset(
    {
        "currency", "minus", "isodate", "mixed", "vulgar", "raised", "dotted", "point", "percent", "ordinal", "decade",
        "year", "oldyear", "fraction", "time", "number", "abbr", "regnal", "rdash", "title", "ref", "month", "unit",
        "worldwar", "numbersign", "height", "phone", "isbn",
    }
)


def is_english(language: str | None) -> bool:
    """Whether text in `language` gets the English rules (unknown counts as
    English, as before languages were detected)."""
    return not language or language.split("-")[0].lower() == "en"


# Rules that spell out a number. Next to a letter the result needs a space:
# "H2O" -> "H two O", "15%off" -> "fifteen percent off".
_NUMBER_RULES = frozenset(
    {
        "currency", "isodate", "mixed", "vulgar", "dotted", "percent", "ordinal", "decade", "year", "oldyear", "number",
        "fraction", "time",
    }
)


def _merge_glued(
    spans: list[tuple[int, int, int, int]], text: str, glued: list[tuple[int, int]]
) -> list[tuple[int, int, int, int]]:
    """Make each word with a spelled-out number in it ("H2O") one span, so
    that "H", "two" and "O" all highlight the whole word. `glued` holds the
    source ranges of those numbers, in order."""
    words: list[list[int]] = []
    for start, end in glued:
        if words and end <= words[-1][1]:
            continue  # in the word just added
        while start > 0 and text[start - 1].isalnum():
            start -= 1
        while end < len(text) and text[end].isalnum():
            end += 1
        if words and start <= words[-1][1]:
            words[-1][1] = max(end, words[-1][1])
        else:
            words.append([start, end])

    out: list[tuple[int, int, int, int]] = []
    w = 0
    for ns, ne, ss, se in spans:
        while ss < se:
            while w < len(words) and words[w][1] <= ss:
                w += 1
            start, end = words[w] if w < len(words) else (se, se)
            if start >= se:  # no such word in this span
                out.append((ns, ne, ss, se))
                break
            if ne - ns != se - ss:  # a rewritten part can't be cut: the word takes all of it
                start, end = min(start, ss), max(end, se)
                words[w] = [start, end]
            if ss < start:
                cut = start - ss
                out.append((ns, ns + cut, ss, start))
                ns, ss = ns + cut, start
            stop = min(se, end)
            stop_n = ne if stop == se else ns + (stop - ss)
            if out and ss > start:  # continues the word
                out[-1] = (out[-1][0], stop_n, out[-1][2], stop)
            else:
                out.append((ns, stop_n, ss, stop))
            ns, ss = stop_n, stop
    return out


# Books keep their full-width punctuation (`clean.nfkc`), but Kokoro only
# pauses at the ASCII marks. One character for one, so offsets stay.
_WIDE_TO_ASCII = str.maketrans("，？！：；（）", ",?!:;()")


@lru_cache(maxsize=16)
def _rules(language: str | None) -> tuple[re.Pattern[str], Callable[[re.Match[str]], str]]:
    romance = normalize_romance.rules(language) if language else None
    if romance is None:
        return _COMBINED_RE, _transform
    pattern, say = romance
    return (
        re.compile(pattern + "|" + _COMBINED_RE.pattern),
        lambda m: say(m) if (m.lastgroup or "").startswith("x_") else _transform(m),
    )


def normalize(text: str, language: str | None = None) -> NormalizedText:
    text = text.translate(_WIDE_TO_ASCII)
    # Same-length rewrite: the regex below runs on the original `text` (so
    # match offsets are untouched) while passthrough gaps are copied from
    # the fixed copy.
    fixed = fix_apostrophes(text)
    pattern, say = _rules(language)
    spans: list[tuple[int, int, int, int]] = []
    norm_parts: list[str] = []
    norm_pos = 0
    src_pos = 0
    english = is_english(language)
    glued: list[tuple[int, int]] = []
    for m in pattern.finditer(text):
        if not english and m.lastgroup in _ENGLISH_ONLY:
            continue  # left as written: copied with the next gap
        if m.start() > src_pos:
            gap = fixed[src_pos : m.start()]
            spans.append((norm_pos, norm_pos + len(gap), src_pos, m.start()))
            norm_parts.append(gap)
            norm_pos += len(gap)
        replacement = say(m)
        if m.lastgroup in _NUMBER_RULES:
            before = _letter_before(m) and replacement != m.group(0)
            after = m.end() < len(text) and text[m.end()].isalpha()
            if before:
                replacement = " " + replacement
            if after:
                replacement += " "
            if before or after:
                glued.append((m.start(), m.end()))
        spans.append((norm_pos, norm_pos + len(replacement), m.start(), m.end()))
        norm_parts.append(replacement)
        norm_pos += len(replacement)
        src_pos = m.end()
    if src_pos < len(text):
        gap = fixed[src_pos:]
        spans.append((norm_pos, norm_pos + len(gap), src_pos, len(text)))
        norm_parts.append(gap)
        norm_pos += len(gap)
    if glued:
        spans = _merge_glued(spans, text, glued)
    return NormalizedText(text="".join(norm_parts), spans=spans)


# Text with something in it that a rule has come to read otherwise since books
# were first extracted: worth normalizing again (`extraction.py` in the api).
REREAD_RE = re.compile(
    r"[£€¥\u2044\u2212" + _VULGAR_CLASS[1:-1] + _SUPER_DIGITS + r"]"
    r"|\$\s?[\d.,]+[A-Za-z]|(?<![\w.])[-.]\.?\d|\d\.\d+\.\d|\d{3}(?:st|nd|rd|th)\b|\d[ -]\d{1,2}/\d"
    r"|\bSt\.|\betc\.|\d:\d\d\s?[AaPp]|#\d|\d-\d{3,}|\bWW[I12]"
    r"|\b(?:" + "|".join([*_TITLES, _MONTH_ALT]) + r")\.\s|\b(?:[Ff]igs?|[Vv]ols?|[Cc]h|pp?|[Ee]q|ca?)\.\s?[\dIVX]"
    r"|\d['’′]\s?\d|\d" + _UNIT_ALT + r"|ISBN"
)


@lru_cache(maxsize=16)
def _reread_re(language: str | None) -> re.Pattern[str] | None:
    if is_english(language):
        return REREAD_RE
    romance = normalize_romance.rules(language or "")
    return re.compile(romance[0]) if romance else None


def reads_otherwise(text: str, language: str | None) -> bool:
    """Whether stored `text` may be read otherwise by the rules of now."""
    pattern = _reread_re(language)
    return pattern is not None and pattern.search(text) is not None


def map_norm_to_src(nt: NormalizedText, start: int, end: int) -> tuple[int, int]:
    """Map a [start, end) range of normalized-text char offsets back to the
    smallest enclosing [src_start, src_end) range in the original source
    text, via the union of overlapping spans."""
    src_start: int | None = None
    src_end = 0
    for ns, ne, ss, se in nt.spans:
        if ne <= start or ns >= end:
            if ns == ne and ns == start:
                pass  # zero-length span exactly at start: treat as non-overlapping
            continue
        if src_start is None:
            src_start = ss
        src_end = se
    if src_start is None:
        return (0, 0)
    return (src_start, src_end)
