"""`GET /api/engines`, `GET /api/health`, `GET /api/gpu`,
`POST /api/engines/{id}/load|unload`,
`GET /api/engines/{id}/voices/{voice_id}/preview.opus`.

Status/voices come from `app.state.engines` (`EngineManager`), which polls
each engine's `/health` + `/info` + `/voices` every 10s and caches the
merged result (see `app/services/engines.py`) — this router just serves
that cache (filling on demand if empty) rather than hitting the engines
itself, and drives arbitration (`acquire`/`unload`) through the same
manager the scheduler uses, so there's exactly one place that talks GPU
arbitration.
"""

from __future__ import annotations

import base64

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from app.config import get_previews_dir
from app.services import audio_store
from app.services.background import track_acquire
from app.services.engines import EngineManager

router = APIRouter()

# Language-specific preview texts for voice samples. Each voice's language
# (from the engine's /voices response) determines which text is used.
_PREVIEW_TEXTS = {
    "en-US": "Hello! This is a short preview of this voice.",
    "en-GB": "Hello! This is a short preview of this voice.",
    "en": "Hello! This is a short preview of this voice.",
    "es": "¡Hola! Esta es una breve muestra de esta voz.",
    "fr": "Bonjour ! Voici un court aperçu de cette voix.",
    "hi": "नमस्ते! यह इस आवाज़ का एक छोटा सा नमूना है।",
    "it": "Ciao! Questa è una breve anteprima di questa voce.",
    "pt-BR": "Olá! Esta é uma breve amostra desta voz.",
    "pt": "Olá! Esta é uma breve amostra desta voz.",
    "ja": "こんにちは。これはこの声の短いサンプルです。",
    "zh": "你好！这是这个声音的简短试听。",
}


def _get_preview_text(voice_language: str) -> str:
    """Returns the preview text for a given voice language. Falls back to
    the primary language subtag (e.g., 'en-US' -> 'en') if the full code
    isn't found, then to English if that's not found either."""
    # Try the exact language code first
    if voice_language in _PREVIEW_TEXTS:
        return _PREVIEW_TEXTS[voice_language]

    # Try the primary language subtag (before the dash)
    if "-" in voice_language:
        primary = voice_language.split("-")[0]
        if primary in _PREVIEW_TEXTS:
            return _PREVIEW_TEXTS[primary]

    # Fall back to English
    return _PREVIEW_TEXTS.get("en-US", "Hello! This is a short preview of this voice.")

@router.get("/api/engines")
async def get_engines(request: Request) -> list[dict]:
    mgr: EngineManager = request.app.state.engines
    return await mgr.catalog()


@router.get("/api/health")
async def get_health(request: Request) -> dict:
    mgr: EngineManager = request.app.state.engines
    entries = await mgr.catalog()
    return {"status": "ok", "engines": {e["id"]: e["availability"] for e in entries}}


@router.get("/api/gpu")
async def get_gpu(request: Request) -> dict:
    """Live VRAM-governor numbers (see `EngineManager.vram_status`/the
    module docstring in `app/services/engines.py`): whole-card used/total
    VRAM (host sysfs), the computed budget/reserve, per-loaded-engine
    usage, an "other apps" remainder, and whether synthesis is currently
    paused for VRAM pressure. `available: false` (every numeric field
    `null`) when the host sysfs VRAM files aren't readable — the governor
    is then fully disabled rather than guessing."""
    mgr: EngineManager = request.app.state.engines
    return mgr.vram_status()


@router.post("/api/engines/{engine_id}/load", status_code=202)
async def load_engine(engine_id: str, request: Request) -> dict:
    mgr: EngineManager = request.app.state.engines
    if engine_id not in mgr.configs:
        raise HTTPException(404, f"unknown engine {engine_id!r}")
    # `acquire` can take a while (cold start / first-run download) — same
    # pattern as `PATCH settings`: accept immediately, report progress via
    # `engine.status` SSE.
    track_acquire(request, engine_id)
    return {"accepted": True}


@router.post("/api/engines/{engine_id}/unload")
async def unload_engine(engine_id: str, request: Request) -> dict:
    mgr: EngineManager = request.app.state.engines
    if engine_id not in mgr.configs:
        raise HTTPException(404, f"unknown engine {engine_id!r}")
    await mgr.unload(engine_id)
    return {"unloaded": True}


@router.get("/api/engines/{engine_id}/voices/{voice_id}/preview.opus")
async def voice_preview(engine_id: str, voice_id: str, request: Request) -> FileResponse:
    mgr: EngineManager = request.app.state.engines
    if engine_id not in mgr.configs:
        raise HTTPException(404, f"unknown engine {engine_id!r}")

    # Get the voice's language to determine which preview text to use
    voices = await mgr.voices(engine_id)
    voice = next((v for v in voices if v["id"] == voice_id), None)
    if voice is None:
        raise HTTPException(404, f"unknown voice {voice_id!r} for engine {engine_id!r}")

    voice_language = voice.get("language", "en-US")
    preview_text = _get_preview_text(voice_language)

    # Include language in the cache filename to invalidate old English previews
    # for non-English voices (e.g., "voice_id.es.opus" instead of "voice_id.opus")
    preview_filename = f"{voice_id}.{voice_language}.opus"
    preview_path = get_previews_dir() / engine_id / preview_filename

    if not preview_path.exists():
        await mgr.acquire(engine_id)
        synth = await mgr.synthesize(engine_id, preview_text, voice_id, 1.0)
        wav_bytes = base64.b64decode(synth.audio_wav_b64)
        opus_bytes = await audio_store.encode_wav_to_opus(wav_bytes)
        preview_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = preview_path.with_suffix(".opus.tmp")
        tmp.write_bytes(opus_bytes)
        tmp.replace(preview_path)

    return FileResponse(
        preview_path,
        media_type="audio/ogg",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )
