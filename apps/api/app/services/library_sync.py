"""Library-folder auto-import ("sync"): pulls every book under the
configured library folder into the normal document library, with no
manual per-book "Import" step. See `app/services/library_scan.py` for the
path model and the recursive scan itself; this module turns a scanned
file into a `documents` row.

Two call sites:

- `app/routers/library.py`'s `POST /api/library/sync` -- runs a sync on
  demand (the frontend's "Rescan folder" button, and right after Settings
  saves a new `library_folder_path`).
- `app/main.py`'s lifespan -- runs one sync automatically at startup, as a
  background task, when a library folder is already configured.

After importing, every already-`ready` library book's KOReader `.sdr`
sidecar (if one sits next to it in the folder) is checked and applied
when new/changed -- `services/koreader_sidecar.py`.

Importing a book copies the file straight off the library folder into
`data/docs/<new id>/source.<ext>` and hands off to `services/documents.py::
create_document_from_source` -- the exact same "make a documents row + kick
off extraction" tail a normal upload uses. A single bad file (unreadable,
vanished mid-sync, etc.) is logged and skipped -- one bad book must never
abort the whole sync.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
import uuid
from pathlib import Path

import aiosqlite
from fastapi import FastAPI
from pydantic import BaseModel

from app import config
from app.config import get_docs_dir
from app.db import Database, Reads
from app.services import doc_files, koreader_sidecar, library_scan
from app.services.documents import create_document_from_source
from app.services.extraction import delete_doc_dir, sniff_format, source_extension, source_path

_log = logging.getLogger(__name__)


class LibrarySyncResult(BaseModel):
    imported: int
    skipped: int  # Already had a document with this library_book_id.
    total: int  # Total importable files found in the folder this sync.
    errors: int  # Per-file failures (logged, not raised) -- never aborts the sync.
    # Duplicate documents for one library_book_id removed by this sync (see
    # `_remove_duplicate_imports`). Normally 0.
    deduplicated: int = 0
    # Reading positions moved by a new/changed KOReader `.sdr` sidecar next
    # to an already-imported book (see `services/koreader_sidecar.py`).
    positions_updated: int = 0
    # Books renamed or moved inside the folder, matched to their new file
    # by content and kept as they were (see `_move_renamed_books`).
    moved: int = 0


def _sync_lock(app: FastAPI) -> asyncio.Lock:
    """One lock per app so syncs run strictly one at a time. Two syncs
    overlapping (Settings save + "Rescan folder" + the startup sync, say)
    used to each snapshot "already imported" before the others had
    inserted anything, and import the same books two or three times over.
    Created lazily on `app.state` rather than at module level so it's
    bound to the app's running loop (tests spin up a loop per test)."""
    lock = getattr(app.state, "library_sync_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        app.state.library_sync_lock = lock
    return lock


async def resolve_configured_library(db: Reads) -> Path:
    """Fetches `settings.library_folder_path` (id=1) and resolves it
    against the host's home directory -- the same "not configured"/
    `LibraryScanError` semantics `routers/library.py` and `routers/
    settings.py` have always used."""
    cur = await db.execute("SELECT library_folder_path FROM settings WHERE id = 1")
    row = await cur.fetchone()
    configured_path = row["library_folder_path"] if row else None
    if not configured_path:
        raise library_scan.LibraryScanError(
            "Library folder path is not configured -- set it in Settings first"
        )
    return library_scan.resolve_library_path(configured_path, config.get_host_home_dir())


async def _import_one(app: FastAPI, library_path: Path, rel_id: str) -> None:
    source_file_path = library_scan.resolve_book_path(library_path, rel_id)
    # By its content: an EPUB called `.pdf` is read as an EPUB (#204).
    named = source_extension(source_file_path.name) or "epub"
    ext = await asyncio.to_thread(sniff_format, source_file_path) or named
    filename = source_file_path.name
    if ext != named:
        filename = f"{source_file_path.stem}.{ext}"
    doc_id = f"doc-{uuid.uuid4().hex[:12]}"
    doc_dir = get_docs_dir() / doc_id
    doc_dir.mkdir(parents=True, exist_ok=True)
    stored_source_path = doc_dir / f"source.{ext}"
    try:
        # Not re-validated (magic bytes / zip structure) the way a plain
        # upload is -- this is a real file already sitting on the scanned
        # library folder's disk, not untrusted user input off the wire.
        # Off the event loop: a large PDF/EPUB copy is real, blocking I/O
        # that would otherwise stall every other request for its duration
        # (and repeatedly so during a startup sync of a big folder).
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, shutil.copyfile, source_file_path, stored_source_path)
    except OSError:
        delete_doc_dir(doc_dir)
        raise

    await create_document_from_source(
        app,
        doc_id=doc_id,
        doc_dir=doc_dir,
        stored_source_path=stored_source_path,
        filename=filename,
        library_book_id=rel_id,
    )


def _digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _match_moved(library_path: Path, gone: list[str], new: list[str]) -> list[tuple[str, str, str]]:
    """`(doc id, new library_book_id, filename)` for every document in
    `gone` (whose file left the folder) that has the same content as one of
    the `new` files: the same size, then the same SHA-256 as the copy stored
    when it was imported. Each document and each file is matched at most
    once. A file is only read when a gone book has its size, so a sync with
    nothing renamed reads nothing more."""
    by_size: dict[int, list[tuple[str, Path]]] = {}
    for doc_id in gone:
        try:
            stored = source_path(get_docs_dir() / doc_id)
            by_size.setdefault(stored.stat().st_size, []).append((doc_id, stored))
        except OSError:
            continue
    if not by_size:
        return []
    digests: dict[Path, str] = {}
    moved: list[tuple[str, str, str]] = []
    for rel_id in new:
        try:
            path = library_scan.resolve_book_path(library_path, rel_id)
            candidates = by_size.get(path.stat().st_size)
            if not candidates:
                continue
            digest = _digest(path)
            for i, (doc_id, stored) in enumerate(candidates):
                if stored not in digests:
                    digests[stored] = _digest(stored)
                if digests[stored] == digest:
                    del candidates[i]
                    # Named as `_import_one` names it: by the stored format.
                    ext = stored.suffix.lstrip(".")
                    filename = path.name if source_extension(path.name) == ext else f"{path.stem}.{ext}"
                    moved.append((doc_id, rel_id, filename))
                    break
        except (OSError, library_scan.LibraryScanError):
            continue
    return moved


async def _move_renamed_books(
    db: Database, library_path: Path, book_ids: list[str], existing_ids: set[str]
) -> set[str]:
    """A book renamed or moved inside the library folder keeps its document
    (#222): its reading position, bookmarks, stats and audio. Its id is its
    path, so it used to be imported again as a new book, and the old one
    pointed at a file that was gone. Books in the trash are left alone: the
    trash deletes a book's file in the folder when it is emptied. Returns the
    new ids that were taken over."""
    present = set(book_ids)
    cur = await db.execute(
        "SELECT id, library_book_id FROM documents WHERE library_book_id IS NOT NULL AND deleted_at IS NULL"
    )
    gone = [row["id"] for row in await cur.fetchall() if row["library_book_id"] not in present]
    new = [rel_id for rel_id in book_ids if rel_id not in existing_ids]
    if not gone or not new:
        return set()
    moved = await asyncio.to_thread(_match_moved, library_path, gone, new)
    if not moved:
        return set()
    async with db.transaction() as tx:
        for doc_id, rel_id, filename in moved:
            _log.info("library book %s was renamed or moved to %r", doc_id, rel_id)
            await tx.execute(
                "UPDATE documents SET library_book_id = ?, filename = ? WHERE id = ?", (rel_id, filename, doc_id)
            )
    return {rel_id for _doc_id, rel_id, _filename in moved}


async def _remove_duplicate_imports(app: FastAPI, db: Database) -> int:
    """Repairs the fallout of the pre-lock overlapping-sync bug: for every
    library_book_id with more than one document, keeps the best one (a
    `ready` doc over one still extracting, then the oldest) and deletes the
    rest the same way `DELETE /api/docs/{id}` does. Returns how many were
    removed. Docs a user uploaded by hand (library_book_id NULL) are never
    touched."""
    cur = await db.execute(
        "SELECT id, library_book_id, status FROM documents "
        "WHERE library_book_id IS NOT NULL ORDER BY created_at, id"
    )
    by_book: dict[str, list[aiosqlite.Row]] = {}
    for row in await cur.fetchall():
        by_book.setdefault(row["library_book_id"], []).append(row)

    extra: list[str] = []
    for rel_id, rows in by_book.items():
        if len(rows) < 2:
            continue
        keep = next((r for r in rows if r["status"] == "ready"), rows[0])
        for row in rows:
            if row["id"] == keep["id"]:
                continue
            _log.info("removing duplicate library import %s of %r (keeping %s)", row["id"], rel_id, keep["id"])
            extra.append(row["id"])
    if not extra:
        return 0
    for doc_id in extra:
        app.state.scheduler.stop_document(doc_id)
        doc_files.mark_for_removal(doc_id)
    async with db.transaction() as tx:
        for doc_id in extra:
            await doc_files.delete_rows(tx, doc_id)
    for doc_id in extra:
        doc_files.remove_doc_dir(doc_id)
    return len(extra)


async def sync_library(app: FastAPI) -> LibrarySyncResult:
    """Scans the configured library folder and imports every file whose
    relative id isn't already a `documents.library_book_id` -- unless it is
    a book that was renamed or moved (`_move_renamed_books`) -- and never
    deletes/removes anything for a file that's since vanished from the
    folder (a doc keeps its cached audio/reading position regardless).
    Raises `LibraryScanError` if the folder itself isn't configured/
    resolvable; a per-file failure during the import loop is caught,
    logged, and counted in the result's `errors` instead.

    Syncs are serialized per app (`_sync_lock`): a second caller waits for
    the running one and then does its own (cheap -- everything just
    imported is skipped), so a book is imported exactly once no matter
    how many Rescan/Settings/startup syncs overlap."""
    async with _sync_lock(app):
        return await _sync_library_locked(app)


async def _sync_library_locked(app: FastAPI) -> LibrarySyncResult:
    db: Database = app.state.db
    library_path = await resolve_configured_library(db)
    deduplicated = await _remove_duplicate_imports(app, db)

    # A folder with many thousands of files is worth keeping off the event
    # loop even though this is just a rglob + stat, no parsing.
    loop = asyncio.get_running_loop()
    book_ids = await loop.run_in_executor(None, library_scan.scan_library, library_path)

    existing_cur = await db.execute(
        "SELECT library_book_id FROM documents WHERE library_book_id IS NOT NULL"
    )
    existing_ids = {row["library_book_id"] for row in await existing_cur.fetchall()}
    # Books the user deleted from the app stay ignored (counted as skipped)
    # -- see `DELETE /api/docs/{id}` in routers/documents.py.
    ignored_cur = await db.execute("SELECT library_book_id FROM library_ignored")
    existing_ids |= {row["library_book_id"] for row in await ignored_cur.fetchall()}

    moved = await _move_renamed_books(db, library_path, book_ids, existing_ids)

    imported = 0
    skipped = 0
    errors = 0
    for rel_id in book_ids:
        if rel_id in moved:
            continue
        if rel_id in existing_ids:
            skipped += 1
            continue
        try:
            await _import_one(app, library_path, rel_id)
            imported += 1
            existing_ids.add(rel_id)
        except Exception:
            _log.warning("failed to auto-import library book %r", rel_id, exc_info=True)
            errors += 1

    # Books imported on an earlier sync that have since gained/updated a
    # KOReader sidecar (a fresh copy off the Kindle). Books imported just
    # now aren't `ready` yet -- extraction applies their sidecar itself
    # once text.json exists (see services/extraction.py).
    positions_updated = await koreader_sidecar.apply_all_sidecars(db, library_path)

    return LibrarySyncResult(
        imported=imported,
        skipped=skipped,
        total=len(book_ids),
        errors=errors,
        deduplicated=deduplicated,
        positions_updated=positions_updated,
        moved=len(moved),
    )
