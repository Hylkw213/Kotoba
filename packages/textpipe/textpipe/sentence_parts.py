"""Cuts a long sentence into parts to follow while listening.

A sentence of ten lines is highlighted, repeated and set next to its
translation as a whole, and nobody finds the place in it. So one over
`MAX_CHARS` is cut at its commas, semicolons and dashes into parts of about
`TARGET_CHARS`, never at a bare space: without such a mark it stays whole.

The parts are `Sentence`s of their own, all but the first marked `continues`.
The chunker puts them together again, so the voice reads what it always did.
"""

from __future__ import annotations

import re

from .language import is_cjk

MAX_CHARS = 160
TARGET_CHARS = 110
MIN_CHARS = 40
# A Chinese or Japanese character says about as much as 2.5 letters.
_CJK_SCALE = 2.5

_CLOSERS = "\"'”’»)\\]」』）】》〉"
# What a part can end on, and how bad a place it is: the more a mark
# separates, the better.
_MARKS = [
    (re.compile(rf"[;:；：][{_CLOSERS}]*(?=\s)|[；：。！？][{_CLOSERS}]*|\s*[—–]{{1,2}}(?=\s)|[.!?…][{_CLOSERS}]+(?=\s)"), 0.0),
    (re.compile(rf",[{_CLOSERS}]*(?=\s)|[，、,](?=[\u3040-\u30ff\u3400-\u9fff「『])[{_CLOSERS}]*|，[{_CLOSERS}]*|(?:\.\.\.|…)(?=\s)"), 0.25),
]
# A comma before one of these starts a clause; other commas may stand in a list.
_CLAUSE_RE = re.compile(
    r"\s*(?:and|but|which|who|whom|whose|or|so|yet|because|while|although|though|whereas|when|where|if|that|as|for|until|"
    r"y|e|pero|que|porque|sino|cuando|aunque|mientras|donde|si|como|pues|cuyo|cuya|quien|"
    r"en|maar|want|omdat|toen|terwijl|die|dat|zodat|als|waar|of|"
    r"et|mais|qui|dont|où|car|parce|quand|lorsque|si|"
    r"und|aber|denn|weil|dass|daß|wenn|als|der|die|das|wo|"
    r"ma|perché|che|quando|mentre|se|mas|porque|quem|onde)\b",
    re.IGNORECASE,
)
_CLAUSE_GAIN = 0.15
# Two commas this close together: a list ("mud, mail and horses").
_LIST_CHARS = 14
_LIST_COST = 0.4


def _places(text: str) -> dict[int, float]:
    """Where `text` can be cut, with the cost of each place."""
    out: dict[int, float] = {}
    for mark, cost in _MARKS:
        for m in mark.finditer(text):
            if m.end() < len(text):
                out[m.end()] = min(cost, out.get(m.end(), cost))
    at = sorted(out)
    for i, c in enumerate(at):
        if not out[c]:
            continue
        if _CLAUSE_RE.match(text, c):
            out[c] -= _CLAUSE_GAIN
        near = [abs(c - o) for o in at[max(0, i - 1) : i + 2] if o != c]
        if near and min(near) < (_LIST_CHARS if not is_cjk(text) else _LIST_CHARS / _CJK_SCALE):
            out[c] += _LIST_COST
    return out


def split_parts(text: str) -> list[tuple[int, int]]:
    """`(start, end)` of each part, the spaces between them left out."""
    scale = _CJK_SCALE if is_cjk(text) else 1.0
    if len(text) <= MAX_CHARS / scale:
        return [(0, len(text))]
    target, least = TARGET_CHARS / scale, MIN_CHARS / scale
    places = _places(text)
    cuts = [0, *sorted(places), len(text)]
    # The cheapest way through: parts near the target, cut at good places.
    best = [0.0] + [float("inf")] * (len(cuts) - 1)
    back = [0] * len(cuts)
    for j in range(1, len(cuts)):
        for i in range(j - 1, -1, -1):
            size = cuts[j] - cuts[i]
            if size < least:
                continue
            cost = best[i] + (size / target - 1) ** 2 + places.get(cuts[j], 0.0)
            if cost < best[j]:
                best[j], back[j] = cost, i
            # Longer ones only get worse, once one was found.
            if size > 4 * target and best[j] < float("inf"):
                break
    if best[-1] == float("inf"):
        return [(0, len(text))]
    ends = []
    j = len(cuts) - 1
    while j:
        ends.append((cuts[back[j]], cuts[j]))
        j = back[j]
    out = []
    for s, e in reversed(ends):
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        out.append((s, e))
    return out
