"""`services/scheduler/`: derived-queue ordering (explicit priority >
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
import time
import json

import httpx
import pytest

from app.config import EngineConfig, get_docs_dir
from app.db import open_db
from app.services import audio_store
from app.services import scheduler as scheduler_mod
from app.services.engines import EngineManager
from app.services.events import EventBus
from app.services.vram import VramUsage
from app.services.scheduler import MAX_ATTEMPTS, Scheduler, reclassify_stale_degraded_chunks
from tests.fake_engine import FakeEngine, make_transport
from tests.dbwrite import write
from tests.test_vram import FakeVramReader


def make_chunk(
    index: int, *, block_id: str = "b0", text: str | None = None, normalized_text: str | None = None
) -> dict:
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
        "normalized_text": normalized_text if normalized_text is not None else text,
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
    db,
    doc_id,
    engine_id,
    voice_id,
    *,
    speed=1.0,
    position_sentence_id=None,
    skip_footnotes=False,
    skip_front_matter=False,
    # These tests are about queue ordering, so docs default to "eligible"
    # (opted into background synthesis). The play/pause gating itself is
    # covered by the `test_gating_*` tests below.
    background_synthesis=True,
    # `queue_position` -- unlike every other kwarg here, `None` (the
    # default) is written as-is (NULL), not resolved to some fallback --
    # most single-doc tests never care about cross-doc ranking, so leaving
    # it NULL matches what a raw `INSERT` (bypassing `services/
    # generation.py`, the only code that normally maintains this column)
    # would produce anyway. Tests that DO care about `Scheduler.
    # _doc_rank_key`'s queue ordering set this explicitly per doc instead
    # of relying on `touch()`, which (since the M11 generation-queue
    # ranking change) only breaks ties among *playing* docs now -- see
    # `test_queued_docs_ranked_by_queue_position_not_touch` below.
    queue_position=None,
    # Per-book audio mode (ADR 0033). Defaults to 'full' (uncapped), which is
    # what these tests were written against; 'stream'/'save' cap the doc's
    # lookahead.
    audio_mode="full",
):
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at, engine_id, voice_id, speed, "
        "skip_footnotes, skip_front_matter, position_sentence_id, background_synthesis, queue_position, "
        "audio_mode) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            doc_id,
            "t",
            "f.pdf",
            "ready",
            "now",
            engine_id,
            voice_id,
            speed,
            int(skip_footnotes),
            int(skip_front_matter),
            position_sentence_id,
            int(background_synthesis),
            queue_position,
            audio_mode,
        ),
    )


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


async def test_credit_chunk_follows_global_skip_credits_setting(data_dir, tmp_path):
    credit_chunk = make_chunk(0, block_id="credit-block")
    body_chunk = make_chunk(1, block_id="body-block")
    blocks = [{"id": "credit-block", "kind": "credit"}, {"id": "body-block", "kind": "text"}]
    write_doc_files("doc-1", [credit_chunk, body_chunk], blocks=blocks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")
        # Default (on): the credit is deprioritized behind the body chunk.
        job = await sched._next_job("kokoro", set())
        assert job["chunk"]["id"] == body_chunk["id"]
        # Off: normal index order, credit first.
        sched.set_skip_credits(False)
        job = await sched._next_job("kokoro", set())
        assert job["chunk"]["id"] == credit_chunk["id"]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_metadata_chunk_gated_by_skip_front_matter_not_skip_footnotes(data_dir, tmp_path):
    """`metadata` blocks (front matter: copyright page, bylines...) are
    gated by their own `skip_front_matter` toggle -- NOT `skip_footnotes`,
    despite both being deprioritized the same way in the queue. See
    `Scheduler._is_skipped`."""
    metadata_chunk = make_chunk(0, block_id="metadata-block")
    body_chunk = make_chunk(1, block_id="body-block")
    blocks = [{"id": "metadata-block", "kind": "metadata"}, {"id": "body-block", "kind": "text"}]
    write_doc_files("doc-1", [metadata_chunk, body_chunk], blocks=blocks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        # skip_footnotes=True alone must NOT deprioritize the metadata
        # chunk -- only skip_front_matter does.
        await insert_doc(db, "doc-1", "kokoro", "v1", skip_footnotes=True, skip_front_matter=False)
        sched.touch("doc-1")
        job = await sched._next_job("kokoro", set())
        assert job["chunk"]["id"] == metadata_chunk["id"]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()

    metadata_chunk2 = make_chunk(0, block_id="metadata-block")
    body_chunk2 = make_chunk(1, block_id="body-block")
    write_doc_files("doc-2", [metadata_chunk2, body_chunk2], blocks=blocks)
    kokoro2 = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    # A distinct subdirectory -- NOT `tmp_path` again -- for this second
    # scheduler's own `test.sqlite`: reusing the same path here used to
    # merely leave doc-1's already-`background_synthesis=1` row sitting
    # unused alongside doc-2's in the same DB file, harmless back when
    # `_active_order`/`touch()` alone decided doc rank (whichever doc was
    # touched always won, leaked row or not). Now that queued docs rank by
    # `queue_position` (both NULL here -> tied, broken by insertion order)
    # instead, that leaked doc-1 row would silently win the tie and this
    # test would end up asserting against the wrong document's chunks.
    db2, bus2, mgr2, sched2 = await make_scheduler(tmp_path / "second", [kokoro2])
    try:
        await insert_doc(db2, "doc-2", "kokoro", "v1", skip_footnotes=False, skip_front_matter=True)
        sched2.touch("doc-2")
        job = await sched2._next_job("kokoro", set())
        # metadata chunk has the lower index but skip_front_matter=True ->
        # deprioritized to the end, not excluded.
        assert job["chunk"]["id"] == body_chunk2["id"]
    finally:
        await sched2.stop()
        await mgr2.stop()
        await db2.close()


async def test_touch_ranks_the_recently_played_doc_above_others_among_playing_docs(data_dir, tmp_path):
    """`_active_order`/`touch()` is now ONLY a tiebreak among *playing*
    docs (spec A3.1) -- it used to be the sole ranking signal for every
    eligible doc, playing or not. Mark both docs playing directly (not via
    `resume()`, which also calls `retarget()` -- see the comment on
    `test_priority_then_forward_fill_then_rest`) to exercise that tiebreak
    in isolation; the "queued, not playing" case is
    `test_queued_docs_ranked_by_queue_position_not_touch` below."""
    chunk_a = make_chunk(0, block_id="a")
    chunk_b = make_chunk(0, block_id="b")
    write_doc_files("doc-a", [chunk_a])
    write_doc_files("doc-b", [chunk_b])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", background_synthesis=False)
        await insert_doc(db, "doc-b", "kokoro", "v1", background_synthesis=False)
        sched._playing["doc-a"] = time.monotonic()
        sched._playing["doc-b"] = time.monotonic()

        sched.touch("doc-b")
        job = await sched._next_job("kokoro", set())
        assert job["doc"]["id"] == "doc-b"

        sched.touch("doc-a")  # simulates priority()/resume() touching doc-a
        job = await sched._next_job("kokoro", set())
        assert job["doc"]["id"] == "doc-a"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_queued_docs_ranked_by_queue_position_not_touch(data_dir, tmp_path):
    """The actual A3.1 ranking fix: two docs that are QUEUED (`background_
    synthesis=1`, neither playing) are ordered by `documents.
    queue_position` -- explicit, user-controlled order -- not by
    `_active_order`/`touch()`, even when `touch()` disagrees with it.
    Before this change, `_active_order` (most-recently-*touched*) was the
    only ranking signal for these two docs, so `touch("doc-b")` used to be
    enough to promote it ahead of doc-a; it must have no effect now."""
    chunk_a = make_chunk(0, block_id="a")
    chunk_b = make_chunk(0, block_id="b")
    write_doc_files("doc-a", [chunk_a])
    write_doc_files("doc-b", [chunk_b])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=1)

        # Touching doc-b (e.g. a settings change) must NOT reorder the
        # queue -- only an explicit `services/generation.py::reorder` can.
        sched.touch("doc-b")
        job = await sched._next_job("kokoro", set())
        assert job["doc"]["id"] == "doc-a"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def _two_queued_docs(db):
    await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
    await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=1)


async def test_background_priority_is_ignored(data_dir, tmp_path):
    """The phone's download manager asks for the next chunks of every
    downloading book as `background`; that must not preempt the queue
    (doc-a, position 0), and doc-b's own backlog still gets made."""
    write_doc_files("doc-a", [make_chunk(i, block_id="a") for i in range(3)])
    write_doc_files("doc-b", [make_chunk(i, block_id="b") for i in range(3)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await _two_queued_docs(db)
        sched.priority("doc-b", ["chunk-00002", "chunk-00001"], background=True)
        assert "doc-b" not in sched._priority
        assert await _drain_ids(sched) == [
            "chunk-00000", "chunk-00001", "chunk-00002",  # doc-a
            "chunk-00000", "chunk-00001", "chunk-00002",  # doc-b: nothing skipped
        ]
        # Background priority never marks the doc playing / touched.
        sched.priority("doc-b", ["chunk-00001"], background=True)
        assert not sched.is_playing("doc-b")
        assert "doc-b" not in sched._active_order
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_foreground_priority_preempts_the_queue(data_dir, tmp_path):
    write_doc_files("doc-a", [make_chunk(i, block_id="a") for i in range(2)])
    write_doc_files("doc-b", [make_chunk(i, block_id="b") for i in range(3)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await _two_queued_docs(db)
        sched._priority["doc-b"] = ["chunk-00002"]
        job = await sched._next_job("kokoro", set())
        assert (job["doc"]["id"], job["chunk"]["id"]) == ("doc-b", "chunk-00002")
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_priority_without_background_flag_is_foreground(data_dir, tmp_path):
    write_doc_files("doc-a", [make_chunk(0, block_id="a")])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1")
        sched.priority("doc-a", ["chunk-00000"])
        assert sched._priority["doc-a"] == ["chunk-00000"]
        assert sched.is_playing("doc-a")
        sched.invalidate_doc("doc-a")
        assert "doc-a" not in sched._priority
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()





async def test_playing_doc_outranks_queued_docs(data_dir, tmp_path):
    """A3.1: the doc actually being listened to always outranks the
    queue, however far back its own `queue_position` would otherwise put
    it -- "never let a queue starve what the user is listening to"."""
    chunk_queued = make_chunk(0, block_id="q")
    chunk_playing = make_chunk(0, block_id="p")
    write_doc_files("doc-queued", [chunk_queued])
    write_doc_files("doc-playing", [chunk_playing])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-queued", "kokoro", "v1", queue_position=0)
        # Not queued at all (background_synthesis=False) -- eligible only
        # because it's playing, per `_docs_for_engine`.
        await insert_doc(db, "doc-playing", "kokoro", "v1", background_synthesis=False)
        sched._playing["doc-playing"] = time.monotonic()

        job = await sched._next_job("kokoro", set())
        assert job["doc"]["id"] == "doc-playing"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_queue_drains_one_document_fully_before_the_next_even_its_own_skipped_chunks(
    data_dir, tmp_path
):
    """A3.2's actual bug fix, and the spec's headline regression test:
    with two queued docs, EVERY chunk of the first -- including its own
    skippable-and-currently-skipped ones -- is dispatched before ANY chunk
    of the second. Before this fix, the candidate chain yielded
    `_skipped_candidates` (tier 999) before `_backlog_candidates` (tier
    3) *globally* -- so with several queued docs, the scheduler ground
    through every one of their skipped front matter/footnotes before
    making real progress on any single one, and a doc's own skipped
    chunks could even dispatch before that SAME doc's own plain backlog
    (see doc-1 below: its skipped chunk is deliberately placed so a
    global tier order would put it ahead of doc-2 entirely, which is
    wrong -- "generate this book" means doc-1 finishes first, in full)."""
    # index 0 is a "metadata" (front matter) block, skipped by default;
    # indexes 1-3 are ordinary body chunks.
    front_matter = make_chunk(0, block_id="meta-block")
    doc1_chunks = [front_matter] + [make_chunk(i, block_id="body") for i in range(1, 4)]
    blocks = [{"id": "meta-block", "kind": "metadata"}, {"id": "body", "kind": "text"}]
    write_doc_files("doc-1", doc1_chunks, blocks=blocks)

    doc2_chunks = [make_chunk(i, block_id="doc2-body") for i in range(3)]
    write_doc_files("doc-2", doc2_chunks)

    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", skip_front_matter=True, queue_position=0)
        await insert_doc(db, "doc-2", "kokoro", "v1", queue_position=1)

        reserved: set = set()
        order = []
        for _ in range(7):
            job = await sched._next_job("kokoro", reserved)
            assert job is not None
            order.append((job["doc"]["id"], job["chunk"]["id"]))
            reserved.add(job["key"])

        # doc-1's three non-skipped chunks, then doc-1's own skipped
        # front-matter chunk (still deprioritized within doc-1's own
        # queue, per the module docstring) -- all four BEFORE doc-2 even
        # starts.
        assert order[:4] == [
            ("doc-1", "chunk-00001"),
            ("doc-1", "chunk-00002"),
            ("doc-1", "chunk-00003"),
            ("doc-1", "chunk-00000"),
        ]
        assert order[4:] == [
            ("doc-2", "chunk-00000"),
            ("doc-2", "chunk-00001"),
            ("doc-2", "chunk-00002"),
        ]

        assert await sched._next_job("kokoro", reserved) is None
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
        await insert_doc(db, "doc-1", "kokoro", "v1", background_synthesis=False)
        sched._playing["doc-1"] = time.monotonic()  # "playing", minus resume()'s retarget()
        sched.pause("doc-1")
        assert await sched._next_job("kokoro", set()) is None

        # Mark playing directly rather than via `resume()`, which also
        # calls `retarget()` (spins up a real worker task) — see the
        # comment in test_priority_then_forward_fill_then_rest.
        sched._playing["doc-1"] = time.monotonic()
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


async def test_run_job_synthesizes_only_at_base_speed_whatever_the_doc_speed(data_dir, tmp_path):
    """The player applies a document's speed itself (`element.playbackRate`)
    and only ever fetches 1.0 audio, so a doc set to 3.0x must be scheduled,
    synthesized and stored at 1.0 only -- no per-speed variant (that used to
    be an ffmpeg atempo re-encode per chunk that nothing played)."""
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native")
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", speed=3.0)
        sched.touch("doc-1")

        job = await sched._next_job("kokoro", set())
        assert job is not None
        assert job["speed"] == 1.0
        await sched._run_job("kokoro", job, set())

        assert kokoro.synth_calls
        for _text, _voice, called_speed in kokoro.synth_calls:
            assert called_speed == 1.0

        base_row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert base_row is not None and base_row["status"] == "ready"
        assert audio_store.status(chunk, "doc-1", "kokoro", "v1", 1.0) == "ready"

        assert await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 3.0) is None
        assert not audio_store.chunk_audio_dir("doc-1", "kokoro", "v1", 3.0).exists()

        # Done: nothing left to schedule for this doc.
        assert await sched._next_job("kokoro", set()) is None
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_run_job_honors_engine_meta_degraded(data_dir, tmp_path):
    """Regression test: even when the scheduler's own duration-based
    `_guard_degraded` heuristic sees nothing wrong, the engine's own
    `meta.degraded=True` (e.g. a duration-bounds hit inside the engine container) must still land the
    chunk as `degraded`, not `ready`."""
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine(
        "kokoro", "http://kokoro.test", coresident=True, timing_source="native", force_degraded=True
    )
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        sub = await bus.subscribe("doc:doc-1")
        job = await sched._next_job("kokoro", set())
        assert job is not None
        await sched._run_job("kokoro", job, set())

        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "degraded"

        event, data = await sub.queue.get()
        assert event == "chunk.ready"
        payload = json.loads(data) if isinstance(data, str) else data
        assert payload["chunk_id"] == chunk["id"]
        assert payload["degraded"] is True
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_guard_degraded_bounds_against_normalized_text_not_source(data_dir, tmp_path):
    """Regression test: number/abbreviation expansion can make
    `normalized_text` run several times longer than the source `text`
    (e.g. "$12,345.67" -> "twelve thousand, three hundred and forty-five
    dollars, sixty-seven cents", ~7x longer here). The engine is sent
    `normalized_text`, so the duration guard must bound against it too --
    bounding against the much shorter source text used to flag these
    legitimately-long chunks as false-positive `degraded`."""
    source_text = "$12,345.67"
    normalized_text = "twelve thousand, three hundred and forty-five dollars, sixty-seven cents"
    assert len(normalized_text) > 2 * len(source_text)

    chunk = make_chunk(0, text=source_text, normalized_text=normalized_text)
    write_doc_files("doc-1", [chunk])
    # chars_per_second=20 (default) -> duration_s = len(normalized_text)/20 = 3.6s.
    # Against the *source* text (10 chars), GUARD_MAX_S_PER_CHAR (1/6 s/char)
    # allows only ~1.67s -- old, buggy behavior would flag this degraded.
    # Against normalized_text (72 chars), the allowed range is ~1.2s-12s,
    # comfortably covering 3.6s.
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native")
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        job = await sched._next_job("kokoro", set())
        assert job is not None
        await sched._run_job("kokoro", job, set())

        assert kokoro.synth_calls
        # The engine must have been sent the normalized text, not the source.
        assert kokoro.synth_calls[0][0] == normalized_text

        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "ready"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_reclassify_stale_degraded_chunks_repairs_wrong_text_guard_hits(data_dir, tmp_path):
    """Startup migration regression test: a chunk previously flagged
    `degraded` by the old (buggy) guard -- bounded against the short
    source `text` instead of `normalized_text` -- must flip back to
    `ready` once reclassified against the fixed heuristic. A chunk the
    *engine itself* flagged degraded (`meta.degraded=True`) must stay
    degraded regardless. A chunk that's still legitimately out of bounds
    even against normalized_text must also stay degraded."""
    doc_id = "doc-1"
    source_text = "$12,345.67"
    normalized_text = "twelve thousand, three hundred and forty-five dollars, sixty-seven cents"
    duration_s = len(normalized_text) / 20.0  # comfortably in-bounds vs normalized, out vs source

    chunks = [
        make_chunk(0, text=source_text, normalized_text=normalized_text),  # heuristic-only false positive
        make_chunk(1, text=source_text, normalized_text=normalized_text),  # engine itself said degraded
        make_chunk(2, text="hi", normalized_text="hi"),  # still genuinely out of bounds
        make_chunk(3, text="Yes.", normalized_text="Yes."),  # too short for the engine's own guard once
    ]
    write_doc_files(doc_id, chunks)
    db = await open_db(tmp_path / "test.sqlite")
    try:
        await insert_doc(db, doc_id, "kokoro", "v1")

        cases = [
            ("chunk-00000", duration_s, False),
            ("chunk-00001", duration_s, True),
            ("chunk-00002", 5.0, False),  # 5s for "hi" -- way out of bounds either way
            ("chunk-00003", 0.6, True),
        ]
        for chunk_id, dur, engine_degraded in cases:
            jpath = audio_store.json_path(doc_id, "kokoro", "v1", 1.0, chunk_id)
            jpath.parent.mkdir(parents=True, exist_ok=True)
            jpath.write_text(
                json.dumps(
                    {
                        "chunk_id": chunk_id,
                        "duration_s": dur,
                        "timing_source": "native",
                        "degraded": True,
                        "meta": {"degraded": engine_degraded},
                    }
                )
            )
            await audio_store.set_status(
                db, doc_id, chunk_id, "kokoro", "v1", 1.0, "degraded", duration_s=dur, timing_source="native"
            )

        fixed = await reclassify_stale_degraded_chunks(db)
        assert fixed == 2
        row3 = await audio_store.get_chunk_audio(db, doc_id, "chunk-00003", "kokoro", "v1", 1.0)
        assert row3["status"] == "ready"

        row0 = await audio_store.get_chunk_audio(db, doc_id, "chunk-00000", "kokoro", "v1", 1.0)
        assert row0["status"] == "ready"
        row1 = await audio_store.get_chunk_audio(db, doc_id, "chunk-00001", "kokoro", "v1", 1.0)
        assert row1["status"] == "degraded"
        row2 = await audio_store.get_chunk_audio(db, doc_id, "chunk-00002", "kokoro", "v1", 1.0)
        assert row2["status"] == "degraded"

        # idempotent: running it again finds nothing left to fix.
        assert await reclassify_stale_degraded_chunks(db) == 0
    finally:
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
        assert not sched.is_playing("doc-1")

        sched.priority("doc-1", ["chunk-00000"])
        assert sched._priority["doc-1"] == ["chunk-00000"]
        assert sched._active_order[0] == "doc-1"  # priority() also touch()es
        assert sched.is_playing("doc-1")  # ...and marks it playing

        sched.pause("doc-1")
        sched.resume("doc-1")
        assert sched.is_playing("doc-1")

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


async def test_ready_chunks_are_never_rechecked_once_cached(data_dir, tmp_path, monkeypatch):
    """Regression for the event-loop-blocking bug found on the 771-chunk
    real document: `_next_job` used to call `audio_store.status()` (two
    `Path.exists()` plus, for every already-`ready` chunk, an open()+
    `json.loads()` of its sidecar) for *every* chunk on *every* dispatch
    call — so as a document's ready-chunk count grew, each of the many
    dispatch calls re-verified the whole already-ready prefix from disk
    again, which is O(already-ready-count) per call and O(chunks^2)
    cumulative over a whole synthesis run, entirely on the event loop
    thread with no `await` to yield control.

    `Scheduler._ready_cache` should mean a given (doc, chunk, engine,
    voice, speed) key's `status()` is consulted at most once after it's
    confirmed ready -- proven here by counting real `audio_store.status`
    calls across a 40-chunk synthesis run, then asserting that many more
    dispatch calls once everything is done add *zero* further calls."""
    n = 40
    # Fixed, number-free text for every chunk: `make_chunk`'s default text
    # embeds the chunk index (e.g. "...number 65"), and textpipe's
    # `normalize()` spells out numbers ("65" -> "sixty-five"), which trips
    # `timings.map_words_to_source`'s "normalize(chunk.text) reproduces
    # chunk.normalized_text" assertion since `make_chunk` sets
    # `normalized_text` equal to the raw (unnormalized) `text` -- a
    # pre-existing quirk of the test helper, unrelated to this fix.
    chunks = [make_chunk(i, text="Hello there friend") for i in range(n)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])

    calls: list[str] = []
    real_status = audio_store.status

    def counting_status(chunk, doc_id, engine_id, voice_id, speed):
        calls.append(chunk["id"])
        return real_status(chunk, doc_id, engine_id, voice_id, speed)

    monkeypatch.setattr(audio_store, "status", counting_status)

    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        for _ in range(n):
            job = await sched._next_job("kokoro", set())
            assert job is not None
            await sched._run_job("kokoro", job, set())

        # every chunk is now ready on disk and its key cached.
        assert len(sched._ready_cache) == n
        for c in chunks:
            assert ("doc-1", c["id"], "kokoro", "v1", 1.0) in sched._ready_cache

        calls_after_full_synthesis = len(calls)

        # Simulate many more dispatch calls after the document is fully
        # synthesized -- exactly what happens near the end of a large real
        # document, where `_next_job` is re-invoked on every
        # completed-chunk tick even though nothing is left to schedule.
        for _ in range(50):
            assert await sched._next_job("kokoro", set()) is None

        # None of those extra calls should have gone back to
        # `audio_store.status()` for a chunk already confirmed ready --
        # that's the whole point of the cache. Before the fix, each of
        # these 50 calls would have re-scanned and re-verified all 40
        # already-ready chunks from disk (an extra 2,000 calls here).
        assert len(calls) == calls_after_full_synthesis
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


async def test_delete_document_while_synthesis_in_flight(data_dir, tmp_path):
    """Test that deleting a document while synthesis is in-flight does not
    recreate the directory. The synthesis job should discard its result
    instead of writing it back."""
    import shutil
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, slow_synthesize=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        # Get the next job to synthesize
        job = await sched._next_job("kokoro", set())
        assert job is not None

        # Start the job in a background task so we can delete mid-synthesis
        # (FakeEngine.slow_synthesize makes synthesize take ~200ms, giving us
        # time to call stop_document before it completes)
        reserved: set = set()
        reserved.add(job["key"])
        run_task = asyncio.create_task(sched._run_job("kokoro", job, reserved))

        # Give the synthesis a moment to start
        await asyncio.sleep(0.05)

        # Now delete the document while synthesis is in-flight
        # (this mimics the delete handler in routers/documents.py)
        sched.stop_document("doc-1")
        doc_dir = get_docs_dir() / "doc-1"
        shutil.rmtree(doc_dir, ignore_errors=True)

        # Wait for the job to finish
        await run_task

        # Assert the directory was NOT recreated by the synthesis job
        assert not doc_dir.exists(), f"document directory should not have been recreated, but {doc_dir} still exists"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_delete_document_after_engine_call_before_write(data_dir, tmp_path, monkeypatch):
    """Test that deleting a document after the engine call but before the write
    does not recreate the directory. This tests the post-engine re-check in _run_job."""
    import shutil
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        job = await sched._next_job("kokoro", set())
        assert job is not None

        # Monkeypatch audio_store.write to call stop_document before proceeding
        real_write = audio_store.write
        write_called = {"count": 0}

        async def intercepting_write(*args, **kwargs):
            write_called["count"] += 1
            # On first call, stop the document before proceeding with write
            if write_called["count"] == 1:
                sched.stop_document("doc-1")
                doc_dir = get_docs_dir() / "doc-1"
                shutil.rmtree(doc_dir, ignore_errors=True)
            return await real_write(*args, **kwargs)

        monkeypatch.setattr(audio_store, "write", intercepting_write)

        reserved: set = set()
        reserved.add(job["key"])
        await sched._run_job("kokoro", job, reserved)

        # Assert the directory was NOT recreated by the write
        doc_dir = get_docs_dir() / "doc-1"
        assert not doc_dir.exists(), f"document directory should not have been recreated, but {doc_dir} still exists"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_engine_unreachable_never_permanently_fails_a_chunk(data_dir, tmp_path):
    """Repeated connection errors (DNS failure / connection refused — the
    live bug: `[Errno -3] Temporary failure in name resolution` after
    `docker compose stop engine-kokoro`) must never burn MAX_ATTEMPTS
    into a permanent 410 the way a bad-input 4xx does: the chunk's input
    was never the problem, only the container being down. It should stay
    `pending` (tagged transient) no matter how many times it's retried, and
    the engine's dispatch queue should record a backoff instead of being
    hammered every attempt."""
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    kokoro.set_unreachable(True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        for _ in range(5):  # more than MAX_ATTEMPTS
            job = await sched._next_job("kokoro", set())
            assert job is not None
            await sched._run_job("kokoro", job, set())

        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "pending"
        assert row["error"].startswith("[transient] ")
        assert "kokoro" in sched._engine_backoff_until
        # never excluded from _next_job the way a real `failed` row would be
        assert await sched._next_job("kokoro", set()) is not None
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_chunk_reissued_and_synthesized_once_engine_recovers(data_dir, tmp_path):
    """Once `EngineManager` reports the engine reachable again, a chunk
    that was stuck `pending` (transient, engine-unreachable) must be
    re-dispatched and land `ready` — no page reload / manual intervention
    required, and the engine's backoff must clear immediately rather than
    waiting out its remaining delay."""
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    kokoro.set_unreachable(True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        job = await sched._next_job("kokoro", set())
        assert job is not None
        await sched._run_job("kokoro", job, set())
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "pending"
        assert "kokoro" in sched._engine_backoff_until

        # The container comes back up.
        kokoro.set_unreachable(False)
        status = await mgr._refresh(mgr.configs["kokoro"])
        assert status["availability"] in ("idle", "ready")
        # `EngineManager`'s recovery listener (`reset_failed_for_engine`) is
        # fire-and-forget (`asyncio.ensure_future`) — give it a moment.
        for _ in range(50):
            if "kokoro" not in sched._engine_backoff_until:
                break
            await asyncio.sleep(0.02)
        assert "kokoro" not in sched._engine_backoff_until

        job2 = await sched._next_job("kokoro", set())
        assert job2 is not None
        await sched._run_job("kokoro", job2, set())
        row2 = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row2["status"] == "ready"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_run_job_repeated_5xx_marks_failed_as_transient_and_backs_off(data_dir, tmp_path, monkeypatch):
    """A *reachable* engine that keeps 500ing (as opposed to being
    unreachable) still counts against MAX_ATTEMPTS and can end up `failed`
    — but tagged transient, so it heals the same way once the engine
    recovers (see `reset_failed_for_engine`), and it still backs the
    engine's queue off in the meantime."""
    import httpx
    import app.services.engines as engines_mod

    monkeypatch.setattr(engines_mod, "SYNTH_BACKOFF_S", 0.01)

    class Failing500Engine(FakeEngine):
        def handle(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/synthesize":
                return httpx.Response(500, json={"detail": "boom"})
            return super().handle(request)

    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = Failing500Engine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        for _ in range(3):
            job = await sched._next_job("kokoro", set())
            assert job is not None
            await sched._run_job("kokoro", job, set())

        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "failed"
        assert row["error"].startswith("[transient] ")
        assert "kokoro" in sched._engine_backoff_until

        # Engine recovers -> `reset_failed_for_engine` re-queues it.
        await sched.reset_failed_for_engine("kokoro")
        row2 = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row2["status"] == "pending"
        assert row2["attempts"] == 0
        assert row2["error"] is None
        assert "kokoro" not in sched._engine_backoff_until
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_reset_failed_for_engine_leaves_permanent_4xx_failures_alone(data_dir, tmp_path):
    """`reset_failed_for_engine` must only resurrect chunks tagged
    transient — a permanent (untagged) 4xx-input failure must stay
    `failed`, since retrying identical input against a fixed engine can't
    succeed just because the engine came back up."""
    from app.services.scheduler import TRANSIENT_ERROR_PREFIX

    chunk_transient = make_chunk(0, block_id="a")
    chunk_permanent = make_chunk(1, block_id="b")
    write_doc_files("doc-1", [chunk_transient, chunk_permanent])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        await audio_store.set_status(
            db, "doc-1", chunk_transient["id"], "kokoro", "v1", 1.0, "failed",
            error=f"{TRANSIENT_ERROR_PREFIX}engine 500", attempts=3,
        )
        await audio_store.set_status(
            db, "doc-1", chunk_permanent["id"], "kokoro", "v1", 1.0, "failed",
            error="text exceeds max_chars", attempts=3,
        )

        await sched.reset_failed_for_engine("kokoro")

        row_t = await audio_store.get_chunk_audio(db, "doc-1", chunk_transient["id"], "kokoro", "v1", 1.0)
        assert row_t["status"] == "pending"
        assert row_t["attempts"] == 0
        assert row_t["error"] is None

        row_p = await audio_store.get_chunk_audio(db, "doc-1", chunk_permanent["id"], "kokoro", "v1", 1.0)
        assert row_p["status"] == "failed"  # untouched
        assert row_p["attempts"] == 3
        assert row_p["error"] == "text exceeds max_chars"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_chunk_rearmed_and_resynthesized_with_no_health_transition(data_dir, tmp_path, monkeypatch):
    """Regression for the bug `_maybe_rearm_transient_failures` exists to
    fix: `reset_failed_for_engine` only fires on a `/health`-derived
    unreachable/error -> reachable transition. If `/health` stays fine
    the whole time and only `/synthesize` keeps 500ing, a chunk exhausts
    MAX_ATTEMPTS into `failed`+transient and that listener never fires —
    without the idle-poll re-arm, it would sit there forever. Delays are
    monkeypatched tiny so this runs in well under a second."""
    import app.services.scheduler as scheduler_mod

    monkeypatch.setattr(scheduler_mod, "REARM_BASE_DELAY_S", 0.02)
    monkeypatch.setattr(scheduler_mod, "REARM_CAP_DELAY_S", 0.04)
    monkeypatch.setattr(scheduler_mod, "ENGINE_BACKOFF_BASE_S", 0.01)
    monkeypatch.setattr(scheduler_mod, "ENGINE_BACKOFF_CAP_S", 0.02)

    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, fail_synthesize=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        for _ in range(3):  # MAX_ATTEMPTS
            job = await sched._next_job("kokoro", set())
            assert job is not None
            await sched._run_job("kokoro", job, set())

        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "failed"
        assert row["error"].startswith("[transient] ")

        # `/health` never went unreachable/error -- confirm the engine
        # still reads reachable, so `reset_failed_for_engine` genuinely
        # never fires here.
        status = mgr.get_cached("kokoro")
        assert status is not None and status["availability"] not in ("unreachable", "error")

        kokoro.fail_synthesize = False  # the engine is "fixed"

        # First call (once backoff clears) only schedules the re-arm
        # delay -- nothing due yet.
        await asyncio.sleep(0.05)
        assert await sched._maybe_rearm_transient_failures("kokoro") is False
        row_still_failed = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row_still_failed["status"] == "failed"

        # Second call, once the scheduled delay has elapsed, actually
        # re-arms it.
        await asyncio.sleep(0.08)
        assert await sched._maybe_rearm_transient_failures("kokoro") is True
        row2 = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row2["status"] == "pending"
        assert row2["attempts"] == 0
        assert row2["error"] is None

        job2 = await sched._next_job("kokoro", set())
        assert job2 is not None
        await sched._run_job("kokoro", job2, set())
        row3 = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row3["status"] == "ready"
        # A chunk that landed ready has its re-arm round count cleared.
        key = ("doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert key not in sched._rearm_rounds
        assert key not in sched._rearm_next_at
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_chunk_permanently_fails_after_max_rearm_rounds(data_dir, tmp_path, monkeypatch):
    """If the engine's `/synthesize` never actually recovers, the chunk
    must not be re-armed forever: after `MAX_REARM_ROUNDS` re-arms that
    each burned MAX_ATTEMPTS again, the next idle-poll pass strips the
    `[transient]` tag so `routers/audio.py` treats it as a genuinely
    permanent failure (410) instead of telling the client to keep
    polling."""
    import app.services.scheduler as scheduler_mod
    from app.services.scheduler import MAX_REARM_ROUNDS, TRANSIENT_ERROR_PREFIX

    monkeypatch.setattr(scheduler_mod, "REARM_BASE_DELAY_S", 0.02)
    monkeypatch.setattr(scheduler_mod, "REARM_CAP_DELAY_S", 0.04)
    monkeypatch.setattr(scheduler_mod, "ENGINE_BACKOFF_BASE_S", 0.01)
    monkeypatch.setattr(scheduler_mod, "ENGINE_BACKOFF_CAP_S", 0.02)

    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, fail_synthesize=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        for _ in range(3):
            job = await sched._next_job("kokoro", set())
            assert job is not None
            await sched._run_job("kokoro", job, set())
        # Prime the engine cache as reachable (a real `_run_job` call
        # already does this via `EngineManager.acquire`, but be explicit).
        assert mgr.get_cached("kokoro")["availability"] not in ("unreachable", "error")

        key = ("doc-1", chunk["id"], "kokoro", "v1", 1.0)
        for _ in range(MAX_REARM_ROUNDS):
            await asyncio.sleep(0.08)  # let dispatch backoff clear
            await sched._maybe_rearm_transient_failures("kokoro")  # schedules
            await asyncio.sleep(0.08)
            assert await sched._maybe_rearm_transient_failures("kokoro") is True  # re-arms

            for _ in range(3):
                job = await sched._next_job("kokoro", set())
                assert job is not None
                await sched._run_job("kokoro", job, set())

            row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
            assert row["status"] == "failed"
            assert row["error"].startswith(TRANSIENT_ERROR_PREFIX)

        assert sched._rearm_rounds[key] == MAX_REARM_ROUNDS

        # One more pass: the round budget is spent, so this gives up for
        # good instead of scheduling yet another re-arm.
        await asyncio.sleep(0.08)
        assert await sched._maybe_rearm_transient_failures("kokoro") is False
        row_final = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row_final["status"] == "failed"
        assert not row_final["error"].startswith(TRANSIENT_ERROR_PREFIX)
        assert key not in sched._rearm_rounds
        assert key not in sched._rearm_next_at
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_reset_failed_for_engine_also_clears_rearm_bookkeeping(data_dir, tmp_path, monkeypatch):
    """The health-transition recovery path (`reset_failed_for_engine`) and
    the idle-poll one (`_maybe_rearm_transient_failures`) both resurrect
    the same kind of row; a chunk resurrected via the health path must
    have its re-arm round count cleared too; so if it fails again later
    it gets the full `MAX_REARM_ROUNDS` budget again, not whatever it had
    left over from before."""
    import app.services.scheduler as scheduler_mod

    monkeypatch.setattr(scheduler_mod, "REARM_BASE_DELAY_S", 0.02)
    monkeypatch.setattr(scheduler_mod, "REARM_CAP_DELAY_S", 0.04)
    monkeypatch.setattr(scheduler_mod, "ENGINE_BACKOFF_BASE_S", 0.01)
    monkeypatch.setattr(scheduler_mod, "ENGINE_BACKOFF_CAP_S", 0.02)

    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, fail_synthesize=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        for _ in range(3):
            job = await sched._next_job("kokoro", set())
            assert job is not None
            await sched._run_job("kokoro", job, set())

        # Spend one re-arm round so there's bookkeeping to clear.
        await asyncio.sleep(0.08)
        await sched._maybe_rearm_transient_failures("kokoro")
        await asyncio.sleep(0.08)
        assert await sched._maybe_rearm_transient_failures("kokoro") is True

        key = ("doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert sched._rearm_rounds.get(key) == 1

        for _ in range(3):
            job = await sched._next_job("kokoro", set())
            assert job is not None
            await sched._run_job("kokoro", job, set())
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "failed"
        assert key in sched._rearm_rounds

        # Health-based recovery: as if `EngineManager` had just observed
        # kokoro come back from unreachable/error.
        await sched.reset_failed_for_engine("kokoro")

        row2 = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row2["status"] == "pending"
        assert key not in sched._rearm_rounds
        assert key not in sched._rearm_next_at
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_ready_cache_invalidated_on_missing_files(data_dir, tmp_path):
    """Test that when cached-ready chunk files are deleted, the scheduler
    re-synthesizes them on the next priority request."""
    import shutil
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        # First synthesis: populate the cache
        job = await sched._next_job("kokoro", set())
        assert job is not None
        await sched._run_job("kokoro", job, set())

        # Verify the chunk is cached as ready
        key = ("doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert key in sched._ready_cache

        # Delete the audio files but keep the doc dir
        audio_dir = get_docs_dir() / "doc-1" / "audio"
        if audio_dir.exists():
            shutil.rmtree(audio_dir, ignore_errors=True)

        # Invalidate the chunk from cache (simulating the audio router's 404 response)
        sched.forget_chunk("doc-1", chunk["id"])

        # The chunk should no longer be in the cache
        assert key not in sched._ready_cache

        # Request the chunk again via priority - should trigger re-synthesis
        sched.priority("doc-1", [chunk["id"]])

        # The next _next_job should now return this chunk again (since it's not ready anymore)
        job2 = await sched._next_job("kokoro", set())
        assert job2 is not None
        assert job2["chunk"]["id"] == chunk["id"]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


def _lookahead_units(monkeypatch) -> None:
    """Shrinks the stream/save lookahead to whole test chunks: every
    `_lookahead_chunk` is 30 characters = 30 "seconds" here, so the buffer
    is 4 chunks and the refill threshold 2."""
    import app.services.scheduler as scheduler_mod

    monkeypatch.setattr(scheduler_mod, "ESTIMATED_CHARS_PER_S", 1.0)
    monkeypatch.setattr(scheduler_mod, "LOOKAHEAD_BUFFER_S", 120.0)
    monkeypatch.setattr(scheduler_mod, "LOOKAHEAD_REFILL_BELOW_S", 60.0)


def _lookahead_chunk(index: int, *, block_id: str = "b0") -> dict:
    return make_chunk(index, block_id=block_id, text="x" * 30)


async def _drain_ids(sched: Scheduler, reserved: set | None = None, limit: int = 20) -> list[str]:
    reserved = set() if reserved is None else reserved
    order = []
    for _ in range(limit):
        job = await sched._next_job("kokoro", reserved)
        if job is None:
            break
        order.append(job["chunk"]["id"])
        reserved.add(job["key"])
    return order


def _mark_ready(sched: Scheduler, doc_id: str, indexes) -> None:
    # The memo self-heals against the disk (`QueueSelector.cached_ready`), so a
    # "ready" entry needs an audio file to survive.
    for i in indexes:
        opus = audio_store.opus_path(doc_id, "kokoro", "v1", 1.0, f"chunk-{i:05d}")
        opus.parent.mkdir(parents=True, exist_ok=True)
        opus.touch()
        sched._ready_cache.add((doc_id, f"chunk-{i:05d}", "kokoro", "v1", 1.0))


async def test_save_lookahead_fills_a_buffer_for_the_playing_doc_only(data_dir, tmp_path, monkeypatch):
    """A 'save' book: only the actively-*playing* one gets forward-fill,
    and only `LOOKAHEAD_BUFFER_S` worth of it past the reading position --
    a second, not-playing 'save' document gets nothing at all."""
    _lookahead_units(monkeypatch)
    write_doc_files("doc-active", [_lookahead_chunk(i) for i in range(20)])
    write_doc_files("doc-bg", [_lookahead_chunk(i, block_id="bg") for i in range(5)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(
            db, "doc-active", "kokoro", "v1", position_sentence_id="b0:s3", background_synthesis=False, audio_mode="save")
        await insert_doc(db, "doc-bg", "kokoro", "v1", audio_mode="save")
        # Mark playing directly (not via `resume()`, which also calls
        # `retarget()` -- see the comment on
        # `test_priority_then_forward_fill_then_rest`).
        sched._playing["doc-active"] = time.monotonic()


        # 4 chunks (120s) from position 3 -- nothing from doc-bg, nothing
        # behind the position, nothing past the buffer.
        assert await _drain_ids(sched) == ["chunk-00003", "chunk-00004", "chunk-00005", "chunk-00006"]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_save_lookahead_buffer_is_listening_time_at_the_doc_speed(data_dir, tmp_path, monkeypatch):
    """The player speeds 1.0 audio up itself, so at 2x every chunk lasts
    half as long -- the buffer (and refill threshold) count listening
    time, not speech length: 120s at 2x is 8 chunks, not 4."""
    _lookahead_units(monkeypatch)
    write_doc_files("doc-1", [_lookahead_chunk(i) for i in range(20)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(
            db, "doc-1", "kokoro", "v1", speed=2.0, position_sentence_id="b0:s0", background_synthesis=False, audio_mode="save")
        sched._playing["doc-1"] = time.monotonic()

        assert await _drain_ids(sched) == [f"chunk-{i:05d}" for i in range(8)]

        _mark_ready(sched, "doc-1", range(8))  # 120s of listening at 2x: full
        assert await _drain_ids(sched) == []
        await write(db, "UPDATE documents SET position_sentence_id = 'b0:s5' WHERE id = 'doc-1'")
        # 3 chunks left = 45s at 2x: below the 60s threshold -- refill.
        assert await _drain_ids(sched) == [f"chunk-{i:05d}" for i in range(8, 13)]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_save_lookahead_refills_only_below_the_threshold(data_dir, tmp_path, monkeypatch):
    """A full buffer stops forward-fill; it stays stopped while the buffer
    plays down to the refill threshold, then refills all the way back up
    in one burst -- and keeps going through the in-between zone until it
    gets there."""
    _lookahead_units(monkeypatch)
    write_doc_files("doc-1", [_lookahead_chunk(i) for i in range(20)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])

    async def set_position(index: int) -> None:
        await write(db, "UPDATE documents SET position_sentence_id = ? WHERE id = 'doc-1'", (f"b0:s{index}",))

    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", position_sentence_id="b0:s0", background_synthesis=False, audio_mode="save")
        sched._playing["doc-1"] = time.monotonic()

        _mark_ready(sched, "doc-1", range(4))  # 120s buffered: full
        assert await _drain_ids(sched) == []

        await set_position(1)  # 90s left: above the threshold, still idle
        assert await _drain_ids(sched) == []

        await set_position(3)  # 30s left: below it -- refill to 120s from here
        assert await _drain_ids(sched) == ["chunk-00004", "chunk-00005", "chunk-00006"]

        _mark_ready(sched, "doc-1", [4])  # 60s: between the marks, keeps refilling
        assert await _drain_ids(sched) == ["chunk-00005", "chunk-00006"]

        _mark_ready(sched, "doc-1", [5, 6])  # topped up again
        assert await _drain_ids(sched) == []
        await set_position(4)  # 90s: above the threshold, idle again
        assert await _drain_ids(sched) == []
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_save_lookahead_failed_chunk_does_not_pin_the_buffer_empty(data_dir, tmp_path, monkeypatch):
    """A permanently-failed chunk right at the reading position is never
    going to be ready -- it mustn't count as the end of the buffer, or the
    doc would refill forever."""
    _lookahead_units(monkeypatch)
    write_doc_files("doc-1", [_lookahead_chunk(i) for i in range(20)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", position_sentence_id="b0:s0", background_synthesis=False, audio_mode="save")
        sched._playing["doc-1"] = time.monotonic()
        await write(
            db,
            "INSERT INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status, attempts) "
            "VALUES ('doc-1', 'chunk-00000', 'kokoro', 'v1', 1.0, 'failed', 3)"
        )
        _mark_ready(sched, "doc-1", range(1, 5))  # 120s after the failed chunk

        assert await _drain_ids(sched) == []
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_save_lookahead_does_not_forward_fill_a_doc_nobody_is_playing(data_dir, tmp_path, monkeypatch):
    """A 'save' book nobody is playing gets nothing, even if it ranks
    first."""
    _lookahead_units(monkeypatch)
    write_doc_files("doc-bg", [_lookahead_chunk(i) for i in range(5)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-bg", "kokoro", "v1", position_sentence_id="b0:s0", audio_mode="save")
        assert await _drain_ids(sched) == []
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_save_lookahead_honors_explicit_priority_on_background_doc(data_dir, tmp_path):
    """An explicit priority request (e.g. the user seeks into a background
    doc) is still honored for a 'save' book -- only *speculative* synthesis
    is capped."""
    active_chunks = [make_chunk(i) for i in range(3)]
    bg_chunks = [make_chunk(i, block_id="bg") for i in range(3)]
    write_doc_files("doc-active", active_chunks)
    write_doc_files("doc-bg", bg_chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-active", "kokoro", "v1", audio_mode="save")
        await insert_doc(db, "doc-bg", "kokoro", "v1", audio_mode="save")
        sched.touch("doc-bg")
        sched.touch("doc-active")
        sched._priority["doc-bg"] = ["chunk-00002"]

        job = await sched._next_job("kokoro", set())
        assert job is not None
        assert job["doc"]["id"] == "doc-bg"
        assert job["chunk"]["id"] == "chunk-00002"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_full_audio_mode_has_unbounded_lookahead(data_dir, tmp_path):
    """Sanity check that a 'full' book keeps the unbounded behavior: every
    not-yet-ready chunk of the active doc is eventually dispatched, not
    just the first couple past the position."""
    chunks = [make_chunk(i) for i in range(6)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        reserved: set = set()
        seen = set()
        for _ in range(6):
            job = await sched._next_job("kokoro", reserved)
            assert job is not None
            seen.add(job["chunk"]["id"])
            reserved.add(job["key"])
        assert seen == {c["id"] for c in chunks}
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


# ---- tier-candidate-generator rewrite of _next_job -----------------------


async def test_tier_order_priority_position_skipped_and_backlog(data_dir, tmp_path):
    """Comprehensive regression test for the tier-candidate-generator
    rewrite of `_next_job`: explicit priority (tier 0, any doc, ahead of
    everything) beats forward-fill from the reading position (tier 1,
    rank_doc 0 only), which beats rank_doc 0's own backlog-then-skipped
    drain, which beats a second, lower-ranked queued document's own
    backlog-then-skipped drain (spec A3.2's per-document drain -- see the
    module docstring above `_priority_candidates`). Doc rank comes from
    `queue_position` now (A3.1), not `touch()` -- see
    `test_queued_docs_ranked_by_queue_position_not_touch`."""
    footnote_chunk = make_chunk(1, block_id="footnote-block")
    active_chunks = [make_chunk(i) for i in range(5)]
    active_chunks[1] = footnote_chunk
    blocks_active = [{"id": "footnote-block", "kind": "footnote"}]
    write_doc_files("doc-active", active_chunks, blocks=blocks_active)

    bg_chunks = [make_chunk(i, block_id="bg") for i in range(3)]
    write_doc_files("doc-bg", bg_chunks)

    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(
            db, "doc-active", "kokoro", "v1", position_sentence_id="b0:s2", skip_footnotes=True,
            queue_position=0,
        )
        await insert_doc(db, "doc-bg", "kokoro", "v1", queue_position=1)
        sched._priority["doc-bg"] = ["chunk-00002"]

        reserved: set = set()
        order = []
        for _ in range(8):
            job = await sched._next_job("kokoro", reserved)
            assert job is not None
            order.append((job["doc"]["id"], job["chunk"]["id"]))
            reserved.add(job["key"])

        assert order[0] == ("doc-bg", "chunk-00002")  # tier 0: explicit priority
        assert order[1:4] == [  # tier 1: forward-fill from position 2, ascending
            ("doc-active", "chunk-00002"),
            ("doc-active", "chunk-00003"),
            ("doc-active", "chunk-00004"),
        ]
        # doc-active's own drain: its plain backlog chunk BEFORE its own
        # skipped (footnote) chunk -- deprioritized to the end of doc-
        # active's queue, not to the end of the global queue (the old,
        # buggy behavior this fixes would have put chunk-00001 here,
        # ahead of chunk-00000).
        assert order[4:6] == [
            ("doc-active", "chunk-00000"),
            ("doc-active", "chunk-00001"),
        ]
        # doc-bg's own backlog only starts once doc-active is fully
        # drained (spec A3.2's "one book at a time").
        assert order[6:] == [
            ("doc-bg", "chunk-00000"),
            ("doc-bg", "chunk-00001"),
        ]

        assert await sched._next_job("kokoro", reserved) is None
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_next_job_stops_at_first_eligible_no_status_calls_beyond_it(data_dir, tmp_path, monkeypatch):
    """`_next_job` must return the first eligible candidate without ever
    consulting `audio_store.status()` for a candidate ranked after it --
    the whole point of generating candidates in ascending tier order and
    returning early, instead of the old code's full scan-and-keep-the-min
    (which called `status()`, with its stat syscalls, for every chunk on
    every dispatch call)."""
    chunks = [make_chunk(i) for i in range(5)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])

    calls: list[str] = []
    real_status = audio_store.status

    def counting_status(chunk, doc_id, engine_id, voice_id, speed):
        calls.append(chunk["id"])
        return real_status(chunk, doc_id, engine_id, voice_id, speed)

    monkeypatch.setattr(audio_store, "status", counting_status)

    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        # chunk-00000 and chunk-00001 are already "reserved" (in-flight),
        # so they're skipped by the `key in reserved` check before ever
        # reaching `audio_store.status()`.
        reserved = {
            ("doc-1", "chunk-00000", "kokoro", "v1", 1.0),
            ("doc-1", "chunk-00001", "kokoro", "v1", 1.0),
        }

        job = await sched._next_job("kokoro", reserved)
        assert job is not None
        assert job["chunk"]["id"] == "chunk-00002"
        # Only the winning candidate was ever checked on disk -- nothing
        # ranked after it (chunk-00003, chunk-00004) was touched.
        assert calls == ["chunk-00002"]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


# ---- active_doc_ids: OBSERVED "generating" state, not guessed -------------
#
# The generation-queue bugfix this section covers: `services/generation.py::
# queue_state` used to derive `GenerationItem.state`/`GenerationState.
# active_doc_id` by GUESSING from queue position (`playing_doc_id if
# playing_doc_id in queued_ids else rows[0]`), which was wrong in three
# real, user-visible ways (see that module's `queue_state` docstring).
# `active_doc_ids()` fixes this by reading `_reserved` (what the engine
# loop is ACTUALLY dispatching for) plus a short anti-flicker grace window
# (`_last_active`/`ACTIVE_DOC_GRACE_S`) -- these tests pin down that it's
# ground truth, not another guess.


async def test_active_doc_ids_reflects_currently_reserved_jobs(data_dir, tmp_path):
    """A doc with an in-flight reserved job reads active even before that
    job completes -- and stays active for a short grace window after it
    completes (papering over the gap before the next chunk gets reserved,
    see `test_active_doc_ids_grace_window_expires` below for the window
    itself)."""
    # Text with no digits -- `make_chunk`'s default "...number {index}" text
    # fails `timings.compute_words`'s normalize() round-trip check once
    # `_run_job` actually runs (its `normalized_text` is set equal to
    # `text` verbatim here, not run through real number normalization);
    # the other `_run_job`-driving tests in this file avoid it the same way.
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", queue_position=0)
        assert sched.active_doc_ids() == set()  # nothing reserved yet

        # `_engine_loop`'s real dispatch loop reserves into `sched._reserved`
        # keyed by engine id (see `_ensure_engine_task`) -- use that dict
        # directly (not a throwaway local set, as most of this file's other
        # `_next_job` tests do) so `active_doc_ids()`, which reads
        # `_reserved` directly, actually sees the reservation.
        reserved = sched._reserved.setdefault("kokoro", set())
        job = await sched._next_job("kokoro", reserved)
        assert job is not None
        reserved.add(job["key"])
        assert sched.active_doc_ids() == {"doc-1"}

        await sched._run_job("kokoro", job, reserved)
        # `_run_job`'s `finally` already discarded the job from `reserved`
        # -- but the chunk landed ready, so `_last_active` (set on that
        # success path) keeps doc-1 "active" through the grace window.
        assert reserved == set()
        assert sched.active_doc_ids() == {"doc-1"}
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_active_doc_ids_grace_window_expires(data_dir, tmp_path, monkeypatch):
    """The anti-flicker grace window (`ACTIVE_DOC_GRACE_S`) is deliberately
    short-lived, not permanent -- a doc that's genuinely stopped (finished,
    dequeued, lost its slot) must stop reading "active" a few seconds
    later, not forever."""
    import app.services.scheduler as scheduler_mod

    monkeypatch.setattr(scheduler_mod, "ACTIVE_DOC_GRACE_S", 5.0)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        now = time.monotonic()
        sched._last_active["doc-1"] = now - 4.0
        assert sched.active_doc_ids() == {"doc-1"}  # within the window

        sched._last_active["doc-1"] = now - 6.0
        assert sched.active_doc_ids() == set()  # past it
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_active_doc_ids_empty_under_vram_pressure(data_dir, tmp_path):
    """Spec bug #2: nothing reads "active" while dispatch itself is
    halted, even with stale `_reserved`/`_last_active` entries from just
    before the pause -- the grace window must never paper over a real
    pause (a live "Now generating" bar next to a "Generation paused"
    banner is exactly the bug report this fixes)."""
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        sched._reserved["kokoro"] = {("doc-1", "chunk-00000", "kokoro", "v1", 1.0)}
        sched._last_active["doc-1"] = time.monotonic()
        assert sched.active_doc_ids() == {"doc-1"}  # sanity: active before pause

        mgr.vram_pressure = True
        assert sched.active_doc_ids() == set()
        mgr.vram_pressure = False
        assert sched.active_doc_ids() == {"doc-1"}  # back to normal
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_under_vram_pressure_only_the_book_read_on_the_cpu_is_active(data_dir, tmp_path):
    """The queue page follows it, while the rest of the queue is held."""
    write_doc_files("doc-playing", [make_chunk(0, text="Hello there friend")])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, cpu_first=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-playing", "kokoro", "v1", queue_position=0)
        await mgr.fresh_status("kokoro")
        sched._playing["doc-playing"] = time.monotonic()
        mgr.vram_pressure = True
        reserved = sched._reserved.setdefault("kokoro", set())
        reserved.add(("doc-queued", "chunk-00000", "kokoro", "v1", 1.0))
        job = await sched._next_job("kokoro", reserved)
        assert job is not None
        reserved.add(job["key"])
        assert sched.active_doc_ids() == {"doc-playing"}
        await sched._run_job("kokoro", job, reserved)
        assert sched.active_doc_ids() == {"doc-playing"}, "also between two parts"
        kokoro.on_cpu = False
        await mgr.fresh_status("kokoro")
        assert sched.active_doc_ids() == set(), "a voice on the graphics card waits"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_active_doc_ids_includes_a_playing_unqueued_doc_actually_dispatching(data_dir, tmp_path):
    """Spec bug #1: a playing-but-UNQUEUED doc genuinely occupying the
    engine must read as active. It's the doc `_doc_rank_key` dispatches
    for first (see `test_playing_doc_outranks_queued_docs` above), so it's
    the one `_reserved` actually holds, regardless of having no
    `queue_position` at all."""
    chunk = make_chunk(0)
    write_doc_files("doc-playing", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-playing", "kokoro", "v1", background_synthesis=False)
        sched._playing["doc-playing"] = time.monotonic()

        reserved = sched._reserved.setdefault("kokoro", set())
        job = await sched._next_job("kokoro", reserved)
        assert job is not None and job["doc"]["id"] == "doc-playing"
        reserved.add(job["key"])
        assert sched.active_doc_ids() == {"doc-playing"}
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_active_doc_ids_includes_a_queued_doc_at_a_non_zero_position_that_is_playing(
    data_dir, tmp_path
):
    """Spec bug #3: a queued doc's OWN `queue_position` says nothing about
    whether it's the one actually generating -- a playing doc jumps the
    queue regardless of its position (`_doc_rank_key`). doc-2 sits at
    `queue_position=1` (behind doc-1) but is being listened to, so it's
    the one the engine is actually dispatching for -- `active_doc_ids()`
    must say so, not doc-1 just because it's at position 0."""
    write_doc_files("doc-1", [make_chunk(0, block_id="d1")])
    write_doc_files("doc-2", [make_chunk(0, block_id="d2")])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-2", "kokoro", "v1", queue_position=1)
        sched._playing["doc-2"] = time.monotonic()

        reserved = sched._reserved.setdefault("kokoro", set())
        job = await sched._next_job("kokoro", reserved)
        assert job is not None and job["doc"]["id"] == "doc-2"  # playing outranks queue_position
        reserved.add(job["key"])
        assert sched.active_doc_ids() == {"doc-2"}
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


# ---- generation-queue completion hook (A3.4) / throughput ETA (A3.3) -----


async def test_recent_chunk_rate_none_until_enough_samples_then_reports_a_rate(data_dir, tmp_path):
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        assert sched.recent_chunk_rate() is None  # no samples at all

        now = time.monotonic()
        sched._chunk_completions.append((now - 4.0, "kokoro"))
        assert sched.recent_chunk_rate() is None  # only one sample -- no interval yet

        sched._chunk_completions.append((now, "kokoro"))
        # One chunk-completion interval over 4s -> 0.25 chunks/s.
        rate = sched.recent_chunk_rate()
        assert rate is not None and abs(rate - 0.25) < 1e-6
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_recent_chunk_rate_none_when_stale(data_dir, tmp_path, monkeypatch):
    """A rate from several minutes ago says nothing honest about right
    now -- must report None rather than a stale number once nothing has
    completed in a while (see RATE_STALE_S)."""
    import app.services.scheduler as scheduler_mod

    monkeypatch.setattr(scheduler_mod, "RATE_STALE_S", 1.0)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        now = time.monotonic()
        sched._chunk_completions.append((now - 10.0, "kokoro"))
        sched._chunk_completions.append((now - 9.0, "kokoro"))
        assert sched.recent_chunk_rate() is None
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_recent_chunk_rate_counts_only_the_current_run(data_dir, tmp_path):
    """A book switched to another model: the last Kitten parts from an hour
    ago must not stretch the window (that read as 137 h left for a 3 h
    book). Same after a pause on one engine. A slow engine's steady long
    intervals still count as one run."""
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        now = time.monotonic()
        for k in range(10):
            sched._chunk_completions.append((now - 3600 - 10 + k, "kitten"))
        sched._chunk_completions.append((now - 4.0, "zonos"))
        sched._chunk_completions.append((now - 2.0, "zonos"))
        sched._chunk_completions.append((now, "zonos"))
        rate = sched.recent_chunk_rate()
        assert rate is not None and abs(rate - 0.5) < 1e-6

        sched._chunk_completions.clear()
        for k in range(10):
            sched._chunk_completions.append((now - 3600 - 10 + k, "zonos"))
        sched._chunk_completions.append((now - 1.0, "zonos"))
        assert sched.recent_chunk_rate() is None  # only one part since the pause
        sched._chunk_completions.append((now, "zonos"))
        rate = sched.recent_chunk_rate()
        assert rate is not None and abs(rate - 1.0) < 1e-6

        sched._chunk_completions.clear()
        for k in range(5):  # one part every 90 s on a slow CPU engine
            sched._chunk_completions.append((now - 90.0 * (4 - k), "voxcpm"))
        rate = sched.recent_chunk_rate()
        assert rate is not None and abs(rate - 1 / 90) < 1e-6
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_queued_doc_completion_notifies_listener_and_feeds_the_rate(data_dir, tmp_path):
    """A3.4: once a queued document's last chunk lands ready, its
    completion listener fires with the doc id. `services/generation.py::
    handle_doc_complete` (wired to this in `app/main.py`'s lifespan) is
    what actually dequeues it and publishes the SSE event -- this only
    proves the scheduler-side hook fires at the right moment, decoupled
    from that module (see `add_completion_listener`'s docstring). A3.3:
    `_run_job` also feeds `recent_chunk_rate`'s window on the same
    success path."""
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", queue_position=0)
        sched.touch("doc-1")

        completed: list[str] = []

        async def on_complete(doc_id: str) -> None:
            completed.append(doc_id)

        sched.add_completion_listener(on_complete)

        assert sched.recent_chunk_rate() is None
        job = await sched._next_job("kokoro", set())
        assert job is not None
        await sched._run_job("kokoro", job, set())

        assert completed == ["doc-1"]
        assert len(sched._chunk_completions) == 1
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_playing_not_queued_doc_completion_does_not_notify(data_dir, tmp_path):
    """A doc that's merely playing (`background_synthesis=False`) has no
    queue to leave -- its last chunk landing ready must not fire the
    completion listener at all."""
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", background_synthesis=False)
        sched._playing["doc-1"] = time.monotonic()

        completed: list[str] = []

        async def on_complete(doc_id: str) -> None:
            completed.append(doc_id)

        sched.add_completion_listener(on_complete)

        job = await sched._next_job("kokoro", set())
        assert job is not None
        await sched._run_job("kokoro", job, set())

        assert completed == []
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_completion_listener_exception_is_logged_not_propagated(data_dir, tmp_path):
    """One broken listener must not stop `_run_job` from finishing its own
    bookkeeping, or stop any OTHER registered listener from running."""
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", queue_position=0)
        sched.touch("doc-1")

        async def broken(doc_id: str) -> None:
            raise RuntimeError("boom")

        completed: list[str] = []

        async def fine(doc_id: str) -> None:
            completed.append(doc_id)

        sched.add_completion_listener(broken)
        sched.add_completion_listener(fine)

        job = await sched._next_job("kokoro", set())
        assert job is not None
        await sched._run_job("kokoro", job, set())  # must not raise

        assert completed == ["doc-1"]

        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "ready"  # _run_job's own bookkeeping still completed
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


# ---- eligibility gating: play/pause vs. background_synthesis -------------


async def test_gating_idle_doc_gets_no_jobs(data_dir, tmp_path):
    """A doc that's merely open (settings set, not playing, not opted into
    background synthesis) must never be synthesized."""
    chunks = [make_chunk(i) for i in range(3)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", background_synthesis=False)
        sched.touch("doc-1")
        assert await sched._next_job("kokoro", set()) is None
    finally:
        await db.close()


async def test_gating_playing_doc_is_served_until_paused(data_dir, tmp_path, monkeypatch):
    chunks = [make_chunk(i) for i in range(3)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", background_synthesis=False)
        # Mark playing the way the routers do, minus retarget()'s worker task.
        monkeypatch.setattr(sched, "retarget", lambda doc_id: None)
        sched.resume("doc-1")
        job = await sched._next_job("kokoro", set())
        assert job is not None and job["doc"]["id"] == "doc-1"

        sched.pause("doc-1")
        assert await sched._next_job("kokoro", set()) is None

        sched.priority("doc-1", ["chunk-00002"])
        job = await sched._next_job("kokoro", set())
        assert job is not None and job["chunk"]["id"] == "chunk-00002"
    finally:
        await db.close()


async def test_gating_playing_mark_expires(data_dir, tmp_path, monkeypatch):
    import app.services.scheduler as scheduler_mod

    chunks = [make_chunk(i) for i in range(3)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", background_synthesis=False)
        monkeypatch.setattr(sched, "retarget", lambda doc_id: None)
        sched.resume("doc-1")
        assert sched.is_playing("doc-1")
        sched._playing["doc-1"] -= scheduler_mod.PLAYING_TTL_S + 1
        assert not sched.is_playing("doc-1")
        assert await sched._next_job("kokoro", set()) is None
    finally:
        await db.close()


async def test_gating_background_synthesis_flag_serves_unplayed_doc(data_dir, tmp_path):
    chunks = [make_chunk(i) for i in range(3)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", background_synthesis=True)
        job = await sched._next_job("kokoro", set())
        assert job is not None and job["doc"]["id"] == "doc-1"
    finally:
        await db.close()


async def test_gating_soft_deleted_doc_gets_no_jobs(data_dir, tmp_path, monkeypatch):
    """A doc sitting in the trash (`deleted_at` set -- see `DELETE
    /api/docs/{id}` in routers/documents.py) must not keep burning GPU
    time, whether it's opted into background synthesis or was mid-play
    when it got deleted."""
    chunks = [make_chunk(i) for i in range(3)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", background_synthesis=True)
        monkeypatch.setattr(sched, "retarget", lambda doc_id: None)
        sched.resume("doc-1")

        await write(db, "UPDATE documents SET deleted_at = ? WHERE id = ?", ("2020-01-01T00:00:00+00:00", "doc-1"))

        assert await sched._next_job("kokoro", set()) is None
    finally:
        await db.close()


# ---- M12 Phase 2: pool-aware dispatch across a replica pool ---------------
#
# Same `FakeEngine`/`httpx.MockTransport` harness as every test above -- a
# "replica" is just another `FakeEngine` at its own URL, folded into ONE
# `EngineConfig` (`_pool_config` below), mirroring `tests/test_engine_pool.
# py`'s `_kokoro_pool_config` convention. Every test above this point uses
# `make_scheduler` (one `EngineConfig` per `FakeEngine`, i.e. always a pool
# of 1) and is the actual regression coverage for the spec's degradation
# requirement -- none of them touch `_claimed_docs` at all, which is
# exactly what proves the pool-of-1 path is untouched by this phase.


def _pool_config(replicas: list[FakeEngine], **kwargs) -> EngineConfig:
    """Builds ONE `EngineConfig` (id=replicas[0].engine_id) whose pool is
    every `FakeEngine` in `replicas`, in order -- `replicas[0]`'s URL is
    `.url` (replica 0, the reserved instance), the rest go in
    `.replica_urls` (background instances `f"{id}#1"`, `f"{id}#2"`, ...).
    Mirrors `tests/test_engine_pool.py::_kokoro_pool_config`, Phase 1's own
    test harness for the exact same pool shape."""
    urls = [e.base_url for e in replicas]
    return EngineConfig(
        id=replicas[0].engine_id, display_name=replicas[0].engine_id, url=urls[0],
        replica_urls=urls[1:], coresident=replicas[0].coresident, **kwargs,
    )


async def make_pool_scheduler(tmp_path, replicas: list[FakeEngine]):
    """Same shape as `make_scheduler` above, but for a pool-backed engine:
    ONE `EngineConfig` spanning every replica in `replicas` instead of one
    config per `FakeEngine`."""
    db = await open_db(tmp_path / "test.sqlite")
    bus = EventBus()
    mgr = EngineManager(bus, [_pool_config(replicas)], transport=make_transport(replicas))
    sched = Scheduler(db, bus, mgr)
    return db, bus, mgr, sched


async def _wait_until(condition, timeout: float = 5.0, interval: float = 0.02) -> bool:
    """Polls `condition()` (a plain sync callable) until it's true or
    `timeout` elapses -- used below to observe the real `_instance_loop`
    tasks (started via `sched.start()`/`_ensure_engine_task`) reach a
    steady state, since (unlike every `_next_job`/`_run_job` test above)
    these tests exercise the actual background dispatch loops rather than
    calling the dispatch primitives directly."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        await asyncio.sleep(interval)
    return condition()


# -- _claim_next_document / _release_claim: the assignment mechanism -------


async def test_claim_next_document_puts_every_instance_on_the_top_book(data_dir, tmp_path):
    """One book at a time (ADR 36): every instance that asks for work is
    given the top-ranked queued book (by `queue_position`), already claimed
    or not, so the whole pool prepares it together; the next book waits."""
    write_doc_files("doc-a", [make_chunk(0, block_id="a")])
    write_doc_files("doc-b", [make_chunk(0, block_id="b")])
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    r2 = FakeEngine("kokoro", "http://kokoro-2.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1, r2])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=1)

        for iid in ("kokoro#1", "kokoro#2", "kokoro"):
            assert await sched._claim_next_document("kokoro", iid) == "doc-a"
        assert sched._claimed_docs == {"doc-a": {"kokoro#1", "kokoro#2", "kokoro"}}
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_only_the_first_books_engine_prepares_queued_books(data_dir, tmp_path):
    """One book at a time across engine types too (ADR 36): with a Zonos book
    first in the queue and a Kokoro book second, Kokoro gets no queued work
    until the Zonos book is done. Before, each engine took its own top book
    and two books were "Preparing" at once."""
    write_doc_files("doc-z", [make_chunk(0, block_id="z")])
    write_doc_files("doc-k", [make_chunk(0, block_id="k")])
    zonos = FakeEngine("zonos", "http://zonos.test", coresident=True)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [zonos, kokoro])
    try:
        await insert_doc(db, "doc-z", "zonos", "v1", queue_position=0)
        await insert_doc(db, "doc-k", "kokoro", "v1", queue_position=1)

        assert await sched._next_job("kokoro", set()) is None
        assert await sched._claim_next_document("kokoro", "kokoro#1") is None
        job = await sched._next_job("zonos", set())
        assert job is not None and job["doc"]["id"] == "doc-z"

        # The Zonos book leaves the queue: Kokoro's book is next.
        await write(db, "UPDATE documents SET background_synthesis = 0, queue_position = NULL WHERE id = 'doc-z'")
        job = await sched._next_job("kokoro", set())
        assert job is not None and job["doc"]["id"] == "doc-k"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_next_job_skips_a_chunk_in_flight_on_another_instance(data_dir, tmp_path):
    """Several instances drain the same book (ADR 36), so chunk selection
    must skip what a PEER has in flight, not just the caller's own set."""
    write_doc_files("doc-a", [make_chunk(i, block_id="a") for i in range(2)])
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    r2 = FakeEngine("kokoro", "http://kokoro-2.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1, r2])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
        sched._reserved["kokoro#1"] = {("doc-a", "chunk-00000", "kokoro", "v1", 1.0)}
        job = await sched._next_job("kokoro#2", set(), assigned_doc_id="doc-a")
        assert job is not None and job["chunk"]["id"] == "chunk-00001"
        sched._reserved["kokoro#2"] = {job["key"]}
        assert await sched._next_job("kokoro", set(), assigned_doc_id="doc-a") is None
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_claim_next_document_leaves_a_playing_save_book_alone(data_dir, tmp_path):
    """A stream/save book only gets its buffer, from the reserved instance:
    playing it never makes it claimable, and the queue goes on."""
    for doc_id in ("doc-a", "doc-b"):
        write_doc_files(doc_id, [make_chunk(0)])
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0, audio_mode="save")
        sched._playing["doc-a"] = time.monotonic()
        assert await sched._claim_next_document("kokoro", "kokoro#1") is None
        assert sched._claimed_docs == {}

        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=1)
        assert await sched._claim_next_document("kokoro", "kokoro#1") == "doc-b"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_the_queued_book_being_listened_to_goes_first_with_every_instance(data_dir, tmp_path):
    """Listening to a queued book used to send every other instance to the
    next book in the queue. Now they all work on the one listened to, from the
    reading position on and then what lies before it."""
    for doc_id in ("doc-a", "doc-b"):
        write_doc_files(doc_id, [make_chunk(i) for i in range(4)])
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=1, position_sentence_id="b0:s2")
        assert (await sched._queue.current_book())["id"] == "doc-a"
        assert await sched._queue.may_claim("doc-a")

        sched._playing["doc-b"] = time.monotonic()
        assert (await sched._queue.current_book())["id"] == "doc-b"
        assert not await sched._queue.may_claim("doc-a")  # its instances switch over
        assert await sched._claim_next_document("kokoro", "kokoro") == "doc-b"
        assert await sched._claim_next_document("kokoro", "kokoro#1") == "doc-b"

        order = []
        reserved = sched._reserved.setdefault("kokoro#1", set())
        while (job := await sched._next_job("kokoro#1", reserved, assigned_doc_id="doc-b")) is not None:
            order.append(job["chunk"]["index"])
            reserved.add(job["key"])
        assert order == [2, 3, 0, 1]
        # What a peer is making isn't handed out again.
        assert await sched._next_job("kokoro", set(), priority_position_only=True) is None

        # Paused downloads: only what the listener hears next, no pool on it.
        sched._queue.downloads_paused = True
        assert await sched._claim_next_document("kokoro", "kokoro#1") is None
        sched._queue.downloads_paused = False

        # A short break doesn't send the engines to another book, unless
        # something else is played then.
        sched.pause("doc-b")
        assert await sched._claim_next_document("kokoro", "kokoro#1") == "doc-b"
        sched._playing["elsewhere"] = time.monotonic()
        assert await sched._claim_next_document("kokoro", "kokoro#1") == "doc-a"
        sched._playing.clear()
        sched._paused_at["doc-b"] -= scheduler_mod.LISTENING_GRACE_S + 1
        assert await sched._claim_next_document("kokoro", "kokoro#1") == "doc-a"

        # Moved to the top of the queue: the same, at once.
        assert not await sched._queue.may_claim("doc-b")
        await write(db, "UPDATE documents SET queue_position = 2 WHERE id = 'doc-a'", ())
        assert await sched._queue.may_claim("doc-b") and not await sched._queue.may_claim("doc-a")
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize("engines", [1, 2])
async def test_prepare_now_goes_before_the_book_being_listened_to_which_keeps_its_buffer(
    data_dir, tmp_path, monkeypatch, engines
):
    """The listener's book is topped up first, up to its buffer; everything
    else goes to the other book."""
    monkeypatch.setattr(scheduler_mod, "LOOKAHEAD_BUFFER_S", 40.0)
    monkeypatch.setattr(scheduler_mod, "LOOKAHEAD_REFILL_BELOW_S", 15.0)
    text = "x" * 150  # 10 s each
    for doc_id in ("doc-a", "doc-b"):
        write_doc_files(doc_id, [make_chunk(i, text=text) for i in range(8)])
    pool = [FakeEngine("kokoro", f"http://kokoro-{i}.test", coresident=True) for i in range(engines)]
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, pool)
    on_cpu = False
    monkeypatch.setattr(mgr, "stays_on_cpu", lambda _engine_id: on_cpu)
    try:
        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=1, position_sentence_id="b0:s1")
        sched._playing["doc-a"] = time.monotonic()
        assert (await sched._queue.current_book())["id"] == "doc-a"

        sched._queue.forced_doc_id = "doc-b"
        assert (await sched._queue.current_book())["id"] == "doc-b"
        reserved: set = set()
        order = []
        for _ in range(4 if engines > 1 else 6):
            job = await sched._next_job("kokoro", reserved, priority_position_only=engines > 1)
            order.append((job["doc"]["id"], job["chunk"]["index"]))
            reserved.add(job["key"])
        assert order[:4] == [("doc-a", i) for i in (1, 2, 3, 4)]
        assert all(doc_id == "doc-b" for doc_id, _ in order[4:])
        if engines > 1:
            assert await sched._next_job("kokoro", reserved, priority_position_only=True) is None
            for instance_id in ("kokoro", "kokoro#1"):
                assert await sched._claim_next_document("kokoro", instance_id) == "doc-b"

        # On the CPU the book listened to is prepared alone, until a pause.
        on_cpu = True
        assert (await sched._queue.current_book())["id"] == "doc-a"
        sched.pause("doc-a")
        assert (await sched._queue.current_book())["id"] == "doc-b"
        on_cpu = False
        sched._playing["doc-a"] = time.monotonic()

        # Out of the queue: forgotten, also when it is queued again later.
        await write(db, "UPDATE documents SET background_synthesis = 0 WHERE id = 'doc-b'", ())
        assert (await sched._queue.current_book())["id"] == "doc-a"
        assert sched.forced_doc_id is None
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_prepare_now_with_one_engine_isnt_held_up_by_any_book_being_played(data_dir, tmp_path, monkeypatch):
    """The phone and the desktop each play a queued book: the second one was
    drained whole before the book asked for."""
    for doc_id in ("doc-a", "doc-b", "doc-c"):
        write_doc_files(doc_id, [make_chunk(i) for i in range(2)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    monkeypatch.setattr(mgr, "stays_on_cpu", lambda _engine_id: False)
    try:
        for n, doc_id in enumerate(("doc-c", "doc-a", "doc-b")):
            await insert_doc(db, doc_id, "kokoro", "v1", queue_position=n)
        sched._playing.update({"doc-a": time.monotonic(), "doc-b": time.monotonic()})
        sched._active_order[:] = ["doc-a", "doc-b"]
        sched._queue.forced_doc_id = "doc-c"
        reserved: set = set()
        order = []
        while (job := await sched._next_job("kokoro", reserved)) is not None:
            order.append(job["doc"]["id"])
            reserved.add(job["key"])
        assert order == ["doc-a", "doc-a", "doc-c", "doc-c"]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_a_voice_that_starts_on_the_cpu_is_no_reason_to_drop_prepare_now(data_dir, tmp_path, monkeypatch):
    """Kokoro starts on the CPU and then moves to the card. Unloaded, while the
    listener's buffer was full, it counted as a CPU voice."""
    write_doc_files("doc-a", [make_chunk(0)])
    write_doc_files("doc-b", [make_chunk(0)])
    monkeypatch.setenv("KOTOBA_DEVICE", "gpu")
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=1)
        _cfg, instance = mgr._resolve_instance("kokoro")
        instance.cache = {"loaded": False, "cpu_first": True, "availability": "idle"}
        assert mgr.instance_on_cpu("kokoro") and not mgr.stays_on_cpu("kokoro")
        sched._playing["doc-a"] = time.monotonic()
        sched._queue.forced_doc_id = "doc-b"
        assert (await sched._queue.current_book())["id"] == "doc-b"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_a_book_still_being_read_in_lets_the_others_go_on_once_its_chapters_are_made(data_dir, tmp_path):
    from app.services import early_text

    for doc_id in ("doc-a", "doc-b"):
        write_doc_files(doc_id, [make_chunk(0)])
    pool = [FakeEngine("kokoro", f"http://kokoro-{i}.test", coresident=True) for i in range(2)]
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, pool)
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=1)
        early_text.opened("doc-a")
        for listening in (False, True):
            if listening:
                sched._playing["doc-a"] = time.monotonic()
            assert (await sched._queue.current_book())["id"] == "doc-a"
            job = await sched._next_job("kokoro#1", set(), assigned_doc_id="doc-a")
            sched._reserved["kokoro#1"] = {job["key"]}
            assert (await sched._queue.current_book())["id"] == "doc-a"  # its last part is under way
            sched._reserved["kokoro#1"] = set()
            sched._ready_cache.add(job["key"])
            assert (await sched._queue.current_book())["id"] == "doc-b"
            sched._ready_cache.discard(job["key"])
        sched._ready_cache.add(job["key"])
        early_text.closed("doc-a")
        assert (await sched._queue.current_book())["id"] == "doc-a"
    finally:
        early_text.closed("doc-a")
        await sched.stop()
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize("engines", [1, 2])
async def test_prepare_now_starts_at_the_reading_position(data_dir, tmp_path, monkeypatch, engines):
    for doc_id in ("doc-a", "doc-b"):
        write_doc_files(doc_id, [make_chunk(i) for i in range(4)])
    pool = [FakeEngine("kokoro", f"http://kokoro-{i}.test", coresident=True) for i in range(engines)]
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, pool)
    monkeypatch.setattr(mgr, "stays_on_cpu", lambda _engine_id: False)
    try:
        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=0, position_sentence_id="b0:s2")
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=1)
        sched._playing["doc-a"] = time.monotonic()
        sched._queue.forced_doc_id = "doc-b"
        reserved: set = set()
        order = []
        assigned = "doc-b" if engines > 1 else None
        while (job := await sched._next_job("kokoro", reserved, assigned_doc_id=assigned)) is not None:
            reserved.add(job["key"])
            if job["doc"]["id"] == "doc-b":
                order.append(job["chunk"]["index"])
        assert order == [2, 3, 0, 1]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_a_voice_that_stays_away_doesnt_hold_up_the_other_books(data_dir, tmp_path, monkeypatch):
    for doc_id in ("doc-a", "doc-b"):
        write_doc_files(doc_id, [make_chunk(0)])
    engines = [FakeEngine(e, f"http://{e}.test", coresident=True) for e in ("kokoro", "kitten")]
    db, bus, mgr, sched = await make_scheduler(tmp_path, engines)
    down = {"kokoro"}
    monkeypatch.setattr(mgr, "get_cached", lambda e: {"availability": "unreachable" if e in down else "ready"})
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-b", "kitten", "v1", queue_position=1)

        async def current() -> str:
            return (await sched._queue.current_book())["id"]

        for listening in (False, True):
            if listening:
                sched._playing["doc-a"] = time.monotonic()
            sched._queue._down_since.clear()
            assert await current() == "doc-a"  # a restart
            sched._queue._down_since["kokoro"] -= scheduler_mod.ENGINE_DOWN_S + 1
            assert await current() == "doc-b"
            mgr.being_started = {"kokoro"}  # a voice model's process gets longer
            assert await current() == "doc-a"
            mgr.being_started = ()
        sched._playing.clear()
        down.add("kitten")
        sched._queue._down_since["kitten"] = 0.0
        assert await current() == "doc-a"  # neither can be made: the first
        down.clear()
        assert await current() == "doc-a"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_other_voice_models_wait_for_the_queued_book_being_listened_to(data_dir, tmp_path):
    for doc_id in ("doc-a", "doc-b"):
        write_doc_files(doc_id, [make_chunk(0)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    kitten = FakeEngine("kitten", "http://kitten.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro, kitten])
    try:
        await insert_doc(db, "doc-a", "kitten", "v1", queue_position=0)
        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=1)
        assert await sched._next_job("kitten", set()) is not None
        sched._playing["doc-b"] = time.monotonic()
        assert await sched._next_job("kitten", set()) is None
        assert await sched._claim_next_document("kitten", "kitten") is None
        assert (await sched._next_job("kokoro", set()))["doc"]["id"] == "doc-b"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_release_claim_ignores_a_stale_or_mismatched_owner(data_dir, tmp_path):
    """`_release_claim` only drops `instance_id` itself from a book's
    claimants -- a stale/duplicate release never touches another
    instance's claim, and the entry goes when the last claimant leaves."""
    db, bus, mgr, sched = await make_pool_scheduler(
        tmp_path, [FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)]
    )
    try:
        sched._claimed_docs["doc-a"] = {"kokoro#1", "kokoro#3"}
        sched._release_claim("doc-a", "kokoro#2")  # not a claimant
        assert sched._claimed_docs["doc-a"] == {"kokoro#1", "kokoro#3"}

        sched._release_claim("doc-a", "kokoro#1")
        assert sched._claimed_docs["doc-a"] == {"kokoro#3"}  # the other claimant keeps it
        sched._release_claim("doc-a", "kokoro#3")
        assert "doc-a" not in sched._claimed_docs  # last one out drops the entry
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


# -- `_next_job`'s `assigned_doc_id` path: a background instance's single
# -- claimed document, and the whole-queue path's claimed-doc exclusion ----


async def test_next_job_assigned_doc_id_drains_only_the_claimed_document(data_dir, tmp_path):
    """A background instance's `assigned_doc_id` dispatch drains ONLY that
    document's own backlog-then-skipped chain (same per-document drain
    rule as the whole-queue path) and NEVER falls through to a second,
    lower-ranked queued document once the claimed one is exhausted --
    that's `_claim_next_document`'s job, not `_next_job`'s."""
    front_matter = make_chunk(0, block_id="meta-block")
    doc1_chunks = [front_matter] + [make_chunk(i, block_id="body") for i in range(1, 3)]
    blocks = [{"id": "meta-block", "kind": "metadata"}, {"id": "body", "kind": "text"}]
    write_doc_files("doc-1", doc1_chunks, blocks=blocks)
    write_doc_files("doc-2", [make_chunk(i, block_id="doc2") for i in range(2)])

    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", skip_front_matter=True, queue_position=0)
        await insert_doc(db, "doc-2", "kokoro", "v1", queue_position=1)
        sched._claimed_docs["doc-1"] = "kokoro#1"

        reserved: set = set()
        order = []
        for _ in range(3):
            job = await sched._next_job("kokoro#1", reserved, assigned_doc_id="doc-1")
            assert job is not None
            assert job["doc"]["id"] == "doc-1"
            order.append(job["chunk"]["id"])
            reserved.add(job["key"])

        # backlog (ascending index) before the skipped front-matter chunk,
        # same per-document drain rule as the whole-queue path.
        assert order == ["chunk-00001", "chunk-00002", "chunk-00000"]
        # doc-1 exhausted -- doc-2 (never claimed by kokoro#1) is NOT
        # offered as a fallback; `_instance_loop` is what claims the next
        # document, not `_next_job` itself.
        assert await sched._next_job("kokoro#1", reserved, assigned_doc_id="doc-1") is None
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_claimed_doc_with_stale_priority_list_still_completes(data_dir, tmp_path):
    """Code-review finding #1 (livelock) regression: a document can carry
    a stale, non-empty `_priority` list from an earlier seek/play long
    after its playing mark (`PLAYING_TTL_S`) has expired -- `_priority` is
    only ever cleared by `invalidate_doc`, never by the playing mark
    lapsing. Once such a doc is claimed by a background instance (it's
    still an ordinary queued `background_synthesis=1` doc as far as
    `_claim_next_document` is concerned), its priority-tagged chunk ids
    used to become invisible to EVERY dispatch path at once:
    `_backlog_candidates`/`_skipped_candidates` both explicitly skip any
    chunk id in `_priority` ("tier 0, handled elsewhere"), but the
    whole-queue path's own tier 0 (`_priority_candidates`) never even
    looks at this doc -- `_next_job` excludes any doc claimed by another
    instance from its whole-queue `docs` list before priority/position/
    backlog ever run. So the claim could never be satisfied and never
    released -- this doc, and anything queued behind it, would be stuck
    forever. Fixed by having `_next_job_for_claimed_doc` serve the
    claimed doc's own priority list itself, first, before its ordinary
    backlog/skipped chain."""
    chunks = [make_chunk(i) for i in range(3)]
    write_doc_files("doc-1", chunks)
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", queue_position=0)

        # Simulate the stale-priority scenario directly: a priority list
        # from an earlier seek (tagging chunk-00002, the LAST chunk, so it
        # would otherwise be the very last thing a plain backlog drain
        # reaches) that outlived the playing mark's expiry -- `_priority`
        # is untouched by that expiry, only by `invalidate_doc`, so this is
        # exactly the state a real expired-then-requeued doc would be in.
        sched._priority["doc-1"] = ["chunk-00002"]
        assert not sched.is_playing("doc-1")  # the playing mark already lapsed

        assigned_doc_id = await sched._claim_next_document("kokoro", "kokoro#1")
        assert assigned_doc_id == "doc-1"

        reserved: set = set()
        order = []
        for _ in range(3):
            job = await sched._next_job("kokoro#1", reserved, assigned_doc_id="doc-1")
            assert job is not None, "priority-tagged chunk must still be reachable for a claimed doc"
            order.append(job["chunk"]["id"])
            reserved.add(job["key"])

        # The priority-tagged chunk (chunk-00002) is served FIRST, ahead of
        # the doc's own backlog -- same tier ordering a live-playing doc
        # would get from the reserved instance, just served by whichever
        # instance holds the claim instead.
        assert order == ["chunk-00002", "chunk-00000", "chunk-00001"]
        # And the doc is now fully drained -- nothing left invisible/stuck.
        assert await sched._next_job("kokoro#1", reserved, assigned_doc_id="doc-1") is None
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_next_job_for_claimed_doc_releases_when_dequeued_or_deleted(data_dir, tmp_path):
    """A claimed document that's gone (soft-deleted) or no longer queued
    (`background_synthesis` flipped off from under the claim) reads as
    "nothing to do" -- `_instance_loop` releases the claim on exactly this
    signal."""
    write_doc_files("doc-1", [make_chunk(0)])
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", queue_position=0)

        await write(db, "UPDATE documents SET background_synthesis = 0 WHERE id = ?", ("doc-1",))
        assert await sched._next_job("kokoro#1", set(), assigned_doc_id="doc-1") is None

        await write(
            db,
            "UPDATE documents SET background_synthesis = 1, deleted_at = ? WHERE id = ?",
            ("2020-01-01T00:00:00+00:00", "doc-1"),
        )
        assert await sched._next_job("kokoro#1", set(), assigned_doc_id="doc-1") is None
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_next_job_whole_queue_path_skips_documents_claimed_by_other_instances(data_dir, tmp_path):
    """The DEGRADATION baseline and the exclusion it degrades FROM, in one
    test: with nothing claimed, the reserved instance's whole-queue path
    is byte-for-byte the pre-M12-Phase-2 algorithm (doc-a, the lower
    `queue_position`, first). The moment doc-a is claimed by a background
    instance, that same path must skip it entirely -- never dispatching a
    chunk the owning instance is already draining -- and fall through to
    doc-b instead."""
    write_doc_files("doc-a", [make_chunk(i, block_id="a") for i in range(2)])
    write_doc_files("doc-b", [make_chunk(i, block_id="b") for i in range(2)])
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=1)

        job = await sched._next_job("kokoro", set())
        assert job["doc"]["id"] == "doc-a"  # degradation baseline: unchanged ranking

        sched._claimed_docs["doc-a"] = "kokoro#1"
        job2 = await sched._next_job("kokoro", set())
        assert job2["doc"]["id"] == "doc-b"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_next_job_priority_position_only_holds_back_a_non_playing_docs0(data_dir, tmp_path):
    """Regression for a race found while building this: `_position_
    candidates` targets `docs[0]` unconditionally ("whichever doc ranks
    first", not "whichever doc is actually playing" -- see
    `_doc_rank_key`). `priority_position_only=True` (the reserved
    instance's fast pre-check once `pool_size > 1`, before it falls back
    to `_claim_next_document`) must NOT serve tier 1 for a docs[0] that's
    merely top-of-queue and NOT playing -- that document is exactly what
    `_claim_next_document` would hand to a free background instance too
    (same "queued, not playing" test), so serving it here as well would
    double-dispatch its chunks under two unrelated `reserved` sets."""
    write_doc_files("doc-1", [make_chunk(i) for i in range(3)])
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", queue_position=0)
        sched.touch("doc-1")  # ranks first among queued docs; NOT playing

        assert await sched._next_job("kokoro", set(), priority_position_only=True) is None
        # Sanity: the ordinary (non-`priority_position_only`) path DOES
        # still serve it -- this is specifically about the fast pre-check.
        job = await sched._next_job("kokoro", set())
        assert job is not None and job["doc"]["id"] == "doc-1"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_next_job_priority_position_only_still_serves_the_playing_doc(data_dir, tmp_path):
    """The other half of the regression above: a docs[0] that IS actually
    playing must still get its tier-1 forward-fill through the fast
    pre-check -- it can never be claimed by a background instance (`_claim_
    next_document` excludes playing docs), so there's nothing to race."""
    write_doc_files("doc-1", [make_chunk(i) for i in range(3)])
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", background_synthesis=False)
        sched._playing["doc-1"] = time.monotonic()

        job = await sched._next_job("kokoro", set(), priority_position_only=True)
        assert job is not None and job["doc"]["id"] == "doc-1"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_reserved_instance_claim_cycle_reproduces_whole_queue_drain_order(data_dir, tmp_path):
    """Consistency check for the degradation requirement: when the
    reserved instance's own background fallback (`pool_size > 1`) claims
    one queued document at a time via `_claim_next_document`/`assigned_
    doc_id`, draining each to completion before claiming the next,
    repeating that cycle across the whole queue visits every document in
    the exact same order the OLD (pre-M12-Phase-2, pool-of-1) single
    generator chain always did -- proving the new claim-cycle mechanism is
    just a different implementation of the same "one book at a time, in
    queue order" behavior, not a different one."""
    doc_a_chunks = [make_chunk(i, block_id="a") for i in range(2)]
    doc_b_chunks = [make_chunk(i, block_id="b") for i in range(2)]
    write_doc_files("doc-a", doc_a_chunks)
    write_doc_files("doc-b", doc_b_chunks)

    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=1)

        # The OLD whole-chain order (pool-of-1 baseline), captured against
        # an independent `reserved` set so it doesn't interfere with the
        # claim-cycle drain below.
        baseline_reserved: set = set()
        baseline_order = []
        for _ in range(4):
            job = await sched._next_job("kokoro", baseline_reserved)
            assert job is not None
            baseline_order.append((job["doc"]["id"], job["chunk"]["id"]))
            baseline_reserved.add(job["key"])

        # The NEW claim-cycle drain, exactly as the reserved instance's own
        # `_instance_loop` fallback performs it once `pool_size > 1`. This
        # test never calls `_run_job` for real (it only inspects which
        # candidate `_next_job` would hand out next, same as the baseline
        # loop above), so nothing ever marks a chunk `ready` and nothing
        # ever fires A3.4's completion listener to dequeue a drained
        # document in production, `services/generation.py::handle_doc_
        # complete` flips `background_synthesis` off the moment every
        # chunk actually lands ready, which is what stops `_claim_next_
        # document` from ever re-offering it. Simulate that ourselves
        # right after a document's own candidates run out -- otherwise
        # `_claim_next_document` would (correctly, for a document that
        # LOOKS still-queued) keep handing this same fully-drained document
        # right back out forever, since nothing else in this test ever
        # marks it done.
        reserved: set = set()
        claim_order = []
        assigned_doc_id = await sched._claim_next_document("kokoro", "kokoro")
        while assigned_doc_id is not None:
            job = await sched._next_job("kokoro", reserved, assigned_doc_id=assigned_doc_id)
            if job is None:
                sched._release_claim(assigned_doc_id, "kokoro")
                await write(
                    db,
                    "UPDATE documents SET background_synthesis = 0 WHERE id = ?", (assigned_doc_id,)
                )
                assigned_doc_id = await sched._claim_next_document("kokoro", "kokoro")
                continue
            claim_order.append((job["doc"]["id"], job["chunk"]["id"]))
            reserved.add(job["key"])

        assert claim_order == baseline_order
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


# -- Real `_instance_loop` tasks: end-to-end pool dispatch ------------------


async def test_every_instance_prepares_the_same_book_before_the_next(data_dir, tmp_path, monkeypatch):
    """One book at a time, all engines on it (ADR 36), end to end with REAL
    dispatch loops: with a pool of 3 and one chunk in flight per instance,
    doc-a's three chunks go out at once to three DIFFERENT instances while
    doc-b waits; then both books finish with no chunk synthesized twice."""
    from app.services import scheduler as scheduler_mod

    monkeypatch.setattr(scheduler_mod, "ENGINE_CONCURRENCY", {"kokoro": 1})
    doc_a_chunks = [make_chunk(i, block_id="a", text=f"Doc A part {i}") for i in range(3)]
    doc_b_chunks = [make_chunk(i, block_id="b", text=f"Doc B part {i}") for i in range(3)]
    write_doc_files("doc-a", doc_a_chunks)
    write_doc_files("doc-b", doc_b_chunks)

    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    r2 = FakeEngine("kokoro", "http://kokoro-2.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1, r2])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=1)

        async def dequeue(doc_id: str) -> None:
            await write(db, "UPDATE documents SET background_synthesis = 0 WHERE id = ?", (doc_id,))

        sched.add_completion_listener(dequeue)

        # Hold every synthesis open until released, recording who got what.
        gate = asyncio.Event()
        started: list[tuple[str, str]] = []
        real_synth = mgr.synthesize_instance

        async def held(instance_id, text, *a, **k):
            started.append((instance_id, text))
            await gate.wait()
            return await real_synth(instance_id, text, *a, **k)

        mgr.synthesize_instance = held
        await sched.start()

        assert await _wait_until(lambda: len(started) == 3, timeout=10.0)
        await asyncio.sleep(0.2)  # nothing else may start meanwhile
        assert len(started) == 3
        assert {t for _i, t in started} == {c["text"] for c in doc_a_chunks}
        assert len({i for i, _t in started}) == 3  # three different instances

        gate.set()

        def all_ready() -> bool:
            return all(
                audio_store.status(c, doc_id, "kokoro", "v1", 1.0) == "ready"
                for doc_id, chunks in (("doc-a", doc_a_chunks), ("doc-b", doc_b_chunks))
                for c in chunks
            )

        assert await _wait_until(all_ready, timeout=10.0), "both books never finished generating"
        texts = [t for _i, t in started]
        assert sorted(texts) == sorted(c["text"] for c in doc_a_chunks + doc_b_chunks)  # no duplicates
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_third_queued_book_waits_then_claims_the_freed_instance(data_dir, tmp_path):
    """More queued books than background instances (spec #3): the third
    book waits until an instance frees up from finishing its own, then
    gets claimed -- never split across replicas, never skipped."""
    chunks_by_doc = {
        name: [make_chunk(0, block_id=name, text=f"{name} only chunk")]
        for name in ("doc-a", "doc-b", "doc-c")
    }
    for name, chunks in chunks_by_doc.items():
        write_doc_files(name, chunks)

    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=1)
        await insert_doc(db, "doc-c", "kokoro", "v1", queue_position=2)

        # `_claim_next_document` relies on a finished document promptly
        # leaving the queue (in production, `services/generation.py::
        # handle_doc_complete`, wired to `add_completion_listener`, flips
        # `background_synthesis` off -- awaited synchronously inside
        # `_run_job` before it ever returns, so a releasing instance's next
        # claim attempt always sees the up-to-date row). Without that
        # wiring here, a single-chunk doc-a/doc-b would keep reading as
        # "still queued" forever once drained, and -- since `_claim_next_
        # document` always offers the best-ranked UNCLAIMED document --
        # get endlessly reclaimed ahead of doc-c the moment its instance
        # releases it, starving doc-c completely. Register the same
        # dequeue this test's production counterpart performs.
        async def dequeue(doc_id: str) -> None:
            await write(db, "UPDATE documents SET background_synthesis = 0 WHERE id = ?", (doc_id,))

        sched.add_completion_listener(dequeue)

        await sched.start()

        def all_ready() -> bool:
            return all(
                audio_store.status(chunks[0], name, "kokoro", "v1", 1.0) == "ready"
                for name, chunks in chunks_by_doc.items()
            )

        # 1 background instance (kokoro#1) + the reserved instance's own
        # fallback (pool_size=2 > 1, nothing playing) between them cover 3
        # books one at a time -- must finish eventually, never stall.
        assert await _wait_until(all_ready, timeout=10.0), "not every queued book finished"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_background_instance_evicted_mid_drain_releases_its_claim(data_dir, tmp_path, monkeypatch):
    """A background instance that can't actually reach its replica
    (VRAM eviction surfaces the same way: `acquire_instance` failing in
    `_run_job`) backs off and releases its claim immediately rather than
    holding it frozen for the whole backoff window -- so the queue is
    never stalled behind a dead replica, only slowed down (spec #4): the
    one queued book still finishes, whether the healthy reserved instance
    ends up claiming it directly or picks it up after the broken
    background instance releases it.

    Backoff constants are monkeypatched tiny (same idiom as `test_chunk_
    rearmed_and_resynthesized_with_no_health_transition` etc.) purely so
    this runs in well under a second instead of waiting out real
    `ENGINE_BACKOFF_BASE_S` delays -- `set_unreachable` (not `fail_
    synthesize`) is used deliberately so the failure happens at `acquire_
    instance`'s single `/load` POST, with no `SYNTH_RETRIES` backoff loop
    to also wait out."""
    import app.services.scheduler as scheduler_mod

    monkeypatch.setattr(scheduler_mod, "ENGINE_BACKOFF_BASE_S", 0.01)
    monkeypatch.setattr(scheduler_mod, "ENGINE_BACKOFF_CAP_S", 0.02)

    chunks = [make_chunk(i, text=f"Orphan chunk {chr(65 + i)}") for i in range(3)]
    write_doc_files("doc-1", chunks)

    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    r1.set_unreachable(True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", queue_position=0)
        await sched.start()

        def all_ready() -> bool:
            return all(audio_store.status(c, "doc-1", "kokoro", "v1", 1.0) == "ready" for c in chunks)

        assert await _wait_until(all_ready, timeout=10.0), "the one queued book never finished"
        # kokoro#1 never actually produced audio, whether or not it ever
        # held (and released) the claim along the way -- confirms the
        # reserved instance (the only OTHER instance in this 2-replica
        # pool) did the real work, directly or after a release.
        assert r1.synth_calls == []
        assert r0.synth_calls
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_instance_loop_backs_off_when_claimed_doc_has_nothing_dispatchable(data_dir, tmp_path, monkeypatch):
    """Code-review finding #2 regression: once a background instance's
    claimed document has nothing left it will ever offer (every remaining
    chunk permanently `failed`, so `_next_job_for_claimed_doc` keeps
    returning `None` while the doc STAYS queued -- nothing here ever lands
    ready, so the A3.4 completion listener never dequeues it either),
    `_instance_loop` used to release the claim and `continue` straight
    back to the top of its own `while` loop with NO wait at all -- unlike
    every other "nothing to dispatch" branch in this same function, all of
    which back off via `wake`/`IDLE_POLL_S` first. Since `_claim_next_
    document` just hands the still-top-ranked, still-unclaimed doc right
    back to the very same free instance, that was an unthrottled tight
    loop re-claiming and re-releasing the same doc on every single
    event-loop tick, hammering the DB.

    The chunk is driven to `failed` via a direct `audio_store.set_status`
    call (not by exhausting real `_run_job` attempts against a failing
    engine, as `test_run_job_marks_failed_after_max_attempts` does) so
    this doesn't ALSO trip `_note_engine_unreachable`'s own (already
    correctly-throttled) dispatch backoff -- that would make `kokoro#1`
    take the pre-existing `backoff_remaining` branch instead of the one
    this test is targeting, and mask the very bug being checked for.

    Proven by counting real `_claim_next_document` calls over a real
    (short) wall-clock window with `IDLE_POLL_S` left at its normal 2s
    value: a properly-throttled loop attempts this only a couple of times
    in that window (once per instance, then it's waiting); a spinning one
    (the bug) would attempt it many hundreds of times."""
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", queue_position=0)
        await audio_store.set_status(
            db, "doc-1", chunk["id"], "kokoro", "v1", 1.0, "failed",
            error="permanently broken (test fixture)", attempts=MAX_ATTEMPTS,
        )

        calls = 0
        orig_claim = sched._claim_next_document

        async def counting_claim(*args, **kwargs):
            nonlocal calls
            calls += 1
            return await orig_claim(*args, **kwargs)

        monkeypatch.setattr(sched, "_claim_next_document", counting_claim)

        await sched.start()
        await asyncio.sleep(0.3)  # many IDLE_POLL_S-scale ticks' worth, if it were spinning

        assert 0 < calls <= 5, f"expected a throttled handful of claim attempts, got {calls}"
        # The doc is genuinely un-dispatchable -- confirm nothing was ever
        # (mis-)synthesized for it despite all that claiming/releasing.
        assert r0.synth_calls == []
        assert r1.synth_calls == []
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_instance_loop_exception_releases_claim_before_propagating(data_dir, tmp_path, monkeypatch):
    """Code-review finding #3 regression: before this fix, ONLY
    `asyncio.CancelledError` released a held claim on the way out of
    `_instance_loop` -- any OTHER exception (a locked DB, a corrupt
    `chunks.json` mid-read, ...) propagated straight out, killing the task
    and leaving `self._claimed_docs[doc_id]` pointing at a now-dead
    instance forever: that document becomes permanently unclaimable until
    a full process restart, contradicting the whole point of this rewrite
    ("a shrinking pool must never stall the queue, only slow it down").

    Simulated here by letting the loop legitimately claim `doc-1` (a real
    `_claim_next_document` call, so `assigned_doc_id`/`_claimed_docs` are
    in the exact state a real mid-drain crash would find them in) and then
    monkeypatching `_next_job` -- the very next thing the loop calls once
    it holds that claim -- to raise a plain `RuntimeError`: the simplest
    stand-in for "something in this loop's own dispatch bookkeeping blew
    up" that doesn't require corrupting real files/DB state. The loop is
    driven directly (not via `sched.start()`+a background task) so the
    exception can be awaited and asserted on synchronously, and so the
    claim's release can be checked at the exact moment the coroutine
    raises rather than racing a real asyncio task."""
    write_doc_files("doc-1", [make_chunk(0)])
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", queue_position=0)

        # Seed the per-instance `_wake`/`_reserved` entries `_ensure_
        # engine_task` would normally create before ever spinning up this
        # loop -- this test drives `_instance_loop` directly rather than
        # via `sched.start()`.
        sched._wake["kokoro#1"] = asyncio.Event()
        sched._reserved["kokoro#1"] = set()

        async def boom(*args, **kwargs):
            raise RuntimeError("simulated corrupt chunks.json mid-read")

        monkeypatch.setattr(sched, "_next_job", boom)

        with __import__("pytest").raises(RuntimeError, match="simulated corrupt"):
            await sched._instance_loop("kokoro", "kokoro#1")

        # The fix: even though the loop legitimately held doc-1's claim
        # (via the real, un-monkeypatched `_claim_next_document`) right up
        # until `_next_job` blew up, that claim must be released rather
        # than left dangling on a task that just died -- `_claim_next_
        # document` can hand doc-1 to a live instance on the very next
        # attempt instead of it being frozen forever.
        assert "doc-1" not in sched._claimed_docs
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_reset_failed_for_engine_only_clears_backoff_for_instances_actually_reachable(
    data_dir, tmp_path
):
    """Code-review finding #4 regression: `EngineManager`'s recovery
    listener fires on a MERGED, per-engine availability transition -- it
    can't say which specific replica came back. `reset_failed_for_engine`
    used to clear dispatch backoff for EVERY instance in the pool on that
    single signal, regardless of whether a given replica was actually
    reachable again: a thundering herd (every replica retries its `/load`
    at once even though only one recovered), and worse, it resets a
    persistently-broken replica's exponential backoff back down to
    `ENGINE_BACKOFF_BASE_S` instead of letting it keep climbing toward
    `ENGINE_BACKOFF_CAP_S` -- so a replica that's still genuinely down gets
    hammered again right away every time some OTHER replica of the same
    engine recovers.

    With 2 instances backed off and only ONE of them actually reachable
    again (per a live `list_instances` check), only that one's backoff may
    be cleared -- the still-broken one's backoff (delay AND deadline, so
    its exponential climb isn't reset either) must survive the recovery
    signal untouched."""
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)  # stays reachable throughout
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    r1.set_unreachable(True)  # never recovers in this test
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    try:
        # Both instances currently backed off (as if both had just failed),
        # kokoro#1 mid-way through its exponential climb -- a real recovery
        # of kokoro#1 alone would double this again, never reset it.
        sched._engine_backoff_delay["kokoro"] = 2.0
        sched._engine_backoff_until["kokoro"] = time.monotonic() + 2.0
        sched._engine_backoff_delay["kokoro#1"] = 16.0
        sched._engine_backoff_until["kokoro#1"] = time.monotonic() + 16.0

        # Nothing has been fetched for either instance yet in this test, so
        # `list_instances` below does a live fetch reflecting each one's
        # CURRENT reachability -- kokoro (r0) reachable, kokoro#1 (r1)
        # still not (matching a real "one replica of the pool recovered"
        # signal, which is all `add_recovery_listener` can ever tell us).
        await sched.reset_failed_for_engine("kokoro")

        assert "kokoro" not in sched._engine_backoff_delay
        assert "kokoro" not in sched._engine_backoff_until
        # The still-unreachable replica's backoff survives UNCHANGED --
        # neither cleared nor reset back toward the base delay.
        assert sched._engine_backoff_delay["kokoro#1"] == 16.0
        assert sched._engine_backoff_until["kokoro#1"] > time.monotonic() + 15.0
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize("device", ["cpu", "cuda"])
async def test_background_instance_rechecks_is_playing_inside_dispatch_batch(data_dir, tmp_path, monkeypatch, device):
    """Code-review finding #5: the real bug is a narrow timing race -- a
    `POST .../priority` call landing in the exact window BETWEEN two of a
    background instance's up-to-`concurrency` dispatches for its claimed
    doc, before the NEXT outer loop iteration's once-per-iteration check
    would otherwise notice. A test for the literal wall-clock race (two
    independent real tasks interleaving at exactly the right instant)
    isn't practical/reliable -- so instead this drives the REAL
    `_instance_loop` and injects the "priority call landed mid-batch"
    event deterministically, at the exact point between two dispatches
    within a single inner-loop batch, by wrapping `_next_job` to flip the
    playing mark itself right after the batch's 2nd dispatch decision is
    made (before the 3rd would be) -- exercising the actual fixed code
    path (the inner while loop's per-slot `may_claim` re-check, not just
    a unit check that `may_claim()` returns the right boolean).

    The reserved instance's own loop is parked in a (never-expiring)
    backoff for this test so it can't independently claim/dispatch
    doc-1 too and turn this into an unrelated cross-instance race --
    isolating the ONE thing this test is actually about: whether
    `kokoro#1`'s own inner batch stops dispatching MORE of doc-1 the
    instant it notices that another queued book, doc-2, started playing, rather than only noticing
    on its next outer-loop pass."""
    import app.services.scheduler as scheduler_mod

    chunks = [make_chunk(i) for i in range(5)]
    write_doc_files("doc-1", chunks)
    write_doc_files("doc-2", chunks)
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1])
    # On a CPU, playing also lowers how many parts an instance gets at once.
    monkeypatch.setattr(mgr, "instance_on_cpu", lambda _instance_id: device == "cpu")
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-2", "kokoro", "v1", queue_position=1)
        # Park the reserved instance in backoff for the whole test so only
        # kokoro#1 (the background instance) ever claims/dispatches
        # anything -- isolates the per-slot re-check this test targets
        # from the unrelated (and separately-covered) claim-arbitration
        # race between two DIFFERENT instances both eligible to claim.
        sched._engine_backoff_until["kokoro"] = time.monotonic() + 999

        assigned_doc_id_calls: list[str | None] = []
        orig_next_job = sched._next_job

        async def spying_next_job(instance_id, reserved, **kwargs):
            job = await orig_next_job(instance_id, reserved, **kwargs)
            if kwargs.get("assigned_doc_id") == "doc-1":
                assigned_doc_id_calls.append(job["chunk"]["id"] if job else None)
                if len(assigned_doc_id_calls) == 2:
                    # The `POST .../priority` call lands right here --
                    # between this batch's 2nd and what-would-be-3rd
                    # dispatch decision, well before `_instance_loop`'s
                    # outer loop would next come around on its own.
                    sched._playing["doc-2"] = time.monotonic()
            return job

        monkeypatch.setattr(sched, "_next_job", spying_next_job)

        # The dispatched parts stay in flight: one finishing would bring the
        # loop back to its once-per-iteration check, which also hands back.
        async def never_finishes(*_args) -> None:
            await asyncio.Event().wait()

        monkeypatch.setattr(sched, "_run_job", never_finishes)
        # ENGINE_CONCURRENCY["kokoro"] == 3, so a single outer-loop pass can
        # fire up to 3 assigned_doc_id dispatches back to back with no
        # await of a completed job in between -- exactly the batch window
        # finding #5 is about. 5 chunks (> 3) so there's a real 3rd
        # dispatch available to wrongly hand out if the fix regressed.
        assert scheduler_mod.ENGINE_CONCURRENCY["kokoro"] == 3

        await sched.start()
        await _wait_until(lambda: len(assigned_doc_id_calls) >= 2, timeout=5.0)
        # Give the instance loop a moment to run its next inner-loop
        # iteration (if any) and its release/backoff branch.
        await asyncio.sleep(0.2)

        # The fix: no 3rd `assigned_doc_id="doc-1"` dispatch was ever
        # attempted once doc-2 was observed playing after the 2nd -- the
        # per-slot check inside the SAME batch caught it, rather than only
        # the next outer iteration.
        assert len(assigned_doc_id_calls) == 2, (
            f"a background instance dispatched more of a claimed doc's backlog after another started "
            f"playing, within the same batch: {assigned_doc_id_calls!r}"
        )
        # And the claim was actually released as part of that same
        # per-slot check firing (not left held, waiting for a future
        # outer-iteration check that would now never need to run).
        assert "doc-1" not in sched._claimed_docs
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_save_lookahead_dispatches_after_engine_idle_unload(data_dir, tmp_path, monkeypatch):
    """Repro for "stuck at Buffering after the engine idle-unloaded": the
    playhead sits at the end of the synthesized audio, the engine has been
    unloaded by the idle watchdog, and the client keeps sending
    priority/position for the missing next chunk. The real per-engine loop
    must load the engine and synthesize it, then refill the buffer."""
    _lookahead_units(monkeypatch)
    write_doc_files("doc-1", [_lookahead_chunk(i) for i in range(20)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", position_sentence_id="b0:s0", background_synthesis=False, audio_mode="save")
        await mgr.start()
        await sched.start()
        sched.resume("doc-1")

        async def wait_for(pred, timeout=5.0):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if pred():
                    return
                await asyncio.sleep(0.02)
            raise AssertionError("timed out")

        def ready_count():
            chunks = [make_chunk(i, text="x" * 30) for i in range(20)]
            return sum(audio_store.status(c, "doc-1", "kokoro", "v1", 1.0) == "ready" for c in chunks)

        await wait_for(lambda: ready_count() >= 4)  # initial 120s buffer
        await asyncio.sleep(0.3)
        assert ready_count() == 4

        # Playhead reaches the end of the buffer; the engine idle-unloads.
        await write(db, "UPDATE documents SET position_sentence_id = 'b0:s3' WHERE id = 'doc-1'")
        await mgr.unload_instance("kokoro")
        mgr._last_activity.pop("kokoro", None)
        assert kokoro.loaded is False
        loads_before = kokoro.load_calls
        synth_before = len(kokoro.synth_calls)

        # Client keeps asking for the next chunks (priority + position).
        sched.priority("doc-1", [f"chunk-{i:05d}" for i in range(4, 9)])
        await wait_for(lambda: ready_count() >= 5)
        assert kokoro.load_calls > loads_before
        assert len(kokoro.synth_calls) > synth_before
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


# ---- ready-cache self-healing, priority re-arm, completion check ----------


async def test_priority_request_heals_stale_ready_cache_entry(data_dir, tmp_path):
    """Regression ("Buffering" stall suspect 1): a chunk memoized
    ready whose audio file is gone must be dispatched again when it is
    explicitly requested -- WITHOUT anyone calling `forget_chunk` first."""
    import shutil

    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")
        job = await sched._next_job("kokoro", set())
        await sched._run_job("kokoro", job, set())
        key = ("doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert key in sched._ready_cache

        shutil.rmtree(get_docs_dir() / "doc-1" / "audio", ignore_errors=True)
        assert sched._queue.cached_ready(key) is False  # self-heals on its own
        assert key not in sched._ready_cache

        sched._ready_cache.add(key)  # stale again
        sched.priority("doc-1", [chunk["id"]])
        job2 = await sched._next_job("kokoro", set())
        assert job2 is not None and job2["chunk"]["id"] == chunk["id"]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_stale_ready_cache_entry_not_counted_as_lookahead_buffer(data_dir, tmp_path, monkeypatch):
    """Regression (suspect 1, lookahead refill): the buffered-seconds count
    must not trust a memoized-ready chunk whose file vanished."""
    _lookahead_units(monkeypatch)
    write_doc_files("doc-1", [_lookahead_chunk(i) for i in range(20)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", position_sentence_id="b0:s0", background_synthesis=False, audio_mode="save")
        sched.resume("doc-1")
        for i in range(20):  # every chunk "ready" in the memo, none on disk
            sched._ready_cache.add(("doc-1", f"chunk-{i:05d}", "kokoro", "v1", 1.0))
        cur = await db.execute("SELECT * FROM documents WHERE id = 'doc-1'")
        doc = await cur.fetchone()
        await sched._queue.lookahead_fill_limit("kokoro", doc, 0)
        assert len(sched._ready_cache) < 20  # stale entries were dropped, not trusted
        job = await sched._next_job("kokoro", set())
        # chunk-00000 is up next: handed to us, or (the running loop raced us
        # to it during an await) already in flight on the real instance.
        in_flight = {k[1] for k in sched._reserved.get("kokoro", set())}
        assert (job is not None and job["chunk"]["id"] == "chunk-00000") or "chunk-00000" in in_flight
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_rearm_failed_for_priority_only_touches_transient_failures(data_dir, tmp_path):
    """Regression (suspect 2): a priority request re-arms a transiently
    failed chunk immediately; a permanent failure is left alone."""
    from app.services.scheduler import TRANSIENT_ERROR_PREFIX

    chunks = [make_chunk(0), make_chunk(1)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        await audio_store.set_status(
            db, "doc-1", "chunk-00000", "kokoro", "v1", 1.0, "failed", error=f"{TRANSIENT_ERROR_PREFIX}boom"
        )
        await audio_store.set_status(db, "doc-1", "chunk-00001", "kokoro", "v1", 1.0, "failed", error="bad input")
        n = await sched.rearm_failed_for_priority("doc-1", ["chunk-00000", "chunk-00001"], "kokoro", "v1")
        assert n == 1
        r0 = await audio_store.get_chunk_audio(db, "doc-1", "chunk-00000", "kokoro", "v1", 1.0)
        r1 = await audio_store.get_chunk_audio(db, "doc-1", "chunk-00001", "kokoro", "v1", 1.0)
        assert r0["status"] == "pending" and r0["attempts"] == 0
        assert r1["status"] == "failed"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_doc_fully_synthesized_ignores_orphan_rows(data_dir, tmp_path):
    """Rows for chunk ids no longer in chunks.json must not make a doc look
    complete (the COUNT fast path is only a lower-bound check)."""
    chunks = [make_chunk(0), make_chunk(1)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        for cid in ("chunk-00000", "orphan"):
            await audio_store.set_status(db, "doc-1", cid, "kokoro", "v1", 1.0, "ready", duration_s=1.0)
        assert await sched._doc_fully_synthesized("doc-1", "kokoro", "v1") is False
        await audio_store.set_status(db, "doc-1", "chunk-00001", "kokoro", "v1", 1.0, "degraded", duration_s=1.0)
        assert await sched._doc_fully_synthesized("doc-1", "kokoro", "v1") is True
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_ready_cache_invalidation_is_per_doc():
    from app.services.scheduler import _ReadyCache

    rc = _ReadyCache()
    rc.add(("a", "c1", "e", "v", 1.0))
    rc.add(("a", "c2", "e", "v", 1.0))
    rc.add(("b", "c1", "e", "v", 1.0))
    rc.discard_chunk("a", "c1")
    assert len(rc) == 2 and ("a", "c1", "e", "v", 1.0) not in rc
    rc.discard_doc("a")
    assert len(rc) == 1 and ("b", "c1", "e", "v", 1.0) in rc


async def test_restored_doc_is_selectable_and_its_job_not_discarded(data_dir, tmp_path):
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")
        # Soft delete: scheduler stopped, DB row still live (defensive filter).
        sched.stop_document("doc-1")
        assert await sched._next_job("kokoro", set()) is None
        sched.touch("doc-1")
        sched.resume_document("doc-1")
        job = await sched._next_job("kokoro", set())
        assert job is not None
        await sched._run_job("kokoro", job, {job["key"]})
        assert audio_store.opus_path("doc-1", "kokoro", "v1", job["speed"], job["chunk"]["id"]).exists()
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_job_finishing_for_soft_deleted_doc_keeps_doc_dir(data_dir, tmp_path, monkeypatch):
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")
        job = await sched._next_job("kokoro", set())
        assert job is not None
        src = get_docs_dir() / "doc-1" / "source.pdf"
        src.write_bytes(b"%PDF-fake")

        real_write = audio_store.write

        async def write_then_stop(*args, **kwargs):
            out = await real_write(*args, **kwargs)
            sched.stop_document("doc-1")  # soft delete lands during the write
            return out

        monkeypatch.setattr(audio_store, "write", write_then_stop)
        await sched._run_job("kokoro", job, {job["key"]})

        doc_dir = get_docs_dir() / "doc-1"
        assert doc_dir.exists() and src.exists()
        assert (doc_dir / "chunks.json").exists()
        cid = job["chunk"]["id"]
        assert not audio_store.opus_path("doc-1", "kokoro", "v1", job["speed"], cid).exists()
        assert not audio_store.json_path("doc-1", "kokoro", "v1", job["speed"], cid).exists()
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_evict_deleted_docs_drops_oldest_first(data_dir, tmp_path):
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        for i in range(260):
            sched.stop_document(f"d{i}")
        assert len(sched._deleted_docs) == 256
        assert "d0" not in sched._deleted_docs and "d3" not in sched._deleted_docs
        assert "d4" in sched._deleted_docs and "d259" in sched._deleted_docs
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_start_heals_chunks_failed_by_normalizer_mismatch(data_dir, tmp_path):
    """Rows permanently failed by the old normalizer-mismatch assertion are
    reset to pending at startup; other permanent failures stay failed."""
    chunk_a = make_chunk(0, block_id="a")
    chunk_b = make_chunk(1, block_id="b")
    write_doc_files("doc-1", [chunk_a, chunk_b])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        await audio_store.set_status(
            db, "doc-1", chunk_a["id"], "kokoro", "v1", 1.0, "failed", attempts=3,
            error="normalize(chunk.text) does not reproduce chunk.normalized_text — something upstream changed it.",
        )
        await audio_store.set_status(
            db, "doc-1", chunk_b["id"], "kokoro", "v1", 1.0, "failed", attempts=3, error="text exceeds max_chars",
        )
        assert await sched._runner.heal_normalizer_mismatch_failures() == 1
        row_a = await audio_store.get_chunk_audio(db, "doc-1", chunk_a["id"], "kokoro", "v1", 1.0)
        assert (row_a["status"], row_a["attempts"], row_a["error"]) == ("pending", 0, None)
        row_b = await audio_store.get_chunk_audio(db, "doc-1", chunk_b["id"], "kokoro", "v1", 1.0)
        assert row_b["status"] == "failed"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_run_job_blank_or_symbol_only_chunk_is_silent_ready_without_engine_call(data_dir, tmp_path):
    chunks = [
        make_chunk(0, text="* * *", normalized_text="  "),
        make_chunk(1, text="* * *", normalized_text="* * *"),
    ]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native")
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")
        for chunk in chunks:
            job = await sched._next_job("kokoro", set())
            assert job is not None
            await sched._run_job("kokoro", job, set())

            row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
            assert row["status"] == "ready"
            sidecar = audio_store.read_sidecar("doc-1", "kokoro", "v1", 1.0, chunk["id"])
            assert sidecar["words"] == []
            assert sidecar["degraded"] is False
            assert abs(sidecar["duration_s"] - audio_store.SILENT_CHUNK_S) < 1e-6
            assert audio_store.opus_path("doc-1", "kokoro", "v1", 1.0, chunk["id"]).stat().st_size > 0

        assert not kokoro.synth_calls, "blank chunk must never reach the engine"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


def test_duration_guard_never_flags_unspeakable_text():
    from app.services.scheduler import _duration_guard_degraded

    assert _duration_guard_degraded("  ", audio_store.SILENT_CHUNK_S) is False
    assert _duration_guard_degraded("* * *", audio_store.SILENT_CHUNK_S) is False
    assert _duration_guard_degraded("hi", 30.0) is True


def test_duration_guard_allows_for_slower_characters_in_chinese():
    from app.services.scheduler import _duration_guard_degraded

    text = "他在北京大学的东门等我们。"
    assert _duration_guard_degraded(text, len(text) / 4.5) is False
    assert _duration_guard_degraded(text, len(text) * 1.0) is True


# ---- per-book audio mode (ADR 0033): stream/save cap the lookahead ---------


async def test_stream_and_save_docs_are_capped(data_dir, tmp_path, monkeypatch):
    """A 'stream'/'save' playing doc gets
    only the buffer ahead of the playhead and no whole-book backlog; a 'full'
    doc is unbounded."""
    _lookahead_units(monkeypatch)  # buffer = 4 chunks, refill below 2
    for audio_mode in ("stream", "save"):
        doc_id = f"doc-{audio_mode}"
        write_doc_files(doc_id, [_lookahead_chunk(i) for i in range(10)])
        kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
        db, bus, mgr, sched = await make_scheduler(tmp_path / audio_mode, [kokoro])
        try:
            await insert_doc(db, doc_id, "kokoro", "v1", background_synthesis=False, audio_mode=audio_mode)
            sched.resume(doc_id)
            ids = await _drain_ids(sched)
            assert ids == [f"chunk-{i:05d}" for i in range(4)]
        finally:
            await sched.stop()
            await mgr.stop()
            await db.close()

    write_doc_files("doc-full", [_lookahead_chunk(i) for i in range(10)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path / "full", [kokoro])
    try:
        await insert_doc(db, "doc-full", "kokoro", "v1", audio_mode="full")
        sched.resume("doc-full")
        assert len(await _drain_ids(sched)) == 10
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_capped_doc_does_not_block_queued_full_doc_and_refills_when_low(data_dir, tmp_path, monkeypatch):
    _lookahead_units(monkeypatch)
    write_doc_files("doc-s", [_lookahead_chunk(i) for i in range(10)])
    write_doc_files("doc-q", [_lookahead_chunk(i) for i in range(3)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-s", "kokoro", "v1", background_synthesis=False, audio_mode="save")
        await insert_doc(db, "doc-q", "kokoro", "v1", queue_position=0, audio_mode="full")
        sched.resume("doc-s")
        ids = await _drain_ids(sched)
        # 4 chunks of the capped playing doc, then the queued doc's 3.
        assert len(ids) == 7
        assert ids[:4] == [f"chunk-{i:05d}" for i in range(4)]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_vram_pressure_still_pauses_capped_docs(data_dir, tmp_path, monkeypatch):
    _lookahead_units(monkeypatch)
    write_doc_files("doc-s", [_lookahead_chunk(i) for i in range(4)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-s", "kokoro", "v1", background_synthesis=False, audio_mode="stream")
        sched.resume("doc-s")
        mgr.vram_pressure = True
        assert await _drain_ids(sched) == []
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_under_vram_pressure_only_the_playing_book_is_read_on_the_cpu(data_dir, tmp_path):
    """The graphics card is full, but the voice can do without it (ADR 56):
    for who listens, not to prepare books behind their back."""
    write_doc_files("doc-queued", [make_chunk(0, block_id="q")])
    write_doc_files("doc-playing", [make_chunk(0, block_id="p")])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, cpu_first=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-queued", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-playing", "kokoro", "v1", background_synthesis=False)
        await mgr.fresh_status("kokoro")
        mgr.vram_pressure = True
        assert await sched._next_job("kokoro", set()) is None, "nobody listens"
        sched.resume("doc-playing")
        async with asyncio.timeout(10):
            while not kokoro.synth_calls:
                await asyncio.sleep(0.02)
        assert await _drain_ids(sched) in ([], ["chunk-00000"]), "nothing of the queued book"
        assert await sched._next_job("kokoro", set(), assigned_doc_id="doc-queued") is None
        kokoro.on_cpu = False
        await mgr.fresh_status("kokoro")
        assert await sched._next_job("kokoro", set()) is None, "a voice on the graphics card waits"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_the_banner_says_why_the_book_that_is_listened_to_stops(data_dir, tmp_path):
    """The queue goes on, with a voice whose place is the CPU, but the book that
    is listened to needs room on the graphics card."""
    for doc_id in ("doc-queued", "doc-playing"):
        write_doc_files(doc_id, [make_chunk(0, block_id=doc_id)])
    on_cpu = FakeEngine("cpuk", "http://cpuk.test", coresident=True, device="cpu")
    on_card = FakeEngine("cardk", "http://cardk.test", coresident=True, vram_used_mb=1000)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [on_cpu, on_card])
    try:
        await insert_doc(db, "doc-queued", "cpuk", "v1", queue_position=0)
        await insert_doc(db, "doc-playing", "cardk", "v1", background_synthesis=False)
        on_cpu.do_load()
        for iid in ("cpuk", "cardk"):
            await mgr.fresh_status(iid)
        mgr.vram_pressure = True
        assert mgr.books_wait("cardk") and not mgr.books_wait("cpuk")
        assert not await sched.playing_waits(), "nobody listens"
        sched.resume("doc-playing")
        assert not await sched.held() and await sched.playing_waits()

        mgr._primary(mgr.configs["cardk"]).cache["reads_without_gpu"] = True
        assert not await sched.playing_waits(), "it is read on the CPU"
        mgr._primary(mgr.configs["cardk"]).cache["reads_without_gpu"] = False
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize(
    "made, mode, says",
    [
        ([], "stream", True),
        ([3, 4, 5], "stream", False),
        ([3, 5], "stream", False),  # the other one is a footnote, which is skipped
        ([3, 4], "stream", True),
        ([0, 1, 2], "full", True),
        ([3, 4, 5], "full", False),
    ],
)
async def test_the_banner_only_shows_when_the_listener_misses_something(data_dir, tmp_path, made, mode, says):
    """From where they are on: what lies before it, they don't wait for."""
    voice = FakeEngine("cardk", "http://cardk.test", coresident=True, vram_used_mb=1000)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [voice])
    chunks = [make_chunk(i, block_id="note" if i == 4 else "b0") for i in range(6)]
    write_doc_files("doc", chunks, blocks=[{"id": "note", "kind": "footnote"}])
    try:
        await insert_doc(
            db, "doc", "cardk", "v1", background_synthesis=False, audio_mode=mode, position_sentence_id="b0:s3",
        )
        await write(db, "UPDATE documents SET skip_footnotes = 1")
        for i in made:
            path = audio_store.opus_path("doc", "cardk", "v1", 1.0, chunks[i]["id"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.with_suffix(".json").write_text(json.dumps({"text_hash": chunks[i]["text_hash"], "duration_s": 1.0}))
            path.write_bytes(b"opus")
            await audio_store.set_status(db, "doc", chunks[i]["id"], "cardk", "v1", 1.0, "ready", duration_s=1.0)
        await mgr.fresh_status("cardk")
        sched._mark_playing("doc")
        mgr.vram_pressure = True
        assert await sched.playing_waits() is says
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_without_room_for_the_voice_only_who_listens_gets_audio_until_there_is(data_dir, tmp_path, monkeypatch):
    """The card isn't over its limit, but the voice doesn't fit any more: from
    a cold start the queue waits, and goes on by itself."""
    import app.services.scheduler as scheduler_mod

    monkeypatch.setattr(scheduler_mod, "IDLE_POLL_S", 0.02)
    write_doc_files("doc-queued", [make_chunk(i, block_id="q") for i in range(3)])
    write_doc_files("doc-playing", [make_chunk(0, block_id="p", text="For who listens.")])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, cpu_first=True, vram_used_mb=1000)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    mgr.vram_reserve_mb = 4096
    mgr.vram_reader = FakeVramReader(VramUsage(used_mb=15400, total_mb=20000))
    try:
        await insert_doc(db, "doc-queued", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-playing", "kokoro", "v1", background_synthesis=False)
        await mgr.fresh_status("kokoro")
        assert await sched.held()
        await sched.start()
        await asyncio.sleep(0.2)
        assert (kokoro.load_calls, kokoro.synth_calls) == (0, [])
        sched.resume("doc-playing")
        async with asyncio.timeout(10):
            while not kokoro.synth_calls:
                await asyncio.sleep(0.02)
        await asyncio.sleep(0.2)
        assert [c[0] for c in kokoro.synth_calls] == ["For who listens."]
        assert sched.active_doc_ids() == {"doc-playing"} and await sched.held()

        mgr.vram_reader.usage = VramUsage(used_mb=1000, total_mb=20000)
        await mgr._vram_tick()
        assert not await sched.held()
        async with asyncio.timeout(10):
            while len(kokoro.synth_calls) < 4:
                await asyncio.sleep(0.02)
        assert kokoro.gpu_calls == 1
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize("prepare_from", [None, "b0:s6"])
async def test_under_vram_pressure_a_downloaded_book_is_only_read_ahead_of_the_listener(
    data_dir, tmp_path, monkeypatch, prepare_from
):
    """Preparing it to the end on the CPU would slow down the game. Also when
    it is prepared from a later point than where the listener is."""
    _lookahead_units(monkeypatch)  # buffer = 4 chunks
    write_doc_files("doc-full", [_lookahead_chunk(i) for i in range(10)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, cpu_first=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-full", "kokoro", "v1", audio_mode="full", position_sentence_id="b0:s1")
        await write(db, "UPDATE documents SET prepare_from_sentence_id = ?", (prepare_from,))
        await mgr.fresh_status("kokoro")
        sched._playing["doc-full"] = time.monotonic()
        mgr.vram_pressure = True
        assert await _drain_ids(sched) == [f"chunk-{i:05d}" for i in range(1, 5)]
        mgr.vram_pressure = False
        assert len(await _drain_ids(sched)) > 4, "the rest once there is room again"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_downloads_paused_gates_queued_docs_but_not_the_playing_one(data_dir, tmp_path):
    """"Pause all downloads": a queued, non-playing doc yields no job (neither
    through the whole-queue path nor the claimed-doc path), the playing doc
    is synthesized exactly as before, and resuming brings the queued doc
    back."""
    write_doc_files("doc-queued", [make_chunk(0, block_id="q")])
    write_doc_files("doc-playing", [make_chunk(0, block_id="p")])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-queued", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-playing", "kokoro", "v1", background_synthesis=False)

        sched.set_downloads_paused(True)
        assert sched.downloads_paused is True
        assert await sched._next_job("kokoro", set()) is None  # queued only: nothing
        assert await sched._queue.next_job("kokoro", set(), assigned_doc_id="doc-queued") is None

        sched._playing["doc-playing"] = time.monotonic()
        job = await sched._next_job("kokoro", set())
        assert job["doc"]["id"] == "doc-playing"
        job2 = await sched._next_job("kokoro", {job["key"]})
        assert job2 is None  # the queued doc stays untouched while paused

        sched.set_downloads_paused(False)
        job3 = await sched._next_job("kokoro", {job["key"]})
        assert job3["doc"]["id"] == "doc-queued"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_scheduler_start_restores_persisted_downloads_paused(data_dir, tmp_path):
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await write(db, "UPDATE settings SET downloads_paused = 1 WHERE id = 1")
        assert sched.downloads_paused is False
        await sched.start()
        assert sched.downloads_paused is True
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize("gate", ["vram_pressure", "downloads_paused"])
async def test_background_instances_stay_idle_while_gated_then_claim_the_top_book(
    data_dir, tmp_path, gate, monkeypatch
):
    """Parallel prepare sanity: with a pool of 3, vram_pressure and
    downloads_paused each keep every background instance
    (and the reserved one) from claiming a queued book; lifting the gate
    makes both background instances claim the SAME top-ranked book (one
    book at a time, ADR 36)."""
    chunks_a = [make_chunk(i, block_id="a", text="Hello there friend") for i in range(2)]
    chunks_b = [make_chunk(i, block_id="b", text="Hello there friend") for i in range(2)]
    write_doc_files("doc-a", chunks_a)
    write_doc_files("doc-b", chunks_b)
    r0 = FakeEngine("kokoro", "http://kokoro-0.test", coresident=True)
    r1 = FakeEngine("kokoro", "http://kokoro-1.test", coresident=True)
    r2 = FakeEngine("kokoro", "http://kokoro-2.test", coresident=True)
    db, bus, mgr, sched = await make_pool_scheduler(tmp_path, [r0, r1, r2])
    try:
        await insert_doc(db, "doc-a", "kokoro", "v1", queue_position=0)
        await insert_doc(db, "doc-b", "kokoro", "v1", queue_position=1)
        from app.services import scheduler as scheduler_mod

        monkeypatch.setattr(scheduler_mod, "ENGINE_CONCURRENCY", {"kokoro": 1})
        hold = asyncio.Event()
        started: list[tuple[str, str]] = []

        async def held(instance_id, text, *a, **k):
            started.append((instance_id, text))
            await hold.wait()

        mgr.synthesize_instance = held
        await sched.start()
        if gate == "vram_pressure":
            mgr.vram_pressure = True
        else:
            sched.set_downloads_paused(True)
        await asyncio.sleep(0.4)
        assert sched._claimed_docs == {}
        assert started == []  # nothing dispatched while gated

        if gate == "vram_pressure":
            mgr.vram_pressure = False
        else:
            sched.set_downloads_paused(False)
        sched.wake_all_engines()

        # Both of the top book's chunks go out, to two different instances;
        # doc-b waits its turn.
        assert await _wait_until(lambda: len(started) == 2, timeout=10.0)
        await asyncio.sleep(0.2)
        assert len(started) == 2 and len({i for i, _t in started}) == 2
        in_flight = {k[:2] for r in sched._reserved.values() for k in r}
        assert in_flight == {("doc-a", c["id"]) for c in chunks_a}
        assert "doc-b" not in sched._claimed_docs
        hold.set()
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize("skip", [True, False])
def test_reference_chunk_gated_by_skip_references(skip):
    from app.services.scheduler.queue_selection import QueueSelector

    row = {"skip_captions": 1, "skip_footnotes": 1, "skip_tables": 1, "skip_front_matter": 1, "skip_references": int(skip)}
    assert QueueSelector.is_skipped(None, {"block_id": "r"}, {"r": "reference"}, row) is skip


# -- voice switch and CPU concurrency (#74) ---------------------------------


class _OneAtATimeEngine(FakeEngine):
    """Like `engines/common/server.py`: one part is generated at a time and
    can't be interrupted, requests waiting for their turn are dropped when
    the caller hangs up. `release()` lets the running part finish."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.started: list[tuple[str, str]] = []  # (voice, text), generation order
        self.waiting = 0
        self._busy = asyncio.Lock()
        self._gate = asyncio.Semaphore(0)

    def release(self) -> None:
        self._gate.release()

    async def _generate(self, body: dict) -> httpx.Response:
        try:
            self.started.append((body["voice"], body["text"]))
            await self._gate.acquire()
            return httpx.Response(200, json=self.do_synthesize(body["text"], body["voice"], 1.0))
        finally:
            self._busy.release()

    async def handle_async(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != "/synthesize":
            return self.handle(request)
        self.waiting += 1
        try:
            await self._busy.acquire()
        finally:
            self.waiting -= 1
        return await asyncio.shield(asyncio.ensure_future(self._generate(json.loads(request.content))))


async def _make_one_at_a_time_scheduler(tmp_path, device: str):
    eng = _OneAtATimeEngine(
        "kokoro", "http://kokoro.test", coresident=True, device=device, initially_loaded=True,
    )
    db = await open_db(tmp_path / "test.sqlite")
    cfg = EngineConfig(id="kokoro", display_name="kokoro", url=eng.base_url, coresident=True)
    mgr = EngineManager(EventBus(), [cfg], transport=httpx.MockTransport(eng.handle_async))
    return eng, db, mgr, Scheduler(db, mgr.bus, mgr)


async def test_voice_switch_waits_for_at_most_one_old_part(data_dir, tmp_path):
    write_doc_files("doc-1", [make_chunk(i) for i in range(8)])
    write_doc_files("doc-2", [make_chunk(i) for i in range(2)])
    eng, db, mgr, sched = await _make_one_at_a_time_scheduler(tmp_path, "cuda")
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", background_synthesis=False, audio_mode="save")
        sched.resume("doc-1")
        assert await _wait_until(lambda: len(eng.started) == 1 and eng.waiting == 2)

        await write(db, "UPDATE documents SET voice_id = 'v2' WHERE id = 'doc-1'")
        sched.retarget("doc-1")
        # The new voice is requested before any old part has finished.
        assert await _wait_until(lambda: {k[3] for k in sched._reserved["kokoro"]} == {"v2"})
        eng.release()
        assert await _wait_until(lambda: len(eng.started) == 2)
        assert [v for v, _ in eng.started] == ["v1", "v2"]
        assert eng.started[1][1] == make_chunk(0)["normalized_text"]

        rows = await db.execute_fetchall(
            "SELECT status, attempts, error FROM chunk_audio WHERE voice_id = 'v1'"
        )
        assert rows and all(tuple(r) == ("pending", 0, None) for r in rows)
        assert not sched._outdated_jobs
        # And the loop survived its jobs being cancelled.
        for _ in range(8):
            eng.release()
        assert await _wait_until(lambda: len(eng.started) == 9)
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_voice_switch_leaves_other_books_alone(data_dir, tmp_path):
    write_doc_files("doc-1", [make_chunk(0)])
    write_doc_files("doc-2", [make_chunk(i) for i in range(4)])
    eng, db, mgr, sched = await _make_one_at_a_time_scheduler(tmp_path, "cuda")
    try:
        await insert_doc(db, "doc-1", "kokoro", "v2", background_synthesis=False)
        await insert_doc(db, "doc-2", "kokoro", "v1", queue_position=0)
        sched.retarget("doc-2")
        assert await _wait_until(lambda: len(sched._reserved.get("kokoro", ())) == 3)
        before = set(sched._job_tasks)
        await sched._retarget_async("doc-1")
        # Same voice: a plain retarget (every seek does one) cancels nothing.
        await sched._retarget_async("doc-2")
        await asyncio.sleep(0.05)
        assert set(sched._job_tasks) == before and not sched._outdated_jobs
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_cpu_engine_gets_one_part_at_a_time_while_a_book_plays(data_dir, tmp_path):
    """Several at once keep a GPU busy; on a CPU they compete with the part
    the listener is waiting for. Preparing with nobody listening, and GPUs,
    are unchanged."""
    write_doc_files("doc-1", [make_chunk(i) for i in range(8)])
    eng, db, mgr, sched = await _make_one_at_a_time_scheduler(tmp_path, "cpu")
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", background_synthesis=False)
        sched.resume("doc-1")
        assert await _wait_until(lambda: len(eng.started) == 1)
        await asyncio.sleep(0.1)
        assert len(sched._reserved["kokoro"]) == 1

        eng.release()
        assert await _wait_until(lambda: len(eng.started) == 2)
        assert [t for _, t in eng.started] == [make_chunk(i)["normalized_text"] for i in range(2)]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize(("device", "playing", "expected"), [
    ("cpu", True, 1), ("cpu", False, 3), ("cuda", True, 3), ("cuda", False, 3),
])
async def test_concurrency_depends_on_the_device_and_on_playing(data_dir, tmp_path, device, playing, expected):
    _eng, db, mgr, sched = await _make_one_at_a_time_scheduler(tmp_path, device)
    try:
        await mgr.fresh_status("kokoro")
        if playing:
            sched._mark_playing("doc-1")
        assert sched._dispatcher.concurrency("kokoro", "kokoro") == expected
    finally:
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize(("env", "expected"), [("gpu", 3), ("cpu", 1)])
async def test_concurrency_before_the_engine_has_loaded(data_dir, tmp_path, monkeypatch, env, expected):
    """An engine that hasn't loaded reports "cpu" whatever it will run on."""
    monkeypatch.setenv("KOTOBA_DEVICE", env)
    eng, db, mgr, sched = await _make_one_at_a_time_scheduler(tmp_path, "cpu")
    try:
        eng.do_unload()
        await mgr.fresh_status("kokoro")
        sched._mark_playing("doc-1")
        assert sched._dispatcher.concurrency("kokoro", "kokoro") == expected
    finally:
        await mgr.stop()
        await db.close()


async def test_an_engine_that_starts_on_the_cpu_gets_one_part_at_a_time(data_dir, tmp_path, monkeypatch):
    """Also before it is loaded: the first Play is the one that waits for it."""
    monkeypatch.setenv("KOTOBA_DEVICE", "gpu")
    monkeypatch.setenv("KOTOBA_ENGINE_STARTS_LATER", "1")
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, cpu_first=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    speeds = {"kokoro:cpu": 5.0, "kokoro:gpu": 60.0}
    mgr.speed = type("Speed", (), {"latest": lambda self, key: speeds[key], "record": lambda self, key, *a: made.append(key)})()  # type: ignore[assignment]
    made: list[str] = []

    async def now() -> tuple[int, float | None]:
        await mgr.fresh_status("kokoro")
        return sched._dispatcher.concurrency("kokoro", "kokoro"), mgr.synth_speed_x("kokoro")

    try:
        sched._mark_playing("doc-1")
        kokoro.set_unreachable(True)
        assert await now() == (1, 5.0), "still starting"
        kokoro.set_unreachable(False)
        assert await now() == (1, 5.0), "not loaded yet"
        await mgr.acquire("kokoro")
        assert await now() == (1, 5.0)
        kokoro.slow_move = True
        cfg = mgr.configs["kokoro"]
        await mgr._move_to_gpu(cfg, mgr._primary(cfg))
        assert await now() == (1, 5.0), "still on the CPU"
        await mgr.synthesize("kokoro", "Hello there.", "v1", 1.0)
        assert made == [], "made on the CPU or on the card: that says nothing"
        kokoro.end_move()
        assert await now() == (3, 60.0)
        await mgr.synthesize("kokoro", "Hello there.", "v1", 1.0)
        assert made == ["kokoro:gpu"]
        kokoro.restart()
        assert await now() == (1, 5.0)
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_stop_waits_until_the_parts_being_made_recorded_how_they_ended(data_dir, tmp_path):
    """They used to do that after the caller had closed the database: an error
    in the log, and parts marked as being made that nobody is making."""
    write_doc_files("doc-1", [make_chunk(0)])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        started = asyncio.Event()

        async def never(*_args, **_kwargs):
            started.set()
            await asyncio.sleep(60)

        mgr.synthesize_instance = never
        sched.retarget("doc-1")
        await asyncio.wait_for(started.wait(), 5)
        assert sched._job_tasks
        await sched.stop()
        assert not sched._job_tasks
        rows = await db.execute_fetchall("SELECT status FROM chunk_audio")
        assert "synthesizing" not in [r["status"] for r in rows]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize("others", ["over the limit", "little"])
@pytest.mark.parametrize("who", ["queued", "listening"])
async def test_a_voice_too_big_for_the_graphics_card_fails_and_says_so(data_dir, tmp_path, monkeypatch, who, others):
    """A voice that only runs there: the book, or who listens, waited without end."""
    monkeypatch.setenv("KOTOBA_DEVICE", "gpu")
    monkeypatch.setattr(scheduler_mod, "IDLE_POLL_S", 0.02)
    voice = FakeEngine("big", "http://big.test", coresident=True, vram_used_mb=7800)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [voice])
    mgr.configs["big"].expected_vram_mb = 7800
    mgr._expected_vram_mb["big"] = 7800.0
    mgr.vram_reserve_mb = 4096
    mgr.vram_reader = FakeVramReader(VramUsage(used_mb=500 if others == "little" else 6000, total_mb=8192))
    stuck: list[str] = []

    async def told(doc_id: str) -> None:
        stuck.append(doc_id)

    sched.add_stuck_listener(told)
    write_doc_files("d", [make_chunk(i) for i in range(3)])
    try:
        await insert_doc(
            db, "d", "big", "v1",
            **({"queue_position": 0} if who == "queued" else {"background_synthesis": False}),
        )
        await mgr.fresh_status("big")
        await mgr._vram_tick()
        await sched.start()
        sched.retarget("d") if who == "queued" else sched.resume("d")
        async with asyncio.timeout(5):
            while len(rows := await db.execute_fetchall("SELECT error FROM chunk_audio WHERE status = 'failed'")) < 3:
                await asyncio.sleep(0.02)
        assert {r["error"] for r in rows} == {
            "big needs 7.6 GB of memory on the graphics card, and Kotoba can use 4.0 GB of it at most"
        }
        assert voice.load_calls == 0
        async with asyncio.timeout(5):
            while not stuck:
                await asyncio.sleep(0.02)
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize("over", [True, False])
async def test_a_part_for_who_listens_is_made_once_the_card_is_under_its_limit(data_dir, tmp_path, over):
    voice = FakeEngine("cardk", "http://cardk.test", coresident=True, vram_used_mb=1000)
    write_doc_files("doc", [make_chunk(0)])
    db, bus, mgr, sched = await make_scheduler(tmp_path, [voice])
    try:
        await insert_doc(db, "doc", "cardk", "v1", background_synthesis=False)
        await mgr.acquire("cardk")
        mgr.vram_pressure, mgr._over_limit = True, over
        sched._mark_playing("doc")
        sched.touch("doc")
        reserved: set = set()
        job = await sched._next_job("cardk", reserved)
        assert (job is None) is over
        assert await sched.playing_waits() is over
        if job:
            await sched._run_job("cardk", job, reserved)
            assert voice.synth_calls
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_the_banner_goes_when_the_listener_goes_back_to_what_is_made(data_dir, tmp_path, monkeypatch):
    """What was asked for ahead stays in the list, but nobody waits for it."""
    voice = FakeEngine("cardk", "http://cardk.test", coresident=True, vram_used_mb=1000)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [voice])
    a_minute = "word " * int(60 * scheduler_mod.ESTIMATED_CHARS_PER_S / 5)
    chunks = [
        make_chunk(i, text=f"{a_minute}{i:02d}.", block_id="note" if i == 31 else "b0") for i in range(40)
    ]
    write_doc_files("doc", chunks, blocks=[{"id": "note", "kind": "footnote"}])
    monkeypatch.setattr(sched, "retarget", lambda _d: None)

    async def make(i: int) -> None:
        path = audio_store.opus_path("doc", "cardk", "v1", 1.0, chunks[i]["id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.with_suffix(".json").write_text(json.dumps({"text_hash": chunks[i]["text_hash"], "duration_s": 60.0}))
        path.write_bytes(b"opus")
        await audio_store.set_status(db, "doc", chunks[i]["id"], "cardk", "v1", 1.0, "ready", duration_s=60.0)

    async def says(*asked: int) -> bool:
        sched.priority("doc", [chunks[i]["id"] for i in asked])
        return await sched.playing_waits()

    try:
        await insert_doc(db, "doc", "cardk", "v1", background_synthesis=False, audio_mode="save", position_sentence_id="b0:s0")
        await write(db, "UPDATE documents SET skip_footnotes = 1")
        for i in range(20):
            await make(i)
        await mgr.fresh_status("cardk")
        mgr.vram_pressure = True
        assert not await says(0, 1, 2)
        # The place is only saved while it plays: it still says the start.
        assert await says(30, 32, 33)
        assert not await says(0, 1, 2)
        assert await says(30, 32, 33)
        await make(30)
        assert await says(30, 32, 33), "the next one, after the footnote"
        reserved: set = set()
        assert not await says(0, 1, 2)
        mgr.vram_pressure = False
        job = await sched._next_job("cardk", reserved)
        assert job["chunk"]["index"] == 32, "it is still made"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize("restarted", [False, True])
async def test_parts_that_failed_because_the_voice_was_too_big_go_on_once_it_fits(data_dir, tmp_path, monkeypatch, restarted):
    """ "Video memory to keep free" was set too high for a moment, and the whole
    book had failed. Other failures stay."""
    monkeypatch.setenv("KOTOBA_DEVICE", "gpu")
    monkeypatch.setattr(scheduler_mod, "IDLE_POLL_S", 0.02)
    voice = FakeEngine("big", "http://big.test", coresident=True, vram_used_mb=7800)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [voice])
    mgr.configs["big"].expected_vram_mb = 7800
    mgr._expected_vram_mb["big"] = 7800.0
    mgr.vram_reader = FakeVramReader(VramUsage(used_mb=500, total_mb=16384))
    told: list[str] = []

    async def tell(doc_id: str) -> None:
        told.append(doc_id)

    async def failed() -> list[str]:
        return [r["error"] for r in await db.execute_fetchall("SELECT error FROM chunk_audio WHERE status = 'failed'")]

    async def reserve(mb: int) -> None:
        await write(db, "UPDATE settings SET vram_reserve_mb = ?", (mb,))
        mgr.set_vram_reserve_mb(mb)

    sched.add_stuck_listener(tell)
    write_doc_files("d", [make_chunk(i) for i in range(4)])
    try:
        await reserve(12000)
        await insert_doc(db, "d", "big", "v1", queue_position=0)
        await audio_store.set_status(db, "d", "chunk-00003", "big", "v1", 1.0, "failed", error="400: no", attempts=3)
        await mgr.fresh_status("big")
        await mgr._vram_tick()
        await sched.start()
        sched.retarget("d")
        async with asyncio.timeout(5):
            while len(await failed()) < 4:
                await asyncio.sleep(0.02)
        await reserve(11000)  # still too much
        await asyncio.sleep(0.2)
        assert len(await failed()) == 4 and voice.load_calls == 0
        told.clear()
        if restarted:
            await sched.stop()
            sched = Scheduler(db, bus, mgr)
            sched.add_stuck_listener(tell)
        await reserve(4096)
        if restarted:
            await sched.start()
        async with asyncio.timeout(5):
            while len(voice.synth_calls) < 3 or len(await failed()) > 1:
                await asyncio.sleep(0.02)
        assert await failed() == ["400: no"]
        assert "d" in told, "the Queue page hears it"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_parts_for_the_graphics_card_that_is_still_coming_wait(data_dir, tmp_path, monkeypatch):
    write_doc_files("doc-1", [make_chunk(i) for i in range(2)])
    db, bus, mgr, sched = await make_scheduler(tmp_path, [FakeEngine("kokoro", "http://kokoro.test", coresident=True)])
    try:
        await insert_doc(db, "doc-1", "voxcpm", "v1")
        monkeypatch.setenv("KOTOBA_CARD_LATER", "1")
        sched.touch("doc-1")
        sched.priority("doc-1", ["chunk-00000"])
        await asyncio.sleep(0.3)
        assert "voxcpm" not in sched._tasks
        rows = await db.execute_fetchall("SELECT status, attempts FROM chunk_audio WHERE status = 'failed' OR attempts > 0")
        assert not list(rows)
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()
