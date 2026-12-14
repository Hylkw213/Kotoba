"""`FakeEngine` as a real HTTP server, for chaos tests that kill and pause
whole processes (`scripts/chaos/kill_loop.py`): the api talks to it over a
socket exactly as it talks to a real engine, but synthesis is a sine wave
and takes `FAKE_SYNTH_DELAY_S` seconds (default 0.3), so a kill can land in
the middle of one.

    FAKE_SYNTH_DELAY_S=0.3 uv run uvicorn tests.chaos.fake_engine_server:app --port 8101
"""

from __future__ import annotations

import asyncio
import os

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from tests.fake_engine import FakeEngine

DELAY_S = float(os.environ.get("FAKE_SYNTH_DELAY_S", "0.3"))
ENGINE_ID = os.environ.get("FAKE_ENGINE_ID", "kokoro")

engine = FakeEngine(
    ENGINE_ID, "http://fake-engine", coresident=True, initially_loaded=True,
    voices=[{"id": v, "name": v, "gender": None, "description": None, "preview_url": None,
             "user_uploaded": False} for v in ("af_heart", "v1")],
)


async def handle(request: Request) -> Response:
    body = await request.body()
    req = httpx.Request(request.method, f"http://fake-engine{request.url.path}", content=body)
    if request.url.path == "/synthesize":
        await asyncio.sleep(DELAY_S)
        # the sine WAV is CPU work: keep the event loop answering /health
        resp = await asyncio.to_thread(engine.handle, req)
    else:
        resp = engine.handle(req)
    return Response(resp.content, status_code=resp.status_code, media_type="application/json")


app = Starlette(routes=[
    Route(p, handle, methods=["GET", "POST", "DELETE"])
    for p in ("/health", "/info", "/voices", "/load", "/unload", "/synthesize")
])
