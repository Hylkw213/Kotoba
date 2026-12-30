"""`GET /api/engines`, `GET /api/health`, `GET /api/gpu`,
`POST /api/engines/{id}/load`,
`GET /api/engines/{id}/voices/{voice_id}/preview.opus`.

Status/voices come from `app.state.engines` (`EngineManager`), which polls
each engine's `/health` + `/info` + `/voices` every 10s and caches the
merged result (see `app/services/engines.py`) — this router just serves
that cache (filling on demand if empty) rather than hitting the engines
itself, and drives arbitration (`acquire`) through the same
manager the scheduler uses, so there's exactly one place that talks GPU
arbitration.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TypeVar
from urllib.parse import quote

import httpx
from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field

from app.json_body import StrictJSONRoute
from app.text_input import MESSAGE as CONTROL_MESSAGE
from app.text_input import PlainText, has_control
from app.config import get_previews_dir
from app.db import SCHEMA_VERSION
from app.engine_schemas import Pace, SynthesizeResponse
from app.services import audio_store, mixed_voices, voice_levels, voice_making
from app.services.background import track_acquire, track_background
from app.services.engines import (
    EngineBadResponseError,
    EngineManager,
    EngineTooBigError,
    EngineUnreachableError,
    EngineVramWaitError,
)
from app.services.host_load import available_memory

_log = logging.getLogger(__name__)

router = APIRouter(route_class=StrictJSONRoute)

# Free memory (RAM) a voice needs to be loaded before anyone asked for it: it
# holds about 600 MB.
WARM_FREE_RAM_BYTES = 3 * 1024**3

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
    # `library`: the open library's format and the newest this version knows
    # (the desktop's version picker, #320). Read once at startup.
    schema = getattr(request.app.state, "library_schema", None)
    return {
        "status": "ok",
        "engines": {e["id"]: e["availability"] for e in entries},
        "library": {"schema": schema, "known": SCHEMA_VERSION},
    }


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
    usage, an "other apps" remainder, and whether anything waits for room on
    the card: the queue, the book that is listened to, or parts in another voice.
    `available: false` (every numeric field `null`) when the host sysfs VRAM files aren't readable — the governor
    is then fully disabled rather than guessing."""
    mgr: EngineManager = request.app.state.engines
    scheduler = request.app.state.scheduler
    waits = await scheduler.held() or await scheduler.playing_waits() or voice_making.waits_for_room(mgr)
    return {**mgr.vram_status(waits=waits), "pressure": waits}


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
async def load_engine(engine_id: str, request: Request, if_room: bool = False, cpu_only: bool = False) -> dict:
    """Ahead of time: `if_room` loads it only if that unloads nothing,
    `cpu_only` only if that doesn't touch the graphics card (ADR 56)."""
    mgr: EngineManager = request.app.state.engines
    if engine_id not in mgr.configs:
        raise HTTPException(404, f"unknown engine {engine_id!r}")
    if if_room and not mgr.has_room_for(engine_id):
        return {"accepted": False}
    if cpu_only:
        free = available_memory()
        if free is not None and free < WARM_FREE_RAM_BYTES:
            return {"accepted": False}
        track_background(request, mgr.warm_on_cpu(engine_id))
        return {"accepted": True}
    # `acquire` can take a while (cold start / first-run download) — same
    # pattern as `PATCH settings`: accept immediately, report progress via
    # `engine.status` SSE.
    track_acquire(request, engine_id)
    return {"accepted": True}


@router.get("/api/engines/{engine_id}/voices/{voice_id}/preview.opus")
async def voice_preview(engine_id: str, voice_id: str, request: Request) -> Response:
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
        synth = await _on_engine(mgr, engine_id, lambda: mgr.synthesize(engine_id, preview_text, voice_id, 1.0))
        wav_bytes = base64.b64decode(synth.audio_wav_b64)
        opus_bytes = await audio_store.encode_wav_to_opus(wav_bytes)
        preview_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = preview_path.with_suffix(".opus.tmp")
        tmp.write_bytes(opus_bytes)
        tmp.replace(preview_path)

    # As loud as the voice is in a book (services/voice_levels.py).
    audio = await asyncio.to_thread(
        lambda: voice_levels.level_clip(preview_path.read_bytes(), engine_id, voice_id)
    )
    return Response(audio, media_type="audio/ogg", headers={"Cache-Control": "no-cache"})


# -- voice management (downloadable voices, blends, the user's own voices) -------------------------
# Proxies to the engine (replica 0), passes engine errors through, then the
# manager force-refreshes the engine's cached status (+ SSE). See
# `EngineManager.manage_voices`.


class _BlendComponentIn(BaseModel):
    voice: str
    # NaN or Infinity can't be sent on to the engine as JSON: a 422 here
    # instead of a 500 from httpx (#202, #217).
    weight: float = Field(allow_inf_nan=False)


class _CreateBlendIn(BaseModel):
    name: PlainText = Field(min_length=1, max_length=60)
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
    mgr: EngineManager,
    engine_id: str,
    method: str,
    path: str,
    json: dict | None = None,
    timeout_s: float = 120.0,
) -> httpx.Response:
    try:
        r = await mgr.manage_voices(engine_id, method, path, json, timeout_s)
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


_T = TypeVar("_T")


async def _on_engine(mgr: EngineManager, engine_id: str, work: Callable[[], Awaitable[_T]]) -> _T:
    """Loads the engine and has it do `work`, with an answer people can act on
    when that fails. A book being read with another voice model can take the
    graphics card back in between: then once more."""
    name = mgr.configs[engine_id].display_name
    last: Exception | None = None
    for attempt in range(2):
        try:
            await mgr.acquire(engine_id)
            return await work()
        except EngineTooBigError as exc:
            raise HTTPException(503, f"{exc}.") from exc
        except EngineVramWaitError as exc:
            raise HTTPException(
                503,
                f"There isn't enough free video memory for {name} right now. Close other apps that use the graphics "
                "card, or lower Video memory to keep free in Settings > Performance.",
            ) from exc
        except httpx.HTTPStatusError as exc:  # the engine refused the text or the voice
            _log.warning("%s refused a sample: %s", engine_id, exc.response.text[:500])
            raise HTTPException(502, f"{name} couldn't make this sample.") from exc
        except (EngineUnreachableError, EngineBadResponseError, httpx.HTTPError, HTTPException) as exc:
            if isinstance(exc, HTTPException) and exc.status_code not in (502, 503):
                raise
            _log.warning("%s didn't make a sample (attempt %d): %s", engine_id, attempt + 1, exc)
            last = exc
    raise HTTPException(503, f"{name} didn't respond. Try again in a moment.") from last


@router.post("/api/engines/{engine_id}/voices/blends", status_code=201)
async def create_blend(engine_id: str, body: _CreateBlendIn, request: Request) -> dict:
    mgr = _engine_mgr(request, engine_id)
    r = await _call_engine(mgr, engine_id, "POST", "/voices/blends", body.model_dump())
    return r.json()


class _DesignTakeIn(BaseModel):
    description: PlainText = Field(min_length=3, max_length=300)
    language: str = Field(min_length=2, max_length=20)


class _SaveDesignIn(BaseModel):
    take_id: str = Field(min_length=1, max_length=64)
    name: PlainText = Field(min_length=1, max_length=60)


# A take is ~10 s of speech, possibly retried twice and waiting behind the
# chunks of a book being prepared, on a card that may be slower than real time.
DESIGN_TAKE_TIMEOUT_S = 600.0


@router.post("/api/engines/{engine_id}/voices/designs/takes")
async def make_design_take(engine_id: str, body: _DesignTakeIn, request: Request) -> dict:
    """One take of a new voice made from a description: `take_id` and the
    audio to listen to. Loads the engine if needed."""
    mgr = _engine_mgr(request, engine_id)
    r = await _on_engine(
        mgr,
        engine_id,
        lambda: _call_engine(
            mgr, engine_id, "POST", "/voices/designs/takes", body.model_dump(), DESIGN_TAKE_TIMEOUT_S
        ),
    )
    return r.json()


@router.post("/api/engines/{engine_id}/voices/designs", status_code=201)
async def save_design(engine_id: str, body: _SaveDesignIn, request: Request) -> dict:
    """Keeps a take as a voice books can be read with."""
    mgr = _engine_mgr(request, engine_id)
    r = await _call_engine(mgr, engine_id, "POST", "/voices/designs", body.model_dump())
    return r.json()


MAX_CLIP_BYTES = 200 * 1024 * 1024
MIN_CLIP_S = 3  # as engines/common/own_voices.py


async def _clip_b64(file: UploadFile) -> str:
    """The speech in an uploaded recording, as the engines want it."""
    with tempfile.NamedTemporaryFile(prefix="kotoba-clip-") as tmp:
        size = 0
        while block := await file.read(1024 * 1024):
            size += len(block)
            if size > MAX_CLIP_BYTES:
                raise HTTPException(413, "That file is too large. Cut out 10 to 20 seconds of speech.")
            tmp.write(block)
        tmp.flush()
        try:
            wav = await audio_store.voice_clip_wav(Path(tmp.name))
        except RuntimeError as exc:
            raise HTTPException(400, "No sound could be read from that file. Choose another recording.") from exc
    # Before the model is loaded for it (the engine checks this too).
    if len(wav) < MIN_CLIP_S * audio_store.VOICE_CLIP_RATE * 2:
        raise HTTPException(400, "That recording is too short. Choose one with at least 3 seconds of speech.")
    return base64.b64encode(wav).decode("ascii")


async def _try_out(request: Request, engine_id: str, path: str, body: dict) -> dict:
    """Has the engine make a voice it doesn't keep, and returns that voice's
    sample: how a blend, clone or pace sounds before it is saved."""
    mgr = _engine_mgr(request, engine_id)

    async def make() -> SynthesizeResponse:
        voice = (await _call_engine(mgr, engine_id, "POST", path, {"name": "", **body, "try_out": True})).json()
        text = _get_preview_text(voice.get("language", "en-US"))
        return await mgr.synthesize(engine_id, text, voice["id"], 1.0)

    return {"audio_wav_b64": (await _on_engine(mgr, engine_id, make)).audio_wav_b64}


class _TryBlendIn(BaseModel):
    components: list[_BlendComponentIn]


@router.post("/api/engines/{engine_id}/voices/blends/try")
async def try_blend(engine_id: str, body: _TryBlendIn, request: Request) -> dict:
    return await _try_out(request, engine_id, "/voices/blends", body.model_dump())


@router.post("/api/engines/{engine_id}/voices/clones/try")
async def try_clone(
    engine_id: str,
    request: Request,
    file: UploadFile = File(...),
    language: str = Form(min_length=2, max_length=20),
) -> dict:
    _engine_mgr(request, engine_id)
    body = {"language": language, "audio_wav_b64": await _clip_b64(file)}
    return await _try_out(request, engine_id, "/voices/clones", body)


class _TryPaceIn(BaseModel):
    voice: str = Field(min_length=1, max_length=128)
    pace: Pace


@router.post("/api/engines/{engine_id}/voices/paces/try")
async def try_pace(engine_id: str, body: _TryPaceIn, request: Request) -> dict:
    return await _try_out(request, engine_id, "/voices/paces", body.model_dump())


@router.post("/api/engines/{engine_id}/voices/clones", status_code=201)
async def clone_voice(
    engine_id: str,
    request: Request,
    file: UploadFile = File(...),
    name: str = Form(min_length=1, max_length=60),
    language: str = Form(min_length=2, max_length=20),
) -> dict:
    """A voice that sounds like the one in a recording (any audio or video
    file; its first 20 seconds of sound are used)."""
    if has_control(name):
        raise HTTPException(422, f"name {CONTROL_MESSAGE}")
    mgr = _engine_mgr(request, engine_id)
    body = {"name": name, "language": language, "audio_wav_b64": await _clip_b64(file)}
    r = await _call_engine(mgr, engine_id, "POST", "/voices/clones", body)
    return r.json()


class _PaceVoiceIn(BaseModel):
    name: PlainText = Field(min_length=1, max_length=60)
    voice: str = Field(min_length=1, max_length=128)
    pace: Pace


@router.post("/api/engines/{engine_id}/voices/paces", status_code=201)
async def pace_voice(engine_id: str, body: _PaceVoiceIn, request: Request) -> dict:
    """One of the engine's voices, speaking slower or faster."""
    mgr = _engine_mgr(request, engine_id)
    r = await _call_engine(mgr, engine_id, "POST", "/voices/paces", body.model_dump())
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
        raise HTTPException(409, "This is the default voice in Settings. Choose another default first.")
    voice = next((v for v in await mgr.voices(engine_id) if v["id"] == voice_id), None)
    if voice is not None and (voice.get("blend") or voice.get("made")):
        cur = await db.execute(
            "SELECT COUNT(*) FROM documents WHERE engine_id = ? AND voice_id = ? AND deleted_at IS NULL",
            (engine_id, voice_id),
        )
        n = (await cur.fetchone())[0]
        if n:
            raise HTTPException(
                409,
                f"This voice is used by {n} books. Give them another voice first."
                if n > 1
                else "This voice is used by a book. Give it another voice first.",
            )
        # A stretch of a book in this voice (#161), made or still to make:
        # deleted, its parts fail with a 404 from the engine (#216).
        in_mix = await asyncio.to_thread(mixed_voices.books_using, (engine_id, voice_id))
        if in_mix:
            marks = ",".join("?" * len(in_mix))
            cur = await db.execute(
                f"SELECT COUNT(*) FROM documents WHERE id IN ({marks}) AND deleted_at IS NULL", tuple(in_mix)
            )
            n = (await cur.fetchone())[0]
            if n:
                raise HTTPException(
                    409,
                    f"This voice is used by parts of {n} books. Give those parts another voice first."
                    if n > 1
                    else "This voice is used by part of a book. Give those parts another voice first.",
                )
    await _call_engine(mgr, engine_id, "DELETE", _voice_path(voice_id))
    await asyncio.to_thread(voice_levels.forget, engine_id, voice_id)
    return Response(status_code=204)
