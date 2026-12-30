"""`FakeEngine`: an in-memory stand-in for the engine HTTP contract
(`/health /info /voices /load /unload /synthesize`), for wiring into an
`httpx.MockTransport` so `EngineManager`/`Scheduler` tests don't need a
real (GPU) engine container.

`do_synthesize` returns a synthetic sine WAV (24 kHz, ~1s per 20 chars by
default) plus evenly-spaced words whose char ranges land on real word
boundaries within the *normalized* text handed to it (mirroring how a real
engine's tokenizer stops before trailing punctuation — verified against
the live Kokoro container while building the M3 backend).
"""

from __future__ import annotations

import base64
import io
import json
import math
import re
import struct
import wave
from typing import Any

import httpx

_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*")


def make_wav_b64(duration_s: float, sample_rate: int = 24000, freq_hz: float = 220.0) -> str:
    n_samples = max(1, int(duration_s * sample_rate))
    amp = 3000
    frames = bytearray()
    for i in range(n_samples):
        val = int(amp * math.sin(2 * math.pi * freq_hz * i / sample_rate))
        frames += struct.pack("<h", val)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return base64.b64encode(buf.getvalue()).decode("ascii")


def evenly_spaced_words(text: str, duration_s: float) -> list[dict[str, Any]]:
    tokens = [(m.start(), m.end()) for m in _WORD_RE.finditer(text)]
    if not tokens:
        return []
    per = duration_s / len(tokens)
    words: list[dict[str, Any]] = []
    t = 0.0
    for s, e in tokens:
        words.append({"w": text[s:e], "s": round(t, 6), "e": round(t + per, 6), "char_start": s, "char_end": e})
        t += per
    return words


class FakeEngine:
    """One fake engine's server state + HTTP handling. Records calls
    (`load_calls`, `unload_calls`, `synth_calls`) so tests can assert
    ordering (e.g. "unload happened before the target's load")."""

    def __init__(
        self,
        engine_id: str,
        base_url: str,
        *,
        voices: list[dict[str, Any]] | None = None,
        coresident: bool = False,
        supports_speed: bool = True,
        timing_source: str = "native",
        sample_rate: int = 24000,
        max_chars: int = 300,
        chars_per_second: float = 20.0,
        fail_synthesize: bool = False,
        initially_loaded: bool = False,
        license: str = "MIT",
        force_degraded: bool = False,
        slow_synthesize: bool = False,
        vram_used_mb: float = 0.0,
        device: str = "cuda",
        ram_private_mb: float | None = None,
        cpu_first: bool = False,
        downloaded: bool | None = True,
        gpu_usable: bool | None = None,
    ) -> None:
        self.gpu_usable = gpu_usable  # None: it doesn't know yet, or doesn't say
        self.downloaded = downloaded  # None: an engine that doesn't say
        # Starts on the CPU and moves to `device` on `POST /gpu` (ADR 56).
        self.starts_on_cpu = cpu_first
        self.on_cpu = cpu_first
        self.gpu_is_final = False
        self.fails_on_cpu = False
        self.gpu_calls = 0
        # With `slow_move`, `POST /gpu` only starts it: `end_move` ends it.
        self.slow_move = self.moving = False
        self.process = 1
        self._gpu_device = device
        self.engine_id = engine_id
        self.base_url = base_url.rstrip("/")
        self.voices = voices or [
            {"id": "v1", "name": "Voice One", "gender": None, "description": None,
             "preview_url": None, "user_uploaded": False}
        ]
        self.coresident = coresident
        self.supports_speed = supports_speed
        self.timing_source = timing_source
        self.sample_rate = sample_rate
        self.max_chars = max_chars
        self.chars_per_second = chars_per_second
        self.fail_synthesize = fail_synthesize
        self.license = license
        # Lets a test force the *engine's own* guard to report
        # `meta.degraded=True` on every synth (e.g. an alignment-coverage
        # or duration-bounds hit inside the engine container), independent
        # of whatever the API's own scheduler-side heuristic would decide
        # from duration/text length alone — regression coverage for the
        # scheduler/export "ignores engine meta.degraded" bug.
        self.force_degraded = force_degraded
        self.slow_synthesize = slow_synthesize
        # Reported by `/health` while `loaded` -- lets VRAM-governor tests
        # (`tests/test_vram.py`) exercise `EngineManager.vram_status()`'s
        # per-engine numbers and the "refine expected VRAM from what was
        # actually observed after load" behavior without a real engine.
        self.vram_used_mb = vram_used_mb
        # What it holds there while nothing is loaded: PyTorch's context.
        self.vram_left_mb = 0.0
        # `/health`'s `ram_private_mb` while loaded (None: an engine that
        # doesn't say, like one older than #247).
        self.ram_private_mb = ram_private_mb

        self.loaded = False
        self.warm = False
        self.status = "idle"
        # See `set_unreachable` — simulates the container being fully down
        # (e.g. `docker compose stop engine-*`): every request raises a
        # connection error instead of getting a response at all.
        self.unreachable = False
        self.load_calls = 0
        self.unload_calls = 0
        self.synth_calls: list[tuple[str, str, float]] = []
        if initially_loaded:
            self.do_load()

    # -- contract responses ---------------------------------------------

    @property
    def device(self) -> str:
        return "cpu" if self.on_cpu else self._gpu_device

    def health(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id, "status": self.status, "loaded": self.loaded,
            "warm": self.warm, "device": self.device,
            "vram_used_mb": self.vram_used_mb if self.loaded and not self.on_cpu else self.vram_left_mb,
            "cpu_first": self.on_cpu and not self.moving and not self.gpu_is_final,
            "moving": self.moving, "process": str(self.process),
            **({"downloaded": self.downloaded} if self.downloaded is not None else {}),
            **({"ram_private_mb": self.ram_private_mb if self.loaded else None} if self.ram_private_mb is not None else {}),
            **({"gpu_usable": self.gpu_usable} if self.gpu_usable is not None else {}),
            "progress": None, "error": None,
        }

    def info(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id, "display_name": self.engine_id, "version": "0.0.1",
            "license": self.license, "max_chars": self.max_chars, "supports_speed": self.supports_speed,
            "timing_source": self.timing_source, "coresident": self.coresident,
            "sample_rate": self.sample_rate,
        }

    def do_load(self) -> None:
        self.load_calls += 1
        if self.on_cpu and self.fails_on_cpu:
            self.on_cpu = False  # idle again: the next load goes to `device`
            return
        self.loaded = True
        self.warm = True
        self.status = "ready"

    def end_move(self, *, failed: bool = False, final: bool = False) -> None:
        """`final`: it says that it won't try again."""
        self.moving, self.on_cpu, self.gpu_is_final = False, failed, final

    def do_unload(self) -> None:
        self.unload_calls += 1
        self.loaded = False
        self.warm = False
        self.status = "idle"
        self.on_cpu = self.starts_on_cpu
        self.moving = self.gpu_is_final = False

    def restart(self) -> None:
        """It died, and is back before anyone noticed."""
        self.do_unload()
        self.process += 1

    def do_synthesize(self, text: str, voice: str, speed: float) -> dict[str, Any]:
        import time
        self.synth_calls.append((text, voice, speed))
        # If slow_synthesize is enabled, sleep briefly to allow tests to
        # trigger deletes while synthesis is in-flight
        if self.slow_synthesize:
            time.sleep(0.2)
        divisor = speed if self.supports_speed else 1.0
        duration_s = max(0.05, len(text) / self.chars_per_second) / divisor
        words = None if self.timing_source == "none" else evenly_spaced_words(text, duration_s)
        return {
            "sample_rate": self.sample_rate,
            "duration_s": duration_s,
            "audio_wav_b64": make_wav_b64(duration_s, self.sample_rate),
            "words": words,
            "timing_source": self.timing_source,
            "meta": {"seed": None, "gen_time_s": 0.01, "retries": 0, "degraded": self.force_degraded},
        }

    def set_unreachable(self, unreachable: bool) -> None:
        """Toggles a fully-down-container simulation: while `True`, every
        request (health/info/voices/load/unload/synthesize) raises
        `httpx.ConnectError` instead of returning a response — mirroring
        `docker compose stop engine-*` (the live bug this reproduces:
        `[Errno -3] Temporary failure in name resolution`). Flip back to
        `False` to simulate the container coming back up; existing
        loaded/warm state (or lack of it) is left as-is, exactly like a
        real container that was stopped and restarted."""
        self.unreachable = unreachable

    # -- request routing ---------------------------------------------------

    def matches(self, request: httpx.Request) -> bool:
        return str(request.url).startswith(self.base_url)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.unreachable:
            raise httpx.ConnectError(
                "[Errno -3] Temporary failure in name resolution", request=request
            )
        path = request.url.path
        if path == "/health":
            return httpx.Response(200, json=self.health())
        if path == "/info":
            return httpx.Response(200, json=self.info())
        if path == "/voices" and request.method == "GET":
            return httpx.Response(200, json=self.voices)
        if path == "/load":
            self.do_load()
            return httpx.Response(202, json={"accepted": True})
        if path == "/gpu":
            self.gpu_calls += 1
            self.moving = True
            if not self.slow_move:
                self.end_move()
            return httpx.Response(202, json={"accepted": True})
        if path == "/unload":
            self.do_unload()
            return httpx.Response(200, json=self.health())
        if path == "/synthesize":
            if self.fail_synthesize:
                return httpx.Response(500, json={"detail": "synthesize failed (forced)"})
            body = json.loads(request.content)
            # Mirrors the real engine's `engines/common/server.py` "text
            # must not be empty" 400 -- a chunk whose normalized_text
            # strips to nothing (e.g. a lone "*" scene-break marker) is a
            # permanent, deterministic rejection, not something a real
            # engine container would ever accept, so the fake needs to
            # reject it too for export's permanent-4xx handling to have
            # anything to be tested against.
            if not body["text"].strip():
                return httpx.Response(400, json={"detail": "text must not be empty"})
            # Same limit check (and wording) as the real server.
            if len(body["text"]) > self.max_chars:
                return httpx.Response(
                    400,
                    json={"detail": f"text exceeds max_chars ({len(body['text'])} > {self.max_chars})"},
                )
            result = self.do_synthesize(body["text"], body["voice"], body.get("speed", 1.0))
            return httpx.Response(200, json=result)
        return httpx.Response(404, json={"detail": f"no such route {path!r}"})


def make_transport(engines: list[FakeEngine]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        for eng in engines:
            if eng.matches(request):
                return eng.handle(request)
        return httpx.Response(404, json={"detail": f"no fake engine registered for {request.url}"})

    return httpx.MockTransport(handler)
