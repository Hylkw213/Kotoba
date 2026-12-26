"""Matching two editions, on made-up embeddings: a "sentence" is a direction,
and its translation points almost the same way."""

from __future__ import annotations

import numpy as np

from app.services.learning import align

DIM = 64


def meanings(n: int, seed: int = 1) -> np.ndarray:
    v = np.random.default_rng(seed).normal(size=(n, DIM))
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def said(rows: list[np.ndarray], seed: int, noise: float = 0.03) -> np.ndarray:
    v = np.stack(rows) + np.random.default_rng(seed).normal(scale=noise, size=(len(rows), DIM))
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def pairs(a: np.ndarray, b: np.ndarray) -> list[tuple[list[int], list[int]]]:
    found = align.align_group(a, b, np.full(len(a), 50.0), np.full(len(b), 50.0))
    return [(m.learning, m.reference) for m in found]


def test_one_to_one():
    m = meanings(80)
    assert pairs(said(list(m), 2), said(list(m), 3)) == [([i], [i]) for i in range(80)]


def test_a_sentence_only_one_edition_has_stays_unmatched():
    m, extra = meanings(40), meanings(2, seed=9)
    a = said([*m[:20], *extra, *m[20:]], 2)
    b = said(list(m), 3)
    assert pairs(a, b) == [([i], [i]) for i in range(20)] + [([i + 2], [i]) for i in range(20, 40)]


def test_two_sentences_made_into_one():
    m = meanings(30)
    joined = (m[10] + m[11]) / np.linalg.norm(m[10] + m[11])
    a = said([*m[:10], joined, *m[12:]], 2)
    found = align.align_group(a, said(list(m), 3), np.array([50.0] * 10 + [100.0] + [50.0] * 18), np.full(30, 50.0))
    assert ([10], [10, 11]) in [(x.learning, x.reference) for x in found]


def test_nothing_to_match():
    m = meanings(5)
    assert align.align_group(m[:0], m, np.zeros(0), np.ones(5)) == []
    assert align.anchors(m, m[:0]) == []


def test_chapters_split_differently():
    m = meanings(120)
    # Ours: 3 chapters of 40. Theirs: the second one is split in two.
    ours = [i // 40 for i in range(120)]
    theirs = [0] * 40 + [1] * 20 + [2] * 20 + [3] * 40
    chain = align.anchors(align.centred(said(list(m), 2)), align.centred(said(list(m), 3)))
    links = align.match_chapters(chain, ours, theirs, 3)
    assert links == [[0], [1, 2], [3]]
    assert align.chapter_groups(links) == [([0], [0]), ([1], [1, 2]), ([2], [3])]


def test_chapters_sharing_one_are_matched_together():
    assert align.chapter_groups([[0], [0, 1], [], [2]]) == [([0, 1], [0, 1]), ([3], [2])]


def test_a_short_heading_chapter_between_linked_ones():
    links = [[0], [], [2]]
    assert align.fill_chapters(links, [40, 1, 40], [40, 1, 40]) == [[0], [1], [2]]
    # A foreword of a hundred sentences is no counterpart of a one-line title.
    assert align.fill_chapters(links, [40, 1, 40], [40, 100, 40]) == links
    # Nor is anything before the first linked chapter.
    assert align.fill_chapters([[], [1]], [3, 40], [3, 40]) == [[], [1]]


def test_labels():
    for text in ("3.", "CHAP. II.", "CHAPTER XVII", "2. 1.", "XXVI.", "第六章"):
        assert align.is_label(text), text
    for text in ("I am.", "Yes.", "II. WAGING WAR", "CHAPTER I. The Period", "* * *", "1999", "civil"):
        assert not align.is_label(text), text


def test_labels_go_with_each_other_or_with_what_follows():
    M = align.Match
    # Theirs has "2." before its second sentence; both have a chapter number.
    found = [M([1], [1], 1.0), M([2], [3], 1.0)]
    labelled = align.with_labels(found, [True, False, False], [True, False, True, False])
    assert [(m.learning, m.reference) for m in labelled] == [([0], [0]), ([1], [1]), ([2], [2, 3])]


def test_what_is_left_between_two_matches():
    m = meanings(4)
    a, b = said(list(m), 2), said(list(m), 3)
    M, same = align.Match, np.full(4, 50.0)
    ends = [M([0], [0], 1.0), M([3], [3], 1.0)]
    filled = align.fill_gaps(ends, a, b, same, same)
    assert [(x.learning, x.reference) for x in filled] == [([i], [i]) for i in range(4)]


def test_a_sentence_left_over_goes_with_a_match_that_is_short_of_it():
    m = meanings(12)
    # Ours says 5 and 6 in one sentence; only 5 was matched to it.
    a, b = said([*m[:6], *m[7:]], 2), said(list(m), 3)
    ours = np.array([50.0] * 5 + [100.0] + [50.0] * 5)
    found = [align.Match([i], [i if i <= 5 else i + 1], 1.0) for i in range(11)]
    filled = align.fill_gaps(found, a, b, ours, np.full(12, 50.0))
    assert filled[5].reference == [5, 6]
    # Ours is no longer than any other: theirs has a sentence more.
    filled = align.fill_gaps(found, a, b, np.full(11, 50.0), np.full(12, 50.0))
    assert filled[5].reference == [5] and filled[6].reference == [7]


def test_a_merge_across_a_paragraph_costs_more(monkeypatch):
    m = meanings(30)
    joined = (m[10] + m[11]) / np.linalg.norm(m[10] + m[11])
    a, b = said([*m[:10], joined, *m[12:]], 2), said(list(m), 3)
    sizes = np.array([50.0] * 10 + [100.0] + [50.0] * 18), np.full(30, 50.0)
    starts = np.zeros(30, dtype=bool)
    starts[10] = True  # before the merged run: no matter
    monkeypatch.setattr(align, "BREAK_COST", 5.0)
    assert [10, 11] in [x.reference for x in align.align_group(a, b, *sizes, None, starts)]
    starts[11] = True
    assert [10, 11] not in [x.reference for x in align.align_group(a, b, *sizes, None, starts)]
