"""`routers/audio.py`: the 404 (+Retry-After) / 410 / 200 (immutable)
contract for `GET .../audio/{chunk_id}.opus|.json`, driven directly against
`chunk_audio` DB rows + `audio_store` files (no real scheduler/engine
involved — those are exercised in `test_scheduler.py`)."""

from __future__ import annotations

import json

from app.config import get_docs_dir
from app.engine_schemas import SynthesizeMeta, SynthesizeResponse
from app.services import audio_store
from tests.fake_engine import make_wav_b64

DOC_ID = "doc-audio-test"
CHUNK = {"id": "chunk-00000", "text": "Hello there friend", "text_hash": "hash-1"}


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


async def test_ready_chunk_serves_opus_and_json_with_immutable_cache_headers(client):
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
    assert "immutable" in r.headers["cache-control"]
    assert len(r.content) > 0

    r = await client.get(_audio_url("json"))
    assert r.status_code == 200
    assert "immutable" in r.headers["cache-control"]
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


async def test_audio_endpoints_404_for_missing_document(client):
    r = await client.get(f"/api/docs/doc-does-not-exist/audio/chunk-00000.opus?e=kokoro&v=af_heart&s=1.0")
    assert r.status_code == 404
