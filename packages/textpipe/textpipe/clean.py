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
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path

from .extract import SUPERSCRIPT_END, SUPERSCRIPT_START
from .language import join_lines as _join_cjk

# Soft hyphen, zero-width space, word joiner, byte order mark: where a line may
# or may not break. The voice stops at them in the middle of a word.
_SOFT_HYPHEN = "[\u00ad\u200b\u2060\ufeff]"

_SUPERSCRIPT_RE = re.compile(f"{SUPERSCRIPT_START}.*?{SUPERSCRIPT_END}")


def _with_separators(citation: str) -> re.Pattern[str]:
    """One or more of `citation`, with what stands between them ("[3], [4]",
    "[1]–[3]", "[5] and [6]") and the space before, which would else be left
    behind ("the disease , ."). The space stays when a word follows at once."""
    several = rf"(?>{citation}(?:\s{{0,4}}(?:[-–—,;]|,?\s?(?:and|&)(?=[\s\[(]))?\s{{0,4}}{citation})*)"
    return re.compile(rf"\s{{0,4}}{several}(?![\w(\[])|{several}")


# [12]  [3-5]  [3,5]  [3, 5, 9]  [12]-[14] style bracket citations
_BRACKET_CITATION_RE = _with_separators(r"\[\s*\d+(?:\s*[-–,]\s*\d+)*\s*\]")

# (Smith et al., 2020) / (Smith & Jones, 2020) / (Smith, 2020) / (Smith and Jones, 2020a)
_AUTHOR_YEAR_RE = _with_separators(
    r"\("
    r"[A-Z][\w'-]*"
    r"(?:\s+et al\.?|\s+(?:and|&)\s+[A-Z][\w'-]*|(?:,\s*[A-Z][\w'-]*)*)?"
    r",?\s*\d{4}[a-z]?\)"
)

# Lazy, stopping before trailing sentence punctuation so "See https://x.org/a."
# keeps its period (and the sentence boundary).
_URL_RE = re.compile(r"https?://\S+?(?=[.,;:!?)\"']*(?:\s|$))")

# What `clean_box_text` takes out, in its order (`positions.py` does the same).
DELETED_PATTERNS = (_SUPERSCRIPT_RE, _BRACKET_CITATION_RE, _AUTHOR_YEAR_RE, _URL_RE)

# Last resort of `_keeps_hyphen`, for a word neither the document nor the
# word list knows. These are nearly always written with a hyphen...
_HYPHEN_PREFIXES = frozenset({"self", "well", "non", "half", "cross", "semi", "quasi", "mid"})
# ...and these only before a whole word: "co-adaptation", "ex-wife", but
# "ex-ponentiate" is one word cut in two. "pre", "re", "un", "inter" and the
# like are left out: modern spelling joins them.
_HYPHEN_PREFIXES_BEFORE_WORD = frozenset({"co", "multi", "all", "ex", "anti", "post"})

# Lowercase English words, one per line (scripts/gen_english_words.py).
_ENGLISH_WORDS_PATH = Path(__file__).parent / "data" / "english_words.txt"

# A word, with any hyphens and apostrophes inside it.
_TOKEN = r"[^\W\d_]+(?:['’-][^\W\d_]+)*"
_TOKEN_RE = re.compile(_TOKEN)
# The part of a word before a line-end hyphen. Searched for in the last
# `_MAX_WORD` characters only: `search` tries every start position, which on
# a whole paragraph, or a "word" of 100,000 letters, takes forever.
_WRAPPED_END_RE = re.compile(r"(" + _TOKEN + r")-$")
_MAX_WORD = 100


# Full-width punctuation that NFKC would turn into ASCII.
_WIDE_RE = re.compile(r"([，？！：；（）]+)")
# Chinese and Japanese writing, with the punctuation only they have.
_CJK_RE = re.compile(r"[\u3000-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f\U00020000-\U0003ffff]")

_KANA_RE = re.compile(r"[\u3041-\u30ff]")


def keeps_wide(text: str) -> bool:
    """Whether full-width punctuation belongs in `text`: it is Chinese or
    Japanese, or has no letters that say otherwise."""
    return bool(_CJK_RE.search(text)) or not any(c.isalpha() for c in text)


# NFKC would lose what these mean: "2½" becomes "21⁄2" "10⁶" "106" and "1º" "1o".
_KEPT = "½⅓⅔¼¾⅕⅖⅗⅘⅙⅚⅐⅛⅜⅝⅞⅑⅒" + "⁰¹²³⁴⁵⁶⁷⁸⁹⁻" + "ºª"
_KEPT_RE = re.compile(f"([{_KEPT}])")


def _to_nfkc(text: str) -> str:
    if not _KEPT_RE.search(text):
        return unicodedata.normalize("NFKC", text)
    return "".join(p if p in _KEPT else unicodedata.normalize("NFKC", p) for p in _KEPT_RE.split(text) if p)


def nfkc(text: str, wide: bool | None = None) -> str:
    """NFKC, but Chinese and Japanese text keeps its `，？！：；（）`. `wide`
    says so for a piece of a line (`keeps_wide` of the whole line)."""
    if _WIDE_RE.search(text) and (keeps_wide(text) if wide is None else wide):
        parts = _WIDE_RE.split(text)
        parts[::2] = [_to_nfkc(part) for part in parts[::2]]
        text = "".join(parts)
    else:
        text = _to_nfkc(text)
    # Of the radical some PDFs have instead (U+2F3E), NFKC makes the Chinese one.
    return text.replace("戶", "戸") if "戶" in text and _KANA_RE.search(text) else text


def strip_soft_hyphens(text: str) -> str:
    return _SOFT_HYPHEN_RE.sub("", text)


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


@lru_cache(maxsize=1)
def _english_words() -> frozenset[str]:
    return frozenset(_ENGLISH_WORDS_PATH.read_text(encoding="ascii").split())


def count_words(lines: Iterable[str]) -> Counter[str]:
    """How often each word is written in `lines`, lowercased, hyphens kept
    ("pre-trained" is one word). A word cut off by a hyphen at the end of a
    line isn't counted: how it is written is what `dehyphenate_join` uses
    these counts to find out."""
    counts: Counter[str] = Counter()
    after_wrap = False
    for line in lines:
        line = clean_line_text(line).strip().lower()
        end = len(line)
        if m := _WRAPPED_END_RE.search(line, max(0, end - _MAX_WORD)):
            end = m.start()
        words = _TOKEN_RE.findall(line, 0, end)
        counts.update(words[1:] if after_wrap else words)
        after_wrap = end < len(line)
    return counts


def _keeps_hyphen(before: str, after: str, word_counts: Mapping[str, int] | None) -> bool:
    """Whether the hyphen between `before` and `after`, at the end of a line,
    belongs to the word ("self-aware") or only marks the line break
    ("pre-dicts"). In order: how the document writes the word elsewhere, an
    English word list, the prefix. The first works in any language."""
    joined = (before + after).lower()
    if word_counts:
        as_one = word_counts.get(joined, 0)
        hyphenated = word_counts.get(f"{before}-{after}".lower(), 0)
        if as_one != hyphenated:
            return hyphenated > as_one
    if joined in _english_words():
        return False
    prefix = before.lower().rsplit("-", 1)[-1]
    if prefix in _HYPHEN_PREFIXES:
        return True
    # "co-author's", "multi-task-based": the part right after the break decides.
    stem = re.split(r"['’-]", after.lower(), maxsplit=1)[0]
    return prefix in _HYPHEN_PREFIXES_BEFORE_WORD and stem in _english_words()


def dehyphenate_join(prev_line: str, next_line: str, word_counts: Mapping[str, int] | None = None) -> str:
    """Join two consecutive lines from the same box, handling line-wrap
    hyphenation. ``prev_line``/``next_line`` should already be NFKC + soft
    hyphen cleaned. ``word_counts`` (`count_words` over the document) lets
    the document's own spelling decide about a hyphen.
    """
    prev = prev_line.rstrip()
    nxt = next_line.lstrip()
    if not prev:
        return nxt
    if not nxt:
        return prev
    if prev.endswith("-") and not prev.endswith("--") and nxt[:1].isalpha() and nxt[:1].islower():
        before = _WRAPPED_END_RE.search(prev, max(0, len(prev) - _MAX_WORD))
        after = _TOKEN_RE.match(nxt)
        if before and after and _keeps_hyphen(before.group(1), after.group(0), word_counts):
            # real compound hyphen (e.g. "self-" + "aware"): keep the hyphen
            return prev + nxt
        # PDF line-wrap hyphenation: drop the hyphen and join directly
        return prev[:-1] + nxt
    if "\n" not in _join_cjk(f"{prev[-1]}\n{nxt[0]}"):
        return prev + nxt
    return prev + " " + nxt


def join_lines(lines: list[str], word_counts: Mapping[str, int] | None = None) -> str:
    """Join a box's cleaned lines into one paragraph string."""
    result = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if not result:
            result = line
        else:
            result = dehyphenate_join(result, line, word_counts)
    return result


_SENTENCE_END_CHARS = '.?!:"”’\'』」。？！：'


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
    if _CJK_RE.match(prev[-1]) and _CJK_RE.match(first):
        return True  # no capitals to go by, but no full stop either
    return first.isalpha() and first.islower()


def stitch(prev_block_text: str, next_block_text: str, word_counts: Mapping[str, int] | None = None) -> str:
    """Join a paragraph across a page break, the way two lines inside a page
    are joined: a word hyphenated at the break becomes one word again."""
    return dehyphenate_join(prev_block_text, next_block_text, word_counts)


def clean_line_text(text: str, wide: bool | None = None) -> str:
    text = nfkc(text, wide)
    text = strip_soft_hyphens(text)
    return text


def clean_box_text(raw_lines: list[str], word_counts: Mapping[str, int] | None = None) -> str:
    """Full clean pipeline for one box's raw lines -> one cleaned paragraph string."""
    cleaned_lines = [clean_line_text(l) for l in raw_lines]
    joined = join_lines(cleaned_lines, word_counts)
    for pattern in DELETED_PATTERNS:
        joined = pattern.sub("", joined)
    joined = collapse_whitespace(joined)
    return joined


def _clean_with_origins(line: str) -> tuple[str, list[int]]:
    """`clean_box_text([line])` for a line without line breaks, done step by
    step to know which character of `line` each resulting one came from."""
    chars: list[str] = []
    origins: list[int] = []
    wide = keeps_wide(line)
    start = 0
    while start < len(line):
        # A letter and its combining marks are normalized together.
        end = start + 1
        while end < len(line) and unicodedata.combining(line[end]):
            end += 1
        for c in nfkc(line[start:end], wide):
            chars.append(c)
            origins.append(start)
        start = end
    text = "".join(chars)

    def delete(pattern: re.Pattern[str]) -> None:
        nonlocal text, origins
        pos = 0
        kept: list[tuple[int, int]] = []
        for m in pattern.finditer(text):
            kept.append((pos, m.start()))
            pos = m.end()
        kept.append((pos, len(text)))
        text, origins = "".join(text[a:b] for a, b in kept), [o for a, b in kept for o in origins[a:b]]

    for pattern in (_SOFT_HYPHEN_RE, _OUTER_SPACE_RE, _SUPERSCRIPT_RE, _BRACKET_CITATION_RE, _AUTHOR_YEAR_RE, _URL_RE):
        delete(pattern)
    delete(_EXTRA_SPACE_RE)
    delete(_OUTER_SPACE_RE)
    return text.replace("\t", " "), origins


_SOFT_HYPHEN_RE = re.compile(_SOFT_HYPHEN)
_OUTER_SPACE_RE = re.compile(r"\A\s+|\s+\Z")
_EXTRA_SPACE_RE = re.compile(r"(?<=[ \t])[ \t]+")


def move_ranges(line: str, cleaned: str, ranges: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """`ranges` of `line` (start, end, anything) as ranges of `cleaned`,
    which is `clean_box_text([line])`. Ranges of which nothing is left are
    dropped -- and all of them if the characters can't be followed, as a
    range in the wrong place is worse than none."""
    if line == cleaned:
        return list(ranges)
    text, origins = _clean_with_origins(line)
    if text != cleaned:
        return []
    moved = []
    for start, end, style in ranges:
        a, b = bisect_left(origins, start), bisect_left(origins, end)
        while a < b and text[a].isspace():
            a += 1
        while a < b and text[b - 1].isspace():
            b -= 1
        if a < b:
            moved.append((a, b, style))
    return moved
