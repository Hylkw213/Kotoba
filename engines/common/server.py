"""The one implementation of the engine HTTP contract.

Every `engines/*/run.py` calls `create_app(backend)` with a concrete
`EngineBackend` and gets a FastAPI app implementing:
    GET  /health
    GET  /info
    GET  /voices
    POST /voices        (reference-clip engines only; 404 otherwise)
    POST /load
    POST /unload
    POST /synthesize

See the plan's "Architecture -> Engine HTTP contract" table and
`engines/common/schemas.py` for the exact wire shapes.
"""

from __future__ import annotations

import logging
import os
import threading
import time

from fastapi import FastAPI, HTTPException

from common.audio import pcm16_to_wav_b64, trim_trailing_silence
from common.backend import EngineBackend
from common.schemas import (
    HealthResponse,
    InfoResponse,
    LoadAccepted,
    Progress,
    SynthesizeMeta,
    SynthesizeRequest,
    SynthesizeResponse,
    Voice,
)

logger = logging.getLogger("engine.server")


class _EngineState:
    """Owns load/unload/synth lifecycle and thread-safety for one backend."""

    def __init__(self, backend: EngineBackend, idle_unload_s: float) -> None:
        self.backend = backend
        self.idle_unload_s = idle_unload_s

        self.status: str = "idle"  # idle | loading | ready | error
        self.loaded = False
        self.warm = False
        self.error: str | None = None
        self.progress: Progress | None = None

        self._state_lock = threading.Lock()
        self._synth_lock = threading.Lock()
        self._last_activity = time.monotonic()

        idle_thread = threading.Thread(target=self._idle_watchdog, daemon=True)
        idle_thread.start()

    # -- helpers ---------------------------------------------------------
    def _touch(self) -> None:
        self._last_activity = time.monotonic()

    def _idle_watchdog(self) -> None:
        if self.idle_unload_s <= 0:
            return
        while True:
            time.sleep(5)
            with self._state_lock:
                should_unload = (
                    self.loaded
                    and self.warm
                    and (time.monotonic() - self._last_activity) > self.idle_unload_s
                )
            if should_unload:
                logger.info("idle for >%ss, unloading", self.idle_unload_s)
                self.unload()

    # -- health ------------------------------------------------------------
    def health(self) -> HealthResponse:
        with self._state_lock:
            return HealthResponse(
                engine_id=self.backend.engine_id,
                status=self.status,  # type: ignore[arg-type]
                loaded=self.loaded,
                warm=self.warm,
                device=self.backend.device,
                vram_used_mb=_vram_used_mb(),
                progress=self.progress,
                error=self.error,
            )

    # -- load / unload -----------------------------------------------------
    def start_load(self) -> None:
        with self._state_lock:
            if self.loaded or self.status == "loading":
                return
            self.status = "loading"
            self.error = None
            self.progress = Progress(stage="downloading", pct=0)
        thread = threading.Thread(target=self._do_load, daemon=True)
        thread.start()

    def _do_load(self) -> None:
        try:
            def cb(stage: str, pct: float) -> None:
                with self._state_lock:
                    self.progress = Progress(stage=stage, pct=pct)  # type: ignore[arg-type]

            self.backend.load(cb)
            with self._state_lock:
                self.loaded = True
                self.progress = Progress(stage="warming", pct=0)

            # Warm-up synth: pays for MIOpen kernel search / first-call
            # overhead here instead of on the user's first real request.
            voices = self.backend.voices()
            voice_id = voices[0].id if voices else "default"
            with self._synth_lock:
                self.backend.synth("Warming up the model.", voice_id)

            with self._state_lock:
                self.warm = True
                self.status = "ready"
                self.progress = None
            self._touch()
        except Exception as exc:  # noqa: BLE001 - reported via /health
            logger.exception("load failed")
            with self._state_lock:
                self.status = "error"
                self.error = str(exc)
                self.loaded = False
                self.warm = False
                self.progress = None

    def unload(self) -> None:
        with self._state_lock:
            if not self.loaded:
                return
        with self._synth_lock:
            self.backend.unload()
        with self._state_lock:
            self.loaded = False
            self.warm = False
            self.status = "idle"
            self.progress = None

    # -- synth ---------------------------------------------------------
    def ensure_loaded_blocking(self, timeout_s: float = 1800.0) -> None:
        with self._state_lock:
            already = self.loaded and self.warm
            errored = self.status == "error"
        if already:
            return
        if not errored:
            self.start_load()
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with self._state_lock:
                if self.warm and self.status == "ready":
                    return
                if self.status == "error":
                    raise RuntimeError(self.error or "load failed")
            time.sleep(0.2)
        raise TimeoutError("timed out waiting for engine to load")

    def synthesize(self, req: SynthesizeRequest):
        self._touch()
        self.ensure_loaded_blocking()
        t0 = time.monotonic()
        with self._synth_lock:
            result = self.backend.synth(
                text=req.text, voice=req.voice, speed=req.speed, seed=req.seed
            )
        gen_time_s = time.monotonic() - t0
        self._touch()
        return result, gen_time_s


def _vram_used_mb() -> float | None:
    try:
        import torch

        if torch.cuda.is_available():
            return torch.cuda.memory_allocated() / (1024 * 1024)
    except Exception:  # noqa: BLE001
        pass
    return None


def _idle_unload_s_from_env() -> float:
    try:
        return float(os.environ.get("ENGINE_IDLE_UNLOAD_S", "900"))
    except ValueError:
        return 900.0


def create_app(backend: EngineBackend) -> FastAPI:
    app = FastAPI(title=f"engine-{backend.engine_id}")
    state = _EngineState(backend, idle_unload_s=_idle_unload_s_from_env())
    info = backend.info()

    @app.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return state.health()

    @app.get("/info", response_model=InfoResponse)
    def get_info() -> InfoResponse:
        return info

    @app.get("/voices", response_model=list[Voice])
    def get_voices() -> list[Voice]:
        return backend.voices()

    @app.post("/voices", response_model=Voice, status_code=201)
    async def add_voice() -> Voice:
        # Reference-clip voice upload is an M5 feature (Chatterbox/TADA).
        # Preset-voice engines (Kokoro) don't support it.
        if info.voice_kind != "reference" or not hasattr(backend, "add_voice"):
            raise HTTPException(
                status_code=404, detail="this engine does not accept uploaded voices"
            )
        raise HTTPException(status_code=501, detail="not implemented")

    @app.post("/load", status_code=202, response_model=LoadAccepted)
    def load() -> LoadAccepted:
        state.start_load()
        return LoadAccepted()

    @app.post("/unload")
    def unload() -> HealthResponse:
        state.unload()
        return state.health()

    @app.post("/synthesize", response_model=SynthesizeResponse)
    def synthesize(req: SynthesizeRequest) -> SynthesizeResponse:
        text = req.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="text must not be empty")
        if len(req.text) > info.max_chars:
            raise HTTPException(
                status_code=400,
                detail=f"text exceeds max_chars ({len(req.text)} > {info.max_chars})",
            )
        try:
            result, gen_time_s = state.synthesize(req)
        except TimeoutError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            logger.exception("synthesis failed")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        audio = trim_trailing_silence(result.audio, result.sample_rate)
        duration_s = len(audio) / result.sample_rate if result.sample_rate else 0.0
        words = result.words
        if words:
            # Native/aligned timestamps may extend into the trailing silence
            # we just trimmed; clamp so every word lies within the audio.
            words = [
                w.model_copy(update={"s": min(w.s, duration_s), "e": min(w.e, duration_s)})
                for w in words
            ]
        return SynthesizeResponse(
            sample_rate=result.sample_rate,
            duration_s=duration_s,
            audio_wav_b64=pcm16_to_wav_b64(audio, result.sample_rate),
            words=words,
            timing_source=info.timing_source,
            meta=SynthesizeMeta(
                seed=result.seed, gen_time_s=gen_time_s, retries=result.retries
            ),
        )

    return app
