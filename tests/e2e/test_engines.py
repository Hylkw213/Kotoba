"""test_engine_switch_qwen3tts exercises the real Qwen3-TTS GPU engine
(:8103) rather than the default Kokoro, so a cold engine load can take a
couple of minutes. Gated behind `E2E_ENGINES=1` (see `scripts/e2e.sh` / justfile's
`e2e` recipe) and marked `slow` so a plain `just e2e` skips them.

test_engine_outage_recovers additionally needs to stop/start the
`engine-qwen3tts` compose service itself (`docker compose ...` via
`newgrp docker`, per this repo's docker-group convention) -- skipped if
`docker` isn't usable in the environment running the suite."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Iterator

import pytest

from helpers import (
    collect_distinct_words,
    select_engine_voice,
    state_class,
    unload_engine,
    wait_for_engine_switch,
    wait_for_playback_state,
    scaled,
    scaled_ms,
)

pytestmark = pytest.mark.slow

REPO_ROOT = Path(__file__).resolve().parents[2]
QWEN3TTS_URL = "http://localhost:8103"


@pytest.fixture(scope="module", autouse=True)
def _unload_gpu_engines_after_module() -> Iterator[None]:
    """This module's tests (`test_engine_switch_qwen3tts`,
    `test_engine_outage_recovers`) are the only ones in the suite that
    load Qwen3-TTS -- a real GPU engine that otherwise stay loaded (per `ENGINE_IDLE_UNLOAD_S`) long
    after this module finishes.

    Left loaded, they starve/slow down whatever runs next in the same
    session -- observed concretely as `test_export.py::
    test_export_mp3_cancel_resume` failing on its 15s "rate label never
    appeared" wait only when run after this module (GPU contention slows
    Kokoro's synthesis for that test below the wait budget), never when
    run standalone. Unloading it here, once, after every test in
    this module has run -- module-scoped so it isn't redone per test --
    fixes that deterministically instead of just raising timeouts
    downstream.
    """
    yield
    unload_engine(QWEN3TTS_URL)


def _require_engines_enabled() -> None:
    if os.environ.get("E2E_ENGINES") != "1":
        pytest.skip("set E2E_ENGINES=1 to run the engine-switch/outage tests")


def test_engine_switch_qwen3tts(page, uploaded_doc):
    """Regression coverage for a race that made this test flaky rather
    than the app buggy: right after `select_engine_voice`, a bare
    `wait_for_playback_state(page, "playing", ...)` can return immediately
    because the *previous* engine's audio is still playing at that exact
    moment, before the new (possibly cold) engine has taken over --
    verified by hand with a probe that waits until the state has actually
    settled on the new engine, which sees the highlight advance normally.
    `wait_for_engine_switch` (see its docstring in `helpers.py`) waits for
    the switch to really take effect -- new engine/voice label, a
    load/warm signal, `playing` again, and at least one actual word
    change -- before this test starts its own word-collection window."""
    _require_engines_enabled()
    uploaded_doc("samples/outline.pdf")

    page.click(".player-bar-toggle")
    wait_for_playback_state(page, "playing", timeout_s=10.0)

    select_engine_voice(page, "Qwen3-TTS", "Ryan")
    wait_for_engine_switch(page, "Qwen3-TTS", "Ryan", timeout_s=150.0)
    words = collect_distinct_words(page, seconds=10.0)
    assert len(words) >= 1, "no word highlight advanced after switching to Qwen3-TTS/Ryan"


def _docker_compose(args: str, timeout_s: float = 60.0) -> subprocess.CompletedProcess:
    """Runs `docker compose <args>` via `newgrp docker` (this repo's
    convention for a non-interactive shell that isn't already in the
    `docker` group) against the compose project at the repo root."""
    return subprocess.run(
        ["newgrp", "docker"],
        input=f"docker compose {args}\n",
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        timeout=timeout_s,
    )


def _docker_available() -> bool:
    try:
        r = _docker_compose("ps", timeout_s=15.0)
        return r.returncode == 0
    except Exception:
        return False


def _banner_texts(page) -> list[str]:
    return page.eval_on_selector_all(".status-banner .engine", "els => els.map(e => e.textContent)")


def _state_text(page) -> str:
    return page.eval_on_selector(".player-bar-state", "el => el.textContent")


def test_engine_outage_recovers(page, uploaded_doc):
    """Reproduces the observed live bug end to end: play a doc on
    Qwen3-TTS, `docker compose stop engine-qwen3tts` mid-playback (a
    transient outage -- the container is fine, just not running), and
    confirm the client degrades gracefully instead of getting stuck:

    - within ~15s the `StatusBanner` shows a short, human reason (not a
      raw `[Errno -3] ...` exception -- see `EngineManager._fetch_status`
      and `engineAvailability.availabilityReason`);
    - within ~40s the player bar leaves the plain "Buffering --
      synthesizing..." label (an error/retry state for the chunk that
      gave up, or naming the reason once buffering has dragged on --
      see `PlayerBar.tsx`), rather than being stuck saying nothing is
      wrong;
    - once `docker compose start engine-qwen3tts` brings the container
      back, playback recovers to Playing **on its own, on the same page**
      within another ~120s -- no reload (see `Scheduler.
      reset_failed_for_engine` / `Prefetcher.retryFailed`).
    """
    _require_engines_enabled()
    if not _docker_available():
        pytest.skip("docker not available/usable in this environment (see newgrp docker)")

    uploaded_doc("samples/outline.pdf")

    select_engine_voice(page, "Qwen3-TTS", "Ryan")
    page.click(".player-bar-toggle")
    # A cold Qwen3-TTS load (+ forced-alignment model) on a shared/first
    # run can take a few minutes -- same generous budget as
    # test_engine_switch_qwen3tts, extended further since this is
    # unconditionally a cold start (a fresh upload has no cached audio).
    wait_for_playback_state(page, "playing", timeout_s=300.0)

    try:
        stop = _docker_compose("stop engine-qwen3tts")
        assert stop.returncode == 0, f"docker compose stop engine-qwen3tts failed: {stop.stderr}"

        deadline = time.monotonic() + scaled(15.0)
        saw_friendly_reason = False
        last_banner: list[str] = []
        while time.monotonic() < deadline:
            last_banner = _banner_texts(page)
            if any("engine not reachable" in t for t in last_banner):
                saw_friendly_reason = True
                break
            page.wait_for_timeout(scaled_ms(500))
        assert saw_friendly_reason, (
            f"StatusBanner never showed the friendly unreachable reason within 15s: {last_banner}"
        )

        deadline = time.monotonic() + scaled(40.0)
        left_plain_buffering = False
        last_state = (state_class(page), _state_text(page))
        while time.monotonic() < deadline:
            last_state = (state_class(page), _state_text(page))
            cls, text = last_state
            if "state-buffering" in cls and text.strip() == "Buffering — synthesizing…":
                page.wait_for_timeout(scaled_ms(1000))
                continue
            left_plain_buffering = True
            break
        assert left_plain_buffering, (
            f"player bar stuck on plain 'Buffering -- synthesizing...' for 40s after the outage "
            f"started (last state: {last_state})"
        )
    finally:
        start = _docker_compose("start engine-qwen3tts")
        assert start.returncode == 0, f"docker compose start engine-qwen3tts failed: {start.stderr}"

    # The whole point of the fix: recovery happens on this same page, with
    # no reload, once the container is back.
    wait_for_playback_state(page, "playing", timeout_s=180.0)
