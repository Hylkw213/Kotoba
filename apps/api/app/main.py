"""FastAPI app entrypoint.

The routers, the middleware and the errors they share. What is started
first (the database, the workers, the engines, ...) is in `app/startup.py`. It
also serves the built SPA (`apps/web`'s `dist/`,
copied to `STATIC_DIR` by the Dockerfile — default `/app/static`) with an
SPA fallback to `index.html` for any non-`/api` path, so client-side
routing (`#/doc/<id>`) works on a hard reload too.
"""

from __future__ import annotations

import errno
import logging
import math
import os
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from app.config import get_api_token
from app import json_body, openapi_errors
from app.routers import audio, bookmarks, collections, documents, engines, events, exports, learning, library, phone, read_next, settings, stats, storage
from app.routers import backup as backup_router
from app.routers import generation as generation_router
from app.routers import lifecycle
from app.routers import setup as setup_router
from app.routers import models as models_router
from app.routers import recordings as recordings_router
from app.security import LocalGuardMiddleware
from app.services import audio_locations, disk_space, later_packages
from app.startup import lifespan

STATIC_DIR = Path(os.environ.get("STATIC_DIR", str(Path(__file__).parent.parent / "static")))

_log = logging.getLogger(__name__)

app = FastAPI(title="Kotoba API", lifespan=lifespan)

# A 195k-word EPUB's `text.json`/`chunks.json` are ~4.7 MB each of highly
# compressible JSON, fetched on every document open -- gzip cuts that to a
# fraction of the size. `minimum_size=1024` skips compressing tiny
# responses (not worth the CPU).
#
# Nothing else needs to opt out explicitly: Starlette's `GZipMiddleware`
# already excludes `text/event-stream` (our SSE endpoints,
# `routers/events.py`) and `audio/*` (chunk `.opus` audio and `.m4b`/`.mp3`
# exports) by content-type via its `DEFAULT_EXCLUDED_CONTENT_TYPES`
# (starlette/middleware/gzip.py), and it never compresses
# `http.response.pathsend` messages -- how `FileResponse` (exports/audio
# downloads, including HEAD) serves files -- so both stream through
# untouched with no path-based exclusion needed here.
app.add_middleware(GZipMiddleware, minimum_size=1024)

# Added last so it is the outermost layer: Host/Origin checks and the
# per-launch bearer token (ADR 0029) run before anything else sees a request.
# FastAPI's own schema/doc pages sit outside /api/ but describe all of it:
# with a token they need it too (on Windows any local program can reach the
# api's loopback port, ADR 0037).
app.add_middleware(LocalGuardMiddleware, token=get_api_token, also=("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"))

app.include_router(engines.router)
app.include_router(models_router.router)
app.include_router(documents.router)
app.include_router(audio.router)
app.include_router(recordings_router.router)
app.include_router(events.router)
app.include_router(phone.router)
app.include_router(phone.desktop_router)
app.include_router(exports.router)
app.include_router(storage.router)
app.include_router(settings.router)
app.include_router(library.router)
app.include_router(bookmarks.router)
app.include_router(collections.router)
app.include_router(read_next.router)
app.include_router(learning.router)
app.include_router(stats.router)
app.include_router(generation_router.router)
app.include_router(backup_router.router)
app.include_router(lifecycle.router)
app.include_router(setup_router.router)
openapi_errors.install(app)


def _json_safe(value: Any) -> Any:
    """`value` with every NaN/Infinity turned into its string spelling, which
    strict JSON (what `JSONResponse` writes) can't carry as a number, and
    every lone surrogate in a string turned into U+FFFD, which UTF-8 can't
    carry (#262; `app/json_body.py` already turns such bodies away)."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, str):
        return json_body.without_surrogates(value)
    if isinstance(value, dict):
        return {_json_safe(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


@app.exception_handler(RequestValidationError)
async def request_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's own 422, except that a body holding NaN or Infinity (Python's
    `json.loads` accepts both) no longer makes it fail: its errors echo the
    input back, and encoding that raised a ValueError, so the client got a
    500 and a reset connection instead of the 422 (#202)."""
    return JSONResponse(status_code=422, content={"detail": _json_safe(jsonable_encoder(exc.errors()))})


@app.exception_handler(ModuleNotFoundError)
async def not_there_yet(_request: Request, exc: Exception) -> JSONResponse:
    if not later_packages.pending():
        raise exc
    return JSONResponse(
        status_code=503,
        content={"detail": "Kotoba is still downloading what this needs. Try again when that is done."},
        headers={"Retry-After": "30"},
    )


def _storage_problem(exc: BaseException) -> disk_space.Kind | None:
    """What an HTTP request's error says about where Kotoba writes: the disk
    is full (#243), or the data folder or database is read-only (#244). Not
    a bare EACCES: reading a file Kotoba isn't allowed to is no such thing."""
    if disk_space.is_disk_full(exc):
        return "full"
    if isinstance(exc, sqlite3.OperationalError) and disk_space.is_not_writable(exc):
        return "not_writable"
    if isinstance(exc, OSError) and exc.errno == errno.EROFS:
        return "not_writable"
    return None


@app.exception_handler(OSError)
@app.exception_handler(sqlite3.OperationalError)
async def storage_error(_request: Request, exc: Exception) -> JSONResponse:
    """A write that failed because the disk is full (#243) or the data
    folder can't be written to (#244) is a 507 with plain words, not a bare
    500 "Internal Server Error": an upload, the player's padded audio, a
    setting, anything that saves. Every other error goes on to be the 500
    it always was."""
    if isinstance(exc, audio_locations.AudioAway):
        return JSONResponse(status_code=503, content={"detail": str(exc)})
    kind = _storage_problem(exc)
    if kind is None:
        raise exc
    await disk_space.report_storage_error(exc)
    return JSONResponse(status_code=507, content={"detail": disk_space.describe(kind=kind)})


if STATIC_DIR.exists():
    if (STATIC_DIR / "assets").exists():
        app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="static-assets")

    @app.get("/{full_path:path}")
    async def spa_fallback(full_path: str) -> FileResponse:
        """Serves the built SPA, falling back to `index.html` for any
        client-side route (`#/doc/<id>` is a hash route so this mostly
        matters for `/` and any future path-based routes)."""
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(404)
        candidate = (STATIC_DIR / full_path).resolve()
        if full_path and candidate.is_relative_to(STATIC_DIR.resolve()) and candidate.is_file():
            return FileResponse(candidate)
        # index.html names the content-hashed bundles, so it must be
        # revalidated: without this header a browser (or the desktop app's
        # Electron cache) heuristically keeps an old copy and runs the
        # previous release's JS against the new api.
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})
