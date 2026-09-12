"""Abstract engine backend that `common/server.py` drives.

Each concrete engine (`engines/kokoro/engine.py`, `engines/chatterbox/engine.py`,
...) implements this interface. `server.py` never talks to torch/model
libraries directly — it only calls these methods, so the FastAPI/contract
layer is identical across engines.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable

import numpy as np

from common.schemas import InfoResponse, Voice, WordTiming

ProgressCallback = Callable[[str, float], None]
"""Called by `load()` as `cb(stage, pct)` with stage in
{"downloading", "loading", "warming"} and pct in [0, 100]."""


@dataclass
class SynthResult:
    audio: np.ndarray  # int16, mono, shape (n_samples,)
    sample_rate: int
    words: list[WordTiming] | None
    seed: int | None = None
    retries: int = 0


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
        """Synthesize `text` in `voice`. Assumes the model is already loaded."""

    def prefetch(self) -> None:
        """Download model weights into HF_HOME without loading onto the GPU.

        Used by `python -m common.prefetch` / `just models`. Default
        implementation just calls `load()` with a no-op callback and then
        `unload()`; engines that can do a lighter-weight download-only path
        should override this.
        """
        self.load(lambda stage, pct: None)
        self.unload()
