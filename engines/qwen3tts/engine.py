"""Qwen3-TTS-12Hz-1.7B-CustomVoice backend — placeholder for M6.

Not implemented in M0. See `engines/qwen3tts/Dockerfile` and the plan's M6
milestone: preset voices (Ryan, Aiden), `attn_implementation="sdpa"`,
forced alignment via `common.align` (no native timestamps).
"""

from __future__ import annotations

from common.backend import EngineBackend, ProgressCallback, SynthResult
from common.schemas import InfoResponse, Voice


class Backend(EngineBackend):
    engine_id = "qwen3tts"

    def info(self) -> InfoResponse:
        return InfoResponse(
            engine_id=self.engine_id,
            display_name="Qwen3-TTS",
            version="0.0.0-unimplemented",
            license="Apache-2.0",
            max_chars=300,
            supports_speed=False,
            timing_source="aligned",
            coresident=False,
            voice_kind="preset",
            sample_rate=24000,
        )

    def voices(self) -> list[Voice]:
        return [
            Voice(id="Ryan", name="Ryan"),
            Voice(id="Aiden", name="Aiden"),
        ]

    def load(self, progress_cb: ProgressCallback) -> None:
        raise NotImplementedError("Qwen3-TTS engine lands in M6 (see plan)")

    def unload(self) -> None:
        pass

    def synth(self, text: str, voice: str, speed: float = 1.0, seed: int | None = None) -> SynthResult:
        raise NotImplementedError("Qwen3-TTS engine lands in M6 (see plan)")
