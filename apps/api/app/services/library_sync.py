"""Library-folder auto-import ("sync"): pulls every book under the
configured library folder into the normal document library, with no
manual per-book "Import" step. See `app/services/library_scan.py` for the
path model and the recursive scan itself; this module turns a scanned
file into a `documents` row.

Two call sites:

- `app/routers/library.py`'s `POST /api/library/sync` -- runs a sync on
  demand (Settings' "Rescan now" button, and right after Settings
  saves a new `library_folder_path`).
- `app/startup.py`'s lifespan -- runs one sync automatically at startup, as a
  background task, when a library folder is already configured.

After importing, every already-`ready` library book's KOReader `.sdr`
sidecar (if one sits next to it in the folder) is checked and applied
when new/changed -- `services/koreader_sidecar.py`.

Every filesystem call on the library folder runs through
`services/library_io.py`: off the event loop, with a timeout. A network
share that stops answering then fails the sync with `LibraryUnreachable`
instead of freezing the api (#251); the folder's state is kept for the
library page (`library_status`), and a sync is tried again every
`RETRY_INTERVAL_S` until the folder answers.

Importing a book copies the file straight off the library folder into
`data/docs/<new id>/source.<ext>` and hands off to `services/documents.py::
create_document_from_source` -- the exact same "make a documents row + kick
off extraction" tail a normal upload uses. A single bad file (unreadable,
vanished mid-sync, etc.) is logged and skipped -- one bad book must never
abort the whole sync.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

import aiosqlite
from fastapi import FastAPI
from pydantic import BaseModel

from app.config import get_data_dir, get_docs_dir
from app.db import Database, Reads, Transaction
from app.services import backup, doc_files, koreader_sidecar, library_add, library_folders, library_io, library_scan, library_tidy
from app.services.documents import create_document_from_source
from app.services.events import GLOBAL_TOPIC
from app.services.source_files import file_sha256, same_content, sniff_format, source_extension, source_path

_log = logging.getLogger(__name__)

# After a sync found the folder not answering, how often it is tried again.
RETRY_INTERVAL_S = 30.0
# Read and written a piece at a time, so a long copy shows it is getting on.
_COPY_CHUNK = 1 << 20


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


class LibraryStatus(BaseModel):
    """`GET /api/library/status`: whether the last sync could reach the
    library folder. `detail` says what is wrong when it couldn't."""

    reachable: bool
    detail: str | None = None


def _sync_lock(app: FastAPI) -> asyncio.Lock:
    """One lock per app so syncs run strictly one at a time. Two syncs
    overlapping (Settings save + "Rescan now" + the startup sync, say)
    used to each snapshot "already imported" before the others had
    inserted anything, and import the same books two or three times over.
    Kept on `app.state` with the loop it is for: tests run the one app in a
    loop per test, and a lock belongs to the loop it was first waited on."""
    loop = asyncio.get_running_loop()
    held: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = getattr(app.state, "library_sync_lock", None)
    if held is None or held[0] is not loop:
        held = (loop, asyncio.Lock())
        app.state.library_sync_lock = held
    return held[1]


def _copy_book(src: Path, dst: Path, progress: Callable[[], None]) -> None:
    with src.open("rb") as fin, dst.open("wb") as fout:
        while chunk := fin.read(_COPY_CHUNK):
            fout.write(chunk)
            progress()


def _read_in_book(library_path: Path, rel_id: str, doc_dir: Path, *, progress: Callable[[], None]) -> tuple[str, str]:
    """Copies the book into `doc_dir` as `source.<ext>`; returns `(ext,
    filename)`. Every call on the library folder for one import, in one
    `library_io.run`."""
    source_file_path = library_scan.resolve_book_path(library_path, rel_id)
    # By its content: an EPUB called `.pdf` is read as an EPUB (#204).
    named = source_extension(source_file_path.name) or "epub"
    ext = sniff_format(source_file_path) or named
    filename = source_file_path.name
    if ext != named:
        filename = f"{source_file_path.stem}.{ext}"
    # Not re-validated (magic bytes / zip structure) the way a plain
    # upload is -- this is a real file already sitting on the scanned
    # library folder's disk, not untrusted user input off the wire.
    _copy_book(source_file_path, doc_dir / f"source.{ext}", progress)
    return ext, filename


async def _import_one(app: FastAPI, library_path: Path, rel_id: str) -> None:
    doc_id = f"doc-{uuid.uuid4().hex[:12]}"
    doc_dir = get_docs_dir() / doc_id
    doc_dir.mkdir(parents=True, exist_ok=True)
    try:
        ext, filename = await library_io.run(
            library_path, _read_in_book, library_path, rel_id, doc_dir, progress=True
        )
    except BaseException:
        doc_files.delete_doc_dir(doc_dir)
        raise
    stored_source_path = doc_dir / f"source.{ext}"

    await create_document_from_source(
        app,
        doc_id=doc_id,
        stored_source_path=stored_source_path,
        filename=filename,
        library_book_id=rel_id,
    )


def _match_moved(
    library_path: Path, gone: list[str], new: list[str], *, progress: Callable[[], None]
) -> list[tuple[str, str, str]]:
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
        progress()
        try:
            path = library_scan.resolve_book_path(library_path, rel_id)
            candidates = by_size.get(path.stat().st_size)
            if not candidates:
                continue
            digest = file_sha256(path)
            for i, (doc_id, stored) in enumerate(candidates):
                if stored not in digests:
                    digests[stored] = file_sha256(stored)
                if digests[stored] == digest:
                    del candidates[i]
                    # Named as `_import_one` names it: by the stored format.
                    ext = stored.suffix.lstrip(".")
                    filename = path.name if source_extension(path.name) == ext else f"{path.stem}.{ext}"
                    moved.append((doc_id, rel_id, filename))
                    break
        except OSError as exc:
            if library_io.is_unreachable_error(exc):
                raise  # the share, not this file: `library_io.run` says so
            continue
        except library_scan.LibraryScanError:
            continue
    return moved


async def _move_renamed_books(
    app: FastAPI, library_path: Path, book_ids: list[str], existing_ids: set[str]
) -> set[str]:
    """A book renamed or moved inside the library folder keeps its document
    (#222): its reading position, bookmarks, stats and audio. Its id is its
    path, so it used to be imported again as a new book, and the old one
    pointed at a file that was gone. Books in the trash are left alone: the
    trash deletes a book's file in the folder when it is emptied.

    So does a book that was only opened (`documents.ephemeral`) and whose file
    is in the folder: it is a library book from then on, with its place in it.
    Returns the new ids that were taken over."""
    db: Database = app.state.db
    present = set(book_ids)
    cur = await db.execute(
        "SELECT id, library_book_id, ephemeral FROM documents WHERE deleted_at IS NULL "
        "AND (library_book_id IS NOT NULL OR (ephemeral = 1 AND status != 'failed')) ORDER BY ephemeral, created_at, id"
    )
    rows = await cur.fetchall()
    opened = {row["id"] for row in rows if row["ephemeral"]}
    gone = [row["id"] for row in rows if row["library_book_id"] not in present]
    new = [rel_id for rel_id in book_ids if rel_id not in existing_ids]
    if not gone or not new:
        return set()
    moved = await library_io.run(library_path, _match_moved, library_path, gone, new, progress=True)
    if not moved:
        return set()
    async with db.transaction() as tx:
        for doc_id, rel_id, filename in moved:
            _log.info("library book %s was renamed or moved to %r", doc_id, rel_id)
            await tx.execute(
                "UPDATE documents SET library_book_id = ?, filename = ?, ephemeral = 0 WHERE id = ? AND deleted_at IS NULL",
                (rel_id, filename, doc_id),
            )
    if added := [doc_id for doc_id, _rel_id, _filename in moved if doc_id in opened]:
        await app.state.bus.publish(GLOBAL_TOPIC, "library.placed", {"doc_ids": added})
    return {rel_id for _doc_id, rel_id, _filename in moved}


def _is_ignored_book(library_path: Path, rel_id: str, book: Path | tuple[int, str]) -> bool:
    try:
        return same_content(library_scan.resolve_book_path(library_path, rel_id), book)
    except OSError as exc:
        if library_io.is_unreachable_error(exc):
            raise
        return True  # can't tell: leave it ignored, as before


async def _still_ignored(db: Database, library_path: Path, present: set[str]) -> set[str]:
    """The `library_ignored` ids whose file is still the book the user threw
    out (#263). The entry ignores that file, not its name: a different book
    saved under the name (a re-download, another `book.pdf`) is imported.
    Then the entry is dropped, and a trashed document of that name lets go
    of it, so the trash purge doesn't delete the new file and the two aren't
    taken for duplicate imports. The book is known by the `(size, sha256)`
    kept in the entry or else by the copy its trashed document stored; an
    entry with neither is left from a purge before #263 and is dropped too."""
    cur = await db.execute("SELECT library_book_id, size, sha256 FROM library_ignored")
    ignored: set[str] = set()
    freed: list[str] = []
    for row in await cur.fetchall():
        rel_id = row["library_book_id"]
        if rel_id not in present:
            ignored.add(rel_id)
            continue
        book: Path | tuple[int, str] | None = None
        if row["sha256"] is not None:
            book = (row["size"], row["sha256"])
        else:
            docs = await db.execute(
                "SELECT id FROM documents WHERE library_book_id = ? AND deleted_at IS NOT NULL", (rel_id,)
            )
            for doc in await docs.fetchall():
                try:
                    book = source_path(get_docs_dir() / doc["id"])
                    break
                except OSError:
                    continue
        try:
            if book is not None and await library_io.run(
                library_path, _is_ignored_book, library_path, rel_id, book
            ):
                ignored.add(rel_id)
                continue
        except library_scan.LibraryUnreachable:
            raise
        except library_scan.LibraryScanError:
            ignored.add(rel_id)
            continue
        freed.append(rel_id)
    if freed:
        async with db.transaction() as tx:
            for rel_id in freed:
                _log.info("library file %r is not the book that was deleted; importing it", rel_id)
                await _release_from_trash(tx, rel_id)
    return ignored


async def _release_from_trash(tx: Transaction, rel_id: str) -> None:
    """The file is another book's now: a trashed document of it lets go."""
    await tx.execute("DELETE FROM library_ignored WHERE library_book_id = ?", (rel_id,))
    await tx.execute(
        "UPDATE documents SET library_book_id = NULL WHERE library_book_id = ? AND deleted_at IS NOT NULL", (rel_id,)
    )


async def _remove_duplicate_imports(app: FastAPI, db: Database) -> int:
    """Repairs the fallout of the pre-lock overlapping-sync bug: for every
    library_book_id with more than one document, keeps the best one (a
    `ready` doc over one still extracting, then the oldest) and deletes the
    rest the same way `DELETE /api/docs/{id}` does. Returns how many were
    removed. Docs a user uploaded by hand (library_book_id NULL) are never
    touched. A book in the trash is no duplicate of one that isn't: it only
    lets go of the file (#356)."""
    cur = await db.execute(
        "SELECT id, library_book_id, status, deleted_at FROM documents "
        "WHERE library_book_id IS NOT NULL ORDER BY created_at, id"
    )
    by_book: dict[str, list[aiosqlite.Row]] = {}
    for row in await cur.fetchall():
        by_book.setdefault(row["library_book_id"], []).append(row)

    extra: list[str] = []
    freed: list[str] = []
    for rel_id, rows in by_book.items():
        live = [r for r in rows if r["deleted_at"] is None]
        if live and len(live) < len(rows):
            freed.append(rel_id)
            rows = live
        if len(rows) < 2:
            continue
        keep = next((r for r in rows if r["status"] == "ready"), rows[0])
        for row in rows:
            if row["id"] == keep["id"]:
                continue
            _log.info("removing duplicate library import %s of %r (keeping %s)", row["id"], rel_id, keep["id"])
            extra.append(row["id"])
    if freed:
        async with db.transaction() as tx:
            for rel_id in freed:
                await _release_from_trash(tx, rel_id)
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
    how many Rescan/Settings/startup syncs overlap.

    A folder that doesn't answer raises `LibraryUnreachable`; it is
    remembered for `library_status` and a sync is tried again every
    `RETRY_INTERVAL_S` until one gets through."""
    async with _sync_lock(app):
        try:
            result = await _sync_library_locked(app)
        except library_scan.LibraryUnreachable as exc:
            await _set_status(app, LibraryStatus(reachable=False, detail=exc.detail))
            _start_retry(app)
            raise
        except library_scan.LibraryScanError:
            # Not configured, or not a folder: that is the answer, not a
            # folder that doesn't answer.
            await _set_status(app, LibraryStatus(reachable=True))
            raise
    await _set_status(app, LibraryStatus(reachable=True))
    return result


def library_status(app: FastAPI) -> LibraryStatus:
    """Whether the last sync could reach the folder (yes before any)."""
    return getattr(app.state, "library_status", None) or LibraryStatus(reachable=True)


async def _set_status(app: FastAPI, status: LibraryStatus) -> None:
    if status == library_status(app):
        return
    app.state.library_status = status
    if status.reachable:
        _log.info("the library folder answers again")
    else:
        _log.warning("%s -- syncing it again every %.0f s until it answers", status.detail, RETRY_INTERVAL_S)
    bus = getattr(app.state, "bus", None)
    if bus is not None:
        await bus.publish(GLOBAL_TOPIC, "library.status", status.model_dump())


def _start_retry(app: FastAPI) -> None:
    task: asyncio.Task[None] | None = getattr(app.state, "library_retry_task", None)
    if task is not None and not task.done():
        return
    app.state.library_retry_task = asyncio.create_task(_retry_until_reachable(app))


async def stop_retry(app: FastAPI) -> None:
    """Cancels the retry of a folder that didn't answer (app shutdown)."""
    app.state.library_tidy_due = False  # its task is about to be cancelled
    task: asyncio.Task[None] | None = getattr(app.state, "library_retry_task", None)
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _retry_until_reachable(app: FastAPI) -> None:
    while True:
        await asyncio.sleep(RETRY_INTERVAL_S)
        try:
            result = await sync_library(app)
        except library_scan.LibraryUnreachable:
            continue
        except Exception:
            _log.warning("library sync after the folder answered again failed", exc_info=True)
            return
        _log.info("library sync resumed: imported=%d (total=%d)", result.imported, result.total)
        return


async def _check_folder(library_path: Path) -> None:
    """Raises `LibraryUnreachable` unless the folder itself answers."""
    await library_io.run(library_path, os.stat, library_path)


async def _scan(library_path: Path) -> list[str]:
    book_ids = await library_io.run(library_path, library_scan.scan_library, library_path, progress=True)
    waiting = await asyncio.to_thread(backup.waiting_books, get_data_dir(), library_path)
    return [rel_id for rel_id in book_ids if rel_id not in waiting]


async def _sync_library_locked(app: FastAPI) -> LibrarySyncResult:
    db: Database = app.state.db
    library_path = await library_io.resolve_configured_library(db)
    deduplicated = await _remove_duplicate_imports(app, db)
    await _put_added_locked(app, library_path)

    book_ids = await _scan(library_path)

    # Books the user deleted from the app stay ignored (counted as skipped)
    # -- see `DELETE /api/docs/{id}` in routers/documents.py -- as long as
    # the file is still that book. First: a trashed document of a name that
    # is free again lets go of it here.
    ignored_ids = await _still_ignored(db, library_path, set(book_ids))
    existing_cur = await db.execute(
        "SELECT library_book_id FROM documents WHERE library_book_id IS NOT NULL"
    )
    existing_ids = {row["library_book_id"] for row in await existing_cur.fetchall()} | ignored_ids

    moved = await _move_renamed_books(app, library_path, book_ids, existing_ids)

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
        except library_scan.LibraryUnreachable:
            # One bad file (EIO on a bad sector) or the whole share? The
            # folder tells: if it doesn't answer either, stop the sync.
            await _check_folder(library_path)
            _log.warning("failed to auto-import library book %r", rel_id, exc_info=True)
            errors += 1
        except Exception:
            _log.warning("failed to auto-import library book %r", rel_id, exc_info=True)
            errors += 1

    # Books imported on an earlier sync that have since gained/updated a
    # KOReader sidecar (a fresh copy off the Kindle). Books imported just
    # now aren't `ready` yet -- extraction applies their sidecar itself
    # once text.json exists (see services/extraction.py).
    positions_updated = await koreader_sidecar.apply_all_sidecars(db, library_path)

    # Last: everything above goes by the names the files had.
    try:
        await _tidy_locked(app, library_path)
    except library_scan.LibraryUnreachable:
        raise
    except Exception:
        _log.warning("tidying the library folder failed", exc_info=True)

    return LibrarySyncResult(
        imported=imported,
        skipped=skipped,
        total=len(book_ids),
        errors=errors,
        deduplicated=deduplicated,
        positions_updated=positions_updated,
        moved=len(moved),
    )


# ---- books added in the app (services/library_add.py) ------------------------


async def _put_added_locked(app: FastAPI, library_path: Path) -> bool:
    done = await library_add.put_added_books(app.state.db, library_path)
    if done:
        await app.state.bus.publish(GLOBAL_TOPIC, "library.placed", {"doc_ids": done})
    return bool(done)


async def put_added(app: FastAPI, asked: str | None = None) -> None:
    """A book added in the app was read in: its file goes into the library
    folder. One that can't be reached gets it when it answers again.

    `asked`: the user just moved this book there, so they hear it
    (`library.not_placed`) when that didn't work."""
    await _put_added(app)
    if asked is None:
        return
    row = await (await app.state.db.execute(
        "SELECT title FROM documents WHERE id = ? AND to_library = 1 AND library_book_id IS NULL "
        "AND status = 'ready' AND deleted_at IS NULL", (asked,)
    )).fetchone()
    if row is not None:
        await app.state.bus.publish(GLOBAL_TOPIC, "library.not_placed", {"doc_id": asked, "title": row["title"]})


async def book_opened(app: FastAPI) -> None:
    """A book was only opened, not added. When its file is one in the library
    folder that no sync has seen yet, it is a library book all the same."""
    db: Database = app.state.db
    async with _sync_lock(app):
        try:
            library_path = await library_io.resolve_configured_library(db)
            book_ids = await _scan(library_path)
            cur = await db.execute(
                "SELECT library_book_id FROM documents WHERE library_book_id IS NOT NULL "
                "UNION SELECT library_book_id FROM library_ignored"
            )
            await _move_renamed_books(app, library_path, book_ids, {r["library_book_id"] for r in await cur.fetchall()})
        except library_scan.LibraryScanError:
            return  # no folder, or not in reach: the next sync does it
        except Exception:
            _log.warning("looking for an opened book in the library folder failed", exc_info=True)


async def _put_added(app: FastAPI) -> None:
    async with _sync_lock(app):
        try:
            if await _put_added_locked(app, await library_io.resolve_configured_library(app.state.db)):
                tidy_soon(app)
        except library_scan.LibraryUnreachable as exc:
            await _set_status(app, LibraryStatus(reachable=False, detail=exc.detail))
            _start_retry(app)
        except library_scan.LibraryScanError:
            return  # no folder (any more)
        except Exception:
            _log.warning("putting an added book in the library folder failed", exc_info=True)


# ---- keeping the folder tidy (services/library_tidy.py) ----------------------

# An import ends a book at a time; one look at the folder does for several.
TIDY_DELAY_S = 1.0


# Per kind of tidying: its switch, and the folder the user agreed to it for.
_NAMES = ("organize_library", "tidied_folder")
_FOLDERS = ("collection_folders", "collection_folders_in")


async def _tidy_settings(db: Reads, library_path: Path, kind: tuple[str, str]) -> tuple[bool, bool]:
    """`(on, agreed to for this folder)`."""
    row = await (await db.execute("SELECT * FROM settings WHERE id = 1")).one()
    return bool(row[kind[0]]), row[kind[1]] == str(library_path)


async def _tidy_locked(app: FastAPI, library_path: Path) -> None:
    """Tidies the folder if that is on. In a folder the user hasn't agreed to
    it for, nothing is renamed: the library page shows what would be. One
    with nothing to rename (a new, empty one) needs no asking."""
    db: Database = app.state.db
    if await _may_tidy(db, library_path, _NAMES, library_tidy.plan):
        await library_tidy.apply(db, library_path, await library_tidy.plan(db, library_path))
    if await _may_tidy(db, library_path, _FOLDERS, library_folders.plan):
        await library_folders.apply(db, library_path, await library_folders.plan(db, library_path))


async def _may_tidy(
    db: Database,
    library_path: Path,
    kind: tuple[str, str],
    make_plan: Callable[[Reads, Path], Awaitable[library_tidy.Plan]],
) -> bool:
    on, agreed = await _tidy_settings(db, library_path, kind)
    if not on or agreed:
        return on
    plan = await make_plan(db, library_path)
    if plan.moves or plan.pending:
        return False
    await _agree(db, library_path, kind)
    return True


async def _agree(db: Database, library_path: Path, kind: tuple[str, str]) -> None:
    async with db.transaction() as tx:
        await tx.execute(f"UPDATE settings SET {kind[0]} = 1, {kind[1]} = ? WHERE id = 1", (str(library_path),))


async def book_read(app: FastAPI, doc_id: str) -> None:
    """Called when a book was read in (`app.state.on_book_read`): only now is
    its title known, so a library book's file can get its name, and one that
    was added in the app goes into the folder."""
    row = await (await app.state.db.execute(
        "SELECT library_book_id, to_library FROM documents WHERE id = ?", (doc_id,)
    )).fetchone()
    if row is not None and row["library_book_id"]:
        tidy_soon(app)
    elif row is not None and row["to_library"]:
        await put_added(app)


def tidy_soon(app: FastAPI) -> None:
    """Tidies in the background: a book was read in, its details were edited,
    or tidying was turned on. Does nothing if one is about to start."""
    if getattr(app.state, "library_tidy_due", False):
        return
    app.state.library_tidy_due = True
    task = asyncio.create_task(_tidy_later(app))
    app.state.background_tasks.add(task)
    task.add_done_callback(app.state.background_tasks.discard)


async def _tidy_later(app: FastAPI) -> None:
    try:
        await asyncio.sleep(TIDY_DELAY_S)
    finally:
        app.state.library_tidy_due = False
    async with _sync_lock(app):
        try:
            await _tidy_locked(app, await library_io.resolve_configured_library(app.state.db))
        except library_scan.LibraryScanError:
            return  # no folder, or not in reach: the next sync does it
        except Exception:
            _log.warning("tidying the library folder failed", exc_info=True)
    await _announce_tidy(app)


async def _announce_tidy(app: FastAPI) -> None:
    await app.state.bus.publish(GLOBAL_TOPIC, "library.tidy", {})


async def tidy_preview(app: FastAPI) -> library_tidy.LibraryTidy:
    db: Database = app.state.db
    library_path = await library_io.resolve_configured_library(db)
    on, agreed = await _tidy_settings(db, library_path, _NAMES)
    plan = await library_tidy.plan(db, library_path)
    return library_tidy.LibraryTidy(
        enabled=on,
        confirmed=agreed,
        moves=[library_tidy.TidyMove(title=m.title, from_path=m.from_path, to_path=m.to_path) for m in plan.moves],
        pending=plan.pending,
        pdf=plan.pdf,
        calibre=plan.calibre,
        undoable=await library_tidy.moved_files(db, library_path),
    )


async def tidy_now(app: FastAPI) -> library_tidy.LibraryTidyResult:
    """The user agreed: tidy this folder now, and by itself from now on."""
    db: Database = app.state.db
    async with _sync_lock(app):
        library_path = await library_io.resolve_configured_library(db)
        plan = await library_tidy.plan(db, library_path)
        await _agree(db, library_path, _NAMES)
        moved, failed = await library_tidy.apply(db, library_path, plan)
    await _after_tidy(app)
    return library_tidy.LibraryTidyResult(moved=moved, failed=failed)


async def undo_tidy(app: FastAPI) -> library_tidy.LibraryTidyResult:
    """Puts the old names back and turns tidying off, or they would be gone
    again at the next sync."""
    db: Database = app.state.db
    async with _sync_lock(app):
        library_path = await library_io.resolve_configured_library(db)
        async with db.transaction() as tx:
            await tx.execute("UPDATE settings SET organize_library = 0, tidied_folder = NULL WHERE id = 1")
        restored, failed = await library_tidy.undo(db, library_path)
    await _after_tidy(app)
    return library_tidy.LibraryTidyResult(moved=restored, failed=failed)


async def folders_preview(app: FastAPI) -> library_tidy.LibraryTidy:
    db: Database = app.state.db
    library_path = await library_io.resolve_configured_library(db)
    on, agreed = await _tidy_settings(db, library_path, _FOLDERS)
    plan = await library_folders.plan(db, library_path)
    return library_tidy.LibraryTidy(
        enabled=on,
        confirmed=agreed,
        moves=[library_tidy.TidyMove(title=m.title, from_path=m.from_path, to_path=m.to_path) for m in plan.moves],
        pending=plan.pending,
        calibre=plan.calibre,
        uploads=await library_folders.uploads(db),
        undoable=await library_folders.placed_books(db),
    )


async def folders_now(app: FastAPI) -> library_tidy.LibraryTidyResult:
    """The user agreed: a folder for each collection, now and from now on."""
    db: Database = app.state.db
    async with _sync_lock(app):
        library_path = await library_io.resolve_configured_library(db)
        plan = await library_folders.plan(db, library_path)
        await _agree(db, library_path, _FOLDERS)
        moved, failed = await library_folders.apply(db, library_path, plan)
    await _after_tidy(app)
    return library_tidy.LibraryTidyResult(moved=moved, failed=failed)


async def undo_folders(app: FastAPI) -> library_tidy.LibraryTidyResult:
    """Every book back to the folder it came from, and collection folders off."""
    db: Database = app.state.db
    async with _sync_lock(app):
        library_path = await library_io.resolve_configured_library(db)
        async with db.transaction() as tx:
            await tx.execute(
                "UPDATE settings SET collection_folders = 0, collection_folders_in = NULL WHERE id = 1"
            )
        moved, failed = await library_folders.undo(db, library_path)
    await _after_tidy(app)
    return library_tidy.LibraryTidyResult(moved=moved, failed=failed)


async def _after_tidy(app: FastAPI) -> None:
    await app.state.bus.publish(GLOBAL_TOPIC, "settings.changed", {"reason": "settings"})
    await _announce_tidy(app)
