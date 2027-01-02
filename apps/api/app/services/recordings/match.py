"""Which stretch of a recording is which part of the book.

Two long lists of words: the book's, and what a recognizer heard
(`hear`). They are mostly the same and in the same order, but both have things
the other lacks: a title page nobody reads aloud, "This is a LibriVox
recording", footnotes, a misheard name every other line.

1. `pair_words`: word sequences that are in both lists exactly once pin the two
   together. The longest chain of those that runs forward in both is kept, and
   between two pins the same is done again with shorter sequences. Only the
   small stretches left over are compared word by word. So twenty hours take a
   second or two, and a passage that is missing from either side just stays
   unpaired.
2. `place_parts`: a part (chunk) is *read* when enough of its words were heard,
   or when it lies between two parts that were and there is speech enough for
   it. Every part that is read gets a stretch of the recording, and the
   stretches follow each other without holes: nothing the reader says is lost.
   The cuts are made where it is quiet.
3. Each word gets the time it was heard. One that wasn't paired shares the time
   between its neighbours.

Pure, apart from numpy. Times are in milliseconds in the recording, cuts in
20 ms frames.
"""

from __future__ import annotations

import bisect
import difflib
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

FRAME_MS = 20
_CJK = "\u3005-\u3007\u3041-\u309f\u30a1-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
# A word, without what separates words: "well--then" is two, "to-morrow" one.
# A character in Chinese or Japanese.
_UNIT_RE = re.compile(rf"[{_CJK}]|(?:(?![{_CJK}])[^\W_])+(?:[.,:'’\-](?:(?![{_CJK}])[^\W_])+)*")
_TOKEN_RE = re.compile(r"\S+")

# Under this share of a part's words heard it isn't read, unless what is around it says so.
READ_SHARE = 0.5
# A skipped part between two read ones is garbled, not left out, when the
# speech there is at least this share of how long the part should take.
GARBLED_SHARE = 0.6
# A word's time can be this far off at the start of a file.
BREAK_SLACK_MS = 300
# A part of at most this many words can be a chapter's title.
TITLE_WORDS = 8
# More cells than this are not compared word by word.
MAX_CELLS = 4_000_000


def normalize(word: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", word).casefold() if ch.isalnum())


_NUMBERS = {
    w: str(n + 1)
    for n, w in enumerate(
        "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
        "eighteen nineteen twenty".split()
    )
}
_ROMAN_RE = re.compile(r"(?=[IVXL])(XL|L?X{0,3})(IX|IV|V?I{0,3})\.?", re.IGNORECASE)
_BEFORE_A_NUMBER = {"chapter", "stave", "book", "part", "act", "scene", "volume", "section", "canto", "letter"}


def _roman(text: str) -> str | None:
    """"XIV." -> "14"; None for anything else."""
    m = _ROMAN_RE.fullmatch(text.strip())
    if m is None:
        return None
    values = {"i": 1, "v": 5, "x": 10, "l": 50}
    digits = [values[c] for c in text.strip().rstrip(".").lower()]
    return str(sum(-d if d < max(digits[i:]) else d for i, d in enumerate(digits)))


@dataclass(frozen=True)
class Unit:
    text: str  # normalized
    start: int  # in the part's text
    end: int


def units_of(text: str) -> list[Unit]:
    """"Chapter IV" and "Chapter four" are both "chapter 4" here."""
    out: list[Unit] = []
    alone = _roman(text) is not None
    for m in _UNIT_RE.finditer(text):
        word = normalize(m.group())
        if word and (alone or (out and out[-1].text in _BEFORE_A_NUMBER)):
            word = _roman(m.group()) or word
        if word:
            out.append(Unit(_NUMBERS.get(word, word), m.start(), m.end()))
    return out


@dataclass(frozen=True)
class Heard:
    text: str  # normalized
    s: int  # ms
    e: int


def heard_units(words: Sequence[Sequence[Any]]) -> list[Heard]:
    """`[[word, start_ms, end_ms], ...]` as units; the ones in one word share its time."""
    out: list[Heard] = []
    before = 0
    for word, s, e in words:
        s = max(int(s), before)
        e = max(int(e), s)
        units = units_of(word)
        step = (e - s) / max(1, len(units))
        out += [Heard(u.text, round(s + i * step), round(s + (i + 1) * step)) for i, u in enumerate(units)]
        before = s
    return out


# -- 1. pairing words ---------------------------------------------------------


def _once(words: Sequence[str], n: int, lo: int, hi: int) -> dict[tuple[str, ...], int]:
    """The sequences of `n` words in `words[lo:hi]` that are there once -> where."""
    at: dict[tuple[str, ...], int] = {}
    for i in range(lo, hi - n + 1):
        key = tuple(words[i : i + n])
        at[key] = -1 if key in at else i
    return {k: i for k, i in at.items() if i >= 0}


def _chain(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The longest run of `pairs` (sorted by the first) that also goes up in the second."""
    tails: list[int] = []
    at: list[int] = []
    back = [-1] * len(pairs)
    for k, (_, b) in enumerate(pairs):
        i = bisect.bisect_left(tails, b)
        if i == len(tails):
            tails.append(b)
            at.append(k)
        else:
            tails[i] = b
            at[i] = k
        back[k] = at[i - 1] if i else -1
    out = []
    k = at[-1] if at else -1
    while k >= 0:
        out.append(pairs[k])
        k = back[k]
    return out[::-1]


def pair_words(book: Sequence[str], heard: Sequence[str]) -> list[int]:
    """For every word of the book the index of the heard word it is, or -1."""
    found = [-1] * len(book)
    todo = [(0, len(book), 0, len(heard), 6)]
    while todo:
        a0, a1, b0, b1, n = todo.pop()
        # Equal from either end: no search needed (not at the top, where the
        # two can begin with entirely different things).
        while a0 < a1 and b0 < b1 and n < 6 and book[a0] == heard[b0]:
            found[a0] = b0
            a0, b0 = a0 + 1, b0 + 1
        while a0 < a1 and b0 < b1 and n < 6 and book[a1 - 1] == heard[b1 - 1]:
            a1, b1 = a1 - 1, b1 - 1
            found[a1] = b1
        if a0 >= a1 or b0 >= b1:
            continue
        if n <= 2:
            if (a1 - a0) * (b1 - b0) <= MAX_CELLS:
                blocks = difflib.SequenceMatcher(None, book[a0:a1], heard[b0:b1], autojunk=False).get_matching_blocks()
                for a, b, size in blocks:
                    for k in range(size):
                        found[a0 + a + k] = b0 + b + k
            continue
        theirs = _once(heard, n, b0, b1)
        pins = _chain([(i, theirs[k]) for k, i in _once(book, n, a0, a1).items() if k in theirs])
        if not pins:
            todo.append((a0, a1, b0, b1, n - 1))
            continue
        a, b = a0, b0
        for i, j in pins:
            if i < a or j < b:
                # Overlaps the pin before it: the rest of it, if it goes on.
                if i - a == j - b and i + n > a:
                    i, j = a, b
                    size = pins_end(i, j, book, heard, a1, b1)
                    for k in range(size):
                        found[i + k] = j + k
                    a, b = i + size, j + size
                continue
            todo.append((a, i, b, j, n - 1))
            size = pins_end(i, j, book, heard, a1, b1)
            for k in range(size):
                found[i + k] = j + k
            a, b = i + size, j + size
        todo.append((a, a1, b, b1, n - 1))
    return _forward(found)


def pins_end(i: int, j: int, book: Sequence[str], heard: Sequence[str], a1: int, b1: int) -> int:
    """How many words on from `i` and `j` the two stay equal."""
    k = 0
    while i + k < a1 and j + k < b1 and book[i + k] == heard[j + k]:
        k += 1
    return k


def _forward(found: list[int]) -> list[int]:
    last = -1
    for i, j in enumerate(found):
        if j >= 0:
            if j <= last:
                found[i] = -1
            else:
                last = j
    return found


# -- 2. placing the parts -----------------------------------------------------


@dataclass
class Placed:
    """A part's stretch of the recording."""

    id: str
    start: int  # frames
    end: int
    words: list[dict[str, Any]]  # as in a sidecar: `w`, `s`, `e` (seconds into the part), `char_start`, `char_end`
    heard: int  # words of it that were heard
    total: int


@dataclass
class Match:
    parts: list[Placed] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    # Until here the book can be placed; the rest waits for more of the recording.
    until_part: int = 0
    words: int = 0  # of the parts that are read
    words_heard: int = 0
    book_words: int = 0  # of all parts
    speech_words: int = 0  # everything that was said
    speech_used: int = 0  # of that, in the book
    # Long stretches of speech that aren't in the book: [from_s, to_s].
    extra: list[list[float]] = field(default_factory=list)

    @property
    def share_of_speech(self) -> float:
        """How much of what is said is in the book: low for another book."""
        return self.speech_used / self.speech_words if self.speech_words else 0.0

    @property
    def share_of_book(self) -> float:
        return self.words / self.book_words if self.book_words else 0.0


def _quietest(levels: np.ndarray, lo_ms: float, hi_ms: float) -> int:
    """The frame border in the quietest place between two times."""
    lo, hi = int(lo_ms // FRAME_MS), int(-(-hi_ms // FRAME_MS))
    lo, hi = max(0, lo), min(len(levels), max(hi, lo + 1))
    if hi - lo <= 2:
        return min(len(levels), max(0, (lo + hi) // 2))
    # Smoothed over 60 ms, and of equally quiet places the middle one.
    a = np.convolve(np.pad(levels[lo:hi].astype(np.float32), 1, mode="edge"), np.ones(3) / 3, "valid")
    near = np.flatnonzero(a <= a.min() + 8)
    return lo + int(near[len(near) // 2])


def _cut(heard: list[Heard], levels: np.ndarray, last: int, first: int, tail: float, head: float) -> int:
    """Where one part ends and the next begins: after heard word `last` and
    before `first`. `tail`, `head`: how many words of the two parts
    weren't paired there. Words that are in neither part go where the longest
    silence puts them."""
    between = first - last - 1
    candidates = range(last, first)
    if between > 0:
        extra = between - tail - head
        want_lo, want_hi = (last + tail, last + tail + extra) if extra > 0 else (last + between * tail / max(tail + head, 1),) * 2
        best, best_score = last, -1e9
        for k in candidates:
            pause = min(1500, heard[k + 1].s - heard[k].e)
            off = max(want_lo - k, k - want_hi, 0)
            score = pause - 250 * off
            if score > best_score:
                best, best_score = k, score
        last = best
    e, s = heard[last].e, heard[last + 1].s
    if s - e < 120:  # the recognizer's times touch: look around them
        mid = (s + e) / 2
        e, s = max(mid - 150, heard[last].s), min(mid + 150, heard[last + 1].e)
    return _quietest(levels, e, s)


def place_parts(
    parts: Sequence[dict[str, Any]], words: Sequence[Sequence[Any]], levels: bytes, *, complete: bool = True,
    breaks: Sequence[int] = (),
) -> Match:
    """`parts`: the book's chunks in reading order (`id`, `text`). `words`, `levels`: see `hear`.
    `complete=False`: the recording goes on after these words. Then the last
    parts that were heard are left out, and so is what comes after them.
    `breaks`: the frames where a file or a chapter of the recording begins. What
    is said there but not in the book ("Chapter two, read by ...") goes with
    the right side of it."""
    heard = heard_units(words)
    loud = np.frombuffer(levels, np.uint8)
    units = [units_of(p["text"]) for p in parts]
    offsets = [0]
    for u in units:
        offsets.append(offsets[-1] + len(u))
    flat = [x.text for u in units for x in u]
    pairs = pair_words(flat, [h.text for h in heard])

    out = Match(book_words=len(flat), speech_words=len(heard), until_part=len(parts) if complete else 0)
    if not heard:
        out.unread = [p["id"] for p in parts] if complete else []
        return out

    ms_per_char = _pace(units, offsets, pairs, heard)
    read = _which_are_read(units, offsets, pairs, heard, ms_per_char)
    if not complete:
        # The last one can be cut off, and the one before it depends on where that starts.
        known = [i for i, r in enumerate(read) if r]
        stop = known[-2] if len(known) >= 2 else 0
        out.until_part = stop
        read = read[:stop] + [False] * (len(read) - stop)
    chosen = [i for i, r in enumerate(read) if r]
    out.unread = [parts[i]["id"] for i in range(out.until_part) if not read[i]]
    if not chosen:
        return out

    spans = {i: _span(offsets, pairs, i) for i in range(len(parts))}
    borders = _borders(chosen, complete, spans, units, offsets, pairs, heard, loud, breaks)
    # No room for it after all: a title that one stray word had put there.
    squeezed = {
        i for n, i in enumerate(chosen)
        if (borders[n + 1] - borders[n]) * FRAME_MS < 0.25 * ms_per_char * (units[i][-1].end - units[i][0].start)
        and sum(j >= 0 for j in pairs[offsets[i] : offsets[i + 1]]) < 0.7 * len(units[i])
    }
    if squeezed and len(squeezed) < len(chosen):
        chosen = [i for i in chosen if i not in squeezed]
        read = [r and i not in squeezed for i, r in enumerate(read)]
        borders = _borders(chosen, complete, spans, units, offsets, pairs, heard, loud, breaks)
        out.unread = [parts[i]["id"] for i in range(out.until_part) if not read[i]]

    used = {j for i in chosen for j in pairs[offsets[i] : offsets[i + 1]] if j >= 0}
    for n, i in enumerate(chosen):
        start, end = borders[n], borders[n + 1]
        mine = pairs[offsets[i] : offsets[i + 1]]
        got = sum(1 for j in mine if j >= 0)
        out.parts.append(Placed(
            parts[i]["id"], start, end,
            _word_times(parts[i]["text"], units[i], [heard[j] if j >= 0 else None for j in mine], start * FRAME_MS, end * FRAME_MS, loud),
            got, len(mine),
        ))
        out.words += len(mine)
        out.words_heard += got
    limit = borders[-1] * FRAME_MS
    out.speech_words = sum(1 for h in heard if h.s < limit) if not complete else len(heard)
    out.speech_used = len(used)
    out.extra = _extra(heard, used, limit)
    return out


def _pace(units: list[list[Unit]], offsets: list[int], pairs: list[int], heard: list[Heard]) -> float:
    """Milliseconds the reader takes per character, pauses included."""
    rates = []
    for i, u in enumerate(units):
        mine = [(k, j) for k, j in enumerate(pairs[offsets[i] : offsets[i + 1]]) if j >= 0]
        if len(mine) >= 8 and len(mine) >= 0.8 * len(u):
            (k0, j0), (k1, j1) = mine[0], mine[-1]
            chars = u[k1].end - u[k0].start
            if chars > 20:
                rates.append((heard[j1].e - heard[j0].s) / chars)
    return float(np.median(rates)) if rates else 65.0


def _span(offsets: list[int], pairs: list[int], i: int) -> tuple[int, int] | None:
    mine = [j for j in pairs[offsets[i] : offsets[i + 1]] if j >= 0]
    return (mine[0], mine[-1]) if mine else None


def _which_are_read(
    units: list[list[Unit]], offsets: list[int], pairs: list[int], heard: list[Heard], ms_per_char: float
) -> list[bool]:
    n = len(units)
    read = [False] * n
    for i, u in enumerate(units):
        mine = [j for j in pairs[offsets[i] : offsets[i + 1]] if j >= 0]
        if not u or not mine or len(mine) < READ_SHARE * len(u):
            continue
        # Said in one go, not put together from words minutes apart.
        chars = u[-1].end - u[0].start
        read[i] = heard[mine[-1]].e - heard[mine[0]].s <= 4 * ms_per_char * chars + 8000
    # A short one alone ("The End", a name) that fits somewhere by chance.
    sure = [i for i, r in enumerate(read) if r and len(units[i]) >= 6]
    for i in range(n):
        if read[i] and len(units[i]) < 4:
            k = bisect.bisect_left(sure, i)
            near = [x for x in sure[max(0, k - 1) : k + 1] if abs(x - i) <= 6]
            mine = _span(offsets, pairs, i)
            if mine is None or not any(
                abs(heard[(_span(offsets, pairs, x) or mine)[0]].s - heard[mine[0]].s) < 120_000 for x in near
            ):
                read[i] = False
    # What was misheard so badly that few words match.
    known = [i for i, r in enumerate(read) if r]
    for a, b in zip([-1, *known], [*known, n], strict=True):
        if b - a < 2 or a < 0 or b >= n:
            continue
        sa, sb = _span(offsets, pairs, a), _span(offsets, pairs, b)
        assert sa is not None and sb is not None
        speech = sum(heard[j].e - heard[j].s for j in range(sa[1] + 1, sb[0]))
        gap = [i for i in range(a + 1, b) if units[i]]
        need = sum((units[i][-1].end - units[i][0].start) * ms_per_char for i in gap)
        if gap and need and speech >= GARBLED_SHARE * need:
            for i in gap:
                read[i] = True
        # A short title in between: "CHAPTER IV." was heard as "Chapter 4".
        elif gap and sb[0] - sa[1] - 1 >= 2:
            last = gap[-1]
            if len(units[last]) <= 4 and _span(offsets, pairs, last) is not None:
                read[last] = True
    return read


def _borders(
    chosen: list[int], complete: bool, spans: dict[int, tuple[int, int] | None], units: list[list[Unit]],
    offsets: list[int], pairs: list[int], heard: list[Heard], loud: np.ndarray, breaks: Sequence[int],
) -> list[int]:
    """Where each of the parts `chosen` begins, and where the last one ends."""
    borders = [0]
    for a, b in zip(chosen, chosen[1:], strict=False):
        borders.append(max(borders[-1] + 1, _border(a, b, spans, units, offsets, pairs, heard, loud, breaks)))
    if complete:
        return [*borders, max(len(loud), borders[-1] + 1)]
    after = next(i for i in range(chosen[-1] + 1, len(units) + 1) if i == len(units) or spans[i] is not None)
    return [*borders, max(borders[-1] + 1, _border(chosen[-1], after, spans, units, offsets, pairs, heard, loud, breaks))]


def _border(
    a: int, b: int, spans: dict[int, tuple[int, int] | None], units: list[list[Unit]], offsets: list[int],
    pairs: list[int], heard: list[Heard], loud: np.ndarray, breaks: Sequence[int],
) -> int:
    """The frame where part `a` ends and `b` begins."""
    sa, sb = spans.get(a), spans.get(b)
    if sa is not None and sb is not None:
        mine, theirs = pairs[offsets[a] : offsets[a + 1]], pairs[offsets[b] : offsets[b + 1]]
        tail = next(k for k, j in enumerate(reversed(mine)) if j >= 0)
        head = next(k for k, j in enumerate(theirs) if j >= 0)
        for at in breaks:
            if heard[sa[1]].e - BREAK_SLACK_MS <= at * FRAME_MS <= heard[sb[0]].s + BREAK_SLACK_MS:
                return at
        # A title that says "Chapter 2", of which "chapter" was found in the
        # "End of chapter one" before the break.
        said = [j for j in theirs if j >= 0]
        if len(theirs) <= TITLE_WORDS:
            for at in breaks:
                if any(
                    heard[j].e - BREAK_SLACK_MS <= at * FRAME_MS <= heard[k].s + BREAK_SLACK_MS
                    for j, k in zip(said, said[1:], strict=False)
                ):
                    return at
        return _cut(heard, loud, sa[1], sb[0], tail, head)
    # One of them has no word that was heard: by the reader's pace, between
    # the nearest parts that have.
    left = a
    while spans.get(left) is None and left > 0:
        left -= 1
    right = b
    while right < len(units) and spans.get(right) is None:
        right += 1
    before_it, after_it = spans.get(left), spans.get(right)
    t0 = heard[before_it[1]].e if before_it else 0
    t1 = heard[after_it[0]].s if after_it else len(loud) * FRAME_MS
    chars = [max(1, sum(x.end - x.start for x in units[i])) for i in range(left, right)]
    if spans.get(left):
        chars[0] = 0
    before = sum(chars[: a - left + 1])
    at = t0 + (t1 - t0) * before / max(1, sum(chars))
    k = bisect.bisect_left([h.s for h in heard], at)
    lo, hi = max(1, k - 4), min(len(heard) - 1, k + 4)
    if lo <= hi:
        k = max(range(lo, hi + 1), key=lambda x: heard[x].s - heard[x - 1].e - abs(heard[x].s - at) / 8)
        return _quietest(loud, heard[k - 1].e, max(heard[k].s, heard[k - 1].e + 40))
    return _quietest(loud, at - 200, at + 200)


# -- 3. words -----------------------------------------------------------------


def _word_times(
    text: str, units: list[Unit], heard: list[Heard | None], start_ms: int, end_ms: int, loud: np.ndarray
) -> list[dict[str, Any]]:
    """The part's words with their times in it, in seconds."""
    if not units:
        return []
    length = max(0, end_ms - start_ms)
    times: list[tuple[float, float] | None] = [
        (min(max(h.s - start_ms, 0), length), min(max(h.e - start_ms, 0), length)) if h is not None else None for h in heard
    ]
    i = 0
    while i < len(units):
        if times[i] is not None:
            i += 1
            continue
        j = i
        while j < len(units) and times[j] is None:
            j += 1
        before, after = times[i - 1] if i else None, times[j] if j < len(units) else None
        chars = [units[k].end - units[k].start for k in range(i, j)]
        guess = sum(chars) * 65.0
        # At an end of the part there is often silence, or words that aren't in the book.
        lo = before[1] if before else max(0.0, (after[0] if after else length) - guess)
        hi = after[0] if after else min(float(length), lo + guess)
        hi = max(hi, lo)
        t = lo
        for k, c in zip(range(i, j), chars, strict=True):
            step = (hi - lo) * c / sum(chars)
            times[k] = (t, t + step)
            t += step
        i = j
    out: list[dict[str, Any]] = []
    tokens = [(m.start(), m.end()) for m in _TOKEN_RE.finditer(text)]
    k = 0
    for cs, ce in tokens:
        mine = []
        while k < len(units) and units[k].start < ce:
            mine.append(k)
            k += 1
        if not mine:
            continue
        if re.search(f"[{_CJK}]", text[cs:ce]):  # no spaces: character by character
            for n, u in enumerate(mine):
                s, e = times[u]  # type: ignore[misc]
                first = cs if n == 0 else units[u].start
                last = ce if n == len(mine) - 1 else units[mine[n + 1]].start
                out.append({"w": text[first:last], "s": s / 1000, "e": e / 1000, "char_start": first, "char_end": last})
            continue
        s, e = times[mine[0]][0], times[mine[-1]][1]  # type: ignore[index]
        out.append({"w": text[cs:ce], "s": s / 1000, "e": e / 1000, "char_start": cs, "char_end": ce})
    prev = 0.0
    for w in out:
        w["s"] = round(max(w["s"], prev), 3)
        w["e"] = round(max(w["e"], w["s"]), 3)
        prev = w["s"]
    return out


def _extra(heard: list[Heard], used: set[int], limit_ms: int) -> list[list[float]]:
    """Speech of 30 seconds or more that isn't in the book."""
    out: list[list[float]] = []
    first: int | None = None
    last = -1
    stray = 0
    for j, h in enumerate([*heard, Heard("", limit_ms, limit_ms)]):
        if h.s >= limit_ms or j in used:
            stray += 1
            # A few words that fit by chance don't end it.
            if stray < 4 and h.s < limit_ms:
                continue
            if first is not None and heard[last].e - heard[first].s >= 30_000:
                out.append([round(heard[first].s / 1000, 1), round(heard[last].e / 1000, 1)])
            first = None
            if h.s >= limit_ms:
                break
        else:
            first = j if first is None else first
            last, stray = j, 0
    return out
