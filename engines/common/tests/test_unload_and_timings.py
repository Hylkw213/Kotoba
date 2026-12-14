"""Tests for unload safety, word-timing offsets and unknown voices.

    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        --with fastapi --with httpx pytest engines/common/tests/test_unload_and_timings.py
"""

from __future__ import annotations

import os
import sys
import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common.audio import trim_silence, trim_trailing_silence  # noqa: E402
from common.backend import SynthResult, UnknownVoiceError  # noqa: E402
from common.schemas import SynthesizeRequest, WordTiming  # noqa: E402
from common.server import _EngineState, create_app  # noqa: E402

from test_two_phase_synth import SAMPLE_RATE, _FakeBackend  # noqa: E402


def _req(text="Hello there, world."):
    return SynthesizeRequest(text=text, voice="v1", speed=1.0)


def _state(backend):
    s = _EngineState(backend, idle_unload_s=0)
    s.loaded = s.warm = True
    s.status = "ready"
    return s


# -- trim offset -------------------------------------------------------------


def test_trim_silence_reports_start_offset():
    sr = 1000
    audio = np.zeros(1000, dtype=np.int16)
    audio[300:500] = 5000
    trimmed, start = trim_silence(audio, sr, pad_ms=60)
    assert start == 240  # 300 - 60 samples of pad
    assert len(trimmed) == 500 + 60 - 240
    assert len(trim_trailing_silence(audio, sr, pad_ms=60)) == len(trimmed)
    assert trim_silence(np.zeros(10, dtype=np.int16), sr)[1] == 0


def test_server_shifts_word_timings_by_trimmed_leading_silence():
    class _B(_FakeBackend):
        def synth(self, text, voice, speed=1.0, seed=None):
            audio = np.zeros(SAMPLE_RATE * 2, dtype=np.int16)
            audio[SAMPLE_RATE : SAMPLE_RATE + 4000] = 5000  # speech starts at 1.0 s
            words = [WordTiming(w="hi", s=1.0, e=1.1, char_start=0, char_end=2),
                WordTiming(w="x", s=0.0, e=5.0, char_start=3, char_end=4),]
            return SynthResult(audio=audio, sample_rate=SAMPLE_RATE, words=words, seed=seed)

    c = TestClient(create_app(_B()), base_url="http://127.0.0.1")
    # Bypass the hallucination guard's duration bounds with a long-enough text.
    r = c.post("/synthesize", json={"text": "x" * 40, "voice": "v1"})
    assert r.status_code == 200, r.text
    body = r.json()
    w0, w1 = body["words"]
    assert w0["s"] == pytest.approx(0.06, abs=0.01)  # 1.0 s speech start - (1.0 - 0.06 pad)
    assert w1["s"] == 0.0 and w1["e"] == pytest.approx(body["duration_s"])


def test_server_keeps_word_end_after_its_start():
    """An aligner glitch with e < s: clamping each time on its own used to
    keep it (docs/chaos-findings-2026-12-14.md, F-9)."""

    class _B(_FakeBackend):
        def synth(self, text, voice, speed=1.0, seed=None):
            audio = np.full(SAMPLE_RATE * 2, 5000, dtype=np.int16)
            words = [WordTiming(w="hi", s=1.5, e=0.5, char_start=0, char_end=2)]
            return SynthResult(audio=audio, sample_rate=SAMPLE_RATE, words=words, seed=seed)

    c = TestClient(create_app(_B()), base_url="http://127.0.0.1")
    r = c.post("/synthesize", json={"text": "x" * 40, "voice": "v1"})
    assert r.status_code == 200, r.text
    (w,) = r.json()["words"]
    assert w["s"] == pytest.approx(1.5) and w["e"] >= w["s"]


def test_all_silent_audio_is_a_server_error():
    """Nothing above the silence threshold: an empty clip would drop the
    text from the book, so it's a 500 the api retries (F-2)."""

    class _B(_FakeBackend):
        def synth(self, text, voice, speed=1.0, seed=None):
            return SynthResult(audio=np.zeros(SAMPLE_RATE, dtype=np.int16), sample_rate=SAMPLE_RATE, words=[], seed=seed)

    c = TestClient(create_app(_B()), base_url="http://127.0.0.1")
    r = c.post("/synthesize", json={"text": "x" * 40, "voice": "v1"})
    assert r.status_code == 500
    assert "no audible audio" in r.json()["detail"]


# -- unload vs synth -----------------------------------------------------------


def test_unload_deferred_until_request_finishes():
    in_gpu, release = threading.Event(), threading.Event()
    unloads = []

    class _B(_FakeBackend):
        def unload(self):
            unloads.append(1)

        def synth_prepared(self, prepared, seed=None):
            in_gpu.set()
            assert release.wait(timeout=5)
            return super().synth_prepared(prepared, seed)

    state = _state(_B())
    t = threading.Thread(target=lambda: state.synthesize(_req()), daemon=True)
    t.start()
    assert in_gpu.wait(timeout=5)
    state.unload()  # returns immediately, deferred
    assert unloads == [] and state.loaded and state._unload_pending
    release.set()
    t.join(timeout=5)
    assert state._inflight == 0
    assert unloads == [1] and not state.loaded and state.status == "idle"
    assert not state._unload_pending


def test_load_cancels_pending_unload():
    in_gpu, release = threading.Event(), threading.Event()
    unloads = []

    class _B(_FakeBackend):
        def unload(self):
            unloads.append(1)

        def synth_prepared(self, prepared, seed=None):
            in_gpu.set()
            assert release.wait(timeout=5)
            return super().synth_prepared(prepared, seed)

    state = _state(_B())
    t = threading.Thread(target=lambda: state.synthesize(_req()), daemon=True)
    t.start()
    assert in_gpu.wait(timeout=5)
    state.unload()
    state.cancel_pending_unload()  # what POST /load does
    state.start_load()  # no-op: still loaded
    release.set()
    t.join(timeout=5)
    assert unloads == [] and state.loaded and not state._unload_pending


def test_unload_deferred_until_load_finishes():
    in_load, release = threading.Event(), threading.Event()
    unloads = []

    class _B(_FakeBackend):
        def load(self, progress_cb):
            in_load.set()
            assert release.wait(timeout=5)

        def unload(self):
            unloads.append(1)

    state = _EngineState(_B(), idle_unload_s=0)
    state.start_load()
    assert in_load.wait(timeout=5)
    state.unload()
    assert unloads == [] and state._unload_pending
    release.set()
    deadline = time.monotonic() + 5
    while not unloads and time.monotonic() < deadline:
        time.sleep(0.02)
    assert unloads == [1]
    assert not state.loaded and state.status == "idle" and not state._unload_pending


def test_inflight_released_on_error():
    class _B(_FakeBackend):
        def prepare(self, text, voice, speed=1.0):
            raise UnknownVoiceError(voice)

    state = _state(_B())
    with pytest.raises(UnknownVoiceError):
        state.synthesize(_req())
    assert state._inflight == 0


# -- unknown voice -> 404 --------------------------------------------------------


def test_unknown_voice_is_404():
    class _B(_FakeBackend):
        def prepare(self, text, voice, speed=1.0):
            raise UnknownVoiceError(voice)

    c = TestClient(create_app(_B()), base_url="http://127.0.0.1")
    r = c.post("/synthesize", json={"text": "hello world", "voice": "zz_nope"})
    assert r.status_code == 404
    assert "zz_nope" in r.json()["detail"]
