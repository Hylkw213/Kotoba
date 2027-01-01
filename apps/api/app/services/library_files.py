"""Collections, book details and reading settings as files in the library
folder, for a coding agent that only sees that folder (ADR 61).

    .kotoba/collections.json   the collections and their books, in order
    .kotoba/books.json         each book's title, author, series
    .kotoba/settings.json      how new books are read
    .kotoba/status.json        what Kotoba made of the last edit
    .kotoba/previous/          each file as it was before the last edit
    .kotoba/skill/SKILL.md     how to use them; .claude/skills links to it

The database stays the truth. `library_files.seen` keeps what the files said
when they were last in step, by book id, so a difference shows which side
changed: only what was changed in a file is applied, on top of what was changed
in the app. Then the files are written again. So stopping halfway costs nothing:
the next turn finds the same differences, already made or not.

Two computers can share the folder, and follow each other's collections. Titles
and settings are each computer's own, so `books.json` and `settings.json` say
which Kotoba wrote them (`written_by`): what another one wrote is no edit.

A file with a mistake in it is left as it is and nothing from it is applied;
the other files still are. A file that is gone is only written again.

The folder can be written by a program in a sandbox, so nothing here goes
through a link that leads out of it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import stat
import sys
import tempfile
import time
import unicodedata
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ValidationError

from app.db import Database, Reads, Transaction
from app.models import DocumentDetailsUpdate
from app.services import book_details, doc_language, library_io, library_scan, library_sync
from app.services.events import GLOBAL_TOPIC
from app.services.own_order import reordered

_log = logging.getLogger(__name__)

# Looked at this often: a change shows within moments, and it also works on a
# network share, where the system doesn't tell about changes.
INTERVAL_S = 3.0
# While books are being read in, what the app has changes all the time. The
# files then follow it this often: for a big library that is a lot to write.
WHILE_READING_IN_S = 30.0
MAX_BYTES = 32 << 20  # some 90,000 books
DIR = ".kotoba"
SKILL_NAME = "kotoba-library"
COLLECTIONS, BOOKS, SETTINGS = "collections.json", "books.json", "settings.json"
FILES = (COLLECTIONS, BOOKS, SETTINGS)
DETAILS = ("title", "author", "series", "series_index")
# What may be set from the folder: how books are read. Nothing that moves or
# deletes files, and nothing about this computer.
SETTING_NAMES = (
    "default_engine_id", "default_voice_id", "default_speed",
    "default_skip_captions", "default_skip_footnotes", "default_skip_tables",
    "default_skip_front_matter", "default_skip_references",
    "skip_credits", "start_at_body", "auto_rewind", "skip_back_s", "skip_forward_s",
)  # fmt: skip


class FileProblem(BaseModel):
    file: str
    problem: str


class LibraryFilesStatus(BaseModel):
    """`GET /api/library/files`: what is wrong with the files, if anything."""

    problems: list[FileProblem]


class BadFile(Exception):
    """Nothing of this file is applied; the message is for whoever edited it."""


class UnknownBook(BadFile):
    """It may only not be read in yet."""


@dataclass
class Shelf:
    id: str | None  # None: a new one
    name: str
    books: list[str] = field(default_factory=list)  # document ids


@dataclass
class AppState:
    """What the files would say now."""

    paths: dict[str, str]  # file in the folder -> document id
    shelves: list[Shelf]
    details: dict[str, dict[str, Any]]  # by document id
    settings: dict[str, Any]


def name_key(name: str) -> str:
    """As `routers/collections.py` compares names."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


# ---- what the app has --------------------------------------------------------


async def read_books(db: Reads) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    cur = await db.execute(
        "SELECT * FROM documents WHERE library_book_id IS NOT NULL AND deleted_at IS NULL "
        "ORDER BY library_book_id, created_at, id"
    )
    paths: dict[str, str] = {}
    details: dict[str, dict[str, Any]] = {}
    for row in await cur.fetchall():
        if row["library_book_id"] in paths:
            continue
        paths[row["library_book_id"]] = row["id"]
        details[row["id"]] = {
            "title": row["title"], **book_details.effective(row), "language": doc_language.effective(row)
        }
    return paths, details


async def read_shelves(db: Reads, known: set[str]) -> list[Shelf]:
    """The collections, with only the `known` books. Two that share a name
    (made before that was refused) are told apart by a number."""
    cur = await db.execute("SELECT id, name FROM collections ORDER BY sort_order, created_at, id")
    shelves: list[Shelf] = []
    taken: set[str] = set()
    for row in await cur.fetchall():
        name, n = row["name"], 2
        while name_key(name) in taken:
            name, n = f"{row['name']} ({n})", n + 1
        taken.add(name_key(name))
        shelves.append(Shelf(row["id"], name))
    by_id = {s.id: s for s in shelves}
    cur = await db.execute(
        "SELECT collection_id, document_id FROM collection_items ORDER BY sort_order, added_at, document_id"
    )
    for row in await cur.fetchall():
        if row["document_id"] in known and row["collection_id"] in by_id:
            by_id[row["collection_id"]].books.append(row["document_id"])
    return shelves


# ---- what a file says --------------------------------------------------------


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, value in pairs:
        if name in out:
            raise BadFile(f"“{name}” is in it twice.")
        out[name] = value
    return out


def parse(raw: bytes, top: str) -> tuple[dict[str, Any], str | None]:
    """What it says, and its `written_by`."""
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise BadFile(f"This isn't valid JSON: {exc}") from None
    if not isinstance(data, dict) or not isinstance(data.get(top), dict):
        raise BadFile(f"It has to be an object with “{top}” in it, which is an object too.")
    by = data.get("written_by")
    return data[top], by if isinstance(by, str) else None


def stamp(computer: str, top: str, data: dict[str, Any]) -> str:
    """`written_by`: which Kotoba, and exactly what. After an edit it doesn't
    fit what the file says any more."""
    return f"{computer}:{hashlib.sha256(_json({top: data})).hexdigest()[:16]}"


def _unsigned(raw: bytes, top: str) -> bytes:
    """To put in `previous`: copied back from there, it is an edit."""
    try:
        return _json({top: parse(raw, top)[0]})
    except (BadFile, UnicodeEncodeError):
        return raw


@dataclass
class Names:
    """Which book a file name in a file means (`find`)."""

    seen: dict[str, str]  # when the file was written; "" for one not known here
    now: dict[str, str]
    # What books were called before that. Only once the folder was read in: a
    # new book can have the name by now.
    old: dict[str, str] | None = None
    lenient: bool = False

    @cached_property
    def _live(self) -> set[str]:
        return set(self.now.values())

    @cached_property
    def _composed(self) -> dict[str, str]:
        return {unicodedata.normalize("NFC", path): doc_id for path, doc_id in self.now.items()}

    def find(self, path: str) -> str | None:
        """By the name it had when the file was written first: Kotoba or the
        user may have moved it since. None for a book that was deleted in the
        app meanwhile."""
        for names in (self.seen, self.now, self.old or {}):
            if names.get(path) in self._live:
                return names[path]
        # An é can be stored in two ways that look the same.
        if self.old is not None and (doc_id := self._composed.get(unicodedata.normalize("NFC", path))) is not None:
            return doc_id
        if path in self.seen or self.lenient:
            return None
        raise UnknownBook(f"There is no book “{path}” in Kotoba. Use the file names in books.json.")


def _storable(text: str) -> bool:
    """Not half of a character, as `"\\ud800"` in JSON is, nor a NUL."""
    try:
        return b"\0" not in text.encode()
    except UnicodeEncodeError:
        return False


def read_collections(data: dict[str, Any], book_names: Names) -> list[Shelf]:
    out: list[Shelf] = []
    names: set[str] = set()
    for given, books in data.items():
        name = " ".join(given.split())
        # A little over the app's 100: room for the number of `read_shelves`.
        if not name or len(name) > 110 or not _storable(name):
            raise BadFile(f"{given[:120]!a} can't be the name of a collection: use 1 to 100 characters.")
        if name_key(name) in names:
            raise BadFile(f"There are two collections called “{name}”.")
        names.add(name_key(name))
        if not isinstance(books, list) or not all(isinstance(b, str) for b in books):
            raise BadFile(f"“{name}” has to be a list of file names.")
        found = (book_names.find(b) for b in books)
        out.append(Shelf(None, name, list(dict.fromkeys(b for b in found if b is not None))))
    return out


# ---- putting both sides together ---------------------------------------------


def merge_order(app: list[str], seen: list[str], file: list[str]) -> list[str]:
    """`app` in the order of `file` if that was changed there, or else with only
    what is new in `file` put where it is there."""
    in_app, in_seen, in_file = set(app), set(seen), set(file)
    if [x for x in file if x in in_seen] != [x for x in seen if x in in_file]:
        return [x for x in file if x in in_app] + [x for x in app if x not in in_file]
    kept = [x for x in app if x in in_seen or x not in in_file]
    places = set(kept)
    new_after: dict[str | None, list[str]] = {}
    last = None
    for x in file:
        if x in places:
            last = x
        elif x in in_app:
            new_after.setdefault(last, []).append(x)
    return new_after.get(None, []) + [y for x in kept for y in (x, *new_after.get(x, []))]


def merge_shelves(app: list[Shelf], seen: list[Shelf], file: list[Shelf]) -> list[Shelf]:
    """The collections as they should be: `app`, plus what changed from `seen`
    to `file`. One that is in neither `file` nor the answer was deleted there."""
    seen_by_name = {name_key(s.name): s for s in seen}
    was = [seen_by_name.get(name_key(f.name)) for f in file]
    left = [s for s in seen if not any(s is w for w in was)]
    for i, f in enumerate(file):
        # Another name for the same books: renamed, not deleted and made again.
        if was[i] is None and f.books:
            match = next((s for s in left if set(s.books) == set(f.books)), None)
            if match is not None:
                was[i] = match
                left.remove(match)
    # Empty ones look alike, but can have books the files don't show.
    empty = [i for i, f in enumerate(file) if was[i] is None and not f.books]
    if len(empty) == 1 and len(match_empty := [s for s in left if not s.books]) == 1:
        was[empty[0]] = match_empty[0]
        left.remove(match_empty[0])

    result = [Shelf(s.id, s.name, list(s.books)) for s in app]
    by_id = {s.id: s for s in result}

    def named(name: str) -> Shelf | None:
        return next((s for s in result if name_key(s.name) == name_key(name)), None)

    in_file_order: list[Shelf] = []
    for f, old in zip(file, was, strict=True):
        before = old.books if old else []
        had, has = set(before), set(f.books)
        added = [b for b in f.books if b not in had]
        shelf = by_id.get(old.id) if old else None
        if shelf is None:
            if old and not added:
                continue  # deleted in the app, and nothing new in the file
            shelf = named(f.name)
            if shelf is None:
                shelf = Shelf(None, f.name)
                result.append(shelf)
        elif old and f.name != old.name and named(f.name) in (None, shelf):
            shelf.name = f.name
        books = [b for b in shelf.books if b in has or b not in had]
        there = set(books)
        shelf.books = merge_order(books + [b for b in added if b not in there], before, f.books)
        if not any(shelf is s for s in in_file_order):
            in_file_order.append(shelf)

    for old in left:
        shelf = by_id.get(old.id)
        if shelf is None:
            continue
        deleted = set(old.books)
        shelf.books = [b for b in shelf.books if b not in deleted]
        if not shelf.books:  # else the app put another book in it since
            result.remove(shelf)
    keys = {str(id(s)): s for s in result}
    order = merge_order(
        list(keys),
        [str(id(by_id[s.id])) for s in seen if s.id in by_id],
        [str(id(s)) for s in in_file_order],
    )
    return [keys[k] for k in order]


async def save_shelves(tx: Transaction, app: list[Shelf], wanted: list[Shelf], known: set[str]) -> bool:
    """Writes the difference; False when there is none. Books the files don't
    show (an upload, one in the trash) stay in their collections."""
    if app == wanted:
        return False
    now = datetime.now(UTC).isoformat()
    before = {s.id: s for s in app}
    for cid in set(before) - {s.id for s in wanted}:
        cur = await tx.execute(
            "SELECT ci.document_id FROM collection_items ci JOIN documents d ON d.id = ci.document_id "
            "WHERE ci.collection_id = ? AND d.deleted_at IS NULL", (cid,)
        )
        if all(r["document_id"] in known for r in await cur.fetchall()):
            await tx.execute("DELETE FROM collections WHERE id = ?", (cid,))
        else:
            await tx.executemany(
                "DELETE FROM collection_items WHERE collection_id = ? AND document_id = ?",
                [(cid, b) for b in before[cid].books],
            )
    for n, shelf in enumerate(wanted):
        old = before.get(shelf.id) if shelf.id else None
        cid = shelf.id or uuid.uuid4().hex
        if old is None:
            await tx.execute(
                "INSERT INTO collections (id, name, sort_order, created_at) VALUES (?, ?, ?, ?)", (cid, shelf.name, n, now)
            )
        else:
            await tx.execute("UPDATE collections SET sort_order = ? WHERE id = ?", (n, cid))
            if shelf.name != old.name:
                await tx.execute("UPDATE collections SET name = ? WHERE id = ?", (shelf.name, cid))
        had = old.books if old else []
        if had == shelf.books:
            continue
        wants = set(shelf.books)
        await tx.executemany(
            "DELETE FROM collection_items WHERE collection_id = ? AND document_id = ?",
            [(cid, b) for b in had if b not in wants],
        )
        cur = await tx.execute(
            "SELECT document_id FROM collection_items WHERE collection_id = ? ORDER BY sort_order, added_at, document_id", (cid,)
        )
        there = [r["document_id"] for r in await cur.fetchall()]
        known_there = set(there)
        order = reordered(there + [b for b in shelf.books if b not in known_there], shelf.books)
        await tx.executemany(
            "INSERT INTO collection_items (collection_id, document_id, sort_order, added_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (collection_id, document_id) DO UPDATE SET sort_order = excluded.sort_order",
            [(cid, b, i, now) for i, b in enumerate(order)],
        )
    return True


# ---- the files themselves (blocking: through `library_io.run`) ----------------


@contextmanager
def _folder(root: Path, *parts: str, make: bool = False) -> Iterator[Path]:
    """A folder inside the library folder, that no link leads out of. A program
    in the folder can put a link there at any moment, so on Linux what is
    looked at is the open folder, and that one is used."""
    if sys.platform != "linux":
        top = os.path.realpath(root) + os.sep
        for n in range(1, len(parts) + 1):
            step = root.joinpath(*parts[:n])
            if not os.path.realpath(step).startswith(top):
                raise BadFile(f"{'/'.join(parts[:n])} leads out of the library folder.")
            if make:
                step.mkdir(exist_ok=True)
        yield root.joinpath(*parts)
        return
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        top = os.readlink(f"/proc/self/fd/{fd}").rstrip("/") + "/"
        for n, part in enumerate(parts, 1):
            if make:
                with suppress(FileExistsError):
                    os.mkdir(part, dir_fd=fd)
            inner = os.open(part, os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = inner
            if not os.readlink(f"/proc/self/fd/{fd}").startswith(top):
                raise BadFile(f"{'/'.join(parts[:n])} leads out of the library folder.")
        yield Path(f"/proc/self/fd/{fd}")
    finally:
        os.close(fd)


Signature = tuple[Any, ...]


def _stat_signature(st: os.stat_result) -> Signature:
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _signature(root: Path) -> dict[str, Signature | None]:
    """Differs when a file was saved, or another folder was mounted there."""
    st = os.stat(root)
    out: dict[str, Signature | None] = {"": (st.st_dev, st.st_ino)}
    for name in FILES:
        try:
            out[name] = _stat_signature(os.lstat(root / DIR / name))
        except (FileNotFoundError, NotADirectoryError):
            out[name] = None
    return out


def _is_empty(root: Path) -> bool:
    with os.scandir(root) as entries:
        return all(e.name.startswith(".") for e in entries)


def _read_in(where: Path, name: str) -> bytes | None:
    path = where / name
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise BadFile("It has to be a plain file, not a link.")
        # Looked at again when it is open: it can be another one by now.
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise BadFile("It has to be a plain file, not a link.")
            if st.st_size > MAX_BYTES:
                raise BadFile("It is too big.")
            return f.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None


def _read(root: Path, name: str) -> bytes | None:
    try:
        with _folder(root, DIR) as where:
            return _read_in(where, name)
    except (FileNotFoundError, NotADirectoryError):
        return None


def _put(where: Path, name: str, data: bytes, only_if: Callable[[], bool] = lambda: True) -> Signature | None:
    """None, and nothing written, when `only_if` says so at the last moment."""
    fd, tmp = tempfile.mkstemp(prefix=f".{name}.", dir=where)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        with suppress(OSError):  # a USB drive or share without such rights
            os.chmod(tmp, 0o644)
        signature = _stat_signature(os.stat(tmp))
        if only_if():
            os.replace(tmp, where / name)
            return signature
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    Path(tmp).unlink(missing_ok=True)
    return None


def _write(root: Path, name: str, data: bytes, *folder: str) -> None:
    with _folder(root, *(folder or (DIR,)), make=True) as where:
        _put(where, name, data)


def _write_if_unchanged(root: Path, name: str, was: bytes | None, data: bytes) -> Signature | None:
    """None when somebody saved the file since it was read."""
    with _folder(root, DIR, make=True) as where:
        return _put(where, name, data, lambda: _read_in(where, name) == was)


def _put_skill(root: Path, put_before: str | None) -> str:
    """Kept up to date; the link an agent finds it by is only made the first
    time, so one the user deletes stays away. Returns what it put there
    (`put_before` the next time), to know a copy the user changed from ours."""
    text = (Path(__file__).parents[1] / "library_skill.md").read_bytes()
    digest = hashlib.sha256(text).hexdigest()
    with _folder(root, DIR, "skill", make=True) as where:
        if _read_in(where, "SKILL.md") != text:
            _put(where, "SKILL.md", text)
    if put_before is None:
        with _folder(root, ".claude", "skills", make=True) as where:
            if os.path.lexists(where / SKILL_NAME):
                return digest
            with suppress(OSError):
                os.symlink(os.path.join("..", "..", DIR, "skill"), where / SKILL_NAME, target_is_directory=True)
                return digest
        # Windows, or a share without links: a copy.
        _write(root, "SKILL.md", text, ".claude", "skills", SKILL_NAME)
    elif put_before != digest and not (root / ".claude" / "skills" / SKILL_NAME).is_symlink():
        with suppress(FileNotFoundError, NotADirectoryError), _folder(root, ".claude", "skills", SKILL_NAME) as where:
            if hashlib.sha256(_read_in(where, "SKILL.md") or b"").hexdigest() == put_before:
                _put(where, "SKILL.md", text)
    return digest


def _json(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()


def _problem(file: str, exc: Exception) -> FileProblem:
    """Without half characters, which can't be written down either."""
    text = f"Kotoba can't use it: {exc.strerror or exc}" if isinstance(exc, OSError) else str(exc)
    return FileProblem(file=file, problem=text.encode(errors="backslashreplace").decode()[:500])


# ---- keeping them in step ----------------------------------------------------


class LibraryFiles:
    """One per app. `read_settings` and `save_settings` are the settings
    page's own, with their checks."""

    def __init__(
        self,
        app: FastAPI,
        read_settings: Callable[[], Awaitable[dict[str, Any]]],
        save_settings: Callable[[dict[str, Any]], Awaitable[Any]],
    ) -> None:
        self._app = app
        self._db: Database = app.state.db
        self._read_settings = read_settings
        self._save_settings = save_settings
        self._wake = asyncio.Event()
        # What the last turn that finished saw: the folder and its files, and the app.
        self._last: tuple[Path, dict[str, Signature | None]] | None = None
        self._last_state: AppState | None = None
        self._last_version: int | None = None
        self._last_at = 0.0
        self._on_in: Path | None = None
        # The edits the folder was read in for, and whether all of it could be.
        self._synced_for: dict[tuple[Path, str], tuple[Signature | None, bool]] = {}
        # Digests of what was last written to each file, and of what the app
        # had then: see `_bring_in_step`.
        self._wrote: dict[str, str] = {}
        self._had: dict[str, str] = {}
        self.problems: list[FileProblem] = []

    def wake(self) -> None:
        self._last = None
        self._wake.set()

    async def library_was_restored(self) -> None:
        """A restored backup replaces everything, so what the files say is
        from before it: the app's side is written over them, once."""
        await self._save_seen({"app_wins": list(FILES)})

    async def run(self) -> None:
        while True:
            wait = INTERVAL_S
            self._wake.clear()
            try:
                await self.turn()
            except library_scan.LibraryUnreachable:
                wait = library_sync.RETRY_INTERVAL_S
            except library_scan.LibraryScanError:
                pass  # no folder
            except (BadFile, OSError) as exc:
                self._last = None  # looked at in full again, or this would stay when it is over
                if isinstance(exc, OSError):
                    exc = BadFile(f"Kotoba can't use this folder: {exc.strerror or exc}")
                await self._report([_problem(DIR, exc)])
            except Exception:
                _log.warning("keeping the files in the library folder in step failed", exc_info=True)
                wait = library_sync.RETRY_INTERVAL_S
            try:
                await asyncio.wait_for(self._wake.wait(), wait)
            except TimeoutError:
                pass

    async def turn(self) -> None:
        """Looks once, and does what there is to do."""
        row = await (await self._db.execute("SELECT library_files FROM settings WHERE id = 1")).one()
        if not row["library_files"]:
            await self._turned_off()
            return
        root = await library_io.resolve_configured_library(self._db)
        signature = await library_io.run(root, _signature, root)
        same_files = self._last == (root, signature)
        # Counts what the app writes: without any, there is nothing to compare.
        version = (await (await self._db.execute("PRAGMA data_version")).one())[0]
        if same_files and version == self._last_version:
            return
        if same_files and time.monotonic() - self._last_at < WHILE_READING_IN_S and await self._reading_in():
            return
        state = await self._state()
        if not (same_files and state == self._last_state):
            if state.paths and await library_io.run(root, _is_empty, root):
                # A share that isn't mounted leaves an empty folder. Files
                # written there, or left there before, are not the library's.
                return
            done = await self._bring_in_step(root, signature)
            if done is None:
                return
            signature, state = done
        self._last, self._last_state, self._last_version = (root, signature), state, version
        self._last_at = time.monotonic()

    async def _reading_in(self) -> bool:
        cur = await self._db.execute(
            "SELECT 1 FROM documents WHERE status IN ('uploaded', 'extracting') AND deleted_at IS NULL LIMIT 1"
        )
        return await cur.fetchone() is not None

    async def _turned_off(self) -> None:
        root, self._on_in, self._last = self._on_in, None, None
        if root is not None:
            self.problems = []
            off = {"on": False, "note": "Turned off in Kotoba's settings: changes to these files do nothing."}
            if await library_io.run(root, (root / DIR).is_dir):  # else the user threw it out
                await library_io.run(root, _write, root, "status.json", _json(off))

    async def _state(self, db: Reads | None = None) -> AppState:
        paths, details = await read_books(db or self._db)
        shelves = await read_shelves(db or self._db, set(details))
        settings = await self._read_settings()
        return AppState(paths, shelves, details, {k: settings[k] for k in SETTING_NAMES})

    async def _bring_in_step(
        self, root: Path, signature: dict[str, Signature | None]
    ) -> tuple[dict[str, Signature | None], AppState] | None:
        """The files and the app as they are now; None when there is more to
        do: a file was saved while this was at it, or couldn't be written."""
        seen = await self._load_seen()
        before_seen = json.dumps(seen)
        app_wins = set(seen.get("app_wins", ()))
        computer = seen.get("computer") or uuid.uuid4().hex[:12]
        if seen.get("folder") != str(root):
            # Another folder, or one from another computer: its collections
            # are added to those here. Its details and settings aren't taken.
            seen = {}
            self._wrote, self._had = {}, {}
        problems: list[FileProblem] = []
        edited: set[str] = set()
        others: set[str] = set()  # another computer's, as it wrote them
        failed = False
        raw: dict[str, bytes | None] = {}
        old_names: dict[str, str] = seen.get("old_names", {})
        # Per file, by digest: what was being written when the folder stopped
        # answering. It can have got there after all, and is no edit then.
        maybe: dict[str, dict[str, Any]] = seen.get("maybe", {})
        for name in FILES:
            try:
                raw[name] = data = await library_io.run(root, _read, root, name)
                if data is not None and (ours := maybe.get(name, {}).get(hashlib.sha256(data).hexdigest())):
                    seen[name] = ours
                if data is None or name in app_wins or (name not in seen and name != COLLECTIONS):
                    continue
                given, by = await asyncio.to_thread(parse, data, name.removesuffix(".json"))
                if name != COLLECTIONS and by and not by.startswith(f"{computer}:"):
                    await self._others_file(name, given, by, seen)
                    others.add(name)
                elif name in self._wrote and hashlib.sha256(data).hexdigest() != self._wrote[name]:
                    edited.add("")  # somebody waits for an answer, also when it changes nothing
                if await self._take(root, name, given, seen, old_names, signature):
                    edited.add(name)
            except (BadFile, OSError) as exc:
                problems.append(_problem(f"{DIR}/{name}", exc))
                failed |= isinstance(exc, OSError)

        state = await self._state()
        bad = {p.file.rpartition("/")[2] for p in problems}
        says = self._says(state)
        knows = {
            COLLECTIONS: {"paths": state.paths, "shelves": [[s.id, s.name, s.books] for s in state.shelves]},
            BOOKS: {"paths": state.paths, "details": state.details},
            SETTINGS: {"settings": state.settings},
        }
        after: dict[str, Any] = {"folder": str(root), "computer": computer}
        signature = dict(signature)
        unreachable: library_scan.LibraryUnreachable | None = None
        for name in FILES:
            top = name.removesuffix(".json")
            had = hashlib.sha256(_json(says[name])).hexdigest()
            # Left as it is until something changes here, or two computers
            # would write it in turn for ever.
            leave = name in others and name not in edited and self._had.get(name) == had
            if name in bad or leave:
                if name in seen:
                    after[name] = seen[name]
                continue
            data = _json({top: says[name]} | ({} if name == COLLECTIONS else {"written_by": stamp(computer, top, says[name])}))
            if data != raw[name]:
                try:
                    if (was := raw[name]) is not None and name not in seen:
                        await library_io.run(root, _write, root, name, _unsigned(was, top), DIR, "previous")
                    signature[name] = await library_io.run(root, _write_if_unchanged, root, name, raw[name], data)
                except (BadFile, OSError) as exc:
                    problems.append(_problem(f"{DIR}/{name}", exc))
                    signature[name] = None
                except library_scan.LibraryUnreachable as exc:  # what was written before is remembered
                    unreachable = exc
                    signature[name] = None
                    maybe.setdefault(name, {})[hashlib.sha256(data).hexdigest()] = knows[name]
                if signature[name] is None:
                    failed = True
                    if name in seen:
                        after[name] = seen[name]
                    continue
            after[name] = knows[name]
            maybe.pop(name, None)
            self._wrote[name], self._had[name] = hashlib.sha256(data).hexdigest(), had
        if left := [name for name in FILES if name in app_wins and name not in after]:
            after["app_wins"] = left
        if maybe:
            after["maybe"] = maybe
        live = set(state.details)
        for name in (COLLECTIONS, BOOKS):
            old_names |= {p: d for p, d in seen.get(name, {}).get("paths", {}).items() if state.paths.get(p) != d}
        after["old_names"] = {p: d for p, d in old_names.items() if d in live and p not in state.paths}
        if "skill" in seen:
            after["skill"] = seen["skill"]
        try:
            if unreachable:
                raise unreachable
            after["skill"] = await library_io.run(root, _put_skill, root, seen.get("skill"))
        except (BadFile, OSError, library_scan.LibraryUnreachable) as exc:
            # A `.claude` that is a file, or the user's own link to elsewhere.
            _log.info("no skill for coding agents in the library folder: %s", exc)
        if json.dumps(after) != before_seen:
            await self._save_seen(after)
        if unreachable:
            raise unreachable
        if edited or problems or self.problems or self._on_in != root:
            status = {
                "on": True,
                "last_read": datetime.now(UTC).isoformat(timespec="seconds"),
                "problems": [p.model_dump() for p in problems],
            }
            await library_io.run(root, _write, root, "status.json", _json(status))
        self._on_in = root
        await self._report(problems)
        return None if failed else (signature, state)

    @staticmethod
    def _says(state: AppState) -> dict[str, dict[str, Any]]:
        by_id = {doc_id: path for path, doc_id in state.paths.items()}
        return {
            COLLECTIONS: {s.name: [by_id[b] for b in s.books] for s in state.shelves},
            BOOKS: {path: state.details[doc_id] for path, doc_id in state.paths.items()},
            SETTINGS: state.settings,
        }

    async def _others_file(
        self, name: str, given: dict[str, Any], by: str, seen: dict[str, Any]
    ) -> None:
        """Another computer wrote it. Only what is changed in it after that is
        an edit, so what it says now is what the next turns compare with."""
        if seen[name].get("written_by") == by:
            return
        top = name.removesuffix(".json")
        if stamp(by.partition(":")[0], top, given) != by:
            raise BadFile(
                "Kotoba on another computer wrote this file, and it was changed before Kotoba here saw it. "
                "Delete it, and make the change again in the one Kotoba writes then."
            )
        if name == SETTINGS:
            seen[name] = {"settings": given, "written_by": by}
            return
        now, _details = await read_books(self._db)
        names = Names({}, now, lenient=True)
        paths = {path: names.find(path) or "" for path in given}
        seen[name] = {"paths": paths, "details": {paths[p] or p: d for p, d in given.items()}, "written_by": by}

    async def _take(
        self, root: Path, name: str, data: dict[str, Any], seen: dict[str, Any], old_names: dict[str, str],
        signature: dict[str, Signature | None],
    ) -> bool:
        """Applies what was changed in one file. True when anything was."""
        apply = {COLLECTIONS: self._take_collections, BOOKS: self._take_books, SETTINGS: self._take_settings}[name]
        saw = seen.get(name)
        edit = (root, name)

        def read_in() -> tuple[bool, bool]:
            """Whether the folder was read in for this edit, and all of it."""
            saved, everything = self._synced_for.get(edit, (None, False))
            done = saved is not None and saved == signature[name]
            return done, done and everything

        async def keep_previous() -> None:
            was = self._says(await self._state())[name]
            await library_io.run(root, _write, root, name, _json({name.removesuffix(".json"): was}), DIR, "previous")

        async def take() -> bool:
            now, _details = await read_books(self._db)
            # A folder that is new here can have collections of books that are
            # gone. Only when all of it was read in is that what they are.
            done, everything = read_in()
            names = Names((saw or {}).get("paths", {}), now, old_names if done else None, lenient=saw is None and everything)
            return await apply(data, saw, names, keep_previous)

        try:
            return await take()
        except UnknownBook:
            if read_in()[0]:
                raise
        # A book put in the folder together with the edit: read it in first.
        try:
            everything = (await library_sync.sync_library(self._app)).errors == 0
        except library_scan.LibraryScanError:
            raise
        except Exception:
            _log.warning("reading in the library folder for an edit failed", exc_info=True)
            everything = False
        self._synced_for[edit] = (signature[name], everything)
        return await take()

    async def _take_collections(
        self, data: dict[str, Any], seen: dict[str, Any] | None, names: Names, keep_previous: Callable[[], Awaitable[None]]
    ) -> bool:
        old = [Shelf(*s) for s in seen["shelves"]] if seen else []
        file = read_collections(data, names)
        if seen and [(s.name, s.books) for s in file] == [(s.name, s.books) for s in old]:
            return False
        known = set(names.now.values())
        # Or written by Kotoba, which was stopped before it could remember that.
        if [(s.name, s.books) for s in file] == [(s.name, s.books) for s in await read_shelves(self._db, known)]:
            return False
        await keep_previous()
        async with self._db.transaction() as tx:
            app = await read_shelves(tx, known)
            changed = await save_shelves(tx, app, merge_shelves(app, old, file), known)
        if changed:
            await self._app.state.bus.publish(GLOBAL_TOPIC, "collections.changed", {})
            library_sync.tidy_soon(self._app)
        return True

    async def _take_books(
        self, data: dict[str, Any], seen: dict[str, Any] | None, names: Names, keep_previous: Callable[[], Awaitable[None]]
    ) -> bool:
        if seen is None:
            return False
        todo: dict[str, dict[str, Any]] = {}
        for path, given in data.items():
            if not isinstance(given, dict):
                raise BadFile(f"“{path}” has to be an object.")
            doc_id = names.find(path)
            if doc_id is None:
                continue
            # A book that is new here has nothing to compare with.
            old = seen["details"].get(doc_id) or seen["details"].get(path, {})
            changed = {k: v for k, v in given.items() if k not in old or old[k] != v}
            if other := [k for k in changed if k not in DETAILS and (old or k != "language")]:
                raise BadFile(f"“{other[0]}” of “{path}” can't be changed here, only {', '.join(DETAILS)}.")
            changed.pop("language", None)
            if not changed:
                continue
            try:
                update = DocumentDetailsUpdate.model_validate(changed)
            except ValidationError as exc:
                raise BadFile(f"“{path}”: {exc.errors()[0]['loc'][0]}: {exc.errors()[0]['msg']}") from None
            if "title" in changed and not (update.title or "").strip():
                raise BadFile(f"“{path}”: the title can't be empty.")
            todo[doc_id] = {k: getattr(update, k) for k in changed}
        if not todo:
            return False
        await keep_previous()
        for doc_id, fields in todo.items():
            await book_details.apply_details(self._db, doc_id, fields)
        await self._app.state.bus.publish(GLOBAL_TOPIC, "settings.changed", {"reason": "books"})
        if any("title" in fields for fields in todo.values()):
            library_sync.tidy_soon(self._app)
        return True

    async def _take_settings(
        self, data: dict[str, Any], seen: dict[str, Any] | None, _names: Names, keep_previous: Callable[[], Awaitable[None]]
    ) -> bool:
        if seen is None:
            return False
        old = seen["settings"]
        changed = {k: v for k, v in data.items() if k not in old or old[k] != v}
        if other := [k for k in changed if k not in SETTING_NAMES]:
            raise BadFile(f"“{other[0]}” can't be changed here, only what was in the file.")
        if not changed:
            return False
        if empty := [k for k, v in changed.items() if v is None]:
            raise BadFile(f"“{empty[0]}” needs a value.")
        if "default_engine_id" in changed and "default_voice_id" not in changed:
            raise BadFile("Another “default_engine_id” needs a “default_voice_id” of that voice model with it.")
        await keep_previous()
        try:
            await self._save_settings(changed)
        except ValidationError as exc:
            raise BadFile(f"{exc.errors()[0]['loc'][0]}: {exc.errors()[0]['msg']}") from None
        except HTTPException as exc:
            raise BadFile(str(exc.detail)) from None
        return True

    async def _report(self, problems: list[FileProblem]) -> None:
        if problems == self.problems:
            return
        self.problems = problems
        for p in problems:
            _log.warning("%s in the library folder: %s", p.file, p.problem)
        await self._app.state.bus.publish(GLOBAL_TOPIC, "library.files", {})

    async def _load_seen(self) -> dict[str, Any]:
        row = await (await self._db.execute("SELECT seen FROM library_files WHERE id = 1")).fetchone()
        return json.loads(row["seen"]) if row else {}

    async def _save_seen(self, seen: dict[str, Any]) -> None:
        async with self._db.transaction() as tx:
            await tx.execute("INSERT OR REPLACE INTO library_files (id, seen) VALUES (1, ?)", (json.dumps(seen),))
