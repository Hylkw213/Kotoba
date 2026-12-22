"""Spotify-style "playing on another device": the phone companion reports
what it is playing and the desktop web UI shows it live.

In-memory only, a single state (one phone). `PUT /api/phone/now-playing`
stores it and broadcasts `now_playing` on the global SSE topic;
`DELETE` (or a PUT with `doc_id: null`) clears it and broadcasts `null`.
A *playing* state that hasn't been refreshed for `STALE_PLAYING_S` is
treated as gone by GET (the phone sends every ~10 s while playing).
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Literal
from urllib.parse import unquote

from fastapi import APIRouter, Header, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.services.events import GLOBAL_TOPIC, format_sse
from app.json_body import StrictJSONRoute
from app.text_input import PlainText, without_control

router = APIRouter(route_class=StrictJSONRoute, prefix="/api/phone", tags=["phone"])
desktop_router = APIRouter(route_class=StrictJSONRoute, prefix="/api/desktop", tags=["phone"])

# Private topic: commands for the phone and desktop state, delivered live to
# the open `GET /api/phone/remote` streams only (never queued).
REMOTE_TOPIC = "phone-remote"
# Must stay shorter than the desktop proxy's stream idle timeout (120 s).
PING_INTERVAL_S = 15.0

STALE_PLAYING_S = 60.0


class NowPlayingIn(BaseModel):
    doc_id: str | None = None
    export_id: str | None = None
    title: PlainText | None = None
    chapter_title: PlainText | None = None
    playing: bool = False
    position_ms: int = Field(default=0, ge=0)
    duration_ms: int | None = Field(default=None, ge=0)
    speed: float = Field(default=1.0, gt=0, le=10)
    sentence_id: str | None = None
    offset_s: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    # The phone's current name; wins over the proxy's X-Kotoba-Device-Name
    # (the name stored when it paired, possibly an older one).
    device_name: PlainText | None = None


class NowPlaying(NowPlayingIn):
    updated_at: str


def _get_live(request: Request) -> dict[str, Any] | None:
    st = getattr(request.app.state, "now_playing", None)
    if st is None:
        return None
    if st["data"]["playing"] and time.monotonic() - st["mono"] > STALE_PLAYING_S:
        request.app.state.now_playing = None
        return None
    return st["data"]


async def _publish(request: Request, data: dict[str, Any] | None) -> None:
    await request.app.state.bus.publish(GLOBAL_TOPIC, "now_playing", data)


@router.get("/now-playing", response_model=NowPlaying | None)
async def get_now_playing(request: Request) -> dict[str, Any] | None:
    return _get_live(request)


@router.put("/now-playing", response_model=NowPlaying | None)
async def put_now_playing(
    body: NowPlayingIn,
    request: Request,
    response: Response,
    x_kotoba_device_name: str | None = Header(default=None),
    x_kotoba_device_id: str | None = Header(default=None),
) -> dict[str, Any] | None:
    if body.doc_id is None:
        request.app.state.now_playing = None
        await _publish(request, None)
        return None
    name = (body.device_name or "").strip()[:100] or without_control(unquote(x_kotoba_device_name or "")).strip()[:100] or None
    data = body.model_dump()
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    data["device_name"] = name
    request.app.state.now_playing = {"data": data, "mono": time.monotonic(), "device_id": x_kotoba_device_id}
    await _publish(request, data)
    # The phone's current name also wins in the remote status.
    rst = _remote(request)
    if body.device_name and name and rst["count"] > 0 and rst["name"] != name:
        rst["name"] = name
        await request.app.state.bus.publish(GLOBAL_TOPIC, "phone_remote", _remote_body(rst))
    return data


@router.delete("/now-playing", status_code=204)
async def delete_now_playing(
    request: Request, x_kotoba_device_id: str | None = Header(default=None)
) -> Response:
    """With `X-Kotoba-Device-Id` (the desktop proxy on a phone disconnect) only
    clears when that device is the one that set the state."""
    st = getattr(request.app.state, "now_playing", None)
    if st is not None and x_kotoba_device_id and st.get("device_id") not in (None, x_kotoba_device_id):
        return Response(status_code=204)
    request.app.state.now_playing = None
    await _publish(request, None)
    return Response(status_code=204)


# ---- Desktop's own PlaybackState (reported by the web player) ----


def _desktop_live(request: Request) -> dict[str, Any] | None:
    st = getattr(request.app.state, "desktop_now_playing", None)
    if st is None:
        return None
    if st["data"]["playing"] and time.monotonic() - st["mono"] > STALE_PLAYING_S:
        request.app.state.desktop_now_playing = None
        return None
    return st["data"]


async def _publish_desktop(request: Request, data: dict[str, Any] | None) -> None:
    bus = request.app.state.bus
    await bus.publish(GLOBAL_TOPIC, "desktop_now_playing", data)
    await bus.publish(REMOTE_TOPIC, "desktop_now_playing", data)


@desktop_router.get("/now-playing", response_model=NowPlaying | None)
async def get_desktop_now_playing(request: Request) -> dict[str, Any] | None:
    return _desktop_live(request)


@desktop_router.put("/now-playing", response_model=NowPlaying | None)
async def put_desktop_now_playing(body: NowPlayingIn, request: Request) -> dict[str, Any] | None:
    if body.doc_id is None:
        request.app.state.desktop_now_playing = None
        await _publish_desktop(request, None)
        return None
    data = body.model_dump()
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    data["device_name"] = (body.device_name or "").strip()[:100] or None
    request.app.state.desktop_now_playing = {"data": data, "mono": time.monotonic()}
    await _publish_desktop(request, data)
    return data


@desktop_router.delete("/now-playing", status_code=204)
async def delete_desktop_now_playing(request: Request) -> Response:
    request.app.state.desktop_now_playing = None
    await _publish_desktop(request, None)
    return Response(status_code=204)


# ---- Commands ----


class CommandIn(BaseModel):
    action: Literal["play", "pause", "toggle", "seek", "skip", "chapter", "speed", "stop", "open"]
    position_ms: int | None = Field(default=None, ge=0)
    delta_ms: int | None = None
    delta: Literal[-1, 1] | None = None
    speed: float | None = Field(default=None, gt=0, le=10)
    doc_id: str | None = None
    sentence_id: str | None = None
    offset_s: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    autoplay: bool | None = None


def _command(body: CommandIn) -> dict[str, Any]:
    cmd = body.model_dump(exclude_none=True)
    cmd["id"] = uuid.uuid4().hex
    return cmd


@router.post("/command", status_code=202, response_model=None)
async def phone_command(body: CommandIn, request: Request) -> Response | dict[str, str]:
    if _remote(request)["count"] <= 0:
        return JSONResponse({"detail": "phone_not_connected"}, status_code=409)
    cmd = _command(body)
    await request.app.state.bus.publish(REMOTE_TOPIC, "command", cmd)
    return {"id": cmd["id"]}


@desktop_router.post("/command", status_code=202)
async def desktop_command(body: CommandIn, request: Request) -> dict[str, str]:
    cmd = _command(body)
    await request.app.state.bus.publish(GLOBAL_TOPIC, "desktop_command", cmd)
    return {"id": cmd["id"]}


# ---- Phone remote stream ----


def _remote(request: Request) -> dict[str, Any]:
    st = getattr(request.app.state, "phone_remote", None)
    if st is None:
        st = request.app.state.phone_remote = {"count": 0, "name": None}
    return st


def _remote_body(st: dict[str, Any]) -> dict[str, Any]:
    on = st["count"] > 0
    return {"connected": on, "device_name": st["name"] if on else None}


@router.get("/remote-status")
async def remote_status(request: Request) -> dict[str, Any]:
    return _remote_body(_remote(request))


@router.get("/remote")
async def phone_remote(
    request: Request,
    device_name: str | None = None,
    x_kotoba_device_name: str | None = Header(default=None),
) -> StreamingResponse:
    app = request.app
    st = _remote(request)
    name = without_control(device_name or "").strip()[:100] or without_control(unquote(x_kotoba_device_name or "")).strip()[:100] or None
    bus = app.state.bus

    async def gen() -> AsyncIterator[str]:
        sub = await bus.subscribe(REMOTE_TOPIC)
        st["count"] += 1
        if name:
            st["name"] = name
        await bus.publish(GLOBAL_TOPIC, "phone_remote", _remote_body(st))
        try:
            snap = getattr(app.state, "desktop_now_playing", None)
            live = None
            if snap is not None and not (
                snap["data"]["playing"] and time.monotonic() - snap["mono"] > STALE_PLAYING_S
            ):
                live = snap["data"]
            yield format_sse("desktop_now_playing", live)
            while True:
                try:
                    event, data = await asyncio.wait_for(sub.queue.get(), timeout=PING_INTERVAL_S)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield format_sse(event, data)
        finally:
            await bus.unsubscribe(REMOTE_TOPIC, sub)
            st["count"] = max(0, st["count"] - 1)
            await asyncio.shield(bus.publish(GLOBAL_TOPIC, "phone_remote", _remote_body(st)))

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", "x-accel-buffering": "no"},
    )
