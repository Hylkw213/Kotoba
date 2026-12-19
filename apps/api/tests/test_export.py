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
from typing import Any

import pytest

from app.config import get_docs_dir
from app.db import open_db
from app.services import audio_store, chunk_pause, export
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


def _long_chunk(idx: int, chapter_id: str, block_id: str, n_chars: int, gap_before_ms: int = 0) -> dict:
    """Like `_chunk`, but with `n_chars` of real (repeating) text instead
    of one short sentence -- used by the encoding-progress test below,
    which needs enough `FakeEngine`-synthesized audio (at its default
    `chars_per_second=20.0`) for the final ffmpeg mux to run long enough
    for its own `-progress` reporting period to land an in-progress tick,
    not just the stage-boundary 0%/100% events."""
    text = ("The quick brown fox jumps over the lazy dog. " * ((n_chars // 47) + 1))[:n_chars]
    return _chunk(idx, chapter_id, block_id, text, gap_before_ms=gap_before_ms)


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
    # Each chunk is followed by its tail pause (chunk_pause): 350 ms plus the
    # next chunk's gap_before_ms; the first chunk's own gap is not rendered.
    pauses = chunk_pause.tail_pauses_ms(chunks)
    total = 0.0
    for c in chunks:
        total += pauses[c["id"]] / 1000.0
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


async def test_synthesize_at_native_speed_honors_engine_meta_degraded(data_dir, tmp_path):
    """Regression test: `export._synthesize_at_native_speed` must mark a
    chunk `degraded` when the engine's own `meta.degraded=True` says so,
    even though the export-side duration heuristic (`_is_degraded`) sees
    nothing wrong with this short, in-bounds chunk."""
    doc_id = "doc-export-degraded"
    chunk = CHUNKS[0]
    _write_doc_files(doc_id)
    kokoro = FakeEngine(
        "kokoro", "http://kokoro.test", coresident=True, timing_source="native",
        initially_loaded=True, force_degraded=True,
    )
    db, bus, mgr = await _make_ctx(tmp_path, [kokoro])
    try:
        await _insert_doc(db, doc_id)
        await mgr.acquire("kokoro")
        await export._synthesize_at_native_speed(
            db=db, engines=mgr, doc_id=doc_id, chunk=chunk, engine_id="kokoro", voice_id="v1",
        )
        row = await audio_store.get_chunk_audio(db, doc_id, chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "degraded"
    finally:
        await mgr.stop()
        await db.close()


async def test_synthesize_at_native_speed_guards_against_normalized_text_not_source(
    data_dir, tmp_path
):
    """Regression test: `_is_degraded` must bound against `normalized_text`
    (what's actually sent to the engine), not the source `text` -- number
    expansion can make normalized_text run several times longer than the
    source, and bounding against the shorter source text used to
    false-positive-flag these chunks as `degraded`."""
    doc_id = "doc-export-normalized-guard"
    source_text = "$12,345.67"
    normalized_text = "twelve thousand, three hundred and forty-five dollars, sixty-seven cents"
    assert len(normalized_text) > 2 * len(source_text)

    chunk = {
        "id": "chunk-00000",
        "index": 0,
        "chapter_id": "ch-0",
        "block_id": "b0",
        "sentence_ids": ["b0:s0"],
        "char_start": 0,
        "char_end": len(source_text),
        "text": source_text,
        "normalized_text": normalized_text,
        "text_hash": "hash-0",
        "gap_before_ms": 0,
        "is_heading": False,
    }
    doc_dir = get_docs_dir() / doc_id
    doc_dir.mkdir(parents=True, exist_ok=True)
    (doc_dir / "chunks.json").write_text(json.dumps([chunk]))
    (doc_dir / "text.json").write_text(
        json.dumps(
            {
                "title": "t",
                "page_count": 1,
                "chapters": [
                    {"id": "ch-0", "index": 0, "title": "Ch", "level": 1, "start_page": 1, "block_ids": ["b0"]}
                ],
                "blocks": [{"id": "b0", "chapter_id": "ch-0", "kind": "text", "page": 1, "skippable": False}],
            }
        )
    )
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native", initially_loaded=True)
    db, bus, mgr = await _make_ctx(tmp_path, [kokoro])
    try:
        await _insert_doc(db, doc_id)
        await mgr.acquire("kokoro")
        await export._synthesize_at_native_speed(
            db=db, engines=mgr, doc_id=doc_id, chunk=chunk, engine_id="kokoro", voice_id="v1",
        )
        assert kokoro.synth_calls
        assert kokoro.synth_calls[0][0] == normalized_text
        row = await audio_store.get_chunk_audio(db, doc_id, chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "ready"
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


def test_export_plan_credit_follows_global_setting(data_dir):
    doc_id = "doc-export-credit"
    chunk = lambda i, b: {**CHUNKS[0], "id": f"c{i}", "index": i, "block_id": b}  # noqa: E731
    chunks = [chunk(0, "b0"), chunk(1, "cr")]
    blocks = [
        {"id": "b0", "chapter_id": "ch-0", "kind": "text", "page": 1, "skippable": False},
        {"id": "cr", "chapter_id": "ch-0", "kind": "credit", "page": 1, "skippable": True},
    ]
    d = get_docs_dir() / doc_id
    d.mkdir(parents=True)
    (d / "chunks.json").write_text(json.dumps(chunks))
    (d / "text.json").write_text(
        json.dumps({"title": "t", "page_count": 1, "chapters": CHAPTERS, "blocks": blocks})
    )
    ids = lambda skip, inc=False: [  # noqa: E731
        c["id"] for c in export.compute_export_plan(doc_id, "kokoro", "v1", 1.0, inc, skip)[0]
    ]
    assert ids(True) == ["c0"]
    assert ids(False) == ["c0", "c1"]
    assert ids(True, inc=True) == ["c0", "c1"]


def test_export_plan_reference_follows_the_books_toggle(data_dir):
    doc_id = "doc-export-ref"
    chunk = lambda i, b: {**CHUNKS[0], "id": f"c{i}", "index": i, "block_id": b}  # noqa: E731
    chunks = [chunk(0, "b0"), chunk(1, "cr")]
    blocks = [
        {"id": "b0", "chapter_id": "ch-0", "kind": "text", "page": 1, "skippable": False},
        {"id": "cr", "chapter_id": "ch-0", "kind": "reference", "page": 1, "skippable": True},
    ]
    d = get_docs_dir() / doc_id
    d.mkdir(parents=True)
    (d / "chunks.json").write_text(json.dumps(chunks))
    (d / "text.json").write_text(
        json.dumps({"title": "t", "page_count": 1, "chapters": CHAPTERS, "blocks": blocks})
    )
    ids = lambda skip, inc=False: [  # noqa: E731
        c["id"] for c in export.compute_export_plan(doc_id, "kokoro", "v1", 1.0, inc, skip_references=skip)[0]
    ]
    assert ids(True) == ["c0"]
    assert ids(False) == ["c0", "c1"]
    assert ids(True, inc=True) == ["c0", "c1"]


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


async def _start_and_finish_export(
    client, doc_id: str, *, doc_speed: float = 1.0, body: dict | None = None
) -> str:
    """Shared router-level setup for the two `.../download` tests below
    (and the speed-related router tests): writes doc files, wires a
    `FakeEngine` transport into the running app, starts an export via the
    router, and polls until it's done. Returns the job id.

    `doc_speed` seeds the document's *live playback* speed (`documents.
    speed`) -- exports must ignore it (see `test_export_always_uses_1x_
    speed_regardless_of_document_speed` below). `body` overrides/extends
    the POST body (default just `{"format": "m4b"}`), for asserting the
    deprecated `speed` field in the request is also ignored."""
    _write_doc_files(doc_id)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native")
    db = client.app.state.db
    await _insert_doc(db, doc_id)
    await db.execute(
        "UPDATE documents SET engine_id='kokoro', voice_id='v1', speed=? WHERE id=?", (doc_speed, doc_id)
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

    r = await client.post(f"/api/docs/{doc_id}/exports", json=body or {"format": "m4b"})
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
    return job_id


async def test_export_always_uses_1x_speed_regardless_of_document_speed(
    data_dir, tmp_path, client
):
    """Exports must always run at 1.0x, even when the document's live
    playback `speed` is something else (e.g. 1.5x, as in the reported
    screenshot) -- see `routers/exports.py::start_export`, which now
    hardcodes `speed = 1.0` unconditionally."""

    job_id = await _start_and_finish_export(client, "doc-export-speed-1", doc_speed=1.5)

    r = await client.get("/api/docs/doc-export-speed-1/exports")
    assert r.status_code == 200
    items = r.json()
    match = next(i for i in items if i["job_id"] == job_id)
    assert match["speed"] == 1.0


async def test_export_ignores_explicit_deprecated_speed_in_request_body(
    data_dir, tmp_path, client
):
    """Backward compatibility: an old web client that still sends `speed`
    explicitly in the POST body must not be rejected, and the value it
    sends must be ignored -- the resulting job still records `speed:
    1.0`."""

    job_id = await _start_and_finish_export(
        client, "doc-export-speed-2", doc_speed=1.0, body={"format": "m4b", "speed": 1.5}
    )

    r = await client.get("/api/docs/doc-export-speed-2/exports")
    assert r.status_code == 200
    items = r.json()
    match = next(i for i in items if i["job_id"] == job_id)
    assert match["speed"] == 1.0


async def test_get_job_and_download_endpoints(data_dir, tmp_path, client):
    """The router glue: `POST .../exports` -> `GET /api/jobs/{id}` ->
    `GET /api/exports/{id}/download`, against the full app with its
    `EngineManager` transport swapped for a `FakeEngine`."""
    job_id = await _start_and_finish_export(client, "doc-export-router")

    r = await client.get(f"/api/exports/{job_id}/download")
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/mp4"
    assert len(r.content) > 0


async def test_download_endpoint_supports_head(data_dir, tmp_path, client):
    """`HEAD /api/exports/{id}/download` must return the same headers
    (content-type, content-length, content-disposition) as the equivalent
    `GET`, with an empty body -- regression test for `curl -I` giving 405."""
    job_id = await _start_and_finish_export(client, "doc-export-router-head")

    r = await client.get(f"/api/exports/{job_id}/download")
    assert r.status_code == 200

    head = await client.head(f"/api/exports/{job_id}/download")
    assert head.status_code == 200
    assert head.headers["content-type"] == r.headers["content-type"]
    assert head.headers["content-length"] == r.headers["content-length"]
    assert head.headers["content-disposition"] == r.headers["content-disposition"]
    assert head.content == b""


# -- encoding-stage progress instrumentation --------------------------------
#
# `_assemble`'s final concat->mux ffmpeg call used to run with no progress
# instrumentation at all: the `ProgressTracker` snapshot just sat frozen
# (whatever it last was at the end of synthesis) for the entire mux, which
# on this repo's real 2h45min sample book takes minutes. The fix feeds
# ffmpeg's own `-progress pipe:1 -nostats` stream (parsed by
# `export._FfmpegProgressParser`) into the tracker in real time. The opus
# decode step turned out to be non-trivial too -- measured directly against
# this repo's sample book (`doc-bb7a81c4ae24`, 771 chunks / ~135 min of
# audio): decoding all chunks' cached `.opus` to WAV took ~40s wall time,
# essentially the SAME order of magnitude as the final encode on the same
# book (~44s) -- so it gets its own "decoding" stage rather than being
# folded silently into "encoding" or left unaccounted for (see `_assemble`'s
# docstring for the same numbers).

# A real `-progress pipe:1 -nostats` transcript, captured from an actual
# `ffmpeg ... -c:a aac ...` run against this repo's sample audio (2 report
# blocks: one mid-encode, one at completion) -- used to unit-test
# `_FfmpegProgressParser`/`_progress_out_time_s` against real ffmpeg output
# rather than a hand-typed guess at the wire format.
_CAPTURED_PROGRESS_SAMPLE = """\
bitrate=  68.7kbits/s
total_size=786476
out_time_us=91562667
out_time_ms=91562667
out_time=00:01:31.562667
dup_frames=0
drop_frames=0
speed= 183x
progress=continue
bitrate=  70.1kbits/s
total_size=1029952
out_time_us=117533500
out_time_ms=117533500
out_time=00:01:57.533500
dup_frames=0
drop_frames=0
speed= 185x
progress=end
"""


def test_ffmpeg_progress_parser_extracts_blocks_from_captured_sample():
    parser = export._FfmpegProgressParser()
    blocks: list[dict[str, str]] = []
    for line in _CAPTURED_PROGRESS_SAMPLE.splitlines():
        block = parser.feed_line(line)
        if block is not None:
            blocks.append(block)

    assert len(blocks) == 2
    first, second = blocks

    assert first["progress"] == "continue"
    assert first["out_time_us"] == "91562667"
    assert first["speed"] == "183x"

    assert second["progress"] == "end"
    assert second["out_time_us"] == "117533500"

    # out_time_ms is (per ffmpeg's own long-standing quirk) ALSO
    # microseconds, not milliseconds -- both fields agree here, and the
    # parser must treat them the same way.
    assert first["out_time_ms"] == first["out_time_us"]


def test_ffmpeg_progress_parser_returns_none_mid_block():
    parser = export._FfmpegProgressParser()
    lines = _CAPTURED_PROGRESS_SAMPLE.splitlines()
    # Every line up to (but not including) the first "progress=..." line
    # is mid-block -- none of them are a complete, trustworthy snapshot.
    terminator_idx = next(i for i, line in enumerate(lines) if line.startswith("progress="))
    for line in lines[:terminator_idx]:
        assert parser.feed_line(line) is None


def test_progress_out_time_s_prefers_out_time_us_and_converts_to_seconds():
    assert export._progress_out_time_s({"out_time_us": "91562667"}) == pytest.approx(91.562667)
    assert export._progress_out_time_s({"out_time_us": "0"}) == 0.0
    # Falls back to out_time_ms only when out_time_us is absent -- and
    # treats it as microseconds too (see the parser test above).
    assert export._progress_out_time_s({"out_time_ms": "117533500"}) == pytest.approx(117.5335)
    assert export._progress_out_time_s({}) is None
    assert export._progress_out_time_s({"out_time_us": "not-a-number"}) is None


async def test_export_publishes_encoding_and_decoding_progress_events(data_dir, tmp_path, monkeypatch):
    """End-to-end: `export.create_export` -> real ffmpeg assembly, with
    enough fake audio that the final mux's own `-progress` reporting
    period (observed empirically at ~0.5s wall-clock, well under the
    ~185x realtime this repo's ffmpeg encodes at) lands at least one
    in-progress tick, not just the stage-boundary 0%/100% publishes.
    `_STAGE_PUBLISH_INTERVAL_S` is disabled so every tick actually reaches
    the bus instead of being rate-limited away (real usage throttles to
    ~1/s; this test cares that the plumbing WORKS, not about the
    production cadence, which `test_progress.py`/the throttle helper cover
    separately)."""
    monkeypatch.setattr(export, "_STAGE_PUBLISH_INTERVAL_S", 0.0)

    doc_id = "doc-export-progress"
    chapters = [
        {"id": "ch-0", "index": 0, "title": "Chapter One", "level": 1, "start_page": 1, "block_ids": ["b0"]}
    ]
    blocks = [{"id": "b0", "chapter_id": "ch-0", "kind": "text", "page": 1, "skippable": False}]
    # 6 chunks x 1000 chars @ FakeEngine's default chars_per_second=20.0 ->
    # ~300s (5 min) of fake audio -- comfortably past the ~92s needed for
    # a >=185x-realtime encode to run longer than one ~0.5s progress tick.
    chunks = [_long_chunk(i, "ch-0", "b0", 1000) for i in range(6)]

    doc_dir = get_docs_dir() / doc_id
    doc_dir.mkdir(parents=True, exist_ok=True)
    (doc_dir / "chunks.json").write_text(json.dumps(chunks))
    (doc_dir / "text.json").write_text(
        json.dumps({"title": "t", "page_count": 1, "chapters": chapters, "blocks": blocks})
    )

    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native")
    db, bus, mgr = await _make_ctx(tmp_path, [kokoro])
    try:
        await _insert_doc(db, doc_id)
        sub = await bus.subscribe(f"doc:{doc_id}")
        try:
            job_id = await export.create_export(
                db=db, bus=bus, engines=mgr, background_tasks=set(),
                doc_id=doc_id, fmt="m4b", engine_id="kokoro", voice_id="v1", speed=1.0,
                include_skippable=False,
            )
            job = await _wait_for_job(db, job_id, timeout=60.0)
            assert job["status"] == "done", job

            events: list[tuple[str, Any]] = []
            while not sub.queue.empty():
                events.append(sub.queue.get_nowait())
        finally:
            await bus.unsubscribe(f"doc:{doc_id}", sub)

        progress_events = [data for (name, data) in events if name == "export.progress"]
        assert progress_events, "no export.progress events published at all"

        decoding = [e for e in progress_events if e["stage"] == "decoding"]
        assert decoding, "no 'decoding' stage export.progress events published"
        assert all(e["unit"] == "chunks" for e in decoding)
        # Decoding events must report total matching the number of chunks (6 in this test)
        assert all(e["total"] == 6 for e in decoding), [e["total"] for e in decoding]
        # Final decoding event must show all chunks processed
        assert decoding[-1]["done"] == decoding[-1]["total"]

        encoding = [e for e in progress_events if e["stage"] == "encoding"]
        assert encoding, "no 'encoding' stage export.progress events published"
        assert all(e["unit"] == "s" for e in encoding)
        assert any(0 < e["fraction"] < 1 for e in encoding), [e["fraction"] for e in encoding]
        # The final encoding snapshot converges to a clean 100%, not
        # whatever fraction ffmpeg's last -progress tick happened to land
        # on (see _assemble's post-encode top-up).
        assert encoding[-1]["fraction"] == 1.0
    finally:
        await mgr.stop()
        await db.close()


async def test_export_skips_chunk_that_normalizes_to_empty_text(data_dir, tmp_path):
    """Regression test for a real bug: a chunk whose raw text is just a
    scene-break marker (e.g. a lone "*") normalizes to an empty string,
    which the engine's `/synthesize` permanently rejects with 400 (see
    `fake_engine.py`'s empty-text handling, mirroring `engines/common/
    server.py`'s "text must not be empty" check). `services/scheduler/`
    already tolerates this per-chunk during background generation
    (`_run_job`'s permanent-4xx handling); the export path used to have no
    equivalent, so the *entire* export died on this one unsynthesizable
    chunk, and every Retry died again on the same chunk. The fix: `_run_
    export` catches a permanent 4xx per chunk, skips it, and `_assemble`
    skips looking for its (nonexistent) cached audio -- the export must
    still finish, keeping every OTHER chunk's audio and the skipped
    chunk's own `gap_before_ms` silence."""
    doc_id = "doc-export-empty-chunk"
    chapters = [
        {"id": "ch-0", "index": 0, "title": "Chapter One", "level": 1, "start_page": 1, "block_ids": ["b0"]},
    ]
    blocks = [
        {"id": "b0", "chapter_id": "ch-0", "kind": "text", "page": 1, "skippable": False},
    ]
    chunks = [
        _chunk(0, "ch-0", "b0", "The story begins here.", gap_before_ms=0),
        {
            **_chunk(1, "ch-0", "b0", "*", gap_before_ms=400),
            "normalized_text": "",
        },
        _chunk(2, "ch-0", "b0", "It continues after the scene break.", gap_before_ms=400),
    ]
    doc_dir = get_docs_dir() / doc_id
    doc_dir.mkdir(parents=True, exist_ok=True)
    (doc_dir / "chunks.json").write_text(json.dumps(chunks))
    (doc_dir / "text.json").write_text(
        json.dumps({"title": "t", "page_count": 1, "chapters": chapters, "blocks": blocks})
    )

    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native")
    db, bus, mgr = await _make_ctx(tmp_path, [kokoro])
    try:
        await _insert_doc(db, doc_id)
        job_id = await export.create_export(
            db=db, bus=bus, engines=mgr, background_tasks=set(),
            doc_id=doc_id, fmt="m4b", engine_id="kokoro", voice_id="v1", speed=1.0,
            include_skippable=False,
        )
        job = await _wait_for_job(db, job_id)
        assert job["status"] == "done", job

        # The good chunks around it were still synthesized and never
        # touched by the bad chunk's failure.
        assert kokoro.synth_calls and all(text.strip() for text, _voice, _speed in kokoro.synth_calls)
        assert audio_store.status(chunks[0], doc_id, "kokoro", "v1", 1.0) == "ready"
        assert audio_store.status(chunks[2], doc_id, "kokoro", "v1", 1.0) == "ready"
        # The blank chunk is completed as a short silent clip (never sent
        # to the engine) rather than skipped.
        assert audio_store.status(chunks[1], doc_id, "kokoro", "v1", 1.0) == "ready"

        # Retrying the same export (as the UI's "Retry" button does) must
        # also finish rather than dying on the same permanently-bad chunk
        # again.
        retry_job_id = await export.create_export(
            db=db, bus=bus, engines=mgr, background_tasks=set(),
            doc_id=doc_id, fmt="m4b", engine_id="kokoro", voice_id="v1", speed=1.0,
            include_skippable=False,
        )
        retry_job = await _wait_for_job(db, retry_job_id)
        assert retry_job["status"] == "done", retry_job

        # Output still contains the two real chunks' audio plus every gap
        # (including the skipped chunk's own 400ms gap, now part of the previous chunk's tail), just not the skipped
        # chunk's (nonexistent) own audio.
        pauses = chunk_pause.tail_pauses_ms(chunks)
        expected_s = (
            max(0.05, len(chunks[0]["text"]) / kokoro.chars_per_second)
            + pauses[chunks[0]["id"]] / 1000.0
            + audio_store.SILENT_CHUNK_S
            + pauses[chunks[1]["id"]] / 1000.0
            + max(0.05, len(chunks[2]["text"]) / kokoro.chars_per_second)
            + pauses[chunks[2]["id"]] / 1000.0
        )
        actual_s = _ffprobe_duration(job["result_path"])
        assert abs(actual_s - expected_s) < 0.5, (actual_s, expected_s)
    finally:
        await mgr.stop()
        await db.close()


# -- shutdown vs user cancel; resume on startup -----------------------------


async def _start_slow_export(tmp_path):
    _write_doc_files(DOC_ID)
    eng = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native", slow_synthesize=True)
    db, bus, mgr = await _make_ctx(tmp_path, [eng])
    await _insert_doc(db, DOC_ID)
    bg: set = set()
    job_id = await export.create_export(
        db=db, bus=bus, engines=mgr, background_tasks=bg, doc_id=DOC_ID,
        fmt="mp3", engine_id="kokoro", voice_id="v1", speed=1.0, include_skippable=False,
    )
    await asyncio.sleep(0.3)
    return db, bus, mgr, bg, job_id, eng


async def _job(db, job_id) -> dict:
    cur = await db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,))
    return dict(await cur.fetchone())


async def test_shutdown_cancel_leaves_export_resumable(data_dir, tmp_path):
    db, bus, mgr, bg, job_id, _ = await _start_slow_export(tmp_path)
    for t in list(bg):  # what the lifespan does on shutdown
        t.cancel()
    await asyncio.gather(*bg, return_exceptions=True)
    row = await _job(db, job_id)
    assert row["status"] == "pending"
    assert row["finished_at"] is None
    assert "resumes on next start" in row["message"]
    await db.close()


async def test_user_cancel_ends_cancelled(data_dir, tmp_path):
    db, bus, mgr, bg, job_id, _ = await _start_slow_export(tmp_path)
    assert export.cancel_export(job_id)
    await asyncio.gather(*bg, return_exceptions=True)
    row = await _job(db, job_id)
    assert row["status"] == "cancelled"
    assert row["finished_at"] is not None
    assert job_id not in export._USER_CANCELLED
    await db.close()


@pytest.mark.parametrize("stale_status", ["pending", "running"])
async def test_startup_resumes_interrupted_export_with_same_id(data_dir, tmp_path, stale_status):
    db, bus, mgr, bg, job_id, _ = await _start_slow_export(tmp_path)
    for t in list(bg):
        t.cancel()
    await asyncio.gather(*bg, return_exceptions=True)
    # 'running' simulates a hard crash: the row was never rewritten.
    await db.execute("UPDATE jobs SET status = ? WHERE id = ?", (stale_status, job_id))
    await db.commit()
    # An unrelated finished job must be left alone.
    await db.execute(
        "INSERT INTO jobs (id, doc_id, kind, status, progress, params_json, created_at) "
        "VALUES ('job-old', ?, 'export', 'cancelled', 0, '{}', 'now')", (DOC_ID,),
    )
    await db.commit()

    bg2: set = set()
    n = await export.resume_interrupted_exports(db=db, bus=bus, engines=mgr, background_tasks=bg2)
    assert n == 1
    row = await _wait_for_job(db, job_id)
    assert row["status"] == "done"
    assert row["id"] == job_id
    assert json.loads(row["params_json"])["format"] == "mp3"
    assert (await _job(db, "job-old"))["status"] == "cancelled"
    await db.close()


# -- ffmpeg children vs shutdown ---------------------------------------------


_REAL_EXEC = asyncio.create_subprocess_exec


async def _fake_sleeper(*_a, **kw):
    """Stand-in for create_subprocess_exec: a long-running child; records kwargs."""
    _fake_sleeper.kwargs = kw
    proc = await _REAL_EXEC(
        "sleep", "60", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.PIPE,
    )
    _fake_sleeper.proc = proc
    return proc


@pytest.mark.parametrize("which", ["export_run", "export_progress", "audio_store"])
async def test_cancel_kills_and_reaps_ffmpeg_child(monkeypatch, which):
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_sleeper)
    if which == "export_run":
        coro = export._run_ffmpeg(["-i", "x"])
    elif which == "export_progress":
        coro = export._run_ffmpeg_encode(["-i", "x"])
    else:
        coro = audio_store._run_ffmpeg(["-i", "x"], b"")
    task = asyncio.create_task(coro)
    await asyncio.sleep(0.2)
    proc = _fake_sleeper.proc
    assert proc.returncode is None
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert proc.returncode is not None  # killed and reaped


@pytest.mark.parametrize("fn", ["export", "audio_store"])
async def test_ffmpeg_spawned_in_own_session(monkeypatch, fn):
    captured = {}
    real = asyncio.create_subprocess_exec

    async def spy(*a, **kw):
        captured.update(kw)
        return await real(*a, **kw)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    if fn == "export":
        await export._run_ffmpeg(["-version"])
    else:
        await audio_store._run_ffmpeg(["-version"], b"")
    assert captured.get("start_new_session") is True


async def test_failure_during_shutdown_leaves_export_pending(data_dir, tmp_path, monkeypatch):
    from app.services import shutdown

    _write_doc_files(DOC_ID)
    eng = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native")
    db, bus, mgr = await _make_ctx(tmp_path, [eng])
    await _insert_doc(db, DOC_ID)

    async def dying_ffmpeg(*_a, **_k):
        shutdown.mark_shutting_down()
        raise RuntimeError("ffmpeg failed (exit 255): ")

    monkeypatch.setattr(export, "_run_ffmpeg", dying_ffmpeg)
    monkeypatch.setattr(export, "_run_ffmpeg_encode", dying_ffmpeg)
    try:
        bg: set = set()
        job_id = await export.create_export(
            db=db, bus=bus, engines=mgr, background_tasks=bg, doc_id=DOC_ID,
            fmt="mp3", engine_id="kokoro", voice_id="v1", speed=1.0, include_skippable=False,
        )
        await asyncio.gather(*bg, return_exceptions=True)
        row = await _job(db, job_id)
        assert shutdown.is_shutting_down()
        assert row["status"] == "pending", row
        assert row["finished_at"] is None
    finally:
        shutdown.reset()
        await mgr.stop()
        await db.close()


async def test_post_export_is_idempotent_while_running(data_dir, tmp_path, client):
    """A second POST for the same doc+format+engine+voice while one is
    pending/running returns the existing job instead of starting another."""
    doc_id = "doc-export-idem"
    job_id = await _start_and_finish_export(client, doc_id)
    db = client.app.state.db
    await db.execute("UPDATE jobs SET status='running' WHERE id=?", (job_id,))
    await db.commit()

    r = await client.post(f"/api/docs/{doc_id}/exports", json={"format": "m4b"})
    assert r.status_code == 202
    assert r.json()["job_id"] == job_id
    # A different format is a different export -> new job.
    r2 = await client.post(f"/api/docs/{doc_id}/exports", json={"format": "mp3"})
    assert r2.json()["job_id"] != job_id
    cur = await db.execute("SELECT COUNT(*) FROM jobs WHERE doc_id=? AND kind='export'", (doc_id,))
    assert (await cur.fetchone())[0] == 2


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Łódź «Café» 山田 हिन्दी Пётр", "Łódź «Café» 山田 हिन्दी Пётр"),
        ('A: "B"/C\\D|E?F*G<H>', "A_ _B_C_D_E_F_G_H_"),
        ("line\r\nbreak\x00", "line_break_"),
        ("CON", "_CON"),
        ("com1.part", "_com1.part"),
        ("Console", "Console"),
        ("  ..  ", "audiobook"),
        ("trailing dots...", "trailing dots"),
        ("x" * 400, "x" * 150),
    ],
)
def test_safe_filename_keeps_unicode_and_is_windows_safe(title, expected):
    from app.routers.exports import _safe_filename

    assert _safe_filename(title) == expected
