"""Bugs the chaos tests (`tests/chaos/`, `docs/chaos-testing-plan.md`)
found, pinned down as small deterministic tests. Each is `xfail(strict=True)`
until its fix lands: the fix turns it into a pass, and strict makes the
"unexpectedly passed" fail the suite so the marker gets removed with it.
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest

from app.config import EngineConfig
from app.db import open_db
from app.services import audio_store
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


@pytest.mark.xfail(strict=True, reason="chaos finding: a dropped engine connection fails the part for good")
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


@pytest.mark.xfail(strict=True, reason="chaos finding: zero-sample engine audio is saved as a part")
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


@pytest.mark.xfail(strict=True, reason="chaos finding: a full/read-only disk fails parts for good")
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


@pytest.mark.xfail(strict=True, reason="chaos finding: one dead extraction worker breaks every later import")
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

    async def synthesize(self, *args, **kwargs):
        if self.fail:
            raise engines_mod.EngineUnreachableError("could not reach engine 'kokoro'")
        await asyncio.Event().wait()


@pytest.mark.xfail(strict=True, reason="chaos finding: a cancelled or failed export leaves its part 'synthesizing'")
@pytest.mark.parametrize("how", ["cancelled", "engine down"])
async def test_an_export_that_stops_mid_part_does_not_leave_it_synthesizing(data_dir, tmp_path, how):
    """An export synthesizes missing parts itself and marks each
    `synthesizing` first. Cancelled mid-part (the user's Cancel button), or
    failing because the engine is unreachable, it left the mark behind: the
    book's progress counted a part as being made that nobody was making,
    until something generated the book again."""
    from app.services import export

    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files("doc-1", [chunk])
    db = await open_db(tmp_path / "test.sqlite")
    try:
        await insert_doc(db, "doc-1", "kokoro", "v1")
        task = asyncio.create_task(export._synthesize_at_native_speed(
            db=db, engines=_StuckEngine(fail=how == "engine down"), doc_id="doc-1", chunk=chunk,
            engine_id="kokoro", voice_id="v1",
        ))
        await asyncio.sleep(0.05)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        row = await audio_store.get_chunk_audio(db, "doc-1", chunk["id"], "kokoro", "v1", 1.0)
        assert row is None or row["status"] != "synthesizing", dict(row)
    finally:
        await db.close()
