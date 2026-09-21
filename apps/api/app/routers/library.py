"""`/api/library` — auto-import ("sync") PDF/EPUB files from a plain
folder on the host filesystem straight into the normal document library,
with no manual per-book step. See `app/services/library_scan.py` for the
two-layered path model and the recursive scan, and `app/services/
library_sync.py` for the actual sync/import logic (also run automatically
at API startup -- see `app/main.py`'s lifespan -- when a library folder is
already configured).

This router is just the HTTP surface: `POST /api/library/sync` runs a
sync on demand (the frontend's "Rescan folder" button, and right after
Settings saves a new `library_folder_path`) and returns a summary;
`LibraryScanError` (not configured / not resolvable) becomes a 400 the
same way it always has.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.services import library_scan, library_sync

router = APIRouter(prefix="/api/library", tags=["library"])


@router.post("/sync", response_model=library_sync.LibrarySyncResult)
async def sync_library(request: Request) -> library_sync.LibrarySyncResult:
    try:
        return await library_sync.sync_library(request.app)
    except library_scan.LibraryScanError as exc:
        raise HTTPException(400, exc.detail)


class BackgroundSynthesisRequest(BaseModel):
    enabled: bool


class BackgroundSynthesisResult(BaseModel):
    enabled: bool
    changed: int


@router.post("/background-synthesis", response_model=BackgroundSynthesisResult)
async def set_background_synthesis(
    body: BackgroundSynthesisRequest, request: Request
) -> BackgroundSynthesisResult:
    """"Generate all" / "Stop all": flips `documents.background_synthesis`
    for every ready library book at once (per-book: `PATCH
    /api/docs/{id}/settings`)."""
    changed = await library_sync.set_background_synthesis_for_library(request.app, body.enabled)
    return BackgroundSynthesisResult(enabled=body.enabled, changed=changed)
