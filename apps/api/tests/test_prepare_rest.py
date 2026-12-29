"""Preparing only the rest of a book ("From where you are" in the Prepare
dialog): `documents.prepare_from_sentence_id`."""

from __future__ import annotations

import time

from app.config import get_docs_dir
from app.services import chunk_store, generation
from tests.dbwrite import write
from tests.fake_engine import FakeEngine
from tests.test_generation import _mark_ready, _seed_doc
from tests.test_extraction_transaction import _reextract, _upload_and_configure
from tests.test_scheduler import (
    _drain_ids,
    _lookahead_chunk,
    _lookahead_units,
    insert_doc,
    make_scheduler,
    write_doc_files,
)


async def _at(db, doc_id: str, sentence: str) -> None:
    await write(db, "UPDATE documents SET position_sentence_id = ? WHERE id = ?", (sentence, doc_id))


async def _row(client, doc_id: str) -> dict:
    return (await client.get(f"/api/docs/{doc_id}")).json()


def _ids(*indexes: int) -> list[str]:
    return [f"chunk-{i:05d}" for i in indexes]


async def _enqueue(client, **body) -> dict:
    r = await client.post("/api/generation/queue", json=body)
    assert r.status_code == 200
    return r.json()


async def test_a_phone_that_downloads_the_book_gets_all_of_it_made(client):
    db = client.app.state.db
    await _seed_doc(db, "doc-a", n_chunks=5)
    await _at(db, "doc-a", "b0:s3")
    await _enqueue(client, doc_id="doc-a", from_position=True)
    r = await client.post("/api/docs/doc-a/synthesis/all")
    assert r.json()["added"] is False
    item = (await client.get("/api/generation")).json()["items"][0]
    assert (item["total"], item["remaining"]) == (5, 5)


async def test_queue_counts_and_finishes_with_only_the_rest(client):
    db = client.app.state.db
    await _seed_doc(db, "doc-a", n_chunks=5)
    await _at(db, "doc-a", "b0:s3")
    item = (await _enqueue(client, doc_id="doc-a", from_position=True))["items"][0]
    assert (item["total"], item["remaining"]) == (2, 2)
    assert (await _row(client, "doc-a"))["prepare_from_sentence_id"] == "b0:s3"

    scheduler = client.app.state.scheduler
    await _mark_ready(db, "doc-a", "chunk-00003")
    assert not await scheduler.complete_if_finished("doc-a")
    await _mark_ready(db, "doc-a", "chunk-00004")
    assert await scheduler.complete_if_finished("doc-a")
    row = await _row(client, "doc-a")
    assert row["prepared_at"] and row["audio_mode"] == "full" and row["prepare_from_sentence_id"] == "b0:s3"


async def test_a_whole_book_that_is_made_already_does_not_stay_in_the_queue(client):
    db = client.app.state.db
    for doc_id in ("doc-a", "doc-b"):
        await _seed_doc(db, doc_id, n_chunks=2)
        for chunk_id in _ids(0, 1):
            await _mark_ready(db, doc_id, chunk_id)
    assert (await _enqueue(client, doc_id="doc-a", position=0))["items"] == []
    r = await client.post("/api/generation/queue/batch", json={"doc_ids": ["doc-a", "doc-b"], "position": 0})
    assert r.json()["items"] == []


async def test_rest_already_made_by_listening_is_done_at_once(client):
    db = client.app.state.db
    await _seed_doc(db, "doc-a", n_chunks=3)
    await _at(db, "doc-a", "b0:s2")
    await _mark_ready(db, "doc-a", "chunk-00002")
    assert (await _enqueue(client, doc_id="doc-a", from_position=True))["items"] == []
    assert (await _row(client, "doc-a"))["prepared_at"]


async def test_what_was_asked_for_changes_only_when_asked(client):
    db = client.app.state.db
    await _seed_doc(db, "doc-a", n_chunks=5)
    await _at(db, "doc-a", "b0:s3")
    await _enqueue(client, doc_id="doc-a", from_position=True)

    async def start():
        return (await _row(client, "doc-a"))["prepare_from_sentence_id"]

    await _enqueue(client, doc_id="doc-a", position=0)  # "Prepare next"
    assert await start() == "b0:s3"
    assert (await _enqueue(client, doc_id="doc-a", from_position=False))["items"][0]["total"] == 5
    assert await start() is None
    await _enqueue(client, doc_id="doc-a", from_position=True)
    await client.delete("/api/generation/queue/doc-a")
    assert await start() is None
    # A client that doesn't say (the phone) asks for the whole book.
    assert (await _enqueue(client, doc_id="doc-a"))["items"][0]["total"] == 5


async def test_a_new_voice_prepares_the_same_part_again(client):
    db = client.app.state.db
    await _seed_doc(db, "doc-a", n_chunks=3)
    await _at(db, "doc-a", "b0:s2")
    await _mark_ready(db, "doc-a", "chunk-00002")
    await _enqueue(client, doc_id="doc-a", from_position=True)
    await write(db, "UPDATE documents SET voice_id = 'af_bella' WHERE id = 'doc-a'")
    await generation.revoice(client.app, "doc-a")
    assert (await client.get("/api/generation")).json()["items"][0]["total"] == 1


async def test_batch_takes_each_book_from_its_own_place(client):
    db = client.app.state.db
    for doc_id in ("doc-a", "doc-b"):
        await _seed_doc(db, doc_id, n_chunks=4)
    await _at(db, "doc-a", "b0:s3")
    r = await client.post("/api/generation/queue/batch", json={"doc_ids": ["doc-a", "doc-b"], "from_position": True})
    assert [(i["doc_id"], i["total"]) for i in r.json()["items"]] == [("doc-a", 1), ("doc-b", 4)]


async def test_scheduler_makes_only_the_rest(data_dir, tmp_path):
    write_doc_files("doc-a", [_lookahead_chunk(i) for i in range(6)])
    db, _bus, mgr, sched = await make_scheduler(tmp_path, [FakeEngine("kokoro", "http://kokoro.test", coresident=True)])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", position_sentence_id="b0:s3", queue_position=0)
        await write(db, "UPDATE documents SET prepare_from_sentence_id = 'b0:s3'")
        assert await _drain_ids(sched) == _ids(3, 4, 5)
        # The other engines' way in: a claimed book.
        job = await sched._queue.next_job("kokoro#1", set(), assigned_doc_id="doc-a")
        assert job is not None and job["chunk"]["id"] == "chunk-00003"
        # Read on, or gone back, since: still the same part.
        await _at(db, "doc-a", "b0:s5")
        assert sorted(await _drain_ids(sched)) == _ids(3, 4, 5)
        await _at(db, "doc-a", "b0:s0")
        assert await _drain_ids(sched) == _ids(3, 4, 5)
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_listening_before_the_rest_only_makes_a_buffer_there(data_dir, tmp_path, monkeypatch):
    _lookahead_units(monkeypatch)
    write_doc_files("doc-a", [_lookahead_chunk(i) for i in range(12)])
    db, _bus, mgr, sched = await make_scheduler(tmp_path, [FakeEngine("kokoro", "http://kokoro.test", coresident=True)])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", position_sentence_id="b0:s1", queue_position=0)
        await write(db, "UPDATE documents SET prepare_from_sentence_id = 'b0:s10'")
        sched._playing["doc-a"] = time.monotonic()
        assert await _drain_ids(sched) == _ids(1, 2, 3, 4, 10, 11)
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_reextracting_keeps_where_the_rest_starts(client):
    doc_id, _ = await _upload_and_configure(client)
    db = client.app.state.db
    sentence = chunk_store.load_chunks_from_dir_sync(get_docs_dir() / doc_id)[-1]["sentence_ids"][0]
    await write(db, "UPDATE documents SET prepare_from_sentence_id = ? WHERE id = ?", (sentence, doc_id))
    await _reextract(client, doc_id)
    assert (await _row(client, doc_id))["prepare_from_sentence_id"] == sentence
    await write(db, "UPDATE documents SET prepare_from_sentence_id = 'gone:s0' WHERE id = ?", (doc_id,))
    await _reextract(client, doc_id)
    assert (await _row(client, doc_id))["prepare_from_sentence_id"] is None
