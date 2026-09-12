"""FastAPI app entrypoint.

M0 scope: `/api/health` and `/api/engines` plus a placeholder static SPA
(the real `apps/web` build lands in M2). Routers for documents/audio/etc.
are added milestone by milestone per the plan.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.routers import engines

STATIC_DIR = Path(__file__).parent.parent / "static"

app = FastAPI(title="Local Speechify API")

app.include_router(engines.router)

if STATIC_DIR.exists():
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
