"""Library-folder auto-import ("sync"): pulls every PDF/EPUB under the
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
`data/docs/<new id>/source.<ext>` and hands off to `routers/documents.py::
create_document_from_source` -- the exact same "make a documents row + kick
off extraction" tail a normal upload uses. A single bad file (unreadable,
vanished mid-sync, etc.) is logged and skipped -- one bad book must never
abort the whole sync.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import uuid
from pathlib import Path

import aiosqlite
from fastapi import FastAPI
from pydantic import BaseModel

from app import config
from app.config import get_docs_dir
from app.routers.documents import create_document_from_source
from app.services import generation, koreader_sidecar, library_scan
from app.services.extraction import delete_doc_dir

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


async def resolve_configured_library(db: aiosqlite.Connection) -> Path:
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
    ext = source_file_path.suffix.lstrip(".").lower() or "epub"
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
        filename=source_file_path.name,
        library_book_id=rel_id,
    )


async def _remove_duplicate_imports(app: FastAPI, db: aiosqlite.Connection) -> int:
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

    removed = 0
    for rel_id, rows in by_book.items():
        if len(rows) < 2:
            continue
        keep = next((r for r in rows if r["status"] == "ready"), rows[0])
        for row in rows:
            if row["id"] == keep["id"]:
                continue
            doc_id = row["id"]
            _log.info("removing duplicate library import %s of %r (keeping %s)", doc_id, rel_id, keep["id"])
            app.state.scheduler.stop_document(doc_id)
            await db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            await db.execute("DELETE FROM jobs WHERE doc_id = ?", (doc_id,))
            await db.execute("DELETE FROM chunk_audio WHERE doc_id = ?", (doc_id,))
            delete_doc_dir(get_docs_dir() / doc_id)
            removed += 1
    if removed:
        await db.commit()
    return removed


async def sync_library(app: FastAPI) -> LibrarySyncResult:
    """Scans the configured library folder and imports every file whose
    relative id isn't already a `documents.library_book_id` -- never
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
    db: aiosqlite.Connection = app.state.db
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

    imported = 0
    skipped = 0
    errors = 0
    for rel_id in book_ids:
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
    )


async def set_background_synthesis_for_library(app: FastAPI, enabled: bool) -> int:
    """`POST /api/library/background-synthesis`: turns whole-document
    background synthesis on/off for every library-imported document that
    has finished extracting ("Generate all" / "Stop all" in the Library
    tab). Returns how many rows changed. Docs uploaded by hand
    (library_book_id NULL) are untouched -- they have their own per-card
    control.

    Routed through `services/generation.py::set_enabled` per document
    (not a bare `UPDATE ... SET background_synthesis`) so the
    `queue_position` invariant it owns holds for a bulk "Generate all"/
    "Stop all" too, not just the per-card toggle -- see that module's
    docstring. That already wakes the scheduler for each doc; the single
    `refresh_and_publish` at the end (rather than one per doc) is enough,
    since `GET /api/generation`'s SSE event only needs to reflect the
    queue's *final* shape, not every intermediate step of a bulk change."""
    db: aiosqlite.Connection = app.state.db
    cur = await db.execute(
        "SELECT id FROM documents WHERE library_book_id IS NOT NULL AND status = 'ready' "
        "AND background_synthesis != ?",
        (int(enabled),),
    )
    doc_ids = [row["id"] for row in await cur.fetchall()]
    if not doc_ids:
        return 0
    for doc_id in doc_ids:
        await generation.set_enabled(app, doc_id, enabled)
    await generation.refresh_and_publish(app)
    return len(doc_ids)
