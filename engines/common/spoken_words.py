"""Which phonemes belong to which word, for engines that phonemize a whole
sentence at once (espeak-ng) and predict a duration per phoneme.

The phonemes of a sentence have a space between most words, but not all:
espeak-ng runs little words together ("de la" -> "dela") and says a number or
an abbreviation in several. So every word is also phonemized alone, and the
two are laid side by side (edit distance): where one word's phonemes end and
the next one's begin is where the words meet. With those, the durations give
every word its place in the audio, as they do for English.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

from common.schemas import WordTiming

_SKIP = frozenset("ˈˌ")  # a word alone is stressed where it isn't in a sentence
_WORD = re.compile(r"[^\s—–]+|[—–]+")  # "said—and" is two words
_LETTER = re.compile(r"[^\W_]")
_END = "\0"  # after each word
_PUNCT = frozenset(".,;:!?…—“”()\"'")


@dataclass
class Token:
    """A word and its phonemes; what `frontend.join_timestamps` reads."""

    text: str
    phonemes: str
    whitespace: str = " "
    start_ts: float | None = None
    end_ts: float | None = None


def _swap(a: str, b: str) -> float:
    """What it costs to take phoneme `b` for `a`."""
    if a == b:
        return 0.0
    if a in (_END, " ") and b == " ":
        return 0.0 if a == _END else 0.2
    if a in (_END, " ") or b == " " or (a in _PUNCT) != (b in _PUNCT):
        return 9.0
    return 1.0


def _drop(a: str) -> float:
    return 1.2 if a == _END else 0.6 if a in _PUNCT or a == " " else 1.0


def _extra(b: str) -> float:
    return 0.05 if b in _SKIP else 0.6 if b in _PUNCT else 1.0


def ranges(alone: list[str], phonemes: str) -> list[tuple[int, int]]:
    """`[start, end)` in `phonemes` of each word, given each word's phonemes
    `alone`. In order, not overlapping; what is between two is a space."""
    if not alone:
        return []
    a = [c for i, w in enumerate(alone) for c in ([_END] if i else []) + [c for c in w if c not in _SKIP]]
    b = phonemes
    extra = [_extra(c) for c in b]
    row = [0.0]
    for x in extra:
        row.append(row[-1] + x)
    steps: list[bytearray] = []
    costs: dict[str, tuple[float, list[float]]] = {}
    for c in a:
        if c not in costs:
            costs[c] = (_drop(c), [_swap(c, x) for x in b])
        drop, swap = costs[c]
        above, diagonal = row, row[0]
        left = diagonal + drop
        row = [left]
        step = bytearray(len(b) + 1)  # 0: a dropped, 1: a is b, 2: b is extra
        for j in range(len(b)):
            best, how = diagonal + swap[j], 1
            diagonal = above[j + 1]
            if diagonal + drop < best:
                best, how = diagonal + drop, 0
            if left + extra[j] < best:
                best, how = left + extra[j], 2
            row.append(best)
            step[j + 1] = how
            left = best
        steps.append(step)
    ends: list[tuple[int, int]] = []  # where a word ends, and where the next begins
    i, j = len(a), len(b)
    while i:
        how = steps[i - 1][j]
        if how == 2:
            j -= 1
            continue
        if a[i - 1] == _END:
            ends.append((j - 1, j) if how == 1 else (j, j))
        i -= 1
        j -= how
    ends.reverse()
    starts = [0] + [s for _, s in ends]
    out = list(zip(starts, [e for e, _ in ends] + [len(b)]))
    # A stress mark is said with what follows it.
    for n in range(len(out) - 1):
        (s, e), (s2, e2) = out[n], out[n + 1]
        while e > s and e == s2 and b[e - 1] in _SKIP:
            e, s2 = e - 1, s2 - 1
        out[n], out[n + 1] = (s, e), (s2, e2)
    return out


def tokens(text: str, phonemes: str, say: Callable[[list[str]], list[str]]) -> list[Token]:
    """Tokens whose phonemes and whitespace joined are `phonemes`: one per
    word of `text` (between spaces or dashes), and one for the marks before or after
    it, so that a pause at a comma isn't part of the word. `say` gives each
    word's own phonemes."""
    words = _WORD.findall(text)
    if not words or not phonemes:
        return []
    out: list[Token] = []
    at = 0
    for word, (start, end) in zip(words, ranges(say(words), phonemes)):
        if out and start > at:
            out[-1].whitespace = phonemes[at:start]
        out += _without_marks(word, phonemes[start:end])
        at = end
    return out


def _without_marks(word: str, phonemes: str) -> list[Token]:
    letters = [m.start() for m in _LETTER.finditer(word)]
    sounds = [i for i, c in enumerate(phonemes) if c not in _PUNCT]
    if not letters or not sounds:
        return [Token(word, phonemes, "")]
    # A combining mark can end a word (Hindi vowels).
    first, last = letters[0], letters[-1] + 1
    while last < len(word) and unicodedata.category(word[last])[0] == "M":
        last += 1
    parts = [
        Token(word[:first], phonemes[: sounds[0]], ""),
        Token(word[first:last], phonemes[sounds[0] : sounds[-1] + 1], ""),
        Token(word[last:], phonemes[sounds[-1] + 1 :], ""),
    ]
    # Phonemes always stay with something.
    if not parts[0].text:
        parts[1].phonemes = parts[0].phonemes + parts[1].phonemes
    if not parts[2].text:
        parts[1].phonemes += parts[2].phonemes
    return [p for p in parts if p.text]


def has_letter(text: str) -> bool:
    """Whether there is a letter or digit in it."""
    return bool(_LETTER.search(text))


def fill_timestamps(tokens: list, duration: float) -> list[tuple[float, float]]:
    """Return a (start, end) pair per token, all floats, never None.

    Tokens with native `start_ts`/`end_ts` (from `join_timestamps`) are kept
    as-is; gaps (typically punctuation, whose phonemes are empty so the
    aligner skips them) are filled by distributing the surrounding known
    interval proportionally by character length.
    """
    n = len(tokens)
    if n == 0:
        return []

    known = [
        i for i, t in enumerate(tokens) if t.start_ts is not None and t.end_ts is not None
    ]
    if not known:
        # No native timing at all (shouldn't normally happen) — spread
        # proportionally across the whole chunk by character length.
        total_len = sum(max(len(t.text), 1) for t in tokens) or 1
        out: list[tuple[float, float]] = []
        acc = 0.0
        for t in tokens:
            w = max(len(t.text), 1) / total_len
            s, acc = acc, acc + w * duration
            out.append((s, acc))
        return out

    out_: list[tuple[float, float]] = [(0.0, 0.0)] * n
    for i in known:
        out_[i] = (tokens[i].start_ts, tokens[i].end_ts)

    def spread(indices: list[int], start_bound: float, end_bound: float) -> None:
        if not indices:
            return
        span = max(end_bound - start_bound, 0.0)
        total_len = sum(max(len(tokens[j].text), 1) for j in indices) or 1
        acc = start_bound
        for j in indices:
            w = max(len(tokens[j].text), 1) / total_len
            s, acc = acc, acc + w * span
            out_[j] = (s, acc)

    first = known[0]
    if first > 0:
        spread(list(range(0, first)), 0.0, out_[first][0])

    for a, b in zip(known, known[1:]):
        if b - a > 1:
            spread(list(range(a + 1, b)), out_[a][1], out_[b][0])

    last = known[-1]
    if last < n - 1:
        spread(list(range(last + 1, n)), out_[last][1], duration)

    return out_


def word_timings(text: str, tokens: list, duration: float, offset: float, cursor: int) -> tuple[list[WordTiming], int]:
    """The words among `tokens` (one model run of `duration` seconds that
    starts at `offset`), with their place in `text` from `cursor` on, and
    where the next run's tokens start."""
    out: list[WordTiming] = []
    for token, (s, e) in zip(tokens, fill_timestamps(tokens, duration)):
        if not token.text:
            continue
        at = text.find(token.text, cursor)
        if at == -1:  # not literally in the text ahead (normalization drift)
            at = cursor
        cursor = min(at + len(token.text), len(text))
        if has_letter(text[at:cursor]):
            out.append(WordTiming(w=text[at:cursor], s=offset + s, e=offset + e, char_start=at, char_end=cursor))
    return out, cursor
