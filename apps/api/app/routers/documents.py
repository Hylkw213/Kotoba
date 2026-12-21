"""`/api/docs` — upload, list, fetch, delete, settings/position, text/chunks.

Extraction itself lives in `app/services/extraction.py`; this router just
validates the upload, writes `source.<format>` (see
`extraction.source_path` for how call sites find it again), inserts the
`documents` row, and kicks off extraction as a background task.
"""

from __future__ import annotations

import asyncio
import datetime
import filecmp
import json
import uuid
import zipfile
from pathlib import Path
from typing import cast

import aiosqlite
from fastapi import APIRouter, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response

from app.config import get_docs_dir, get_max_upload_bytes
from app.db import Database, Reads
from app.models import (
    DocumentFormat,
    AudioModeUpdate,
    ChunksResponse,
    Document,
    DocumentDetailsUpdate,
    DocumentSettingsUpdate,
    LanguageImpact,
    PositionUpdate,
    SentencePositions,
)
from app.services import book_details
from app.services import audio_store, chunk_store, doc_language, early_text, generation, mixed_voices, reading_progress
from app.services.background import track_acquire, track_background, track_background_task
from app.services.events import GLOBAL_TOPIC
from app.services.extraction import delete_doc_dir, filename_name, read_next, run_extraction, source_extension, source_path, title_from_filename

router = APIRouter(prefix="/api/docs", tags=["documents"])

UPLOAD_CHUNK_BYTES = 1024 * 1024


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


# Per format: where its magic bytes are, and what they say. A PDF starts with
# "%PDF-", an EPUB (a zip) with "PK\x03\x04"; a MOBI is a Palm database whose
# type and creator follow a 60-byte header.
_UPLOAD_MAGIC = {"pdf": (0, b"%PDF-"), "epub": (0, b"PK\x03\x04"), "mobi": (60, b"BOOKMOBI")}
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


def _format_from_filename(filename: str) -> DocumentFormat:
    """Derived from the stored filename's extension rather than a DB column
    -- cheap, and the extension is exactly what decided which `source.<ext>`
    was written at upload time (see `upload_document`)."""
    ext = source_extension(filename)
    return cast(DocumentFormat, ext) if ext in _UPLOAD_FORMATS else "pdf"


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


def _find_cover_path(doc_id: str) -> Path | None:
    """The doc's `cover.<ext>` file, if `app/services/extraction.py`'s
    cover generation (or its `backfill_covers` migration) has produced one
    -- purely a filesystem fact, no DB column (see `Document.has_cover`'s
    docstring in app/models.py). At most one `cover.*` ever exists per doc
    (`_generate_cover` removes any stale one before writing a new one), so
    the first glob match is authoritative."""
    return next(iter((get_docs_dir() / doc_id).glob("cover.*")), None)


def _cover_version(cover: Path | None) -> int | None:
    """The cover file's mtime in integer milliseconds (None: no cover).
    Clients put it in `?v=` so a cover URL is immutable."""
    if cover is None:
        return None
    try:
        return int(cover.stat().st_mtime * 1000)
    except OSError:
        return None


def _text_version(doc_id: str) -> int | None:
    """`text.json`'s mtime in integer milliseconds (None: no text yet)."""
    try:
        return int((get_docs_dir() / doc_id / "text.json").stat().st_mtime * 1000)
    except OSError:
        return None


async def _start_at_body(db: Reads) -> bool:
    cur = await db.execute("SELECT start_at_body FROM settings WHERE id = 1")
    row = await cur.fetchone()
    return True if row is None else bool(row["start_at_body"])


# `SELECT *` plus the live bookmark count (`Document.bookmark_count`).
_DOC_COLS = (
    "d.*, (SELECT COUNT(*) FROM bookmarks b WHERE b.document_id = d.id "
    "AND b.deleted_at IS NULL) AS bookmark_count, "
    "(SELECT group_concat(ci.collection_id) FROM collection_items ci WHERE ci.document_id = d.id) "
    "AS collection_ids_csv"
)


def _split_ids(csv: str | None) -> list[str]:
    return csv.split(",") if csv else []


def _row_to_document(row: aiosqlite.Row, start_at_body: bool = True) -> Document:
    cover = _find_cover_path(row["id"])
    details = book_details.effective(row)
    return Document(
        id=row["id"],
        title=row["title"],
        filename=row["filename"],
        format=_format_from_filename(row["filename"]),
        page_count=row["page_count"],
        status=row["status"],
        readable=row["status"] == "ready" or early_text.is_open(row["id"]),
        error=row["error"],
        created_at=row["created_at"],
        engine_id=row["engine_id"],
        voice_id=row["voice_id"],
        speed=row["speed"],
        skip_captions=bool(row["skip_captions"]),
        skip_footnotes=bool(row["skip_footnotes"]),
        skip_tables=bool(row["skip_tables"]),
        skip_front_matter=bool(row["skip_front_matter"]),
        skip_references=bool(row["skip_references"]),
        position_sentence_id=row["position_sentence_id"],
        position_offset_s=row["position_offset_s"],
        start_sentence_id=row["body_start_sentence_id"] if start_at_body else None,
        start_chapter_id=row["body_start_chapter_id"] if start_at_body else None,
        last_active_at=row["last_active_at"],
        total_words=row["total_words"],
        language=doc_language.effective(row),
        detected_language=row["language"],
        language_override=row["language_override"],
        library_book_id=row["library_book_id"],
        background_synthesis=bool(row["background_synthesis"]),
        has_cover=cover is not None,
        cover_version=_cover_version(cover),
        text_version=_text_version(row["id"]),
        reading_progress=row["reading_progress"],
        finished=bool(row["finished"]),
        deleted_at=row["deleted_at"],
        ephemeral=bool(row["ephemeral"]),
        audio_mode=row["audio_mode"],
        prepared_at=row["prepared_at"],
        bookmark_count=row["bookmark_count"] if "bookmark_count" in row.keys() else 0,
        collection_ids=_split_ids(row["collection_ids_csv"] if "collection_ids_csv" in row.keys() else None),
        extract_stage=row["extract_stage"],
        extract_pct=row["extract_pct"],
        **details,
    )


async def _fetch_doc_row(
    db: Reads, doc_id: str, *, include_deleted: bool = False
) -> aiosqlite.Row:
    """404s for a doc that doesn't exist -- and, unless `include_deleted`
    (only the delete/restore endpoints below pass it), also 404s for one
    that's currently in the trash (`deleted_at` set), so every other
    endpoint treats a soft-deleted document as gone, same as before it
    had a recycle bin at all."""
    cur = await db.execute(f"SELECT {_DOC_COLS} FROM documents d WHERE d.id = ?", (doc_id,))
    row = await cur.fetchone()
    if row is None or (row["deleted_at"] is not None and not include_deleted):
        raise HTTPException(404, f"document {doc_id!r} not found")
    return row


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
    request: Request, response: Response, file: UploadFile = File(...), reuse: bool = False
) -> Document:
    """`reuse=true` ("Open with > Kotoba", `apps/desktop/src/openfiles.js`):
    if a book that isn't in the Trash was made from this very file, answer
    200 with that book instead of adding a copy."""
    filename = file.filename or "upload.pdf"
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
    # Sniff the magic bytes before writing anything. The first chunk can be
    # too short to hold them, so hold bytes back until there are enough.
    magic_at, magic = _UPLOAD_MAGIC.get(ext, (0, b""))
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
                    found = head[magic_at : magic_at + len(magic)]
                    if len(found) < len(magic) and magic.startswith(found):
                        continue  # still a possible prefix; keep accumulating
                    if found != magic:
                        raise HTTPException(415, f"not a valid {ext.upper()}")
                    sniffed = True
                    chunk, head = head, b""
                await asyncio.to_thread(out.write, chunk)
        if size == 0:
            raise HTTPException(400, "empty file")
        if not sniffed:
            raise HTTPException(415, f"not a valid {ext.upper()}")
        if ext == "epub" and not await asyncio.to_thread(_is_valid_epub, stored_source_path):
            raise HTTPException(400, "not a valid EPUB")
        if ext in _UPLOAD_CHECKED and (problem := await asyncio.to_thread(_file_problem, stored_source_path)):
            raise HTTPException(415, problem)
    except HTTPException:
        delete_doc_dir(doc_dir)
        raise
    finally:
        await file.close()

    if reuse:
        db: Database = request.app.state.db
        cur = await db.execute(
            "SELECT id FROM documents WHERE deleted_at IS NULL ORDER BY created_at DESC, id"
        )
        doc_ids = [r["id"] for r in await cur.fetchall()]
        existing = await asyncio.to_thread(_same_source, stored_source_path, doc_ids)
        if existing is not None:
            delete_doc_dir(doc_dir)
            response.status_code = 200
            return _row_to_document(await _fetch_doc_row(db, existing), await _start_at_body(db))

    return await create_document_from_source(
        request.app,
        doc_id=doc_id,
        doc_dir=doc_dir,
        stored_source_path=stored_source_path,
        filename=filename,
    )


async def create_document_from_source(
    app: FastAPI,
    *,
    doc_id: str,
    doc_dir: Path,
    stored_source_path: Path,
    filename: str,
    library_book_id: str | None = None,
) -> Document:
    """Shared tail of "I already have a source file written to disk at
    `stored_source_path` (`doc_dir / 'source.<ext>'`), now make it a
    `documents` row and kick off extraction" -- used by `upload_document`
    above (after it finishes streaming+validating the uploaded file) and by
    `services/library_sync.py`'s sync (after it copies a file straight off
    the scanned library folder; no need to re-validate a file that's
    already sitting on disk there). Looks up the `settings` (id=1)
    defaults, INSERTs the `documents` row, and fires `run_extraction` as a
    background task -- exactly what `upload_document` always did.

    Takes `app` rather than `Request` so a caller with no request of its
    own (the library sync's startup background task, see `app/main.py`'s
    lifespan) can call this too -- everything this function needs
    (`app.state.db`/`bus`/`background_tasks`) is reachable the same way
    either kind of caller reaches it (`request.app` for a request handler).
    """
    title = title_from_filename(filename)
    now = _now_iso()
    db: Database = app.state.db

    # New documents start with the app-level defaults (`settings`, id=1 —
    # see `routers/settings.py`) instead of null engine_id/voice_id, so a
    # freshly uploaded doc is playable immediately rather than showing
    # "Choose engine" until the user picks one. Existing documents are
    # never touched when these defaults change later.
    async with db.transaction() as tx:
        settings_cur = await tx.execute("SELECT * FROM settings WHERE id = 1")
        settings_row = await settings_cur.fetchone()
        if settings_row is None:
            defaults = {
                "engine_id": "kokoro",
                "voice_id": "af_heart",
                "speed": 1.0,
                "skip_captions": 0,
                "skip_footnotes": 0,
                "skip_tables": 0,
                "skip_front_matter": 1,
                "skip_references": 1,
                "ephemeral": 0,
            }
        else:
            defaults = {
                "engine_id": settings_row["default_engine_id"],
                "voice_id": settings_row["default_voice_id"],
                "speed": settings_row["default_speed"],
                "skip_captions": settings_row["default_skip_captions"],
                "skip_footnotes": settings_row["default_skip_footnotes"],
                "skip_tables": settings_row["default_skip_tables"],
                "skip_front_matter": settings_row["default_skip_front_matter"],
                "skip_references": settings_row["default_skip_references"],
                # "Listen only" is for books you upload to hear once -- a
                # library import is by definition one you keep on disk.
                "ephemeral": 0 if library_book_id else settings_row["default_ephemeral"],
            }

        await tx.execute(
            """
            INSERT INTO documents
                (id, title, filename, status, created_at, engine_id, voice_id, speed,
                 skip_captions, skip_footnotes, skip_tables, skip_front_matter, skip_references,
                 library_book_id, ephemeral)
            VALUES (?, ?, ?, 'uploaded', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                doc_id,
                title,
                filename,
                now,
                defaults["engine_id"],
                defaults["voice_id"],
                defaults["speed"],
                defaults["skip_captions"],
                defaults["skip_footnotes"],
                defaults["skip_tables"],
                defaults["skip_front_matter"],
                defaults["skip_references"],
                library_book_id,
                defaults["ephemeral"],
            ),
        )
        # Read here: once the task has started it may be further along.
        row = await _fetch_doc_row(tx, doc_id)

    track_background_task(
        app,
        run_extraction(
            db=db,
            bus=app.state.bus,
            doc_id=doc_id,
            doc_dir=doc_dir,
            source_file_path=stored_source_path,
            opts_dict={"fallback_title": title},
            engines=getattr(app.state, "engines", None),
            scheduler=getattr(app.state, "scheduler", None),
        ),
    )

    return _row_to_document(row, await _start_at_body(db))


async def requeue_interrupted_extractions(app: FastAPI) -> int:
    """Startup repair: every document still `uploaded`/`extracting` when
    the api last stopped (a restart mid-way through a big library import,
    say) would otherwise sit at "extracting" forever -- the in-flight
    `run_extraction` tasks died with the old process and nothing recreated
    them. Re-queues each one through the normal `run_extraction` path
    (same admission gate as fresh uploads, so a restart with 50 queued
    books doesn't start 50 extractions at once). A doc whose stored source
    file is missing is marked `failed` instead. Returns how many were
    re-queued."""
    db: Database = app.state.db
    cur = await db.execute(
        "SELECT id, title FROM documents WHERE status IN ('uploaded', 'extracting') ORDER BY created_at, id"
    )
    sources: list[tuple[aiosqlite.Row, Path]] = []
    missing: list[str] = []
    for row in await cur.fetchall():
        try:
            sources.append((row, source_path(get_docs_dir() / row["id"])))
        except FileNotFoundError:
            missing.append(row["id"])
    async with db.transaction() as tx:
        await tx.executemany(
            "UPDATE documents SET status = 'failed', error = ?, extract_stage = NULL, "
            "extract_pct = NULL WHERE id = ?",
            [("Extraction was interrupted and the stored source file is missing", i) for i in missing],
        )
        # Back to `uploaded` ("queued" in the UI) until the gate admits it,
        # so the badge reflects reality rather than a stale "extracting" --
        # and clear any extract_stage/pct left over from before the
        # restart, so a doc sitting `uploaded` never carries a stale stage
        # (harmless today, since the UI only reads these while `status ==
        # "extracting"`, but `run_extraction` resets them to "starting"/
        # NULL on admission anyway -- this just keeps the row honest in
        # the meantime).
        await tx.executemany(
            "UPDATE documents SET status = 'uploaded', extract_stage = NULL, extract_pct = NULL WHERE id = ?",
            [(row["id"],) for row, _ in sources],
        )
    for row, stored_source_path in sources:
        track_background_task(
            app,
            run_extraction(
                db=db,
                bus=app.state.bus,
                doc_id=row["id"],
                doc_dir=get_docs_dir() / row["id"],
                source_file_path=stored_source_path,
                opts_dict={"fallback_title": row["title"]},
                engines=getattr(app.state, "engines", None),
                scheduler=getattr(app.state, "scheduler", None),
            ),
        )
    return len(sources)


async def _reextract_and_resume(
    *,
    db: Database,
    bus,
    doc_id: str,
    doc_dir: Path,
    source_file_path: Path,
    fallback_title: str,
    scheduler,
) -> None:
    """Background-task body for `POST /{id}/reextract`: runs the normal
    `run_extraction` (same worker-pool path as upload -- flips status
    `extracting -> ready`/`failed`, rewrites `text.json`/`chunks.json`
    atomically, moves `position_sentence_id` along with its sentence, see
    `services/extraction.py`), then always resumes the scheduler
    regardless of outcome (`scheduler.stop_document(doc_id)` was called
    synchronously in the request handler below, before this task was even
    scheduled, so in-flight synthesis can't race the rewrite) -- a
    `finally` rather than only the success path, so a worker crash doesn't
    leave the document's synthesis permanently stuck as "deleted"."""
    try:
        await run_extraction(
            db=db,
            bus=bus,
            doc_id=doc_id,
            doc_dir=doc_dir,
            source_file_path=source_file_path,
            opts_dict={"fallback_title": fallback_title},
        )
    finally:
        scheduler.resume_document(doc_id)


@router.post("/{doc_id}/read-next", status_code=204)
async def read_document_next(doc_id: str, request: Request) -> None:
    """The user opened this book while its text still has to be read: it
    doesn't wait for the other books (see `extraction.read_next`). Does nothing
    for a book that isn't waiting."""
    await _fetch_doc_row(request.app.state.db, doc_id)
    read_next(doc_id)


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
    row = await _fetch_doc_row(db, doc_id)
    if row["status"] == "extracting":
        raise HTTPException(409, f"document {doc_id!r} is already extracting")

    doc_dir = get_docs_dir() / doc_id
    try:
        stored_source_path = source_path(doc_dir)
    except FileNotFoundError:
        raise HTTPException(404, f"document {doc_id!r} has no stored source file to re-extract") from None

    scheduler = request.app.state.scheduler
    # Stop any in-flight synthesis for this doc *before* kicking off the
    # background task -- unlike delete, the doc is NOT actually deleted;
    # `_reextract_and_resume` clears this mark in a `finally` once the new
    # text.json/chunks.json are safely in place (or extraction fails).
    scheduler.stop_document(doc_id)

    # Flip to 'extracting' synchronously (rather than relying on the
    # background task, which also does this inside run_extraction, but only
    # once it's actually scheduled to run) so a second reextract call issued
    # immediately after this one reliably sees 409, and this response's own
    # body already reflects the new status.
    async with db.transaction() as tx:
        if (await _fetch_doc_row(tx, doc_id))["status"] == "extracting":
            raise HTTPException(409, f"document {doc_id!r} is already extracting")
        await tx.execute("UPDATE documents SET status = 'extracting' WHERE id = ?", (doc_id,))
        # Read here: after the task has started it may be `ready` again.
        extracting = await _fetch_doc_row(tx, doc_id)

    track_background(
        request,
        _reextract_and_resume(
            db=db,
            bus=request.app.state.bus,
            doc_id=doc_id,
            doc_dir=doc_dir,
            source_file_path=stored_source_path,
            fallback_title=row["title"],
            scheduler=scheduler,
        ),
    )

    return _row_to_document(extracting, await _start_at_body(db))


@router.get("", response_model=list[Document])
async def list_documents(request: Request) -> list[Document]:
    db: Database = request.app.state.db
    cur = await db.execute(f"SELECT {_DOC_COLS} FROM documents d WHERE d.deleted_at IS NULL ORDER BY d.created_at DESC")
    rows = await cur.fetchall()
    sab = await _start_at_body(db)
    return [_row_to_document(r, sab) for r in rows]


@router.get("/trash", response_model=list[Document])
async def list_trash(request: Request) -> list[Document]:
    """Registered ahead of `GET /{doc_id}` below -- a path-parameter route
    would otherwise swallow this literal `/trash` segment."""
    db: Database = request.app.state.db
    cur = await db.execute(f"SELECT {_DOC_COLS} FROM documents d WHERE d.deleted_at IS NOT NULL ORDER BY d.deleted_at DESC")
    rows = await cur.fetchall()
    sab = await _start_at_body(db)
    return [_row_to_document(r, sab) for r in rows]


@router.get("/{doc_id}", response_model=Document)
async def get_document(doc_id: str, request: Request) -> Document:
    db: Database = request.app.state.db
    row = await _fetch_doc_row(db, doc_id)
    return _row_to_document(row, await _start_at_body(db))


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
    time (see `app/services/extraction.py`'s cover-generation code) --
    404 whether the document itself doesn't exist or it simply has no
    cover file (a missing cover is not exceptional, see `Document.
    has_cover`'s docstring in app/models.py).

    `include_deleted` because the Trash view (`GET /api/docs/trash` ->
    `Trash.tsx`) shows cover thumbnails for soft-deleted documents: their
    `cover.*` is still on disk and their `has_cover` still reports True,
    so without this every card in the trash rendered a broken image."""
    db: Database = request.app.state.db
    # 404 if the document itself doesn't exist (a trashed one still does)
    await _fetch_doc_row(db, doc_id, include_deleted=True)
    cover_path = _find_cover_path(doc_id)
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

    Except an ephemeral ("listen only") document, which is removed for
    good right away -- not keeping it is the whole point."""
    db: Database = request.app.state.db
    row = await _fetch_doc_row(db, doc_id)  # 404 if missing or already deleted
    # Stop the document's synthesis work immediately so in-flight jobs will
    # discard their results instead of recreating the directory
    request.app.state.scheduler.stop_document(doc_id)
    if row["ephemeral"]:
        # Deferred: trash -> library_sync -> this module is an import cycle.
        from app.services import trash

        if await trash.purge_document(db, row):
            return Response(status_code=204)
        # "Keep this book" got in first: it goes to the trash like any other.
    async with db.transaction() as tx:
        if row["library_book_id"]:
            # Remember the user threw this book out so a sync doesn't
            # re-import it while it's in the trash -- and, unlike the trashed
            # document row itself, this is never cleaned up by the purge (see
            # schema.sql's comment on library_ignored), so it stays ignored
            # even after the source file is gone for good.
            await tx.execute(
                "INSERT OR REPLACE INTO library_ignored (library_book_id, ignored_at) VALUES (?, ?)",
                (row["library_book_id"], _now_iso()),
            )
        await tx.execute("UPDATE documents SET deleted_at = ? WHERE id = ?", (_now_iso(), doc_id))
    return Response(status_code=204)


@router.post("/{doc_id}/restore", response_model=Document)
async def restore_document(doc_id: str, request: Request) -> Document:
    """Undoes `DELETE /{doc_id}` -- only valid while the document is still
    in the trash (not yet purged by `app/services/trash.py`)."""
    db: Database = request.app.state.db
    async with db.transaction() as tx:
        row = await _fetch_doc_row(tx, doc_id, include_deleted=True)
        if row["deleted_at"] is None:
            raise HTTPException(400, f"document {doc_id!r} is not deleted")
        await tx.execute("UPDATE documents SET deleted_at = NULL WHERE id = ?", (doc_id,))
        if row["library_book_id"]:
            await tx.execute(
                "DELETE FROM library_ignored WHERE library_book_id = ?", (row["library_book_id"],)
            )
    # delete_document marked it stopped in the scheduler; undo that or every
    # job for it would be discarded.
    request.app.state.scheduler.resume_document(doc_id)
    mixed_voices.start_making(request.app, doc_id)
    return _row_to_document(await _fetch_doc_row(db, doc_id), await _start_at_body(db))


@router.get("/{doc_id}/text")
async def get_document_text(doc_id: str, request: Request) -> Response:
    db: Database = request.app.state.db
    row = await _fetch_doc_row(db, doc_id)
    text_path = get_docs_dir() / doc_id / "text.json"
    if not text_path.exists():
        raise HTTPException(409, f"document {doc_id!r} is not ready yet (status={row['status']!r})")
    return Response(content=text_path.read_bytes(), media_type="application/json")


_SOURCE_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".epub": "application/epub+zip",
    ".mobi": "application/x-mobipocket-ebook",
}


@router.get("/{doc_id}/source", response_class=FileResponse)
async def get_document_source(doc_id: str, request: Request) -> FileResponse:
    """The file the book was made from, for the reader's page view.
    `FileResponse` answers range requests, so only the part of a big PDF
    that is being looked at has to be read."""
    db: Database = request.app.state.db
    row = await _fetch_doc_row(db, doc_id)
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
    row = await _fetch_doc_row(db, doc_id)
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
    await _fetch_doc_row(db, doc_id)  # 404 if the document itself doesn't exist
    if not name or "/" in name or "\\" in name or name in (".", ".."):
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
    row = await _fetch_doc_row(db, doc_id)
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
    chunks = await _with_skipped(db, doc_id, row, chunks)
    return ChunksResponse(chunks=chunks, readiness=readiness)


async def _skip_kinds(db: Database, row) -> dict[str, bool]:
    """Which skippable block kinds this doc leaves out of playback."""
    from app.services.export import read_skip_credits

    return {
        "caption": bool(row["skip_captions"]),
        "footnote": bool(row["skip_footnotes"]),
        "metadata": bool(row["skip_front_matter"]),
        "table": bool(row["skip_tables"]),
        "reference": bool(row["skip_references"]),
        "credit": await read_skip_credits(db),
    }


async def _with_skipped(db: Database, doc_id: str, row, chunks: list[dict]) -> list[dict]:
    by_kind = await _skip_kinds(db, row)
    return await asyncio.to_thread(_with_skipped_sync, doc_id, by_kind, chunks)


def _with_skipped_sync(doc_id: str, by_kind: dict[str, bool], chunks: list[dict]) -> list[dict]:
    """`chunks` with a `skipped` flag each. Reads and parses the whole
    `text.json` (multi-MB for a big book): call off the event loop."""
    text_path = get_docs_dir() / doc_id / "text.json"
    try:
        blocks = json.loads(text_path.read_text(encoding="utf-8")).get("blocks", [])
    except (OSError, ValueError):
        return [{**c, "skipped": False} for c in chunks]
    block_by_id = {b["id"]: b for b in blocks}

    def skipped(c: dict) -> bool:
        b = block_by_id.get(c.get("block_id"))
        return bool(b and b.get("skippable") and by_kind.get(b.get("kind"), False))

    return [{**c, "skipped": skipped(c)} for c in chunks]


@router.patch("/{doc_id}/settings", response_model=Document)
async def update_document_settings(
    doc_id: str, update: DocumentSettingsUpdate, request: Request
) -> Document:
    db: Database = request.app.state.db
    row = await _fetch_doc_row(db, doc_id)

    engines_mgr = request.app.state.engines
    target_engine_id = update.engine_id if update.engine_id is not None else row["engine_id"]

    if update.engine_id is not None and update.engine_id not in engines_mgr.configs:
        raise HTTPException(400, f"unknown engine {update.engine_id!r}")

    if update.voice_id is not None:
        if not target_engine_id:
            raise HTTPException(400, "cannot set voice_id without an engine_id")
        try:
            voices = await engines_mgr.voices(target_engine_id)
        except KeyError:
            raise HTTPException(400, f"unknown engine {target_engine_id!r}") from None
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
        row = await _fetch_doc_row(db, doc_id)
        old_voice = (row["engine_id"], row["voice_id"])
        new_voice = (update.engine_id or old_voice[0], update.voice_id or old_voice[1])
        at = {"chunk_id": update.from_chunk_id, "sentence_id": row["position_sentence_id"]}
        moves = new_voice != old_voice and all(old_voice) and all(new_voice)
        if moves:
            await mixed_voices.change_voice(request.app, doc_id, old_voice, new_voice, **at)
        try:
            async with db.transaction() as tx:
                row = await _fetch_doc_row(tx, doc_id)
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
                        ((_now_iso(), doc_id) if update.finished else (doc_id,)),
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
        await generation.refresh_and_publish(request.app)
    elif revoiced:
        await generation.after_revoice(request.app, doc_id, added)

    row = await _fetch_doc_row(db, doc_id)
    doc = _row_to_document(row, await _start_at_body(db))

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
    row = await _fetch_doc_row(db, doc_id)
    fields = {k: getattr(update, k) for k in update.model_fields_set}
    if "title" in fields and not (fields["title"] or "").strip():
        raise HTTPException(400, "title can't be empty")
    new_language = _language_choice(fields.pop("language")) if "language" in fields else row["language_override"]
    if new_language != row["language_override"] and row["status"] == "extracting":
        raise HTTPException(409, "the book is still being read: change its language when that is done")
    await book_details.apply_details(db, doc_id, fields)
    if new_language != row["language_override"]:
        changed = await doc_language.set_override(db, get_docs_dir() / doc_id, doc_id, new_language)
        if changed and row["audio_mode"] == "full":
            await generation.revoice(request.app, doc_id)  # a downloaded book: make the changed parts again
        elif changed:
            request.app.state.scheduler.retarget(doc_id)
    row = await _fetch_doc_row(db, doc_id)
    return _row_to_document(row, await _start_at_body(db))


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
    row = await _fetch_doc_row(request.app.state.db, doc_id)
    return await doc_language.impact(row, get_docs_dir() / doc_id, _language_choice(language))


@router.post("/{doc_id}/audio-mode", response_model=Document)
async def set_audio_mode(doc_id: str, body: AudioModeUpdate, request: Request) -> Document:
    """Per-book audio mode (ADR 0033): stream | save | full. 'full' puts the
    book in the generation queue, the others take it out. 422 on any other
    value."""
    db: Database = request.app.state.db
    await _fetch_doc_row(db, doc_id)
    await generation.set_audio_mode(request.app, doc_id, body.mode)
    await generation.refresh_and_publish(request.app)
    return _row_to_document(await _fetch_doc_row(db, doc_id), await _start_at_body(db))


@router.put("/{doc_id}/position", response_model=Document)
async def update_document_position(
    doc_id: str, update: PositionUpdate, request: Request
) -> Document:
    db: Database = request.app.state.db
    await _fetch_doc_row(db, doc_id)
    await _write_position(db, doc_id, update.position_sentence_id, update.position_offset_s)
    row = await _fetch_doc_row(db, doc_id)
    doc = _row_to_document(row, await _start_at_body(db))
    # Lets every other client (the desktop library card's "N% read" when the
    # phone companion pushes a position) patch this doc without a refetch.
    await request.app.state.bus.publish(
        GLOBAL_TOPIC,
        "doc.position",
        {
            "doc_id": doc_id,
            "position_sentence_id": doc.position_sentence_id,
            "position_offset_s": doc.position_offset_s,
            "reading_progress": doc.reading_progress,
            "finished": doc.finished,
            "last_active_at": doc.last_active_at,
        },
    )
    return doc


async def _write_position(
    db: Database, doc_id: str, sentence_id: str | None, offset_s: float
) -> None:
    """The one place a position is written from a request: keeps
    `reading_progress` in step with `position_sentence_id` (see
    `services/reading_progress.py`)."""
    fraction = reading_progress.fraction_for_sentence(get_docs_dir() / doc_id, sentence_id)
    async with db.transaction() as tx:
        await tx.execute(
            "UPDATE documents SET position_sentence_id = ?, position_offset_s = ?, "
            "reading_progress = COALESCE(?, reading_progress), last_active_at = ? WHERE id = ?",
            (sentence_id, offset_s, fraction, _now_iso(), doc_id),
        )
