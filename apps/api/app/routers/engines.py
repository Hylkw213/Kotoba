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
import os
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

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
    "nl": "Hallo! Dit is een korte proefopname van deze stem.",
    "de": "Hallo! Dies ist eine kurze Hörprobe dieser Stimme.",
    "sv": "Hej! Det här är ett kort smakprov på den här rösten.",
    "da": "Hej! Dette er en kort prøve på denne stemme.",
    "no": "Hei! Dette er en kort smakebit av denne stemmen.",
    "fi": "Hei! Tämä on lyhyt näyte tästä äänestä.",
    "pl": "Cześć! To jest krótka próbka tego głosu.",
    "cs": "Ahoj! Toto je krátká ukázka tohoto hlasu.",
    "ro": "Bună! Aceasta este o scurtă mostră a acestei voci.",
    "tr": "Merhaba! Bu, bu sesin kısa bir örneğidir.",
    "ru": "Привет! Это короткий образец этого голоса.",
    "uk": "Привіт! Це короткий зразок цього голосу.",
    "ko": "안녕하세요! 이것은 이 목소리의 짧은 미리 듣기입니다.",
    "sw": "Habari! Huu ni mfano mfupi wa sauti hii.",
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


@router.get("/api/logs/location")
async def get_logs_location() -> dict:
    """Where the desktop app writes `api.log` / `engine.log` / `renderer.log`
    (`KOTOBA_LOG_DIR`, set by apps/desktop), and the app version, for the
    Queue page's failure report. `dir` is null outside the desktop app."""
    return {
        "dir": os.environ.get("KOTOBA_LOG_DIR") or None,
        "files": ["api.log", "engine.log", "renderer.log"],
        "version": os.environ.get("KOTOBA_APP_VERSION") or None,
    }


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


@router.get("/api/engines/pool")
async def get_pool(request: Request) -> dict:
    """The engine pool's automatic size (`services/engine_scaler.py`):
    `desired` (what the desktop should run), `running` (the api's pool),
    `limit` (the effective cap, the `parallel_prepare` setting or 24),
    `per_engine_mb`, `vram_free_mb`, `reserve_mb`, `auto_available`,
    `reason` and the current `sockets`."""
    return request.app.state.scaler.snapshot()


class PoolSockets(BaseModel):
    sockets: list[str] = Field(min_length=1, max_length=24)


@router.put("/api/engines/{engine_id}/pool")
async def put_pool(engine_id: str, body: PoolSockets, request: Request) -> dict:
    """The desktop reports the engine processes it runs (all healthy), as an
    ordered list of unix sockets, first = replica 0. New sockets become pool
    members; missing ones are removed (their claimed book returns to the
    queue, in-flight chunks are cancelled without costing an attempt)."""
    mgr: EngineManager = request.app.state.engines
    if engine_id not in mgr.configs:
        raise HTTPException(404, f"unknown engine {engine_id!r}")
    if any(not p.startswith("/") for p in body.sockets):
        raise HTTPException(400, "sockets must be absolute paths")
    try:
        added, removed = await mgr.set_pool_sockets(engine_id, body.sockets)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    await request.app.state.scheduler.sync_pool(engine_id, [i.instance_id for i in removed])
    scaler = request.app.state.scaler
    await scaler.publish()
    return scaler.snapshot()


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


# -- voice management (downloadable voices + blends) -------------------------
# Proxies to the engine (replica 0), passes engine errors through, then the
# manager force-refreshes the engine's cached status (+ SSE). See
# `EngineManager.manage_voices`.


class _BlendComponentIn(BaseModel):
    voice: str
    weight: float


class _CreateBlendIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    components: list[_BlendComponentIn]


def _engine_mgr(request: Request, engine_id: str) -> EngineManager:
    mgr: EngineManager = request.app.state.engines
    if engine_id not in mgr.configs:
        raise HTTPException(404, f"unknown engine {engine_id!r}")
    return mgr


def _voice_path(voice_id: str, suffix: str = "") -> str:
    """`/voices/<voice_id><suffix>` on the engine, with the id quoted so
    that `?`, `#`, `/` or `..` in it can't reach another engine route, and
    a control character (which httpx refuses as an invalid URL, a 500)
    is a 404 instead: no engine has such a voice."""
    if voice_id in ("", ".", "..") or any(ord(c) < 0x20 or ord(c) == 0x7F for c in voice_id):
        raise HTTPException(404, f"unknown voice {voice_id!r}")
    return f"/voices/{quote(voice_id, safe='')}{suffix}"


async def _call_engine(
    mgr: EngineManager, engine_id: str, method: str, path: str, json: dict | None = None
) -> httpx.Response:
    try:
        r = await mgr.manage_voices(engine_id, method, path, json)
    except httpx.InvalidURL as exc:  # not an `httpx.HTTPError`
        raise HTTPException(400, f"invalid engine path: {exc}") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"engine {engine_id!r} unreachable: {exc}") from exc
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except Exception:
            detail = r.text or f"engine error {r.status_code}"
        raise HTTPException(r.status_code, detail)
    return r


@router.post("/api/engines/{engine_id}/voices/blends", status_code=201)
async def create_blend(engine_id: str, body: _CreateBlendIn, request: Request) -> dict:
    mgr = _engine_mgr(request, engine_id)
    r = await _call_engine(mgr, engine_id, "POST", "/voices/blends", body.model_dump())
    return r.json()


@router.post("/api/engines/{engine_id}/voices/{voice_id}/install")
async def install_voice(engine_id: str, voice_id: str, request: Request) -> dict:
    mgr = _engine_mgr(request, engine_id)
    r = await _call_engine(mgr, engine_id, "POST", _voice_path(voice_id, "/install"))
    return r.json()


@router.delete("/api/engines/{engine_id}/voices/{voice_id}", status_code=204)
async def delete_voice(engine_id: str, voice_id: str, request: Request) -> Response:
    mgr = _engine_mgr(request, engine_id)
    db = request.app.state.db
    cur = await db.execute(
        "SELECT default_engine_id, default_voice_id FROM settings WHERE id = 1"
    )
    row = await cur.fetchone()
    if row is not None and row["default_engine_id"] == engine_id and row["default_voice_id"] == voice_id:
        raise HTTPException(409, "this voice is the default voice in settings; pick another default first")
    voice = next((v for v in await mgr.voices(engine_id) if v["id"] == voice_id), None)
    if voice is not None and voice.get("blend"):
        cur = await db.execute(
            "SELECT COUNT(*) FROM documents WHERE engine_id = ? AND voice_id = ? AND deleted_at IS NULL",
            (engine_id, voice_id),
        )
        n = (await cur.fetchone())[0]
        if n:
            raise HTTPException(
                409, f"this blend is used by {n} book{'s' if n != 1 else ''}; change their voice first"
            )
    await _call_engine(mgr, engine_id, "DELETE", _voice_path(voice_id))
    return Response(status_code=204)
