"""Unit tests for the two-phase synthesis split (`EngineBackend.prepare` /
`synth_prepared`, driven by `_EngineState.synthesize` in common/server.py).

Run from the repo root:
    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        --with fastapi pytest engines/common/tests

Same `sys.path` trick as `test_guard.py` -- see its module docstring.

What matters here isn't the split itself but its *purpose*: one request's
CPU phase must be able to run while another request holds the GPU lock,
otherwise the accelerator idles through every phonemization (which is what
`ENGINE_CONCURRENCY["kokoro"] > 1` in the API's scheduler assumes).
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common.backend import EngineBackend, PreparedSynth, SynthResult  # noqa: E402
from common.schemas import InfoResponse, SynthesizeRequest, Voice  # noqa: E402
from common.server import SynthesisCancelled, _EngineState, create_app  # noqa: E402

SAMPLE_RATE = 24000


class _FakeBackend(EngineBackend):
    """Minimal backend. `synth` produces audio whose duration passes the
    hallucination guard's bounds (1/60..1/6 s per char)."""

    engine_id = "fake"

    def __init__(self) -> None:
        self.prepare_calls: list[tuple[str, str, float]] = []
        self.synth_calls: list[int | None] = []

    def info(self) -> InfoResponse:
        return InfoResponse(
            engine_id=self.engine_id,
            display_name="Fake",
            version="0",
            license="MIT",
            max_chars=300,
            supports_speed=True,
            timing_source="none",
            coresident=True,
            sample_rate=SAMPLE_RATE,
            languages=["en-US"],
        )

    def voices(self) -> list[Voice]:
        return [Voice(id="v1", name="V1", language="en-US")]

    def load(self, progress_cb) -> None:
        progress_cb("loading", 100)

    def unload(self) -> None:
        pass

    def synth(self, text, voice, speed=1.0, seed=None) -> SynthResult:
        self.synth_calls.append(seed)
        n = int(SAMPLE_RATE * len(text) / 20)  # ~1/20 s per char: in bounds
        return SynthResult(audio=np.zeros(n, dtype=np.int16), sample_rate=SAMPLE_RATE, words=[], seed=seed)


class _SplitBackend(_FakeBackend):
    """Overrides both phases, the way `engines/kokoro/engine.py` does."""

    def prepare(self, text, voice, speed=1.0) -> PreparedSynth:
        self.prepare_calls.append((text, voice, speed))
        return PreparedSynth(text=text.upper(), voice=voice, speed=speed)

    def synth_prepared(self, prepared, seed=None) -> SynthResult:
        self.synth_calls.append(seed)
        n = int(SAMPLE_RATE * len(prepared.text) / 20)
        return SynthResult(
            audio=np.zeros(n, dtype=np.int16), sample_rate=SAMPLE_RATE, words=[], seed=seed
        )


def _state(backend: EngineBackend) -> _EngineState:
    state = _EngineState(backend, idle_unload_s=0)
    # Skip the real load path (thread + warm-up synth): these tests drive
    # `synthesize` directly.
    state.loaded = True
    state.warm = True
    state.status = "ready"
    return state


def _req(text: str = "Hello there, world.") -> SynthesizeRequest:
    return SynthesizeRequest(text=text, voice="v1", speed=1.0)


def test_default_backend_routes_both_phases_to_synth():
    """An engine that overrides nothing behaves exactly as before the
    split: `prepare` just carries the args and `synth_prepared` calls
    `synth`."""
    backend = _FakeBackend()
    prepared = backend.prepare("Hi there.", "v1", 1.25)
    assert (prepared.text, prepared.voice, prepared.speed) == ("Hi there.", "v1", 1.25)
    result = backend.synth_prepared(prepared, seed=7)
    assert backend.synth_calls == [7]
    assert result.seed == 7


def test_server_prepares_once_and_synthesizes_from_the_prepared_value():
    backend = _SplitBackend()
    outcome = _state(backend).synthesize(_req("Hello there, world."))
    assert backend.prepare_calls == [("Hello there, world.", "v1", 1.0)]
    assert len(backend.synth_calls) == 1
    assert not outcome.degraded


def test_guard_retries_reuse_one_prepare():
    """The CPU phase is seed-independent, so a guard retry must not redo
    it -- and `prepared` must survive being synthesized more than once."""

    class _AlwaysDegraded(_SplitBackend):
        def synth_prepared(self, prepared, seed=None) -> SynthResult:
            self.synth_calls.append(seed)
            # Far too long for the text: fails `duration_in_bounds`.
            return SynthResult(
                audio=np.zeros(SAMPLE_RATE * 600, dtype=np.int16),
                sample_rate=SAMPLE_RATE,
                words=[],
                seed=seed,
            )

    backend = _AlwaysDegraded()
    outcome = _state(backend).synthesize(_req())
    assert outcome.degraded
    assert len(backend.synth_calls) == 3  # 1 + max_retries
    assert len(backend.prepare_calls) == 1


def test_cpu_phase_of_one_request_overlaps_the_gpu_phase_of_another():
    """The whole point of the split. Request A holds the GPU lock; while
    it does, request B must get all the way through `prepare`."""
    in_gpu = threading.Event()
    release_gpu = threading.Event()
    prepared_during_gpu = threading.Event()

    class _Blocking(_SplitBackend):
        def prepare(self, text, voice, speed=1.0) -> PreparedSynth:
            if text == "B":
                prepared_during_gpu.set()
            return PreparedSynth(text=text, voice=voice, speed=speed)

        def synth_prepared(self, prepared, seed=None) -> SynthResult:
            if prepared.text == "A":
                in_gpu.set()
                assert release_gpu.wait(timeout=5), "test deadlock"
            n = int(SAMPLE_RATE * len(prepared.text) / 20)
            return SynthResult(
                audio=np.zeros(n, dtype=np.int16), sample_rate=SAMPLE_RATE, words=[], seed=seed
            )

    state = _state(_Blocking())
    a = threading.Thread(target=lambda: state.synthesize(_req("A")), daemon=True)
    a.start()
    assert in_gpu.wait(timeout=5), "request A never reached the GPU phase"

    b = threading.Thread(target=lambda: state.synthesize(_req("B")), daemon=True)
    b.start()
    assert prepared_during_gpu.wait(timeout=5), "B's CPU phase was blocked by A's GPU phase"

    release_gpu.set()
    a.join(timeout=5)
    b.join(timeout=5)
    assert not a.is_alive() and not b.is_alive()


def test_gpu_phase_is_still_serialized():
    """The CPU phase overlaps; the GPU phase must not -- a second forward
    pass entering while one is running is exactly what the synth lock is
    there to prevent."""
    concurrent = []
    inside = threading.Semaphore(0)
    hold = threading.Event()
    lock = threading.Lock()
    depth = {"n": 0}

    class _Counting(_SplitBackend):
        def synth_prepared(self, prepared, seed=None) -> SynthResult:
            with lock:
                depth["n"] += 1
                concurrent.append(depth["n"])
            inside.release()
            hold.wait(timeout=5)
            with lock:
                depth["n"] -= 1
            return SynthResult(
                audio=np.zeros(SAMPLE_RATE, dtype=np.int16),
                sample_rate=SAMPLE_RATE,
                words=[],
                seed=seed,
            )

    state = _state(_Counting())
    threads = [
        threading.Thread(target=lambda: state.synthesize(_req("x" * 20)), daemon=True)
        for _ in range(3)
    ]
    for t in threads:
        t.start()
    assert inside.acquire(timeout=5)
    time.sleep(0.1)  # give the others a chance to (wrongly) get in too
    hold.set()
    for t in threads:
        t.join(timeout=5)
    assert max(concurrent) == 1, f"overlapping GPU phases: {concurrent}"


def test_a_waiting_request_whose_caller_hung_up_is_dropped():
    """The api cancels its requests for the old voice on a voice switch:
    the one being generated finishes, the ones behind it are never made."""
    in_gpu, release_gpu = threading.Event(), threading.Event()
    made: list[str] = []

    class _Blocking(_SplitBackend):
        def synth_prepared(self, prepared, seed=None) -> SynthResult:
            made.append(prepared.text)
            in_gpu.set()
            assert release_gpu.wait(timeout=5), "test deadlock"
            return super().synth_prepared(prepared, seed)

    state = _state(_Blocking())
    hung_up = threading.Event()
    dropped = []

    def old(text: str) -> None:
        try:
            state.synthesize(_req(text), hung_up)
        except SynthesisCancelled:
            dropped.append(text)

    threads = [threading.Thread(target=old, args=("old voice, part one",), daemon=True)]
    threads[0].start()
    assert in_gpu.wait(timeout=5)
    threads.append(threading.Thread(target=old, args=("old voice, part two",), daemon=True))
    threads[1].start()
    time.sleep(0.1)  # waiting for the synth lock by now
    hung_up.set()
    threads.append(threading.Thread(target=lambda: state.synthesize(_req("new voice, part one")), daemon=True))
    threads[2].start()
    release_gpu.set()
    for t in threads:
        t.join(timeout=5)
    assert dropped == ["old voice, part two"]
    assert made == ["OLD VOICE, PART ONE", "NEW VOICE, PART ONE"]
    assert state._inflight == 0


def test_hanging_up_reaches_the_request_through_http():
    """A client that disconnects mid-request sets `cancelled`."""
    seen = threading.Event()

    app = create_app(_SplitBackend())
    orig = _EngineState.synthesize

    def wait_for_hang_up(self, req, cancelled=None):
        assert cancelled.wait(timeout=5)
        seen.set()
        raise SynthesisCancelled()

    body = b'{"text": "Hello there.", "voice": "v1"}'

    async def run() -> None:
        messages = [{"type": "http.request", "body": body, "more_body": False}, {"type": "http.disconnect"}]

        async def receive():
            if len(messages) == 1:
                await asyncio.sleep(0.05)
            return messages.pop(0)

        async def send(_message) -> None:
            pass

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
            "path": "/synthesize", "raw_path": b"/synthesize", "query_string": b"", "scheme": "http",
            "headers": [(b"host", b"localhost"), (b"content-type", b"application/json")],
            "server": ("localhost", 80), "client": ("localhost", 1),
        }
        await app(scope, receive, send)

    _EngineState.synthesize = wait_for_hang_up
    try:
        asyncio.run(asyncio.wait_for(run(), timeout=10))
    finally:
        _EngineState.synthesize = orig
    assert seen.is_set()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
