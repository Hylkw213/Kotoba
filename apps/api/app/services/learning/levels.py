"""How hard a word is, by the levels of an exam: the JLPT for Japanese, N5
(easiest) to N1. Made by `scripts/gen_jlpt_words.py`; where it comes from is in
THIRD_PARTY_NOTICES.md.

There is no official list: these are the ones most sites use, put together
from old exams. Another language gets levels with a list of its own in `_FILES`.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

# language -> its file, and what stands before the number of a level.
_FILES = {"ja": ("jlpt_words.txt", "N")}


@lru_cache
def _levels(language: str) -> dict[tuple[str, str], str]:
    if language not in _FILES:
        return {}
    name, prefix = _FILES[language]
    out = {}
    for line in (Path(__file__).parents[2] / name).read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            level, written, *read = line.split("\t")
            out[(written, read[0] if read else written)] = prefix + level
    return out


def level(language: str, written: list[str], reading: str) -> str | None:
    """The level of the first of these spellings that has one, read this
    way: 上手 is N5 as じょうず and N1 as うわて."""
    known = _levels(language)
    return next((known[w, reading] for w in written if (w, reading) in known), None)


@lru_cache
def _by_reading(language: str) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for (_, reading), found in _levels(language).items():
        out[reading] = found if out.get(reading, found) == found else None
    return out


def level_by_reading(language: str, reading: str) -> str | None:
    """Only when every word that sounds like this has the same level."""
    return _by_reading(language).get(reading)
