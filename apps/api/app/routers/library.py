"""`/api/library` — auto-import ("sync") PDF/EPUB/MOBI files from a plain
folder on the host filesystem straight into the normal document library,
with no manual per-book step. See `app/services/library_scan.py` for the
two-layered path model and the recursive scan, and `app/services/
library_sync.py` for the actual sync/import logic (also run automatically
at API startup -- see `app/startup.py`'s lifespan -- when a library folder is
already configured).

This router is just the HTTP surface: `POST /api/library/sync` runs a
sync on demand (Settings' "Rescan now" button, and right after
Settings saves a new `library_folder_path`) and returns a summary;
`LibraryScanError` (not configured / not resolvable) becomes a 400 the
same way it always has, and a folder that doesn't answer (a network share
that hangs or dropped, `LibraryUnreachable`) a 503 (#251). `GET
/api/library/status` says whether the last sync could reach the folder;
the `library.status` event says when that changes.

`/api/library/tidy` (ADR 50): GET says what naming the books
after their titles would rename, POST does it and keeps doing it, POST `/undo` puts
the old names back. `/api/library/collection-folders` (ADR 52) is the same for
putting the books of each collection in a folder of their own. The `library.tidy` event says the answer may have changed.
"""

from __future__ import annotations

from collections.abc import Awaitable

from fastapi import APIRouter, HTTPException, Request

from app.services import library_files, library_scan, library_sync, library_tidy
from app.json_body import StrictJSONRoute

router = APIRouter(route_class=StrictJSONRoute, prefix="/api/library", tags=["library"])


@router.post("/sync", response_model=library_sync.LibrarySyncResult)
async def sync_library(request: Request) -> library_sync.LibrarySyncResult:
    return await _on_folder(library_sync.sync_library(request.app))


@router.get("/status", response_model=library_sync.LibraryStatus)
async def library_status(request: Request) -> library_sync.LibraryStatus:
    return library_sync.library_status(request.app)


@router.get("/files", response_model=library_files.LibraryFilesStatus)
async def library_files_status(request: Request) -> library_files.LibraryFilesStatus:
    return library_files.LibraryFilesStatus(problems=request.app.state.library_files.problems)


@router.get("/tidy", response_model=library_tidy.LibraryTidy)
async def tidy_preview(request: Request) -> library_tidy.LibraryTidy:
    return await _on_folder(library_sync.tidy_preview(request.app))


@router.post("/tidy", response_model=library_tidy.LibraryTidyResult)
async def tidy_library(request: Request) -> library_tidy.LibraryTidyResult:
    return await _on_folder(library_sync.tidy_now(request.app))


@router.post("/tidy/undo", response_model=library_tidy.LibraryTidyResult)
async def undo_tidy(request: Request) -> library_tidy.LibraryTidyResult:
    """Counts files here, not books: a book can have several."""
    return await _on_folder(library_sync.undo_tidy(request.app))


@router.get("/collection-folders", response_model=library_tidy.LibraryTidy)
async def collection_folders_preview(request: Request) -> library_tidy.LibraryTidy:
    return await _on_folder(library_sync.folders_preview(request.app))


@router.post("/collection-folders", response_model=library_tidy.LibraryTidyResult)
async def use_collection_folders(request: Request) -> library_tidy.LibraryTidyResult:
    return await _on_folder(library_sync.folders_now(request.app))


@router.post("/collection-folders/undo", response_model=library_tidy.LibraryTidyResult)
async def undo_collection_folders(request: Request) -> library_tidy.LibraryTidyResult:
    return await _on_folder(library_sync.undo_folders(request.app))


async def _on_folder[T](work: Awaitable[T]) -> T:
    try:
        return await work
    except library_scan.LibraryUnreachable as exc:
        raise HTTPException(503, exc.detail) from None
    except library_scan.LibraryScanError as exc:
        raise HTTPException(400, exc.detail) from None
