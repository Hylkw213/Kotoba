"""`ChaosPolicy`: seeded fault injection for `FakeEngine`.

`chaos_transport` wraps one or more `FakeEngine`s in an async
`httpx.MockTransport` that, for every `/synthesize` request, asks the policy
which fault (if any) to inject. The rest of the contract (`/health`,
`/load`, ...) is left alone by default, so the engine looks healthy while
its synthesis misbehaves, which is the case the scheduler's retry/re-arm
logic has to handle on its own.

A run has a "storm" of `storm_calls` synth requests during which each one
faults with probability `fault_rate`, then the engine behaves: that lets a
test assert both "nothing broke during the storm" and "everything that
could recover did recover afterwards".
"""

from __future__ import annotations

import asyncio
import base64
import json
import random
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import httpx

from tests.fake_engine import FakeEngine

# Every fault the policy can pick, and what the engine does:
FAULTS = (
    "status_503",    # "still loading" (EngineManager retries these itself)
    "status_500",    # engine error with a detail body
    "connect",       # connection refused / DNS failure before any response
    "drop",          # connection dropped mid-response (engine crashed)
    "read_timeout",  # engine stopped answering (SIGSTOP'd, GPU hang)
    "bad_wav",       # 200 with base64 that isn't a WAV
    "empty_wav",     # 200 with a valid WAV of zero samples
    "bad_json",      # 200 with a body that isn't JSON at all
    "schema",        # 200 with JSON missing required fields
    "bad_timings",   # 200, word timings out of order / past the text
    "slow",          # correct answer, after a delay
)


@dataclass
class ChaosPolicy:
    seed: int
    fault_rate: float = 0.3
    storm_calls: int = 40
    faults: tuple[str, ...] = FAULTS
    slow_s: float = 0.3
    calls: int = 0
    injected: Counter = field(default_factory=Counter)
    log: list[tuple[int, str, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)

    def pick(self, text: str) -> str | None:
        """The fault for the next synth call, or None to answer normally."""
        self.calls += 1
        if self.calls > self.storm_calls:
            return None
        if self.rng.random() >= self.fault_rate:
            return None
        fault = self.rng.choice(self.faults)
        self.injected[fault] += 1
        self.log.append((self.calls, fault, text[:40]))
        return fault

    def summary(self) -> str:
        return f"seed={self.seed} calls={self.calls} injected={dict(self.injected)}"


def _ok(engine: FakeEngine, body: dict[str, Any]) -> dict[str, Any]:
    return engine.do_synthesize(body["text"], body["voice"], body.get("speed", 1.0))


async def _faulty_synthesize(
    engine: FakeEngine, policy: ChaosPolicy, request: httpx.Request
) -> httpx.Response:
    body = json.loads(request.content)
    fault = policy.pick(body["text"])
    if fault is None:
        return engine.handle(request)
    if fault == "status_503":
        return httpx.Response(503, json={"detail": "model is loading (chaos)"})
    if fault == "status_500":
        return httpx.Response(500, json={"detail": "CUDA error: an illegal memory access (chaos)"})
    if fault == "connect":
        raise httpx.ConnectError("[Errno 111] Connection refused (chaos)", request=request)
    if fault == "drop":
        raise httpx.RemoteProtocolError(
            "Server disconnected without sending a response. (chaos)", request=request
        )
    if fault == "read_timeout":
        raise httpx.ReadTimeout("timed out (chaos)", request=request)
    if fault == "bad_json":
        return httpx.Response(200, content=b"<html>502 Bad Gateway</html>",
                              headers={"content-type": "text/html"})
    if fault == "slow":
        await asyncio.sleep(policy.slow_s)
        return engine.handle(request)

    result = _ok(engine, body)
    if fault == "bad_wav":
        result["audio_wav_b64"] = base64.b64encode(b"RIFF\x00\x00garbage" * 8).decode()
    elif fault == "empty_wav":
        result = dict(result, audio_wav_b64=_empty_wav_b64(engine.sample_rate), duration_s=0.0, words=[])
    elif fault == "schema":
        result.pop("audio_wav_b64", None)
        result["duration_s"] = "long"
    elif fault == "bad_timings":
        n = len(body["text"])
        result["words"] = [
            {"w": "x", "s": 5.0, "e": 1.0, "char_start": n + 10, "char_end": n + 3},
            {"w": "y", "s": -1.0, "e": 9999.0, "char_start": -4, "char_end": 2},
        ]
    return httpx.Response(200, json=result)


def _empty_wav_b64(sample_rate: int) -> str:
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"")
    return base64.b64encode(buf.getvalue()).decode()


def chaos_transport(engines: list[FakeEngine], policy: ChaosPolicy) -> httpx.MockTransport:
    async def handler(request: httpx.Request) -> httpx.Response:
        for eng in engines:
            if eng.matches(request):
                if request.url.path == "/synthesize" and not eng.unreachable:
                    return await _faulty_synthesize(eng, policy, request)
                return eng.handle(request)
        return httpx.Response(404, json={"detail": f"no fake engine registered for {request.url}"})

    return httpx.MockTransport(handler)
