"""A chunk whose audio is on disk but whose `chunk_audio` row still says
`synthesizing` (a job cancelled after writing its audio, or the app closed
mid-job) made a queued book show 100% forever without completing: progress
reads the files, completion reads the rows, and the scheduler never redoes
a chunk whose file exists. Covers the startup repair, the completion sweep
and the cancel path that caused it."""

from __future__ import annotations

import asyncio
import json
import shutil

import pytest

from app.services import audio_store
from app.services.scheduler import reconcile_stale_synthesizing
from tests.fake_engine import FakeEngine
from tests.test_scheduler import insert_doc, make_chunk, make_scheduler, write_doc_files
from app.db import open_db


def _sidecar(doc_id: str, chunk_id: str, duration_s: float) -> None:
    jpath = audio_store.json_path(doc_id, "kokoro", "v1", 1.0, chunk_id)
    jpath.parent.mkdir(parents=True, exist_ok=True)
    jpath.write_text(json.dumps({"chunk_id": chunk_id, "duration_s": duration_s, "timing_source": "native", "meta": {}}))


async def test_startup_repair_marks_landed_audio_ready_and_resets_the_rest(data_dir, tmp_path, monkeypatch):
    doc_id = "doc-1"
    chunks = [make_chunk(0), make_chunk(1)]
    write_doc_files(doc_id, chunks)
    db = await open_db(tmp_path / "test.sqlite")
    try:
        await insert_doc(db, doc_id, "kokoro", "v1")
        for c in chunks:
            await audio_store.set_status(db, doc_id, c["id"], "kokoro", "v1", 1.0, "synthesizing")
        # chunk 0's audio landed on disk; chunk 1 never got that far.
        _sidecar(doc_id, "chunk-00000", 1.6)
        monkeypatch.setattr(
            audio_store, "status", lambda chunk, *a, **k: "ready" if chunk["id"] == "chunk-00000" else "pending"
        )

        assert await reconcile_stale_synthesizing(db) == (1, 1)
        row0 = await audio_store.get_chunk_audio(db, doc_id, "chunk-00000", "kokoro", "v1", 1.0)
        row1 = await audio_store.get_chunk_audio(db, doc_id, "chunk-00001", "kokoro", "v1", 1.0)
        assert row0["status"] == "ready" and row0["duration_s"] == 1.6
        assert row1["status"] == "pending"
        assert await reconcile_stale_synthesizing(db) == (0, 0)  # idempotent
    finally:
        await db.close()


async def test_completion_sweep_finishes_only_fully_prepared_queued_books(data_dir, tmp_path):
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, _bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        for doc_id, statuses in (("done", ["ready", "degraded"]), ("busy", ["ready", "pending"])):
            write_doc_files(doc_id, [make_chunk(0), make_chunk(1)])
            await insert_doc(db, doc_id, "kokoro", "v1")
            for i, st in enumerate(statuses):
                await audio_store.set_status(db, doc_id, f"chunk-{i:05d}", "kokoro", "v1", 1.0, st)
        completed: list[str] = []

        async def on_complete(doc_id: str) -> None:
            completed.append(doc_id)

        sched.add_completion_listener(on_complete)
        assert await sched.complete_finished_queued_docs() == ["done"]
        assert completed == ["done"]
    finally:
        await mgr.stop()
        await db.close()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not available on this host")
async def test_cancel_after_audio_written_still_records_it(data_dir, tmp_path, monkeypatch):
    """A cancel that lands between writing the audio and recording its final
    status must still record it, not leave the row `synthesizing`."""
    write_doc_files("doc-1", [make_chunk(0, text="Hello there friend")])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    db, _bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")
        job = await sched._next_job("kokoro", set())
        assert job is not None

        real_set_status = audio_store.set_status
        cancelled = False

        async def cancel_on_final(db_, doc_id, chunk_id, engine_id, voice_id, speed, status, **kw):
            nonlocal cancelled
            if status in ("ready", "degraded") and not cancelled:
                cancelled = True
                raise asyncio.CancelledError()
            return await real_set_status(db_, doc_id, chunk_id, engine_id, voice_id, speed, status, **kw)

        monkeypatch.setattr(audio_store, "set_status", cancel_on_final)
        with pytest.raises(asyncio.CancelledError):
            await sched._run_job("kokoro", job, set())
        assert cancelled
        row = await audio_store.get_chunk_audio(db, "doc-1", "chunk-00000", "kokoro", "v1", 1.0)
        assert row["status"] in ("ready", "degraded")
    finally:
        await mgr.stop()
        await db.close()


async def test_startup_repair_heals_pending_rows_whose_audio_landed(data_dir, tmp_path, monkeypatch):
    """A scale-down cancel used to put a chunk back to `pending` after its
    audio was already written; startup repairs that row too, and leaves a
    `pending` row without audio alone."""
    doc_id = "doc-1"
    chunks = [make_chunk(0), make_chunk(1)]
    write_doc_files(doc_id, chunks)
    db = await open_db(tmp_path / "test.sqlite")
    try:
        await insert_doc(db, doc_id, "kokoro", "v1")
        for c in chunks:
            await audio_store.set_status(db, doc_id, c["id"], "kokoro", "v1", 1.0, "pending")
        _sidecar(doc_id, "chunk-00000", 1.6)
        monkeypatch.setattr(
            audio_store, "status", lambda chunk, *a, **k: "ready" if chunk["id"] == "chunk-00000" else "pending"
        )

        assert await reconcile_stale_synthesizing(db) == (1, 0)
        row0 = await audio_store.get_chunk_audio(db, doc_id, "chunk-00000", "kokoro", "v1", 1.0)
        row1 = await audio_store.get_chunk_audio(db, doc_id, "chunk-00001", "kokoro", "v1", 1.0)
        assert row0["status"] == "ready"
        assert row1["status"] == "pending"
        assert await reconcile_stale_synthesizing(db) == (0, 0)
    finally:
        await db.close()


async def test_scale_down_cancel_after_audio_written_records_it(data_dir, tmp_path, monkeypatch):
    """The scale-down requeue (`_requeue_cancelled`) must not reset a chunk
    whose audio already reached disk: the scheduler would never redo it and
    its book would never complete."""
    doc_id = "doc-1"
    chunks = [make_chunk(0), make_chunk(1)]
    write_doc_files(doc_id, chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, _bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, doc_id, "kokoro", "v1")
        for c in chunks:
            await audio_store.set_status(db, doc_id, c["id"], "kokoro", "v1", 1.0, "synthesizing")
        _sidecar(doc_id, "chunk-00000", 1.6)
        monkeypatch.setattr(
            audio_store, "status", lambda chunk, *a, **k: "ready" if chunk["id"] == "chunk-00000" else "pending"
        )

        for c in chunks:
            await sched._runner._requeue_cancelled(doc_id, c, "kokoro", "v1", 1.0)
        row0 = await audio_store.get_chunk_audio(db, doc_id, "chunk-00000", "kokoro", "v1", 1.0)
        row1 = await audio_store.get_chunk_audio(db, doc_id, "chunk-00001", "kokoro", "v1", 1.0)
        assert row0["status"] == "ready" and row0["duration_s"] == 1.6
        assert row1["status"] == "pending" and row1["attempts"] == 0
    finally:
        await mgr.stop()
        await db.close()


async def test_concurrent_set_status_on_a_new_chunk_does_not_collide(data_dir, tmp_path):
    """Two tasks reaching the same chunk at once (an m4b and an mp3 export
    of one book) both used to see no row and INSERT; the second failed its
    whole job with a UNIQUE error. Found on Windows, but not specific to it."""
    db = await open_db(tmp_path / "test.sqlite")
    try:
        doc_id = "doc-race"
        await insert_doc(db, doc_id, "kokoro", "v1")
        await asyncio.gather(*(audio_store.set_status(db, doc_id, "chunk-00000", "kokoro", "v1", 1.0, "synthesizing") for _ in range(5)))
        await audio_store.set_status(db, doc_id, "chunk-00000", "kokoro", "v1", 1.0, "ready", duration_s=2.5, path="p.opus")
        # Fields a later call doesn't name are kept.
        await audio_store.set_status(db, doc_id, "chunk-00000", "kokoro", "v1", 1.0, "ready")
        row = await audio_store.get_chunk_audio(db, doc_id, "chunk-00000", "kokoro", "v1", 1.0)
        assert (row["status"], row["duration_s"], row["path"], row["attempts"]) == ("ready", 2.5, "p.opus", 0)
    finally:
        await db.close()


async def test_scale_down_cancel_does_not_undo_another_jobs_ready(data_dir, tmp_path):
    """Two jobs on one chunk: the cancelled one checks the disk before the
    other lands, and its requeue then reaches the DB after the other's
    `ready`. The requeue only undoes its own `synthesizing`, so `ready`
    stays (it used to become `pending`, with the audio on disk)."""
    doc_id = "doc-1"
    chunks = [make_chunk(0)]
    write_doc_files(doc_id, chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, _bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, doc_id, "kokoro", "v1")
        await audio_store.set_status(
            db, doc_id, "chunk-00000", "kokoro", "v1", 1.0, "ready", duration_s=1.6, path="p.opus"
        )
        await sched._runner._requeue_cancelled(doc_id, chunks[0], "kokoro", "v1", 1.0)
        row = await audio_store.get_chunk_audio(db, doc_id, "chunk-00000", "kokoro", "v1", 1.0)
        assert row["status"] == "ready" and row["duration_s"] == 1.6
    finally:
        await mgr.stop()
        await db.close()


async def test_drained_claim_with_landed_pending_row_is_repaired_and_completes(data_dir, tmp_path, monkeypatch):
    """A queued book whose last chunk's row says `pending` with its audio on
    disk has nothing to dispatch and never completes, so it blocked the
    whole queue (every engine claimed it, found nothing, released it). An
    instance that drains its claim repairs the row and completes the book."""
    doc_id = "doc-1"
    chunks = [make_chunk(0), make_chunk(1), make_chunk(2)]
    write_doc_files(doc_id, chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, _bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, doc_id, "kokoro", "v1")
        await audio_store.set_status(db, doc_id, "chunk-00000", "kokoro", "v1", 1.0, "ready")
        await audio_store.set_status(db, doc_id, "chunk-00001", "kokoro", "v1", 1.0, "pending")
        # chunk 2 has no row at all, chunk 1 a stale `pending`; both have audio.
        _sidecar(doc_id, "chunk-00001", 1.6)
        _sidecar(doc_id, "chunk-00002", 2.0)
        monkeypatch.setattr(audio_store, "status", lambda chunk, *a, **k: "ready")
        completed: list[str] = []

        async def on_complete(d: str) -> None:
            completed.append(d)

        sched.add_completion_listener(on_complete)
        assert await sched.heal_drained_claim(doc_id) is True
        assert completed == [doc_id]
        for cid, dur in (("chunk-00001", 1.6), ("chunk-00002", 2.0)):
            row = await audio_store.get_chunk_audio(db, doc_id, cid, "kokoro", "v1", 1.0)
            assert row["status"] == "ready" and row["duration_s"] == dur
        # Throttled per book: an immediate second drain doesn't re-scan.
        assert await sched.heal_drained_claim(doc_id) is False
    finally:
        await mgr.stop()
        await db.close()


async def test_drained_claim_leaves_real_work_and_synthesizing_rows_alone(data_dir, tmp_path, monkeypatch):
    doc_id = "doc-1"
    chunks = [make_chunk(0), make_chunk(1)]
    write_doc_files(doc_id, chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, _bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, doc_id, "kokoro", "v1")
        # chunk 0 is mid-job (its audio may be landing right now); chunk 1
        # has no audio: real work, not a stale row.
        await audio_store.set_status(db, doc_id, "chunk-00000", "kokoro", "v1", 1.0, "synthesizing")
        await audio_store.set_status(db, doc_id, "chunk-00001", "kokoro", "v1", 1.0, "pending")
        _sidecar(doc_id, "chunk-00000", 1.6)
        monkeypatch.setattr(
            audio_store, "status", lambda chunk, *a, **k: "ready" if chunk["id"] == "chunk-00000" else "pending"
        )
        assert await sched.heal_drained_claim(doc_id) is False
        row0 = await audio_store.get_chunk_audio(db, doc_id, "chunk-00000", "kokoro", "v1", 1.0)
        row1 = await audio_store.get_chunk_audio(db, doc_id, "chunk-00001", "kokoro", "v1", 1.0)
        assert (row0["status"], row1["status"]) == ("synthesizing", "pending")
    finally:
        await mgr.stop()
        await db.close()


async def test_the_only_engine_repairs_a_queued_book_too(data_dir, tmp_path, monkeypatch):
    """One engine never claims a book, so the repair of a drained claim
    never came: the book stayed queued at 100%, and a phone downloading it
    waited for its last parts for good."""
    doc_id = "doc-1"
    write_doc_files(doc_id, [make_chunk(0)])
    db, _bus, mgr, sched = await make_scheduler(tmp_path, [FakeEngine("kokoro", "http://kokoro.test", coresident=True)])
    done = asyncio.Event()

    async def on_complete(_d: str) -> None:
        done.set()

    sched.add_completion_listener(on_complete)
    try:
        await insert_doc(db, doc_id, "kokoro", "v1")
        await audio_store.set_status(db, doc_id, "chunk-00000", "kokoro", "v1", 1.0, "pending")
        _sidecar(doc_id, "chunk-00000", 1.6)
        monkeypatch.setattr(audio_store, "status", lambda chunk, *a, **k: "ready")
        await sched.start()
        await asyncio.wait_for(done.wait(), 10)
        row = await audio_store.get_chunk_audio(db, doc_id, "chunk-00000", "kokoro", "v1", 1.0)
        assert row["status"] == "ready"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_a_part_landing_during_the_missing_audio_check_stays_ready(data_dir, tmp_path, monkeypatch):
    """The files were listed before the rows were read: a part that landed
    in between was put back to `pending` with its audio on disk."""
    chunk = make_chunk(0)
    db = await open_db(tmp_path / "test.sqlite")
    landed = False
    real = db.execute_fetchall

    async def land() -> None:
        nonlocal landed
        if not landed:
            landed = True
            await audio_store.set_status(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0, "ready")

    async def files(*_a, **_k):
        seen = "ready" if landed else "pending"
        await land()
        return {chunk["id"]: seen}

    async def fetchall(*a, **k):
        rows = await real(*a, **k)
        await land()
        return rows

    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        monkeypatch.setattr(audio_store, "file_status_map", files)
        monkeypatch.setattr(db, "execute_fetchall", fetchall)
        assert await audio_store.reset_missing_audio(db, [chunk], "doc-1", "kokoro", "v1") == []
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "ready"
    finally:
        await db.close()
