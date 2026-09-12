"""`services/export.py`: assembles a 3-chapter fake-engine document into an
m4b/mp3, checked with real `ffmpeg`/`ffprobe` subprocesses (no mocking the
assembly step — only the TTS engine is faked, per `tests/fake_engine.py`).

Follows the manual db/EventBus/EngineManager wiring pattern from
`test_scheduler.py` rather than the full ASGI `client` fixture, since
`export.create_export` doesn't need a running app — just the same
`aiosqlite.Connection` + `EventBus` + `EngineManager` the router hands it.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import time

import pytest

from app.config import get_docs_dir
from app.db import open_db
from app.services import audio_store, export
from app.services.engines import EngineManager
from app.services.events import EventBus
from tests.fake_engine import FakeEngine, make_transport

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not available on this host",
)

DOC_ID = "doc-export-1"
CHAPTERS = [
    {"id": "ch-0", "index": 0, "title": "Chapter One", "level": 1, "start_page": 1, "block_ids": ["b0"]},
    {"id": "ch-1", "index": 1, "title": "Chapter Two", "level": 1, "start_page": 2, "block_ids": ["b1", "fn1"]},
    {"id": "ch-2", "index": 2, "title": "Chapter Three", "level": 1, "start_page": 3, "block_ids": ["b2"]},
]
BLOCKS = [
    {"id": "b0", "chapter_id": "ch-0", "kind": "text", "page": 1, "skippable": False},
    {"id": "b1", "chapter_id": "ch-1", "kind": "text", "page": 2, "skippable": False},
    {"id": "fn1", "chapter_id": "ch-1", "kind": "footnote", "page": 2, "skippable": True},
    {"id": "b2", "chapter_id": "ch-2", "kind": "text", "page": 3, "skippable": False},
]


def _chunk(idx: int, chapter_id: str, block_id: str, text: str, gap_before_ms: int = 0) -> dict:
    return {
        "id": f"chunk-{idx:05d}",
        "index": idx,
        "chapter_id": chapter_id,
        "block_id": block_id,
        "sentence_ids": [f"{block_id}:s{idx}"],
        "char_start": 0,
        "char_end": len(text),
        "text": text,
        "normalized_text": text,
        "text_hash": f"hash-{idx}",
        "gap_before_ms": gap_before_ms,
        "is_heading": False,
    }


CHUNKS = [
    _chunk(0, "ch-0", "b0", "This is the first chapter of the book", gap_before_ms=0),
    _chunk(1, "ch-0", "b0", "It continues here with a second sentence", gap_before_ms=400),
    _chunk(2, "ch-1", "b1", "Now begins the second chapter of the book", gap_before_ms=1000),
    _chunk(3, "ch-1", "fn1", "See the appendix for details on this footnote", gap_before_ms=400),
    _chunk(4, "ch-1", "b1", "The chapter continues after the footnote", gap_before_ms=400),
    _chunk(5, "ch-2", "b2", "Finally the third and last chapter begins", gap_before_ms=1000),
]


def _write_doc_files(doc_id: str) -> None:
    doc_dir = get_docs_dir() / doc_id
    doc_dir.mkdir(parents=True, exist_ok=True)
    (doc_dir / "chunks.json").write_text(json.dumps(CHUNKS))
    (doc_dir / "text.json").write_text(
        json.dumps({"title": "t", "page_count": 3, "chapters": CHAPTERS, "blocks": BLOCKS})
    )


async def _insert_doc(db, doc_id: str, title: str = "Test Book") -> None:
    await db.execute(
        "INSERT INTO documents (id, title, filename, status, created_at) VALUES (?,?,?,?,?)",
        (doc_id, title, "f.pdf", "ready", "now"),
    )
    await db.commit()


async def _make_ctx(tmp_path, engines: list[FakeEngine]):
    db = await open_db(tmp_path / "test.sqlite")
    bus = EventBus()
    from app.config import EngineConfig

    configs = [
        EngineConfig(id=e.engine_id, display_name=e.engine_id, url=e.base_url, coresident=e.coresident)
        for e in engines
    ]
    mgr = EngineManager(bus, configs, transport=make_transport(engines))
    return db, bus, mgr


async def _wait_for_job(db, job_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        cur = await db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,))
        row = await cur.fetchone()
        assert row is not None
        if row["status"] in ("done", "failed"):
            return dict(row)
        await asyncio.sleep(0.05)
    raise TimeoutError(f"export job {job_id} did not finish in {timeout}s")


def _ffprobe_chapters(path) -> list[dict]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_chapters", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    return json.loads(out.stdout)["chapters"]


def _ffprobe_duration(path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, check=True,
    )
    return float(out.stdout.strip())


def _expected_duration_s(chunks: list[dict], engine: FakeEngine) -> float:
    total = 0.0
    for c in chunks:
        total += (c.get("gap_before_ms") or 0) / 1000.0
        total += max(0.05, len(c["text"]) / engine.chars_per_second)
    return total


async def test_export_m4b_has_3_chapters_and_correct_total_duration(data_dir, tmp_path):
    _write_doc_files(DOC_ID)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native")
    db, bus, mgr = await _make_ctx(tmp_path, [kokoro])
    try:
        await _insert_doc(db, DOC_ID)
        job_id = await export.create_export(
            db=db, bus=bus, engines=mgr, background_tasks=set(),
            doc_id=DOC_ID, fmt="m4b", engine_id="kokoro", voice_id="v1", speed=1.0,
            include_skippable=False,
        )
        job = await _wait_for_job(db, job_id)
        assert job["status"] == "done", job
        out_path = job["result_path"]
        assert out_path and out_path.endswith(".m4b")

        chapters = _ffprobe_chapters(out_path)
        assert len(chapters) == 3
        titles = [c["tags"]["title"] for c in chapters]
        assert titles == ["Chapter One", "Chapter Two", "Chapter Three"]

        # monotonic, non-overlapping (touching is fine; never going backwards
        # or into the next chapter's range).
        starts = [int(c["start_time_ms"]) if "start_time_ms" in c else int(float(c["start_time"]) * 1000) for c in chapters]
        bounds = []
        for c in chapters:
            start_ms = round(float(c["start_time"]) * 1000)
            end_ms = round(float(c["end_time"]) * 1000)
            bounds.append((start_ms, end_ms))
        assert bounds[0][0] == 0  # chapter 1 starts at 0
        for i in range(len(bounds)):
            assert bounds[i][0] <= bounds[i][1]
        for i in range(len(bounds) - 1):
            assert bounds[i][1] <= bounds[i + 1][0]

        # non-skippable chunks only (fn1 excluded): chunks 0,1,2,4,5
        included = [c for c in CHUNKS if c["block_id"] != "fn1"]
        expected_s = _expected_duration_s(included, kokoro)
        actual_s = _ffprobe_duration(out_path)
        assert abs(actual_s - expected_s) < 0.5, (actual_s, expected_s)

        # the excluded footnote chunk was never synthesized.
        fn_chunk = next(c for c in CHUNKS if c["block_id"] == "fn1")
        assert audio_store.status(fn_chunk, DOC_ID, "kokoro", "v1", 1.0) == "pending"
    finally:
        await mgr.stop()
        await db.close()


async def test_export_mp3(data_dir, tmp_path):
    _write_doc_files(DOC_ID)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native")
    db, bus, mgr = await _make_ctx(tmp_path, [kokoro])
    try:
        await _insert_doc(db, DOC_ID)
        job_id = await export.create_export(
            db=db, bus=bus, engines=mgr, background_tasks=set(),
            doc_id=DOC_ID, fmt="mp3", engine_id="kokoro", voice_id="v1", speed=1.0,
            include_skippable=False,
        )
        job = await _wait_for_job(db, job_id)
        assert job["status"] == "done", job
        out_path = job["result_path"]
        assert out_path and out_path.endswith(".mp3")

        import os

        assert os.path.getsize(out_path) > 0
        included = [c for c in CHUNKS if c["block_id"] != "fn1"]
        expected_s = _expected_duration_s(included, kokoro)
        actual_s = _ffprobe_duration(out_path)
        assert abs(actual_s - expected_s) < 0.5, (actual_s, expected_s)
    finally:
        await mgr.stop()
        await db.close()


async def test_export_include_skippable_true_includes_footnote(data_dir, tmp_path):
    doc_id = "doc-export-2"
    _write_doc_files(doc_id)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native")
    db, bus, mgr = await _make_ctx(tmp_path, [kokoro])
    try:
        await _insert_doc(db, doc_id)
        job_id = await export.create_export(
            db=db, bus=bus, engines=mgr, background_tasks=set(),
            doc_id=doc_id, fmt="m4b", engine_id="kokoro", voice_id="v1", speed=1.0,
            include_skippable=True,
        )
        job = await _wait_for_job(db, job_id)
        assert job["status"] == "done", job

        fn_chunk = next(c for c in CHUNKS if c["block_id"] == "fn1")
        assert audio_store.status(fn_chunk, doc_id, "kokoro", "v1", 1.0) == "ready"

        expected_s = _expected_duration_s(CHUNKS, kokoro)
        actual_s = _ffprobe_duration(job["result_path"])
        assert abs(actual_s - expected_s) < 0.5, (actual_s, expected_s)

        chapters = _ffprobe_chapters(job["result_path"])
        assert len(chapters) == 3
    finally:
        await mgr.stop()
        await db.close()


async def test_get_job_and_download_endpoints(data_dir, tmp_path, client):
    """The router glue: `POST .../exports` -> `GET /api/jobs/{id}` ->
    `GET /api/exports/{id}/download`, against the full app with its
    `EngineManager` transport swapped for a `FakeEngine`."""
    doc_id = "doc-export-router"
    _write_doc_files(doc_id)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native")
    db = client.app.state.db
    await _insert_doc(db, doc_id)
    await db.execute(
        "UPDATE documents SET engine_id='kokoro', voice_id='v1', speed=1.0 WHERE id=?", (doc_id,)
    )
    await db.commit()

    # Swap in a fake engine transport/config for this test's request.
    client.app.state.engines._client = client.app.state.engines._client.__class__(
        timeout=client.app.state.engines._client.timeout, transport=make_transport([kokoro])
    )
    from app.config import EngineConfig

    client.app.state.engines.configs = {
        "kokoro": EngineConfig(id="kokoro", display_name="kokoro", url=kokoro.base_url, coresident=True)
    }

    r = await client.post(f"/api/docs/{doc_id}/exports", json={"format": "m4b"})
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]

    deadline = time.monotonic() + 30.0
    job = None
    while time.monotonic() < deadline:
        r = await client.get(f"/api/jobs/{job_id}")
        assert r.status_code == 200
        job = r.json()
        if job["status"] in ("done", "failed"):
            break
        await asyncio.sleep(0.05)
    assert job is not None and job["status"] == "done", job

    r = await client.get(f"/api/exports/{job_id}/download")
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/mp4"
    assert len(r.content) > 0
