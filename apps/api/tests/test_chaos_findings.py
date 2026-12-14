"""Bugs the chaos tests (`tests/chaos/`, `docs/chaos-testing-plan.md`)
found, pinned down as small deterministic tests. Each is `xfail(strict=True)`
until its fix lands: the fix turns it into a pass, and strict makes the
"unexpectedly passed" fail the suite so the marker gets removed with it.
"""

from __future__ import annotations

import pytest

from app.services import audio_store
from app.services import engines as engines_mod
from app.services.scheduler import MAX_ATTEMPTS, TRANSIENT_ERROR_PREFIX
from app.services.scheduler import Scheduler
from app.services.engines import EngineManager
from app.services.events import EventBus
from app.config import EngineConfig
from app.db import open_db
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
