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
# How fast a voice speaks, slowest first. Its own pace has no name here.
Pace = Literal["very-slow", "slow", "calm", "brisk", "fast"]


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
    # The engine process's private RAM (common/ram.py): what one more engine
    # costs in RAM, for the automatic pool (#247). None: unknown (not Linux,
    # or an older engine).
    ram_private_mb: float | None = None
    # It speaks (or, not loaded yet, will first speak) on the CPU, and `POST
    # /gpu` moves it to the graphics card. False: it is where it stays.
    cpu_first: bool = False
    # Whether loading it needs no download. None: unknown (an engine that
    # doesn't say).
    downloaded: bool | None = None
    # On its way from the CPU to the graphics card (`POST /gpu`). None: unknown.
    moving: bool | None = None
    # Another one after every start: tells an engine that unloaded from one that
    # died and is back.
    process: str | None = None
    # Whether PyTorch can use the graphics card here. None: unknown, until the
    # engine has imported PyTorch (which /health never does for this), or an
    # older engine.
    gpu_usable: bool | None = None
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
    sample_rate: int
    # BCP-47-ish codes this engine's voices collectively speak, e.g.
    # ["en-US", "en-GB"]. Defaulted (not required) so an already-built
    # engine image that predates this field (unrebuilt —
    # see CLAUDE.md's contract note) still validates against this schema
    # without a rebuild.
    languages: list[str] = Field(default_factory=lambda: ["en-US"])
    # Voice management (downloadable voices + blends). Defaulted so an old
    # engine image that predates them still validates.
    supports_voice_management: bool = False
    supports_blends: bool = False
    # Languages a voice can be made in from a description (`/voices/designs`);
    # empty = the engine can't.
    voice_design_languages: list[str] = Field(default_factory=list)
    # The same for a voice cloned from a recording (`/voices/clones`), and for
    # reading one of the engine's voices slower or faster (`/voices/paces`).
    voice_clone_languages: list[str] = Field(default_factory=list)
    voice_pace_languages: list[str] = Field(default_factory=list)


class BlendComponent(BaseModel):
    voice: str  # a preset voice id, e.g. "af_bella"
    weight: float  # > 0; the engine normalizes so weights sum to 1


class Voice(BaseModel):
    id: str
    name: str
    gender: str | None = None
    description: str | None = None
    preview_url: str | None = None
    user_uploaded: bool = False
    # BCP-47-ish language code (e.g. "en-US", "en-GB", "es") and a short
    # human label for it (e.g. "American English") — lets the picker group
    # voices by language instead of listing them all flat. Defaulted to
    # English so an old engine image's `/voices` response (missing these
    # fields entirely) still validates — see `languages` above.
    language: str = "en-US"
    language_label: str = "English"
    # Voice management fields (all defaulted for old engines).
    installed: bool = True  # voice pack present locally (blends: always True)
    size_bytes: int | None = None  # download size of the pack, if known
    blend: list[BlendComponent] | None = None  # non-null => user blend
    removable: bool = False  # False for the protected default voice
    # How the user made this voice; null => it comes with the engine.
    made: Literal["blend", "design", "clone", "pace"] | None = None


class CreateBlendRequest(BaseModel):
    name: str  # 1..60 chars, user-facing
    components: list[BlendComponent]  # 2..4 entries, distinct preset voice ids
    # Only to listen to: synthesizes like any voice, but isn't listed or kept.
    try_out: bool = False


class DesignTakeRequest(BaseModel):
    description: str  # what the voice sounds like, 3..300 chars
    language: str  # one of `voice_design_languages`


class DesignTake(BaseModel):
    take_id: str  # for `SaveDesignRequest`; the engine keeps the last few
    audio_wav_b64: str
    sample_rate: int
    duration_s: float


class SaveDesignRequest(BaseModel):
    take_id: str
    name: str  # 1..60 chars, user-facing


class CloneVoiceRequest(BaseModel):
    name: str  # 1..60 chars, user-facing
    language: str  # one of `voice_clone_languages`
    audio_wav_b64: str  # mono 16-bit, at least 3 s of one person speaking
    # Only to listen to: synthesizes like any voice, but isn't listed or kept.
    try_out: bool = False


class PaceVoiceRequest(BaseModel):
    name: str  # 1..60 chars, user-facing
    voice: str  # a voice of this engine, in one of `voice_pace_languages`
    pace: Pace
    # Only to listen to: synthesizes like any voice, but isn't listed or kept.
    try_out: bool = False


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
