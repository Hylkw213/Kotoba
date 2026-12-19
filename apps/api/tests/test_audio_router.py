"""`routers/audio.py`: the 404 (+Retry-After) / 410 / 200 (immutable)
contract for `GET .../audio/{chunk_id}.opus|.json`, driven directly against
`chunk_audio` DB rows + `audio_store` files (no real scheduler/engine
involved — those are exercised in `test_scheduler.py`)."""

from __future__ import annotations

import json

import pytest

from app.config import get_docs_dir
from app.engine_schemas import SynthesizeMeta, SynthesizeResponse
from app.services import audio_store
from tests.fake_engine import make_wav_b64

DOC_ID = "doc-audio-test"
CHUNK = {"id": "chunk-00000", "text": "Hello there friend", "text_hash": "hash-1"}


async def _mark_ready(
    client, chunk_id: str, engine_id: str = "kokoro", voice_id: str = "af_heart", text_hash: str | None = None
) -> None:
    """Writes ready audio (+ DB status) for `chunk_id` -- `text_hash` MUST
    match the chunk's own `text_hash` in `chunks.json`, or `audio_store.
    status()` treats the pair as stale and reports "pending" (see its
    docstring); defaults to the `f"hash-{chunk_id}"` convention the tests
    below use for their own synthetic chunks."""
    synth = SynthesizeResponse(
        sample_rate=24000, duration_s=1.0, audio_wav_b64=make_wav_b64(1.0),
        words=None, timing_source="native", meta=SynthesizeMeta(seed=None, gen_time_s=0.1, retries=0),
    )
    await audio_store.write(
        doc_id=DOC_ID, chunk_id=chunk_id, engine_id=engine_id, voice_id=voice_id, speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash=text_hash or f"hash-{chunk_id}",
    )
    await audio_store.set_status(
        client.app.state.db, DOC_ID, chunk_id, engine_id, voice_id, 1.0, "ready",
        duration_s=1.0, timing_source="native",
    )


async def _seed_doc(client) -> None:
    db = client.app.state.db
    await db.execute(
        "INSERT INTO documents (id, title, filename, status, created_at) VALUES (?,?,?,?,?)",
        (DOC_ID, "t", "f.pdf", "ready", "now"),
    )
    await db.commit()
    doc_dir = get_docs_dir() / DOC_ID
    doc_dir.mkdir(parents=True, exist_ok=True)
    (doc_dir / "chunks.json").write_text(json.dumps([CHUNK]))


def _audio_url(kind: str) -> str:
    return f"/api/docs/{DOC_ID}/audio/{CHUNK['id']}.{kind}?e=kokoro&v=af_heart&s=1.0"


async def test_missing_chunk_audio_returns_404_pending_with_retry_after(client):
    await _seed_doc(client)
    r = await client.get(_audio_url("opus"))
    assert r.status_code == 404
    assert r.headers["retry-after"] == "2"
    assert r.json()["status"] == "pending"

    r = await client.get(_audio_url("json"))
    assert r.status_code == 404
    assert r.json()["status"] == "pending"


async def test_synthesizing_status_reflected_in_404_body(client):
    await _seed_doc(client)
    await audio_store.set_status(
        client.app.state.db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0, "synthesizing"
    )
    r = await client.get(_audio_url("opus"))
    assert r.status_code == 404
    assert r.json()["status"] == "synthesizing"


async def test_failed_status_returns_410(client):
    await _seed_doc(client)
    await audio_store.set_status(
        client.app.state.db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0, "failed", error="boom"
    )
    r = await client.get(_audio_url("opus"))
    assert r.status_code == 410
    body = r.json()
    assert body["status"] == "failed"
    assert body["error"] == "boom"

    r = await client.get(_audio_url("json"))
    assert r.status_code == 410


async def test_ready_chunk_serves_opus_and_json_with_revalidating_cache_headers(client):
    await _seed_doc(client)
    synth = SynthesizeResponse(
        sample_rate=24000, duration_s=1.0, audio_wav_b64=make_wav_b64(1.0),
        words=None, timing_source="native", meta=SynthesizeMeta(seed=None, gen_time_s=0.1, retries=0),
    )
    words = [{"w": "Hello", "s": 0.0, "e": 0.5, "char_start": 0, "char_end": 5}]
    await audio_store.write(
        doc_id=DOC_ID, chunk_id=CHUNK["id"], engine_id="kokoro", voice_id="af_heart", speed=1.0,
        synth=synth, words=words, timing_source="native", text_hash=CHUNK["text_hash"],
    )
    await audio_store.set_status(
        client.app.state.db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0, "ready",
        duration_s=1.0, timing_source="native",
    )

    r = await client.get(_audio_url("opus"))
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/ogg"
    assert r.headers["cache-control"] == "no-cache"  # padded: depends on neighbours, revalidates
    assert len(r.content) > 0

    r = await client.get(_audio_url("json"))
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"
    body = r.json()
    assert body["chunk_id"] == CHUNK["id"]
    assert body["words"] == words
    assert body["text_hash"] == CHUNK["text_hash"]


async def test_priority_pause_resume_endpoints(client):
    await _seed_doc(client)
    r = await client.post(f"/api/docs/{DOC_ID}/synthesis/priority", json={"chunk_ids": [CHUNK["id"]]})
    assert r.status_code == 202
    assert r.json() == {"queued": 1}

    r = await client.post(f"/api/docs/{DOC_ID}/synthesis/pause")
    assert r.status_code == 200
    assert r.json() == {"paused": True}

    r = await client.post(f"/api/docs/{DOC_ID}/synthesis/resume")
    assert r.status_code == 200
    assert r.json() == {"paused": False}


async def test_priority_background_flag_is_optional_and_ignored(client):
    await _seed_doc(client)
    sched = client.app.state.scheduler
    r = await client.post(f"/api/docs/{DOC_ID}/synthesis/priority", json={"chunk_ids": [CHUNK["id"]]})
    assert r.status_code == 202
    assert sched._priority[DOC_ID] == [CHUNK["id"]]  # old shape = foreground
    sched._priority.clear()
    r = await client.post(
        f"/api/docs/{DOC_ID}/synthesis/priority", json={"chunk_ids": [CHUNK["id"]], "background": True}
    )
    assert r.status_code == 202
    assert DOC_ID not in sched._priority  # the queue already covers it


async def test_audio_endpoints_404_for_missing_document(client):
    r = await client.get(f"/api/docs/doc-does-not-exist/audio/chunk-00000.opus?e=kokoro&v=af_heart&s=1.0")
    assert r.status_code == 404


async def test_chunk_durations_all_ready(client):
    """Test durations endpoint with all chunks having ready audio at base speed."""
    await _seed_doc(client)
    chunk2 = {"id": "chunk-00001", "index": 1, "text": "Goodbye", "text_hash": "hash-2"}
    doc_dir = get_docs_dir() / DOC_ID
    (doc_dir / "chunks.json").write_text(json.dumps([CHUNK, chunk2]))

    synth1 = SynthesizeResponse(
        sample_rate=24000, duration_s=2.5, audio_wav_b64=make_wav_b64(2.5),
        words=None, timing_source="native", meta=SynthesizeMeta(seed=None, gen_time_s=0.1, retries=0),
    )
    synth2 = SynthesizeResponse(
        sample_rate=24000, duration_s=1.5, audio_wav_b64=make_wav_b64(1.5),
        words=None, timing_source="native", meta=SynthesizeMeta(seed=None, gen_time_s=0.1, retries=0),
    )
    await audio_store.write(
        doc_id=DOC_ID, chunk_id=CHUNK["id"], engine_id="kokoro", voice_id="af_heart", speed=1.0,
        synth=synth1, words=[], timing_source="native", text_hash=CHUNK["text_hash"],
    )
    await audio_store.set_status(
        client.app.state.db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0, "ready",
        duration_s=2.5, timing_source="native",
    )
    await audio_store.write(
        doc_id=DOC_ID, chunk_id=chunk2["id"], engine_id="kokoro", voice_id="af_heart", speed=1.0,
        synth=synth2, words=[], timing_source="native", text_hash=chunk2["text_hash"],
    )
    await audio_store.set_status(
        client.app.state.db, DOC_ID, chunk_id=chunk2["id"], engine_id="kokoro", voice_id="af_heart", speed=1.0, new_status="ready",
        duration_s=1.5, timing_source="native",
    )

    r = await client.get(f"/api/docs/{DOC_ID}/audio/durations?e=kokoro&v=af_heart")
    assert r.status_code == 200
    body = r.json()
    assert body["base_speed"] == 1.0
    # Each chunk is served with 350 ms of trailing pause (chunk_pause).
    assert body["durations"] == [pytest.approx(2.85), pytest.approx(1.85)]


async def test_chunk_durations_missing_chunks(client):
    """Test durations endpoint with some chunks missing audio."""
    await _seed_doc(client)
    chunk2 = {"id": "chunk-00001", "index": 1, "text": "Goodbye", "text_hash": "hash-2"}
    doc_dir = get_docs_dir() / DOC_ID
    (doc_dir / "chunks.json").write_text(json.dumps([CHUNK, chunk2]))

    # Only chunk 1 has audio
    synth = SynthesizeResponse(
        sample_rate=24000, duration_s=2.5, audio_wav_b64=make_wav_b64(2.5),
        words=None, timing_source="native", meta=SynthesizeMeta(seed=None, gen_time_s=0.1, retries=0),
    )
    await audio_store.write(
        doc_id=DOC_ID, chunk_id=CHUNK["id"], engine_id="kokoro", voice_id="af_heart", speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash=CHUNK["text_hash"],
    )
    await audio_store.set_status(
        client.app.state.db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0, "ready",
        duration_s=2.5, timing_source="native",
    )

    r = await client.get(f"/api/docs/{DOC_ID}/audio/durations?e=kokoro&v=af_heart")
    assert r.status_code == 200
    body = r.json()
    assert body["base_speed"] == 1.0
    assert body["durations"] == [pytest.approx(2.85), None]


async def test_chunk_durations_back_computed_from_derived_speed(client):
    """Test durations endpoint back-computing from derived speeds."""
    await _seed_doc(client)
    doc_dir = get_docs_dir() / DOC_ID
    (doc_dir / "chunks.json").write_text(json.dumps([CHUNK]))

    # Only have 2.0x speed audio, should back-compute to base speed
    synth = SynthesizeResponse(
        sample_rate=24000, duration_s=1.25, audio_wav_b64=make_wav_b64(1.25),
        words=None, timing_source="native", meta=SynthesizeMeta(seed=None, gen_time_s=0.1, retries=0),
    )
    await audio_store.write(
        doc_id=DOC_ID, chunk_id=CHUNK["id"], engine_id="kokoro", voice_id="af_heart", speed=2.0,
        synth=synth, words=[], timing_source="native", text_hash=CHUNK["text_hash"],
    )
    await audio_store.set_status(
        client.app.state.db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 2.0, "ready",
        duration_s=1.25, timing_source="native",
    )

    r = await client.get(f"/api/docs/{DOC_ID}/audio/durations?e=kokoro&v=af_heart")
    assert r.status_code == 200
    body = r.json()
    assert body["base_speed"] == 1.0
    # 1.25 * 2.0 = 2.5 at base speed
    assert body["durations"] == [pytest.approx(2.85)]


# -- GET .../synthesis: coverage progress ("how much of this book is generated") --


async def test_synthesis_progress_empty_doc(client):
    """No chunks.json at all yet (extraction hasn't produced one) — total 0,
    fraction 1.0 (vacuously "done", so the progress bar hides rather than
    showing a permanent 0% for a book with nothing to synthesize)."""
    await _seed_doc(client)
    (get_docs_dir() / DOC_ID / "chunks.json").write_text(json.dumps([]))

    r = await client.get(f"/api/docs/{DOC_ID}/synthesis?e=kokoro&v=af_heart")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 0
    assert body["ready"] == 0
    assert body["fraction"] == 1.0
    assert body["per_chapter"] == []


async def test_synthesis_progress_partial(client):
    """A mix of ready/synthesizing/failed/pending chunks — counts and
    fraction reflect only ready+degraded as "generated"."""
    await _seed_doc(client)
    chunks = [
        {"id": "c0", "index": 0, "chapter_id": "ch1", "text_hash": "hash-c0"},
        {"id": "c1", "index": 1, "chapter_id": "ch1", "text_hash": "hash-c1"},
        {"id": "c2", "index": 2, "chapter_id": "ch1", "text_hash": "hash-c2"},
        {"id": "c3", "index": 3, "chapter_id": "ch1", "text_hash": "hash-c3"},
    ]
    (get_docs_dir() / DOC_ID / "chunks.json").write_text(json.dumps(chunks))

    await _mark_ready(client, "c0")
    await audio_store.set_status(client.app.state.db, DOC_ID, "c1", "kokoro", "af_heart", 1.0, "synthesizing")
    await audio_store.set_status(client.app.state.db, DOC_ID, "c2", "kokoro", "af_heart", 1.0, "failed", error="boom")
    # c3 left untouched -> pending

    r = await client.get(f"/api/docs/{DOC_ID}/synthesis?e=kokoro&v=af_heart")
    assert r.status_code == 200
    body = r.json()
    assert body["engine_id"] == "kokoro"
    assert body["voice_id"] == "af_heart"
    assert body["total"] == 4
    assert body["ready"] == 1
    assert body["degraded"] == 0
    assert body["failed"] == 1
    assert body["synthesizing"] == 1
    assert body["pending"] == 1
    assert body["fraction"] == 0.25


async def test_synthesis_progress_per_chapter_split(client):
    """Two chapters, one fully generated and one not — `per_chapter` reports
    each chapter's own ready/total independently, in chapter order."""
    await _seed_doc(client)
    chunks = [
        {"id": "a0", "index": 0, "chapter_id": "ch-a", "text_hash": "hash-a0"},
        {"id": "a1", "index": 1, "chapter_id": "ch-a", "text_hash": "hash-a1"},
        {"id": "b0", "index": 2, "chapter_id": "ch-b", "text_hash": "hash-b0"},
        {"id": "b1", "index": 3, "chapter_id": "ch-b", "text_hash": "hash-b1"},
    ]
    (get_docs_dir() / DOC_ID / "chunks.json").write_text(json.dumps(chunks))

    await _mark_ready(client, "a0")
    await _mark_ready(client, "a1")
    await _mark_ready(client, "b0")
    # b1 left pending

    r = await client.get(f"/api/docs/{DOC_ID}/synthesis?e=kokoro&v=af_heart")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 4
    assert body["ready"] == 3
    assert body["fraction"] == 0.75
    assert body["per_chapter"] == [
        {"chapter_id": "ch-a", "total": 2, "ready": 2},
        {"chapter_id": "ch-b", "total": 2, "ready": 1},
    ]


async def test_synthesis_progress_wrong_engine_all_pending(client):
    """Audio generated for kokoro/af_heart doesn't count toward a different
    (engine, voice) pair's coverage — reports everything pending, not an
    error."""
    await _seed_doc(client)
    chunk1 = {**CHUNK, "index": 0, "chapter_id": "ch1"}
    chunk2 = {"id": "chunk-00001", "index": 1, "chapter_id": "ch1", "text_hash": "hash-chunk-00001"}
    doc_dir = get_docs_dir() / DOC_ID
    (doc_dir / "chunks.json").write_text(json.dumps([chunk1, chunk2]))

    await _mark_ready(client, chunk1["id"], text_hash=chunk1["text_hash"])
    await _mark_ready(client, chunk2["id"], text_hash=chunk2["text_hash"])

    r = await client.get(f"/api/docs/{DOC_ID}/synthesis?e=kokoro&v=af_sky")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    assert body["ready"] == 0
    assert body["pending"] == 2
    assert body["fraction"] == 0.0
    assert body["per_chapter"] == [{"chapter_id": "ch1", "total": 2, "ready": 0}]


async def test_synthesis_progress_defaults_to_doc_engine_voice(client):
    """Omitting `e`/`v` falls back to the document's own current
    engine/voice (the Library/Reader UI's common case)."""
    await _seed_doc(client)
    db = client.app.state.db
    await db.execute(
        "UPDATE documents SET engine_id=?, voice_id=? WHERE id=?", ("kokoro", "af_heart", DOC_ID)
    )
    await db.commit()
    await _mark_ready(client, CHUNK["id"], text_hash=CHUNK["text_hash"])

    r = await client.get(f"/api/docs/{DOC_ID}/synthesis")
    assert r.status_code == 200
    body = r.json()
    assert body["engine_id"] == "kokoro"
    assert body["voice_id"] == "af_heart"
    assert body["total"] == 1
    assert body["ready"] == 1
    assert body["fraction"] == 1.0


async def test_synthesis_progress_404_for_missing_document(client):
    r = await client.get("/api/docs/doc-does-not-exist/synthesis?e=kokoro&v=af_heart")
    assert r.status_code == 404


async def test_bad_engine_or_voice_id_rejected_with_422(client):
    await _seed_doc(client)
    base = f"/api/docs/{DOC_ID}/audio/{CHUNK['id']}.opus"
    for query in (
        "e=nope&v=af_heart&s=1.0",  # not a configured engine
        "e=..%2F..&v=af_heart&s=1.0",
        "e=kokoro&v=..%2F..%2Fetc&s=1.0",
        "e=kokoro&v=a%2Fb&s=1.0",
        "e=kokoro&v=..&s=1.0",
        "e=kokoro&v=.hidden&s=1.0",
        "e=kokoro&v=&s=1.0",
        "e=kokoro&v=" + "a" * 129 + "&s=1.0",
    ):
        r = await client.get(f"{base}?{query}")
        assert r.status_code == 422, query
    # a blend id is fine (reaches the normal 404-pending path)
    r = await client.get(f"{base}?e=kokoro&v=af_blend_1a2b3c4d&s=1.0")
    assert r.status_code == 404


async def test_chunk_durations_ignores_ready_row_whose_file_is_missing(client):
    """A stale 'ready' DB row (audio deleted / cache cleared) must not show
    up as generated in the durations used for the seek bar."""
    import shutil

    await _seed_doc(client)
    chunk2 = {"id": "chunk-00001", "index": 1, "text": "Goodbye", "text_hash": "hash-2"}
    (get_docs_dir() / DOC_ID / "chunks.json").write_text(json.dumps([CHUNK, chunk2]))
    await _mark_ready(client, CHUNK["id"], text_hash=CHUNK["text_hash"])
    await _mark_ready(client, chunk2["id"], text_hash=chunk2["text_hash"])

    url = f"/api/docs/{DOC_ID}/audio/durations?e=kokoro&v=af_heart"
    assert (await client.get(url)).json()["durations"] == [pytest.approx(1.35), pytest.approx(1.35)]

    # Delete only chunk 2's files; its DB row still says 'ready'.
    for path in (
        audio_store.opus_path(DOC_ID, "kokoro", "af_heart", 1.0, chunk2["id"]),
        audio_store.json_path(DOC_ID, "kokoro", "af_heart", 1.0, chunk2["id"]),
    ):
        path.unlink()
    assert (await client.get(url)).json()["durations"] == [pytest.approx(1.35), None]

    shutil.rmtree(get_docs_dir() / DOC_ID / "audio")
    assert (await client.get(url)).json()["durations"] == [None, None]


async def test_priority_request_rearms_transient_failure_immediately(client):
    from app.services.scheduler import TRANSIENT_ERROR_PREFIX

    await _seed_doc(client)
    db = client.app.state.db
    await db.execute("UPDATE documents SET engine_id='kokoro', voice_id='af_heart' WHERE id=?", (DOC_ID,))
    await db.commit()
    await audio_store.set_status(
        db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0, "failed", error=f"{TRANSIENT_ERROR_PREFIX}boom"
    )
    r = await client.post(f"/api/docs/{DOC_ID}/synthesis/priority", json={"chunk_ids": [CHUNK["id"]]})
    assert r.status_code == 202
    row = await audio_store.get_chunk_audio(db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0)
    assert row["status"] == "pending"


async def test_synthesize_whole_book_queues_once_and_skips_finished(client):
    await _seed_doc(client)
    db = client.app.state.db
    r = await client.post(f"/api/docs/{DOC_ID}/synthesis/all")
    assert r.status_code == 409  # no voice yet

    await db.execute("UPDATE documents SET engine_id='kokoro', voice_id='af_heart' WHERE id=?", (DOC_ID,))
    await db.commit()
    r = await client.post(f"/api/docs/{DOC_ID}/synthesis/all")
    assert r.status_code == 200
    assert r.json() == {"queued": True, "remaining": 1, "added": True}
    cur = await db.execute("SELECT background_synthesis, queue_position FROM documents WHERE id=?", (DOC_ID,))
    row = await cur.fetchone()
    assert row["background_synthesis"] == 1 and row["queue_position"] == 0
    # idempotent: the place in the queue is kept, and this call added nothing
    again = (await client.post(f"/api/docs/{DOC_ID}/synthesis/all")).json()
    assert again["queued"] is True and again["added"] is False

    await db.execute("UPDATE documents SET background_synthesis=0, queue_position=NULL WHERE id=?", (DOC_ID,))
    await db.commit()
    await _mark_ready(client, CHUNK["id"], text_hash=CHUNK["text_hash"])
    r = await client.post(f"/api/docs/{DOC_ID}/synthesis/all")
    assert r.json() == {"queued": False, "remaining": 0, "added": False}
    cur = await db.execute("SELECT background_synthesis FROM documents WHERE id=?", (DOC_ID,))
    assert (await cur.fetchone())["background_synthesis"] == 0


async def test_synthesize_whole_book_404_for_missing_document(client):
    assert (await client.post("/api/docs/nope/synthesis/all")).status_code == 404


async def test_synthesize_whole_book_remakes_parts_whose_audio_is_gone(client):
    """A `ready` row whose audio file is gone (deleted, or a stale pair
    removed after a re-extraction changed the text) made the book look done:
    `synthesis/all` never queued it and a phone waited for those parts
    forever. The row goes back to `pending` and the book is queued."""
    await _seed_doc(client)
    db = client.app.state.db
    await db.execute("UPDATE documents SET engine_id='kokoro', voice_id='af_heart' WHERE id=?", (DOC_ID,))
    await db.commit()
    await _mark_ready(client, CHUNK["id"], text_hash=CHUNK["text_hash"])
    for path in (
        audio_store.opus_path(DOC_ID, "kokoro", "af_heart", 1.0, CHUNK["id"]),
        audio_store.json_path(DOC_ID, "kokoro", "af_heart", 1.0, CHUNK["id"]),
    ):
        path.unlink()
    # The progress no longer counts it as made.
    s = (await client.get(f"/api/docs/{DOC_ID}/synthesis", params={"e": "kokoro", "v": "af_heart"})).json()
    assert s["ready"] == 0 and s["pending"] == 1

    r = await client.post(f"/api/docs/{DOC_ID}/synthesis/all")
    assert r.json() == {"queued": True, "remaining": 1, "added": True}
    row = await audio_store.get_chunk_audio(db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0)
    assert row["status"] == "pending"
    cur = await db.execute("SELECT background_synthesis FROM documents WHERE id=?", (DOC_ID,))
    assert (await cur.fetchone())["background_synthesis"] == 1


async def test_stop_whole_book_takes_it_out_of_the_queue(client):
    await _seed_doc(client)
    db = client.app.state.db
    await db.execute("UPDATE documents SET engine_id='kokoro', voice_id='af_heart' WHERE id=?", (DOC_ID,))
    await db.commit()
    assert (await client.post(f"/api/docs/{DOC_ID}/synthesis/all")).json()["queued"] is True
    r = await client.delete(f"/api/docs/{DOC_ID}/synthesis/all")
    assert r.status_code == 200 and r.json() == {"queued": False}
    cur = await db.execute("SELECT background_synthesis, queue_position FROM documents WHERE id=?", (DOC_ID,))
    row = await cur.fetchone()
    assert row["background_synthesis"] == 0 and row["queue_position"] is None
    # Not queued: still fine.
    assert (await client.delete(f"/api/docs/{DOC_ID}/synthesis/all")).status_code == 200
    assert (await client.delete("/api/docs/nope/synthesis/all")).status_code == 404


async def test_synthesize_whole_book_added_is_false_for_a_book_already_queued(client):
    """A book the desktop user queued is not the phone's to dequeue: the
    phone's `synthesis/all` reports `added: false` for it."""
    await _seed_doc(client)
    db = client.app.state.db
    await db.execute("UPDATE documents SET engine_id='kokoro', voice_id='af_heart' WHERE id=?", (DOC_ID,))
    await db.commit()
    assert (await client.post("/api/generation/queue", json={"doc_id": DOC_ID})).status_code < 300
    r = (await client.post(f"/api/docs/{DOC_ID}/synthesis/all")).json()
    assert r["queued"] is True and r["added"] is False


async def test_prepared_voices_count_what_is_on_disk(client):
    await _seed_doc(client)
    chunk2 = {"id": "chunk-00001", "index": 1, "text": "Goodbye", "text_hash": "hash-2"}
    (get_docs_dir() / DOC_ID / "chunks.json").write_text(json.dumps([CHUNK, chunk2]))
    url = f"/api/docs/{DOC_ID}/audio/voices"
    assert (await client.get(url)).json() == {"voices": []}

    await _mark_ready(client, CHUNK["id"], text_hash=CHUNK["text_hash"])
    await _mark_ready(client, chunk2["id"], text_hash=chunk2["text_hash"])
    # A voice whose rows say "ready" but whose files are gone isn't listed.
    await audio_store.set_status(
        client.app.state.db, DOC_ID, CHUNK["id"], "kokoro", "af_bella", 1.0, "ready",
        duration_s=9.0, timing_source="native",
    )
    assert (await client.get(url)).json() == {
        "voices": [{"engine_id": "kokoro", "voice_id": "af_heart", "duration_s": pytest.approx(2.0)}]
    }

    audio_store.opus_path(DOC_ID, "kokoro", "af_heart", 1.0, chunk2["id"]).unlink()
    assert (await client.get(url)).json()["voices"][0]["duration_s"] == pytest.approx(1.0)
    assert (await client.get("/api/docs/doc-nope/audio/voices")).status_code == 404
