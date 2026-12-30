"""Shared, bounded cache of each document's `chunks.json`.

`chunks.json` is multi-MB for a big book and used to be re-read and
re-parsed (synchronously, on the event loop) by every caller -- most
painfully by `GET /audio/{chunk}.opus`, the player's hottest endpoint.
This module is the one place that reads it.

- Entries are validated against the file's `(mtime_ns, size, inode)` on
  every access (one `stat`), so an atomic rewrite by re-extraction is
  picked up even without an explicit `invalidate`. Callers that write or
  delete a doc's files should still call `invalidate(doc_id)`.
- At most `MAX_CACHED_DOCS` documents are kept (LRU).
- Parsing happens in a thread (`load_chunks`/`chunk_by_id`); the `*_sync`
  variants are for code that already runs off the loop.
- The returned list and dicts are SHARED: treat them as read-only (copy
  before sorting or mutating).

Errors: `FileNotFoundError` when the doc has no `chunks.json`,
`ValueError` when it is unreadable/not a JSON list.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Any

from app.atomic_write import temp_beside
from app.config import get_docs_dir

MAX_CACHED_DOCS = 16

_Sig = tuple[int, int, int]


class _Entry:
    __slots__ = ("sig", "chunks", "by_id")

    def __init__(self, sig: _Sig, chunks: list[dict[str, Any]]) -> None:
        self.sig = sig
        self.chunks = chunks
        self.by_id = {c["id"]: c for c in chunks}


_cache: OrderedDict[str, _Entry] = OrderedDict()
_lock = threading.Lock()


def _path_for(doc_id: str) -> Path:
    return get_docs_dir() / doc_id / "chunks.json"


def _entry_sync(path: Path) -> _Entry:
    key = str(path)
    st = path.stat()  # FileNotFoundError propagates
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    with _lock:
        entry = _cache.get(key)
        if entry is not None and entry.sig == sig:
            _cache.move_to_end(key)
            return entry
    try:
        chunks = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(chunks, list):
            raise ValueError("chunks.json is not a list")
        entry = _Entry(sig, chunks)
    except (KeyError, TypeError, UnicodeDecodeError) as exc:
        raise ValueError(f"unreadable chunks.json: {exc}") from exc
    with _lock:
        _cache[key] = entry
        _cache.move_to_end(key)
        while len(_cache) > MAX_CACHED_DOCS:
            _cache.popitem(last=False)
    return entry


# `path -> (sig, len)`: chunk counts for listings over every doc (Storage),
# which would otherwise push the playing doc out of the small `_cache`.
_counts: dict[str, tuple[_Sig, int]] = {}


def chunk_count_sync(doc_id: str) -> int:
    """How many chunks `doc_id` has, without caching its whole list."""
    path = _path_for(doc_id)
    key = str(path)
    st = path.stat()  # FileNotFoundError propagates
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    with _lock:
        entry = _cache.get(key)
        if entry is not None and entry.sig == sig:
            return len(entry.chunks)
        hit = _counts.get(key)
        if hit is not None and hit[0] == sig:
            return hit[1]
    chunks = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(chunks, list):
        raise ValueError("chunks.json is not a list")
    with _lock:
        _counts[key] = (sig, len(chunks))
    return len(chunks)


def chunks_path(doc_id: str) -> Path:
    """Where `doc_id`'s chunk list lives (for callers that only `stat` it)."""
    return _path_for(doc_id)


def load_chunks_sync(doc_id: str) -> list[dict[str, Any]]:
    return _entry_sync(_path_for(doc_id)).chunks


def load_chunks_from_dir_sync(doc_dir: Path) -> list[dict[str, Any]]:
    return _entry_sync(doc_dir / "chunks.json").chunks


def chunk_by_id_from_dir_sync(doc_dir: Path, chunk_id: str) -> dict[str, Any] | None:
    return _entry_sync(doc_dir / "chunks.json").by_id.get(chunk_id)


def chunk_index_sync(doc_id: str) -> dict[str, dict[str, Any]]:
    """`chunk_id -> chunk` for the whole doc (shared, read-only)."""
    return _entry_sync(_path_for(doc_id)).by_id


def chunks_from(chunks: list[dict[str, Any]], sentence_id: str | None) -> list[dict[str, Any]]:
    """`chunks` (in reading order) from the one holding `sentence_id` on;
    all of them for None or a sentence that isn't in the text."""
    if sentence_id:
        for i, chunk in enumerate(chunks):
            if sentence_id in chunk.get("sentence_ids", ()):
                return chunks[i:]
    return chunks


async def load_chunks(doc_id: str) -> list[dict[str, Any]]:
    path = _path_for(doc_id)
    if _is_fresh(path):
        return _entry_sync(path).chunks
    return (await asyncio.to_thread(_entry_sync, path)).chunks


async def chunk_by_id(doc_id: str, chunk_id: str) -> dict[str, Any] | None:
    path = _path_for(doc_id)
    if _is_fresh(path):
        return _entry_sync(path).by_id.get(chunk_id)
    return (await asyncio.to_thread(_entry_sync, path)).by_id.get(chunk_id)


def _is_fresh(path: Path) -> bool:
    """Cheap on-loop check: cached and unchanged on disk (one `stat`)."""
    try:
        st = path.stat()
    except OSError:
        return False
    with _lock:
        entry = _cache.get(str(path))
    return entry is not None and entry.sig == (st.st_mtime_ns, st.st_size, st.st_ino)


def invalidate(doc_id: str) -> None:
    with _lock:
        _cache.pop(str(_path_for(doc_id)), None)


def invalidate_dir(doc_dir: Path) -> None:
    with _lock:
        _cache.pop(str(doc_dir / "chunks.json"), None)


class ChangedMeanwhile(Exception):
    """The book was written by something else since it was read."""


def stamp(path: Path) -> list[int]:
    """Tells whether a file was written again. Take it before reading it."""
    st = path.stat()
    return [st.st_mtime_ns, st.st_size]


@contextmanager
def unless_changed(path: Path, before: list[int], lock: AbstractContextManager[Any]) -> Iterator[None]:
    """As the `lock` of `put_file_sync`: nobody else swaps a book's chunks while
    it is held, and the ones about to be replaced are the ones that were read."""
    with lock:
        if stamp(path) != before:
            raise ChangedMeanwhile
        yield


def write_dir_sync(doc_dir: Path, chunks: list[dict[str, Any]], *, lock: AbstractContextManager[Any] | None = None) -> None:
    """Rewrites a book's chunks.json in one rename and drops the cached copy.
    Blocking. `lock` is held only around the rename (the file is written
    before), e.g. `audio_store.AUDIO_DELETE_LOCK` so the swap can't land
    halfway through an audio delete."""
    with temp_beside(doc_dir / "chunks.json") as tmp:
        write_file_sync(tmp, chunks)
        put_file_sync(doc_dir, tmp, lock=lock)


def write_file_sync(path: Path, chunks: list[dict[str, Any]]) -> None:
    """`write_dir_sync`'s first half, which takes long: a worker process can
    do it."""
    path.write_text(json.dumps(chunks, indent=2), encoding="utf-8")


def put_file_sync(doc_dir: Path, written: Path, *, lock: AbstractContextManager[Any] | None = None) -> None:
    """The second half: `written` becomes the book's chunks.json."""
    with lock or nullcontext():
        os.replace(written, doc_dir / "chunks.json")
        invalidate_dir(doc_dir)


def clear() -> None:
    with _lock:
        _cache.clear()
        _counts.clear()
