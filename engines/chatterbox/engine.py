"""Chatterbox Turbo / Multilingual v3 backend — placeholder for M5.

Not implemented in M0. See `engines/chatterbox/Dockerfile` and the plan's
M5 milestone for scope: zero-shot cloning from a 5-10s reference clip
(shipped CC0 clips + user uploads), forced alignment via `common.align`
(no native timestamps), and `common.guard` for hallucination retries.
"""

from __future__ import annotations

from common.backend import EngineBackend, ProgressCallback, SynthResult
from common.schemas import InfoResponse, Voice


class Backend(EngineBackend):
    engine_id = "chatterbox"

    def info(self) -> InfoResponse:
        return InfoResponse(
            engine_id=self.engine_id,
            display_name="Chatterbox",
            version="0.0.0-unimplemented",
            license="MIT",
            max_chars=300,
            supports_speed=False,
            timing_source="aligned",
            coresident=False,
            voice_kind="reference",
            sample_rate=24000,
        )

    def voices(self) -> list[Voice]:
        return []

    def load(self, progress_cb: ProgressCallback) -> None:
        raise NotImplementedError("Chatterbox engine lands in M5 (see plan)")

    def unload(self) -> None:
        pass

    def synth(self, text: str, voice: str, speed: float = 1.0, seed: int | None = None) -> SynthResult:
        raise NotImplementedError("Chatterbox engine lands in M5 (see plan)")
