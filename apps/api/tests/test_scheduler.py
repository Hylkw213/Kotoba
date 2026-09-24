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
import time
import json

from app.config import EngineConfig, get_docs_dir
from app.db import open_db
from app.services import audio_store
from app.services.engines import EngineManager
from app.services.events import EventBus
from app.services.scheduler import Scheduler, reclassify_stale_degraded_chunks
from tests.fake_engine import FakeEngine, make_transport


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
):
    await db.execute(
        "INSERT INTO documents (id, title, filename, status, created_at, engine_id, voice_id, speed, "
        "skip_footnotes, skip_front_matter, position_sentence_id, background_synthesis, queue_position) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
        ),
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


async def test_run_job_high_speed_synthesizes_at_base_and_derives_via_atempo_chain(data_dir, tmp_path):
    """Regression test for the hybrid-native-speed-removal fix: every
    engine (even one whose /info reports supports_speed=True, like this
    FakeEngine's default) must only ever be asked to `/synthesize` at 1.0
    -- a 3.0x request synthesizes the 1.0 base once and derives 3.0x via a
    chained `ffmpeg atempo` (2.0 then 1.5, see `audio_store._atempo_
    factors`), never a native 3.0x call to the engine."""
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, timing_source="native")
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1", speed=3.0)
        sched.touch("doc-1")

        job = await sched._next_job("kokoro", set())
        assert job is not None
        assert job["speed"] == 3.0
        await sched._run_job("kokoro", job, set())

        # The engine itself was only ever asked to synthesize at 1.0.
        assert kokoro.synth_calls
        for _text, _voice, called_speed in kokoro.synth_calls:
            assert called_speed == 1.0

        base_row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert base_row is not None and base_row["status"] == "ready"
        assert audio_store.status(chunk, "doc-1", "kokoro", "v1", 1.0) == "ready"

        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 3.0)
        assert row["status"] == "ready"
        assert audio_store.status(chunk, "doc-1", "kokoro", "v1", 3.0) == "ready"

        sidecar = audio_store.read_sidecar("doc-1", "kokoro", "v1", 3.0, chunk["id"])
        assert sidecar is not None
        assert sidecar["derived_from"] == "1.0"

        base_sidecar = audio_store.read_sidecar("doc-1", "kokoro", "v1", 1.0, chunk["id"])
        assert abs(sidecar["duration_s"] - base_sidecar["duration_s"] / 3.0) < 1e-6
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_run_job_honors_engine_meta_degraded(data_dir, tmp_path):
    """Regression test: even when the scheduler's own duration-based
    `_guard_degraded` heuristic sees nothing wrong, the engine's own
    `meta.degraded=True` (e.g. a Chatterbox alignment-coverage or
    duration-bounds hit inside the engine container) must still land the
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
    ]
    write_doc_files(doc_id, chunks)
    db = await open_db(tmp_path / "test.sqlite")
    try:
        await insert_doc(db, doc_id, "kokoro", "v1")

        cases = [
            ("chunk-00000", duration_s, False),
            ("chunk-00001", duration_s, True),
            ("chunk-00002", 5.0, False),  # 5s for "hi" -- way out of bounds either way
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
        assert fixed == 1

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
    calls across a 200-chunk synthesis run, then asserting that many more
    dispatch calls once everything is done add *zero* further calls."""
    n = 200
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
        # these 50 calls would have re-scanned and re-verified all 200
        # already-ready chunks from disk (an extra 10,000 calls here).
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
    `docker compose stop engine-chatterbox`) must never burn MAX_ATTEMPTS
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


# ---- gpu_mode ("free the GPU") -------------------------------------------


async def test_scheduler_start_restores_persisted_gpu_mode(data_dir, tmp_path):
    """A process restart must not silently drop a persisted "paused"/
    "shared" choice back to "full" -- `EngineManager.gpu_mode` otherwise
    always starts at "full" in memory (see `Scheduler.start`)."""
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await db.execute("UPDATE settings SET gpu_mode = 'paused' WHERE id = 1")
        await db.commit()
        assert mgr.gpu_mode == "full"  # not yet restored

        await sched.start()

        assert mgr.gpu_mode == "paused"
        assert kokoro.loaded is False  # set_gpu_mode("paused") unloads immediately
        assert kokoro.unload_calls == 1
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_gpu_mode_paused_dispatches_nothing(data_dir, tmp_path):
    chunks = [make_chunk(i) for i in range(5)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")

        await mgr.set_gpu_mode("paused")
        assert await sched._next_job("kokoro", set()) is None
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_gpu_mode_shared_caps_lookahead_to_active_doc_only(data_dir, tmp_path):
    """In "shared" mode: only the actively-*playing* doc (rank_doc 0, per
    `_doc_rank_key`) gets speculative synthesis, and only up to
    `SHARED_MODE_MAX_LOOKAHEAD` chunks past the reading position -- a
    second, merely-queued document gets nothing at all."""
    active_chunks = [make_chunk(i) for i in range(10)]
    bg_chunks = [make_chunk(i, block_id="bg") for i in range(5)]
    write_doc_files("doc-active", active_chunks)
    write_doc_files("doc-bg", bg_chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(
            db, "doc-active", "kokoro", "v1", position_sentence_id="b0:s3", background_synthesis=False
        )
        await insert_doc(db, "doc-bg", "kokoro", "v1")
        # Mark playing directly (not via `resume()`, which also calls
        # `retarget()` -- see the comment on
        # `test_priority_then_forward_fill_then_rest`) -- "actively-
        # playing" (per `_doc_rank_key`) is what ranks a doc first now,
        # not merely having been `touch()`ed.
        sched._playing["doc-active"] = time.monotonic()

        await mgr.set_gpu_mode("shared")

        reserved: set = set()
        order = []
        for _ in range(10):
            job = await sched._next_job("kokoro", reserved)
            if job is None:
                break
            order.append(job["chunk"]["id"])
            reserved.add(job["key"])

        # Only chunks [3, 3+SHARED_MODE_MAX_LOOKAHEAD) of the active doc --
        # nothing from doc-bg, nothing behind position 3, nothing beyond
        # the lookahead window.
        assert order == ["chunk-00003", "chunk-00004"]
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_gpu_mode_shared_honors_explicit_priority_on_background_doc(data_dir, tmp_path):
    """An explicit priority request (e.g. the user seeks into a background
    doc) is still honored in "shared" mode -- only *speculative* synthesis
    for non-active docs is suppressed."""
    active_chunks = [make_chunk(i) for i in range(3)]
    bg_chunks = [make_chunk(i, block_id="bg") for i in range(3)]
    write_doc_files("doc-active", active_chunks)
    write_doc_files("doc-bg", bg_chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-active", "kokoro", "v1")
        await insert_doc(db, "doc-bg", "kokoro", "v1")
        sched.touch("doc-bg")
        sched.touch("doc-active")
        sched._priority["doc-bg"] = ["chunk-00002"]

        await mgr.set_gpu_mode("shared")

        job = await sched._next_job("kokoro", set())
        assert job is not None
        assert job["doc"]["id"] == "doc-bg"
        assert job["chunk"]["id"] == "chunk-00002"
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_gpu_mode_full_is_unaffected_unbounded_lookahead(data_dir, tmp_path):
    """Sanity check that "full" (the default) keeps today's behavior: every
    not-yet-ready chunk of the active doc is eventually dispatched, not
    just the first couple past the position."""
    chunks = [make_chunk(i) for i in range(6)]
    write_doc_files("doc-1", chunks)
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True)
    db, bus, mgr, sched = await make_scheduler(tmp_path, [kokoro])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        sched.touch("doc-1")
        assert mgr.gpu_mode == "full"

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


async def test_active_doc_ids_empty_while_paused_or_under_vram_pressure(data_dir, tmp_path):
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

        await mgr.set_gpu_mode("paused")
        assert sched.active_doc_ids() == set()

        await mgr.set_gpu_mode("full")
        assert sched.active_doc_ids() == {"doc-1"}  # back to normal
        mgr.vram_pressure = True
        assert sched.active_doc_ids() == set()  # the governor's pause, not the user's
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
        sched._chunk_completions.append(now - 4.0)
        assert sched.recent_chunk_rate() is None  # only one sample -- no interval yet

        sched._chunk_completions.append(now)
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
        sched._chunk_completions.append(now - 10.0)
        sched._chunk_completions.append(now - 9.0)
        assert sched.recent_chunk_rate() is None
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

        await db.execute("UPDATE documents SET deleted_at = ? WHERE id = ?", ("2020-01-01T00:00:00+00:00", "doc-1"))
        await db.commit()

        assert await sched._next_job("kokoro", set()) is None
    finally:
        await db.close()
