"""Removing a document's folder for good, also when that takes more than one
try. Files can't be rolled back, so its rows are deleted first and the
folder after that; a marker in the folder says it may go. What a crash or an
undeletable file leaves behind is found by that marker (`leftovers`, swept by `trash.purge_expired`)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from app.config import get_docs_dir
from app.db import Reads, Transaction
from app.services import audio_store, chunk_store

_log = logging.getLogger(__name__)

# In the folder of a document that is being removed. Means nothing while the
# document still has its row. Holds the `library_book_id` whose source file
# is still to be deleted, if any.
LEFTOVER_MARKER = ".purge-leftover"


def delete_doc_dir(doc_dir: Path) -> None:
    chunk_store.invalidate_dir(doc_dir)
    if doc_dir.exists():
        audio_store.remove_tree(doc_dir)


def mark_for_removal(doc_id: str, library_book_id: str | None = None) -> None:
    """Call before the rows are deleted."""
    doc_dir = get_docs_dir() / doc_id
    try:
        if library_book_id:
            doc_dir.mkdir(parents=True, exist_ok=True)
        elif not doc_dir.exists():
            return
        (doc_dir / LEFTOVER_MARKER).write_text(json.dumps({"library_book_id": library_book_id}), encoding="utf-8")
    except OSError:
        _log.warning("could not mark %s for removal", doc_dir, exc_info=True)


def unmark(doc_id: str) -> None:
    """The document stays after all."""
    try:
        (get_docs_dir() / doc_id / LEFTOVER_MARKER).unlink(missing_ok=True)
    except OSError:
        _log.warning("could not unmark document %s", doc_id, exc_info=True)


def marked_library_book(marker: Path) -> str | None:
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        return data.get("library_book_id") if isinstance(data, dict) else None
    except (OSError, ValueError):  # empty: only the folder is left to delete
        return None


def remove_doc_dir(doc_id: str) -> None:
    """Deletes `docs/{doc_id}`, or as much of it as possible: one file that
    can't be deleted (open in another program on Windows, a permission
    problem) must not keep the document itself around. What's left is
    marked for `leftovers`."""
    doc_dir = get_docs_dir() / doc_id
    try:
        # Its source file is dealt with by now. A book put back in the
        # library folder later must not be deleted by a next try.
        if (doc_dir / LEFTOVER_MARKER).exists():
            (doc_dir / LEFTOVER_MARKER).write_text("", encoding="utf-8")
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


async def leftovers(db: Reads) -> list[Path]:
    """The markers of documents whose rows are gone."""
    out = []
    for marker in list(get_docs_dir().glob(f"*/{LEFTOVER_MARKER}")):
        cur = await db.execute("SELECT 1 FROM documents WHERE id = ?", (marker.parent.name,))
        if await cur.fetchone() is None:
            out.append(marker)
    return out


async def delete_rows(tx: Transaction, doc_id: str) -> None:
    await tx.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    await tx.execute("DELETE FROM jobs WHERE doc_id = ?", (doc_id,))
    await tx.execute("DELETE FROM chunk_audio WHERE doc_id = ?", (doc_id,))
