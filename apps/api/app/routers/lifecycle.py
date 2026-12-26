"""`POST /api/shutdown`: a clean stop for the desktop app on Windows.

Windows has no SIGTERM, so the desktop app (apps/desktop/src/procs.js)
otherwise stops the api with `taskkill /F`, a hard kill. This asks uvicorn
to exit the way Ctrl+C does instead: the lifespan's shutdown runs (running
exports are marked resumable, the extraction pool and ffmpeg children are
stopped, the database is closed). The desktop still `taskkill`s whatever
hasn't exited after its grace period.

Only there when the api runs with a launch token (`KOTOBA_API_TOKEN`, which
the desktop app always sets), and then, like every `/api/*` route, only
with that token: a dev or compose api can't be stopped over HTTP.
"""
from __future__ import annotations

import asyncio
import logging
import signal

from fastapi import APIRouter, HTTPException, Response

from app.config import get_api_token
from app.json_body import StrictJSONRoute

router = APIRouter(route_class=StrictJSONRoute, tags=["lifecycle"])
_log = logging.getLogger(__name__)

# Let the 202 reach the caller before the server starts closing connections.
EXIT_DELAY_S = 0.1


def _raise_sigint() -> None:
    # uvicorn handles SIGINT (on Windows too) by shutting down gracefully.
    signal.raise_signal(signal.SIGINT)


# Module attribute so tests can swap it out (raising SIGINT would stop pytest).
request_exit = _raise_sigint


@router.post("/api/shutdown", status_code=202)
async def shutdown_api() -> Response:
    if get_api_token() is None:
        raise HTTPException(404, "Not Found")
    _log.info("shutdown requested by the desktop app")
    # Looked up at call time so a test's replacement is the one used.
    asyncio.get_running_loop().call_later(EXIT_DELAY_S, lambda: request_exit())
    return Response(status_code=202)
