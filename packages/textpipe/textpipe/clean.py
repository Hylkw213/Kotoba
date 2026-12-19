"""Text cleaning: unicode normalization, de-hyphenation, paragraph joining,
cross-page paragraph stitching, citation/superscript/URL stripping.

Two URL-related passes exist by design, split between this module and
``normalize.py``:

- ``strip_urls`` here removes explicit ``http(s)://`` links wholesale
  (typically bibliography/footnote noise that shouldn't be spoken at all).
- ``normalize.py`` separately reduces any *remaining* URL-shaped text
  (bare domains like ``example.com`` that were never wrapped in a protocol,
  or anything this pass didn't touch) to just its domain, so it's still
  speakable inline in a sentence.
"""

from __future__ import annotations

import re
import unicodedata

from .extract import SUPERSCRIPT_END, SUPERSCRIPT_START

_SOFT_HYPHEN = "­"

_SUPERSCRIPT_RE = re.compile(f"{SUPERSCRIPT_START}.*?{SUPERSCRIPT_END}")

# [12]  [3-5]  [3,5]  [3, 5, 9]  [12]-[14] style bracket citations
_BRACKET_CITATION_RE = re.compile(r"\[\s*\d+(?:\s*[-–,]\s*\d+)*\s*\]")

# (Smith et al., 2020) / (Smith & Jones, 2020) / (Smith, 2020) / (Smith and Jones, 2020a)
_AUTHOR_YEAR_RE = re.compile(
    r"\("
    r"[A-Z][\w'-]*"
    r"(?:\s+et al\.?|\s+(?:and|&)\s+[A-Z][\w'-]*|(?:,\s*[A-Z][\w'-]*)*)?"
    r",?\s*\d{4}[a-z]?\)"
)

# Lazy, stopping before trailing sentence punctuation so "See https://x.org/a."
# keeps its period (and the sentence boundary).
_URL_RE = re.compile(r"https?://\S+?(?=[.,;:!?)\"']*(?:\s|$))")

# Common hyphen-compound prefixes: keep the hyphen when the word before it
# looks like one of these (short prefix), rather than treating the line
# break as pure PDF line-wrap hyphenation.
_COMPOUND_PREFIXES = {
    "self", "well", "non", "pre", "post", "re", "co", "cross", "multi",
    "half", "all", "ex", "semi", "sub", "inter", "anti", "mid", "quasi",
    "pro", "un", "over", "under", "out", "up", "down",
}

_WORD_RE = re.compile(r"[A-Za-z]+$")


def nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def strip_soft_hyphens(text: str) -> str:
    return text.replace(_SOFT_HYPHEN, "")


def collapse_whitespace(text: str) -> str:
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def strip_superscript_markers(text: str) -> str:
    return _SUPERSCRIPT_RE.sub("", text)


def strip_citations(text: str) -> str:
    text = _BRACKET_CITATION_RE.sub("", text)
    text = _AUTHOR_YEAR_RE.sub("", text)
    return text


def strip_urls(text: str) -> str:
    return _URL_RE.sub("", text)


def _is_compound_prefix(word: str) -> bool:
    return word.lower() in _COMPOUND_PREFIXES


def dehyphenate_join(prev_line: str, next_line: str) -> str:
    """Join two consecutive lines from the same box, handling line-wrap
    hyphenation. ``prev_line``/``next_line`` should already be NFKC + soft
    hyphen cleaned.
    """
    prev = prev_line.rstrip()
    nxt = next_line.lstrip()
    if not prev:
        return nxt
    if not nxt:
        return prev
    if prev.endswith("-") and not prev.endswith("--") and nxt[:1].isalpha() and nxt[:1].islower():
        m = _WORD_RE.search(prev[:-1])
        word_before = m.group(0) if m else ""
        if word_before and _is_compound_prefix(word_before):
            # real compound hyphen (e.g. "self-" + "aware"): keep the hyphen
            return prev + nxt
        # PDF line-wrap hyphenation: drop the hyphen and join directly
        return prev[:-1] + nxt
    return prev + " " + nxt


def join_lines(lines: list[str]) -> str:
    """Join a box's cleaned lines into one paragraph string."""
    result = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if not result:
            result = line
        else:
            result = dehyphenate_join(result, line)
    return result


_SENTENCE_END_CHARS = '.?!:"”’\'』」'


def should_stitch(prev_block_text: str, next_block_text: str) -> bool:
    """True if the last paragraph on page n should be joined with the first
    speakable paragraph on page n+1 (mid-sentence page break)."""
    prev = prev_block_text.rstrip()
    nxt = next_block_text.lstrip()
    if not prev or not nxt:
        return False
    if prev[-1] in _SENTENCE_END_CHARS:
        return False
    first = nxt[0]
    return first.isalpha() and first.islower()


def stitch(prev_block_text: str, next_block_text: str) -> str:
    """Join a paragraph across a page break, the way two lines inside a page
    are joined: a word hyphenated at the break becomes one word again."""
    return dehyphenate_join(prev_block_text, next_block_text)


def clean_line_text(text: str) -> str:
    text = nfkc(text)
    text = strip_soft_hyphens(text)
    return text


def clean_box_text(raw_lines: list[str]) -> str:
    """Full clean pipeline for one box's raw lines -> one cleaned paragraph string."""
    cleaned_lines = [clean_line_text(l) for l in raw_lines]
    joined = join_lines(cleaned_lines)
    joined = strip_superscript_markers(joined)
    joined = strip_citations(joined)
    joined = strip_urls(joined)
    joined = collapse_whitespace(joined)
    return joined
