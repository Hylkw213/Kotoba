"""A folder in the library folder for each collection, with its books in it
(ADR 52). Off by default; `services/library_sync.py` decides when it runs, as
for `services/library_tidy.py`, whose rules on what a book's files are, names
that are taken and what is left alone hold here too.

- A file can be in one folder. A book in several collections is in the folder
  of the one highest in the user's own order (Manage); in the app it is in all
  of them.
- Only books in a collection move. One that leaves its last collection goes
  back to where it was before (`documents.home_path`).
- A book that is already in its collection's folder, or in a folder inside it,
  stays there. So does one the user took out of it by hand, until its
  collections ask for another folder.
- A folder gets made for its first book, and goes when Kotoba moves the last
  one out.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from app.db import Database, Reads, Transaction
from app.services import library_io, library_scan, library_tidy
from app.services.library_tidy import Book, Plan, join, kept_by_calibre, members, safe_name, walk

_log = logging.getLogger(__name__)


@dataclass
class FolderMove(library_tidy.Move):
    folder: str  # it leaves this one
    placed_folder: str | None  # for a collection; None = back where it was
    home_path: str | None


def folder_name(collection: str) -> str:
    name = safe_name(collection).lstrip("~$. ") or "Collection"
    # `Book.sdr/` is where KOReader keeps its data on Book.
    return f"{name}_" if name.lower().endswith(".sdr") else name


def _wanted_folders(top: list[library_tidy.Entry], collections: list[tuple[str, set[str]]]) -> dict[str, tuple[int, str]]:
    """Per document, its folder and that folder's rank (0 is the highest)."""
    there = {e.name.casefold(): e for e in top}
    out: dict[str, tuple[int, str]] = {}
    for rank, (collection, doc_ids) in enumerate(collections):
        name = folder_name(collection)
        entry = there.get(name.casefold())
        if entry is not None and not entry.is_dir:
            continue  # a file or a link has that name: no folder to put books in
        folder = entry.name if entry else name
        for doc_id in doc_ids:
            out.setdefault(doc_id, (rank, folder))
    return out


def make_plan(
    root: Path,
    books: list[Book],
    collections: list[tuple[str, set[str]]],
    ignored: set[str],
    undo: bool = False,
    *,
    progress: Callable[[], None],
) -> Plan:
    """Blocking: reads the folder, changes nothing. `collections` is in the
    user's order. `undo`: everything Kotoba placed goes home."""
    tree = walk(root, progress)
    plan = Plan()
    wanted_by_doc = {} if undo else _wanted_folders(tree.get("", []), collections)
    taken = library_tidy.taken_names(tree, books, ignored)

    for (folder, stem), group in library_tidy.by_file(books):
        entries = tree.get(folder, [])
        files = members(entries, stem)
        names = {join(folder, e.name) for e in files}
        if any(b.path not in names for b in group) or any(e.is_link for e in files):
            continue  # gone, or a link
        if not undo and (any(b.trashed for b in group) or names & ignored):
            continue
        placed = next((b.placed_folder for b in group if b.placed_folder is not None), None)
        home = next((b.home_path for b in group if b.home_path is not None), None)
        is_placed = placed is not None and folder == placed
        wanted = min((wanted_by_doc[b.doc_id] for b in group if b.doc_id in wanted_by_doc), default=None)
        if wanted is not None:
            target = wanted[1]
            if f"{folder}/".casefold().startswith(f"{target}/".casefold()):
                continue
            if placed is not None and placed.casefold() == target.casefold():
                continue  # the user took it out
            if not is_placed or home is None:
                home = join(folder, stem)
        elif is_placed and home is not None:
            target = home.rpartition("/")[0]
        else:
            continue
        if kept_by_calibre(tree, folder):
            plan.calibre += 1
            continue
        if not undo and any(not b.ready for b in group):
            plan.pending += 1
            continue

        # A number it only got because its name was taken in the last folder goes.
        first = home.rpartition("/")[2]
        base = first if re.fullmatch(re.escape(first) + r" \(\d+\)", stem) else stem
        new_stem, n = base, 1
        while join(target, new_stem).casefold() in taken:
            n += 1
            new_stem = f"{base} ({n})"
        taken.add(join(target, new_stem).casefold())
        lead = group[0].path
        moves = [
            (join(folder, e.name), join(target, f"{new_stem}{e.name[len(stem):]}"))
            for e in sorted(files, key=lambda e: join(folder, e.name) != lead)
        ]
        plan.moves.append(
            FolderMove(
                group[0].title,
                moves[0][0],
                moves[0][1],
                moves,
                folder=folder,
                placed_folder=target if wanted else None,
                home_path=home if wanted else None,
            )
        )
    return plan


async def _collections(db: Reads) -> list[tuple[str, set[str]]]:
    cur = await db.execute(
        "SELECT c.id, c.name, ci.document_id FROM collections c JOIN collection_items ci ON ci.collection_id = c.id "
        "ORDER BY c.sort_order, c.created_at, c.id"  # as routers/collections.py lists them
    )
    out: dict[str, tuple[str, set[str]]] = {}
    for row in await cur.fetchall():
        out.setdefault(row["id"], (row["name"], set()))[1].add(row["document_id"])
    return list(out.values())


async def plan(db: Reads, library_path: Path, *, undo: bool = False) -> Plan:
    books, ignored = await library_tidy.read_books(db)
    collections = await _collections(db)
    return await library_io.run(
        library_path, make_plan, library_path, books, collections, ignored, undo, progress=True
    )


async def _keep_old_names(tx: Transaction, library_path: Path, src: str, dst: str) -> None:
    """`library_moves` says what a file was called; it was called that in the
    folder it is in now, so "Put the old names back" still finds it."""
    cur = await tx.execute(
        "SELECT id, from_path, to_path FROM library_moves WHERE folder = ? ORDER BY id DESC", (str(library_path),)
    )
    folder = dst.rpartition("/")[0]
    looking_for, now_at = src, dst
    for row in await cur.fetchall():
        if row["to_path"] != looking_for:
            continue
        was_at = join(folder, row["from_path"].rpartition("/")[2])
        await tx.execute("UPDATE library_moves SET from_path = ?, to_path = ? WHERE id = ?", (was_at, now_at, row["id"]))
        looking_for, now_at = row["from_path"], was_at


async def _record(tx: Transaction, library_path: Path, move: FolderMove) -> None:
    for src, dst in move.files:
        await _keep_old_names(tx, library_path, src, dst)
        for row in await library_tidy.repoint(tx, src, dst):
            cur = await tx.execute("SELECT placed_path FROM documents WHERE id = ?", (row["id"],))
            named = (await cur.one())["placed_path"]
            if named is not None and PurePosixPath(named).name == PurePosixPath(src).name:
                named = dst  # still the name Kotoba gave it
            await tx.execute(
                "UPDATE documents SET placed_folder = ?, home_path = ?, placed_path = ? WHERE id = ?",
                (move.placed_folder, move.home_path, named, row["id"]),
            )


def _remove_if_empty(root: Path, folder: str) -> None:
    try:
        os.rmdir(library_scan._long_path(root / folder))
    except OSError:
        pass  # something is in it


async def apply(db: Database, library_path: Path, plan: Plan) -> tuple[int, int]:
    """Does what `plan` says, a book at a time. Returns how many were moved
    and how many failed."""
    ours = {row[0] for row in await db.execute_fetchall(
        "SELECT DISTINCT placed_folder FROM documents WHERE placed_folder IS NOT NULL"
    )}
    left: set[str] = set()
    moved = failed = 0
    for move in plan.moves:
        assert isinstance(move, FolderMove)
        try:
            await library_io.run(library_path, library_tidy.move_files, library_path, move.files)
        except library_scan.LibraryUnreachable:
            raise
        except OSError:
            _log.warning("could not move library book %r to %r", move.from_path, move.to_path, exc_info=True)
            failed += 1
            continue
        async with db.transaction() as tx:
            await _record(tx, library_path, move)
        _log.info("library book %r is now %r", move.from_path, move.to_path)
        moved += 1
        if move.folder in ours:
            left.add(move.folder)
    for folder in left - {""}:
        await library_io.run(library_path, _remove_if_empty, library_path, folder)
    return moved, failed


async def undo(db: Database, library_path: Path) -> tuple[int, int]:
    """Every book Kotoba put in a collection's folder goes back to the folder
    it came from. One that can't stays known, so undoing can be tried again."""
    done = await apply(db, library_path, await plan(db, library_path, undo=True))
    async with db.transaction() as tx:
        # And the ones the user moved out by hand stay there, as their own.
        rows = await tx.execute_fetchall(
            "SELECT id, library_book_id, placed_folder FROM documents WHERE placed_folder IS NOT NULL"
        )
        for row in rows:
            if (row["library_book_id"] or "").rpartition("/")[0] != row["placed_folder"]:
                await tx.execute("UPDATE documents SET placed_folder = NULL, home_path = NULL WHERE id = ?", (row["id"],))
    return done


async def placed_books(db: Reads) -> int:
    cur = await db.execute(
        "SELECT library_book_id, placed_folder FROM documents "
        "WHERE placed_folder IS NOT NULL AND library_book_id IS NOT NULL"
    )
    return sum(r["library_book_id"].rpartition("/")[0] == r["placed_folder"] for r in await cur.fetchall())


async def uploads(db: Reads) -> int:
    cur = await db.execute(
        "SELECT COUNT(DISTINCT d.id) FROM documents d JOIN collection_items ci ON ci.document_id = d.id "
        "WHERE d.library_book_id IS NULL AND d.deleted_at IS NULL"
    )
    return (await cur.one())[0]
