"""Text normalization for TTS input, with a source-char span map.

Handles (in priority order, since regex alternation picks the first
matching alternative at a given start position, not the longest):
bare/``www.`` URLs -> domain only, currency (``$1,234.56``), percentages
(``15%``), ordinals (``3rd``), 4-digit years (``1999``), simple fractions
(``2/3`` -> "two thirds", ``1/2`` -> "one half" -- guarded against
matching either half of a slash-delimited date like ``12/05/2020``, which
is left untouched), clock times (``5:30pm`` -> "five thirty p m"), other
numbers, an abbreviation dictionary (``Dr.``, ``Mr.``, ``e.g.``, ...),
em/en dashes -> ``", "``, and stray markdown residue (``*_#``).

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

import inflect
from num2words import num2words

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

_COMBINED_RE = re.compile(
    r"(?P<url>\bwww\.[^\s)]+|\b[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+/[^\s)]*)"
    r"|(?P<currency>\$\s?\d[\d,]*(?:\.\d{1,2})?)"
    r"|(?P<percent>\d+(?:\.\d+)?\s?%)"
    r"|(?P<ordinal>\d+(?:st|nd|rd|th)\b)"
    r"|(?P<year>\b(?:1[5-9]\d{2}|20\d{2})\b)"
    r"|(?P<fraction>(?<![\d/])\d{1,2}/\d{1,2}(?![\d/]))"
    r"|(?P<time>\b\d{1,2}:\d{2}(?:\s?[AaPp]\.?[Mm]\.?)?)"
    r"|(?P<number>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"|(?P<abbr>" + _ABBREV_ALT + r")"
    r"|(?P<dash>[—–])"
    r"|(?P<md>[*_#]+)"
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


def _number_to_words(numstr: str) -> str:
    numstr = _strip_commas(numstr)
    digit_count = sum(1 for c in numstr if c.isdigit())
    if digit_count > _MAX_INFLECT_DIGITS:
        return _digits_one_by_one(numstr)
    value: int | float = float(numstr) if "." in numstr else int(numstr)
    try:
        return _INFLECT.number_to_words(value, andword="and")
    except Exception:
        return _digits_one_by_one(numstr)


def _currency_to_words(text: str) -> str:
    amount_str = _strip_commas(text.lstrip("$").strip())
    amount = float(amount_str)
    return num2words(amount, to="currency", currency="USD")


def _percent_to_words(text: str) -> str:
    numstr = text.rstrip("% ").rstrip("%").strip()
    return f"{_number_to_words(numstr)} percent"


def _ordinal_to_words(text: str) -> str:
    m = re.match(r"(\d+)(st|nd|rd|th)", text)
    assert m
    return num2words(int(m.group(1)), to="ordinal")


def _year_to_words(text: str) -> str:
    return num2words(int(text), to="year")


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
        result += f" {m.group(4).lower()} {m.group(5).lower()}"
    return result


def _shorten_url(url: str) -> str:
    u = re.sub(r"^https?://", "", url)
    u = re.sub(r"^www\.", "", u)
    domain = re.split(r"[/?#]", u, maxsplit=1)[0]
    return domain


def _transform(m: re.Match) -> str:
    gd = m.groupdict()
    if gd.get("url"):
        return _shorten_url(gd["url"])
    if gd.get("currency"):
        return _currency_to_words(gd["currency"])
    if gd.get("percent"):
        return _percent_to_words(gd["percent"])
    if gd.get("ordinal"):
        return _ordinal_to_words(gd["ordinal"])
    if gd.get("year"):
        return _year_to_words(gd["year"])
    if gd.get("fraction"):
        return _fraction_to_words(gd["fraction"])
    if gd.get("time"):
        return _time_to_words(gd["time"])
    if gd.get("number"):
        return _number_to_words(gd["number"])
    if gd.get("abbr"):
        return _ABBREVIATIONS[gd["abbr"]]
    if gd.get("dash") is not None:
        return ", "
    if gd.get("md") is not None:
        return ""
    return m.group(0)


def normalize(text: str) -> NormalizedText:
    spans: list[tuple[int, int, int, int]] = []
    norm_parts: list[str] = []
    norm_pos = 0
    src_pos = 0
    for m in _COMBINED_RE.finditer(text):
        if m.start() > src_pos:
            gap = text[src_pos : m.start()]
            spans.append((norm_pos, norm_pos + len(gap), src_pos, m.start()))
            norm_parts.append(gap)
            norm_pos += len(gap)
        replacement = _transform(m)
        # A number-like replacement directly glued to a following letter in
        # the source (e.g. "3.14pm", "15%off") needs a separating space so
        # the expansion doesn't run into the next word ("three point one
        # fourpm"); URL/abbreviation/dash/markdown replacements don't.
        if (
            m.lastgroup in ("currency", "percent", "ordinal", "year", "number", "fraction", "time")
            and m.end() < len(text)
            and text[m.end()].isalpha()
        ):
            replacement += " "
        spans.append((norm_pos, norm_pos + len(replacement), m.start(), m.end()))
        norm_parts.append(replacement)
        norm_pos += len(replacement)
        src_pos = m.end()
    if src_pos < len(text):
        gap = text[src_pos:]
        spans.append((norm_pos, norm_pos + len(gap), src_pos, len(text)))
        norm_parts.append(gap)
        norm_pos += len(gap)
    return NormalizedText(text="".join(norm_parts), spans=spans)


def map_norm_to_src(nt: NormalizedText, start: int, end: int) -> tuple[int, int]:
    """Map a [start, end) range of normalized-text char offsets back to the
    smallest enclosing [src_start, src_end) range in the original source
    text, via the union of overlapping spans."""
    src_start: int | None = None
    src_end: int | None = None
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
