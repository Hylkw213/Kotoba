"""Reference-clip voice store for cloning engines (Chatterbox, TADA) — M5.

Plan: `POST /voices` (multipart WAV/MP3 + name) stores the clip under
`/models/voices/<engine>/<voice_id>.wav` and returns a `Voice` entry with
`user_uploaded=True`; `voices()` should then include it alongside any
shipped CC0 clips. Preset-voice engines (Kokoro, Qwen3-TTS) don't use this
module — their `voices()` returns a static list from `voices.json`/code.

Not implemented in M0.
"""

from __future__ import annotations

from pathlib import Path

from common.schemas import Voice


def voices_dir(engine_id: str, models_root: str = "/models") -> Path:
    return Path(models_root) / "voices" / engine_id


def store_voice_clip(engine_id: str, voice_id: str, data: bytes, models_root: str = "/models") -> Path:
    raise NotImplementedError("reference-clip voice upload lands in M5 (see plan)")


def list_stored_voices(engine_id: str, models_root: str = "/models") -> list[Voice]:
    raise NotImplementedError("reference-clip voice upload lands in M5 (see plan)")
