"""Bugs the chaos tests (`tests/chaos/`, `docs/chaos-testing-plan.md`)
found, kept as small deterministic regression tests. All are fixed. Pin a
new finding here with `xfail(strict=True)` until its fix lands.
"""

from __future__ import annotations

import asyncio
import contextlib

import httpx
import pytest

from app.config import EngineConfig
from app.db import open_db
from app.services import audio_store, part_synthesis
from app.services import engines as engines_mod
from app.services.engines import EngineManager
from app.services.events import EventBus
from app.services.scheduler import MAX_ATTEMPTS, TRANSIENT_ERROR_PREFIX, Scheduler
from tests.chaos.policy import ChaosPolicy, chaos_transport
from tests.fake_engine import FakeEngine
from tests.test_scheduler import insert_doc, make_chunk, write_doc_files


async def _scheduler(tmp_path, policy: ChaosPolicy):
    engine = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    db = await open_db(tmp_path / "test.sqlite")
    bus = EventBus()
    cfg = EngineConfig(id="kokoro", display_name="kokoro", url=engine.base_url, coresident=True)
    mgr = EngineManager(bus, [cfg], transport=chaos_transport([engine], policy))
    return db, mgr, Scheduler(db, bus, mgr)


async def test_engine_dying_mid_request_is_not_the_chunks_fault(data_dir, tmp_path, monkeypatch):
    """The engine process dies (OOM, GPU fault, killed) while answering:
    httpx raises `RemoteProtocolError`, not `ConnectError`. That is an
    engine-side failure like any other connection error, so the part must
    stay retryable (pending, or failed with the `[transient]` tag that
    `reset_failed_for_engine` heals once the engine is back), not end up
    permanently failed after `MAX_ATTEMPTS` engine crashes."""
    monkeypatch.setattr(engines_mod, "SYNTH_BACKOFF_S", 0.0)
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    policy = ChaosPolicy(seed=0, fault_rate=1.0, storm_calls=10**6, faults=("drop",))
    db, mgr, sched = await _scheduler(tmp_path, policy)
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        for _ in range(MAX_ATTEMPTS):
            job = await sched._next_job("kokoro", set())
            assert job is not None
            await sched._run_job("kokoro", job, set())
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "pending" or (row["error"] or "").startswith(TRANSIENT_ERROR_PREFIX), (
            dict(row)
        )
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_empty_engine_audio_is_not_saved_as_a_part(data_dir, tmp_path):
    """A real engine sends zero samples when the model's output is all
    below `trim_silence`'s threshold (`engines/common/audio.py`). The api
    currently records that as a `degraded` part with a header-only Ogg file
    (ffprobe: "End of file") and never redoes it: that sentence is silently
    missing from the book. It should count as a failed attempt instead."""
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    policy = ChaosPolicy(seed=0, fault_rate=1.0, storm_calls=1, faults=("empty_wav",))
    db, mgr, sched = await _scheduler(tmp_path, policy)
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        job = await sched._next_job("kokoro", set())
        await sched._run_job("kokoro", job, set())
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] not in ("ready", "degraded"), dict(row)
        assert not audio_store.opus_path("doc-1", "kokoro", "v1", 1.0, chunk["id"]).exists()
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_disk_write_failure_does_not_fail_parts_for_good(data_dir, tmp_path, monkeypatch):
    """The disk is full (or the data folder briefly read-only) while a book
    is generated. Writing each part fails with OSError, and the scheduler
    runs through every part's `MAX_ATTEMPTS` within seconds; the parts end
    `failed` without the `[transient]` tag, so nothing retries them once
    there is room again. Like an unreachable engine, a disk error is not
    the part's fault and should stay retryable."""
    import os

    if os.geteuid() == 0:
        pytest.skip("root ignores a read-only folder")
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    policy = ChaosPolicy(seed=0, fault_rate=0.0)
    db, mgr, sched = await _scheduler(tmp_path, policy)
    # The real thing, not a stub: the part's audio folder can't be written.
    audio_dir = audio_store.chunk_audio_dir("doc-1", "kokoro", "v1", 1.0)
    audio_dir.mkdir(parents=True)
    audio_dir.chmod(0o555)
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        for _ in range(MAX_ATTEMPTS):
            job = await sched._next_job("kokoro", set())
            assert job is not None
            await sched._run_job("kokoro", job, set())
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "pending" or (row["error"] or "").startswith(TRANSIENT_ERROR_PREFIX), (
            dict(row)
        )
    finally:
        audio_dir.chmod(0o755)
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_imports_keep_working_after_an_extraction_worker_dies(client):
    """An extraction worker process dies (the OOM killer, a pdfium crash).
    `concurrent.futures` then marks the whole `ProcessPoolExecutor` broken,
    and `extraction.py` never makes a new one: every later upload and
    library import fails with "A child process terminated abruptly, the
    process pool is not usable anymore" until Kotoba is restarted."""
    from tests.chaos.test_worker_death import worker_death_scenario

    await worker_death_scenario(client)


class _StuckEngine:
    """`EngineManager` stand-in whose synthesis never answers (cancel) or
    fails (engine down)."""

    def __init__(self, fail: bool) -> None:
        self.fail = fail
        self.started = asyncio.Event()

    async def synthesize(self, *args, **kwargs):
        self.started.set()
        if self.fail:
            raise engines_mod.EngineUnreachableError("could not reach engine 'kokoro'")
        await asyncio.Event().wait()


@pytest.mark.parametrize("how", ["cancelled", "engine down"])
async def test_an_export_that_stops_mid_part_does_not_leave_it_synthesizing(data_dir, tmp_path, how):
    """An export synthesizes missing parts itself and marks each
    `synthesizing` first. Cancelled mid-part (the user's Cancel button), or
    failing because the engine is unreachable, it left the mark behind: the
    book's progress counted a part as being made that nobody was making,
    until something generated the book again."""

    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    db = await open_db(tmp_path / "test.sqlite")
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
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
        assert row is None or row["status"] != "synthesizing", dict(row)
    finally:
        await db.close()


async def _land(doc_id, chunk):
    await audio_store.write(
        doc_id=doc_id, chunk_id=chunk["id"], engine_id="kokoro", voice_id="v1", speed=1.0,
        synth=audio_store.silent_synth(), words=[], timing_source="none", text_hash=chunk["text_hash"],
        degraded=False,
    )


async def test_an_export_does_not_remake_a_part_the_queue_made_meanwhile(data_dir, tmp_path):

    class NoEngine:
        async def synthesize(self, *args, **kwargs):
            raise AssertionError("the part already has its audio")

    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    db = await open_db(tmp_path / "test.sqlite")
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        await _land("doc-1", chunk)
        await audio_store.set_status(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0, "ready")
        await part_synthesis.make_part(
            db=db, engines=NoEngine(), doc_id="doc-1", chunk=chunk, engine_id="kokoro", voice_id="v1",
        )
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "ready"
    finally:
        await db.close()


async def test_a_cancelled_export_keeps_audio_that_landed(data_dir, tmp_path):
    """`pending` with its audio on disk is a part the queue never redoes."""

    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    db = await open_db(tmp_path / "test.sqlite")
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        task = asyncio.create_task(part_synthesis.make_part(
            db=db, engines=_StuckEngine(fail=False), doc_id="doc-1", chunk=chunk,
            engine_id="kokoro", voice_id="v1",
        ))
        await asyncio.sleep(0.05)
        await _land("doc-1", chunk)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] in ("ready", "degraded")
        assert row["path"]
    finally:
        await db.close()


async def test_a_part_dropped_by_a_trashed_book_is_not_left_synthesizing(data_dir, tmp_path):
    """Trashing a book drops the part being made; restored, the book showed
    it as being made until the next restart."""
    engine = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    cfg = EngineConfig(id="kokoro", display_name="kokoro", url=engine.base_url, coresident=True)
    db = await open_db(tmp_path / "test.sqlite")
    bus = EventBus()
    mgr = EngineManager(bus, [cfg], transport=httpx.MockTransport(engine.handle))
    sched = Scheduler(db, bus, mgr)
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        real = mgr.synthesize_instance

        async def trashed_while_synthesizing(*args, **kwargs):
            synth = await real(*args, **kwargs)
            sched.stop_document("doc-1")
            return synth

        mgr.synthesize_instance = trashed_while_synthesizing
        key = ("doc-1", chunk["id"], "kokoro", "v1", 1.0)
        await sched._run_job(
            "kokoro",
            {"doc": {"id": "doc-1", "background_synthesis": 0}, "chunk": chunk, "voice_id": "v1", "speed": 1.0,
             "key": key},
            {key},
        )
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "pending"
    finally:
        await mgr.stop()
        await db.close()


async def _language_book(tmp_path):
    """A book with one part whose spoken text changes with the language
    ("1999"), and a scheduler that has already read its chunks."""
    from app.services import pronunciation
    from textpipe.normalize import normalize

    engine = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    cfg = EngineConfig(id="kokoro", display_name="kokoro", url=engine.base_url, coresident=True)
    db = await open_db(tmp_path / "test.sqlite")
    bus = EventBus()
    mgr = EngineManager(bus, [cfg], transport=httpx.MockTransport(engine.handle))
    sched = Scheduler(db, bus, mgr)
    sched.retarget = lambda doc_id: None  # these tests drive the scheduler by hand
    text = "In the year 1999 they met."
    spoken = normalize(text, "en").text
    chunk = {**make_chunk(0, text=text, normalized_text=spoken), "language": "en",
             "text_hash": pronunciation.chunk_hash(spoken)}
    write_doc_files("doc-1", [chunk])
    await insert_doc(db, "doc-1", "kokoro", "v1")
    job = await sched._next_job("kokoro", set())  # reads (and caches) the chunks
    assert job is not None and job["chunk"]["text_hash"] == chunk["text_hash"]
    return db, mgr, sched, job


async def _change_language(app_state_scheduler, db, language):
    """What `PATCH /api/docs/{id}/details {"language": ...}` does."""
    from app.config import get_docs_dir
    from app.services import doc_language

    changed = await doc_language.set_override(db, get_docs_dir() / "doc-1", "doc-1", language)
    assert changed
    app_state_scheduler.text_changed("doc-1")
    return changed


def _current_chunk():
    from app.services import chunk_store

    return chunk_store.load_chunks_sync("doc-1")[0]


async def test_a_language_change_while_playing_makes_the_new_text_once(data_dir, tmp_path):
    """#226: the scheduler kept the chunks from before the change. It made
    the part from the old text, the player's check against the new
    chunks deleted that audio as stale, and the scheduler made it again,
    forever, without counting an attempt; no other book got a turn."""
    db, mgr, sched, _ = await _language_book(tmp_path)
    try:
        await _change_language(sched, db, "fr")
        new = _current_chunk()
        job = await sched._next_job("kokoro", set())
        assert job is not None
        assert job["chunk"]["text_hash"] == new["text_hash"]
        await sched._run_job("kokoro", job, {job["key"]})
        assert audio_store.status(new, "doc-1", "kokoro", "v1", 1.0) == "ready"
        assert await sched._next_job("kokoro", set()) is None  # nothing left to make
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


async def test_a_part_made_from_text_that_changed_meanwhile_is_not_ready(data_dir, tmp_path):
    """#226: a part already being made when the language changes. Its audio
    says the old text: it must not be saved as `ready` (the player was told
    it was, found no file, and looped), and the part is made again from the
    new text. Each such round counts as an attempt, so a part whose text
    never settles fails instead of keeping the engine busy for good."""
    db, mgr, sched, job = await _language_book(tmp_path)
    try:
        events = []
        real_publish = sched.bus.publish

        async def publish(topic, kind, payload):
            events.append(kind)
            await real_publish(topic, kind, payload)

        sched.bus.publish = publish
        await _change_language(sched, db, "fr")
        await sched._run_job("kokoro", job, {job["key"]})  # the job from before the change
        new = _current_chunk()
        row = await audio_store.get_chunk_audio(db, "doc-1", new["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "pending" and row["attempts"] == 1, dict(row)
        assert "chunk.ready" not in events
        assert audio_store.status(new, "doc-1", "kokoro", "v1", 1.0) == "pending"

        again = await sched._next_job("kokoro", set())
        assert again is not None and again["chunk"]["text_hash"] == new["text_hash"]
        await sched._run_job("kokoro", again, {again["key"]})
        assert audio_store.status(new, "doc-1", "kokoro", "v1", 1.0) == "ready"

        # Text that keeps changing under its job fails after MAX_ATTEMPTS.
        stale = {**again, "chunk": {**again["chunk"], "text_hash": "gone"}}
        audio_store.opus_path("doc-1", "kokoro", "v1", 1.0, new["id"]).unlink()
        for _ in range(MAX_ATTEMPTS):
            await sched._run_job("kokoro", stale, {stale["key"]})
        row = await audio_store.get_chunk_audio(db, "doc-1", new["id"], "kokoro", "v1", 1.0)
        assert row["status"] == "failed", dict(row)
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()


@pytest.mark.parametrize("cancelled", [True, False])
async def test_a_part_that_landed_just_before_its_text_changed_is_not_ready(data_dir, tmp_path, cancelled):
    """Its audio was written, its row not yet: whoever changed the text had
    nothing to put back, and the row then said `ready` for the old text."""
    db, mgr, sched, job = await _language_book(tmp_path)
    try:
        at_the_row = audio_store.set_status

        async def text_changes_first(*args, **kwargs):
            if args[6] in ("ready", "degraded") and not changed:
                changed.append(1)
                sched._job_tasks[job["key"]] = asyncio.current_task() if cancelled else asyncio.create_task(asyncio.sleep(0))
                await _change_language(sched, db, "fr")
            await at_the_row(*args, **kwargs)

        changed: list = []
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(audio_store, "set_status", text_changes_first)
            making = asyncio.create_task(sched._run_job("kokoro", job, {job["key"]}))
            await asyncio.gather(making, return_exceptions=True)
        assert changed and making.cancelled() == cancelled
        assert audio_store.status(_current_chunk(), "doc-1", "kokoro", "v1", 1.0) == "pending"
        row = await audio_store.get_chunk_audio(db, "doc-1", job["chunk"]["id"], "kokoro", "v1", 1.0)
        assert row is None or row["status"] == "pending", dict(row)
    finally:
        await sched.stop()
        await mgr.stop()
        await db.close()
