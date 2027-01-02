"""`/api/docs` — upload, list, fetch, delete, settings/position, text/chunks.

This router validates an upload and writes `source.<format>` (see
`source_files.source_path` for how call sites find it again). Making the
`documents` row and starting the extraction is `app/services/documents.py`;
the extraction itself is `app/services/extraction.py`.
"""

from __future__ import annotations

import asyncio
import datetime
import filecmp
import logging
import re
import uuid
import zipfile
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask

from app.json_body import StrictJSONRoute
from app.config import get_docs_dir, get_max_upload_bytes, unknown_engine
from app.db import Database
from app.models import (
    AudioModeUpdate,
    ChunksResponse,
    Document,
    DocumentDetailsUpdate,
    DocumentSettingsUpdate,
    DeletedForGood,
    LanguageImpact,
    PositionUpdate,
    SentencePositions,
)
from app.services import audio_locations, audio_store, book_details, bookmarks, chunk_store, doc_language, export, generation, library_sync, mixed_voices, next_books, reading_progress, trash, voice_making
from app.services.background import track_acquire, track_background_task
from app.services.documents import (
    DOC_COLS,
    AlreadyExtracting,
    create_document_from_source,
    fetch_doc_row,
    find_cover_path,
    now_iso,
    row_to_document,
    starts_at_body,
    skip_kinds,
    start_reextract,
    with_skipped,
)
from app.routers.phone import REMOTE_TOPIC
from app.services.events import GLOBAL_TOPIC
from app.services.doc_files import delete_doc_dir
from app.services.extraction_pool import read_next
from app.services.recording_parts import ENGINE_ID as RECORDING
from app.services.recording_parts import remember_voice
from app.services.source_files import (
    SNIFF_BYTES,
    filename_name,
    sniff_format,
    sniff_head,
    source_extension,
    source_path,
)

_log = logging.getLogger(__name__)
router = APIRouter(route_class=StrictJSONRoute, prefix="/api/docs", tags=["documents"])

UPLOAD_CHUNK_BYTES = 1024 * 1024


# Formats a file must start with the magic bytes of (`source_files.sniff_head`).
_UPLOAD_MAGIC = {"pdf", "epub", "mobi"}
# Formats without magic bytes worth checking: `textpipe.ebook.check_file`
# looks at the whole file instead.
_UPLOAD_CHECKED = {"txt", "md", "docx"}
_UPLOAD_FORMATS = {*_UPLOAD_MAGIC, *_UPLOAD_CHECKED}
_UPLOAD_CONTENT_TYPES = {
    "application/pdf": "pdf",
    "application/epub+zip": "epub",
    "application/x-mobipocket-ebook": "mobi",
    "text/plain": "txt",
    "text/markdown": "md",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
}


def _check_head(ext: str, head: bytes) -> None:
    """Refuses a file named as a format with magic bytes whose start is no
    supported format at all. One that starts as another format is fine: it
    is stored as that (`upload_document`)."""
    if ext in _UPLOAD_MAGIC and sniff_head(head) is None:
        raise HTTPException(415, f"not a valid {ext.upper()}")


def _file_problem(path: Path) -> str | None:
    """Why a `_UPLOAD_CHECKED` file can't be read, for the user."""
    from textpipe.ebook import check_file

    try:
        check_file(path)
    except ValueError as exc:
        return str(exc)
    return None


def _is_valid_epub(path: Path) -> bool:
    """EPUB validation by magic, per the plan: it's a zip whose first entry
    is `mimetype` with content `application/epub+zip` (the EPUB spec
    requires this entry be first and stored uncompressed); falls back to
    "contains `META-INF/container.xml`" for well-formed-but-slightly-off
    zips (e.g. produced by a tool that didn't preserve entry order)."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            if names and names[0] == "mimetype":
                try:
                    if zf.read("mimetype") == b"application/epub+zip":
                        return True
                except KeyError:
                    pass
            return "META-INF/container.xml" in names
    except zipfile.BadZipFile:
        return False


# A place sent within this many seconds is one of now: two devices at once (a
# book handed over) go by which save comes in last.
LATE_S = 2.0
# A request can be held up this long (the desktop gives an old connection 60 s).
# A place whose age and time by the phone's clock are further apart than that:
# the clock was set in between. The senders' clocks don't go back by less than
# this: `phone_clock.dart`, `risingNow.ts`.
HELD_UP_S = 90


def _position_lock(app) -> asyncio.Lock:
    """Held from reading a book's row to announcing its new place: saves are
    stored in the order they came in, and each is announced with its own."""
    if not hasattr(app.state, "position_lock"):
        app.state.position_lock = asyncio.Lock()
    return app.state.position_lock


def _reuse_lock(app) -> asyncio.Lock:
    if not hasattr(app.state, "reuse_lock"):
        app.state.reuse_lock = asyncio.Lock()
    return app.state.reuse_lock


def _same_source(new_source: Path, doc_ids: list[str]) -> str | None:
    """The first of `doc_ids` whose stored source file is byte for byte
    `new_source`. Sizes are compared first, so almost nothing is read."""
    size = new_source.stat().st_size
    for doc_id in doc_ids:
        try:
            stored = source_path(get_docs_dir() / doc_id)
            if stored.stat().st_size == size and filecmp.cmp(new_source, stored, shallow=False):
                return doc_id
        except OSError:
            continue  # no source file (any more), or it can't be read
    return None


@router.post("", response_model=Document, status_code=201)
async def upload_document(
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    reuse: bool = False,
    library: bool = False,
    once: bool = False,
    opened: bool = False,
) -> Document:
    """`reuse=true` ("Open with > Kotoba", `apps/desktop/src/openfiles.js`):
    if a book that isn't in the Trash and could be read was made from this very file, answer
    200 with that book instead of adding a copy.

    `library=true`: the file also goes into the library folder, when there is
    one (`services/library_add.py`).

    `once=true`: only open the book, don't add it (`Document.ephemeral`).
    `opened=true` ("Open with > Kotoba"): the same, unless
    `settings.add_opened_files` is on."""
    # Browsers (and openfiles.js) send a double quote in the name as %22, and
    # leave a % as it is. A line break comes as %0D and %0A: a space here.
    filename = re.sub("(%0D|%0A)+", " ", (file.filename or "upload.pdf").replace("%22", '"'))
    content_type = (file.content_type or "").lower()
    ext = source_extension(filename)
    if ext == "doc":
        raise HTTPException(400, "old Word documents (.doc) can't be read; save it as .docx first")
    if ext not in _UPLOAD_FORMATS:
        ext = _UPLOAD_CONTENT_TYPES.get(content_type, "")
    if not ext:
        raise HTTPException(400, "only PDF, EPUB, MOBI, Word (.docx), text and Markdown files are supported")

    if source_extension(filename) != ext:
        # The upload was accepted by content-type alone (no recognized
        # extension, or a mismatched one, e.g. filename "upload" with
        # content-type application/epub+zip) -- normalize the stored
        # `filename` so it carries the extension that actually matches what
        # was written to disk, since `_format_from_filename` (used for every
        # `Document.format` response) derives purely from this string.
        filename = f"{filename_name(filename).stem or 'upload'}.{ext}"

    doc_id = f"doc-{uuid.uuid4().hex[:12]}"
    doc_dir = get_docs_dir() / doc_id
    doc_dir.mkdir(parents=True, exist_ok=True)
    stored_source_path = doc_dir / f"source.{ext}"

    size = 0
    max_bytes = get_max_upload_bytes()
    # The content decides the format, not the name (#204): an EPUB called
    # `.pdf` is read as an EPUB. The first bytes are looked at before
    # anything is written; the first chunk can be too short to hold them, so
    # bytes are held back until there are enough.
    head = b""
    sniffed = False
    try:
        with stored_source_path.open("wb") as out:
            while True:
                chunk = await file.read(UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(413, f"file too large (max {max_bytes // (1024 * 1024)} MB)")
                if not sniffed:
                    head += chunk
                    if len(head) < SNIFF_BYTES:
                        continue
                    _check_head(ext, head)
                    sniffed = True
                    chunk, head = head, b""
                await asyncio.to_thread(out.write, chunk)
            if not sniffed and head:  # a file shorter than `SNIFF_BYTES`
                _check_head(ext, head)
                await asyncio.to_thread(out.write, head)
        if size == 0:
            raise HTTPException(400, "This file is empty.")
        actual = await asyncio.to_thread(sniff_format, stored_source_path)
        if actual is not None and actual != ext:
            renamed = doc_dir / f"source.{actual}"
            stored_source_path.rename(renamed)
            stored_source_path, ext = renamed, actual
            filename = f"{filename_name(filename).stem or 'upload'}.{ext}"
        if ext == "epub" and not await asyncio.to_thread(_is_valid_epub, stored_source_path):
            raise HTTPException(400, "not a valid EPUB")
        if ext in _UPLOAD_CHECKED and (problem := await asyncio.to_thread(_file_problem, stored_source_path)):
            raise HTTPException(415, problem)
    except (HTTPException, OSError):
        # An OSError is most often a full disk (#243), which the api turns
        # into a 507 saying so (`app/main.py`): no half-written book is kept.
        delete_doc_dir(doc_dir)
        raise
    finally:
        await file.close()

    db: Database = request.app.state.db
    settings = await (
        await db.execute("SELECT library_folder_path, add_opened_files FROM settings WHERE id = 1")
    ).fetchone()
    once = once or (opened and not (settings and settings["add_opened_files"]))
    to_library = library and not once and settings is not None and bool(settings["library_folder_path"])
    # One at a time: the same file sent twice at once is one book, too.
    async with _reuse_lock(request.app):
        if reuse:
            cur = await db.execute(
                "SELECT id FROM documents WHERE deleted_at IS NULL AND status != 'failed' ORDER BY created_at DESC, id"
            )
            doc_ids = [r["id"] for r in await cur.fetchall()]
            existing = await asyncio.to_thread(_same_source, stored_source_path, doc_ids)
            if existing is not None:
                delete_doc_dir(doc_dir)
                if not once:
                    # Only opened before, added now.
                    async with db.transaction() as tx:
                        await tx.execute("UPDATE documents SET ephemeral = 0 WHERE id = ?", (existing,))
                if to_library:
                    async with db.transaction() as tx:
                        await tx.execute("UPDATE documents SET to_library = 1 WHERE id = ? AND library_book_id IS NULL", (existing,))
                    track_background_task(request.app, library_sync.put_added(request.app))
                response.status_code = 200
                row = await fetch_doc_row(db, existing)
                if row["ephemeral"]:
                    track_background_task(request.app, library_sync.book_opened(request.app))
                return row_to_document(row, await starts_at_body(db))

        doc = await create_document_from_source(
            request.app,
            doc_id=doc_id,
            stored_source_path=stored_source_path,
            filename=filename,
            to_library=to_library,
            once=once,
        )
        if once:
            track_background_task(request.app, library_sync.book_opened(request.app))
        return doc


@router.post("/{doc_id}/read-next", status_code=204)
async def read_document_next(doc_id: str, request: Request) -> None:
    """The user opened this book while its text still has to be read: it
    doesn't wait for the other books (see `extraction_pool.read_next`). Does nothing
    for a book that isn't waiting."""
    await fetch_doc_row(request.app.state.db, doc_id)
    read_next(doc_id)


@router.post("/{doc_id}/to-library", response_model=Document, status_code=202)
async def move_to_library(doc_id: str, request: Request) -> Document:
    """An uploaded book becomes a library book: its file is put in the library
    folder in the background (`services/library_add.py`). `library.placed` says
    when, `library.not_placed` that it didn't work (every sync tries again). One kept to listen to once is kept for good from here on. Does
    nothing for a book that is in the folder already; 409 without a folder."""
    db: Database = request.app.state.db
    async with db.transaction() as tx:
        row = await fetch_doc_row(tx, doc_id)
        waiting = row["library_book_id"] is None
        if waiting:
            settings = await (await tx.execute("SELECT library_folder_path FROM settings WHERE id = 1")).fetchone()
            if settings is None or not settings["library_folder_path"]:
                raise HTTPException(409, "no library folder is set; choose one in Settings first")
            await tx.execute("UPDATE documents SET to_library = 1, ephemeral = 0 WHERE id = ?", (doc_id,))
            row = await fetch_doc_row(tx, doc_id)
    if waiting:
        track_background_task(request.app, library_sync.put_added(request.app, asked=doc_id))
    return row_to_document(row, await starts_at_body(db))


@router.post("/{doc_id}/reextract", response_model=Document, status_code=202)
async def reextract_document(doc_id: str, request: Request) -> Document:
    """Re-runs text extraction against a document's already-stored
    source file -- for a doc whose chapters/blocks were
    produced by an older, since-improved `textpipe` and can't otherwise be
    refreshed without delete + re-upload (losing settings/position/cached
    audio). `engine_id`/`voice_id`/`speed`/`skip_*` are untouched (this only
    updates `status`/`title`/`page_count`/`total_words`/`error`, same
    columns `run_extraction` always touches); a `position_sentence_id`
    moves to the same sentence in the new text, or near it if that sentence
    is gone (see `extraction._relocate_position`). Cached audio for chunks whose
    text is unchanged is kept, in every voice: it is renamed along when
    their chunk ids change (see `services/audio_rematch.py`)."""
    db: Database = request.app.state.db
    row = await fetch_doc_row(db, doc_id)
    if row["status"] == "extracting":
        raise HTTPException(409, f"document {doc_id!r} is already extracting")

    doc_dir = get_docs_dir() / doc_id
    try:
        stored_source_path = source_path(doc_dir)
    except FileNotFoundError:
        # A book made from its audio that failed before it had a text.
        recordings = request.app.state.recordings
        recording = await recordings.state(doc_id)
        if recording is None or not recording["error"]:
            raise HTTPException(404, f"document {doc_id!r} has no stored source file to re-extract") from None
        await recordings.again(doc_id)
        return row_to_document(await fetch_doc_row(db, doc_id), await starts_at_body(db))

    try:
        extracting = await start_reextract(request.app, doc_id, stored_source_path, row["title"])
    except AlreadyExtracting:
        raise HTTPException(409, f"document {doc_id!r} is already extracting") from None

    return row_to_document(extracting, await starts_at_body(db))


@router.get("", response_model=list[Document])
async def list_documents(request: Request) -> list[Document]:
    db: Database = request.app.state.db
    cur = await db.execute(f"SELECT {DOC_COLS} FROM documents d WHERE d.deleted_at IS NULL ORDER BY d.created_at DESC")
    rows = await cur.fetchall()
    sab = await starts_at_body(db)
    return [row_to_document(r, sab) for r in rows]


@router.get("/trash", response_model=list[Document])
async def list_trash(request: Request) -> list[Document]:
    """Registered ahead of `GET /{doc_id}` below -- a path-parameter route
    would otherwise swallow this literal `/trash` segment."""
    db: Database = request.app.state.db
    cur = await db.execute(f"SELECT {DOC_COLS} FROM documents d WHERE d.deleted_at IS NOT NULL ORDER BY d.deleted_at DESC")
    rows = await cur.fetchall()
    sab = await starts_at_body(db)
    return [row_to_document(r, sab) for r in rows]


@router.get("/{doc_id}", response_model=Document)
async def get_document(doc_id: str, request: Request) -> Document:
    db: Database = request.app.state.db
    row = await fetch_doc_row(db, doc_id)
    return row_to_document(row, await starts_at_body(db))


_COVER_MEDIA_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}


@router.get("/{doc_id}/cover")
async def get_document_cover(doc_id: str, request: Request) -> FileResponse:
    """Serves the library-grid cover thumbnail generated at extraction
    time (see `app/services/covers.py`) --
    404 whether the document itself doesn't exist or it simply has no
    cover file (a missing cover is not exceptional, see `Document.
    has_cover`'s docstring in app/models.py).

    `include_deleted` because the Trash view (`GET /api/docs/trash` ->
    `Trash.tsx`) shows cover thumbnails for soft-deleted documents: their
    `cover.*` is still on disk and their `has_cover` still reports True,
    so without this every card in the trash rendered a broken image."""
    db: Database = request.app.state.db
    # 404 if the document itself doesn't exist (a trashed one still does)
    await fetch_doc_row(db, doc_id, include_deleted=True)
    cover_path = find_cover_path(doc_id)
    if cover_path is None:
        raise HTTPException(404, f"document {doc_id!r} has no cover")
    media_type = _COVER_MEDIA_TYPES.get(cover_path.suffix.lstrip(".").lower(), "application/octet-stream")
    return FileResponse(
        cover_path,
        media_type=media_type,
        headers={
            "Cache-Control": "public, max-age=31536000, immutable"
            if "v" in request.query_params
            else "public, max-age=3600"
        },
    )


@router.delete("/{doc_id}", status_code=204)
async def delete_document(doc_id: str, request: Request) -> Response:
    """Soft delete: moves the document to the trash (`deleted_at` set) --
    it disappears from every normal listing/lookup but is recoverable via
    `POST /{doc_id}/restore` until `app/services/trash.py`'s periodic
    purge removes it for real, `TRASH_RETENTION_DAYS` later.

    Except an ephemeral (only opened) document, which is removed for
    good right away -- not keeping it is the whole point."""
    db: Database = request.app.state.db
    row = await fetch_doc_row(db, doc_id)  # 404 if missing or already deleted
    # Stop the document's synthesis work immediately so in-flight jobs will
    # discard their results instead of recreating the directory
    request.app.state.scheduler.stop_document(doc_id)
    await export.cancel_document_exports(db, doc_id)  # #265
    if row["ephemeral"]:
        if await trash.purge_document(db, row):
            await _publish_doc_removed(request, "doc.deleted", doc_id)
            return Response(status_code=204)
        # "Keep this book" got in first: it goes to the trash like any other.
    async with db.transaction() as tx:
        if row["library_book_id"]:
            # Remember the user threw this book out so a sync doesn't
            # re-import it while it's in the trash. A sync still imports
            # another book saved under the name, and the purge drops the
            # entry once the file is dealt with (see schema.sql's comment on
            # library_ignored).
            await tx.execute(
                "INSERT OR REPLACE INTO library_ignored (library_book_id, ignored_at) VALUES (?, ?)",
                (row["library_book_id"], now_iso()),
            )
        await tx.execute("UPDATE documents SET deleted_at = ? WHERE id = ?", (now_iso(), doc_id))
    await _publish_doc_removed(request, "doc.deleted", doc_id)
    return Response(status_code=204)


async def _publish_doc_removed(request: Request, event: str, doc_id: str) -> None:
    """`doc.deleted` / `doc.restored` on the global topic, so every other
    client (the desktop window when the phone trashed a book, a second
    window) drops or re-adds the card -- and stops the book if it is the
    one playing -- without a reload (#264)."""
    await request.app.state.bus.publish(GLOBAL_TOPIC, event, {"doc_id": doc_id})


@router.post("/{doc_id}/restore", response_model=Document)
async def restore_document(doc_id: str, request: Request) -> Document:
    """Undoes `DELETE /{doc_id}` -- only valid while the document is still
    in the trash (not yet purged by `app/services/trash.py`)."""
    db: Database = request.app.state.db
    async with db.transaction() as tx:
        row = await fetch_doc_row(tx, doc_id, include_deleted=True)
        if row["deleted_at"] is None:
            raise HTTPException(400, f"document {doc_id!r} is not deleted")
        await tx.execute("UPDATE documents SET deleted_at = NULL WHERE id = ?", (doc_id,))
        # A phone that synced meanwhile got none of its bookmarks: they count
        # as written now, so the next sync brings them.
        await tx.execute("UPDATE bookmarks SET synced_at = ? WHERE document_id = ?", (bookmarks.now_iso(), doc_id))
        if row["library_book_id"]:
            await tx.execute(
                "DELETE FROM library_ignored WHERE library_book_id = ?", (row["library_book_id"],)
            )
    # delete_document marked it stopped in the scheduler; undo that or every
    # job for it would be discarded.
    request.app.state.scheduler.resume_document(doc_id)
    # Its last part can have landed as it went to the trash.
    await request.app.state.scheduler.complete_if_finished(doc_id)
    voice_making.start_making(request.app, doc_id)
    await request.app.state.editions.restored(doc_id)
    if row["to_library"]:  # read in while it was in the trash
        track_background_task(request.app, library_sync.put_added(request.app))
    doc = row_to_document(await fetch_doc_row(db, doc_id), await starts_at_body(db))
    await _publish_doc_removed(request, "doc.restored", doc_id)
    await request.app.state.bus.publish(REMOTE_TOPIC, "bookmarks.changed", {"doc_id": doc_id})
    return doc


@router.delete("/trash/{doc_id}", response_model=DeletedForGood)
async def delete_document_for_good(doc_id: str, request: Request) -> DeletedForGood:
    """"Delete forever" in the Trash: what the purge does `TRASH_RETENTION_DAYS`
    after a delete (`app/services/trash.py`), now. Only for a book that is in
    the trash; 404 when it is gone already, 409 when it isn't in the trash
    (restored in another window). Can't be undone."""
    db: Database = request.app.state.db
    while True:
        row = await fetch_doc_row(db, doc_id, include_deleted=True)
        if row["deleted_at"] is None:
            raise HTTPException(409, "This book isn't in the Trash any more.")
        if await trash.purge_document(db, row):
            break
        # It changed since it was read: look again.
    await _publish_doc_removed(request, "doc.deleted", doc_id)
    # Its entry only stays when the file couldn't be dealt with.
    left = row["library_book_id"] and await (
        await db.execute("SELECT 1 FROM library_ignored WHERE library_book_id = ?", (row["library_book_id"],))
    ).fetchone()
    return DeletedForGood(file_left=row["library_book_id"] if left else None)


@router.get("/{doc_id}/text")
async def get_document_text(doc_id: str, request: Request) -> Response:
    db: Database = request.app.state.db
    row = await fetch_doc_row(db, doc_id)
    text_path = get_docs_dir() / doc_id / "text.json"
    if not text_path.exists():
        raise HTTPException(409, f"document {doc_id!r} is not ready yet (status={row['status']!r})")
    # After the answer: the book must open also when nothing can be written.
    after = BackgroundTask(_note_opened, db, doc_id) if row["ephemeral"] else None
    return Response(content=text_path.read_bytes(), media_type="application/json", background=after)


async def _note_opened(db: Database, doc_id: str) -> None:
    """A book that was only opened isn't abandoned while it still is now and
    then, also when they stay where they were (`services/trash.py`)."""
    try:
        async with db.transaction() as tx:
            await tx.execute("UPDATE documents SET opened_at = ? WHERE id = ?", (now_iso(), doc_id))
    except Exception:
        _log.warning("could not note that %r was opened", doc_id, exc_info=True)


_SOURCE_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".epub": "application/epub+zip",
    ".mobi": "application/x-mobipocket-ebook",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


@router.get("/{doc_id}/source", response_class=FileResponse)
async def get_document_source(doc_id: str, request: Request) -> FileResponse:
    """The file the book was made from, for the reader's page view.
    `FileResponse` answers range requests, so only the part of a big PDF
    that is being looked at has to be read."""
    db: Database = request.app.state.db
    row = await fetch_doc_row(db, doc_id)
    try:
        path = source_path(get_docs_dir() / row["id"])
    except FileNotFoundError:
        raise HTTPException(404, f"document {doc_id!r} has no source file") from None
    return FileResponse(
        path,
        media_type=_SOURCE_MEDIA_TYPES[path.suffix],
        headers={
            "Cache-Control": "private, max-age=3600",
            # Keeps `GZipMiddleware` off it: a compressed answer has no
            # length, and byte ranges of it mean nothing.
            "Content-Encoding": "identity",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{doc_id}/positions", response_model=SentencePositions)
async def get_document_positions(doc_id: str, request: Request) -> Response:
    """Where each sentence of a PDF stands on its pages (ADR 40). Both
    fields are empty when that isn't known: an e-book, a book whose text was
    extracted before positions were kept, or one that isn't finished."""
    db: Database = request.app.state.db
    row = await fetch_doc_row(db, doc_id)
    path = get_docs_dir() / row["id"] / "positions.json"
    try:
        content = await asyncio.to_thread(path.read_bytes)
    except FileNotFoundError:
        content = SentencePositions().model_dump_json().encode()
    return Response(content=content, media_type="application/json")


@router.get("/{doc_id}/images/{name}")
async def get_document_image(doc_id: str, name: str, request: Request) -> Response:
    """Serves one embedded-image file written by extraction under
    `data/docs/<id>/images/` (see `textpipe.pipeline._finalize_images` /
    `services/extraction.py`'s `assets_dir` wiring) -- `Block.image_path`
    (e.g. `"images/ab12cd34ef56.jpg"`) names the same file this endpoint
    serves; the web client only ever needs the basename (see
    `apps/web/src/api/client.ts::docImageUrl`).

    `name` is content-hash-named and never contains a path separator (see
    `_finalize_images`), but it still comes from the URL -- reject
    anything that isn't a bare filename before joining it onto the doc's
    images dir, rather than trusting that invariant alone. Long cache
    headers are safe because the name IS the content hash: the same name
    can never later resolve to different bytes.
    """
    db: Database = request.app.state.db
    await fetch_doc_row(db, doc_id)  # 404 if the document itself doesn't exist
    if not name or "/" in name or "\\" in name or "\0" in name or name in (".", ".."):
        raise HTTPException(400, "invalid image name")
    images_dir = get_docs_dir() / doc_id / "images"
    image_path = images_dir / name
    try:
        if images_dir.resolve() not in image_path.resolve().parents:
            raise HTTPException(400, "invalid image name")
    except OSError:
        raise HTTPException(404, "image not found") from None
    if not image_path.is_file():
        raise HTTPException(404, "image not found")
    return FileResponse(
        image_path,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@router.get("/{doc_id}/chunks", response_model=ChunksResponse)
async def get_document_chunks(doc_id: str, request: Request) -> ChunksResponse:
    db: Database = request.app.state.db
    row = await fetch_doc_row(db, doc_id)
    try:
        chunks = await chunk_store.load_chunks(doc_id)
    except FileNotFoundError:
        raise HTTPException(409, f"document {doc_id!r} is not ready yet (status={row['status']!r})") from None
    # Base speed, not `row["speed"]`: that's the audio the player fetches
    # (it applies the document's speed itself) and the scheduler produces.
    readiness = await audio_store.readiness_map(
        db, doc_id, chunks, row["engine_id"], row["voice_id"], audio_store.BASE_SPEED
    )
    # Additive `skipped`: the same rule the desktop reader applies
    # (apps/web `isBlockSkipped`) so thin clients (the phone) need neither
    # block kinds nor the global skip_credits setting.
    chunks = await with_skipped(db, doc_id, row, chunks)
    return ChunksResponse(chunks=chunks, readiness=readiness)


@router.patch("/{doc_id}/settings", response_model=Document)
async def update_document_settings(
    doc_id: str, update: DocumentSettingsUpdate, request: Request
) -> Document:
    db: Database = request.app.state.db
    row = await fetch_doc_row(db, doc_id)

    was_learning = bool(row["learning"])
    engines_mgr = request.app.state.engines
    if update.learning and not was_learning and not (update.engine_id or update.voice_id) and row["audio_mode"] != "full":
        # To learn a language you hear it as it is spoken: a book that never
        # got a voice in its language gets one now, if there is one.
        choice = await doc_language.choose_voice(db, engines_mgr, doc_id, doc_language.effective(row))
        if choice is not None:
            update = update.model_copy(update={"engine_id": choice.engine_id, "voice_id": choice.voice_id})
    target_engine_id = update.engine_id if update.engine_id is not None else row["engine_id"]

    if update.engine_id is not None and update.engine_id not in (*engines_mgr.configs, RECORDING):
        raise HTTPException(400, unknown_engine(update.engine_id))

    if target_engine_id == RECORDING and (update.engine_id or update.voice_id):
        recording = await request.app.state.recordings.state(doc_id)
        if recording is None or recording["voice_id"] != (update.voice_id or row["voice_id"]):
            raise HTTPException(400, "this book has no such recording")
    elif update.voice_id is not None:
        if not target_engine_id:
            raise HTTPException(400, "cannot set voice_id without an engine_id")
        try:
            voices = await engines_mgr.voices(target_engine_id)
        except KeyError:
            raise HTTPException(400, unknown_engine(target_engine_id)) from None
        if voices and not any(v["id"] == update.voice_id for v in voices):
            raise HTTPException(400, f"unknown voice {update.voice_id!r} for engine {target_engine_id!r}")

    if update.ephemeral:
        # One-way: "Keep this book" only. Marking a kept book listen-only
        # would let the next close hard-delete it, bypassing the trash.
        raise HTTPException(400, "a kept document can't be made listen-only")

    fields: dict[str, object] = {}
    for name in (
        "engine_id",
        "voice_id",
        "skip_captions",
        "skip_footnotes",
        "skip_tables",
        "skip_front_matter",
        "skip_references",
        "finished",
        "learning",
        "ephemeral",
    ):
        value = getattr(update, name)
        if value is not None:
            fields[name] = int(value) if isinstance(value, bool) else value
    if update.speed is not None:
        # Range (0.5-3.5) is validated by DocumentSettingsUpdate's Field
        # constraint (422 outside it); quantized to 0.05 here -- cached audio
        # is keyed by this rendered string (`audio_store.speed_key`), so
        # every write path must agree on the same rounding.
        fields["speed"] = round(update.speed * 20) / 20

    queued = update.background_synthesis
    revoiced = added = False
    async with mixed_voices.lock(request.app):
        # Read again: another voice change may just have finished.
        row = await fetch_doc_row(db, doc_id)
        old_voice = (row["engine_id"], row["voice_id"])
        new_voice = (update.engine_id or old_voice[0], update.voice_id or old_voice[1])
        at = {"chunk_id": update.from_chunk_id, "sentence_id": row["position_sentence_id"]}
        moves = new_voice != old_voice and all(old_voice) and all(new_voice)
        if moves:
            audio_locations.check_not_away(doc_id)  # the parts to keep can't be seen
            await mixed_voices.change_voice(request.app, doc_id, old_voice, new_voice, **at)
            if new_voice[0] == RECORDING:
                await asyncio.to_thread(remember_voice, get_docs_dir() / doc_id, old_voice)
        try:
            async with db.transaction() as tx:
                row = await fetch_doc_row(tx, doc_id)
                if fields:
                    set_clause = ", ".join(f"{k} = ?" for k in fields)
                    await tx.execute(f"UPDATE documents SET {set_clause} WHERE id = ?", (*fields.values(), doc_id))
                if update.finished is not None:
                    # Listening stats: remember *when* it flipped on (keeping an
                    # earlier date), or forget it when it flips off.
                    await tx.execute(
                        "UPDATE documents SET finished_at = "
                        + ("COALESCE(finished_at, ?)" if update.finished else "NULL")
                        + " WHERE id = ?",
                        ((now_iso(), doc_id) if update.finished else (doc_id,)),
                    )
                    if update.finished:
                        await next_books.finished_tx(tx, doc_id)
                    else:
                        # Read to the end counts as finished by itself.
                        await tx.execute(
                            "UPDATE documents SET reading_progress = 0.98 WHERE id = ? AND reading_progress >= 0.99", (doc_id,)
                        )
                # `background_synthesis` is NOT a bare column write like the fields
                # above -- it must also keep `queue_position` in step (the invariant
                # `app/services/generation.py` owns) and its flip is a queue mutation,
                # not just a document setting, so it publishes `generation.queue` too.
                voice_changed = ("engine_id" in fields and fields["engine_id"] != row["engine_id"]) or (
                    "voice_id" in fields and fields["voice_id"] != row["voice_id"]
                )
                if queued:
                    added = await generation.enqueue_tx(tx, doc_id)
                elif queued is not None:
                    await generation.dequeue_tx(tx, doc_id)
                # A downloaded book stays downloaded in its new voice: re-download it,
                # and the old voice's audio goes once that's complete (`revoice`). An
                # explicit `background_synthesis` in the same request wins.
                elif voice_changed and row["audio_mode"] == "full":
                    added = await generation.revoice_tx(tx, doc_id)
                    revoiced = True
        except BaseException:
            if moves:  # not saved (it just went to the trash, say): the audio goes back too
                await mixed_voices.change_voice(request.app, doc_id, new_voice, old_voice, **at)
            raise

    if queued is not None:
        if added:
            request.app.state.scheduler.retarget(doc_id)
            await request.app.state.scheduler.complete_if_finished(doc_id)  # see `generation.enqueue`
        await generation.refresh_and_publish(request.app)
    elif revoiced:
        await generation.after_revoice(request.app, doc_id, added)

    row = await fetch_doc_row(db, doc_id)
    doc = row_to_document(row, await starts_at_body(db))
    if was_learning != doc.learning:
        # The phone can add a book to Learning too, with the computer's window open.
        # And the other way round: the phone may have the book open.
        for topic in (GLOBAL_TOPIC, REMOTE_TOPIC):
            await request.app.state.bus.publish(
                topic,
                "doc.learning",
                {"doc_id": doc_id, "learning": doc.learning, "engine_id": doc.engine_id, "voice_id": doc.voice_id},
            )
    await _tell_window(request)

    if doc.engine_id:
        # Acquiring a (possibly cold) engine can take a while (first-run
        # download, MIOpen warm-up) — don't block the PATCH response on it;
        # the frontend watches `engine.status` for load progress instead.
        track_acquire(request, doc.engine_id)
        scheduler = request.app.state.scheduler
        scheduler.touch(doc_id)
        scheduler.retarget(doc_id)

    return doc


@router.patch("/{doc_id}/details", response_model=Document)
async def update_document_details(doc_id: str, update: DocumentDetailsUpdate, request: Request) -> Document:
    """"Edit details": title, author, series, series index, language. Stored
    as overrides so a re-extract never undoes them. 409 for a new language
    while the book is being extracted (its text is about to be replaced)."""
    db: Database = request.app.state.db
    row = await fetch_doc_row(db, doc_id)
    fields = {k: getattr(update, k) for k in update.model_fields_set}
    if "title" in fields and not (fields["title"] or "").strip():
        raise HTTPException(400, "title can't be empty")
    new_language = _language_choice(fields.pop("language")) if "language" in fields else row["language_override"]
    if new_language != row["language_override"] and row["status"] == "extracting":
        raise HTTPException(409, "the book is still being read: change its language when that is done")
    if new_language != row["language_override"]:
        audio_locations.check_not_away(doc_id)  # some of its audio goes
    await book_details.apply_details(db, doc_id, fields)
    if row["library_book_id"] and "title" in fields:
        library_sync.tidy_soon(request.app)  # its file is named after it
    if "language" in update.model_fields_set:
        try:
            changed = await doc_language.set_override(db, get_docs_dir() / doc_id, doc_id, new_language)
        except doc_language.BeingRead:  # since the check above
            raise HTTPException(409, "the book is still being read: change its language when that is done") from None
        await doc_language.follow_change(request.app, doc_id, changed)
    await _tell_window(request)
    row = await fetch_doc_row(db, doc_id)
    return row_to_document(row, await starts_at_body(db))


async def _tell_window(request: Request) -> None:
    """After a book was changed with the `kotoba` command (ADR 55) or on the
    phone: an open window fetches its books again. The window's own changes
    don't need it, and it would undo one it is showing already but hasn't sent yet."""
    if request.headers.get("x-kotoba-client") == "cli" or request.headers.get("x-kotoba-device-id"):
        await request.app.state.bus.publish(GLOBAL_TOPIC, "settings.changed", {"reason": "books"})


def _language_choice(value: str | None) -> str | None:
    """The tag to store for a language typed or picked; None = automatic."""
    from textpipe.language import normalize_language_tag

    if not (value or "").strip():
        return None
    tag = normalize_language_tag(value)
    if tag is None:
        raise HTTPException(400, f"unknown language {value!r}")
    return tag


@router.get("/{doc_id}/language-impact", response_model=LanguageImpact)
async def language_impact(doc_id: str, request: Request, language: str | None = None) -> LanguageImpact:
    """How much audio choosing `language` (left out = automatic) would
    change, for "Edit details" to say so before saving."""
    row = await fetch_doc_row(request.app.state.db, doc_id)
    return await doc_language.impact(row, get_docs_dir() / doc_id, _language_choice(language))


@router.post("/{doc_id}/audio-mode", response_model=Document)
async def set_audio_mode(doc_id: str, body: AudioModeUpdate, request: Request) -> Document:
    """Per-book audio mode (ADR 0033): stream | save | full. 'full' puts the
    book in the generation queue, the others take it out. 422 on any other
    value."""
    db: Database = request.app.state.db
    await fetch_doc_row(db, doc_id)
    await generation.set_audio_mode(request.app, doc_id, body.mode)
    await generation.refresh_and_publish(request.app)
    return row_to_document(await fetch_doc_row(db, doc_id), await starts_at_body(db))


@router.put("/{doc_id}/position", response_model=Document)
async def update_document_position(
    doc_id: str, update: PositionUpdate, request: Request
) -> Document:
    async with _position_lock(request.app):
        return await _update_position(doc_id, update, request)


def _position_payload(doc: Document) -> dict:
    return {
        "doc_id": doc.id,
        "position_sentence_id": doc.position_sentence_id,
        "position_offset_s": doc.position_offset_s,
        "reading_progress": doc.reading_progress,
        "finished": doc.finished,
        "last_active_at": doc.last_active_at,
    }


async def _update_position(doc_id: str, update: PositionUpdate, request: Request) -> Document:
    db: Database = request.app.state.db
    before = await fetch_doc_row(db, doc_id)
    active = before["last_active_at"]
    at = now_iso()
    then = datetime.datetime.fromisoformat(at) - datetime.timedelta(seconds=update.age_s or 0)
    device_id = request.headers.get("x-kotoba-device-id") or None
    # A phone app that was started again counts as another sender: its clock
    # can have been corrected in between.
    sender = f"{device_id}/{update.client or ''}" if device_id else update.client
    # Who set the place there is, and when by their clock: {doc id: (sender, at_ms, last_active_at)}.
    setters: dict[str, tuple[str, int, str]] = request.app.state.__dict__.setdefault("position_setters", {})
    by, at_ms, since = setters.get(doc_id, (None, 0, None))
    late = (update.age_s or 0) > LATE_S
    last = datetime.datetime.fromisoformat(active) if active else None
    older = late and last is not None and last > then
    if sender and update.at_ms is not None and by == sender and since == active and last:
        # Both from this phone or window. One of them can have been on its way for so
        # long that it looks the newer one: go by its own clock, unless
        # that was set back.
        before_last_s = (at_ms - update.at_ms) / 1000
        if before_last_s <= 0:
            older = False
        elif (then - last).total_seconds() + before_last_s < HELD_UP_S:
            older = True
        if late:
            at = max(then, last).isoformat()
    elif late:
        at = then.isoformat()
    bus = request.app.state.bus
    if older:
        doc = row_to_document(before, await starts_at_body(db))
        if not device_id and (doc.position_sentence_id, doc.position_offset_s) == (update.position_sentence_id, update.position_offset_s):
            # Saved before, but its answer got lost: the window waits for this
            # echo before it listens to the phone again.
            await bus.publish(GLOBAL_TOPIC, "doc.position", _position_payload(doc))
        return doc
    if sender and update.at_ms is not None:
        setters[doc_id] = (sender, update.at_ms, at)
    else:
        setters.pop(doc_id, None)
    await _write_position(db, doc_id, before, update.position_sentence_id, update.position_offset_s, at)
    row = await fetch_doc_row(db, doc_id)
    doc = row_to_document(row, await starts_at_body(db))
    payload = _position_payload(doc)
    # Lets every other client (the desktop library card's "N% read" when the
    # phone companion pushes a position) patch this doc without a refetch.
    await bus.publish(GLOBAL_TOPIC, "doc.position", payload)
    # And live to the phones' open `GET /api/phone/remote` streams, so the
    # phone's Continue card follows the computer's place (#246). `device_id`
    # (set by the desktop proxy, null from the desktop itself) lets a phone
    # skip its own pushes.
    await bus.publish(REMOTE_TOPIC, "doc.position", {**payload, "device_id": device_id})
    return doc


async def _write_position(
    db: Database, doc_id: str, row, sentence_id: str | None, offset_s: float, at: str
) -> None:
    """The one place a position is written from a request: keeps
    `reading_progress` in step with `position_sentence_id` (see
    `services/reading_progress.py`)."""
    fraction = reading_progress.fraction_for_sentence(get_docs_dir() / doc_id, sentence_id)
    if fraction is not None and await asyncio.to_thread(
        reading_progress.is_last_read, get_docs_dir() / doc_id, sentence_id, await skip_kinds(db, row)
    ):
        fraction = 1.0
    async with db.transaction() as tx:
        await tx.execute(
            "UPDATE documents SET position_sentence_id = ?, position_offset_s = ?, "
            "reading_progress = COALESCE(?, reading_progress), last_active_at = ? WHERE id = ?",
            (sentence_id, offset_s, fraction, at, doc_id),
        )
