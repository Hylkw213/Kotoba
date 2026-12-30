"""The one implementation of the engine HTTP contract.

Every `engines/*/run.py` calls `create_app(backend)` with a concrete
`EngineBackend` and gets a FastAPI app implementing:
    GET  /health
    GET  /info
    GET  /voices
    POST /load
    POST /unload
    POST /gpu                         (from the CPU to the graphics card)
    POST /synthesize
    POST /voices/{voice_id}/install   (optional voice management)
    DELETE /voices/{voice_id}
    POST /voices/blends
    POST /voices/designs/takes        (optional voices from a description)
    POST /voices/designs
    POST /voices/clones
    POST /voices/paces

See the plan's "Architecture -> Engine HTTP contract" table and
`engines/common/schemas.py` for the exact wire shapes.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import os
import random
import threading
import time
import uuid
from typing import Callable

from fastapi import FastAPI, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from common import cpu_memory, guard, ram, rocm, vram
from common.audio import pcm16_to_wav_b64, trim_silence, wav_b64_to_pcm16
from common.backend import EngineBackend, SynthResult, VoiceManagementError
from common.guard import SynthAttempt
from common.security import LocalGuardMiddleware, warn_if_no_token
from common.schemas import (
    CloneVoiceRequest,
    CreateBlendRequest,
    DesignTake,
    DesignTakeRequest,
    EngineStatus,
    HealthResponse,
    InfoResponse,
    LoadAccepted,
    PaceVoiceRequest,
    Progress,
    ProgressStage,
    SaveDesignRequest,
    SynthesizeMeta,
    SynthesizeRequest,
    SynthesizeResponse,
    Voice,
)

logger = logging.getLogger("engine.server")


class SynthesisCancelled(Exception):
    """The caller hung up before its request got its turn."""


class _EngineState:
    """Owns load/unload/synth lifecycle and thread-safety for one backend."""

    def __init__(self, backend: EngineBackend, idle_unload_s: float) -> None:
        self.backend = backend
        self.idle_unload_s = idle_unload_s
        self.process = uuid.uuid4().hex
        self.timing_source = backend.info().timing_source

        self.status: EngineStatus = "idle"
        self.loaded = False
        self.warm = False
        self.error: str | None = None
        self.progress: Progress | None = None

        self._state_lock = threading.Lock()
        # Two locks, deliberately: `_prepare_lock` serializes the CPU phase
        # (text -> phonemes, see `EngineBackend.prepare` -- G2P frontends
        # are rarely reentrant) and `_synth_lock` the GPU phase. Because
        # they're separate, request B's CPU work runs *while* request A
        # holds the GPU, which is what keeps the accelerator busy under a
        # batch workload ("Generate all"); with one lock the GPU sat idle
        # for the whole of every request's phonemization.
        self._prepare_lock = threading.Lock()
        self._synth_lock = threading.Lock()
        self._last_activity = time.monotonic()
        # Unload safety. `_inflight` counts synth requests between entering
        # `synthesize` and finishing (guarded by `_state_lock`); `unload`
        # refuses to run while it is > 0 or a load is in progress, so the
        # idle watchdog or /unload can't pull the model out from under a
        # request. `_lifecycle_lock` serializes backend.load vs backend.unload.
        self._inflight = 0
        self._lifecycle_lock = threading.Lock()
        # `start_gpu`'s thread is loading the model on the graphics card.
        self._moving = False
        # Set by `unload()` when it had to wait for the engine to go idle.
        self._unload_pending = False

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
                    and self._inflight == 0  # never idle mid-request
                    and (time.monotonic() - self._last_activity) > self.idle_unload_s
                )
            if should_unload:
                logger.info("idle for >%ss, unloading", self.idle_unload_s)
                self.unload()

    # -- health ------------------------------------------------------------
    def health(self) -> HealthResponse:
        with self._state_lock:
            cpu_first = self.backend.cpu_first()  # before `device`, which it can change
            return HealthResponse(
                engine_id=self.backend.engine_id,
                status=self.status,
                loaded=self.loaded,
                warm=self.warm,
                device=self.backend.device,
                vram_used_mb=_vram_used_mb(),
                ram_private_mb=ram.ram_private_mb(),
                cpu_first=cpu_first,
                moving=self._moving,
                process=self.process,
                gpu_usable=vram.gpu_usable(),
                downloaded=self.backend.downloaded(),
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
            # "downloading" only once the backend really downloads something.
            self.progress = Progress(stage="loading", pct=0)
        thread = threading.Thread(target=self._do_load, daemon=True)
        thread.start()

    def _do_load(self) -> None:
        try:
            def cb(stage: ProgressStage, pct: float) -> None:
                with self._state_lock:
                    self.progress = Progress(stage=stage, pct=pct)

            # Before the model is built: AMD cards use standard attention
            # (common/rocm.py). Not for a start on the CPU: it imports torch.
            if not self.backend.cpu_first():
                rocm.use_standard_attention()
            with self._lifecycle_lock:  # not concurrently with backend.unload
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
            if self.timing_source == "aligned":
                # Download/load the recognizer now, not on the first chunk.
                from common import align

                align.preload()

            with self._state_lock:
                self.warm = True
                self.status = "ready"
                self.progress = None
            self._touch()
            self._run_pending_unload()  # outside every lock
        except Exception as exc:  # noqa: BLE001 - reported via /health
            on_cpu, error = self.backend.cpu_start_failed(), str(exc)
            logger.exception("couldn't start on the CPU" if on_cpu else "load failed")
        else:
            return
        # Here the exception is gone, which held on to what was loaded. Still
        # "loading" until that is freed: the api measures the memory after it.
        try:
            with self._lifecycle_lock, self._synth_lock:
                if not on_cpu:
                    self.backend.load_failed()
                gc.collect()
                vram.release_cached()
        except Exception:  # noqa: BLE001 - what went wrong first is what counts
            logger.warning("couldn't free what was loaded", exc_info=True)
        with self._state_lock:
            # Not an error yet: it can still load on the graphics card.
            self.status = "idle" if on_cpu else "error"
            self.error = None if on_cpu else error
            self.loaded = False
            self.warm = False
            self.progress = None
            self._unload_pending = False  # failed load: nothing to unload

    def start_gpu(self) -> None:
        """From the CPU to the graphics card, in the background: what is
        asked meanwhile is still spoken on the CPU."""
        with self._state_lock:
            if self._moving or not self.warm or not self.backend.cpu_first():
                return
            self._moving = True
        threading.Thread(target=self._do_move, daemon=True).start()

    def _do_move(self) -> None:
        try:
            if not self._move():
                # What was loaded of the model is only garbage now that the
                # exception is gone. Its memory stays with PyTorch until told.
                gc.collect()
                with self._synth_lock:
                    vram.release_cached()
        finally:
            with self._state_lock:
                self._moving = False
            self._run_pending_unload()

    def _move(self) -> bool:
        t0 = time.monotonic()
        try:
            rocm.use_standard_attention()
            switch = self.backend.load_gpu()
            with self._synth_lock:
                switch()
        except Exception:  # noqa: BLE001 - it still speaks
            logger.warning("couldn't move to the graphics card; staying on the CPU", exc_info=True)
            return False
        logger.info("on the graphics card after %.1f s", time.monotonic() - t0)
        return True

    def unload(self) -> None:
        """Unload the model. If a synth request is in flight or a load/warm-up
        (also one onto the graphics card) is running, defer: record `_unload_pending` and return; the unload
        then runs as soon as the engine goes idle (`_run_pending_unload`,
        called when the last request ends and when a load finishes). The
        api polls /health for `loaded == false`, so it must eventually happen."""
        with self._state_lock:
            if self._busy():
                self._unload_pending = True
                return
        self._run_unload()

    def _busy(self) -> bool:
        """Must not be unloaded now. Under `_state_lock`."""
        return self._inflight > 0 or self.status == "loading" or self._moving

    def cancel_pending_unload(self) -> None:
        """An explicit /load supersedes an earlier deferred /unload. Only the
        endpoint calls this; synth traffic must not override the api's
        unload decision."""
        with self._state_lock:
            self._unload_pending = False

    def _run_pending_unload(self) -> None:
        """Perform a deferred unload if one is pending and we're idle now.
        Must be called WITHOUT `_state_lock` held (and from no thread that
        holds `_lifecycle_lock`: `_do_load` calls it after releasing it)."""
        with self._state_lock:
            go = self._unload_pending and not self._busy()
        if go:
            self._run_unload()

    def _run_unload(self) -> None:
        with self._lifecycle_lock:
            with self._state_lock:
                if self._busy():
                    self._unload_pending = True  # raced with a new request
                    return
                self._unload_pending = False
                if not self.loaded:
                    return
                # Flip the flags *before* unloading (still under the state
                # lock, so no request can slip in between the check above and
                # this): a request arriving now sees "not loaded" and starts
                # a fresh load, which waits on `_lifecycle_lock` for us.
                self.loaded = False
                self.warm = False
                self.status = "idle"
                self.progress = None
            with self._synth_lock:
                self.backend.unload()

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
                if self.status in ("error", "idle"):  # idle: `cpu_start_failed`
                    raise RuntimeError(self.error or "load failed")
            time.sleep(0.2)
        raise TimeoutError("timed out waiting for engine to load")

    def synthesize(
        self, req: SynthesizeRequest, cancelled: threading.Event | None = None
    ) -> guard.GuardOutcome[SynthResult]:
        """`cancelled` is set when the caller hangs up (the api drops its
        requests for the old voice when a listener picks another). A request
        still waiting for a lock then raises `SynthesisCancelled` instead of
        making audio nobody will fetch; a forward pass that already started
        can't be interrupted and finishes."""
        return self._as_request(lambda: self._synthesize(req, cancelled or threading.Event()))

    def design_take(self, req: DesignTakeRequest) -> guard.GuardOutcome[SynthResult]:
        """One take of a voice made from a description."""
        text = self.backend.design_text(req.description, req.language)

        def make(seed: int | None):
            # Always a seed of its own: every take is meant to be different.
            seed = random.randint(0, 2**31 - 1) if seed is None else seed
            return self.backend.design_voice(req.description, req.language, seed)

        def run() -> guard.GuardOutcome[SynthResult]:
            self._touch()
            self.ensure_loaded_blocking()
            return self._guarded(text, make, None, lambda: None)

        return self._as_request(run)

    def _as_request(self, run: Callable[[], guard.GuardOutcome[SynthResult]]) -> guard.GuardOutcome[SynthResult]:
        """Runs `run` counted as in flight, then tidies up after it."""
        with self._state_lock:
            self._inflight += 1
        try:
            return run()
        finally:
            with self._state_lock:
                self._inflight -= 1
                idle = self._inflight == 0
            if idle:
                # Between requests, hand the allocator's cache back so the
                # engine's footprint (and `vram_used_mb`) is what it needs
                # at rest, not its largest chunk's peak. Under the synth
                # lock so it never races a synthesis in this process.
                with self._synth_lock:
                    vram.release_cached()
            # And the CPU heap's: what this request freed goes back to the
            # system rather than staying in the heap (see `cpu_memory`).
            # Not only when idle: the api keeps two requests going.
            cpu_memory.trim()
            self._touch()  # idle clock starts when the request ends
            self._run_pending_unload()  # deferred unload, now that we may be idle

    def _synthesize(self, req: SynthesizeRequest, cancelled: threading.Event) -> guard.GuardOutcome[SynthResult]:
        def check() -> None:
            if cancelled.is_set():
                raise SynthesisCancelled()

        self._touch()
        self.ensure_loaded_blocking()

        # CPU phase first, off the GPU lock (see `_prepare_lock`). Done
        # once even when the guard retries -- it's seed-independent.
        with self._prepare_lock:
            check()
            prepared = self.backend.prepare(req.text, req.voice, req.speed)

        return self._guarded(
            req.text, lambda seed: self.backend.synth_prepared(prepared, seed=seed), req.seed, check
        )

    def _guarded(
        self,
        text: str,
        make: Callable[[int | None], SynthResult],
        seed: int | None,
        check: Callable[[], None],
    ) -> guard.GuardOutcome[SynthResult]:
        """`make(seed)` under the GPU lock, its words timed, retried by the
        guard when the take is bad. `check` raises if the caller is gone."""

        def attempt(seed: int | None):
            self._touch()
            t0 = time.monotonic()
            with self._synth_lock:
                check()
                result = make(seed)
                # Never idle while a book is prepared, so the between-
                # requests release above doesn't run: trim a grown cache
                # here, still under the lock (see `BUSY_CACHE_LIMIT_MB`).
                vram.release_cached_over()
            gen_time_s = time.monotonic() - t0
            if self.timing_source == "aligned":
                # No native timings: listen to the take (CPU, outside the
                # GPU lock so the next request's forward pass can run).
                from common import align

                check()
                found = align.align(text, result.audio, result.sample_rate, result.language)
                result.words = found.words
                return (
                    result,
                    gen_time_s,
                    SynthAttempt(
                        audio_len=len(result.audio),
                        sample_rate=result.sample_rate,
                        # Only the words actually heard count as "timed".
                        words=found.words[: found.heard],
                        expected_words=found.total,
                        complete=found.complete,
                    ),
                )
            return (
                result,
                gen_time_s,
                SynthAttempt(
                    audio_len=len(result.audio),
                    sample_rate=result.sample_rate,
                    words=result.words,
                    expected_words=getattr(result, "expected_words", None),
                ),
            )

        outcome = guard.synthesize_with_guard(
            attempt, text, self.timing_source, seed=seed
        )
        self._touch()
        return outcome


def _vram_used_mb() -> float | None:
    return vram.vram_used_mb()


def _idle_unload_s_from_env() -> float:
    try:
        return float(os.environ.get("ENGINE_IDLE_UNLOAD_S", "900"))
    except ValueError:
        return 900.0


def create_app(backend: EngineBackend) -> FastAPI:
    app = FastAPI(title=f"engine-{backend.engine_id}")
    # Host/Origin checks + bearer token from ENGINE_TOKEN (ADR 0029); /health
    # stays open for the desktop app's own probes.
    warn_if_no_token(os.environ.get("ENGINE_TOKEN") or None)
    app.add_middleware(LocalGuardMiddleware, token=lambda: os.environ.get("ENGINE_TOKEN") or None)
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

    def _vm(fn, *args):
        try:
            return fn(*args)
        except VoiceManagementError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    # NB: declared before `/voices/{voice_id}/install` etc. so the literal
    # `/voices/blends` path is never captured by a path parameter.
    @app.post("/voices/blends", status_code=201, response_model=Voice)
    def create_blend(req: CreateBlendRequest) -> Voice:
        return _vm(backend.create_blend, req.name, req.components, req.try_out)

    @app.post("/voices/designs/takes", response_model=DesignTake)
    def design_take(req: DesignTakeRequest) -> DesignTake:
        try:
            result = _vm(state.design_take, req).result
        except HTTPException:
            raise
        except TimeoutError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            logger.exception("making a voice failed")
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        audio, _ = trim_silence(result.audio, result.sample_rate)
        if not len(audio):
            raise HTTPException(status_code=500, detail="the engine produced no audible audio; try again")
        return DesignTake(
            take_id=_vm(backend.keep_take, req.description, req.language, audio, result.sample_rate),
            audio_wav_b64=pcm16_to_wav_b64(audio, result.sample_rate),
            sample_rate=result.sample_rate,
            duration_s=len(audio) / result.sample_rate,
        )

    @app.post("/voices/designs", status_code=201, response_model=Voice)
    def save_design(req: SaveDesignRequest) -> Voice:
        return _vm(backend.save_design, req.take_id, req.name)

    @app.post("/voices/clones", status_code=201, response_model=Voice)
    def clone_voice(req: CloneVoiceRequest) -> Voice:
        try:
            audio, sample_rate = wav_b64_to_pcm16(req.audio_wav_b64)
        except Exception as exc:  # noqa: BLE001 -- wave and base64 raise all sorts
            raise HTTPException(status_code=400, detail="audio_wav_b64 is not a mono 16-bit WAV") from exc
        return _vm(backend.clone_voice, req.name, req.language, audio, sample_rate, req.try_out)

    @app.post("/voices/paces", status_code=201, response_model=Voice)
    def pace_voice(req: PaceVoiceRequest) -> Voice:
        return _vm(backend.pace_voice, req.name, req.voice, req.pace, req.try_out)

    @app.post("/voices/{voice_id}/install", response_model=Voice)
    def install_voice(voice_id: str) -> Voice:
        return _vm(backend.install_voice, voice_id)

    @app.delete("/voices/{voice_id}", status_code=204)
    def delete_voice(voice_id: str) -> Response:
        _vm(backend.delete_voice, voice_id)
        return Response(status_code=204)

    @app.post("/load", status_code=202, response_model=LoadAccepted)
    def load() -> LoadAccepted:
        state.cancel_pending_unload()
        state.start_load()
        return LoadAccepted()

    @app.post("/unload")
    def unload() -> HealthResponse:
        state.unload()
        return state.health()

    @app.post("/gpu", status_code=202, response_model=LoadAccepted)
    def gpu() -> LoadAccepted:
        state.start_gpu()
        return LoadAccepted()

    @app.post("/synthesize", response_model=SynthesizeResponse)
    async def synthesize(req: SynthesizeRequest, request: Request) -> SynthesizeResponse:
        cancelled = threading.Event()

        async def watch_disconnect() -> None:
            # The body has been read, so the next message is the disconnect.
            while (await request.receive())["type"] != "http.disconnect":
                pass
            cancelled.set()

        watcher = asyncio.create_task(watch_disconnect())
        try:
            return await run_in_threadpool(_synthesize, req, cancelled)
        finally:
            watcher.cancel()

    def _synthesize(req: SynthesizeRequest, cancelled: threading.Event) -> SynthesizeResponse:
        text = req.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="text must not be empty")
        if len(req.text) > info.max_chars:
            raise HTTPException(
                status_code=400,
                detail=f"text exceeds max_chars ({len(req.text)} > {info.max_chars})",
            )
        try:
            outcome = state.synthesize(req, cancelled)
        except SynthesisCancelled as exc:
            raise HTTPException(status_code=499, detail="the caller hung up") from exc
        except TimeoutError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except VoiceManagementError as exc:  # e.g. UnknownVoiceError -> 404
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        except Exception as exc:  # noqa: BLE001
            logger.exception("synthesis failed")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        result = outcome.result
        audio, start_samples = trim_silence(result.audio, result.sample_rate)
        duration_s = len(audio) / result.sample_rate if result.sample_rate else 0.0
        if duration_s <= 0:
            # All of it was below the silence threshold (or the model gave
            # nothing back): an empty clip would drop this text from the
            # book. A 5xx makes the api retry it.
            logger.warning("synthesis for engine_id=%s produced no audible audio", backend.engine_id)
            raise HTTPException(status_code=500, detail="the engine produced no audible audio for this text")
        words = result.words
        if words:
            # Timestamps are relative to the untrimmed audio: shift them by
            # the leading silence we cut, then clamp into [0, duration_s]
            # (they may also extend into the trailing silence).
            offset_s = start_samples / result.sample_rate if result.sample_rate else 0.0

            def _fit(t: float) -> float:
                return min(max(t - offset_s, 0.0), duration_s)

            # `max`: an aligner glitch can put a word's end before its start.
            words = [
                w.model_copy(update={"s": _fit(w.s), "e": max(_fit(w.e), _fit(w.s))}) for w in words
            ]
        if outcome.degraded:
            logger.warning(
                "synthesis for engine_id=%s marked degraded after %d retries "
                "(duration_s=%.2f, coverage=%s)",
                backend.engine_id, outcome.retries, outcome.duration_s, outcome.coverage,
            )
        return SynthesizeResponse(
            sample_rate=result.sample_rate,
            duration_s=duration_s,
            audio_wav_b64=pcm16_to_wav_b64(audio, result.sample_rate),
            words=words,
            timing_source=info.timing_source,
            meta=SynthesizeMeta(
                seed=result.seed,
                gen_time_s=outcome.gen_time_s,
                retries=outcome.retries,
                degraded=outcome.degraded,
            ),
        )

    return app
