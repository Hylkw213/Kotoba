from __future__ import annotations

import json
import os

import pytest

from app.config import get_docs_dir
from app.services import chunk_store


def _write(doc_id: str, chunks: list[dict]) -> None:
    d = get_docs_dir() / doc_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "chunks.json").write_text(json.dumps(chunks))


def _chunks(n: int, tag: str = "") -> list[dict]:
    return [{"id": f"c{i}{tag}", "index": i} for i in range(n)]


@pytest.fixture(autouse=True)
def _clean(data_dir):
    chunk_store.clear()
    yield
    chunk_store.clear()


async def test_cache_hit_returns_same_list_and_does_not_reparse(monkeypatch):
    _write("d1", _chunks(3))
    first = await chunk_store.load_chunks("d1")
    calls = []
    real = json.loads
    monkeypatch.setattr(chunk_store.json, "loads", lambda *a, **k: calls.append(1) or real(*a, **k))
    assert await chunk_store.load_chunks("d1") is first
    assert (await chunk_store.chunk_by_id("d1", "c2"))["index"] == 2
    assert await chunk_store.chunk_by_id("d1", "nope") is None
    assert calls == []


async def test_reload_when_file_changes_on_disk():
    _write("d1", _chunks(2))
    assert len(await chunk_store.load_chunks("d1")) == 2
    path = get_docs_dir() / "d1" / "chunks.json"
    st = path.stat()
    _write("d1", _chunks(5))
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))  # even if size/mtime coincide
    assert len(await chunk_store.load_chunks("d1")) == 5
    assert await chunk_store.chunk_by_id("d1", "c4") is not None


async def test_explicit_invalidate_forces_reparse(monkeypatch):
    _write("d1", _chunks(2))
    first = await chunk_store.load_chunks("d1")
    chunk_store.invalidate("d1")
    second = await chunk_store.load_chunks("d1")
    assert second == first and second is not first


async def test_lru_bound():
    for i in range(chunk_store.MAX_CACHED_DOCS + 4):
        _write(f"d{i}", _chunks(1))
        await chunk_store.load_chunks(f"d{i}")
    assert len(chunk_store._cache) == chunk_store.MAX_CACHED_DOCS
    keys = list(chunk_store._cache)
    assert str(get_docs_dir() / "d0" / "chunks.json") not in keys  # oldest evicted
    assert str(get_docs_dir() / f"d{chunk_store.MAX_CACHED_DOCS + 3}" / "chunks.json") in keys


async def test_missing_file_raises_file_not_found():
    with pytest.raises(FileNotFoundError):
        await chunk_store.load_chunks("nope")
    with pytest.raises(FileNotFoundError):
        await chunk_store.chunk_by_id("nope", "c0")


async def test_corrupt_file_raises_value_error():
    d = get_docs_dir() / "bad"
    d.mkdir(parents=True)
    (d / "chunks.json").write_text("{not json")
    with pytest.raises(ValueError):
        await chunk_store.load_chunks("bad")
    (d / "chunks.json").write_text('{"a": 1}')
    with pytest.raises(ValueError):
        await chunk_store.load_chunks("bad")


def test_chunk_count_follows_the_file_and_leaves_the_lru_alone():
    _write("d1", _chunks(3))
    assert chunk_store.chunk_count_sync("d1") == 3
    assert not chunk_store._cache  # a count doesn't cache the whole list
    _write("d1", _chunks(5, "b"))
    os.utime(chunk_store.chunks_path("d1"), ns=(1, 1))  # differ even on a coarse clock
    assert chunk_store.chunk_count_sync("d1") == 5
