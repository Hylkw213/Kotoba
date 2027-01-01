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

A file with a mistake in it is left as it is and nothing from it is applied;
the other files still are. A file that is gone is only written again.

The folder can be written by a program in a sandbox, so nothing here goes
through a link that leads out of it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import tempfile
import unicodedata
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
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
MAX_BYTES = 8 << 20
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


def parse(raw: bytes, top: str) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise BadFile(f"This isn't valid JSON: {exc}") from None
    if not isinstance(data, dict) or not isinstance(data.get(top), dict):
        raise BadFile(f"It has to be an object with “{top}” in it, which is an object too.")
    return data[top]


def _find(path: str, seen: dict[str, str], now: dict[str, str], live: set[str], lenient: bool) -> str | None:
    """The book a file name in a file means. By the name it had when the file
    was written first: Kotoba or the user may have moved it since. None for a
    book that was deleted in the app meanwhile."""
    if path in seen and seen[path] in live:
        return seen[path]
    if path in now:
        return now[path]
    if path in seen or lenient:
        return None
    raise UnknownBook(f"There is no book “{path}” in Kotoba. Use the file names in books.json.")


def _storable(text: str) -> bool:
    """Not half of a character, as `"\\ud800"` in JSON is, nor a NUL."""
    try:
        return b"\0" not in text.encode()
    except UnicodeEncodeError:
        return False


def read_collections(data: dict[str, Any], seen: dict[str, str], now: dict[str, str], lenient: bool) -> list[Shelf]:
    out: list[Shelf] = []
    names: set[str] = set()
    live = set(now.values())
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
        found = (_find(b, seen, now, live, lenient) for b in books)
        out.append(Shelf(None, name, list(dict.fromkeys(b for b in found if b is not None))))
    return out


# ---- putting both sides together ---------------------------------------------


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

    result = [Shelf(s.id, s.name, list(s.books)) for s in app]
    by_id = {s.id: s for s in result}

    def named(name: str) -> Shelf | None:
        return next((s for s in result if name_key(s.name) == name_key(name)), None)

    in_file_order: list[Shelf] = []
    for f, old in zip(file, was, strict=True):
        before = old.books if old else []
        added = [b for b in f.books if b not in before]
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
        removed = set(before) - set(f.books)
        books = [b for b in shelf.books if b not in removed]
        books += [b for b in added if b not in books]
        if f.books != before:
            books = [b for b in f.books if b in books] + [b for b in books if b not in f.books]
        shelf.books = books
        if not any(shelf is s for s in in_file_order):
            in_file_order.append(shelf)

    for old in left:
        shelf = by_id.get(old.id)
        if shelf is None:
            continue
        shelf.books = [b for b in shelf.books if b not in old.books]
        if not shelf.books:  # else the app put another book in it since
            result.remove(shelf)
    if [f.name for f in file] != [s.name for s in seen]:
        result = in_file_order + [s for s in result if not any(s is o for o in in_file_order)]
    return result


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
        await tx.executemany(
            "DELETE FROM collection_items WHERE collection_id = ? AND document_id = ?",
            [(cid, b) for b in had if b not in shelf.books],
        )
        cur = await tx.execute(
            "SELECT document_id FROM collection_items WHERE collection_id = ? ORDER BY sort_order, added_at, document_id", (cid,)
        )
        there = [r["document_id"] for r in await cur.fetchall()]
        order = reordered(there + [b for b in shelf.books if b not in there], shelf.books)
        await tx.executemany(
            "INSERT INTO collection_items (collection_id, document_id, sort_order, added_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (collection_id, document_id) DO UPDATE SET sort_order = excluded.sort_order",
            [(cid, b, i, now) for i, b in enumerate(order)],
        )
    return True


# ---- the files themselves (blocking: through `library_io.run`) ----------------


def _folder(root: Path, *parts: str, make: bool = False) -> Path:
    """A folder inside the library folder, that no link leads out of."""
    path = root.joinpath(*parts)
    if make:
        # One at a time: `mkdir(parents=True)` would go through a link.
        for n in range(1, len(parts) + 1):
            step = root.joinpath(*parts[:n])
            if not os.path.realpath(step).startswith(os.path.realpath(root) + os.sep):
                raise BadFile(f"{'/'.join(parts[:n])} leads out of the library folder.")
            step.mkdir(exist_ok=True)
    if not os.path.realpath(path).startswith(os.path.realpath(root) + os.sep):
        raise BadFile(f"{'/'.join(parts)} leads out of the library folder.")
    return path


def _signature(root: Path) -> tuple[Any, ...]:
    out: list[Any] = []
    for name in FILES:
        try:
            st = os.lstat(root / DIR / name)
            out.append((st.st_mtime_ns, st.st_size, st.st_ino))
        except (FileNotFoundError, NotADirectoryError):
            out.append(None)
    return tuple(out)


def _read(root: Path, name: str) -> bytes | None:
    path = _folder(root, DIR) / name
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not stat.S_ISREG(st.st_mode):
        raise BadFile("It has to be a plain file, not a link.")
    if st.st_size > MAX_BYTES:
        raise BadFile("It is too big.")
    return path.read_bytes()


def _write(root: Path, name: str, data: bytes, *folder: str) -> None:
    where = _folder(root, *(folder or (DIR,)), make=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{name}.", dir=where)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, where / name)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _write_if_unchanged(root: Path, name: str, was: bytes | None, data: bytes) -> bool:
    """False when somebody saved the file since it was read."""
    if _read(root, name) != was:
        return False
    _write(root, name, data)
    return True


def _put_skill(root: Path, first: bool) -> None:
    """Kept up to date; the link an agent finds it by is only made the first
    time, so one the user deletes stays away."""
    text = (Path(__file__).parents[1] / "library_skill.md").read_bytes()
    skill = root / DIR / "skill" / "SKILL.md"
    if first or skill.is_file():
        if not skill.is_file() or skill.read_bytes() != text:
            _write(root, "SKILL.md", text, DIR, "skill")
    link = root / ".claude" / "skills" / SKILL_NAME
    if first and not os.path.lexists(link):
        _folder(root, ".claude", "skills", make=True)
        try:
            os.symlink(os.path.join("..", "..", DIR, "skill"), link, target_is_directory=True)
        except OSError:  # Windows, or a share without links: a copy
            _write(root, "SKILL.md", text, ".claude", "skills", SKILL_NAME)
    elif link.is_dir() and not link.is_symlink() and (link / "SKILL.md").is_file():
        if (link / "SKILL.md").read_bytes() != text:
            _write(root, "SKILL.md", text, ".claude", "skills", SKILL_NAME)


def _json(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()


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
        self._last: tuple[Any, ...] | None = None
        self._on_in: Path | None = None
        self._synced_for: tuple[Any, ...] | None = None
        self.problems: list[FileProblem] = []

    def wake(self) -> None:
        self._last = None
        self._wake.set()

    async def library_was_restored(self) -> None:
        """A restored backup replaces everything, so what the files say is
        from before it: the app's side is written over them, once."""
        await self._save_seen({"app_wins": True})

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
            except BadFile as exc:
                await self._report([FileProblem(file=DIR, problem=str(exc))])
            except OSError as exc:
                await self._report([FileProblem(file=DIR, problem=f"Kotoba can't use this folder: {exc.strerror or exc}")])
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
        state = await self._state()
        if self._last == (root, signature, state):
            return
        if await self._bring_in_step(root, signature):
            self._last = (root, signature, state)

    async def _turned_off(self) -> None:
        root, self._on_in, self._last = self._on_in, None, None
        if root is not None:
            self.problems = []
            off = {"on": False, "note": "Turned off in Kotoba's settings: changes to these files do nothing."}
            await library_io.run(root, _write, root, "status.json", _json(off))

    async def _state(self, db: Reads | None = None) -> AppState:
        paths, details = await read_books(db or self._db)
        shelves = await read_shelves(db or self._db, set(details))
        settings = await self._read_settings()
        return AppState(paths, shelves, details, {k: settings[k] for k in SETTING_NAMES})

    async def _bring_in_step(self, root: Path, signature: tuple[Any, ...]) -> bool:
        """False when a file was saved while this was at it: look again."""
        seen = await self._load_seen()
        app_wins = bool(seen.get("app_wins"))
        first = seen.get("folder") != str(root)
        if first:
            # Another folder, or one from another computer: its collections
            # are added to those here. Its details and settings aren't taken.
            seen = {}
        problems: list[FileProblem] = []
        edited = False
        raw: dict[str, bytes | None] = {}
        for name in FILES:
            try:
                raw[name] = await library_io.run(root, _read, root, name)
                if raw[name] is None or app_wins or (first and name != COLLECTIONS):
                    continue
                edited |= await self._take(root, name, raw[name] or b"", seen, first, signature)
            except BadFile as exc:
                problems.append(FileProblem(file=f"{DIR}/{name}", problem=str(exc)))

        state = await self._state()
        bad = {p.file.rpartition("/")[2] for p in problems}
        by_id = {doc_id: path for path, doc_id in state.paths.items()}
        says = {
            COLLECTIONS: {"collections": {s.name: [by_id[b] for b in s.books] for s in state.shelves}},
            BOOKS: {"books": {path: state.details[doc_id] for path, doc_id in state.paths.items()}},
            SETTINGS: {"settings": state.settings},
        }
        knows = {
            COLLECTIONS: {"paths": state.paths, "shelves": [[s.id, s.name, s.books] for s in state.shelves]},
            BOOKS: {"paths": state.paths, "details": state.details},
            SETTINGS: {"settings": state.settings},
        }
        after: dict[str, Any] = {"folder": str(root)}
        in_time = True
        for name in FILES:
            if name in bad:
                if name in seen:
                    after[name] = seen[name]
                continue
            data = _json(says[name])
            if data != raw[name]:
                if raw[name] is not None and (first or app_wins):
                    await library_io.run(root, _write, root, name, raw[name], DIR, "previous")
                if not await library_io.run(root, _write_if_unchanged, root, name, raw[name], data):
                    in_time = False
                    if name in seen:
                        after[name] = seen[name]
                    continue
            after[name] = knows[name]
        await library_io.run(root, _put_skill, root, first)
        await self._save_seen(after)
        if edited or problems or self.problems or self._on_in != root:
            status = {
                "on": True,
                "last_read": datetime.now(UTC).isoformat(timespec="seconds"),
                "problems": [p.model_dump() for p in problems],
            }
            await library_io.run(root, _write, root, "status.json", _json(status))
        self._on_in = root
        await self._report(problems)
        return in_time

    async def _take(
        self, root: Path, name: str, raw: bytes, seen: dict[str, Any], first: bool, signature: tuple[Any, ...]
    ) -> bool:
        """Applies what was changed in one file. True when anything was."""
        apply = {COLLECTIONS: self._take_collections, BOOKS: self._take_books, SETTINGS: self._take_settings}[name]
        data = parse(raw, name.removesuffix(".json"))
        before = await self._state()

        async def keep_previous() -> None:
            by_id = {doc_id: path for path, doc_id in before.paths.items()}
            was: dict[str, Any] = {
                COLLECTIONS: {s.name: [by_id[b] for b in s.books] for s in before.shelves},
                BOOKS: {path: before.details[doc_id] for path, doc_id in before.paths.items()},
                SETTINGS: before.settings,
            }[name]
            await library_io.run(root, _write, root, name, _json({name.removesuffix(".json"): was}), DIR, "previous")

        try:
            return await apply(data, seen.get(name), first and self._synced_for == signature, keep_previous)
        except UnknownBook:
            if self._synced_for == signature:
                raise
        # A book put in the folder together with the edit: read it in first.
        self._synced_for = signature
        await library_sync.sync_library(self._app)
        return await apply(data, seen.get(name), first, keep_previous)

    async def _take_collections(
        self, data: dict[str, Any], seen: dict[str, Any] | None, lenient: bool, keep_previous: Callable[[], Awaitable[None]]
    ) -> bool:
        old = [Shelf(*s) for s in seen["shelves"]] if seen else []
        old_paths = seen["paths"] if seen else {}
        paths, details = await read_books(self._db)
        file = read_collections(data, old_paths, paths, lenient)
        if seen and [(s.name, s.books) for s in file] == [(s.name, s.books) for s in old]:
            return False
        await keep_previous()
        known = set(details)
        async with self._db.transaction() as tx:
            app = await read_shelves(tx, known)
            changed = await save_shelves(tx, app, merge_shelves(app, old, file), known)
        if changed:
            await self._app.state.bus.publish(GLOBAL_TOPIC, "collections.changed", {})
            library_sync.tidy_soon(self._app)
        return True

    async def _take_books(
        self, data: dict[str, Any], seen: dict[str, Any] | None, lenient: bool, keep_previous: Callable[[], Awaitable[None]]
    ) -> bool:
        if seen is None:
            return False
        paths, _details = await read_books(self._db)
        live = set(paths.values())
        todo: dict[str, dict[str, Any]] = {}
        for path, given in data.items():
            if not isinstance(given, dict):
                raise BadFile(f"“{path}” has to be an object.")
            doc_id = _find(path, seen["paths"], paths, live, lenient)
            if doc_id is None:
                continue
            # A book that is new here has nothing to compare with.
            old = seen["details"].get(doc_id, {})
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
        self, data: dict[str, Any], seen: dict[str, Any] | None, _lenient: bool, keep_previous: Callable[[], Awaitable[None]]
    ) -> bool:
        if seen is None:
            return False
        if other := [k for k in data if k not in SETTING_NAMES]:
            raise BadFile(f"“{other[0]}” can't be changed here, only what was in the file.")
        old = seen["settings"]
        changed = {k: v for k, v in data.items() if old.get(k) != v}
        if not changed:
            return False
        if empty := [k for k, v in changed.items() if v is None]:
            raise BadFile(f"“{empty[0]}” needs a value.")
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
