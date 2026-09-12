"""`GET /api/engines`, `GET /api/health`, `POST /api/engines/{id}/load|unload`,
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

_PREVIEW_TEXT = "Hello! This is a short preview of this voice."


@router.get("/api/engines")
async def get_engines(request: Request) -> list[dict]:
    mgr: EngineManager = request.app.state.engines
    return await mgr.catalog()


@router.get("/api/health")
async def get_health(request: Request) -> dict:
    mgr: EngineManager = request.app.state.engines
    entries = await mgr.catalog()
    return {"status": "ok", "engines": {e["id"]: e["availability"] for e in entries}}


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

    preview_path = get_previews_dir() / engine_id / f"{voice_id}.opus"
    if not preview_path.exists():
        voices = await mgr.voices(engine_id)
        if voices and not any(v["id"] == voice_id for v in voices):
            raise HTTPException(404, f"unknown voice {voice_id!r} for engine {engine_id!r}")
        await mgr.acquire(engine_id)
        synth = await mgr.synthesize(engine_id, _PREVIEW_TEXT, voice_id, 1.0)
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
