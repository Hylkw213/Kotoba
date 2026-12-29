"""Books that stayed in the queue with all their audio made (a phone or the
Queue page then says 100% without ever being done), or left it without:
found by reading and hammering the download path from several places at once."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import shutil

import pytest

from app.config import get_docs_dir
from app.services import audio_store, chunk_store, export, generation
from tests.dbwrite import write
from tests.fake_engine import FakeEngine
from tests.test_export_cancel import _poll_job_row, _wire_fake_engine
from tests.test_generation import _mark_ready, _seed_doc
from tests.test_scheduler import insert_doc, make_chunk, make_scheduler, write_doc_files

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not available on this host")


async def _queued(client) -> list[str]:
    return [i["doc_id"] for i in (await client.get("/api/generation")).json()["items"]]


@needs_ffmpeg
async def test_an_export_that_makes_the_last_parts_finishes_the_queued_book(client):
    """The export makes parts itself, past the queue: nobody looked whether
    the book was complete then."""
    doc_id = "doc-queued-export"
    await _wire_fake_engine(client, doc_id)
    await client.put("/api/generation/paused", json={"paused": True})
    r = await client.post("/api/generation/queue", json={"doc_id": doc_id})
    assert [i["doc_id"] for i in r.json()["items"]] == [doc_id]
    r = await client.post(f"/api/docs/{doc_id}/exports", json={"format": "mp3", "include_skippable": True})
    await _poll_job_row(client.app.state.db, r.json()["job_id"], lambda row: row["status"] == "done")
    assert await _queued(client) == []


async def test_a_queued_book_whose_parts_are_all_there_completes_by_itself(data_dir, tmp_path):
    """Nothing to repair, but its completion was missed (it failed, or the
    last part was made outside the queue)."""
    write_doc_files("doc-1", [make_chunk(0)])
    db, _bus, mgr, sched = await make_scheduler(tmp_path, [FakeEngine("kokoro", "http://kokoro.test", coresident=True)])
    completed: list[str] = []

    async def on_complete(doc_id: str) -> None:
        completed.append(doc_id)

    sched.add_completion_listener(on_complete)
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        await audio_store.set_status(db, "doc-1", "chunk-00000", "kokoro", "v1", 1.0, "ready")
        assert await sched.heal_drained_claim("doc-1") is True
        assert completed == ["doc-1"]
    finally:
        await mgr.stop()
        await db.close()


async def test_a_book_still_being_read_is_not_prepared(client):
    """It has no chunks yet, so none missing: it left the queue at once."""
    db = client.app.state.db
    await _seed_doc(db, "doc-a")
    (get_docs_dir() / "doc-a" / "chunks.json").unlink()
    await write(db, "UPDATE documents SET status = 'extracting' WHERE id = 'doc-a'")
    await client.post("/api/generation/queue", json={"doc_id": "doc-a"})
    assert await _queued(client) == ["doc-a"]


async def test_background_synthesis_on_a_book_that_is_made_already(client):
    db = client.app.state.db
    await _seed_doc(db, "doc-a", n_chunks=1)
    await _mark_ready(db, "doc-a", "chunk-00000")
    await client.patch("/api/docs/doc-a/settings", json={"background_synthesis": True})
    assert await _queued(client) == []


@needs_ffmpeg
async def test_a_book_queued_while_its_last_part_is_made_completes(data_dir, tmp_path):
    """The job still has the book as it was when the part was handed out:
    not in the queue."""
    write_doc_files("doc-1", [make_chunk(0, text="Hello there friend")])
    db, _bus, mgr, sched = await make_scheduler(
        tmp_path, [FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)]
    )
    completed: list[str] = []

    async def on_complete(doc_id: str) -> None:
        completed.append(doc_id)

    sched.add_completion_listener(on_complete)
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", background_synthesis=False)
        sched._mark_playing("doc-1")  # not `resume`: that starts a loop that takes the part itself
        sched.touch("doc-1")
        job = await sched._next_job("kokoro", set())
        assert job is not None and not job["doc"]["background_synthesis"]
        await write(db, "UPDATE documents SET background_synthesis = 1, queue_position = 0 WHERE id = 'doc-1'")
        await sched._run_job("kokoro", job, set())
        assert completed == ["doc-1"]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_a_voice_chosen_while_the_book_completes_is_still_made(client):
    """The check said "all there" for the old voice; the new one came before
    the book was taken out of the queue. It left the queue as prepared, and
    the old voice's audio was deleted."""
    db = client.app.state.db
    await _seed_doc(db, "doc-a", n_chunks=1)
    await generation.enqueue(client.app, "doc-a")
    await _mark_ready(db, "doc-a", "chunk-00000")
    await write(db, "UPDATE documents SET voice_id = 'af_bella' WHERE id = 'doc-a'")
    await generation.handle_doc_complete(client.app, "doc-a")
    assert await _queued(client) == ["doc-a"]
    assert (await client.get("/api/docs/doc-a")).json()["prepared_at"] is None
    assert audio_store.opus_path("doc-a", "kokoro", "af_heart", 1.0, "chunk-00000").exists()


async def test_a_book_back_in_a_voice_that_was_deleted_is_made_again(client, monkeypatch):
    """Downloaded in one voice, then in another (the first one's audio goes),
    then in the first again: the scheduler still remembered those parts as
    ready and never made them, until Kotoba was started again."""
    db, sched = client.app.state.db, client.app.state.scheduler
    sched.set_downloads_paused(True)  # looked at by hand below
    await _seed_doc(db, "doc-a", n_chunks=1)
    await generation.enqueue(client.app, "doc-a")
    await _mark_ready(db, "doc-a", "chunk-00000")
    sched._ready_cache.add(("doc-a", "chunk-00000", "kokoro", "af_heart", 1.0))
    await sched.complete_if_finished("doc-a")

    await write(db, "UPDATE documents SET voice_id = 'af_bella' WHERE id = 'doc-a'")
    await generation.revoice(client.app, "doc-a")
    await _mark_ready(db, "doc-a", "chunk-00000", voice_id="af_bella")
    assert await sched.complete_if_finished("doc-a")
    assert not audio_store.opus_path("doc-a", "kokoro", "af_heart", 1.0, "chunk-00000").exists()

    await write(db, "UPDATE documents SET voice_id = 'af_heart' WHERE id = 'doc-a'")
    await generation.revoice(client.app, "doc-a")
    sched._queue.downloads_paused = False
    job = await sched._queue.next_job("kokoro", set())
    assert job is not None and job["voice_id"] == "af_heart"


async def test_a_queued_book_whose_audio_was_deleted_by_hand_is_looked_at_again(data_dir, tmp_path):
    write_doc_files("doc-1", [make_chunk(0)])
    db, _bus, mgr, sched = await make_scheduler(tmp_path, [FakeEngine("kokoro", "http://kokoro.test", coresident=True)])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched._ready_cache.add(("doc-1", "chunk-00000", "kokoro", "v1", 1.0))
        assert await sched._next_job("kokoro", set()) is None
        assert not await sched.heal_drained_claim("doc-1")
        assert await sched._next_job("kokoro", set()) is not None
    finally:
        await mgr.stop()
        await db.close()


async def test_a_book_whose_last_part_landed_in_the_trash_completes_when_restored(client):
    db = client.app.state.db
    client.app.state.scheduler.set_downloads_paused(True)
    await _seed_doc(db, "doc-a", n_chunks=1)
    await generation.enqueue(client.app, "doc-a")
    await client.delete("/api/docs/doc-a")
    await _mark_ready(db, "doc-a", "chunk-00000")
    await client.post("/api/docs/doc-a/restore")
    assert await _queued(client) == []


@needs_ffmpeg
async def test_several_cancels_of_one_export_leave_it_cancelled(client, monkeypatch):
    """A later one cut off the first one's bookkeeping: the export stayed
    `running` with nothing behind it, and could not be cancelled any more."""
    doc_id = "doc-cancel-twice"
    await _wire_fake_engine(client, doc_id, slow_synthesize=True)
    db = client.app.state.db
    job_id = (await client.post(f"/api/docs/{doc_id}/exports", json={"format": "mp3"})).json()["job_id"]
    await _poll_job_row(db, job_id, lambda row: "synthesizing" in (row["message"] or ""))
    task = export._RUNNING_EXPORTS[job_id]
    async with db.transaction():  # something else is writing
        for _ in range(3):
            assert export.cancel_export(job_id)
            await asyncio.sleep(0.05)
    await asyncio.gather(task, return_exceptions=True)
    row = await (await db.execute("SELECT status FROM jobs WHERE id = ?", (job_id,))).fetchone()
    assert row["status"] == "cancelled"


@needs_ffmpeg
async def test_the_same_export_asked_for_twice_at_once_is_one_job(client):
    doc_id = "doc-export-twice"
    await _wire_fake_engine(client, doc_id, slow_synthesize=True)
    answers = await asyncio.gather(
        *(client.post(f"/api/docs/{doc_id}/exports", json={"format": "mp3"}) for _ in range(4))
    )
    assert len({r.json()["job_id"] for r in answers}) == 1


@needs_ffmpeg
async def test_the_text_changing_during_an_export_doesnt_cost_the_book_its_audio(client):
    """The export went on with the text it started with: it wrote audio of
    the old text over the part's new audio (which was then thrown away as
    stale, with its row still saying ready), and the file read the old text."""
    doc_id = "doc-export-text"
    engine = await _wire_fake_engine(client, doc_id, slow_synthesize=True)
    db = client.app.state.db
    job_id = (await client.post(f"/api/docs/{doc_id}/exports", json={"format": "mp3"})).json()["job_id"]
    await _poll_job_row(db, job_id, lambda row: "synthesizing 1/" in (row["message"] or ""))
    path = get_docs_dir() / doc_id / "chunks.json"
    chunks = json.loads(path.read_text())
    for c in chunks[1:]:
        c["normalized_text"], c["text_hash"] = "Changed " + c["normalized_text"], "new-" + c["text_hash"]
    chunk_store.write_dir_sync(path.parent, chunks)
    await write(db, "DELETE FROM chunk_audio WHERE doc_id = ? AND chunk_id != ?", (doc_id, chunks[0]["id"]))
    client.app.state.scheduler.invalidate_doc(doc_id)  # as `doc_language.set_override` does

    row = await _poll_job_row(db, job_id, lambda row: row["status"] in ("done", "failed"))
    assert row["status"] == "done", row["message"]
    assert engine.synth_calls[-1][0].startswith("Changed ")
    for c in chunks:
        r = await audio_store.get_chunk_audio(db, doc_id, c["id"], "kokoro", "v1", 1.0)
        if r is not None and r["status"] == "ready":
            assert audio_store.status(c, doc_id, "kokoro", "v1", 1.0) == "ready", c["id"]


@needs_ffmpeg
async def test_a_book_read_again_during_an_export_stops_it_and_keeps_its_audio(client):
    """The rest of the export would have been of other text than its start."""
    doc_id = "doc-export-reread"
    await _wire_fake_engine(client, doc_id, slow_synthesize=True)
    db = client.app.state.db
    job_id = (await client.post(f"/api/docs/{doc_id}/exports", json={"format": "mp3"})).json()["job_id"]
    await _poll_job_row(db, job_id, lambda row: "synthesizing 1/" in (row["message"] or ""))
    path = get_docs_dir() / doc_id / "chunks.json"
    chunks = json.loads(path.read_text())
    for c in chunks:
        c["text"] = c["normalized_text"] = "Other " + c["text"]
        c["text_hash"] = "new-" + c["text_hash"]
    chunk_store.write_dir_sync(path.parent, chunks)

    row = await _poll_job_row(db, job_id, lambda row: row["status"] in ("done", "failed"))
    assert row["status"] == "failed" and "export it again" in row["message"]
    assert not (path.parent / "audio/kokoro/v1/1.0" / f"{chunks[-1]['id']}.opus").exists()


@needs_ffmpeg
async def test_text_changing_while_the_queue_encodes_a_part_is_noticed(data_dir, tmp_path, monkeypatch):
    """The scheduler looked before it encoded, not when it saved."""
    old = make_chunk(0)
    write_doc_files("doc-1", [old])
    db, _bus, mgr, sched = await make_scheduler(tmp_path, [FakeEngine("kokoro", "http://kokoro.test", coresident=True)])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        encode = audio_store.encode_wav_to_opus

        async def encode_and_change(wav):
            monkeypatch.setattr(audio_store, "encode_wav_to_opus", encode)
            new = {**old, "normalized_text": "Changed", "text_hash": "sha256:new"}
            chunk_store.write_dir_sync(get_docs_dir() / "doc-1", [new])
            return await encode(wav)

        monkeypatch.setattr(audio_store, "encode_wav_to_opus", encode_and_change)
        job = await sched._next_job("kokoro", set())
        assert job is not None
        await sched._run_job("kokoro", job, set())
        assert not audio_store.opus_path("doc-1", "kokoro", "v1", 1.0, old["id"]).exists()
        row = await audio_store.get_chunk_audio(db, "doc-1", old["id"], "kokoro", "v1", 1.0)
        assert row is not None and row["status"] == "pending"
        job = await sched._next_job("kokoro", set())
        assert job is not None and job["chunk"]["normalized_text"] == "Changed"
    finally:
        await mgr.stop()
        await db.close()


@needs_ffmpeg
async def test_an_export_that_fails_on_a_full_disk_says_so_once_there_is_room(client, monkeypatch):
    """The disk was too full to write down that it failed, too: it said
    `running` until Kotoba started again, and asking again gave that one."""
    doc_id = "doc-export-full"
    await _wire_fake_engine(client, doc_id)
    db = client.app.state.db
    update, tries = export._update_job, []

    async def broken(*_a, **_k):
        raise audio_store.AudioWriteError(OSError(28, "No space left on device"))

    async def full(db, job_id, **fields):
        if fields.get("status") == "failed":
            tries.append(1)
            if len(tries) < 3:
                raise sqlite3.OperationalError("database or disk is full")
        await update(db, job_id, **fields)

    monkeypatch.setattr(export, "_assemble", broken)
    monkeypatch.setattr(export, "_update_job", full)
    monkeypatch.setattr(export, "END_RETRY_S", 0.05, raising=False)
    job_id = (await client.post(f"/api/docs/{doc_id}/exports", json={"format": "mp3"})).json()["job_id"]
    row = await _poll_job_row(db, job_id, lambda row: row["status"] == "failed", timeout=5)
    assert "disk" in row["message"]
