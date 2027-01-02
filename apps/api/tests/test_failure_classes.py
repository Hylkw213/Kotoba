"""Failures that aren't the part's fault must not fail it for good
(docs/chaos-findings-2026-12-14.md, F-1, F-2 and F-4): an engine that dies
while answering or answers garbage, an engine that sends no audio, and a
disk that is full or read-only. Plus F-3: a dead extraction worker must
not break later imports."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import errno
import json
import os
import shutil
import signal
import time
from pathlib import Path

import httpx
import pytest

from app.config import EngineConfig
from app.db import open_db
from app.services import audio_store, extraction, extraction_pool, part_synthesis
from app.services import engines as engines_mod
from app.services.engines import EngineManager
from app.services.events import EventBus
from app.services.scheduler import MAX_ATTEMPTS, TRANSIENT_ERROR_PREFIX, Scheduler
from tests.fake_engine import FakeEngine
from tests.test_scheduler import insert_doc, make_chunk, write_doc_files

SAMPLE_EPUB = Path(__file__).resolve().parents[3] / "samples" / "outline.epub"


def _faulty_transport(engine: FakeEngine, fault) -> httpx.MockTransport:
    """`engine`'s contract, with every `/synthesize` answer passed through
    `fault(request, normal_answer_dict)`, which returns a response or raises."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/synthesize":
            body = json.loads(request.content)
            return fault(request, engine.do_synthesize(body["text"], body["voice"], body.get("speed", 1.0)))
        return engine.handle(request)

    return httpx.MockTransport(handler)


async def _run_attempts(tmp_path, fault, *, attempts: int = MAX_ATTEMPTS):
    """Runs the one chunk of a one-chunk book `attempts` times against an
    engine whose answers go through `fault`, and returns its row."""
    engine = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    db = await open_db(tmp_path / "test.sqlite")
    bus = EventBus()
    cfg = EngineConfig(id="kokoro", display_name="kokoro", url=engine.base_url, coresident=True)
    mgr = EngineManager(bus, [cfg], transport=_faulty_transport(engine, fault))
    sched = Scheduler(db, bus, mgr)
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        for _ in range(attempts):
            job = await sched._next_job("kokoro", set())
            assert job is not None
            await sched._run_job("kokoro", job, set())
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        return dict(row), chunk, sched
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


def _healable(row: dict) -> bool:
    """Pending, or failed with the tag that `reset_failed_for_engine` and
    the re-arm rounds heal."""
    return row["status"] == "pending" or (
        row["status"] == "failed" and (row["error"] or "").startswith(TRANSIENT_ERROR_PREFIX)
    )


@pytest.fixture(autouse=True)
def _no_synth_backoff(monkeypatch):
    monkeypatch.setattr(engines_mod, "SYNTH_BACKOFF_S", 0.0)


@pytest.mark.parametrize(
    "exc_type",
    [httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError, httpx.ConnectError],
)
async def test_engine_dying_mid_answer_keeps_the_part_pending(data_dir, tmp_path, exc_type):
    """F-1: the engine process dies while answering (a GPU fault, the OOM
    killer): that is the engine's fault, so the part stays pending."""

    def drop(request, _answer):
        raise exc_type("Server disconnected without sending a response.", request=request)

    row, _, _ = await _run_attempts(tmp_path, drop)
    assert row["status"] == "pending", row
    assert row["error"].startswith(TRANSIENT_ERROR_PREFIX), row


async def test_a_dropped_answer_is_retried_by_the_engine_manager(data_dir, tmp_path):
    """One dropped connection, then a good answer: `EngineManager` retries
    it itself, so the part lands on the first run."""
    calls = []

    def drop_once(request, answer):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.RemoteProtocolError("Server disconnected", request=request)
        return httpx.Response(200, json=answer)

    row, _, _ = await _run_attempts(tmp_path, drop_once, attempts=1)
    assert row["status"] == "ready", row
    assert len(calls) == 2


@pytest.mark.parametrize(
    "garbage",
    [
        pytest.param(lambda a: httpx.Response(200, content=b"<html>502 Bad Gateway</html>"), id="not-json"),
        pytest.param(lambda a: httpx.Response(200, json={**a, "duration_s": "long"}), id="schema"),
        pytest.param(
            lambda a: httpx.Response(200, json={**a, "audio_wav_b64": base64.b64encode(b"RIFF\0\0junk" * 8).decode()}),
            id="undecodable-audio",
            marks=pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg"),
        ),
        pytest.param(lambda a: httpx.Response(200, json={**a, "audio_wav_b64": "%%% not base64"}), id="not-base64"),
    ],
)
async def test_garbage_from_the_engine_fails_the_part_only_transiently(data_dir, tmp_path, garbage):
    """F-1: an answer that doesn't parse, or audio that can't be decoded,
    is the engine's fault: tagged so the part is retried later."""
    row, chunk, _ = await _run_attempts(tmp_path, lambda _req, answer: garbage(answer))
    assert _healable(row), row
    assert not audio_store.opus_path("doc-1", "kokoro", "v1", 1.0, chunk["id"]).exists()


@pytest.mark.parametrize("program", ["ffmpeg", "espeak-ng"])
async def test_parts_wait_for_a_missing_program(data_dir, tmp_path, monkeypatch, program):
    """ffmpeg, or espeak-ng for most languages, wasn't installed: the parts
    stayed failed for good, also once it was there and after a restart."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))

    def answer(request, normal):
        if program == "espeak-ng":
            return httpx.Response(500, json={"detail": "espeak-ng not found on PATH"}, request=request)
        return httpx.Response(200, json=normal)

    engine = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    db = await open_db(tmp_path / "test.sqlite")
    bus = EventBus()
    cfg = EngineConfig(id="kokoro", display_name="kokoro", url=engine.base_url, coresident=True)
    mgr = EngineManager(bus, [cfg], transport=_faulty_transport(engine, answer))
    sched = Scheduler(db, bus, mgr)
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])

    async def part() -> dict:
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row is not None
        return dict(row)

    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        for _ in range(MAX_ATTEMPTS):
            job = await sched._next_job("kokoro", set())
            if job is None:
                break
            await sched._run_job("kokoro", job, set())
        row = await part()
        assert row["status"] == "failed"
        if program == "ffmpeg":
            assert row["error"] == "ffmpeg isn't installed"  # the player shows it
        else:  # as it is after the re-arm rounds
            await audio_store.set_status(
                db, "doc-1", chunk["id"], "kokoro", "v1", 1.0, "failed",
                error=row["error"].removeprefix(TRANSIENT_ERROR_PREFIX),
            )
        await sched.stop()
        sched = Scheduler(db, bus, mgr)  # Kotoba was opened again
        await mgr.list_instances("kokoro")
        assert await sched._maybe_rearm_transient_failures("kokoro") is False

        installed = bin_dir / program
        installed.write_text("#!/bin/sh\n")
        installed.chmod(0o755)
        assert await sched._maybe_rearm_transient_failures("kokoro") is True
        assert ((await part())["status"], (await part())["attempts"]) == ("pending", 0)
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_empty_engine_audio_is_not_saved_as_a_part(data_dir, tmp_path):
    """F-2: zero samples for speakable text would silently drop it from
    the book; it counts as a (transient) failure instead."""

    def empty(_request, answer):
        return httpx.Response(200, json={**answer, "duration_s": 0.0, "words": []})

    row, chunk, _ = await _run_attempts(tmp_path, empty, attempts=1)
    assert row["status"] not in ("ready", "degraded"), row
    assert _healable(row), row
    assert not audio_store.opus_path("doc-1", "kokoro", "v1", 1.0, chunk["id"]).exists()


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EROFS])
async def test_a_full_disk_keeps_parts_pending_and_waits(data_dir, tmp_path, monkeypatch, code):
    """F-4: a write that fails with no space left (or a read-only folder)
    isn't the part's fault: it stays pending with its attempts untouched,
    the error says why, and the queue waits a while. Not the engine's
    fault, so its backoff is left alone (#243)."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("needs ffmpeg")
    real_write_bytes = Path.write_bytes

    def failing_write_bytes(self, data):
        if self.name.endswith(".opus.tmp"):
            raise OSError(code, os.strerror(code), str(self))
        return real_write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", failing_write_bytes)
    row, chunk, sched = await _run_attempts(tmp_path, lambda _req, answer: httpx.Response(200, json=answer))
    assert row["status"] == "pending", row
    assert row["attempts"] == 0, row
    expected = "Not enough disk space" if code == errno.ENOSPC else "isn't writable"
    assert expected in row["error"], row
    assert sched._dispatcher.hold_remaining("kokoro") > 0
    assert "kokoro" not in sched._engine_backoff_until
    d = audio_store.chunk_audio_dir("doc-1", "kokoro", "v1", 1.0)
    assert not d.exists() or not list(d.glob("*.tmp"))


async def _upload_and_wait(client, timeout: float = 120.0) -> dict:
    r = await client.post(
        "/api/docs", files={"file": ("outline.epub", SAMPLE_EPUB.read_bytes(), "application/epub+zip")}
    )
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        doc = (await client.get(f"/api/docs/{doc_id}")).json()
        if doc["status"] in ("ready", "failed"):
            return doc
        await asyncio.sleep(0.1)
    raise TimeoutError(doc_id)


async def test_imports_keep_working_after_an_extraction_worker_dies(client):
    """F-3: one dead worker process (the OOM killer, a pdfium crash) used
    to break the whole pool, and every later import failed until Kotoba
    restarted."""
    first = await _upload_and_wait(client)
    assert first["status"] == "ready", first

    pids = list(extraction_pool.get_pool()._processes)  # noqa: SLF001 - the point is to kill one
    assert pids, "no live extraction workers"
    os.kill(pids[0], signal.SIGKILL)
    await asyncio.sleep(0.5)

    second = await _upload_and_wait(client)
    third = await _upload_and_wait(client)
    assert (second["status"], third["status"]) == ("ready", "ready"), (second, third)


async def test_a_file_that_kills_its_worker_twice_fails_with_a_clear_message(client, monkeypatch):
    """F-3: when the retry in a fresh pool dies too, the file itself is the
    likely cause: that book fails with a message naming it, and the next
    import still works."""
    real = extraction._run_pipeline_in_worker
    monkeypatch.setattr(extraction, "_run_pipeline_in_worker", _die)
    doc = await _upload_and_wait(client)
    assert doc["status"] == "failed", doc
    assert "crashed on this file (source.epub)" in doc["error"], doc

    monkeypatch.setattr(extraction, "_run_pipeline_in_worker", real)
    assert (await _upload_and_wait(client))["status"] == "ready"


def _die(*_args):  # module level: it is pickled into the worker
    os._exit(1)


# -- F-11: an export that stops mid-part takes back its `synthesizing` mark --


class _StuckEngine:
    """Synthesis that never answers (to be cancelled) or can't reach the engine."""

    def __init__(self, fail: bool) -> None:
        self.fail = fail
        self.started = asyncio.Event()

    async def synthesize(self, *args, **kwargs):
        self.started.set()
        if self.fail:
            raise engines_mod.EngineUnreachableError("could not reach engine 'kokoro'")
        await asyncio.Event().wait()


@pytest.mark.parametrize("how", ["cancelled", "engine down"])
@pytest.mark.parametrize("earlier", [None, "failed"])
async def test_an_export_that_stops_mid_part_does_not_leave_it_synthesizing(data_dir, tmp_path, how, earlier):

    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    db = await open_db(tmp_path / "test.sqlite")
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        if earlier:
            await audio_store.set_status(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0, earlier, error="boom")
        engine = _StuckEngine(fail=how == "engine down")
        task = asyncio.create_task(part_synthesis.make_part(
            db=db, engines=engine, doc_id="doc-1", chunk=chunk,
            engine_id="kokoro", voice_id="v1",
        ))
        if how == "cancelled":
            # Not after a fixed time: a cancel landing in the cleanup returns
            # while that still runs, and the row is read too early.
            await asyncio.wait_for(engine.started.wait(), 10)
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == (earlier or "pending")
        assert row["error"] == ("boom" if earlier else None)
    finally:
        await db.close()
