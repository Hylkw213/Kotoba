"""Hume TADA-1B backend — placeholder for the M6 `experimental` profile.

Not implemented in M0. Per the plan, TADA is unverified on AMD ROCm and
gets only a smoke test once implemented; see `engines/tada/Dockerfile`.
"""

from __future__ import annotations

from common.backend import EngineBackend, ProgressCallback, SynthResult
from common.schemas import InfoResponse, Voice


class Backend(EngineBackend):
    engine_id = "tada"

    def info(self) -> InfoResponse:
        return InfoResponse(
            engine_id=self.engine_id,
            display_name="Hume TADA (experimental)",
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
        raise NotImplementedError("TADA engine lands in M6 (see plan); experimental profile")

    def unload(self) -> None:
        pass

    def synth(self, text: str, voice: str, speed: float = 1.0, seed: int | None = None) -> SynthResult:
        raise NotImplementedError("TADA engine lands in M6 (see plan); experimental profile")
