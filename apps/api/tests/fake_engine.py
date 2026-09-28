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

import asyncio
import base64
import io
import json
import math
import re
import struct
import uuid
import wave
from typing import Any

import httpx

_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*")


def _parse_multipart(content_type: str | None, body: bytes) -> tuple[bytes | None, str | None, str | None]:
    """Minimal multipart/form-data parser — enough to recover the `file`
    part's bytes/filename and the `name` field from a real httpx-encoded
    multipart request (used by `EngineManager.add_voice`), without pulling
    in a full parser for what's only ever a two-field test fixture."""
    if not content_type:
        return None, None, None
    m = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', content_type)
    if not m:
        return None, None, None
    boundary = (m.group(1) or m.group(2)).strip().encode()
    file_bytes: bytes | None = None
    filename: str | None = None
    name_field: str | None = None
    for part in body.split(b"--" + boundary):
        if not part or part.strip() in (b"", b"--"):
            continue
        if b"\r\n\r\n" not in part:
            continue
        header_blob, _, content = part.partition(b"\r\n\r\n")
        headers = header_blob.decode("utf-8", "replace")
        content = content
        if content.endswith(b"\r\n"):
            content = content[:-2]
        if 'name="file"' in headers:
            fn_m = re.search(r'filename="([^"]*)"', headers)
            filename = fn_m.group(1) if fn_m else None
            file_bytes = content
        elif 'name="name"' in headers:
            name_field = content.decode("utf-8", "replace")
    return file_bytes, filename, name_field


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
        voice_kind: str = "preset",
        license: str = "MIT",
        force_degraded: bool = False,
        slow_synthesize: bool = False,
        vram_used_mb: float = 0.0,
    ) -> None:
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
        self.voice_kind = voice_kind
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
        self.add_voice_calls: list[tuple[str, str]] = []  # (name, filename)
        self.delete_voice_calls: list[str] = []
        if initially_loaded:
            self.do_load()

    # -- contract responses ---------------------------------------------

    def health(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id, "status": self.status, "loaded": self.loaded,
            "warm": self.warm, "device": "cpu",
            "vram_used_mb": self.vram_used_mb if self.loaded else 0.0,
            "progress": None, "error": None,
        }

    def info(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id, "display_name": self.engine_id, "version": "0.0.1",
            "license": self.license, "max_chars": self.max_chars, "supports_speed": self.supports_speed,
            "timing_source": self.timing_source, "coresident": self.coresident,
            "voice_kind": self.voice_kind, "sample_rate": self.sample_rate,
        }

    def do_add_voice(self, name: str, filename: str | None) -> dict[str, Any]:
        self.add_voice_calls.append((name, filename or ""))
        voice = {
            "id": f"user-{uuid.uuid4().hex[:8]}",
            "name": name,
            "gender": None,
            "description": None,
            "preview_url": None,
            "user_uploaded": True,
        }
        self.voices.append(voice)
        return voice

    def do_delete_voice(self, voice_id: str) -> bool:
        self.delete_voice_calls.append(voice_id)
        for i, v in enumerate(self.voices):
            if v["id"] == voice_id:
                del self.voices[i]
                return True
        return False

    def do_load(self) -> None:
        self.load_calls += 1
        self.loaded = True
        self.warm = True
        self.status = "ready"

    def do_unload(self) -> None:
        self.unload_calls += 1
        self.loaded = False
        self.warm = False
        self.status = "idle"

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
        if path == "/voices" and request.method == "POST":
            if self.voice_kind != "reference":
                return httpx.Response(
                    405, json={"detail": "this engine does not accept uploaded voices"}
                )
            content_type = request.headers.get("content-type")
            file_bytes, filename, name_field = _parse_multipart(content_type, request.content)
            if not file_bytes or not name_field:
                return httpx.Response(400, json={"detail": "missing file or name"})
            voice = self.do_add_voice(name_field, filename)
            return httpx.Response(201, json=voice)
        if path.startswith("/voices/") and request.method == "DELETE":
            if self.voice_kind != "reference":
                return httpx.Response(
                    405, json={"detail": "this engine does not accept uploaded voices"}
                )
            voice_id = path.rsplit("/", 1)[-1]
            deleted = self.do_delete_voice(voice_id)
            if not deleted:
                return httpx.Response(
                    404, json={"detail": f"unknown user-uploaded voice {voice_id!r}"}
                )
            return httpx.Response(204)
        if path == "/load":
            self.do_load()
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
