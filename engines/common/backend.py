"""Abstract engine backend that `common/server.py` drives.

Each concrete engine (`engines/kokoro/engine.py`) implements this interface. `server.py` never talks to torch/model
libraries directly — it only calls these methods, so the FastAPI/contract
layer is identical across engines.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable

import numpy as np

from common.schemas import BlendComponent, InfoResponse, Pace, ProgressStage, Voice, WordTiming

ProgressCallback = Callable[[ProgressStage, float], None]
"""Called by `load()` as `cb(stage, pct)` with stage in
{"downloading", "loading", "warming"} and pct in [0, 100]."""


class VoiceManagementError(Exception):
    """Raised by the voice-management methods; `server.py` maps it to an
    HTTP error with this `status_code` and `detail`
    (400 invalid, 404 unknown, 409 not removable, 501 unsupported,
    502 download failed)."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class UnknownVoiceError(VoiceManagementError):
    """A synthesis request named a voice the engine doesn't have. Backends
    raise this from `prepare`/`synth_prepared`; `server.py` returns 404
    instead of a generic 500."""

    def __init__(self, voice_id: str) -> None:
        super().__init__(404, f"unknown voice {voice_id!r}")


@dataclass
class PreparedSynth:
    """Everything a synthesis request needs that can be computed *without*
    the GPU — see `EngineBackend.prepare`."""

    text: str
    voice: str
    speed: float = 1.0


@dataclass
class SynthResult:
    audio: np.ndarray  # int16, mono, shape (n_samples,)
    sample_rate: int
    words: list[WordTiming] | None
    seed: int | None = None
    retries: int = 0
    # How many spoken words the backend expected to produce timings for
    # (what it actually received after its own normalization), or None when
    # it has no native word timings -- the guard's word-coverage check is
    # skipped for None.
    expected_words: int | None = None
    # Engines with `timing_source="aligned"`: the language the audio is in
    # (BCP-47-ish, e.g. "nl"), for the recognizer that times its words
    # (`common/align.py`). None lets the recognizer guess.
    language: str | None = None


class EngineBackend(ABC):
    """Contract every engine implementation must satisfy.

    `server.py` owns concurrency (a lock around `synth`, a background thread
    for `load`, an idle-unload timer) — implementations do not need to be
    thread-safe beyond what's documented per method.
    """

    engine_id: str
    device: str = "cpu"
    """Actual device in use (e.g. "cuda", "cpu"). Set by the concrete engine
    after probing hardware; reported verbatim in `/health`."""

    @abstractmethod
    def info(self) -> InfoResponse:
        """Static engine metadata. Callable before `load()`."""

    @abstractmethod
    def voices(self) -> list[Voice]:
        """List available voices. Callable before `load()`."""

    @abstractmethod
    def load(self, progress_cb: ProgressCallback) -> None:
        """Download (if needed) and load the model onto `ENGINE_DEVICE`.

        Must call `progress_cb` periodically. Should raise on failure; the
        server catches this and reports `status: error` via `/health`.
        Implementations should also perform (or leave the server to trigger)
        a warm-up synth so the first real request isn't the one that pays
        for MIOpen kernel search.
        """

    def downloaded(self) -> bool | None:
        """Whether `load()` finds all it needs on this computer. None: unknown.
        /health asks it every time, so it must be quick."""
        return None

    # -- optional: the CPU first, then the graphics card (ADR 56) -----------

    def cpu_first(self) -> bool:
        """Whether `load()` puts (or has put) the model on the CPU while
        `load_gpu` can still move it to the graphics card. A `load()` that
        ends up on the card after all calls `rocm.use_standard_attention()`
        itself, before it builds the model: the server doesn't when this is
        True, because that imports torch."""
        return False

    def cpu_start_failed(self) -> bool:
        """`load()` failed, or the first words after it did. Whether that was a
        start on the CPU. If so it lets go of what was loaded, and `cpu_first`
        must be False until after the next `load()`, which goes to the graphics
        card (`device` says so): only when the api asks, which makes room for it
        first. Without such a load, for want of room, `cpu_first` is True again
        after a while: what went wrong may have passed."""
        return False

    def load_failed(self) -> None:
        """`load()` failed, or the first words after it did, and it wasn't a
        start on the CPU (`cpu_start_failed`): lets go of whatever was loaded,
        or it keeps its memory while the api counts it as unloaded."""
        self.unload()

    def load_gpu(self) -> Callable[[], None]:
        """Loads the model on the graphics card next to the one on the CPU,
        which goes on speaking meanwhile. Returns what makes the switch:
        `server.py` calls that between two forward passes, so it must be quick.
        Raises when it can't; the CPU then stays in use, and `cpu_first` says
        whether another try may help: it must be False until the next `load`
        when it can't."""
        raise NotImplementedError

    @abstractmethod
    def unload(self) -> None:
        """Free the model and any device memory (e.g. `torch.cuda.empty_cache()`)."""

    @abstractmethod
    def synth(
        self,
        text: str,
        voice: str,
        speed: float = 1.0,
        seed: int | None = None,
    ) -> SynthResult:
        """Synthesize `text` in `voice`. Assumes the model is already loaded.

        Equivalent to `synth_prepared(prepare(...))`, and that is how
        `server.py` actually runs a request — this stays the single-call
        entry point for warm-up, tests and any caller that doesn't care
        about the split.
        """

    # -- optional two-phase synthesis -------------------------------------
    #
    # Most engines spend a meaningful share of each request on the CPU
    # (text -> phonemes/tokens) before the GPU does anything. `server.py`
    # runs `prepare` under a *separate* lock from `synth_prepared`, so one
    # request's CPU phase overlaps another's GPU phase instead of queueing
    # behind it — with the default implementations below an engine behaves
    # exactly as it always did (all the work under the GPU lock), so
    # overriding these is purely an optimization.

    def prepare(self, text: str, voice: str, speed: float = 1.0) -> PreparedSynth:
        """CPU-only precomputation for one request. MUST NOT touch the GPU
        or any model state `synth_prepared` mutates: several threads run
        this while another request holds the GPU. Serialized against other
        `prepare` calls by `server.py`, so it needn't be reentrant (an
        engine's G2P frontend usually isn't)."""
        return PreparedSynth(text=text, voice=voice, speed=speed)

    def synth_prepared(self, prepared: PreparedSynth, seed: int | None = None) -> SynthResult:
        """The GPU phase, given `prepare`'s output. Called under the
        server's synth lock, possibly more than once per `prepare` (the
        hallucination guard retries with a new seed), so it must not
        consume/destroy `prepared`."""
        return self.synth(prepared.text, prepared.voice, prepared.speed, seed)

    # -- optional voice management ----------------------------------------
    # Engines that set `supports_voice_management` in `info()` override these.
    # `try_out`: a voice only to listen to. It isn't listed, and the engine
    # forgets it after a few more.

    def install_voice(self, voice_id: str) -> Voice:
        raise VoiceManagementError(501, "voice management not supported by this engine")

    def delete_voice(self, voice_id: str) -> None:
        raise VoiceManagementError(501, "voice management not supported by this engine")

    def create_blend(self, name: str, components: list[BlendComponent], try_out: bool = False) -> Voice:
        raise VoiceManagementError(501, "voice blends not supported by this engine")

    # Engines that list `voice_design_languages` in `info()` override these.
    # `server.py` makes a take (`design_text` + `design_voice`, with the same
    # retries as any synthesis) and hands the result to `keep_take`.

    def design_text(self, description: str, language: str) -> str:
        """What a take in `language` says. Raises a 400 for a description or
        language that can't be used."""
        raise VoiceManagementError(501, "this engine can't make a voice from a description")

    def design_voice(self, description: str, language: str, seed: int) -> SynthResult:
        """Reads `design_text` in a new voice that fits `description`."""
        raise VoiceManagementError(501, "this engine can't make a voice from a description")

    def keep_take(self, description: str, language: str, audio: np.ndarray, sample_rate: int) -> str:
        """Stores a take for a while; returns its id."""
        raise VoiceManagementError(501, "this engine can't make a voice from a description")

    def save_design(self, take_id: str, name: str) -> Voice:
        raise VoiceManagementError(501, "this engine can't make a voice from a description")

    def clone_voice(
        self, name: str, language: str, audio: np.ndarray, sample_rate: int, try_out: bool = False
    ) -> Voice:
        """For engines that list `voice_clone_languages`."""
        raise VoiceManagementError(501, "this engine can't clone a voice")

    def pace_voice(self, name: str, voice_id: str, pace: Pace, try_out: bool = False) -> Voice:
        """For engines that list `voice_pace_languages`."""
        raise VoiceManagementError(501, "this engine can't change a voice's pace")

    def prefetch(self) -> None:
        """Download model weights into HF_HOME without loading onto the GPU.

        Used by `python -m common.prefetch` / `just models`. Default
        implementation just calls `load()` with a no-op callback and then
        `unload()`; engines that can do a lighter-weight download-only path
        should override this.
        """
        self.load(lambda stage, pct: None)
        self.unload()
