"""Shared helpers for the browser tests. The class names here are the web
app's own (`apps/web/src/components`): when one changes there, change it here."""

from __future__ import annotations

import os
import time
from typing import Callable, TypeVar

T = TypeVar("T")

# Multiplies every wait: for a real voice on a slow computer (scripts/e2e.sh).
TIMEOUT_SCALE = float(os.environ.get("E2E_TIMEOUT_SCALE", "1"))


def scaled(seconds: float) -> float:
    return seconds * TIMEOUT_SCALE


def scaled_ms(ms: int) -> int:
    return int(ms * TIMEOUT_SCALE)


def poll_until(get: Callable[[], T], predicate: Callable[[T], bool], page, timeout_s: float = 10.0) -> T:
    """Asks `get()` until `predicate(value)` holds or the time is up, and
    returns the last value either way: the caller asserts on it, so a timeout
    says what was there instead."""
    deadline = time.monotonic() + scaled(timeout_s)
    while True:
        value = get()
        if predicate(value) or time.monotonic() > deadline:
            return value
        page.wait_for_timeout(100)


def playback_state(page) -> str | None:
    """`idle|loading|ready|playing|paused|buffering|seeking|ended`."""
    return page.evaluate("document.querySelector('.player-bar')?.dataset.state ?? null")


def wait_for_playback_state(page, expected: str, timeout_s: float = 20.0) -> None:
    state = poll_until(lambda: playback_state(page), lambda s: s == expected, page, timeout_s)
    assert state == expected, f"playback is {state!r}, not {expected!r}"


def current_sentence_id(page) -> str | None:
    return page.evaluate("document.querySelector('.current-sentence')?.dataset.sentenceId ?? null")


def current_word(page) -> str | None:
    return page.evaluate("document.querySelector('.current-word')?.textContent ?? null")


def playing_chapter(page) -> str | None:
    """The chapter being read, as the player bar says it."""
    return page.evaluate("document.querySelector('.player-bar-sub')?.textContent ?? null")


def wait_for_chapter(page, title: str) -> None:
    chapter = poll_until(lambda: playing_chapter(page), lambda c: c == title, page)
    assert chapter == title, f"the player bar says {chapter!r}, not {title!r}"


def play(page) -> None:
    page.click(".player-bar-toggle")
    wait_for_playback_state(page, "playing")


def assert_words_advance(page, count: int = 5) -> None:
    """The highlight moves through `count` words."""
    seen: list[str] = []

    def look() -> int:
        word = current_word(page)
        if word and (not seen or seen[-1] != word):
            seen.append(word)
        return len(seen)

    assert poll_until(look, lambda n: n >= count, page, timeout_s=20.0) >= count, f"only these words: {seen}"


def sentences_of(text: dict, chapter: dict) -> list[str]:
    return [s["id"] for b in text["blocks"] if b["chapter_id"] == chapter["id"] for s in b["sentences"]]
