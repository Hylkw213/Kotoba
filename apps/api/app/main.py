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

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_db_path
from app.db import open_db
from app.routers import documents, engines, events
from app.services import extraction
from app.services.engine_status import poll_loop
from app.services.events import EventBus

STATIC_DIR = Path(os.environ.get("STATIC_DIR", str(Path(__file__).parent.parent / "static")))


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db = await open_db(get_db_path())
    app.state.bus = EventBus()
    app.state.background_tasks = set()

    extraction.init_pool()

    poller_task = asyncio.create_task(poll_loop(app.state.bus))

    try:
        yield
    finally:
        poller_task.cancel()
        try:
            await poller_task
        except (asyncio.CancelledError, Exception):
            pass
        for task in list(app.state.background_tasks):
            task.cancel()
        extraction.shutdown_pool()
        await app.state.db.close()


app = FastAPI(title="Local Speechify API", lifespan=lifespan)

app.include_router(engines.router)
app.include_router(documents.router)
app.include_router(events.router)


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
