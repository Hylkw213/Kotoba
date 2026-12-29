"""Keeps the library folder readable: every book named after its title,
`Steve Jobs.epub` (ADR 0050), instead of the names downloads come with.

This module plans and does the renames; when they happen is up to
`services/library_sync.py` (after a sync, an import and "Edit details", and
only once the user has seen the first plan for a folder).

- A book stays in the folder it is in; only its name changes.
- A book is every file with its name in that folder: `Book.epub`, its
  `Book.mobi` and KOReader's `Book.sdr/` go together. Left behind, the `.mobi`
  would be imported as a new book and the reading position would be lost.
- Left alone: PDFs unless their title was filled in by hand (what a PDF says
  about itself is too often wrong), Word, text and Markdown files (they may be
  notes that link to each other), books Calibre keeps (it finds them by path),
  symlinks, and a book the user renamed after Kotoba did.

A file is never overwritten: a taken name gets " (2)". Every rename is kept in
`library_moves`, so `undo` can put all the old names back.
"""

from __future__ import annotations

import datetime
import logging
import os
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import aiosqlite
from pydantic import BaseModel

from app.db import Database, Reads, Transaction
from app.services import library_io, library_scan

_log = logging.getLogger(__name__)

# Well under the 255 bytes a file name may have, with room for " (2)" and an
# extension, and under Windows' 260 characters for a whole path.
_MAX_CHARS = 120
_MAX_BYTES = 200

# A PDF is never the book's best format next to one of these.
_LEAD_ORDER = (".epub", ".mobi", ".pdf")


# ---- names ----------------------------------------------------------------

_WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\.|$)", re.IGNORECASE)


def safe_name(text: str) -> str:
    """`text` as a file or folder name that works on Linux, Windows, macOS and
    a USB stick. Empty when nothing is left of it."""
    text = unicodedata.normalize("NFC", text)
    text = re.sub(r"\s*:\s+", " - ", text)
    text = re.sub(r"[:/\\|]", "-", text)
    text = text.replace('"', "'")
    text = re.sub(r"[<>?*]", "", text)
    text = "".join(c if not unicodedata.category(c).startswith("C") else " " for c in text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if len(text) > _MAX_CHARS or len(text.encode()) > _MAX_BYTES:
        cut = text[:_MAX_CHARS].encode()[:_MAX_BYTES].decode(errors="ignore")
        text = (cut.rsplit(" ", 1)[0] if " " in cut else cut).rstrip(" .,-")
    return f"{text}_" if _WINDOWS_RESERVED.match(text) else text


# ---- the plan --------------------------------------------------------------


@dataclass
class Book:
    """One `documents` row, as far as its file is concerned."""

    doc_id: str
    title: str
    title_by_hand: bool
    path: str  # library_book_id
    ready: bool
    trashed: bool
    placed_path: str | None  # what Kotoba last called it
    placed_folder: str | None = None  # see services/library_folders.py
    home_path: str | None = None


@dataclass
class Move:
    title: str
    from_path: str
    to_path: str
    # Every (from, to) of the book, relative to the folder; `from_path` first.
    files: list[tuple[str, str]]


@dataclass
class Plan:
    moves: list[Move] = field(default_factory=list)
    # Named right already: (doc id, path), to remember.
    placed: list[tuple[str, str]] = field(default_factory=list)
    pending: int = 0  # not read in yet, or being read: their title isn't known
    pdf: int = 0
    calibre: int = 0


@dataclass
class Entry:
    name: str
    is_dir: bool
    is_link: bool


def walk(root: Path, progress: Callable[[], None]) -> dict[str, list[Entry]]:
    """Every folder in the library (relative, "" is the folder itself) with
    what is in it. Links and junctions are listed but not followed, as in
    `library_scan.scan_library`."""
    out: dict[str, list[Entry]] = {}
    stack = [""]
    while stack:
        rel = stack.pop()
        progress()
        try:
            found = list(os.scandir(library_scan._long_path(root / rel)))
        except OSError as exc:
            if library_io.is_unreachable_error(exc):
                raise
            continue
        entries = out[rel] = []
        for e in found:
            link = e.is_symlink() or e.is_junction()
            is_dir = not link and e.is_dir(follow_symlinks=False)
            entries.append(Entry(e.name, is_dir, link))
            if is_dir:
                stack.append(f"{rel}/{e.name}" if rel else e.name)
    return out


def join(*parts: str) -> str:
    return "/".join(p for p in parts if p)


def members(entries: list[Entry], stem: str) -> list[Entry]:
    return [
        e
        for e in entries
        if (e.name == f"{stem}.sdr" if e.is_dir else PurePosixPath(e.name).stem == stem and "." in e.name)
    ]


def kept_by_calibre(tree: dict[str, list[Entry]], folder: str) -> bool:
    def has(where: str, name: str) -> bool:
        return any(e.name == name for e in tree.get(where, ()))

    if not folder or not has(folder, "metadata.opf"):
        return False
    parents = [str(p) for p in PurePosixPath(folder).parents]
    return any(has("" if p == "." else p, "metadata.db") for p in parents)


def taken_names(tree: dict[str, list[Entry]], books: list[Book], ignored: set[str]) -> set[str]:
    """What is there, without extension and whatever its case: on Windows
    "a.epub" is "A.epub"."""
    taken = {
        join(rel, PurePosixPath(e.name).stem).casefold()
        for rel, entries in tree.items()
        for e in entries
        # A folder can be in the way as well: a collection called "Emma.epub".
        if not e.is_dir or e.name.endswith(".sdr") or PurePosixPath(e.name).suffix.lower() in _LEAD_ORDER
    }
    # And the names of books whose file is gone or that are in the Trash: two
    # books with one path are one to a sync (#356).
    return taken | {str(PurePosixPath(path).with_suffix("")).casefold() for path in ignored.union(b.path for b in books)}


def by_file(books: list[Book]) -> list[tuple[tuple[str, str], list[Book]]]:
    """The books per (folder, name without extension): formats of one book."""
    groups: dict[tuple[str, str], list[Book]] = {}
    for book in books:
        path = PurePosixPath(book.path)
        folder = "" if str(path.parent) == "." else str(path.parent)
        groups.setdefault((folder, path.stem), []).append(book)
    return sorted(groups.items(), key=lambda g: g[0])


def make_plan(root: Path, books: list[Book], ignored: set[str], *, progress: Callable[[], None]) -> Plan:
    """Blocking: reads the folder, changes nothing."""
    tree = walk(root, progress)
    plan = Plan()
    taken = taken_names(tree, books, ignored)
    groups = dict(by_file(books))

    # Books in the folder that Kotoba has yet to import. Without them a full
    # folder it hasn't looked at would pass for one with nothing to rename.
    unread = {
        (rel, PurePosixPath(e.name).stem)
        for rel, entries in tree.items()
        for e in entries
        if not e.is_dir and PurePosixPath(e.name).suffix.lower() in _LEAD_ORDER and join(rel, e.name) not in ignored
    }
    plan.pending = len(unread - groups.keys())

    for (folder, stem), group in groups.items():
        entries = tree.get(folder, [])
        files_there = members(entries, stem)
        names = {join(folder, e.name) for e in files_there}
        if any(b.path not in names for b in group):
            continue  # the file is gone, or behind a link
        if any(b.trashed for b in group) or names & ignored or any(e.is_link for e in files_there):
            continue
        by_format = {PurePosixPath(b.path).suffix.lower(): b for b in group}
        suffix = next((s for s in _LEAD_ORDER if s in by_format), None)
        if suffix is None:
            continue  # Word, text or Markdown
        book = by_format[suffix]
        if kept_by_calibre(tree, folder):
            plan.calibre += 1
            continue
        if any(not b.ready for b in group):
            plan.pending += 1
            continue
        if book.placed_path is not None and PurePosixPath(book.placed_path).name != PurePosixPath(book.path).name:
            continue  # renamed by the user since; one only moved to another folder is still ours
        if suffix == ".pdf" and not book.title_by_hand:
            plan.pdf += 1
            continue
        title = safe_name(book.title)
        if not title:
            continue
        if re.fullmatch(re.escape(title) + r"( \(\d+\))?", stem):
            plan.placed.extend((b.doc_id, b.path) for b in group)
            continue
        new_stem, n = title, 1
        own = join(folder, stem).casefold()
        while (wanted := join(folder, new_stem).casefold()) in taken and wanted != own:
            n += 1
            new_stem = f"{title} ({n})"
        taken.add(wanted)
        files = [
            (join(folder, e.name), join(folder, f"{new_stem}{e.name[len(stem):]}"))
            for e in sorted(files_there, key=lambda e: join(folder, e.name) != book.path)
        ]
        plan.moves.append(Move(book.title, files[0][0], files[0][1], files))
    return plan


# ---- doing it ---------------------------------------------------------------


def _rename(root: Path, src: str, dst: str) -> None:
    a, b = library_scan._long_path(root / src), library_scan._long_path(root / dst)
    if os.path.lexists(b) and not os.path.samefile(a, b):  # the same file: only its case changes
        raise FileExistsError(f"{dst!r} is there already")
    b.parent.mkdir(parents=True, exist_ok=True)
    os.rename(a, b)


def move_files(root: Path, files: list[tuple[str, str]]) -> None:
    """All of a book's files, or none of them."""
    done: list[tuple[str, str]] = []
    try:
        for src, dst in files:
            _rename(root, src, dst)
            done.append((src, dst))
    except OSError:
        for src, dst in reversed(done):
            try:
                _rename(root, dst, src)
            except OSError:
                _log.warning("could not put %r back as %r", dst, src, exc_info=True)
        raise


async def read_books(db: Reads) -> tuple[list[Book], set[str]]:
    cur = await db.execute("SELECT * FROM documents WHERE library_book_id IS NOT NULL")
    rows = await cur.fetchall()
    books = [
        Book(
            doc_id=row["id"],
            title=row["title"],
            title_by_hand=bool(row["title_override"]),
            path=row["library_book_id"],
            ready=row["status"] == "ready",
            trashed=row["deleted_at"] is not None,
            placed_path=row["placed_path"],
            placed_folder=row["placed_folder"],
            home_path=row["home_path"],
        )
        for row in rows
        if row["status"] != "failed"
    ]
    # A book that can't be read has no details to go by, and never will.
    ignored = {row["library_book_id"] for row in rows if row["status"] == "failed"}
    cur = await db.execute("SELECT library_book_id FROM library_ignored")
    return books, ignored | {row["library_book_id"] for row in await cur.fetchall()}


async def plan(db: Reads, library_path: Path) -> Plan:
    books, ignored = await read_books(db)
    return await library_io.run(library_path, make_plan, library_path, books, ignored, progress=True)


async def repoint(tx: Transaction, src: str, dst: str) -> list[aiosqlite.Row]:
    """The documents of file `src` are now those of `dst`."""
    rows = await tx.execute_fetchall("SELECT id, filename FROM documents WHERE library_book_id = ?", (src,))
    for row in rows:
        # The extension says how the stored copy is read (#204): it stays.
        filename = PurePosixPath(dst).stem + PurePosixPath(row["filename"]).suffix
        await tx.execute(
            "UPDATE documents SET library_book_id = ?, filename = ? WHERE id = ?", (dst, filename, row["id"])
        )
    # Put in the trash while it was being moved.
    await tx.execute("UPDATE OR REPLACE library_ignored SET library_book_id = ? WHERE library_book_id = ?", (dst, src))
    return rows


async def apply(db: Database, library_path: Path, plan: Plan) -> tuple[int, int]:
    """Does what `plan` says, a book at a time. Returns how many were moved
    and how many failed. Stopped between a book's files and its rows, the
    next sync finds the book by its content (`_move_renamed_books`)."""
    async with db.transaction() as tx:
        await tx.executemany(
            "UPDATE documents SET placed_path = ? WHERE id = ? AND library_book_id = ?",
            [(path, doc_id, path) for doc_id, path in plan.placed],
        )
    moved = failed = 0
    for move in plan.moves:
        try:
            await library_io.run(library_path, move_files, library_path, move.files)
        except library_scan.LibraryUnreachable:
            raise
        except OSError:
            _log.warning("could not move library book %r to %r", move.from_path, move.to_path, exc_info=True)
            failed += 1
            continue
        now = datetime.datetime.now(datetime.UTC).isoformat()
        async with db.transaction() as tx:
            await tx.executemany(
                "INSERT INTO library_moves (folder, from_path, to_path, moved_at) VALUES (?, ?, ?, ?)",
                [(str(library_path), src, dst, now) for src, dst in move.files],
            )
            for src, dst in move.files:
                for row in await repoint(tx, src, dst):
                    await tx.execute("UPDATE documents SET placed_path = ? WHERE id = ?", (dst, row["id"]))
        _log.info("library book %r is now %r", move.from_path, move.to_path)
        moved += 1
    return moved, failed


async def moved_files(db: Reads, library_path: Path) -> int:
    cur = await db.execute("SELECT COUNT(*) FROM library_moves WHERE folder = ?", (str(library_path),))
    return (await cur.one())[0]


def _put_back(root: Path, now_at: str, was_at: str) -> bool:
    """False when it can't: the file isn't there any more, or something else
    has its old name."""
    try:
        # Not `lexists`: it also says "not there" when the share has dropped,
        # and `undo` would then forget the old name.
        os.lstat(library_scan._long_path(root / now_at))
        _rename(root, now_at, was_at)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        if library_io.is_unreachable_error(exc):
            raise
        _log.warning("could not put library file %r back as %r", now_at, was_at, exc_info=True)
        return False
    return True


async def undo(db: Database, library_path: Path) -> tuple[int, int]:
    """Gives every file Kotoba renamed in this folder its old name back, the
    last rename first. Returns how many files went back and how many couldn't."""
    cur = await db.execute(
        "SELECT id, from_path, to_path FROM library_moves WHERE folder = ? ORDER BY id DESC", (str(library_path),)
    )
    restored = failed = 0
    for row in await cur.fetchall():
        ok = await library_io.run(library_path, _put_back, library_path, row["to_path"], row["from_path"])
        async with db.transaction() as tx:
            if ok:
                await repoint(tx, row["to_path"], row["from_path"])
            await tx.execute("DELETE FROM library_moves WHERE id = ?", (row["id"],))
        restored, failed = restored + ok, failed + (not ok)
    async with db.transaction() as tx:
        await tx.execute("UPDATE documents SET placed_path = NULL")
    return restored, failed


# ---- what the api answers ------------------------------------------------------


class TidyMove(BaseModel):
    title: str
    from_path: str
    to_path: str


class LibraryTidy(BaseModel):
    """`GET /api/library/tidy`: what tidying the library folder would do.
    `GET /api/library/collection-folders`: the same for collection folders."""

    enabled: bool  # settings.organize_library, or settings.collection_folders
    # The user has agreed to it for this folder (or there was nothing to
    # rename in it): books are tidied by themselves from then on.
    confirmed: bool
    moves: list[TidyMove]
    # Books that stay as they are, and why.
    pending: int = 0
    pdf: int = 0
    calibre: int = 0
    # Only for collection folders: books in a collection that were uploaded,
    # so they have no file in the library folder.
    uploads: int = 0
    # Files that the `/undo` next to it would put back.
    undoable: int = 0


class LibraryTidyResult(BaseModel):
    moved: int
    failed: int
