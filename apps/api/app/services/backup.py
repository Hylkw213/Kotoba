"""Back up the library to one file, and restore it (ADR 0042, issue #136).

**The archive** is a ZIP (ZIP64):

    manifest.json        format, app and schema version, what's inside
    app.sqlite           a snapshot made with SQLite's backup API
    docs/<id>/source.*   each document's original file
    docs/<id>/text.json, chunks.json, cover.*, images/...
                         what a finished book was read into, so it comes back
                         ready instead of being read again (#207)
    docs/<id>/position.json  the sentence its reading position is at, for a
                         book that goes in without its text
    docs/<id>/audio/...  prepared audio, `mix.json` (which parts keep an older
                         voice, `mixed_voices.py`) and finished exports
                         (optional)
    library/<n>.<ext>    the books in the library folder (optional); their
                         real names are in the manifest. A book that is the
                         same as the `source.*` of the document imported from
                         it is stored once, as that source: its manifest entry
                         names `docs/<id>/source.<ext>` (version 4)
    voices/<engine>/...  the voices the user made: blends, and described,
                         cloned and paced ones (`own_voices.py`)

A finished (`ready`) book brings its text, chunks, cover and pictures, so a
restore gives it back as it was, with the exact sentence ids its bookmarks and
reading position use. Reading 60 books in again took half an hour of every
core (#207). A book still being imported, or one that failed, brings only its
file. A restored book without text (one of those, or any book from a backup
made before this: they left the text out unless the book had audio) is
`uploaded`, and the normal startup repair reads it again. Sentence ids can
come out differently then (another Kotoba version), so bookmarks find their
place by their quote and the reading position by `position.json`
(`bookmarks.relocate_by_anchor`). The archive's format didn't change for this:
an older Kotoba already kept the text of books that had audio.

A library book that can't be read is left out, named in the manifest
(`library_unreadable`) and in the result, and logged; the backup goes on.

Not in it: the runtime, voice models and the voices that come with them,
tries of a voice that weren't saved, logs, caches, and the phone pairing
(private keys, kept by the desktop app outside the data folder).

**Consistency.** The database and the files are not one transaction. The
files' times are listed *before* the snapshot and compared when each file is
copied, so a book whose text was replaced in between is noticed, and the
backup starts over (its sentence ids must match the saved positions, also
for `position.json`). That covers the text of every finished book. Books
still being imported are exempt: they are
extracted again after a restore, like after any restart. Voices are read after
the snapshot, so every voice a book uses is there; a damaged one is left out.

**Restoring** never touches the live library. `prepare_restore` unpacks into
`<data>/restore-staging`, checks and migrates the database there, and writes
a marker last. The swap itself is a few renames in `apply_pending_restore`,
at the next start, before the database is opened. The old library is kept in
`<data>/before-restore` until the new one has opened. Only the books for the
library folder are in place before that: which ones is written down, so they
go again when the user keeps the current library, or the new one doesn't open.

The voices are the exception: they live in the engines' folders and are added
to what is there (`install_voices`), never replaced or removed, because a
described or cloned voice can't be made again. Until then they wait in
`before-restore/voices`. They go in after the restored library has opened, so
there is nothing to undo when it doesn't, and before the api asks an engine for
its voices. The engines may be running by then, but only write to these files
when the api asks them to (and once when they start, to name blends made before
names were required; the Kotoba that prepared the restore has done that).

**The archive is untrusted**: entry names must match what a backup contains,
ids in the database that become paths are checked, stored paths are rebuilt
from the document's id, and the database may hold no triggers or views. Voices
are unpacked under their exact names only, and their contents are checked.
"""

from __future__ import annotations

import asyncio
import datetime
import errno
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import threading
import uuid
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from app.db import SCHEMA_VERSION, open_db
from app.services import audio_locations, bookmarks, library_scan, own_voices
from app.services.recording_parts import FOLDER as RECORDING

_log = logging.getLogger(__name__)

FORMAT = "kotoba-backup"
# 2: books without prepared audio come without their text
# 3: the voices the user made (an older Kotoba refuses names it doesn't know)
# 4: a library book can be stored as its document's source (an older Kotoba
#    would leave it out)
FORMAT_VERSION = 4

STAGING = "restore-staging"
PREVIOUS = "before-restore"
SNAPSHOT_PREFIX = "backup-snapshot-"
_READY = "READY"  # everything is unpacked and checked; nothing moved yet
_INSTALL = "INSTALL"  # the old library is out of the way
_PLACED = "placed.json"  # what was put in the library folder (`_note_placed`)

_VOICES = "voices"
_DB = "app.sqlite"
_DB_FILES = (_DB, "app.sqlite-wal", "app.sqlite-shm")
_CHUNK = 1024 * 1024
_MAX_MANIFEST_BYTES = 64 * 1024 * 1024
# Left free on a disk we write to, so the rest of the system keeps working.
_HEADROOM_BYTES = 200 * 1024 * 1024
_MAX_ATTEMPTS = 4
_MAX_VOICE_FILES = 2 * own_voices.MAX_VOICES * len(own_voices.CLIP_ENGINES) + len(own_voices.BLEND_ENGINES)

_SOURCE_RE = re.compile(r"docs/[^/]+/source\.[a-z0-9]+")
_LIBRARY_RE = re.compile(r"library/\d+\.\w+")
# Written while a book is translated or its words are counted, every few
# seconds: not part of what must match the database, and good at any moment.
_LEARNING_RE = re.compile(r"docs/[^/]+/(?:translation-[^/]+\.jsonl|reference\.json|words\.json|recording/placed\.json)")
_LOG = "extract.log"
_MIX = "mix.json"

_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_WINDOWS_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?")

Progress = Callable[[int, int], None]


class BackupError(Exception):
    """`str()` is the message the user sees."""


class Cancelled(Exception):
    pass


class _Changed(Exception):
    """A book's files changed after the database snapshot."""


class _Unreadable(Exception):
    """A file that goes in couldn't be read. `started`: part of it is in the
    archive already."""

    def __init__(self, path: Path, exc: OSError, *, started: bool) -> None:
        super().__init__(f"{path}: {exc}")
        self.path, self.exc, self.started = path, exc, started


def _os_message(exc: OSError, doing: str) -> str:
    if exc.errno in (errno.ENOSPC, errno.EDQUOT):
        return f"Not enough disk space to {doing}."
    if exc.errno == errno.EFBIG:
        return "That disk can't hold a file this large (FAT32 stops at 4 GB). Choose another disk, or leave out the audio."
    if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return f"Kotoba isn't allowed to {doing} there."
    return f"Couldn't {doing} ({exc.strerror or exc})."


def _check(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise Cancelled


# -- what goes in ----------------------------------------------------------


@dataclass
class _File:
    path: Path
    name: str  # inside the archive
    size: int
    mtime_ns: int
    doc_id: str


def _walk(top: Path) -> Iterator[os.DirEntry[str]]:
    """Every regular file under `top`; symlinks are not followed."""
    stack = [top]
    while stack:
        try:
            entries = list(os.scandir(stack.pop()))
        except FileNotFoundError:
            continue  # deleted meanwhile
        for e in entries:
            if e.is_dir(follow_symlinks=False):
                stack.append(Path(e.path))
            elif e.is_file(follow_symlinks=False):
                yield e


def _list_files(top: Path, prefix: str, doc_id: str) -> Iterator[_File]:
    for e in _walk(top):
        if ".tmp" in e.name or e.name.startswith(".purge-"):
            continue
        try:
            st = os.stat(e.path, follow_symlinks=False)
        except FileNotFoundError:
            continue
        rel = Path(e.path).relative_to(top).as_posix()
        if ".tmp" in rel:  # a folder for the moment
            continue
        yield _File(Path(e.path), f"{prefix}/{rel}", st.st_size, st.st_mtime_ns, doc_id)


def _core_files(docs: Path) -> dict[str, list[_File]]:
    """Per document: everything but its audio and exports."""
    out: dict[str, list[_File]] = {}
    if not docs.is_dir():
        return out
    for d in os.scandir(docs):
        if not d.is_dir(follow_symlinks=False) or not _ID_RE.fullmatch(d.name):
            continue
        files: list[_File] = []
        for sub in os.scandir(d.path):
            if sub.is_dir(follow_symlinks=False) and ".tmp" not in sub.name:
                if sub.name not in ("audio", "exports"):
                    files.extend(_list_files(Path(sub.path), f"docs/{d.name}/{sub.name}", d.name))
        for f in os.scandir(d.path):
            if f.is_file(follow_symlinks=False) and ".tmp" not in f.name and not f.name.startswith(".purge-"):
                st = os.stat(f.path, follow_symlinks=False)
                files.append(_File(Path(f.path), f"docs/{d.name}/{f.name}", st.st_size, st.st_mtime_ns, d.name))
        out[d.name] = files
    return out


def _with_text(status: str | None) -> bool:
    """Whether a document's text goes in: when it is finished. One still being
    imported is read again after a restore, like after any restart."""
    return status == "ready"


def _needed(files: list[_File], with_text: bool) -> list[_File]:
    """The files of one document that go in: its source, and what is made
    from that only `with_text` (or when there is no source to make it from)."""
    sources = [f for f in files if _SOURCE_RE.fullmatch(f.name)]
    if not with_text:
        # An audiobook read by a person can't be made again either.
        read = [f for f in files if f.name.split("/")[2] == RECORDING]
        if sources or read:
            return [*sources, *read]
    return [f for f in files if not f.name.endswith(f"/{_LOG}")]


def _position_anchor(doc_dir: Path, files: list[_File], sentence_id: str | None) -> bytes | None:
    """`position.json` for a book that goes in without its text."""
    if not sentence_id:
        return None
    text = next((f for f in files if f.name == f"docs/{doc_dir.name}/text.json"), None)
    if text is None:
        # Restored earlier and not read again yet: pass its anchor on.
        try:
            return (doc_dir / bookmarks.ANCHOR_FILE).read_bytes()
        except FileNotFoundError:
            return None
    anchor = bookmarks.make_anchor(doc_dir, sentence_id)
    try:
        st = text.path.stat()
    except FileNotFoundError:
        raise _Changed(text.doc_id) from None
    if (st.st_size, st.st_mtime_ns) != (text.size, text.mtime_ns):
        raise _Changed(text.doc_id)
    return anchor


def _audio_files(docs: Path, doc_id: str, exports: set[str]) -> Iterator[_File]:
    """Finished parts (an `.opus` with its `.json`), the book's `mix.json`,
    and finished exports."""
    files = list(_list_files(docs / doc_id / "audio", f"docs/{doc_id}/audio", doc_id))
    names = {f.name for f in files}
    for f in files:
        if f.name == f"docs/{doc_id}/audio/{_MIX}":
            yield f
            continue
        stem, _, ext = f.name.rpartition(".")
        if ".pad" in f.name.rsplit("/", 1)[-1] or ext not in ("opus", "json"):
            continue  # made again on demand
        if f"{stem}.{'json' if ext == 'opus' else 'opus'}" in names:
            yield f
    for f in _list_files(docs / doc_id / "exports", f"docs/{doc_id}/exports", doc_id):
        if f.name.rsplit("/", 1)[-1].removesuffix(".timeline.json") in exports:
            yield f


def _library_folder(db: sqlite3.Connection, home: str | None) -> Path | None:
    row = db.execute("SELECT library_folder_path FROM settings WHERE id = 1").fetchone()
    if not row or not row[0]:
        return None
    try:
        return library_scan.resolve_library_path(row[0], home)
    except (library_scan.LibraryScanError, OSError):
        return None


def _library_files(folder: Path) -> tuple[list[tuple[str, Path, int]], list[str]]:
    """The books in the library folder that can be read, and those that can't."""
    out, unreadable = [], []
    for book_id in library_scan.scan_library(folder):
        try:
            p = library_scan.resolve_book_path(folder, book_id)
            # stat() works without read permission; opening it doesn't.
            with open(p, "rb") as f:
                out.append((book_id, p, os.fstat(f.fileno()).st_size))
        except (library_scan.LibraryScanError, OSError) as exc:
            _log.warning("backup: leaving out library book %r, which can't be read: %s", book_id, exc)
            unreadable.append(book_id)
    return out, unreadable


def _library_sources(db: sqlite3.Connection) -> dict[str, str]:
    """library book id -> the document imported from it."""
    out: dict[str, str] = {}
    for doc_id, book_id in db.execute(
        "SELECT id, library_book_id FROM documents WHERE library_book_id IS NOT NULL ORDER BY deleted_at IS NOT NULL"
    ):
        out.setdefault(book_id, doc_id)
    return out


def _twins(
    library: list[tuple[str, Path, int]], sources: dict[str, str], files: dict[str, list[_File]]
) -> dict[str, tuple[str, Path]]:
    """Archive name of a document's source -> the library book that may be the
    same file (same size; the contents are compared while it is copied)."""
    out: dict[str, tuple[str, Path]] = {}
    for book_id, path, size in library:
        doc_id = sources.get(book_id)
        source = next((f for f in files.get(doc_id or "", []) if _SOURCE_RE.fullmatch(f.name)), None)
        if source is not None and source.size == size:
            out[source.name] = (book_id, path)
    return out


def estimate(data_dir: Path, home: str | None) -> dict[str, Any]:
    """Sizes for the dialog. `audio_bytes` includes the text and pictures that
    come along with it for a book that isn't finished (compressed in the real
    file, so that is smaller)."""
    docs = data_dir / "docs"
    db_path = data_dir / _DB
    with closing(sqlite3.connect(db_path, timeout=30)) as db:
        statuses = dict(db.execute("SELECT id, status FROM documents").fetchall())
    core = audio = 0
    for doc_id, files in _core_files(docs).items():
        size = sum(f.size for f in _needed(files, _with_text(statuses.get(doc_id))))
        core += size
        sounds = 0
        for sub in ("audio", "exports"):
            for e in _walk(docs / doc_id / sub):
                try:
                    sounds += e.stat(follow_symlinks=False).st_size
                except FileNotFoundError:
                    pass
        if sounds:
            audio += sounds + sum(f.size for f in _needed(files, True)) - size
    with closing(sqlite3.connect(db_path, timeout=30)) as db:
        books = db.execute("SELECT COUNT(*) FROM documents WHERE deleted_at IS NULL").fetchone()[0]
        folder = _library_folder(db, home)
        sources = _library_sources(db)
    library = _library_files(folder)[0] if folder else []
    twins = {book_id for book_id, _ in _twins(library, sources, _core_files(docs)).values()}
    voices = voice_bytes = 0
    for files, n in own_voices.collect():
        voices += n
        voice_bytes += sum(map(len, files.values()))
    return {
        "books": books,
        "voices": voices,
        "base_bytes": core + voice_bytes + sum(p.stat().st_size for n in _DB_FILES if (p := data_dir / n).exists()),
        "audio_bytes": audio,
        "library_bytes": sum(size for book_id, _, size in library if book_id not in twins),
        "library_files": len(library),
    }


# -- writing ---------------------------------------------------------------


def create_backup(
    *,
    data_dir: Path,
    target: Path,
    home: str | None,
    app_version: str,
    include_audio: bool,
    include_library: bool,
    window_settings: dict[str, str],
    cancel: threading.Event,
    progress: Progress = lambda done, total: None,
) -> list[str]:
    """Writes the archive to `target`. Blocking. A failed or cancelled backup
    leaves nothing behind, and a file that was already there as it was.
    Returns the books in the library folder that couldn't be read, and so
    aren't in it."""
    if not target.is_absolute() or target.suffix.lower() != ".zip":
        raise BackupError("Choose a file name that ends in .zip.")
    if target.resolve().is_relative_to(data_dir.resolve()):
        raise BackupError("Choose a place outside Kotoba's own data folder.")
    part = target.with_name(f"{target.name}.{uuid.uuid4().hex[:8]}.part")
    snapshot = data_dir / f"{SNAPSHOT_PREFIX}{uuid.uuid4().hex[:8]}.sqlite"
    try:
        for attempt in range(_MAX_ATTEMPTS):
            try:
                unreadable = _write_archive(
                    data_dir, part, snapshot, home, app_version, include_audio, include_library,
                    window_settings, cancel, progress,
                )
                break
            except _Changed as exc:
                _log.info("backup: %s changed while it was copied; starting over", exc)
                if attempt == _MAX_ATTEMPTS - 1:
                    raise BackupError(
                        "Books kept changing while they were copied. Wait until Kotoba has finished importing, then try again."
                    ) from exc
        _check(cancel)
        os.replace(part, target)
        return unreadable
    except _Unreadable as exc:
        _log.error("backup: couldn't read %s: %s", exc.path, exc.exc)
        raise BackupError(f"Couldn't read {exc.path} ({exc.exc.strerror or exc.exc}).") from exc
    except OSError as exc:
        _log.error("backup: couldn't write %s: %s", target, exc)
        raise BackupError(_os_message(exc, "write the backup")) from exc
    finally:
        for p in (part, snapshot, Path(f"{snapshot}-wal"), Path(f"{snapshot}-shm"), Path(f"{snapshot}-journal")):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                _log.warning("backup: couldn't remove %s", p)


def _snapshot(source: Path, dest: Path) -> None:
    dest.unlink(missing_ok=True)
    with closing(sqlite3.connect(source, timeout=30)) as src, closing(sqlite3.connect(dest)) as dst:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")


def _write_archive(
    data_dir: Path, part: Path, snapshot: Path, home: str | None, app_version: str,
    include_audio: bool, include_library: bool, window_settings: dict[str, str],
    cancel: threading.Event, progress: Progress,
) -> list[str]:
    docs = data_dir / "docs"
    core = _core_files(docs)  # before the snapshot: see the module docstring
    _check(cancel)
    _snapshot(data_dir / _DB, snapshot)
    with closing(sqlite3.connect(snapshot)) as db:
        rows = db.execute("SELECT id, status, deleted_at, position_sentence_id FROM documents").fetchall()
        sources = _library_sources(db)
        library_path = db.execute("SELECT library_folder_path FROM settings WHERE id = 1").fetchone()
        exports = {
            PureWindowsPath(r[0]).name
            for r in db.execute("SELECT result_path FROM jobs WHERE kind = 'export' AND status = 'done' AND result_path IS NOT NULL")
        }
        folder = _library_folder(db, home) if include_library else None

    library, unreadable = _library_files(folder) if folder else ([], [])
    must_match: list[_File] = []
    may_change: list[_File] = []
    anchors: dict[str, bytes] = {}
    for doc_id, status, _deleted, position in rows:
        if include_audio and audio_locations.is_away(docs / doc_id):
            raise BackupError(
                f"{audio_locations.describe_away(docs / doc_id)} Connect it, or make a backup without audio."
            )
        audio = list(_audio_files(docs, doc_id, exports)) if include_audio else []
        all_files = core.get(doc_id, [])
        with_text = _with_text(status) or bool(audio)
        files = _needed(all_files, with_text)
        if status in ("ready", "failed"):
            if doc_id not in core and (docs / doc_id).is_dir():
                raise _Changed(doc_id)  # added between the listing and the snapshot
            for f in files:
                (may_change if _LEARNING_RE.fullmatch(f.name) else must_match).append(f)
        else:
            may_change.extend(files)
            if doc_id not in core:
                raise _Changed(doc_id)
        may_change.extend(audio)
        if not with_text and len(files) < len(all_files):
            if anchor := _position_anchor(docs / doc_id, all_files, position):
                anchors[doc_id] = anchor
        _check(cancel)
    twins = _twins(library, sources, core)
    stored_as: dict[str, str] = {}  # library book id -> the source it is the same as

    manifest = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "app_version": app_version,
        "schema_version": SCHEMA_VERSION,
        "books": sum(1 for r in rows if r[2] is None),
        "voices": 0,  # counted below
        "audio": include_audio,
        "text": True,  # finished books bring their text (#207)
        "library": folder is not None,
        "library_folder": library_path[0] if library_path else None,
        "home": home,
        "library_files": [],  # filled in below
        "library_unreadable": unreadable,
        "window_settings": window_settings,
    }
    db_size = snapshot.stat().st_size
    twin_ids = {book_id for book_id, _ in twins.values()}
    total = (
        db_size + sum(f.size for f in must_match) + sum(f.size for f in may_change)
        + sum(s for book_id, _, s in library if book_id not in twin_ids)
    )
    done = 0

    def read(src: Any, path: Path, started: bool) -> bytes:
        try:
            return src.read(_CHUNK)
        except OSError as exc:
            raise _Unreadable(path, exc, started=started) from exc

    def add(zf: zipfile.ZipFile, path: Path, name: str, expect: _File | None = None, twin: Path | None = None) -> bool:
        """Copies `path` in. True when `twin` has the same contents."""
        nonlocal done
        try:
            src = open(path, "rb")
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise _Unreadable(path, exc, started=False) from exc
        with src:
            st = os.fstat(src.fileno())
            if expect and (st.st_size, st.st_mtime_ns) != (expect.size, expect.mtime_ns):
                raise _Changed(expect.doc_id)
            first = read(src, path, False)
            same = twin is not None
            other = None
            if twin is not None:
                try:
                    other = open(twin, "rb")
                except OSError:
                    same = False
            try:
                info = zipfile.ZipInfo.from_file(path, name, strict_timestamps=False)
                info.external_attr = 0o600 << 16
                # Audio, EPUBs, PDFs and pictures are compressed already.
                text = path.suffix.lower() in (".json", ".sqlite", ".txt", ".md")
                info.compress_type = zipfile.ZIP_DEFLATED if text else zipfile.ZIP_STORED
                with zf.open(info, "w") as dst:
                    block = first
                    while block:
                        _check(cancel)
                        dst.write(block)
                        done += len(block)
                        progress(min(done, total), total)
                        if same and other is not None:
                            try:
                                same = other.read(len(block)) == block
                            except OSError:
                                same = False
                        block = read(src, path, True)
                if same and other is not None:
                    try:
                        same = other.read(1) == b""
                    except OSError:
                        same = False
            finally:
                if other is not None:
                    other.close()
            # Files are replaced by a rename, but be sure nothing wrote into
            # this one while it was read.
            after = os.fstat(src.fileno())
            if expect and (after.st_size, after.st_mtime_ns) != (expect.size, expect.mtime_ns):
                raise _Changed(expect.doc_id)
            return same

    def add_source(zf: zipfile.ZipFile, f: _File, expect: _File | None) -> None:
        twin = twins.get(f.name)
        if add(zf, f.path, f.name, expect, twin[1] if twin else None) and twin:
            stored_as[twin[0]] = f.name

    progress(0, total)
    with zipfile.ZipFile(part, "w", allowZip64=True) as zf:
        for files, n in own_voices.collect():
            _check(cancel)
            for name, data in files.items():
                zf.writestr(f"{_VOICES}/{name}", data, compress_type=zipfile.ZIP_DEFLATED)
            manifest["voices"] += n
        add(zf, snapshot, _DB)
        for doc_id, anchor in anchors.items():
            zf.writestr(f"docs/{doc_id}/{bookmarks.ANCHOR_FILE}", anchor, compress_type=zipfile.ZIP_DEFLATED)
        for f in must_match:
            try:
                add_source(zf, f, f)
            except FileNotFoundError:
                raise _Changed(f.doc_id) from None
        for f in may_change:
            try:
                add_source(zf, f, None)
            except FileNotFoundError:
                if include_audio and audio_locations.is_away(docs / f.doc_id):
                    raise BackupError(
                        f"{audio_locations.describe_away(docs / f.doc_id)} Connect it, or make a backup without audio."
                    ) from None
                # Audio cleaned up meanwhile: restore drops its row.
        for i, (book_id, path, size) in enumerate(library):
            _check(cancel)
            if book_id in stored_as:
                manifest["library_files"].append({"name": book_id, "entry": stored_as[book_id]})
                continue
            if book_id in twin_ids:
                total += size  # not the same after all
            entry = f"library/{i}{path.suffix.lower()}"
            try:
                add(zf, path, entry)
            except (FileNotFoundError, _Unreadable) as exc:
                if isinstance(exc, _Unreadable) and exc.started:
                    raise
                _log.warning("backup: leaving out library book %r, which can't be read: %s", book_id, exc)
                unreadable.append(book_id)
                total -= size
                continue
            manifest["library_files"].append({"name": book_id, "entry": entry})
        # Last: it lists what really went in.
        zf.writestr("manifest.json", json.dumps(manifest, indent=1), compress_type=zipfile.ZIP_DEFLATED)
    with open(part, "rb+") as f:
        os.fsync(f.fileno())
    return unreadable


# -- reading ---------------------------------------------------------------


@dataclass
class BackupInfo:
    created_at: str
    app_version: str
    schema_version: int
    books: int
    audio: bool
    library: bool
    library_folder: str | None
    home: str | None
    voices: int = 0
    # Its finished books bring their text, so they aren't read again. Not in
    # a backup made before #207.
    with_text: bool = False
    library_files: list[dict[str, str]] = field(default_factory=list)
    window_settings: dict[str, str] = field(default_factory=dict)


_DAMAGED = "This file is damaged, or it isn't a Kotoba backup."


def _safe_name(name: str, *, windows: bool = sys.platform == "win32") -> bool:
    """Whether the relative POSIX path `name` stays below the folder it is
    joined to, on this platform."""
    if not name or "\0" in name or name.startswith("/"):
        return False
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    if windows:
        return not any(re.search(r'[\\:<>"|?*\x00-\x1f]', p) or p[-1] in ". " or _WINDOWS_RESERVED.fullmatch(p) for p in parts)
    return True


def _read_info(zf: zipfile.ZipFile) -> BackupInfo:
    try:
        entry = zf.getinfo("manifest.json")
        zf.getinfo(_DB)
        if entry.file_size > _MAX_MANIFEST_BYTES:
            raise BackupError(_DAMAGED)
        m = json.loads(zf.read(entry))
        if m["format"] != FORMAT:
            raise BackupError(_DAMAGED)
        if int(m["format_version"]) > FORMAT_VERSION or int(m["schema_version"]) > SCHEMA_VERSION:
            raise BackupError(
                f"This backup was made by a newer Kotoba ({str(m.get('app_version'))[:40]}). Update Kotoba, then restore it."
            )
        files = [{"name": str(f["name"]), "entry": str(f["entry"])} for f in m["library_files"]]
        return BackupInfo(
            created_at=str(m["created_at"]),
            app_version=str(m["app_version"]),
            schema_version=int(m["schema_version"]),
            books=int(m["books"]),
            audio=bool(m["audio"]),
            library=bool(m["library"]),
            library_folder=str(m["library_folder"]) if m.get("library_folder") else None,
            home=str(m["home"]) if m.get("home") else None,
            voices=int(m.get("voices") or 0),  # not in version 2
            with_text=bool(m.get("text")),
            library_files=files,
            window_settings={str(k): str(v) for k, v in (m.get("window_settings") or {}).items()},
        )
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise BackupError(_DAMAGED) from exc


def _open(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise BackupError(_DAMAGED) from exc
    except OSError as exc:
        raise BackupError(_os_message(exc, "read the backup")) from exc


def inspect(path: Path) -> BackupInfo:
    with _open(path) as zf:
        try:
            return _read_info(zf)
        except (zipfile.BadZipFile, EOFError, NotImplementedError, RuntimeError) as exc:
            raise BackupError(_DAMAGED) from exc


def suggested_library_folder(info: BackupInfo, home: str | None) -> str | None:
    """Where the library folder would be here: the same place under this
    user's home. None when the backup has none, or it was outside home."""
    if not info.library_folder or not home:
        return None
    windows = bool(PureWindowsPath(info.home or "").drive)
    flavour = PureWindowsPath if windows else PurePosixPath
    raw = info.library_folder
    if raw == "~" or raw.startswith(("~/", "~\\")):
        rel = flavour(raw[2:])
    else:
        try:
            rel = flavour(raw).relative_to(flavour(info.home or home))
        except ValueError:
            return None
    if ".." in rel.parts:
        return None
    return str(Path(home, *rel.parts))


# -- restoring -------------------------------------------------------------


def _resolve_library_target(folder: str, home: str | None, *, create: bool) -> Path:
    """The library folder to restore to; under home, like the setting."""
    if not home:
        raise BackupError("The library folder can't be checked (HOST_HOME is not set).")
    if library_scan._is_unc_or_device(folder) and sys.platform == "win32":
        raise BackupError("The library folder must be inside your home folder.")
    path = Path(folder).resolve()
    if not path.is_relative_to(Path(home).resolve()):
        raise BackupError("The library folder must be inside your home folder.")
    if create:
        path.mkdir(parents=True, exist_ok=True)
    try:
        return library_scan.resolve_library_path(str(path), home)
    except library_scan.LibraryScanError as exc:
        raise BackupError(exc.detail) from exc


def _free(path: Path, needed: int, what: str) -> None:
    free = shutil.disk_usage(path).free
    if needed + _HEADROOM_BYTES > free:
        gb = (needed + _HEADROOM_BYTES - free) / 1e9
        raise BackupError(f"Not enough disk space to restore {what}: {max(gb, 0.1):.1f} GB more is needed.")


async def prepare_restore(
    *,
    source: Path,
    data_dir: Path,
    home: str | None,
    library_folder: str | None,
    cancel: threading.Event,
    progress: Progress = lambda done, total: None,
) -> BackupInfo:
    """Unpacks and checks `source`, ready for `apply_pending_restore`. The
    live library is untouched, whatever happens here."""
    staging = data_dir / STAGING
    undo: list[Path] = []
    try:
        info, library = await asyncio.to_thread(
            _unpack, source, data_dir, staging, home, library_folder, cancel, progress
        )
        _check(cancel)
        await asyncio.to_thread(_check_voices, staging / _VOICES)
        await asyncio.to_thread(_check_mixes, staging / "docs")
        await asyncio.to_thread(_check_database, staging / _DB)
        # The normal migrations, on the copy.
        db = await open_db(staging / _DB)
        await db.close()
        await asyncio.to_thread(_fix_database, staging, data_dir, info, library)
        _check(cancel)
        await asyncio.to_thread(_finish, data_dir, staging, info, library, undo, cancel)
        return info
    except BaseException as exc:
        for p in reversed(undo):
            try:
                p.rmdir() if p.is_dir() else p.unlink()
            except OSError:
                _log.warning("restore: couldn't remove %s", p)
        if library_folder:
            _remove_library_staging(Path(library_folder))
        discard_pending(data_dir)
        if isinstance(exc, OSError):
            raise BackupError(_os_message(exc, "restore the backup")) from exc
        if isinstance(exc, sqlite3.Error):
            raise BackupError(_DAMAGED) from exc
        raise


def _unpack(
    source: Path, data_dir: Path, staging: Path, home: str | None, library_folder: str | None,
    cancel: threading.Event, progress: Progress,
) -> tuple[BackupInfo, Path | None]:
    shutil.rmtree(staging, ignore_errors=True)
    with _open(source) as zf:
        try:
            info = _read_info(zf)
            by_entry = {f["entry"]: f["name"] for f in info.library_files}
            if any(not _safe_name(n) for n in by_entry.values()) or len(by_entry) != len(info.library_files):
                raise BackupError(_DAMAGED)
            if not all(_LIBRARY_RE.fullmatch(e) or _source_entry(e) for e in by_entry):
                raise BackupError(_DAMAGED)
            library = None
            if library_folder:
                wanted = Path(library_folder)
                if by_entry or wanted.is_dir():
                    library = _resolve_library_target(library_folder, home, create=bool(by_entry))

            plan: list[tuple[zipfile.ZipInfo, Path]] = []
            # A library book stored as a document's source: copied there after.
            copies: list[tuple[Path, Path, int]] = []
            seen: set[str] = set()
            voice_files = 0
            sizes = {"data": 0, "library": 0}
            for e in zf.infolist():
                if e.filename == "manifest.json":
                    continue
                parts = e.filename.split("/")
                if e.filename in seen or not _safe_name(e.filename):
                    raise BackupError(_DAMAGED)
                seen.add(e.filename)
                if e.filename == _DB or (parts[0] == "docs" and len(parts) >= 3 and _ID_RE.fullmatch(parts[1])):
                    plan.append((e, staging.joinpath(*parts)))
                    sizes["data"] += e.file_size
                    if e.filename in by_entry and library is not None:
                        copies.append((staging.joinpath(*parts), library / STAGING_LIBRARY / _staged(e.filename), e.file_size))
                        sizes["library"] += e.file_size
                elif parts[0] == _VOICES and len(parts) == 3 and (limit := own_voices.size_limit(parts[1], parts[2])):
                    if e.file_size > limit or (voice_files := voice_files + 1) > _MAX_VOICE_FILES:
                        raise BackupError(_DAMAGED)
                    plan.append((e, staging.joinpath(*parts)))
                    sizes["data"] += e.file_size
                elif e.filename in by_entry and _LIBRARY_RE.fullmatch(e.filename):
                    if library is not None:
                        # `.part`: a library scan meanwhile must not see it.
                        plan.append((e, library / STAGING_LIBRARY / _staged(e.filename)))
                        sizes["library"] += e.file_size
                else:
                    raise BackupError(_DAMAGED)

            if library is not None and os.stat(library).st_dev == os.stat(data_dir).st_dev:
                _free(data_dir, sizes["data"] + sizes["library"], "this backup")
            else:
                _free(data_dir, sizes["data"], "this backup")
                if library is not None:
                    _free(library, sizes["library"], "the library folder")

            total = sizes["data"] + sizes["library"]
            done = 0
            progress(0, total)
            staging.mkdir()
            (staging / "docs").mkdir()
            if library is not None:
                shutil.rmtree(library / STAGING_LIBRARY, ignore_errors=True)
            for e, dest in plan:
                dest = library_scan._long_path(dest)
                dest.parent.mkdir(parents=True, exist_ok=True)
                # Reading stops at the declared size and checks the CRC.
                with zf.open(e) as src, open(dest, "xb") as dst:
                    while block := src.read(_CHUNK):
                        _check(cancel)
                        dst.write(block)
                        done += len(block)
                        progress(done, total)
            for src_path, dest, _size in copies:
                dest = library_scan._long_path(dest)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with open(library_scan._long_path(src_path), "rb") as src, open(dest, "xb") as dst:
                    while block := src.read(_CHUNK):
                        _check(cancel)
                        dst.write(block)
                        done += len(block)
                        progress(done, total)
            return info, library
        except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
            raise BackupError(_DAMAGED) from exc


STAGING_LIBRARY = ".kotoba-restore"


def _source_entry(entry: str) -> bool:
    parts = entry.split("/")
    return bool(_SOURCE_RE.fullmatch(entry)) and len(parts) == 3 and bool(_ID_RE.fullmatch(parts[1]))


def _staged(entry: str) -> str:
    """Name of a library book's file while it waits in `STAGING_LIBRARY`.
    `library/<n>.<ext>` -> `<n>.<ext>.part`, `docs/<id>/source.<ext>` ->
    `doc-<id>.part`: the two can't be the same."""
    kind, name = entry.split("/")[:2]
    return f"{name}.part" if kind == "library" else f"doc-{name}.part"


def _remove_library_staging(folder: Path) -> None:
    shutil.rmtree(library_scan._long_path(folder / STAGING_LIBRARY), ignore_errors=True)


def _inside_doc(stored: str, doc_id: str) -> str | None:
    """The part of a stored absolute path below `docs/<doc_id>/`, or None."""
    _, sep, rest = stored.replace("\\", "/").rpartition(f"/docs/{doc_id}/")
    return rest if sep and _safe_name(rest) else None


def _check_voices(top: Path) -> None:
    try:
        own_voices.check_unpacked(top)
    except (ValueError, FileNotFoundError) as exc:
        raise BackupError(_DAMAGED) from exc


def _voice_ok(v: Any) -> bool:
    return isinstance(v, str) and bool(v) and "/" not in v and _safe_name(v)


def _check_mixes(docs: Path) -> None:
    """Each book's `audio/mix.json` (`mixed_voices`): its voices become folder
    names."""
    for path in docs.glob(f"*/audio/{_MIX}"):
        try:
            data = json.loads(path.read_bytes())
            maps = [data["parts"], data.get("pending") or {}]
            loose = data.get("loose") or []
            ok = (
                all(isinstance(m, dict) for m in maps) and isinstance(loose, list)
                and all(
                    isinstance(c, str) and isinstance(v, list) and len(v) == 2 and all(map(_voice_ok, v))
                    for m in maps for c, v in m.items()
                )
                and all(
                    isinstance(x, list) and len(x) == 3 and isinstance(x[0], str) and all(map(_voice_ok, x[1:]))
                    for x in loose
                )
            )
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise BackupError(_DAMAGED) from exc
        if not ok:
            raise BackupError(_DAMAGED)


def _check_database(path: Path) -> None:
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise BackupError(_DAMAGED)
        # 0 is an empty file, which the migrations would fill with a new,
        # empty library.
        if not 0 < db.execute("PRAGMA user_version").fetchone()[0] <= SCHEMA_VERSION:
            raise BackupError(_DAMAGED)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger', 'view')").fetchone():
            raise BackupError(_DAMAGED)


def _fix_database(staging: Path, data_dir: Path, info: BackupInfo, library: Path | None) -> None:
    """Makes the unpacked, migrated database fit this computer."""
    with closing(sqlite3.connect(staging / _DB)) as db:
        # These become folder and file names.
        ids = {r[0] for r in db.execute("SELECT id FROM documents")}
        if not all(isinstance(i, str) and _ID_RE.fullmatch(i) for i in ids):
            raise BackupError(_DAMAGED)
        for table, column in (
            ("documents", "engine_id"), ("documents", "voice_id"),
            ("chunk_audio", "chunk_id"), ("chunk_audio", "engine_id"), ("chunk_audio", "voice_id"),
            ("settings", "default_engine_id"), ("settings", "default_voice_id"),
        ):
            for (v,) in db.execute(f"SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL"):
                if not isinstance(v, str) or (v and ("/" in v or not _safe_name(v))):
                    raise BackupError(_DAMAGED)

        for reference, language in db.execute("SELECT reference_document_id, language FROM book_references"):
            if (reference is not None and reference not in ids) or not re.fullmatch(r"[a-z]{1,3}", str(language)):
                raise BackupError(_DAMAGED)

        for doc_id, voice_id, files in db.execute("SELECT document_id, voice_id, files_json FROM recordings"):
            try:
                names = [f["stored"] for f in json.loads(files)]
                ok = all(re.fullmatch(r"\d{4,6}\.[a-z0-9]{1,5}", n) for n in names)
            except (ValueError, KeyError, TypeError) as exc:
                raise BackupError(_DAMAGED) from exc
            if not ok or doc_id not in ids or not re.fullmatch(r"rec-[0-9a-f]{8}", str(voice_id)):
                raise BackupError(_DAMAGED)

        # Books that came without their text are read again from their file, by
        # the same startup repair as an import that was interrupted.
        for (doc_id,) in db.execute("SELECT id FROM documents WHERE status = 'ready'").fetchall():
            folder = staging / "docs" / doc_id
            if not ((folder / "text.json").is_file() and (folder / "chunks.json").is_file()):
                db.execute("UPDATE documents SET status = 'uploaded' WHERE id = ?", (doc_id,))

        def moved(stored: str | None, doc_id: str) -> str | None:
            rest = _inside_doc(stored or "", doc_id) if doc_id in ids else None
            if rest is None or not staging.joinpath("docs", doc_id, *rest.split("/")).is_file():
                return None
            return str(data_dir.joinpath("docs", doc_id, *rest.split("/")))

        # Prepared audio: point the rows at the new folder, and drop those
        # whose file isn't here (all of them, in a backup without audio).
        if not info.audio:
            db.execute("DELETE FROM chunk_audio")
        for rowid, doc_id, path, status in db.execute(
            "SELECT rowid, doc_id, path, status FROM chunk_audio"
        ).fetchall():
            new = moved(path, doc_id)
            if new:
                db.execute("UPDATE chunk_audio SET path = ? WHERE rowid = ?", (new, rowid))
            elif path or status in ("ready", "degraded", "synthesizing"):
                db.execute("DELETE FROM chunk_audio WHERE rowid = ?", (rowid,))
        for job_id, doc_id, path, status in db.execute(
            "SELECT id, doc_id, result_path, status FROM jobs WHERE kind = 'export'"
        ).fetchall():
            new = moved(path, doc_id)
            if new:
                db.execute("UPDATE jobs SET result_path = ? WHERE id = ?", (new, job_id))
            elif path or status not in ("failed", "cancelled"):
                # Includes one that was running: don't start it by surprise.
                db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))

        if not info.audio:
            # Books that were prepared in full go back in the queue, after
            # what was queued already ('full' = queued or finished).
            last = db.execute("SELECT COALESCE(MAX(queue_position), -1) FROM documents").fetchone()[0]
            again = db.execute(
                "SELECT id FROM documents WHERE audio_mode = 'full' AND queue_position IS NULL "
                "AND deleted_at IS NULL ORDER BY prepared_at, created_at"
            ).fetchall()
            for n, (doc_id,) in enumerate(again, start=last + 1):
                db.execute(
                    "UPDATE documents SET background_synthesis = 1, queue_position = ? WHERE id = ?", (n, doc_id)
                )
            db.execute("UPDATE documents SET prepared_at = NULL")

        db.execute("UPDATE settings SET library_folder_path = ?", (str(library) if library else None,))
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("PRAGMA journal_mode=DELETE")


def _finish(
    data_dir: Path, staging: Path, info: BackupInfo, library: Path | None, undo: list[Path], cancel: threading.Event
) -> None:
    try:
        if library is not None:
            root = Path(os.path.realpath(library))
            for f in info.library_files:
                _check(cancel)
                src = library_scan._long_path(library / STAGING_LIBRARY / _staged(f["entry"]))
                dest = library.joinpath(*f["name"].split("/"))
                if not src.is_file() or not Path(os.path.realpath(dest)).is_relative_to(root):
                    raise BackupError(_DAMAGED)
                if os.path.lexists(library_scan._long_path(dest)):
                    continue  # never replace a file in the user's own folder
                missing = [p for p in reversed(dest.relative_to(library).parents) if p.parts]
                for p in missing:
                    d = library_scan._long_path(library / p)
                    if not d.exists():
                        d.mkdir()
                        undo.append(d)
                long_dest = library_scan._long_path(dest)
                os.rename(src, long_dest)
                undo.append(long_dest)
    finally:
        if library is not None:
            _remove_library_staging(library)
    _check(cancel)
    previous = data_dir / PREVIOUS
    if previous.exists():
        shutil.rmtree(previous)
    if library is not None and undo:
        _note_placed(staging, library, undo)
    with open(staging / _READY, "w", encoding="utf-8") as f:
        os.fsync(f.fileno())


def _note_placed(staging: Path, library: Path, placed: list[Path]) -> None:
    """Each file with its size and time: one that was changed since is the
    user's own."""
    root = library_scan._long_path(library)
    found = []
    for p in placed:
        st = p.stat()
        found.append([p.relative_to(root).as_posix(), None if p.is_dir() else [st.st_size, st.st_mtime_ns]])
    (staging / _PLACED).write_text(json.dumps({"folder": str(library), "placed": found}), encoding="utf-8")


def _read_placed(top: Path) -> tuple[Path, list[tuple[str, list[int] | None]]] | None:
    try:
        data = json.loads((top / _PLACED).read_bytes())
        return Path(data["folder"]), [(name, stamp) for name, stamp in data["placed"]]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        _log.warning("restore: couldn't read which books were put in the library folder", exc_info=True)
        return None


def _remove_placed(top: Path) -> None:
    """Takes the restored books out of the library folder again: the next sync
    would add them to the library that stays."""
    if (noted := _read_placed(top)) is None:
        return
    folder, placed = noted
    for name, stamp in reversed(placed):
        path = library_scan._long_path(folder / name)
        try:
            if stamp is None:
                if not any(path.iterdir()):
                    path.rmdir()
            elif [(st := path.stat()).st_size, st.st_mtime_ns] == stamp:
                path.unlink()
        except FileNotFoundError:
            continue
        except OSError:
            _log.warning("restore: couldn't remove %s", path, exc_info=True)
    (top / _PLACED).unlink(missing_ok=True)


def waiting_books(data_dir: Path, library: Path) -> set[str]:
    """Books of a prepared restore that are in the library folder already:
    not books of the library that is open now."""
    noted = _read_placed(data_dir / STAGING)
    if noted is None or os.path.realpath(noted[0]) != os.path.realpath(library):
        return set()
    return {name for name, stamp in noted[1] if stamp is not None}


def is_pending(data_dir: Path) -> bool:
    return (data_dir / STAGING / _READY).exists()


def discard_pending(data_dir: Path) -> None:
    """Forget a prepared restore. The marker goes first."""
    staging = data_dir / STAGING
    (staging / _READY).unlink(missing_ok=True)
    _remove_placed(staging)
    shutil.rmtree(staging, ignore_errors=True)


# -- the swap, at startup --------------------------------------------------


def _count_as_written_now(path: Path) -> None:
    """A phone asks for what was written since its last sync, which is later
    than anything in a backup: without this it never gets the bookmarks that
    came back. Just before the swap, as the phone can sync until then."""
    now = bookmarks.now_iso()
    with closing(sqlite3.connect(path)) as db:
        for table in ("bookmarks", "words"):
            db.execute(f"UPDATE {table} SET synced_at = ?", (now,))
        db.commit()


def apply_pending_restore(data_dir: Path) -> bool | None:
    """Call before opening the database. True: a restored library is in
    place; False: it failed and the old one is back; None: nothing to do.
    Safe to repeat after a crash at any point."""
    for leftover in data_dir.glob(f"{SNAPSHOT_PREFIX}*"):
        leftover.unlink(missing_ok=True)
    staging, previous = data_dir / STAGING, data_dir / PREVIOUS
    ready, install = staging / _READY, staging / _INSTALL
    if not staging.exists():
        return None
    if not ready.exists() and not install.exists():
        discard_pending(data_dir)  # interrupted while unpacking, or while discarding
        return None
    try:
        if ready.exists():
            _count_as_written_now(staging / _DB)
            previous.mkdir(exist_ok=True)
            for name in (*_DB_FILES, "docs"):
                if (data_dir / name).exists():
                    os.rename(data_dir / name, previous / name)
            os.rename(ready, install)
        for name in (_DB, "docs"):
            if (staging / name).exists():
                os.rename(staging / name, data_dir / name)
        if (staging / _VOICES).exists():
            os.rename(staging / _VOICES, previous / _VOICES)  # see install_voices
        if (staging / _PLACED).exists():
            os.rename(staging / _PLACED, previous / _PLACED)  # see roll_back
        shutil.rmtree(staging, ignore_errors=True)
        _log.info("the restored library is in place")
        return True
    except (OSError, sqlite3.Error):
        _log.exception("restoring the backup failed; going back to the previous library")
        roll_back(data_dir)
        return False


def roll_back(data_dir: Path) -> bool:
    """Puts the library from before the restore back. False if there is none."""
    previous = data_dir / PREVIOUS
    back = [n for n in (*_DB_FILES, "docs") if (previous / n).exists()]
    if _DB in back:
        for name in _DB_FILES:
            (data_dir / name).unlink(missing_ok=True)
    for name in back:
        if name == "docs" and (data_dir / name).exists():
            shutil.rmtree(data_dir / name)
        os.rename(previous / name, data_dir / name)
    discard_pending(data_dir)
    _remove_placed(previous)
    shutil.rmtree(previous, ignore_errors=True)
    return bool(back)


def install_voices(data_dir: Path) -> None:
    """The restored library has opened: add the voices that came with it. Call
    before asking an engine for its voices. Does nothing without any. If it
    fails they stay where they are, for the next start."""
    voices = data_dir / PREVIOUS / _VOICES
    if not voices.exists():
        return
    try:
        own_voices.install(voices)
    except Exception:
        _log.exception("couldn't put all restored voices in place; trying again at the next start")
        return
    shutil.rmtree(voices, ignore_errors=True)


def remove_previous(data_dir: Path) -> None:
    """The restored library has opened: the old one can go. Blocking. Voices
    that `install_voices` couldn't put in place stay."""
    previous = data_dir / PREVIOUS
    audio_locations.library_was_restored(previous / "docs")
    if not (previous / _VOICES).exists():
        shutil.rmtree(previous, ignore_errors=True)
        return
    for name in (*_DB_FILES, _PLACED):
        (previous / name).unlink(missing_ok=True)
    shutil.rmtree(previous / "docs", ignore_errors=True)
