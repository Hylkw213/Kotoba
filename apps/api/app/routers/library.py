"""`/api/library` — browse and import PDF/EPUB files from a plain folder
on the host filesystem (no external catalog, no database -- just a
recursive directory scan, see `app/services/library_scan.py` for the
two-layered path model and the actual scanning logic).

This router is just the HTTP surface: resolves the configured library
folder on every request (never cached -- Settings can change it any
time), and turns `LibraryScanError` into a 400 the same way everywhere.

Importing a book (`POST .../import`) copies the file straight off the
library folder into `data/docs/<new id>/source.<ext>` and hands off to
`routers/documents.py::create_document_from_source` -- the exact same
"make a documents row + kick off extraction" tail a normal upload uses.
"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from pathlib import Path

import aiosqlite
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from app import config
from app.config import get_docs_dir
from app.models import Document
from app.routers.documents import create_document_from_source
from app.services import library_scan
from app.services.extraction import delete_doc_dir

router = APIRouter(prefix="/api/library", tags=["library"])

_COVER_MEDIA_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}


async def _resolve_library(request: Request) -> Path:
    """Fetches `settings.library_folder_path` (id=1) and resolves it
    against the host's home directory, raising the same 400 for "not
    configured" and every `LibraryScanError` `resolve_library_path` can
    raise."""
    db: aiosqlite.Connection = request.app.state.db
    cur = await db.execute("SELECT library_folder_path FROM settings WHERE id = 1")
    row = await cur.fetchone()
    configured_path = row["library_folder_path"] if row else None
    if not configured_path:
        raise HTTPException(400, "Library folder path is not configured -- set it in Settings first")
    try:
        return library_scan.resolve_library_path(configured_path, config.get_host_home_dir())
    except library_scan.LibraryScanError as exc:
        raise HTTPException(400, exc.detail)


async def _imported_ids(db: aiosqlite.Connection) -> set[str]:
    cur = await db.execute("SELECT library_book_id FROM documents WHERE library_book_id IS NOT NULL")
    rows = await cur.fetchall()
    return {row["library_book_id"] for row in rows}


@router.get("/books", response_model=library_scan.LibraryBooksResponse)
async def list_books(
    request: Request, q: str | None = None, limit: int = 100, offset: int = 0
) -> library_scan.LibraryBooksResponse:
    db: aiosqlite.Connection = request.app.state.db
    library_path = await _resolve_library(request)
    imported_ids = await _imported_ids(db)
    # `scan_library` does a plain rglob + stat per file (no parsing), but a
    # folder with many thousands of files is still worth keeping off the
    # event loop -- same reasoning as the cover render below.
    loop = asyncio.get_running_loop()
    books = await loop.run_in_executor(None, lambda: library_scan.scan_library(library_path, q=q, imported_ids=imported_ids))
    return library_scan.LibraryBooksResponse(books=books[offset : offset + limit], total=len(books))


@router.get("/books/{book_id:path}/cover")
async def get_book_cover(book_id: str, request: Request) -> Response:
    """Renders a cover thumbnail on demand straight from the resolved
    file, via the same `textpipe.covers` functions `app/services/
    extraction.py` uses at extraction time -- no metadata.db/catalog
    involved. Run off the event loop (default thread pool executor) since
    a page render / EPUB zip read is real, if brief, CPU work."""
    library_path = await _resolve_library(request)
    try:
        file_path = library_scan.resolve_book_path(library_path, book_id)
    except library_scan.LibraryScanError:
        raise HTTPException(404, f"library book {book_id!r} not found")

    from textpipe import covers

    loop = asyncio.get_running_loop()
    ext = file_path.suffix.lower()
    if ext == ".pdf":
        result = await loop.run_in_executor(None, covers.extract_pdf_cover, file_path)
    elif ext == ".epub":
        result = await loop.run_in_executor(None, covers.extract_epub_cover, file_path)
    else:
        result = None

    if result is None:
        raise HTTPException(404, f"no cover for library book {book_id!r}")

    data, cover_ext = result
    media_type = _COVER_MEDIA_TYPES.get(cover_ext.lower(), "application/octet-stream")
    return Response(content=data, media_type=media_type, headers={"Cache-Control": "public, max-age=3600"})


@router.post("/books/{book_id:path}/import", response_model=Document, status_code=201)
async def import_book(book_id: str, request: Request) -> Document:
    db: aiosqlite.Connection = request.app.state.db
    library_path = await _resolve_library(request)

    # Reject a duplicate re-import before touching the filesystem at all --
    # don't silently re-import a file that's already a document.
    existing_cur = await db.execute("SELECT id FROM documents WHERE library_book_id = ?", (book_id,))
    existing = await existing_cur.fetchone()
    if existing is not None:
        return JSONResponse(status_code=409, content={"detail": "already imported", "doc_id": existing["id"]})

    try:
        source_file_path = library_scan.resolve_book_path(library_path, book_id)
    except library_scan.LibraryScanError as exc:
        raise HTTPException(400, exc.detail)

    ext = source_file_path.suffix.lstrip(".").lower() or "epub"
    display_filename = source_file_path.name
    doc_id = f"doc-{uuid.uuid4().hex[:12]}"
    doc_dir = get_docs_dir() / doc_id
    doc_dir.mkdir(parents=True, exist_ok=True)
    stored_source_path = doc_dir / f"source.{ext}"
    try:
        # Not re-validated (magic bytes / zip structure) the way a plain
        # upload is -- this is a real file already sitting on the scanned
        # library folder's disk, not untrusted user input off the wire.
        shutil.copyfile(source_file_path, stored_source_path)
    except OSError as exc:
        delete_doc_dir(doc_dir)
        raise HTTPException(400, f"failed to read library book file: {exc}")

    return await create_document_from_source(
        request,
        doc_id=doc_id,
        doc_dir=doc_dir,
        stored_source_path=stored_source_path,
        filename=display_filename,
        library_book_id=book_id,
    )
