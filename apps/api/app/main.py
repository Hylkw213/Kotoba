"""FastAPI app entrypoint.

M2 scope: documents (upload/extract/text/chunks/settings/position) + SSE,
on top of M0's `/api/health` + `/api/engines`. The lifespan opens the
SQLite connection, starts the extraction process pool, and starts the
engine-status poller; it also serves the built SPA (`apps/web`'s `dist/`,
copied to `STATIC_DIR` by the Dockerfile — default `/app/static`) with an
SPA fallback to `index.html` for any non-`/api` path, so client-side
routing (`#/doc/<id>`) works on a hard reload too.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from app.config import get_db_path, get_docs_dir, load_engine_configs
from app.db import open_db
from app.routers import audio, documents, engines, events, exports, settings
from app.services import extraction
from app.services.engines import EngineManager
from app.services.events import EventBus
from app.services.scheduler import Scheduler, reclassify_stale_degraded_chunks

STATIC_DIR = Path(os.environ.get("STATIC_DIR", str(Path(__file__).parent.parent / "static")))


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db = await open_db(get_db_path())
    app.state.bus = EventBus()
    app.state.background_tasks = set()

    # One-off idempotent backfill: docs extracted before documents.title
    # started tracking the PDF's own title (see extraction.resolve_title)
    # get it applied retroactively from their already-written text.json.
    await extraction.backfill_titles(app.state.db, get_docs_dir())

    # One-off idempotent repair for chunks the synthesis guard mislabeled
    # `degraded` while it bounded duration against the source `text`
    # instead of `normalized_text` (see scheduler.py's GUARD_* comment).
    await reclassify_stale_degraded_chunks(app.state.db)

    extraction.init_pool()

    app.state.engines = EngineManager(app.state.bus, load_engine_configs())
    await app.state.engines.start()

    app.state.scheduler = Scheduler(app.state.db, app.state.bus, app.state.engines)
    await app.state.scheduler.start()

    try:
        yield
    finally:
        await app.state.scheduler.stop()
        await app.state.engines.stop()
        for task in list(app.state.background_tasks):
            task.cancel()
        extraction.shutdown_pool()
        await app.state.db.close()


app = FastAPI(title="Local Speechify API", lifespan=lifespan)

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

app.include_router(engines.router)
app.include_router(documents.router)
app.include_router(audio.router)
app.include_router(events.router)
app.include_router(exports.router)
app.include_router(settings.router)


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
        candidate = STATIC_DIR / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(STATIC_DIR / "index.html")
