"""Engine HTTP contract — wire schemas shared by every `engines/*` image.

This module is the single source of truth for the contract described in the
plan ("Architecture -> Engine HTTP contract"). `apps/api/app/engine_schemas.py`
keeps a verbatim copy so the API can type-check engine responses without
importing the `engines` package (which pulls in torch). Whenever this file
changes, mirror the change there and run `just contract` to check both
against a running engine.

Pydantic v2.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

EngineStatus = Literal["idle", "loading", "ready", "error"]
ProgressStage = Literal["downloading", "loading", "warming"]
TimingSource = Literal["native", "aligned", "none"]
VoiceKind = Literal["preset", "reference"]


class Progress(BaseModel):
    stage: ProgressStage
    pct: float = Field(ge=0, le=100)


class HealthResponse(BaseModel):
    engine_id: str
    status: EngineStatus
    loaded: bool
    warm: bool
    device: str
    vram_used_mb: float | None = None
    progress: Progress | None = None
    error: str | None = None


class InfoResponse(BaseModel):
    engine_id: str
    display_name: str
    version: str
    license: str
    max_chars: int
    supports_speed: bool
    timing_source: TimingSource
    coresident: bool
    voice_kind: VoiceKind
    sample_rate: int


class Voice(BaseModel):
    id: str
    name: str
    gender: str | None = None
    description: str | None = None
    preview_url: str | None = None
    user_uploaded: bool = False


class WordTiming(BaseModel):
    w: str
    s: float
    e: float
    char_start: int
    char_end: int


class SynthesizeRequest(BaseModel):
    text: str
    voice: str
    speed: float = 1.0
    seed: int | None = None
    params: dict | None = None


class SynthesizeMeta(BaseModel):
    seed: int | None = None
    gen_time_s: float
    retries: int = 0
    degraded: bool = False


class SynthesizeResponse(BaseModel):
    sample_rate: int
    duration_s: float
    audio_wav_b64: str
    words: list[WordTiming] | None = None
    timing_source: TimingSource
    meta: SynthesizeMeta


class LoadAccepted(BaseModel):
    accepted: bool = True


class ErrorResponse(BaseModel):
    detail: str
