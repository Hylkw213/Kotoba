"""Books added in the app go into the library folder, like those the user puts
there: one place with every book, in files of their own.

An upload with `library=true` is marked (`documents.to_library`), and so is an
older one the user moves there (`POST /api/docs/{id}/to-library`). Once the book
is read in, its file is copied into the folder and from then on it is a library
book like any other. A folder that isn't there right now (a network share, a
USB disk) only makes that later: `services/library_sync.py` tries again with
every sync.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from app.config import get_docs_dir
from app.db import Database
from app.services import library_io, library_scan, library_tidy
from app.services.source_files import same_content, source_path

_log = logging.getLogger(__name__)
_CHUNK = 1 << 20


def _in_folder_already(root: Path, stored: Path, owned: set[str], progress: Callable[[], None]) -> str | None:
    """The same file, put in the folder by the user (or by us, right before a
    crash) and not a book yet."""
    for rel_id in library_scan.scan_library(root, progress=progress):
        if rel_id in owned:
            continue
        progress()
        try:
            if same_content(library_scan.resolve_book_path(root, rel_id), stored):
                return rel_id
        except library_scan.LibraryScanError:
            continue
        except OSError as exc:
            if library_io.is_unreachable_error(exc):
                raise
    return None


def _put(root: Path, stored: Path, name: str, owned: set[str], *, progress: Callable[[], None]) -> str:
    """Blocking: the book's path in the folder. Never overwrites: a name that is
    taken, in any format, gets " (2)". So does one of a book whose file is gone,
    or that is in the Trash: two books with one path are one to a sync (#356)."""
    folder = library_scan._long_path(root)
    part = folder / f".{stored.parent.name}.part"  # no book to a sync
    try:
        with stored.open("rb") as fin, part.open("wb") as fout:
            while chunk := fin.read(_CHUNK):
                fout.write(chunk)
                progress()
        # Only now: during a slow copy another file can get the name.
        taken = {PurePosixPath(e.name).stem.casefold() for e in os.scandir(folder)}
        taken |= {PurePosixPath(rel_id).stem.casefold() for rel_id in owned if "/" not in rel_id}
        wanted = library_tidy.safe_name(name) or "Book"
        stem, n = wanted, 1
        while stem.casefold() in taken:
            n += 1
            stem = f"{wanted} ({n})"
        target = folder / f"{stem}{stored.suffix}"
        os.rename(part, target)
    finally:
        part.unlink(missing_ok=True)
    return target.name


def _take_back(copy: Path) -> None:
    try:
        copy.unlink(missing_ok=True)
    except OSError:
        _log.warning("could not remove %s from the library folder", copy, exc_info=True)


async def put_added_books(db: Database, library_path: Path) -> list[str]:
    """Puts every book that waits for it in the folder; returns their ids.
    Called with the sync's lock held, so no sync takes the file for a new book."""
    cur = await db.execute(
        "SELECT id, filename FROM documents WHERE to_library = 1 AND library_book_id IS NULL "
        "AND status = 'ready' AND ephemeral = 0 AND deleted_at IS NULL ORDER BY created_at, id"
    )
    done: list[str] = []
    for row in await cur.fetchall():
        doc_id = row["id"]
        cur = await db.execute(
            "SELECT library_book_id FROM documents WHERE library_book_id IS NOT NULL "
            "UNION SELECT library_book_id FROM library_ignored"
        )
        owned = {r["library_book_id"] for r in await cur.fetchall()}
        try:
            stored = source_path(get_docs_dir() / doc_id)
            rel_id = await library_io.run(library_path, _in_folder_already, library_path, stored, owned, progress=True)
            copied = rel_id is None
            if rel_id is None:
                rel_id = await library_io.run(
                    library_path, _put, library_path, stored, PurePosixPath(row["filename"]).stem, owned, progress=True
                )
        except library_scan.LibraryUnreachable:
            raise
        except OSError:
            # No room, or a folder that can't be written to: the book itself
            # works, and the next sync tries again.
            _log.warning("could not put the added book %s in the library folder", doc_id, exc_info=True)
            continue
        filename = PurePosixPath(rel_id).stem + PurePosixPath(row["filename"]).suffix
        async with db.transaction() as tx:
            cur = await tx.execute(
                "UPDATE documents SET library_book_id = ?, filename = ?, to_library = 0 WHERE id = ?", (rel_id, filename, doc_id)
            )
            gone = cur.rowcount == 0
            # Thrown out while it was being copied: as `delete_document` leaves a library book.
            await tx.execute(
                "INSERT OR REPLACE INTO library_ignored (library_book_id, ignored_at) "
                "SELECT library_book_id, deleted_at FROM documents WHERE id = ? AND deleted_at IS NOT NULL", (doc_id,)
            )
        if gone:
            # Deleted for good while it was being copied: the copy would come
            # back as a new book with the next sync.
            if copied:
                await library_io.run(library_path, _take_back, library_path / rel_id)
            continue
        _log.info("added book %s is in the library folder as %r", doc_id, rel_id)
        done.append(doc_id)
    return done
