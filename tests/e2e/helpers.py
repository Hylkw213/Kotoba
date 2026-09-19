"""Shared Playwright helpers for the browser E2E suite.

Selectors here match `apps/web/src/components/*.tsx`,
`apps/web/src/player/*.ts`, and `apps/web/src/styles.css` verbatim, as read
at the time this suite was written -- no `data-testid`s were added to
`apps/web` for it (out of scope per the task that produced this suite).
If a test here starts failing on a selector mismatch after a legitimate
`apps/web` change, update the selector to match the new markup rather than
loosening the assertion; these files are the only place outside the
component source that documents "what the reader UI actually renders" for
automated testing purposes.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Callable, TypeVar

T = TypeVar("T")

# Multiplier for every wait in this suite. The defaults were tuned on a GPU
# (~45x realtime); a CPU-only host synthesizes ~2.5x realtime, so e.g.
# E2E_TIMEOUT_SCALE=8 there. Applies to seconds- and ms-based waits alike.
TIMEOUT_SCALE = float(os.environ.get("E2E_TIMEOUT_SCALE", "1"))


def scaled(seconds: float) -> float:
    """Scale a timeout value in seconds by TIMEOUT_SCALE."""
    return seconds * TIMEOUT_SCALE


def scaled_ms(ms: int) -> int:
    """Scale a timeout value in milliseconds by TIMEOUT_SCALE."""
    return int(ms * TIMEOUT_SCALE)


def state_class(page) -> str:
    return page.eval_on_selector(".player-bar-state", "el => el.className")


def playback_state(page) -> str:
    """One of `idle|loading|ready|playing|paused|buffering|seeking|ended`
    -- parsed from `.player-bar-state`'s `state-<x>` class (see
    `PlayerBar.tsx`'s `STATE_LABEL`)."""
    cls = state_class(page)
    return cls.replace("player-bar-state", "").replace("state-", "").strip()


def wait_for_playback_state(page, expected: str, timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + scaled(timeout_s)
    last = None
    while time.monotonic() < deadline:
        last = playback_state(page)
        if last == expected:
            return
        page.wait_for_timeout(100)
    raise AssertionError(f"playback state never reached {expected!r} (last seen: {last!r})")


def current_sentence_id(page) -> str | None:
    return page.evaluate("document.querySelector('.current-sentence')?.dataset.sentenceId ?? null")


def current_word_text(page) -> str | None:
    return page.evaluate("document.querySelector('.current-word')?.textContent ?? null")


def poll_until(
    get: Callable[[], T],
    predicate: Callable[[T], bool],
    page,
    timeout_s: float = 5.0,
    interval_ms: int = 100,
) -> T:
    """Poll `get()` until `predicate(value)` is true or `timeout_s`
    elapses. Returns the last-seen value either way -- callers assert on
    the return value so a timeout produces a useful failure message
    instead of a bare `TimeoutError`."""
    deadline = time.monotonic() + scaled(timeout_s)
    value = get()
    while time.monotonic() < deadline:
        value = get()
        if predicate(value):
            return value
        page.wait_for_timeout(interval_ms)
    return value


def collect_distinct_words(page, seconds: float, limit: int | None = None) -> list[str]:
    """Watches `.current-word` for `seconds`, recording each new distinct
    value in the order it appeared (i.e. reading order, since the
    highlighter only ever moves forward)."""
    words: list[str] = []
    last = None
    deadline = time.monotonic() + scaled(seconds)
    while time.monotonic() < deadline:
        if limit is not None and len(words) >= limit:
            break
        word = current_word_text(page)
        if word and word != last:
            words.append(word)
            last = word
        page.wait_for_timeout(100)
    return words


def voice_picker_label(page) -> str:
    """Text of `.player-bar-voice-picker` -- `"\U0001f399 {engine.display_name}
    · {voice.name}"` once a doc + voice are selected (see
    `PlayerBar.tsx`)."""
    return page.eval_on_selector(".player-bar-voice-picker", "el => el.textContent")


def banner_engine_texts(page) -> list[str]:
    """Text of each `.status-banner .engine` entry -- one per engine
    that's currently `loading`/`error`/`unreachable` for the doc's active
    engine, empty otherwise (see `StatusBanner.tsx`)."""
    return page.eval_on_selector_all(".status-banner .engine", "els => els.map(e => e.textContent)")


def wait_for_engine_switch(
    page,
    engine_label: str,
    voice_label: str,
    timeout_s: float = 150.0,
) -> None:
    """Waits for a `select_engine_voice(page, engine_label, voice_label)`
    switch to actually take effect, rather than racing the still-playing
    *previous* engine the way a bare `wait_for_playback_state(page,
    "playing", ...)` does immediately after the click: a `playing` read
    taken right then can still describe the old engine's audio (it hasn't
    stopped yet), so a short word-collection window right after can see
    zero highlight advances even though the app is behaving correctly --
    the new engine is simply still cold-loading. Confirmed by hand: a
    probe that waits until the state has actually settled on the new
    engine sees the highlight advance normally.

    Steps, all against one shared deadline `timeout_s` seconds out:
    (a) wait for `.player-bar-voice-picker`'s label to show the new
        engine/voice (confirms the click took effect in the UI at all);
    (b) wait, for a short slice of the budget, for playback to leave
        `playing` OR for the status banner to name this engine as
        loading -- whichever happens first. A *warm* engine may do
        neither (no visible gap), so this step can't fail the test by
        itself; it just gives a cold engine a chance to be observed
        mid-load before moving on;
    (c) wait for `playing` again, with a fresh deadline -- covers both
        "came back from a real load" and "was warm and never left";
    (d) wait until `.current-word`'s text has changed at least once from
        what it was when this helper was called -- the actual proof that
        the *new* engine is producing audio and being highlighted, not
        just that *some* engine (possibly still the old one) is
        `playing`.
    """
    deadline = time.monotonic() + scaled(timeout_s)
    baseline_word = current_word_text(page)

    def remaining(min_s: float = 0.5) -> float:
        return max(min_s, deadline - time.monotonic())

    # (a)
    label = poll_until(
        lambda: voice_picker_label(page),
        lambda v: engine_label in v and voice_label in v,
        page,
        timeout_s=remaining(),
    )
    assert engine_label in label and voice_label in label, (
        f"player-bar-voice-picker never showed {engine_label!r}/{voice_label!r} "
        f"(last seen: {label!r})"
    )

    # (b) -- a bounded slice of the budget, not the whole thing; a warm
    # engine legitimately never trips either half of this predicate.
    poll_until(
        lambda: (playback_state(page), banner_engine_texts(page)),
        lambda v: v[0] != "playing" or any(engine_label in t for t in v[1]),
        page,
        timeout_s=min(20.0, remaining()),
    )

    # (c)
    wait_for_playback_state(page, "playing", timeout_s=remaining())

    # (d)
    word = poll_until(
        lambda: current_word_text(page),
        lambda w: w is not None and w != baseline_word,
        page,
        timeout_s=remaining(),
    )
    assert word is not None and word != baseline_word, (
        f"current-word never changed from {baseline_word!r} after switching to "
        f"{engine_label}/{voice_label} (last seen: {word!r})"
    )


def open_voice_picker(page) -> None:
    page.click(".player-bar-voice-picker")
    page.wait_for_selector(".voice-picker", timeout=scaled_ms(5000))


def engine_card(page, name_substring: str):
    for card in page.query_selector_all(".engine-card"):
        name_el = card.query_selector(".engine-card-name")
        if name_el and name_substring in name_el.inner_text():
            return card
    raise AssertionError(f"engine card containing {name_substring!r} not found")


def expand_engine_card(page, card) -> None:
    header = card.query_selector(".engine-card-header")
    if header.get_attribute("aria-expanded") != "true":
        header.click()
        page.wait_for_timeout(scaled_ms(300))


def voice_row(card, name_substring: str):
    for row in card.query_selector_all(".voice-row"):
        name_el = row.query_selector(".voice-row-name")
        if name_el and name_substring.lower() in name_el.inner_text().lower():
            return row
    raise AssertionError(f"voice row containing {name_substring!r} not found")


def select_engine_voice(page, engine_substring: str, voice_substring: str) -> None:
    """Opens the engine/voice picker, expands the matching engine card,
    and clicks the matching voice's select button -- mirrors a user
    switching voices via `EngineVoicePicker.tsx`."""
    open_voice_picker(page)
    card = engine_card(page, engine_substring)
    expand_engine_card(page, card)
    row = voice_row(card, voice_substring)
    row.query_selector(".voice-row-select").click()


# -- engine-container state (direct against an engine's own :81xx port, per
# the contract in `engines/common/server.py` -- NOT the API's
# `/api/engines/{id}` wrapper) -----------------------------------------


def engine_reachable(url: str, timeout_s: float = 5.0) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/health", timeout=timeout_s) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _engine_health(url: str, timeout_s: float = 10.0) -> dict:
    with urllib.request.urlopen(f"{url}/health", timeout=timeout_s) as resp:
        return json.loads(resp.read())


def unload_engine(url: str, timeout_s: float = 15.0) -> None:
    """`POST {url}/unload`, then waits (briefly -- `_EngineState.unload` in
    `engines/common/server.py` is synchronous, so this is normally a
    formality) for `/health` to confirm `loaded: false`. Used to leave GPU
    memory/contention clean between test modules that load real engines
    (see `test_engines.py`) and tests that need a known-clean engine set
    (see `test_export.py`). Silently gives up if the engine container
    isn't reachable at all -- nothing to unload."""
    req = urllib.request.Request(f"{url}/unload", method="POST", data=b"")
    try:
        urllib.request.urlopen(req, timeout=timeout_s)
    except (urllib.error.URLError, OSError):
        return
    deadline = time.monotonic() + scaled(timeout_s)
    while time.monotonic() < deadline:
        try:
            if not _engine_health(url).get("loaded"):
                return
        except (urllib.error.URLError, OSError):
            return
        time.sleep(0.2)


def ensure_engine_unloaded(url: str, timeout_s: float = 15.0) -> None:
    """Only calls `unload_engine` if the engine currently reports
    `loaded: true` -- used by tests that need to assert a clean starting
    state without unconditionally poking every engine on every run."""
    try:
        health = _engine_health(url)
    except (urllib.error.URLError, OSError):
        return
    if health.get("loaded"):
        unload_engine(url, timeout_s=timeout_s)
