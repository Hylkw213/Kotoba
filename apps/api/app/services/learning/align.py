"""Matching the sentences of two editions of the same book.

Works on embeddings (`embed.py`), so it doesn't care which two languages
they are. In four steps:

1. **Anchors** (`anchors`): sentence pairs that are each other's best match
   in the whole other book, thinned to the longest run that goes forward in
   both. They need no chapters, so they also show which chapters belong
   together (`match_chapters`), however the editions split them.
2. **Chapters** (`match_chapters`, `chapter_groups`): each learning chapter
   gets the reference chapters its anchors land in. The user can overrule a
   chapter; the groups are what is aligned against each other.
3. **Sentences** (`align_group`): dynamic programming between the anchors
   over 1-1, 1-n, n-1 and "has no counterpart". A merged pair is scored on
   the sum of its sentences' embeddings.

   Numbers on their own ("CHAP. II.", "3.") are left out and put back
   after (`with_labels`): one edition often has them where the other
   doesn't, and they used up the merges.
4. **Gaps** (`fill_gaps`): what is left between two matches goes with
   what is left on the other side, or with a neighbour that is too short.

Written for this app; the idea of anchors followed by a second pass over
merges is the usual one for this problem (Bertalign and Vecalign do it too).
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass

import numpy as np

# Similarities are measured on the scale of the pair at hand: 0 = two
# unrelated sentences, 1 = a typical sure match (`_scale`), since models (and
# language pairs) differ a lot in how far apart those are.
# How close a pair has to be before matching it beats saying neither
# sentence has a counterpart. At 0 a doubtful pair is taken when it fits
# between its neighbours; higher left out many right ones (classical
# Chinese), and an abridged book hardly gains.
SKIP = 0.0
# The shapes a match can have: (learning sentences, reference sentences).
BEADS = [(1, 1), (1, 2), (2, 1), (1, 3), (3, 1), (2, 2), (1, 4), (4, 1)]
# Every sentence past the first costs a little, so 1-1 wins a tie.
MERGE_COST = 0.3
LENGTH_WEIGHT = 0.35
# And more where the next one starts a paragraph or a numbered item.
BREAK_COST = 0.3
# The next part of the same long sentence is the opposite of a break: joining
# them takes back some of what a merge costs.
CONTINUES = -0.4
# Sentences this far off the straight line between two anchors aren't tried.
BAND = 60
# What is left between two matches (`fill_gaps`): at most this many sentences
# on a side, at least this alike, lengths at most this far apart (the log of
# their ratio), and how much closer a match's own lengths have to get.
MAX_GAP = 12
GAP_SCORE = 0.15
GAP_LENGTH = 0.7
GAP_GAIN = 0.15


@dataclass
class Match:
    learning: list[int]
    reference: list[int]
    score: float


_LABEL_WORD = r"(?:chap(?:ter|\.)?|ch\.|book|part|section|cap[ií]tulo|cap\.|libro|parte|hoofdstuk|deel|boek|chapitre|livre|partie|kapitel|teil|buch|capitolo)"
_NUMBER = r"(?:\d{1,4}|[ivxlc]+)"
_LABEL_RE = re.compile(
    rf"[\W_]*(?:{_LABEL_WORD}(?:\s*{_NUMBER}\b[.:)]?)?|{_NUMBER}[.:)])(?:[\s,]*{_NUMBER}[.:)])*[\W_]*|第\s*[\d〇一二三四五六七八九十百]+\s*[章回節节篇巻卷]",
    re.IGNORECASE,
)


def starts_item(text: str) -> bool:
    """"2. Hence to fight…": a numbered part starts here."""
    return re.match(r"[\W_]*\d{1,3}\.\s", text) is not None


def is_label(text: str) -> bool:
    """Only a number ("3.", "CHAP. II.", "第六章"): it says nothing to match on."""
    return len(text) < 40 and _LABEL_RE.fullmatch(text) is not None


def with_labels(matches: list[Match], labels_a: list[bool], labels_b: list[bool]) -> list[Match]:
    """Puts the labels, left out of the matching, back: with the label of the
    other side, else with the sentence they stand before."""
    out: list[Match] = []
    end_a = end_b = 0
    for m in matches:
        i, j = m.learning[0], m.reference[0]
        first_i, first_j = i, j
        while first_i > end_a and labels_a[first_i - 1]:
            first_i -= 1
        while first_j > end_b and labels_b[first_j - 1]:
            first_j -= 1
        if first_i < i and first_j < j:
            out.append(Match(list(range(first_i, i)), list(range(first_j, j)), m.score))
            first_i, first_j = i, j
        end_a, end_b = m.learning[-1] + 1, m.reference[-1] + 1
        out.append(Match(list(range(first_i, end_a)), list(range(first_j, end_b)), m.score))
    return out


def _best(a: np.ndarray, b: np.ndarray, block: int = 2048) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For each row of `a`: its best row in `b`, that similarity, and how far
    it is ahead of the second best."""
    idx = np.empty(len(a), dtype=np.int64)
    top = np.empty(len(a), dtype=np.float32)
    lead = np.empty(len(a), dtype=np.float32)
    for s in range(0, len(a), block):
        sim = a[s : s + block] @ b.T
        i = sim.argmax(1)
        rows = np.arange(len(sim))
        idx[s : s + block] = i
        top[s : s + block] = sim[rows, i]
        if sim.shape[1] > 1:
            lead[s : s + block] = sim[rows, i] - np.partition(sim, -2, axis=1)[:, -2]
        else:
            lead[s : s + block] = sim[rows, i]
    return idx, top, lead


def centred(vectors: np.ndarray) -> np.ndarray:
    """The vectors without what they all have in common (the language, the
    book, the model's own bias), unit length again. Without this, unrelated
    sentences look alike, and averaging a few of them even more so."""
    if len(vectors) < 2:
        return vectors
    v = vectors - vectors.mean(0, keepdims=True)
    return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)


def anchors(a: np.ndarray, b: np.ndarray, *, min_sim: float = 0.5, min_lead: float = 0.03) -> list[tuple[int, int]]:
    """Pairs that are each other's clear best match, the longest chain of
    them that rises in both books."""
    if not len(a) or not len(b):
        return []
    ab, sim, lead_a = _best(a, b)
    ba, _, lead_b = _best(b, a)
    pairs = [
        (i, int(j))
        for i, j in enumerate(ab)
        if ba[j] == i and sim[i] >= min_sim and min(lead_a[i], lead_b[j]) >= min_lead
    ]
    # Longest strictly increasing subsequence of the second numbers.
    tails: list[int] = []
    tail_at: list[int] = []
    prev = [-1] * len(pairs)
    for n, (_, j) in enumerate(pairs):
        k = bisect.bisect_left(tails, j)
        prev[n] = tail_at[k - 1] if k else -1
        if k == len(tails):
            tails.append(j)
            tail_at.append(n)
        else:
            tails[k] = j
            tail_at[k] = n
    chain = []
    n = tail_at[-1] if tail_at else -1
    while n != -1:
        chain.append(pairs[n])
        n = prev[n]
    return chain[::-1]


def match_chapters(
    chain: list[tuple[int, int]], learning: list[int], reference: list[int], n_learning: int
) -> list[list[int]]:
    """The reference chapters each learning chapter covers. `learning` and
    `reference` give each sentence's chapter number."""
    counts: list[dict[int, int]] = [{} for _ in range(n_learning)]
    ref_total: dict[int, int] = {}
    for i, j in chain:
        c = counts[learning[i]]
        c[reference[j]] = c.get(reference[j], 0) + 1
        ref_total[reference[j]] = ref_total.get(reference[j], 0) + 1
    out: list[list[int]] = []
    for c in counts:
        total = sum(c.values())
        # A chapter counts when it holds a real share of the anchors on
        # either side: a stray pair or two doesn't link two chapters.
        out.append(sorted(r for r, n in c.items() if n >= 0.1 * total or n >= 0.3 * ref_total[r]))
    return out


def fill_chapters(links: list[list[int]], learning_sizes: list[int], reference_sizes: list[int]) -> list[list[int]]:
    """Links the chapters too short to have anchors ("Book the Second"): one
    unlinked chapter on each side between the same two linked neighbours, of
    about the same size. Whether their sentences match is still decided per
    sentence."""
    out = [list(refs) for refs in links]
    used = {r for refs in links for r in refs}
    for ch, refs in enumerate(links):
        if refs or not learning_sizes[ch]:
            continue
        before = max((max(links[c]) for c in range(ch) if links[c]), default=-1)
        after = min((min(links[c]) for c in range(ch + 1, len(links)) if links[c]), default=len(reference_sizes))
        prev_linked = next((c for c in range(ch - 1, -1, -1) if links[c]), -1)
        next_linked = next((c for c in range(ch + 1, len(links)) if links[c]), len(links))
        alone = [c for c in range(prev_linked + 1, next_linked) if learning_sizes[c]] == [ch]
        free = [r for r in range(before + 1, after) if r not in used and reference_sizes[r]]
        if alone and len(free) == 1 and prev_linked >= 0 and next_linked < len(links):
            small, large = sorted((learning_sizes[ch], reference_sizes[free[0]]))
            if large <= 3 * small + 3:
                out[ch] = free
    return out


def chapter_groups(links: list[list[int]]) -> list[tuple[list[int], list[int]]]:
    """Chapters that have to be aligned together: learning chapters sharing a
    reference chapter (one edition splits what the other keeps whole)."""
    groups: list[tuple[list[int], list[int]]] = []
    for ch, refs in enumerate(links):
        if not refs:
            continue
        joined = [g for g in groups if set(g[1]) & set(refs)]
        merged = (sorted({ch, *(c for g in joined for c in g[0])}), sorted({*refs, *(r for g in joined for r in g[1])}))
        groups = [g for g in groups if g not in joined] + [merged]
    return sorted(groups)


def _unrelated(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """How similar each sentence is to the other book in general: some
    ("Yes.") are close to everything, and a match has to beat that."""
    step_a, step_b = max(1, len(a) // 400), max(1, len(b) // 400)
    return (a @ b[::step_b].T).mean(1), (b @ a[::step_a].T).mean(1)


def _scale(a: np.ndarray, b: np.ndarray, base_a: np.ndarray, base_b: np.ndarray) -> float:
    """What a sure match scores above two unrelated sentences: the median
    over the sentences that are each other's best match."""
    ab, sim, _ = _best(a, b)
    ba, _, _ = _best(b, a)
    mutual = np.flatnonzero(ba[ab] == np.arange(len(a)))
    if not len(mutual):
        return 0.5
    over = sim[mutual] - (base_a[mutual] + base_b[ab[mutual]]) / 2
    return max(0.05, float(np.median(over)))


def align_group(
    a: np.ndarray, b: np.ndarray, len_a: np.ndarray, len_b: np.ndarray,
    new_a: np.ndarray | None = None, new_b: np.ndarray | None = None,
) -> list[Match]:
    """Matches for two runs of sentences that tell the same thing, in order.
    `new_a` and `new_b` say what stands before each sentence: 1 for the start
    of a paragraph or an item, `CONTINUES` within a sentence, else 0.
    Sentences without a counterpart are in no match."""
    if not len(a) or not len(b):
        return []
    new_a = np.zeros(len(a)) if new_a is None else new_a.astype(np.float64)
    new_b = np.zeros(len(b)) if new_b is None else new_b.astype(np.float64)
    base_a, base_b = _unrelated(a, b)
    scale = _scale(a, b, base_a, base_b)
    ratio = float(np.clip(len_b.sum() / max(1.0, len_a.sum()), 0.1, 10.0))
    # Anchors split the work; one is kept only where its neighbours agree
    # with it, so a single wrong pair can't force the rest off.
    fixed = _trusted(anchors(a, b), len(a), len(b))
    out: list[Match] = []
    i0 = j0 = 0
    for i, j in [*fixed, (len(a), len(b))]:
        out.extend(_dp(a, b, base_a, base_b, len_a * ratio, len_b, new_a, new_b, scale, i0, i, j0, j))
        i0, j0 = i, j
    return out


def fill_gaps(
    matches: list[Match], a: np.ndarray, b: np.ndarray, len_a: np.ndarray, len_b: np.ndarray
) -> list[Match]:
    """The few sentences left over between two matches. On both sides: they
    are each other's counterpart when they are about as long and not
    unrelated. On one side: they belong to the match next to them when that is
    short of just that much text (one edition joins or cuts what the other
    doesn't); else it is something the other edition doesn't have."""
    if not matches:
        return matches
    base_a, base_b = _unrelated(a, b)
    scale = _scale(a, b, base_a, base_b)
    wa, wb = np.sqrt(len_a), np.sqrt(len_b)
    # The books' own ratio, from what is matched: one may have far more text.
    ratio = sum(len_b[m.reference].sum() for m in matches) / max(1.0, sum(len_a[m.learning].sum() for m in matches))

    def off(x: list[int], y: list[int]) -> float:
        return float(np.log((len_b[y].sum() + 8) / (len_a[x].sum() * ratio + 8)))

    def close(x: list[int], y: list[int]) -> float:
        va, vb = (a[x] * wa[x, None]).sum(0), (b[y] * wb[y, None]).sum(0)
        cos = float(va @ vb) / max(1e-9, float(np.linalg.norm(va) * np.linalg.norm(vb)))
        return (cos - (float(base_a[x].mean()) + float(base_b[y].mean())) / 2) / scale

    out = [Match(list(m.learning), list(m.reference), m.score) for m in matches]
    filled: list[Match] = [out[0]]
    for m in out[1:]:
        last = filled[-1]
        x = list(range(last.learning[-1] + 1, m.learning[0]))
        y = list(range(last.reference[-1] + 1, m.reference[0]))
        if x and y and len(x) <= MAX_GAP and len(y) <= MAX_GAP:
            score = close(x, y)
            if score >= GAP_SCORE and abs(off(x, y)) <= GAP_LENGTH:
                one_each = [Match([i], [j], close([i], [j])) for i, j in zip(x, y)]
                if len(x) == len(y) and all(abs(off(p.learning, p.reference)) <= GAP_LENGTH for p in one_each):
                    filled.extend(one_each)
                else:
                    filled.append(Match(x, y, score))
        elif len(x) + len(y) and len(x) + len(y) <= 2:
            gains = []
            for n in (last, m):
                now, then = abs(off(n.learning, n.reference)), abs(off(sorted(n.learning + x), sorted(n.reference + y)))
                gains.append(now - then)
            if max(gains) >= GAP_GAIN:
                n = last if gains[0] >= gains[1] else m
                n.learning, n.reference = sorted(n.learning + x), sorted(n.reference + y)
        filled.append(m)
    return filled


def _trusted(chain: list[tuple[int, int]], n: int, m: int) -> list[tuple[int, int]]:
    """Cut points: places where two anchors in a row are direct neighbours in
    both books, at most one per 20 sentences."""
    cuts: list[tuple[int, int]] = []
    for (i, j), (i2, j2) in zip(chain, chain[1:]):
        if i2 == i + 1 and j2 == j + 1 and (not cuts or i2 - cuts[-1][0] >= 20):
            cuts.append((i2, j2))
    return [c for c in cuts if 0 < c[0] < n and 0 < c[1] < m]


def _dp(a, b, base_a, base_b, len_a, len_b, new_a, new_b, scale: float, i0: int, i1: int, j0: int, j1: int) -> list[Match]:
    n, m = i1 - i0, j1 - j0
    if not n or not m:
        return []
    a, b = a[i0:i1], b[j0:j1]
    ca = np.vstack([np.zeros((1, a.shape[1]), a.dtype), np.cumsum(a * np.sqrt(len_a[i0:i1, None]), axis=0)])
    cb = np.vstack([np.zeros((1, b.shape[1]), b.dtype), np.cumsum(b * np.sqrt(len_b[j0:j1, None]), axis=0)])
    la, lb = np.concatenate([[0], np.cumsum(len_a[i0:i1])]), np.concatenate([[0], np.cumsum(len_b[j0:j1])])
    ba, bb = np.concatenate([[0], np.cumsum(base_a[i0:i1])]), np.concatenate([[0], np.cumsum(base_b[j0:j1])])
    na, nb = np.concatenate([[0], np.cumsum(new_a[i0:i1])]), np.concatenate([[0], np.cumsum(new_b[j0:j1])])

    gains = {}
    for x, y in BEADS:
        if x > n or y > m:
            continue
        va = ca[x:] - ca[:-x]
        vb = cb[y:] - cb[:-y]
        va = va / np.maximum(np.linalg.norm(va, axis=1, keepdims=True), 1e-9)
        vb = vb / np.maximum(np.linalg.norm(vb, axis=1, keepdims=True), 1e-9)
        base = ((ba[x:] - ba[:-x])[:, None] / x + (bb[y:] - bb[:-y])[None, :] / y) / 2
        chars_a, chars_b = (la[x:] - la[:-x])[:, None], (lb[y:] - lb[:-y])[None, :]
        off = np.abs(np.log((chars_a + 8) / (chars_b + 8)))
        gains[(x, y)] = (x + y) / 2 * ((va @ vb.T - base) / scale - LENGTH_WEIGHT * off) - MERGE_COST * (x + y - 2)
        # Breaks inside the merged run; one before its first sentence is fine.
        inside_a, inside_b = na[x:] - na[1 : n - x + 2], nb[y:] - nb[1 : m - y + 2]
        gains[(x, y)] -= BREAK_COST * (inside_a[:, None] + inside_b[None, :])

    best = np.full((n + 1, m + 1), -np.inf)
    back = np.zeros((n + 1, m + 1, 2), dtype=np.int8)
    best[0, 0] = 0
    skip = SKIP / 2
    slope = m / n
    band = max(BAND, abs(n - m) + 20)
    for i in range(n + 1):
        lo, hi = max(0, int(i * slope) - band), min(m, int(i * slope) + band)
        for j in range(lo, hi + 1):
            if i == 0 and j == 0:
                continue
            top, step = -np.inf, (0, 1)
            if i and best[i - 1, j] + skip > top:
                top, step = best[i - 1, j] + skip, (1, 0)
            if j and best[i, j - 1] + skip > top:
                top, step = best[i, j - 1] + skip, (0, 1)
            for (x, y), g in gains.items():
                if x <= i and y <= j:
                    v = best[i - x, j - y] + g[i - x, j - y]
                    if v > top:
                        top, step = v, (x, y)
            best[i, j] = top
            back[i, j] = step
    out = []
    i, j = n, m
    while i or j:
        x, y = (int(v) for v in back[i, j])
        if x and y:
            score = gains[(x, y)][i - x, j - y] / ((x + y) / 2)
            out.append(Match(list(range(i0 + i - x, i0 + i)), list(range(j0 + j - y, j0 + j)), float(score)))
        i, j = i - x, j - y
    return out[::-1]
