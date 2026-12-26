"""A sentence is not cut where nothing before the cut can end it (#351)."""

from __future__ import annotations

import os
import sys

import pytest

from textpipe import sentences
from textpipe.sentences import split_sentences


def _split(monkeypatch, marked: str) -> list[str]:
    """`split_sentences` when the model cuts at each `|`."""
    parts = marked.split("|")
    text = "".join(parts)
    spans, pos = [], 0
    for part in parts:
        lead = len(part) - len(part.lstrip())
        spans.append((pos + lead, pos + len(part.rstrip())))
        pos += len(part)
    monkeypatch.setattr(sentences, "_split_backend", lambda _: spans)
    return [text[s:e] for s, e in split_sentences(text)]


@pytest.mark.parametrize(
    "marked",
    [
        "북풍과 해가 |누가 더 힘이 센지 다투고 있었습니다.",
        "Das Kaninchen lief so schnell |sie konnte zu ihm.",
        "「あれこそ私に必要なものだ」|ときつねは言いました。",
        "「行った。」|と言った。",
    ],
)
def test_a_cut_in_the_middle_is_joined(monkeypatch, marked):
    assert _split(monkeypatch, marked) == [marked.replace("|", "")]


@pytest.mark.parametrize(
    "marked",
    [
        "비가 왔다. |그는 집에 있었다.",
        "Es regnete. |Er blieb.",
        "She said “no.” |then left. It was over.",
        "「待って！」|とても寒い日だった。",
        "「行こう」|「うん」",
        "言いました。|「高いな」",  # the bracket goes with its sentence
        "Chapter One |It rained.",
        "i went home |then i slept",
        "비가 왔다 |그는 집에 있었다",
        "A line of verse,\n|and one more.",
    ],
)
def test_other_cuts_stay(monkeypatch, marked):
    assert _split(monkeypatch, marked) == [p.strip() for p in marked.split("|")]


def test_the_model_no_longer_cuts_german_in_the_middle():
    text = "Das Kaninchen lief so schnell sie konnte zu ihm und rief laut. Dann war es still."
    assert [text[s:e] for s, e in split_sentences(text)][0].endswith("rief laut.")


@pytest.mark.skipif(sys.platform != "linux", reason="Linux has a priority per thread")
@pytest.mark.parametrize(("own", "expected"), [(0, 10), (10, 10), (19, 19)])
def test_background_threads_never_raise_their_priority(monkeypatch, own, expected):
    """With a nice value above 10 the threads may not go back to 10 (#348)."""
    now = [own]
    monkeypatch.setattr(os, "getpriority", lambda *_: now[0])
    monkeypatch.setattr(os, "setpriority", lambda _which, _who, value: now.__setitem__(0, value))
    pool = sentences._new_pool(background=True)
    assert pool.submit(lambda: "ran").result() == "ran"
    pool.shutdown()
    assert now == [expected]
