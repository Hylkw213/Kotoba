"""The explicit generation queue (M11): `app/db.py`'s SCHEMA_VERSION 13
migration/backfill, `app/services/generation.py`'s invariant (`documents.
background_synthesis = 1 <=> queue_position IS NOT NULL`) across every
caller that can flip it, and the `/api/generation` HTTP + SSE contract end
to end via the `client` fixture.

The scheduler's own ordering fix (A3.1/A3.2 -- ranking by `queue_position`,
and draining one queued document fully before the next) is covered in
`test_scheduler.py`, in the same style as its other `_next_job` tests,
rather than here.

Docs are seeded directly into `client.app.state.db` + a `chunks.json` on
disk (same technique as `test_audio_router.py::_seed_doc`) instead of
through the real upload/extraction pipeline -- these tests are about the
queue, not extraction.
"""

from __future__ import annotations

import time
import re

import asyncio
import json
import sqlite3

import aiosqlite
import pytest

from app.config import get_docs_dir
from app.db import SCHEMA_PATH, SCHEMA_VERSION, open_db
from app.engine_schemas import SynthesizeMeta, SynthesizeResponse
from app.services import audio_store
from tests.conftest import read_sse
from tests.fake_engine import make_wav_b64
from tests.dbwrite import write


def _chunk(index: int) -> dict:
    text = f"Hello there friend number {index}"
    return {
        "id": f"chunk-{index:05d}",
        "index": index,
        "chapter_id": "ch-0",
        "block_id": "b0",
        "sentence_ids": [f"b0:s{index}"],
        "char_start": 0,
        "char_end": len(text),
        "text": text,
        "normalized_text": text,
        "text_hash": f"hash-{index}",
        "gap_before_ms": 0,
        "is_heading": False,
    }


async def _seed_doc(
    db: aiosqlite.Connection,
    doc_id: str,
    *,
    n_chunks: int = 3,
    engine_id: str = "kokoro",
    voice_id: str = "af_heart",
) -> None:
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at, engine_id, voice_id) "
        "VALUES (?,?,?,?,?,?,?)",
        (doc_id, doc_id, "f.pdf", "ready", "now", engine_id, voice_id),
    )
    doc_dir = get_docs_dir() / doc_id
    doc_dir.mkdir(parents=True, exist_ok=True)
    (doc_dir / "chunks.json").write_text(json.dumps([_chunk(i) for i in range(n_chunks)]))


async def _mark_ready(
    db: aiosqlite.Connection, doc_id: str, chunk_id: str, *, engine_id: str = "kokoro", voice_id: str = "af_heart"
) -> None:
    index = int(chunk_id.rsplit("-", 1)[-1])
    synth = SynthesizeResponse(
        sample_rate=24000, duration_s=1.0, audio_wav_b64=make_wav_b64(1.0),
        words=None, timing_source="native", meta=SynthesizeMeta(seed=None, gen_time_s=0.1, retries=0),
    )
    await audio_store.write(
        doc_id=doc_id, chunk_id=chunk_id, engine_id=engine_id, voice_id=voice_id, speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash=f"hash-{index}",
    )
    await audio_store.set_status(
        db, doc_id, chunk_id, engine_id, voice_id, 1.0, "ready", duration_s=1.0, timing_source="native"
    )


# ---- SCHEMA_VERSION 13 migration -------------------------------------------


async def test_migration_backfills_queue_position_for_already_queued_docs(tmp_path):
    """A database at SCHEMA_VERSION 12 (no `queue_position` column yet)
    with `background_synthesis=1` rows -- books already generating under
    the old boolean-only model -- gets each of them a `queue_position` in
    `created_at`, then `id` order; a row that was never queued gets NULL,
    same as a fresh `schema.sql` DB would give it."""
    # A hand-built "v12" schema is just the current schema.sql with the
    # `queue_position` column definition removed -- simpler and less
    # brittle than reconstructing the entire historical `documents` table
    # shape by hand.
    schema_text = SCHEMA_PATH.read_text(encoding="utf-8")
    schema_v12 = schema_text.replace("    queue_position INTEGER,\n", "")
    # ...and every column a later migration (14+) adds: each table's tail
    # after its last v12 column, comments included.
    for last_v12_column in ("    deleted_at TEXT", "    library_folder_path TEXT"):
        schema_v12 = re.sub(
            rf"({last_v12_column}),\n.*?\n\);", r"\1\n);", schema_v12, count=1, flags=re.S
        )
    # Guard: the replace actually matched the column definition (not just
    # some other line that happens to mention "queue_position" in a
    # comment) -- if this ever fires, `ALTER TABLE ... ADD COLUMN
    # queue_position` below would raise "duplicate column name" instead,
    # which is a much less legible failure.
    assert schema_v12 != schema_text

    db_path = tmp_path / "legacy.sqlite"
    conn = await aiosqlite.connect(db_path)
    try:
        await conn.executescript(schema_v12)
        for doc_id, created_at, queued in (
            ("doc-not-queued", "2019-01-01T00:00:00Z", 0),
            ("doc-old", "2020-01-01T00:00:00Z", 1),
            ("doc-new", "2021-01-01T00:00:00Z", 1),
        ):
            await conn.execute(
                "INSERT INTO documents (id, title, filename, status, created_at, background_synthesis) "
                "VALUES (?, 't', 'f.pdf', 'ready', ?, ?)",
                (doc_id, created_at, queued),
            )
        await conn.execute("PRAGMA user_version = 12")
        await conn.commit()
    finally:
        await conn.close()

    conn = await open_db(db_path)
    try:
        cur = await conn.execute("PRAGMA user_version")
        assert (await cur.fetchone())[0] == SCHEMA_VERSION

        cur = await conn.execute("SELECT id, background_synthesis, queue_position FROM documents")
        rows = {r["id"]: (r["background_synthesis"], r["queue_position"]) for r in await cur.fetchall()}
        assert rows["doc-not-queued"] == (0, None)
        # created_at order, not insertion order (doc-old was inserted
        # after doc-not-queued above, doc-new after doc-old).
        assert rows["doc-old"] == (1, 0)
        assert rows["doc-new"] == (1, 1)
    finally:
        await conn.close()


async def test_fresh_db_has_queue_position_column_and_it_defaults_null(client):
    """A brand-new DB (built from schema.sql via the `client` fixture's
    lifespan) has the column, NULL until something is queued -- schema.sql
    must match the migrated shape above."""
    db = client.app.state.db
    await _seed_doc(db, "doc-1")
    cur = await db.execute("SELECT queue_position FROM documents WHERE id = 'doc-1'")
    assert (await cur.fetchone())["queue_position"] is None


# ---- enqueue / dequeue / reorder (services/generation.py + the router) ----


async def test_enqueue_appends_and_position_zero_generates_next(client):
    db = client.app.state.db
    for doc_id in ("doc-1", "doc-2", "doc-3"):
        await _seed_doc(db, doc_id)

    r = await client.post("/api/generation/queue", json={"doc_id": "doc-1"})
    assert r.status_code == 200
    assert [i["doc_id"] for i in r.json()["items"]] == ["doc-1"]
    # Deliberately NOT asserting `state` here: this test uses the real
    # (unmocked) `Scheduler`, and whether it's actually managed to reserve
    # a job for doc-1 by the time this response is built is a genuine race
    # against its background dispatch task (`Scheduler.active_doc_ids()`
    # is now OBSERVED, not guessed -- see `services/generation.py::
    # queue_state`). The observed-vs-guessed contract itself is covered
    # deterministically below (`test_get_generation_marks_item_generating_
    # from_observed_active_doc_ids` et al., which control `active_doc_ids`
    # directly) and in `test_scheduler.py`'s `test_active_doc_ids_*` tests.

    r = await client.post("/api/generation/queue", json={"doc_id": "doc-2"})
    assert [i["doc_id"] for i in r.json()["items"]] == ["doc-1", "doc-2"]

    # position=0 -- "Generate next" -- puts doc-3 first, shifting the rest
    # down, while nothing is being made (after that book otherwise:
    # `test_prepare_next_comes_after_the_book_being_prepared`).
    client.app.state.scheduler.active_doc_ids = lambda: set()
    r = await client.post("/api/generation/queue", json={"doc_id": "doc-3", "position": 0})
    body = r.json()
    assert [i["doc_id"] for i in body["items"]] == ["doc-3", "doc-1", "doc-2"]
    assert [i["position"] for i in body["items"]] == [0, 1, 2]

    # Re-enqueueing an already-queued doc with position=None is a no-op --
    # re-clicking "Generate this book" must not reorder it.
    r = await client.post("/api/generation/queue", json={"doc_id": "doc-1"})
    assert [i["doc_id"] for i in r.json()["items"]] == ["doc-3", "doc-1", "doc-2"]


async def test_enqueue_unknown_or_deleted_doc_404(client):
    db = client.app.state.db
    await _seed_doc(db, "doc-1")
    await write(db, "UPDATE documents SET deleted_at = '2020-01-01T00:00:00Z' WHERE id = 'doc-1'")

    r = await client.post("/api/generation/queue", json={"doc_id": "nope"})
    assert r.status_code == 404
    r = await client.post("/api/generation/queue", json={"doc_id": "doc-1"})
    assert r.status_code == 404


async def test_dequeue_renormalizes_remaining_positions(client):
    db = client.app.state.db
    for doc_id in ("doc-1", "doc-2", "doc-3"):
        await _seed_doc(db, doc_id)
        await client.post("/api/generation/queue", json={"doc_id": doc_id})

    r = await client.delete("/api/generation/queue/doc-2")
    assert r.status_code == 200
    items = r.json()["items"]
    assert [i["doc_id"] for i in items] == ["doc-1", "doc-3"]
    assert [i["position"] for i in items] == [0, 1]  # doc-3 renormalized from 2 -> 1

    cur = await db.execute(
        "SELECT background_synthesis, queue_position FROM documents WHERE id = 'doc-2'"
    )
    row = await cur.fetchone()
    assert row["background_synthesis"] == 0
    assert row["queue_position"] is None


async def test_concurrent_dequeues_all_stick(client):
    """The phone deleting many downloads sends their dequeues together.
    Each read the queue, awaited, then rewrote positions from what it had
    read, so a later one gave a queue_position back to a book an earlier
    one had just removed (5 of 27 stayed queued in a stress test)."""
    from app.services import generation

    db = client.app.state.db
    ids = [f"doc-c{i}" for i in range(12)]
    for doc_id in ids:
        await _seed_doc(db, doc_id)
        await generation.enqueue(client.app, doc_id)

    await asyncio.gather(*(generation.dequeue(client.app, d) for d in ids))

    cur = await db.execute("SELECT id FROM documents WHERE queue_position IS NOT NULL")
    assert [r["id"] for r in await cur.fetchall()] == []


async def test_concurrent_enqueues_keep_a_dense_order(client):
    from app.services import generation

    db = client.app.state.db
    ids = [f"doc-e{i}" for i in range(12)]
    for doc_id in ids:
        await _seed_doc(db, doc_id)
    await asyncio.gather(*(generation.enqueue(client.app, d) for d in ids))

    cur = await db.execute(
        "SELECT queue_position FROM documents WHERE queue_position IS NOT NULL ORDER BY queue_position"
    )
    assert [r["queue_position"] for r in await cur.fetchall()] == list(range(12))


async def test_dequeue_unknown_doc_404(client):
    r = await client.delete("/api/generation/queue/nope")
    assert r.status_code == 404


async def test_reorder_ignores_unqueued_ids_and_keeps_omitted_ones_at_the_end(client):
    db = client.app.state.db
    for doc_id in ("doc-1", "doc-2", "doc-3"):
        await _seed_doc(db, doc_id)
        await client.post("/api/generation/queue", json={"doc_id": doc_id})
    # queue order so far: doc-1, doc-2, doc-3.

    r = await client.post(
        "/api/generation/order",
        json={"doc_ids": ["doc-3", "not-queued-at-all", "doc-1"]},  # doc-2 omitted
    )
    assert r.status_code == 200
    body = r.json()
    # doc-3, doc-1 in the requested order; "not-queued-at-all" ignored;
    # doc-2 (omitted, but still queued) kept, appended at the end.
    assert [i["doc_id"] for i in body["items"]] == ["doc-3", "doc-1", "doc-2"]
    assert [i["position"] for i in body["items"]] == [0, 1, 2]


# ---- queue writes are one transaction: a failure saves nothing -------------


async def test_handle_doc_complete_failure_keeps_the_book_queued(client):
    """Dequeue and the prepared_at stamp are one transaction: when the
    stamp's UPDATE fails (a real SQLite abort from a temporary trigger,
    not a patched function), the dequeue rolls back too -- the book stays
    queued with prepared_at still NULL, so the next completion fires the
    same way and nothing half-finished is saved."""
    from app.services import generation

    db = client.app.state.db
    await _seed_doc(db, "a")
    await client.post("/api/generation/queue", json={"doc_id": "a"})
    for i in range(3):
        await _mark_ready(db, "a", f"chunk-{i:05d}")

    await write(
        db,
        "CREATE TRIGGER abort_prepared_at BEFORE UPDATE OF prepared_at ON documents "
        "WHEN NEW.id = 'a' BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )
    try:
        with pytest.raises(sqlite3.IntegrityError):
            await generation.handle_doc_complete(client.app, "a")
    finally:
        await write(db, "DROP TRIGGER abort_prepared_at")

    cur = await db.execute(
        "SELECT background_synthesis, queue_position, prepared_at, audio_mode FROM documents WHERE id = 'a'"
    )
    row = await cur.fetchone()
    assert (row["background_synthesis"], row["queue_position"]) == (1, 0)  # still queued
    assert row["prepared_at"] is None
    assert row["audio_mode"] == "full"


async def test_reorder_failure_keeps_the_old_order(client):
    """The read, every position rewrite and the renormalize are one
    transaction: when one UPDATE fails partway (a real SQLite abort from a
    temporary trigger), the position rewrites that already ran roll back
    too -- the old order is kept exactly, and a later, unrelated committed
    write still works and keeps it."""
    from app.services import generation

    db = client.app.state.db
    for doc_id in ("doc-1", "doc-2", "doc-3"):
        await _seed_doc(db, doc_id)
        await client.post("/api/generation/queue", json={"doc_id": doc_id})

    # doc-2 is last in the new order, so its rewrite aborts the
    # transaction after doc-3's and doc-1's already ran.
    await write(
        db,
        "CREATE TRIGGER abort_queue_position BEFORE UPDATE OF queue_position ON documents "
        "WHEN NEW.id = 'doc-2' BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )
    try:
        with pytest.raises(sqlite3.IntegrityError):
            await generation.reorder(client.app, ["doc-3", "doc-1"])
    finally:
        await write(db, "DROP TRIGGER abort_queue_position")

    cur = await db.execute(
        "SELECT id FROM documents WHERE queue_position IS NOT NULL ORDER BY queue_position"
    )
    assert [r["id"] for r in await cur.fetchall()] == ["doc-1", "doc-2", "doc-3"]  # old order kept

    # A later, unrelated committed write still works and keeps it.
    await write(db, "UPDATE documents SET title = 'renamed' WHERE id = 'doc-2'")
    cur = await db.execute(
        "SELECT id FROM documents WHERE queue_position IS NOT NULL ORDER BY queue_position"
    )
    assert [r["id"] for r in await cur.fetchall()] == ["doc-1", "doc-2", "doc-3"]


# ---- GET /api/generation: shape, ordering, counts --------------------------


async def test_get_generation_shape_ordering_and_counts(client):
    db = client.app.state.db
    await _seed_doc(db, "doc-1", n_chunks=4)
    await _seed_doc(db, "doc-2", n_chunks=2)

    await client.post("/api/generation/queue", json={"doc_id": "doc-1"})
    await client.post("/api/generation/queue", json={"doc_id": "doc-2"})

    await _mark_ready(db, "doc-1", "chunk-00000")
    await _mark_ready(db, "doc-1", "chunk-00001")

    # This test is about the numeric shape/ordering/counts, not about
    # deriving "is it actually generating" from a real (GPU) engine's
    # dispatch -- that's `Scheduler.active_doc_ids()`'s own job, covered by
    # `test_scheduler.py`'s `test_active_doc_ids_*` tests. Force it here so
    # `items[0]["state"]` is deterministic rather than racing the real
    # scheduler's background dispatch task against an unreachable engine.
    client.app.state.scheduler.active_doc_ids = lambda: {"doc-1"}

    r = await client.get("/api/generation")
    assert r.status_code == 200
    body = r.json()

    assert body["paused"] is False
    assert body["vram_pressure"] is False
    assert body["active_doc_id"] == "doc-1"
    assert body["playing_doc_id"] is None
    # No throughput samples yet (nothing has gone through the scheduler's
    # `_run_job`) -- must be honestly None, never a fabricated rate/ETA.
    assert body["rate_chunks_per_s"] is None
    assert body["eta_s"] is None

    items = body["items"]
    assert [i["doc_id"] for i in items] == ["doc-1", "doc-2"]
    assert [i["position"] for i in items] == [0, 1]

    assert items[0]["state"] == "generating"
    assert items[0]["engine_id"] == "kokoro"
    assert items[0]["voice_id"] == "af_heart"
    assert items[0]["total"] == 4
    assert items[0]["ready"] == 2
    assert items[0]["failed"] == 0
    assert items[0]["fraction"] == 0.5
    assert items[0]["remaining"] == 2
    assert items[0]["eta_s"] is None

    assert items[1]["state"] == "queued"
    assert items[1]["total"] == 2
    assert items[1]["ready"] == 0
    assert items[1]["fraction"] == 0.0
    assert items[1]["remaining"] == 2

    assert body["remaining_total"] == 4


async def test_get_generation_empty_queue(client):
    r = await client.get("/api/generation")
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == []
    assert body["active_doc_id"] is None
    assert body["playing_doc_id"] is None
    assert body["playing_item"] is None
    assert body["remaining_total"] == 0
    assert body["eta_s"] is None


# ---- state/active_doc_id/playing_item are OBSERVED, not guessed ------------
#
# The bug this whole module exists to fix: `state`/`active_doc_id` used to
# be guessed from queue position (`playing_doc_id if playing_doc_id in
# queued_ids else rows[0]`) instead of read from `Scheduler.
# active_doc_ids()` -- ground truth for what's actually reserved/
# dispatching. These tests control `active_doc_ids()`/`playing_doc_id()`
# directly (rather than needing a real engine to actually complete a
# chunk) to pin down `queue_state`'s own consumption of that ground truth;
# `test_scheduler.py`'s `test_active_doc_ids_*` tests cover deriving the
# set itself correctly (in-flight jobs, the anti-flicker grace window,
# paused/vram_pressure).


async def test_get_generation_marks_item_generating_from_observed_active_doc_ids(client):
    """A queued doc NOT at position 0 can be the one actually generating
    (spec bug #3: a playing document jumps the queue regardless of its own
    `queue_position`) -- `state` must key off `active_doc_ids()`, not
    position."""
    db = client.app.state.db
    await _seed_doc(db, "doc-1")
    await _seed_doc(db, "doc-2")
    await client.post("/api/generation/queue", json={"doc_id": "doc-1"})
    await client.post("/api/generation/queue", json={"doc_id": "doc-2"})

    client.app.state.scheduler.active_doc_ids = lambda: {"doc-2"}

    r = await client.get("/api/generation")
    body = r.json()
    items = {i["doc_id"]: i for i in body["items"]}
    assert items["doc-1"]["position"] == 0
    assert items["doc-1"]["state"] == "queued"
    assert items["doc-2"]["position"] == 1
    assert items["doc-2"]["state"] == "generating"
    assert body["active_doc_id"] == "doc-2"


async def test_get_generation_never_shows_two_books_being_prepared(client):
    """The last parts of the book another one took over from are still under
    way: only the one listened to, else the first in the queue, reads
    "generating"."""
    db = client.app.state.db
    for doc_id in ("doc-1", "doc-2"):
        await _seed_doc(db, doc_id)
        await client.post("/api/generation/queue", json={"doc_id": doc_id})
    client.app.state.scheduler.active_doc_ids = lambda: {"doc-1", "doc-2"}

    async def generating() -> list[str]:
        body = (await client.get("/api/generation")).json()
        return [i["doc_id"] for i in body["items"] if i["state"] == "generating"]

    assert await generating() == ["doc-1"]
    client.app.state.scheduler.playing_doc_id = lambda: "doc-2"
    assert await generating() == ["doc-2"]


async def test_a_book_that_was_just_paused_still_reads_as_the_one_listened_to(client):
    """The page leaves it in its place in the queue: it goes first from there."""
    db = client.app.state.db
    for doc_id in ("doc-1", "doc-2"):
        await _seed_doc(db, doc_id)
        await client.post("/api/generation/queue", json={"doc_id": doc_id})
    scheduler = client.app.state.scheduler
    assert (await client.get("/api/generation")).json()["listened_doc_id"] is None
    scheduler._playing["doc-2"] = time.monotonic()
    assert (await client.get("/api/generation")).json()["listened_doc_id"] == "doc-2"
    scheduler.pause("doc-2")
    body = (await client.get("/api/generation")).json()
    assert body["playing_doc_id"] is None and body["listened_doc_id"] == "doc-2"


async def test_prepare_now_puts_a_book_before_the_one_being_listened_to(client, monkeypatch):
    app = client.app
    db = app.state.db
    for doc_id in ("doc-1", "doc-2", "doc-3"):
        await _seed_doc(db, doc_id)
        await client.post("/api/generation/queue", json={"doc_id": doc_id})
    sched = app.state.scheduler
    on_cpu = False
    monkeypatch.setattr(app.state.engines, "stays_on_cpu", lambda _instance_id: on_cpu)
    monkeypatch.setattr(sched, "active_doc_ids", lambda: {"doc-1", "doc-2"})
    sched._playing["doc-1"] = time.monotonic()

    body = (await client.post("/api/generation/now/doc-2")).json()
    assert [(i["doc_id"], i["state"]) for i in body["items"]] == [
        ("doc-2", "generating"), ("doc-1", "queued"), ("doc-3", "queued"),
    ]
    assert body["active_doc_id"] == "doc-2" and body["can_prepare_now"] is True

    # On the CPU only the book that is listened to.
    on_cpu = True
    body = (await client.get("/api/generation")).json()
    assert body["can_prepare_now"] is False and body["active_doc_id"] == "doc-1"
    on_cpu = False

    # Another order of the others keeps it; another book on top takes it back.
    await client.post("/api/generation/order", json={"doc_ids": ["doc-2", "doc-3", "doc-1"]})
    assert sched.forced_doc_id == "doc-2"
    body = (await client.post("/api/generation/order", json={"doc_ids": ["doc-3", "doc-2", "doc-1"]})).json()
    assert sched.forced_doc_id is None and body["active_doc_id"] == "doc-1"

    assert (await client.post("/api/generation/now/nope")).status_code == 404


async def test_prepare_now_leaves_a_book_that_just_finished_alone(client):
    """The page can be behind: it went back in the queue, as a whole book."""
    await _seed_doc(client.app.state.db, "doc-1")
    body = (await client.post("/api/generation/now/doc-1")).json()
    assert body["items"] == [] and client.app.state.scheduler.forced_doc_id is None


async def test_prepare_next_comes_after_the_book_being_prepared(client, monkeypatch):
    """It used to go before it, which stops that book halfway."""
    app = client.app
    for doc_id in ("doc-1", "doc-2", "doc-3"):
        await _seed_doc(app.state.db, doc_id)
        await client.post("/api/generation/queue", json={"doc_id": doc_id})
    monkeypatch.setattr(app.state.scheduler, "active_doc_ids", lambda: {"doc-1"})
    await client.post("/api/generation/queue", json={"doc_id": "doc-3", "position": 0})
    assert await _queue_ids(client) == ["doc-1", "doc-3", "doc-2"]
    await client.post("/api/generation/queue/batch", json={"doc_ids": ["doc-2"], "position": 0})
    assert await _queue_ids(client) == ["doc-1", "doc-2", "doc-3"]
    # Also when a book that couldn't be finished is at the top.
    monkeypatch.setattr(app.state.scheduler, "active_doc_ids", lambda: {"doc-2"})
    real = app.state.scheduler._queue.is_stuck

    async def stuck(doc) -> bool:
        return doc["id"] == "doc-1" or await real(doc)

    monkeypatch.setattr(app.state.scheduler._queue, "is_stuck", stuck)
    await client.post("/api/generation/queue", json={"doc_id": "doc-3", "position": 0})
    assert await _queue_ids(client) == ["doc-1", "doc-2", "doc-3"]
    # And "Prepare now" had been asked for that one.
    app.state.scheduler.prepare_now("doc-1")
    await client.post("/api/generation/queue", json={"doc_id": "doc-3", "position": 0})
    assert await _queue_ids(client) == ["doc-1", "doc-2", "doc-3"]
    # Nor does it take back "Prepare now", also not while downloads are paused.
    await client.put("/api/generation/paused", json={"paused": True})
    await client.post("/api/generation/now/doc-2")
    monkeypatch.setattr(app.state.scheduler, "active_doc_ids", lambda: set())
    await client.post("/api/generation/queue", json={"doc_id": "doc-3", "position": 0})
    assert await _queue_ids(client) == ["doc-2", "doc-3", "doc-1"]
    assert app.state.scheduler.forced_doc_id == "doc-2"


async def test_a_book_whose_voice_is_down_isnt_shown_as_being_prepared(client, monkeypatch):
    app = client.app
    for doc_id in ("doc-1", "doc-2"):
        await _seed_doc(app.state.db, doc_id)
        await client.post("/api/generation/queue", json={"doc_id": doc_id})
    sched = app.state.scheduler
    monkeypatch.setattr(app.state.engines, "stays_on_cpu", lambda _engine_id: False)
    monkeypatch.setattr(app.state.engines, "books_wait", lambda _instance_id: True)
    monkeypatch.setattr(sched, "active_doc_ids", lambda: {"doc-1"})
    sched._playing["doc-1"] = time.monotonic()
    body = (await client.post("/api/generation/now/doc-2")).json()
    assert [i["state"] for i in body["items"]] == ["queued", "queued"]
    assert body["active_doc_id"] == "doc-1"


async def test_get_generation_position_zero_alone_does_not_imply_generating(client):
    """Spec bug #2: position 0 alone must NOT read "generating" once
    nothing is actually dispatching (e.g. paused/vram_pressure, or simply
    not yet picked up) -- see `active_doc_ids`'s own empty return."""
    db = client.app.state.db
    await _seed_doc(db, "doc-1")
    await client.post("/api/generation/queue", json={"doc_id": "doc-1"})

    client.app.state.scheduler.active_doc_ids = lambda: set()

    r = await client.get("/api/generation")
    body = r.json()
    assert body["items"][0]["state"] == "queued"
    assert body["active_doc_id"] is None


async def test_get_generation_reads_queued_not_generating_while_paused(client):
    """End-to-end version of the same bug, via the REAL (unmocked)
    `Scheduler.active_doc_ids()` and real VRAM pressure -- nothing
    can be "generating" while dispatch itself is halted, no matter the
    queue position."""
    db = client.app.state.db
    await _seed_doc(db, "doc-1")
    await client.post("/api/generation/queue", json={"doc_id": "doc-1"})

    client.app.state.engines.vram_pressure = True

    r = await client.get("/api/generation")
    body = r.json()
    assert body["paused"] is True
    assert body["items"][0]["state"] == "queued"
    assert body["active_doc_id"] is None


async def test_the_queue_and_the_banner_say_that_books_wait_for_room(client, monkeypatch):
    """With the voice of the book whose turn it is, and only when one waits."""
    engines = client.app.state.engines
    monkeypatch.setattr(engines, "_look_for_room", lambda _i: None)  # the app's own look at the card
    engines._no_room.add("kokoro")

    async def says() -> set[bool]:
        return {(await client.get("/api/generation")).json()["paused"], (await client.get("/api/gpu")).json()["pressure"]}

    assert await says() == {False}
    await _seed_doc(client.app.state.db, "doc-1")
    await client.post("/api/generation/queue", json={"doc_id": "doc-1"})
    engines._no_room.add("kokoro")
    assert await says() == {True}
    engines._no_room.clear()
    assert await says() == {False}


async def test_get_generation_surfaces_playing_but_unqueued_doc_as_playing_item(client):
    """Spec bug #1: a playing-but-UNQUEUED doc genuinely occupying the
    engine must be representable -- surfaced via the dedicated
    `playing_item` field (NOT folded into `items`, which stays exactly the
    queue), so it's never invisible while some queued-but-undispatched
    book falsely claims "generating" instead."""
    db = client.app.state.db
    await _seed_doc(db, "doc-1")  # queued, but not the one actually active
    await _seed_doc(db, "doc-x")  # playing, unqueued
    await client.post("/api/generation/queue", json={"doc_id": "doc-1"})

    client.app.state.scheduler.playing_doc_id = lambda: "doc-x"
    client.app.state.scheduler.active_doc_ids = lambda: {"doc-x"}

    r = await client.get("/api/generation")
    body = r.json()
    assert [i["doc_id"] for i in body["items"]] == ["doc-1"]
    assert body["items"][0]["state"] == "queued"
    assert body["playing_doc_id"] == "doc-x"
    assert body["playing_item"] is not None
    assert body["playing_item"]["doc_id"] == "doc-x"
    assert body["playing_item"]["state"] == "generating"
    # Sentinel, not a real queue slot -- doc-x isn't in the queue at all.
    assert body["playing_item"]["position"] == -1
    # Playing always outranks the queue (Scheduler._doc_rank_key).
    assert body["active_doc_id"] == "doc-x"


async def test_get_generation_no_playing_item_when_the_playing_doc_is_already_queued(client):
    """No duplicate representation: a doc that's both playing AND queued
    gets its normal `items` entry marked "generating" -- `playing_item`
    stays `None` rather than showing the same book twice."""
    db = client.app.state.db
    await _seed_doc(db, "doc-1")
    await client.post("/api/generation/queue", json={"doc_id": "doc-1"})

    client.app.state.scheduler.playing_doc_id = lambda: "doc-1"
    client.app.state.scheduler.active_doc_ids = lambda: {"doc-1"}

    r = await client.get("/api/generation")
    body = r.json()
    assert body["playing_item"] is None
    assert body["items"][0]["state"] == "generating"
    assert body["active_doc_id"] == "doc-1"


async def test_get_generation_no_playing_item_when_playing_doc_isnt_actually_active(client):
    """A `playing_doc_id` alone isn't enough -- `playing_item` only
    appears when that doc is ALSO in `active_doc_ids()` (e.g. absent while
    paused, or before the scheduler has actually picked it up)."""
    db = client.app.state.db
    await _seed_doc(db, "doc-x")

    client.app.state.scheduler.playing_doc_id = lambda: "doc-x"
    client.app.state.scheduler.active_doc_ids = lambda: set()

    r = await client.get("/api/generation")
    body = r.json()
    assert body["playing_doc_id"] == "doc-x"
    assert body["playing_item"] is None


# ---- the background_synthesis <=> queue_position invariant -----------------


async def test_patch_settings_background_synthesis_keeps_the_invariant(client):
    """`PATCH /api/docs/{id}/settings`'s `background_synthesis` field is
    the long-standing per-card toggle -- it must keep assigning/clearing
    `queue_position` exactly like the dedicated `/api/generation` endpoints
    do, via `services/generation.py::set_enabled`."""
    db = client.app.state.db
    await _seed_doc(db, "doc-1")
    await _seed_doc(db, "doc-2")

    r = await client.patch("/api/docs/doc-1/settings", json={"background_synthesis": True})
    assert r.status_code == 200
    assert r.json()["background_synthesis"] is True
    cur = await db.execute("SELECT queue_position FROM documents WHERE id = 'doc-1'")
    assert (await cur.fetchone())["queue_position"] == 0

    r = await client.patch("/api/docs/doc-2/settings", json={"background_synthesis": True})
    assert r.json()["background_synthesis"] is True
    cur = await db.execute("SELECT queue_position FROM documents WHERE id = 'doc-2'")
    assert (await cur.fetchone())["queue_position"] == 1

    r = await client.patch("/api/docs/doc-1/settings", json={"background_synthesis": False})
    assert r.json()["background_synthesis"] is False
    cur = await db.execute("SELECT queue_position FROM documents WHERE id = 'doc-1'")
    assert (await cur.fetchone())["queue_position"] is None
    # doc-2 renormalized down from 1 -> 0.
    cur = await db.execute("SELECT queue_position FROM documents WHERE id = 'doc-2'")
    assert (await cur.fetchone())["queue_position"] == 0

    r = await client.get("/api/generation")
    assert [i["doc_id"] for i in r.json()["items"]] == ["doc-2"]


async def test_patch_settings_without_background_synthesis_field_leaves_queue_alone(client):
    """`background_synthesis` absent from the PATCH body (every other
    settings field) must not touch `queue_position` at all -- only an
    explicit `background_synthesis` value routes through `services/
    generation.py`."""
    db = client.app.state.db
    await _seed_doc(db, "doc-1")
    await client.post("/api/generation/queue", json={"doc_id": "doc-1"})

    r = await client.patch("/api/docs/doc-1/settings", json={"skip_captions": True})
    assert r.status_code == 200
    cur = await db.execute("SELECT queue_position FROM documents WHERE id = 'doc-1'")
    assert (await cur.fetchone())["queue_position"] == 0


# ---- SSE: `generation.queue` on the global topic ---------------------------


async def test_generation_queue_sse_event_published_on_mutation(client):
    db = client.app.state.db
    await _seed_doc(db, "doc-1")

    async def _enqueue_shortly() -> None:
        await asyncio.sleep(0.1)
        r = await client.post("/api/generation/queue", json={"doc_id": "doc-1"})
        assert r.status_code == 200

    task = asyncio.create_task(_enqueue_shortly())
    try:
        status, events = await read_sse(
            client.app, "/api/events", stop_events={"generation.queue"}, timeout=10.0
        )
    finally:
        await task

    assert status == 200
    matching = [data for event, data in events if event == "generation.queue"]
    assert matching, events
    payload = json.loads(matching[0])
    assert payload["items"][0]["doc_id"] == "doc-1"


# ---- batch queue, pause-all, remove-download --------------------------------


async def _queue_ids(client) -> list[str]:
    return [i["doc_id"] for i in (await client.get("/api/generation")).json()["items"]]


async def test_batch_enqueue_appends_in_order_and_keeps_queued_places(client):
    db = client.app.state.db
    for d in ("a", "b", "c", "d"):
        await _seed_doc(db, d)
    await client.post("/api/generation/queue", json={"doc_id": "c"})

    r = await client.post("/api/generation/queue/batch", json={"doc_ids": ["d", "c", "a", "d"], "position": None})
    assert r.status_code == 200
    # c keeps its place; d then a appended in the given order; dups once.
    assert [i["doc_id"] for i in r.json()["items"]] == ["c", "d", "a"]
    cur = await db.execute("SELECT id, audio_mode, background_synthesis FROM documents WHERE id IN ('a','d')")
    assert {(row["audio_mode"], row["background_synthesis"]) for row in await cur.fetchall()} == {("full", 1)}


async def test_batch_enqueue_position_zero_goes_first_and_moves_queued(client):
    db = client.app.state.db
    for d in ("a", "b", "c", "d"):
        await _seed_doc(db, d)
    for d in ("a", "b"):
        await client.post("/api/generation/queue", json={"doc_id": d})

    client.app.state.scheduler.active_doc_ids = lambda: set()  # nothing is being made
    r = await client.post("/api/generation/queue/batch", json={"doc_ids": ["c", "b", "d"], "position": 0})
    body = r.json()
    assert [i["doc_id"] for i in body["items"]] == ["c", "b", "d", "a"]
    assert [i["position"] for i in body["items"]] == [0, 1, 2, 3]


async def test_batch_enqueue_skips_unknown_trashed_and_not_ready(client):
    db = client.app.state.db
    for d in ("ok", "trashed", "pending"):
        await _seed_doc(db, d)
    await write(db, "UPDATE documents SET deleted_at = 'now' WHERE id = 'trashed'")
    await write(db, "UPDATE documents SET status = 'extracting' WHERE id = 'pending'")

    r = await client.post(
        "/api/generation/queue/batch", json={"doc_ids": ["nope", "trashed", "ok", "pending"]}
    )
    assert r.status_code == 200
    assert [i["doc_id"] for i in r.json()["items"]] == ["ok"]
    r = await client.post("/api/generation/queue/batch", json={"doc_ids": []})
    assert r.status_code == 200
    assert [i["doc_id"] for i in r.json()["items"]] == ["ok"]


async def test_batch_enqueue_publishes_generation_queue_event(client):
    db = client.app.state.db
    await _seed_doc(db, "a")
    await _seed_doc(db, "b")

    async def _batch_shortly() -> None:
        await asyncio.sleep(0.1)
        r = await client.post("/api/generation/queue/batch", json={"doc_ids": ["a", "b"]})
        assert r.status_code == 200

    task = asyncio.create_task(_batch_shortly())
    try:
        _status, events = await read_sse(
            client.app, "/api/events", stop_events={"generation.queue"}, timeout=10.0
        )
    finally:
        await task
    payload = json.loads([d for e, d in events if e == "generation.queue"][0])
    assert [i["doc_id"] for i in payload["items"]] == ["a", "b"]
    assert payload["downloads_paused"] is False


async def test_put_paused_persists_and_reports_in_state_and_settings(client):
    db = client.app.state.db
    await _seed_doc(db, "a")
    await client.post("/api/generation/queue", json={"doc_id": "a"})
    assert (await client.get("/api/generation")).json()["downloads_paused"] is False

    r = await client.put("/api/generation/paused", json={"paused": True})
    assert r.status_code == 200
    body = r.json()
    assert body["downloads_paused"] is True
    assert body["items"][0]["state"] == "queued"
    assert client.app.state.scheduler.downloads_paused is True
    cur = await db.execute("SELECT downloads_paused FROM settings WHERE id = 1")
    assert (await cur.fetchone())["downloads_paused"] == 1
    assert (await client.get("/api/settings")).json()["downloads_paused"] is True

    # The settings endpoint drives the same switch.
    r = await client.put("/api/settings", json={"downloads_paused": False})
    assert r.json()["downloads_paused"] is False
    assert client.app.state.scheduler.downloads_paused is False
    assert (await client.get("/api/generation")).json()["downloads_paused"] is False


async def test_delete_audio_of_queued_doc_dequeues_and_sets_save(client):
    db = client.app.state.db
    await _seed_doc(db, "a")
    await _seed_doc(db, "b")
    await _mark_ready(db, "a", "chunk-00000")
    for d in ("a", "b"):
        await client.post("/api/generation/queue", json={"doc_id": d})

    r = await client.delete("/api/docs/a/audio")
    assert r.status_code == 204
    assert await _queue_ids(client) == ["b"]
    cur = await db.execute("SELECT audio_mode, background_synthesis, queue_position FROM documents WHERE id='a'")
    row = await cur.fetchone()
    assert (row["audio_mode"], row["background_synthesis"], row["queue_position"]) == ("save", 0, None)
    assert not (get_docs_dir() / "a" / "audio").exists()
    # Remaining queue renormalized.
    assert (await client.get("/api/generation")).json()["items"][0]["position"] == 0


async def test_completion_sets_prepared_at_and_removal_clears_it(client):
    from app.services import generation

    db = client.app.state.db
    await _seed_doc(db, "a")
    await client.post("/api/generation/queue", json={"doc_id": "a"})
    for i in range(3):
        await _mark_ready(db, "a", f"chunk-{i:05d}")
    await generation.handle_doc_complete(client.app, "a")

    assert await _queue_ids(client) == []
    docs = {d["id"]: d for d in (await client.get("/api/docs")).json()}
    assert docs["a"]["prepared_at"] is not None
    assert docs["a"]["audio_mode"] == "full"

    await client.delete("/api/docs/a/audio")
    docs = {d["id"]: d for d in (await client.get("/api/docs")).json()}
    assert docs["a"]["prepared_at"] is None


async def test_retry_resets_failed_chunks_to_pending(client):
    db = client.app.state.db
    # Keep the real scheduler from re-dispatching (and re-failing, against
    # the unreachable engine) the reset chunks before we look.
    client.app.state.scheduler.set_downloads_paused(True)
    await _seed_doc(db, "a")
    await client.post("/api/generation/queue", json={"doc_id": "a"})
    for cid in ("chunk-00000", "chunk-00001"):
        await audio_store.set_status(db, "a", cid, "kokoro", "af_heart", 1.0, "failed", attempts=3, error="boom")
    items = (await client.get("/api/generation")).json()["items"]
    assert items[0]["failed"] == 2

    r = await client.post("/api/generation/retry/a")
    assert r.status_code == 200
    assert r.json()["items"][0]["failed"] == 0
    cur = await db.execute("SELECT status, attempts, error FROM chunk_audio WHERE doc_id = 'a'")
    rows = await cur.fetchall()
    assert rows and all((x["status"], x["attempts"], x["error"]) == ("pending", 0, None) for x in rows)


async def test_retry_unknown_doc_404(client):
    assert (await client.post("/api/generation/retry/nope")).status_code == 404


# ---- "failed" state, failures endpoint, log location -------------------------


async def _fail(db, doc_id, cid, error="RuntimeError: boom"):
    await audio_store.set_status(db, doc_id, cid, "kokoro", "af_heart", 1.0, "failed", attempts=5, error=error)


async def test_queued_doc_with_only_failed_parts_left_reads_failed_and_is_not_remaining(client):
    db = client.app.state.db
    await _seed_doc(db, "stuck", n_chunks=3)
    await _seed_doc(db, "ok", n_chunks=3)
    # States before queueing: queued first, the live scheduler starts on the
    # pending parts (no engine here) and puts them back to `pending` under us.
    await _mark_ready(db, "stuck", "chunk-00000")
    await _mark_ready(db, "stuck", "chunk-00001")
    await _fail(db, "stuck", "chunk-00002")
    await client.post("/api/generation/queue", json={"doc_id": "stuck"})
    await client.post("/api/generation/queue", json={"doc_id": "ok"})

    state = (await client.get("/api/generation")).json()
    by = {i["doc_id"]: i for i in state["items"]}
    assert by["stuck"]["state"] == "failed" and by["stuck"]["failed"] == 1
    assert by["ok"]["state"] in ("queued", "generating")  # the scheduler may have picked it up
    assert state["remaining_total"] == 3  # only "ok"'s parts
    assert [i["position"] for i in state["items"]] == [0, 1]  # still in the queue table

    # one part still pending -> not failed yet
    await _seed_doc(db, "partial", n_chunks=3)
    await _fail(db, "partial", "chunk-00000")
    await client.post("/api/generation/queue", json={"doc_id": "partial"})
    by = {i["doc_id"]: i for i in (await client.get("/api/generation")).json()["items"]}
    assert by["partial"]["state"] in ("queued", "generating")


async def test_stuck_book_is_not_claimed_and_does_not_block_the_next(client):
    db = client.app.state.db
    sched = client.app.state.scheduler
    await _seed_doc(db, "stuck", n_chunks=2)
    await _seed_doc(db, "next", n_chunks=2)
    # States before queueing (see above): otherwise the live scheduler can put
    # "stuck"'s parts back to `pending` and it gets claimed after all.
    await _mark_ready(db, "stuck", "chunk-00000")
    await _fail(db, "stuck", "chunk-00001")
    await client.post("/api/generation/queue", json={"doc_id": "stuck"})
    await client.post("/api/generation/queue", json={"doc_id": "next"})

    assert await sched._claim_next_document("kokoro", "kokoro#2") == "next"


async def test_failures_endpoint_lists_failed_parts_with_error_and_updated_at(client):
    db = client.app.state.db
    await _seed_doc(db, "a", n_chunks=4)
    await _fail(db, "a", "chunk-00002", "HTTPStatusError: 400 | engine said: text too long")
    await _fail(db, "a", "chunk-00001", "[transient] boom")
    r = await client.get("/api/docs/a/synthesis/failures")
    assert r.status_code == 200
    body = r.json()
    assert [p["chunk_id"] for p in body] == ["chunk-00001", "chunk-00002"]
    assert body[0]["index"] == 1 and body[0]["error"] == "boom"  # internal tag stripped
    assert body[1]["error"].endswith("text too long") and body[1]["attempts"] == 5
    assert body[1]["text"].startswith("Hello there friend number 2")
    assert body[1]["updated_at"]
    assert (await client.get("/api/docs/nope/synthesis/failures")).status_code == 404


async def test_failures_endpoint_empty_when_nothing_failed(client):
    await _seed_doc(client.app.state.db, "a")
    assert (await client.get("/api/docs/a/synthesis/failures")).json() == []


async def test_logs_location_reports_env(client, monkeypatch):
    monkeypatch.setenv("KOTOBA_LOG_DIR", "/x/logs")
    monkeypatch.setenv("KOTOBA_APP_VERSION", "1.2.3")
    body = (await client.get("/api/logs/location")).json()
    assert body["dir"] == "/x/logs" and body["version"] == "1.2.3" and "api.log" in body["files"]


async def test_describe_exc_includes_type_and_engine_body():
    import httpx
    from app.services.scheduler.job_runner import describe_exc

    req = httpx.Request("POST", "http://kotoba/synthesize")
    resp = httpx.Response(400, request=req, text="text exceeds max_chars")
    text = describe_exc(httpx.HTTPStatusError("bad request", request=req, response=resp))
    assert text.startswith("HTTPStatusError: bad request") and "engine said: text exceeds max_chars" in text


async def test_pressure_flip_publishes_generation_queue(client):
    mgr = client.app.state.engines

    async def _flip_shortly() -> None:
        await asyncio.sleep(0.1)
        await mgr._set_pressure(True)

    task = asyncio.create_task(_flip_shortly())
    try:
        _status, events = await read_sse(client.app, "/api/events", stop_events={"generation.queue"}, timeout=10.0)
    finally:
        await task
    payload = json.loads([d for e, d in events if e == "generation.queue"][0])
    assert payload["vram_pressure"] is True and payload["paused"] is True
    await mgr._set_pressure(False)


async def test_stuck_listener_publishes_queue_when_last_part_fails(client):
    db = client.app.state.db
    sched = client.app.state.scheduler
    await _seed_doc(db, "a", n_chunks=2)
    # States first, then queue: queued first, the live scheduler starts on
    # the pending parts (no engine here), and its failed attempts put them
    # back to `pending` under the test, so the book never reads as settled.
    await _mark_ready(db, "a", "chunk-00000")
    await _fail(db, "a", "chunk-00001")
    await client.post("/api/generation/queue", json={"doc_id": "a"})
    seen: list[str] = []

    async def cb(doc_id: str) -> None:
        seen.append(doc_id)

    sched.add_stuck_listener(cb)
    await sched._notify_doc_stuck_if_settled("a", "kokoro", "af_heart")
    assert seen == ["a"]


async def test_summary_reused_while_book_unchanged(client, monkeypatch):
    """`synthesis_summary` (one per queued book on every queue read) is
    remembered while the book's chunk list, audio folder and per-state row
    counts are unchanged, and computed afresh when any of them changes."""
    import os
    import time
    from collections import OrderedDict

    monkeypatch.setattr(audio_store, "_SUMMARY_CACHE", OrderedDict())
    db = client.app.state.db
    await _seed_doc(db, "doc-sum", n_chunks=4)
    await _mark_ready(db, "doc-sum", "chunk-00000")

    def age_folder() -> None:
        d = audio_store.chunk_audio_dir("doc-sum", "kokoro", "af_heart", 1.0)
        old = time.time() - 10
        os.utime(d, (old, old))

    computed = []
    real = audio_store._bulk_file_status
    monkeypatch.setattr(audio_store, "_bulk_file_status", lambda *a: computed.append(1) or real(*a))

    async def summary():
        return await audio_store.synthesis_summary(db, "doc-sum", "kokoro", "af_heart")

    # Folder just written: computed every time, not remembered.
    await summary()
    await summary()
    assert len(computed) == 2

    age_folder()
    first = await summary()
    assert first["counts"]["ready"] == 1 and first["total"] == 4
    assert await summary() == first
    assert len(computed) == 3

    # A row changing state (no file change) is seen.
    await audio_store.set_status(db, "doc-sum", "chunk-00001", "kokoro", "af_heart", 1.0, "failed")
    assert (await summary())["counts"]["failed"] == 1
    assert len(computed) == 4

    # New audio (the folder changes) is seen.
    age_folder()
    await summary()
    await _mark_ready(db, "doc-sum", "chunk-00002")
    assert (await summary())["counts"]["ready"] == 2


async def test_a_queued_book_says_that_its_voice_does_not_run(client):
    db, engines = client.app.state.db, client.app.state.engines
    client.app.state.scheduler.set_downloads_paused(True)  # nothing is made meanwhile
    await _seed_doc(db, "doc-1")
    await client.post("/api/generation/queue", json={"doc_id": "doc-1"})

    async def waits() -> bool:
        return (await client.get("/api/generation")).json()["items"][0]["waits_for_voice"]

    status = await engines.get_status("kokoro")
    engines._cache["kokoro"] = {**status, "availability": "ready"}
    assert not await waits()
    engines._cache["kokoro"] = {**status, "availability": "unreachable"}
    assert await waits()
    for i in range(3):  # what gave up waits for the user, not for the voice
        await audio_store.set_status(db, "doc-1", f"chunk-{i:05d}", "kokoro", "af_heart", 1.0, "failed")
    assert not await waits()
