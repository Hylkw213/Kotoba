"""Is a book's text damaged: a bad scan somebody turned into an e-book?

Bad text recognition cuts words in two ("inves tors", "w ith"). What it cut
is found with the book itself, so in any language that puts spaces between
its words: two neighbours that written as one are a word the book uses, and
uses clearly more often than one of the halves.

A normal book has almost none ("may be", "a round": under 0.2 per 1000 words
in every one of 70 real books); the bad scan this was made for has 46.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

_WORD_RE = re.compile(r"[^\W\d_]+")
#: Cut words per 1000 words from which a text counts as damaged.
CUT_PER_1000 = 5.0
#: And at least this many: a few odd ones in a short text say nothing.
MIN_CUT = 20
#: Shorter joined words are too often there by chance ("a" + "n").
_MIN_JOINED = 4
_MIN_USES = 3


def cut_words(texts: Iterable[str]) -> tuple[int, int]:
    """How many words are cut in two, and how many words there are."""
    uses: Counter[str] = Counter()
    pairs: Counter[tuple[str, str]] = Counter()
    for text in texts:
        before, end = None, -1
        for m in _WORD_RE.finditer(text):
            word = m[0].lower()
            uses[word] += 1
            # The second half of a cut word never has a capital.
            if before is not None and m[0] == word and text[end : m.start()] == " ":
                pairs[before, word] += 1
            before, end = word, m.end()
    cut = 0
    for (a, b), n in pairs.items():
        joined = uses.get(a + b, 0)
        if len(a) + len(b) >= _MIN_JOINED and joined >= _MIN_USES and 2 * min(uses[a], uses[b]) < joined:
            cut += n
    return cut, uses.total()


def is_damaged(texts: Iterable[str]) -> bool:
    cut, words = cut_words(texts)
    return cut >= MIN_CUT and cut * 1000 >= CUT_PER_1000 * words
