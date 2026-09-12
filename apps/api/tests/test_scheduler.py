"""`services/scheduler.py`: derived-queue ordering (explicit priority >
forward-fill from position > everything else; skippable-and-skipped chunks
deprioritized to the very end), retargeting on settings/priority changes,
pause/resume, and one full `_run_job` pass against a `FakeEngine` to check
the DB/file/event side effects end to end.

Exercises `_next_job`/`_run_job` directly (not the perpetual per-engine
worker loop) — that's the actual queue-building/execution logic the plan's
"derived queue" describes, and testing it directly avoids needing to spin
up and tear down a live `asyncio.Task` per case.
"""

from __future__ import annotations

import asyncio
import json

from app.config import EngineConfig, get_docs_dir
from app.db import open_db
from app.services import audio_store
from app.services.engines import EngineManager
from app.services.events import EventBus
from app.services.scheduler import Scheduler
from tests.fake_engine import FakeEngine, make_transport


def make_chunk(index: int, *, block_id: str = "b0", text: str | None = None) -> dict:
    text = text if text is not None else f"Hello there friend number {index}"
    return {
        "id": f"chunk-{index:05d}",
        "index": index,
        "chapter_id": "ch-0",
        "block_id": block_id,
        "sentence_ids": [f"{block_id}:s{index}"],
        "char_start": 0,
        "char_end": len(text),
        "text": text,
        "normalized_text": text,
        "text_hash": f"hash-{index}",
        "gap_before_ms": 0,
        "is_heading": False,
    }


def write_doc_files(doc_id: str, chunks: list[dict], blocks: list[dict] | None = None) -> None:
    doc_dir = get_docs_dir() / doc_id
    doc_dir.mkdir(parents=True, exist_ok=True)
    (doc_dir / "chunks.json").write_text(json.dumps(chunks))
    (doc_dir / "text.json").write_text(
        json.dumps({"title": "t", "page_count": 1, "chapters": [], "blocks": blocks or []})
    )


async def insert_doc(
    db, doc_id, engine_id, voice_id, *, speed=1.0, position_sentence_id=None, skip_footnotes=False
):
    await db.execute(
        "INSERT INTO documents (id, title, filename, status, created_at, engine_id, voice_id, speed, "
        "skip_footnotes, position_sentence_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (doc_id, "t", "f.pdf", "ready", "now", engine_id, voice_id, speed, int(skip_footnotes), position_sentence_id),
    )
    await db.commit()


async def make_scheduler(tmp_path, engines: list[FakeEngine]):
    db = await open_db(tmp_path / "test.sqlite")
    bus = EventBus()
    configs = [
        EngineConfig(id=e.engine_id, display_name=e.engine_id, url=e.base_url, coresident=e.coresident)
        for e in engines
    ]
    mgr = EngineManager(bus, configs, transport=make_transport(engines))
    sched = Scheduler(db, bus, mgr)
    return db, bus, mgr, sched


async def test_priority_then_forward_fill_then_rest(data_dir, tmp_path):
    chunks = [make_chunk(i) for i in range(5)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", position_sentence_id="b0:s2")
        sched.touch("doc-1")
        # Set priority state directly rather than via `sched.priority()`:
        # that also calls `retarget()`, which spins up a real per-engine
        # worker task — fine at runtime, but it would race this test's own
        # direct `_next_job` calls against the same FakeEngine/DB. The
        # priority() -> retarget() wiring itself is covered separately.
        sched._priority["doc-1"] = ["chunk-00004"]

        reserved: set = set()
        order = []
        for _ in range(5):
            job = await sched._next_job("kokoro", reserved)
            assert job is not None
            order.append(job["chunk"]["id"])
            reserved.add(job["key"])

        # explicit priority first, then forward-from-position (2, 3)
        # nearest first, then the rest (0, 1) in the deterministic order
        # the implementation uses for background fill.
        assert order[0] == "chunk-00004"
        assert order[1] == "chunk-00002"
        assert order[2] == "chunk-00003"
        assert set(order[3:]) == {"chunk-00000", "chunk-00001"}

        # every chunk was reserved -> nothing left to schedule.
        assert await sched._next_job("kokoro", reserved) is None
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_skippable_and_currently_skipped_chunk_deprioritized_to_end(data_dir, tmp_path):
    footnote_chunk = make_chunk(0, block_id="footnote-block")
    body_chunk = make_chunk(1, block_id="body-block")
    blocks = [{"id": "footnote-block", "kind": "footnote"}, {"id": "body-block", "kind": "text"}]
    write_doc_files("doc-1", [footnote_chunk, body_chunk], blocks=blocks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", skip_footnotes=True)
        sched.touch("doc-1")

        job = await sched._next_job("kokoro", set())
        # the footnote chunk has the lower index but skip_footnotes=True ->
        # deprioritized to the end, not excluded.
        assert job["chunk"]["id"] == body_chunk["id"]

        job2 = await sched._next_job("kokoro", {job["key"]})
        assert job2["chunk"]["id"] == footnote_chunk["id"]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_touch_ranks_the_recently_active_doc_above_others(data_dir, tmp_path):
    chunk_a = make_chunk(0, block_id="a")
    chunk_b = make_chunk(0, block_id="b")
    write_doc_files("doc-a", [chunk_a])
    write_doc_files("doc-b", [chunk_b])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1")
        await insert_doc(db, "doc-b", "kokoro", "v1")

        sched.touch("doc-b")
        job = await sched._next_job("kokoro", set())
        assert job["doc"]["id"] == "doc-b"

        sched.touch("doc-a")  # simulates PATCH settings / priority on doc-a
        job = await sched._next_job("kokoro", set())
        assert job["doc"]["id"] == "doc-a"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_paused_doc_is_skipped_until_resumed(data_dir, tmp_path):
    chunks = [make_chunk(0)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.pause("doc-1")
        assert await sched._next_job("kokoro", set()) is None

        # `sched._paused.discard(...)` directly rather than `resume()`,
        # which also calls `retarget()` (spins up a real worker task) —
        # see the comment in test_priority_then_forward_fill_then_rest.
        sched._paused.discard("doc-1")
        job = await sched._next_job("kokoro", set())
        assert job is not None
        assert job["chunk"]["id"] == chunks[0]["id"]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_run_job_writes_audio_updates_db_and_publishes_chunk_ready(data_dir, tmp_path):
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native")
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        sub = await bus.subscribe("doc:doc-1")
        job = await sched._next_job("kokoro", set())
        assert job is not None
        await sched._run_job("kokoro", job, set())

        assert kokoro.synth_calls, "engine's /synthesize was never called"
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "ready"
        assert audio_store.status(chunk, "doc-1", "kokoro", "v1", 1.0) == "ready"

        event, data = await sub.queue.get()
        assert event == "chunk.ready"
        payload = json.loads(data) if isinstance(data, str) else data
        assert payload["chunk_id"] == chunk["id"]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_run_job_marks_failed_after_max_attempts(data_dir, tmp_path):
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, fail_synthesize=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")
        sub = await bus.subscribe("doc:doc-1")

        for _ in range(3):
            job = await sched._next_job("kokoro", set())
            assert job is not None
            await sched._run_job("kokoro", job, set())

        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "failed"
        assert row["attempts"] == 3
        # no more jobs to schedule for a permanently-failed chunk
        assert await sched._next_job("kokoro", set()) is None

        saw_failed = False
        while not sub.queue.empty():
            event, _ = sub.queue.get_nowait()
            if event == "chunk.failed":
                saw_failed = True
        assert saw_failed
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_priority_pause_resume_public_api_updates_state_and_retargets(data_dir, tmp_path):
    """The public `priority`/`pause`/`resume` wrappers (used by
    `routers/audio.py`): correct state mutation plus `retarget()` actually
    spinning up a worker task for the doc's engine."""
    chunks = [make_chunk(0)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")

        sched.pause("doc-1")
        assert "doc-1" in sched._paused

        sched.priority("doc-1", ["chunk-00000"])
        assert sched._priority["doc-1"] == ["chunk-00000"]
        assert sched._active_order[0] == "doc-1"  # priority() also touch()es

        sched.resume("doc-1")
        assert "doc-1" not in sched._paused

        # retarget() is fire-and-forget (asyncio.ensure_future) and does a
        # real DB round-trip before creating the engine's worker task, so
        # give it a moment rather than just one event-loop tick.
        for _ in range(50):
            if "kokoro" in sched._tasks:
                break
            await asyncio.sleep(0.02)
        assert "kokoro" in sched._tasks
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_run_job_permanent_4xx_fails_immediately_without_wasting_attempts(data_dir, tmp_path):
    """A chunk whose normalized_text grew past max_chars after number/
    abbreviation expansion (even though its source text fit) gets a 400
    from /synthesize every time — retrying identical input can't help, so
    this should fail on the very first attempt, not burn MAX_ATTEMPTS."""
    import httpx

    class Rejecting400Engine(FakeEngine):
        def handle(self, request):
            if request.url.path == "/synthesize":
                return httpx.Response(400, json={"detail": "text exceeds max_chars"})
            return super().handle(request)

    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = Rejecting400Engine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        job = await sched._next_job("kokoro", set())
        assert job is not None
        await sched._run_job("kokoro", job, set())

        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "failed"
        assert row["attempts"] == 3  # recorded as exhausted even though only 1 real call was made
        assert await sched._next_job("kokoro", set()) is None
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()
