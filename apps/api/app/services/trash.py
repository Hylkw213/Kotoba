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

from app.config import get_docs_dir
from app.services import audio_store, library_scan, library_sync
from app.services.extraction import delete_doc_dir

_log = logging.getLogger(__name__)

TRASH_RETENTION_DAYS = 7
# An ephemeral document with no position write for this long is taken to
# be abandoned. Long enough that pausing overnight doesn't lose the book.
EPHEMERAL_IDLE_HOURS = 24
# Left in the folder of a removed document that couldn't be deleted
# completely, so that a later purge tries again (`_sweep_leftovers`).
LEFTOVER_MARKER = ".purge-leftover"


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
    db: aiosqlite.Connection = app.state.db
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
            await purge_document(db, row)
            result.purged += 1
        except Exception:
            _log.warning("trash purge failed for document %r", row["id"], exc_info=True)
            result.errors += 1

    await _sweep_leftovers(db)
    return result


def remove_doc_dir(doc_id: str) -> None:
    """Deletes `docs/{doc_id}`, or as much of it as possible: one file that
    can't be deleted (open in another program on Windows, a permission
    problem) must not keep the document itself around. What's left is
    marked for `_sweep_leftovers`."""
    doc_dir = get_docs_dir() / doc_id
    try:
        delete_doc_dir(doc_dir)
        return
    except OSError as exc:
        _log.warning("could not delete all of %s, will try again later: %s", doc_dir, exc)
    audio_store.remove_tree(doc_dir, ignore_errors=True)
    if doc_dir.exists():
        try:
            (doc_dir / LEFTOVER_MARKER).touch()
        except OSError:
            _log.warning("could not mark %s for a later delete; remove it by hand", doc_dir)


async def _sweep_leftovers(db: aiosqlite.Connection) -> None:
    for marker in list(get_docs_dir().glob(f"*/{LEFTOVER_MARKER}")):
        doc_id = marker.parent.name
        cur = await db.execute("SELECT 1 FROM documents WHERE id = ?", (doc_id,))
        if await cur.fetchone() is None:
            remove_doc_dir(doc_id)


async def purge_document(db: aiosqlite.Connection, row: aiosqlite.Row) -> None:
    """Permanently removes one document -- its rows, its `docs/{id}` dir
    and, for a library import, its source file. The caller must already
    have stopped its synthesis (`scheduler.stop_document`)."""
    doc_id = row["id"]
    if row["library_book_id"]:
        await _delete_library_source(db, row["library_book_id"])
    remove_doc_dir(doc_id)
    await db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    await db.execute("DELETE FROM jobs WHERE doc_id = ?", (doc_id,))
    await db.execute("DELETE FROM chunk_audio WHERE doc_id = ?", (doc_id,))
    await db.commit()


async def _delete_library_source(db: aiosqlite.Connection, library_book_id: str) -> None:
    """Best-effort: the configured library folder may have changed, or the
    file may already be gone, since this document was soft-deleted --
    either way that's not a reason to fail the whole purge, just this
    document's source-file removal (the doc row/dir are still purged by
    the caller)."""
    try:
        library_path = await library_sync.resolve_configured_library(db)
        source_path = library_scan.resolve_book_path(library_path, library_book_id)
    except library_scan.LibraryScanError:
        _log.warning("trash purge: could not resolve library source for %r", library_book_id, exc_info=True)
        return
    try:
        source_path.unlink(missing_ok=True)
    except OSError:
        _log.warning("trash purge: could not delete library source %s", source_path, exc_info=True)
