"""`/api/library` — auto-import ("sync") PDF/EPUB/MOBI files from a plain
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
same way it always has, and a folder that doesn't answer (a network share
that hangs or dropped, `LibraryUnreachable`) a 503 (#251). `GET
/api/library/status` says whether the last sync could reach the folder;
the `library.status` event says when that changes.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.services import library_scan, library_sync
from app.json_body import StrictJSONRoute

router = APIRouter(route_class=StrictJSONRoute, prefix="/api/library", tags=["library"])


@router.post("/sync", response_model=library_sync.LibrarySyncResult)
async def sync_library(request: Request) -> library_sync.LibrarySyncResult:
    try:
        return await library_sync.sync_library(request.app)
    except library_scan.LibraryUnreachable as exc:
        raise HTTPException(503, exc.detail) from None
    except library_scan.LibraryScanError as exc:
        raise HTTPException(400, exc.detail) from None


@router.get("/status", response_model=library_sync.LibraryStatus)
async def library_status(request: Request) -> library_sync.LibraryStatus:
    return library_sync.library_status(request.app)
