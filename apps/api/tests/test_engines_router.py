"""`app/routers/engines.py` and the audio route's engine-health handling,
against a `FakeEngine`.

Same "swap the real EngineManager's transport/configs for a FakeEngine"
pattern as `test_export.py::test_get_job_and_download_endpoints`. Engine
ids here are deliberately NOT any of the real `engines.yaml` ids (kokoro) — the app's background health poller (started in
the lifespan, before the test swaps anything in) keeps iterating whatever
`EngineConfig`s it captured for those real ids using the ORIGINAL (real,
unreachable-from-tests) URLs, and would otherwise race the swap and clobber
the fake cache entry with a stale "unreachable" one for the same id.
"""

from __future__ import annotations

import asyncio
import json

from app.config import EngineConfig
from tests.fake_engine import FakeEngine, make_transport

REF_ENGINE_ID = "fake-ref-engine"


def _stop_background_poller(mgr) -> None:
    """Cancels the manager's health-poll loop before it gets a chance to
    run (it's only ever scheduled, not awaited, by `EngineManager.start()`
    in the app lifespan) — otherwise its first pass over the REAL
    `engines.yaml` catalog (kokoro, unreachable
    from the test process) races these tests: it can publish an unrelated
    `engine.status` for one of those real ids, or clobber a swapped-in
    fake engine's cache entry if the ids happen to collide."""
    if mgr._poll_task is not None:
        mgr._poll_task.cancel()
        mgr._poll_task = None


def _swap_engine(client, engine: FakeEngine) -> None:
    mgr = client.app.state.engines
    _stop_background_poller(mgr)
    mgr._client = mgr._client.__class__(
        timeout=mgr._client.timeout, transport=make_transport([engine])
    )
    mgr.configs = {
        engine.engine_id: EngineConfig(
            id=engine.engine_id,
            display_name=engine.engine_id,
            url=engine.base_url,
            coresident=engine.coresident,
        )
    }
    mgr._cache = {}


def _swap_unreachable(client, engine_id: str) -> None:
    mgr = client.app.state.engines
    _stop_background_poller(mgr)
    mgr.configs = {
        engine_id: EngineConfig(
            id=engine_id,
            display_name=engine_id,
            url="http://nowhere.invalid:9999",
            coresident=False,
        )
    }
    mgr._cache = {}


async def test_audio_route_404s_transient_failed_chunk_once_engine_is_reachable(client):
    """`routers/audio.py`'s 404-vs-410 distinction for a `failed`
    `chunk_audio` row: a *transient* (engine-side, `TRANSIENT_ERROR_PREFIX`
    -tagged) failure should answer 404+Retry-After once the engine is
    reachable again — `Scheduler.reset_failed_for_engine` will re-queue it
    shortly, so the client should keep polling rather than treat a
    since-ended outage as permanent. A genuinely permanent (untagged,
    4xx-input) failure still gives up with 410 regardless of reachability.
    Lives here (not `test_audio_router.py`, which this suite doesn't own)
    because it needs `_swap_engine`/`_swap_unreachable`'s control over
    `EngineManager`'s cached reachability."""
    from app.config import get_docs_dir
    from app.services import audio_store
    from app.services.scheduler import TRANSIENT_ERROR_PREFIX

    doc_id = "doc-transient-audio-test"
    chunk_id = "chunk-00000"
    db = client.app.state.db
    await db.execute(
        "INSERT INTO documents (id, title, filename, status, created_at) VALUES (?,?,?,?,?)",
        (doc_id, "t", "f.pdf", "ready", "now"),
    )
    await db.commit()
    doc_dir = get_docs_dir() / doc_id
    doc_dir.mkdir(parents=True, exist_ok=True)
    (doc_dir / "chunks.json").write_text(json.dumps([{"id": chunk_id, "text": "hi", "text_hash": "h"}]))

    engine = FakeEngine(REF_ENGINE_ID, f"http://{REF_ENGINE_ID}.test")
    _swap_engine(client, engine)
    await client.get("/api/engines")  # populate the cache as reachable

    url = f"/api/docs/{doc_id}/audio/{chunk_id}.opus?e={REF_ENGINE_ID}&v=v1&s=1.0"

    # Transient failure while the engine is reachable -> 404 (not a
    # permanent give-up from the client's point of view).
    await audio_store.set_status(
        db, doc_id, chunk_id, REF_ENGINE_ID, "v1", 1.0, "failed",
        error=f"{TRANSIENT_ERROR_PREFIX}[Errno -3] Temporary failure in name resolution",
    )
    r = await client.get(url)
    assert r.status_code == 404, r.text
    assert r.headers["retry-after"] == "2"
    assert r.json()["status"] == "pending"

    # A genuinely permanent (untagged, 4xx-input) failure still gives up,
    # with the client-facing error text intact.
    await audio_store.set_status(
        db, doc_id, chunk_id, REF_ENGINE_ID, "v1", 1.0, "failed", error="text exceeds max_chars"
    )
    r = await client.get(url)
    assert r.status_code == 410, r.text
    assert r.json()["error"] == "text exceeds max_chars"

    # A transient failure while the engine is STILL unreachable gives up
    # for now (410) rather than telling the client to poll forever against
    # a dead engine.
    _swap_unreachable(client, REF_ENGINE_ID)
    await client.get("/api/engines")
    await audio_store.set_status(
        db, doc_id, chunk_id, REF_ENGINE_ID, "v1", 1.0, "failed",
        error=f"{TRANSIENT_ERROR_PREFIX}connection refused",
    )
    r = await client.get(url)
    assert r.status_code == 410, r.text
    # the internal bookkeeping tag is never leaked to the client
    assert r.json()["error"] == "connection refused"


async def test_audio_route_serves_chunk_rearmed_with_no_health_transition(client, monkeypatch):
    """End-to-end regression for the "reachable `/health`, 500ing
    `/synthesize`" bug: without `Scheduler._maybe_rearm_transient_failures`
    (the idle-poll companion to `reset_failed_for_engine`, which only
    fires on a health-derived unreachable/error -> reachable transition),
    a chunk that exhausts MAX_ATTEMPTS this way sits `failed`+transient
    forever while `/health` never transitions, and the audio route just
    keeps answering 404 "pending" -- the client polls forever. Delays are
    monkeypatched tiny so this runs in well under a second. Lives here
    (not `test_audio_router.py`, which this suite doesn't own) for the
    same reason as `test_audio_route_404s_transient_failed_chunk_once_
    engine_is_reachable`: it needs `_swap_engine`'s control over
    `EngineManager`'s cached reachability."""
    import app.services.scheduler as scheduler_mod
    from app.services import audio_store
    from tests.test_scheduler import insert_doc, make_chunk, write_doc_files

    monkeypatch.setattr(scheduler_mod, "REARM_BASE_DELAY_S", 0.02)
    monkeypatch.setattr(scheduler_mod, "REARM_CAP_DELAY_S", 0.04)
    monkeypatch.setattr(scheduler_mod, "ENGINE_BACKOFF_BASE_S", 0.01)
    monkeypatch.setattr(scheduler_mod, "ENGINE_BACKOFF_CAP_S", 0.02)

    engine = FakeEngine(
        REF_ENGINE_ID, f"http://{REF_ENGINE_ID}.test",
        coresident=True, fail_synthesize=True,
    )
    _swap_engine(client, engine)
    await client.get("/api/engines")  # populate the cache as reachable

    doc_id = "doc-rearm-e2e"
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files(doc_id, [chunk])
    db = client.app.state.db
    await insert_doc(db, doc_id, REF_ENGINE_ID, "v1")
    sched = client.app.state.scheduler
    sched.touch(doc_id)
    # The default gpu_mode is "balanced", which only forward-fills a doc that
    # is actually *playing*; this test drives a merely-touched doc, so pin "full".
    client.app.state.engines.gpu_mode = "full"

    for _ in range(3):  # MAX_ATTEMPTS
        job = await sched._next_job(REF_ENGINE_ID, set())
        assert job is not None
        await sched._run_job(REF_ENGINE_ID, job, set())

    row = await audio_store.get_chunk_audio(db, doc_id, chunk["id"], REF_ENGINE_ID, "v1", 1.0)
    assert row["status"] == "failed"
    assert row["error"].startswith("[transient] ")
    status = client.app.state.engines.get_cached(REF_ENGINE_ID)
    assert status is not None and status["availability"] not in ("unreachable", "error")

    url = f"/api/docs/{doc_id}/audio/{chunk['id']}.opus?e={REF_ENGINE_ID}&v=v1&s=1.0"
    r = await client.get(url)
    assert r.status_code == 404, r.text
    assert r.json()["status"] == "pending"

    engine.fail_synthesize = False  # the engine is "fixed" -- no health transition

    await asyncio.sleep(0.05)
    await sched._maybe_rearm_transient_failures(REF_ENGINE_ID)  # schedules
    await asyncio.sleep(0.08)
    assert await sched._maybe_rearm_transient_failures(REF_ENGINE_ID) is True  # re-arms

    job2 = await sched._next_job(REF_ENGINE_ID, set())
    assert job2 is not None
    await sched._run_job(REF_ENGINE_ID, job2, set())

    r2 = await client.get(url)
    assert r2.status_code == 200, r2.text


async def test_audio_route_410s_after_max_rearm_rounds_without_recovery(client, monkeypatch):
    """If `/synthesize` never actually recovers, the audio route must
    stop telling the client to keep polling once the re-arm round budget
    is spent: after `MAX_REARM_ROUNDS` re-arms that each burned
    MAX_ATTEMPTS again, `_maybe_rearm_transient_failures` strips the
    `[transient]` tag and the route gives up with 410, even though the
    engine still reads reachable throughout."""
    import app.services.scheduler as scheduler_mod
    from app.services import audio_store
    from app.services.scheduler import MAX_REARM_ROUNDS, TRANSIENT_ERROR_PREFIX
    from tests.test_scheduler import insert_doc, make_chunk, write_doc_files

    monkeypatch.setattr(scheduler_mod, "REARM_BASE_DELAY_S", 0.02)
    monkeypatch.setattr(scheduler_mod, "REARM_CAP_DELAY_S", 0.04)
    monkeypatch.setattr(scheduler_mod, "ENGINE_BACKOFF_BASE_S", 0.01)
    monkeypatch.setattr(scheduler_mod, "ENGINE_BACKOFF_CAP_S", 0.02)

    engine = FakeEngine(
        REF_ENGINE_ID, f"http://{REF_ENGINE_ID}.test",
        coresident=True, fail_synthesize=True,
    )
    _swap_engine(client, engine)
    await client.get("/api/engines")

    doc_id = "doc-rearm-give-up"
    chunk = make_chunk(0, text="Hello there friend")
    write_doc_files(doc_id, [chunk])
    db = client.app.state.db
    await insert_doc(db, doc_id, REF_ENGINE_ID, "v1")
    sched = client.app.state.scheduler
    sched.touch(doc_id)
    # The default gpu_mode is "balanced", which only forward-fills a doc that
    # is actually *playing*; this test drives a merely-touched doc, so pin "full".
    client.app.state.engines.gpu_mode = "full"

    for _ in range(3):
        job = await sched._next_job(REF_ENGINE_ID, set())
        assert job is not None
        await sched._run_job(REF_ENGINE_ID, job, set())

    for _ in range(MAX_REARM_ROUNDS):
        await asyncio.sleep(0.08)
        await sched._maybe_rearm_transient_failures(REF_ENGINE_ID)  # schedules
        await asyncio.sleep(0.08)
        assert await sched._maybe_rearm_transient_failures(REF_ENGINE_ID) is True  # re-arms

        for _ in range(3):
            job = await sched._next_job(REF_ENGINE_ID, set())
            assert job is not None
            await sched._run_job(REF_ENGINE_ID, job, set())

        row = await audio_store.get_chunk_audio(db, doc_id, chunk["id"], REF_ENGINE_ID, "v1", 1.0)
        assert row["status"] == "failed"
        assert row["error"].startswith(TRANSIENT_ERROR_PREFIX)

    # Engine still reads reachable throughout -- this is a give-up, not a
    # reachability problem.
    status = client.app.state.engines.get_cached(REF_ENGINE_ID)
    assert status is not None and status["availability"] not in ("unreachable", "error")

    await asyncio.sleep(0.08)
    assert await sched._maybe_rearm_transient_failures(REF_ENGINE_ID) is False  # gives up for good

    row_final = await audio_store.get_chunk_audio(db, doc_id, chunk["id"], REF_ENGINE_ID, "v1", 1.0)
    assert row_final["status"] == "failed"
    assert not row_final["error"].startswith(TRANSIENT_ERROR_PREFIX)

    url = f"/api/docs/{doc_id}/audio/{chunk['id']}.opus?e={REF_ENGINE_ID}&v=v1&s=1.0"
    r = await client.get(url)
    assert r.status_code == 410, r.text
    assert r.json()["error"] == row_final["error"]


async def test_voice_preview_uses_language_specific_text(client):
    """Verify that voice previews use the correct language-specific text.
    Spanish voices should use Spanish text, English voices should use English
    text, and unknown languages should fall back to English."""
    engine = FakeEngine(
        REF_ENGINE_ID,
        f"http://{REF_ENGINE_ID}.test",
        voices=[
            {"id": "es_voice", "name": "Spanish Voice", "gender": None,
             "description": None, "preview_url": None, "user_uploaded": False,
             "language": "es", "language_label": "Español"},
            {"id": "en_voice", "name": "English Voice", "gender": None,
             "description": None, "preview_url": None, "user_uploaded": False,
             "language": "en-US", "language_label": "English"},
            {"id": "unknown_voice", "name": "Unknown Language Voice", "gender": None,
             "description": None, "preview_url": None, "user_uploaded": False,
             "language": "xx", "language_label": "Unknown"},
        ],
    )
    _swap_engine(client, engine)

    # Test Spanish voice gets Spanish preview text
    r = await client.get(f"/api/engines/{REF_ENGINE_ID}/voices/es_voice/preview.opus")
    assert r.status_code == 200, r.text

    # Check that the engine was called with the Spanish text
    assert any(
        text == "¡Hola! Esta es una breve muestra de esta voz."
        for text, voice, speed in engine.synth_calls
    ), f"Spanish text not found in synth_calls: {engine.synth_calls}"

    # Test English voice gets English preview text
    r = await client.get(f"/api/engines/{REF_ENGINE_ID}/voices/en_voice/preview.opus")
    assert r.status_code == 200, r.text

    assert any(
        text == "Hello! This is a short preview of this voice."
        for text, voice, speed in engine.synth_calls
    ), f"English text not found in synth_calls: {engine.synth_calls}"

    # Test unknown language falls back to English
    r = await client.get(f"/api/engines/{REF_ENGINE_ID}/voices/unknown_voice/preview.opus")
    assert r.status_code == 200, r.text

    assert any(
        text == "Hello! This is a short preview of this voice."
        for text, voice, speed in engine.synth_calls
    ), f"Fallback English text not found in synth_calls: {engine.synth_calls}"
