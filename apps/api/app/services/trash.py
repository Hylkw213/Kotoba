"""Recycle-bin purge: permanently removes documents that have sat in the
trash (`documents.deleted_at` set by `DELETE /api/docs/{id}`, see
`routers/documents.py`) for longer than `TRASH_RETENTION_DAYS`, unless
`POST /api/docs/{id}/restore` cleared `deleted_at` first -- and books that
were only opened, not added (`documents.ephemeral`), once nobody has opened
them for `EPHEMERAL_IDLE_DAYS`.

Run on a periodic loop from `app/startup.py`'s lifespan (`_trash_purge_loop`),
not triggered by any request (`DELETE /api/docs/trash/{id}` removes one book
through `purge_document` right away) -- like `library_sync`'s startup sync, a
single bad row must never abort the batch or crash the loop, so every
per-row failure is logged and skipped rather than raised.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
from dataclasses import dataclass
from pathlib import Path

import aiosqlite
from fastapi import FastAPI

from app.config import get_docs_dir
from app.db import Database
from app.services import doc_files, library_io, library_scan
from app.services.source_files import same_content, source_path, stored_identity

_log = logging.getLogger(__name__)

TRASH_RETENTION_DAYS = 7
# An ephemeral document that wasn't opened or read for this long is taken to
# be abandoned. Long enough for someone who reads now and then to come back to
# it. The web app says "30 days" (Reader.tsx NotAddedBanner).
EPHEMERAL_IDLE_DAYS = 30


@dataclass
class PurgeResult:
    purged: int = 0
    errors: int = 0


def _ago_iso(delta: datetime.timedelta) -> str:
    return (datetime.datetime.now(datetime.timezone.utc) - delta).isoformat()


async def purge_expired(app: FastAPI) -> PurgeResult:
    """Deletes every document whose `deleted_at` is more than
    `TRASH_RETENTION_DAYS` in the past, and every ephemeral one idle for
    `EPHEMERAL_IDLE_DAYS`, or a day old when it couldn't be read (nothing
    shows it any more) (see `purge_document`): the `documents`/`jobs`/
    `chunk_audio` rows, the `docs/{id}` dir, and -- for a library import
    -- the source file itself, off the (now read-write, see
    docker-compose.yml) library folder, if it is still the book that was
    imported (see `_delete_library_source`)."""
    db: Database = app.state.db
    result = PurgeResult()
    cur = await db.execute(
        "SELECT * FROM documents WHERE (deleted_at IS NOT NULL AND deleted_at <= ?)"
        " OR (ephemeral = 1 AND MAX(COALESCE(last_active_at, created_at), COALESCE(opened_at, '')) <= ?)"
        " OR (ephemeral = 1 AND status = 'failed' AND created_at <= ?)",
        (
            _ago_iso(datetime.timedelta(days=TRASH_RETENTION_DAYS)),
            _ago_iso(datetime.timedelta(days=EPHEMERAL_IDLE_DAYS)),
            _ago_iso(datetime.timedelta(days=1)),
        ),
    )
    rows = await cur.fetchall()

    scheduler = getattr(app.state, "scheduler", None)
    for row in rows:
        try:
            if row["ephemeral"] and row["deleted_at"] is None and scheduler is not None:
                # Unlike a trashed one, an idle ephemeral document was never
                # stopped -- it may still be queued for background synthesis.
                scheduler.stop_document(row["id"])
            if await purge_document(db, row):
                result.purged += 1
            elif scheduler is not None:
                scheduler.resume_document(row["id"])
        except Exception:
            _log.warning("trash purge failed for document %r", row["id"], exc_info=True)
            result.errors += 1

    await _sweep_leftovers(db)
    return result


async def _sweep_leftovers(db: Database) -> None:
    for marker in await doc_files.leftovers(db):
        library_book_id = doc_files.marked_library_book(marker)
        if library_book_id:
            await _delete_library_source(db, library_book_id, marker.parent)
        doc_files.remove_doc_dir(marker.parent.name)


async def purge_document(db: Database, row: aiosqlite.Row) -> bool:
    """Permanently removes one document -- its rows, its `docs/{id}` dir
    and, for a library import, its source file. The caller must already
    have stopped its synthesis (`scheduler.stop_document`). False when it
    was restored, kept or put in the library folder since `row` was read:
    then nothing is removed."""
    doc_id = row["id"]
    doc_files.mark_for_removal(doc_id, row["library_book_id"])
    async with db.transaction() as tx:
        cur = await tx.execute(
            "SELECT 1 FROM documents WHERE id = ? AND deleted_at IS ? AND ephemeral = ? AND library_book_id IS ?",
            (doc_id, row["deleted_at"], row["ephemeral"], row["library_book_id"]),
        )
        still_there = await cur.fetchone() is not None
        if still_there:
            await doc_files.delete_rows(tx, doc_id)
    if not still_there:
        doc_files.unmark(doc_id)
        return False
    if row["library_book_id"]:
        await _delete_library_source(db, row["library_book_id"], get_docs_dir() / doc_id)
    doc_files.remove_doc_dir(doc_id)
    return True


def _unlink_if_same(path: Path, stored: Path) -> None:
    """Deletes the library file only if it still is the book that was
    imported: the user may have saved another book under its name while it
    was in the trash (#263). Raises `OSError` when that can't be told."""
    if not path.exists():
        return
    if same_content(path, stored):
        path.unlink(missing_ok=True)
    else:
        _log.info("trash purge: %s is another book now; leaving it", path)


async def _delete_library_source(db: Database, library_book_id: str, doc_dir: Path) -> None:
    """Best-effort: the configured library folder may have changed, or the
    file may already be gone, since this document was soft-deleted --
    either way that's not a reason to fail the whole purge, just this
    document's source-file removal (the doc row/dir are still purged by
    the caller). The file is only deleted when it has the same content as
    the copy in `doc_dir`.

    Once the file is dealt with (deleted, gone, or another book now) its
    `library_ignored` entry goes, so the name is free again. When the
    folder can't be reached the entry stays, with the book's size and
    SHA-256 (the copy in `doc_dir` is about to go), so a later sync still
    knows that file from another."""
    cur = await db.execute("SELECT 1 FROM documents WHERE library_book_id = ?", (library_book_id,))
    if await cur.fetchone() is not None:
        return  # another document was made from the same file
    try:
        stored = source_path(doc_dir)
    except OSError:
        _log.warning("trash purge: no stored copy of %r to compare; leaving the library file", library_book_id)
        return
    try:
        library_path = await library_io.resolve_configured_library(db)
        library_file = await library_io.run(
            library_path, library_scan.resolve_book_path, library_path, library_book_id
        )
        await library_io.run(library_path, _unlink_if_same, library_file, stored)
    except (OSError, library_scan.LibraryScanError):
        _log.warning("trash purge: could not delete library source %r", library_book_id, exc_info=True)
        await _keep_ignoring(db, library_book_id, stored)
        return
    async with db.transaction() as tx:
        await tx.execute("DELETE FROM library_ignored WHERE library_book_id = ?", (library_book_id,))


async def _keep_ignoring(db: Database, library_book_id: str, stored: Path) -> None:
    try:
        size, sha256 = await asyncio.to_thread(stored_identity, stored)
    except OSError:
        return
    async with db.transaction() as tx:
        await tx.execute(
            "UPDATE library_ignored SET size = ?, sha256 = ? WHERE library_book_id = ?",
            (size, sha256, library_book_id),
        )
