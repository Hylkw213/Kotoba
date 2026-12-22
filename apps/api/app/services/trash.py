"""Recycle-bin purge: permanently removes documents that have sat in the
trash (`documents.deleted_at` set by `DELETE /api/docs/{id}`, see
`routers/documents.py`) for longer than `TRASH_RETENTION_DAYS`, unless
`POST /api/docs/{id}/restore` cleared `deleted_at` first -- and "listen
only" (`documents.ephemeral`) documents left behind idle for
`EPHEMERAL_IDLE_HOURS` (the frontend deletes one the moment it's closed;
this catches a tab closed mid-listen).

Run on a periodic loop from `app/main.py`'s lifespan (`_trash_purge_loop`),
not triggered by any request -- like `library_sync`'s startup sync, a
single bad row must never abort the batch or crash the loop, so every
per-row failure is logged and skipped rather than raised.
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass

import aiosqlite
from fastapi import FastAPI

from app.db import Database, Reads
from app.services import doc_files, library_io, library_scan, library_sync

_log = logging.getLogger(__name__)

TRASH_RETENTION_DAYS = 7
# An ephemeral document with no position write for this long is taken to
# be abandoned. Long enough that pausing overnight doesn't lose the book.
EPHEMERAL_IDLE_HOURS = 24


@dataclass
class PurgeResult:
    purged: int = 0
    errors: int = 0


def _ago_iso(delta: datetime.timedelta) -> str:
    return (datetime.datetime.now(datetime.timezone.utc) - delta).isoformat()


async def purge_expired(app: FastAPI) -> PurgeResult:
    """Deletes every document whose `deleted_at` is more than
    `TRASH_RETENTION_DAYS` in the past, and every ephemeral one idle for
    `EPHEMERAL_IDLE_HOURS` (see `purge_document`): the `documents`/`jobs`/
    `chunk_audio` rows, the `docs/{id}` dir, and -- for a library import
    -- the source file itself, off the (now read-write, see
    docker-compose.yml) library folder.

    `library_ignored` is deliberately left alone: it's what keeps a
    purged library book from being re-imported by a later sync, and that
    must outlive the purge (see schema.sql's comment on the table)."""
    db: Database = app.state.db
    result = PurgeResult()
    cur = await db.execute(
        "SELECT * FROM documents WHERE (deleted_at IS NOT NULL AND deleted_at <= ?)"
        " OR (ephemeral = 1 AND COALESCE(last_active_at, created_at) <= ?)",
        (
            _ago_iso(datetime.timedelta(days=TRASH_RETENTION_DAYS)),
            _ago_iso(datetime.timedelta(hours=EPHEMERAL_IDLE_HOURS)),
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


async def _sweep_leftovers(db: Reads) -> None:
    for marker in await doc_files.leftovers(db):
        library_book_id = doc_files.marked_library_book(marker)
        if library_book_id:
            await _delete_library_source(db, library_book_id)
        doc_files.remove_doc_dir(marker.parent.name)


async def purge_document(db: Database, row: aiosqlite.Row) -> bool:
    """Permanently removes one document -- its rows, its `docs/{id}` dir
    and, for a library import, its source file. The caller must already
    have stopped its synthesis (`scheduler.stop_document`). False when it
    was restored or kept since `row` was read: then nothing is removed."""
    doc_id = row["id"]
    doc_files.mark_for_removal(doc_id, row["library_book_id"])
    async with db.transaction() as tx:
        cur = await tx.execute(
            "SELECT 1 FROM documents WHERE id = ? AND deleted_at IS ? AND ephemeral = ?",
            (doc_id, row["deleted_at"], row["ephemeral"]),
        )
        still_there = await cur.fetchone() is not None
        if still_there:
            await doc_files.delete_rows(tx, doc_id)
    if not still_there:
        doc_files.unmark(doc_id)
        return False
    if row["library_book_id"]:
        await _delete_library_source(db, row["library_book_id"])
    doc_files.remove_doc_dir(doc_id)
    return True


async def _delete_library_source(db: Reads, library_book_id: str) -> None:
    """Best-effort: the configured library folder may have changed, or the
    file may already be gone, since this document was soft-deleted --
    either way that's not a reason to fail the whole purge, just this
    document's source-file removal (the doc row/dir are still purged by
    the caller)."""
    cur = await db.execute("SELECT 1 FROM documents WHERE library_book_id = ?", (library_book_id,))
    if await cur.fetchone() is not None:
        return  # another document was made from the same file
    try:
        library_path = await library_sync.resolve_configured_library(db)
        source_path = await library_io.run(
            library_path, library_scan.resolve_book_path, library_path, library_book_id
        )
    except library_scan.LibraryScanError:
        _log.warning("trash purge: could not resolve library source for %r", library_book_id, exc_info=True)
        return
    try:
        await library_io.run(library_path, source_path.unlink, True)
    except (OSError, library_scan.LibraryScanError):
        _log.warning("trash purge: could not delete library source %s", source_path, exc_info=True)
