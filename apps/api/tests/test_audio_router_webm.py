"""`GET .../audio/{chunk_id}.webm` (M10.1): the lazy `-c:a copy` remux of
the `.opus` route, added for MediaSource playback. Everything about the
readiness contract (404/410/200 + headers) must be identical to `.opus` --
see `test_audio_router.py` for that contract's own tests, driven the same
way (DB rows + `audio_store` files, no real scheduler/engine).

This file focuses on what's new: the remux itself (produced on first
request, cached on disk thereafter, exactly one ffmpeg run per chunk) and
its correctness (same duration, byte-identical decoded audio) relative to
the `.opus` it was remuxed from. Requires a real `ffmpeg` on PATH, like
`test_audio_store.py`."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from app.config import get_docs_dir
from app.engine_schemas import SynthesizeMeta, SynthesizeResponse
from app.services import audio_store
from tests.fake_engine import make_wav_b64

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")

DOC_ID = "doc-webm-test"
CHUNK = {"id": "chunk-00000", "text": "Hello there friend", "text_hash": "hash-1"}


def _ffprobe_json(path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, check=True,
    )
    return json.loads(out.stdout)


def _decode_to_pcm(path) -> bytes:
    """Decodes `path` (whatever container) to raw signed-16-bit PCM, so two
    different containers wrapping the same Opus packets can be compared for
    byte-identical decoded audio regardless of container framing."""
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path), "-f", "s16le", "-"],
        capture_output=True, check=True,
    )
    return out.stdout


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


async def _write_ready_audio(duration_s: float = 1.0) -> None:
    synth = SynthesizeResponse(
        sample_rate=24000, duration_s=duration_s, audio_wav_b64=make_wav_b64(duration_s),
        words=None, timing_source="native", meta=SynthesizeMeta(seed=None, gen_time_s=0.1, retries=0),
    )
    words = [{"w": "Hello", "s": 0.0, "e": 0.5, "char_start": 0, "char_end": 5}]
    await audio_store.write(
        doc_id=DOC_ID, chunk_id=CHUNK["id"], engine_id="kokoro", voice_id="af_heart", speed=1.0,
        synth=synth, words=words, timing_source="native", text_hash=CHUNK["text_hash"],
    )


def _url(kind: str) -> str:
    return f"/api/docs/{DOC_ID}/audio/{CHUNK['id']}.{kind}?e=kokoro&v=af_heart&s=1.0"


# -- readiness contract must match `.opus` exactly --------------------------


async def test_missing_chunk_webm_returns_404_pending_with_retry_after(client):
    await _seed_doc(client)
    r_opus = await client.get(_url("opus"))
    r_webm = await client.get(_url("webm"))
    assert r_webm.status_code == r_opus.status_code == 404
    assert r_webm.headers["retry-after"] == r_opus.headers["retry-after"] == "2"
    assert r_webm.json() == r_opus.json() == {"status": "pending"}


async def test_synthesizing_status_reflected_in_404_body_webm(client):
    await _seed_doc(client)
    await audio_store.set_status(
        client.app.state.db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0, "synthesizing"
    )
    r_opus = await client.get(_url("opus"))
    r_webm = await client.get(_url("webm"))
    assert r_webm.status_code == r_opus.status_code == 404
    assert r_webm.json() == r_opus.json() == {"status": "synthesizing"}


async def test_failed_status_returns_410_webm(client):
    await _seed_doc(client)
    await audio_store.set_status(
        client.app.state.db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0, "failed", error="boom"
    )
    r_opus = await client.get(_url("opus"))
    r_webm = await client.get(_url("webm"))
    assert r_webm.status_code == r_opus.status_code == 410
    assert r_webm.json() == r_opus.json() == {"status": "failed", "error": "boom"}


async def test_webm_endpoint_404_for_missing_document(client):
    r = await client.get(f"/api/docs/doc-does-not-exist/audio/chunk-00000.webm?e=kokoro&v=af_heart&s=1.0")
    assert r.status_code == 404


# -- ready: served, media type, cache headers --------------------------------


async def test_ready_chunk_serves_webm_with_media_type_and_cache_headers(client):
    await _seed_doc(client)
    await _write_ready_audio()
    await audio_store.set_status(
        client.app.state.db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0, "ready",
        duration_s=1.0, timing_source="native",
    )

    r = await client.get(_url("webm"))
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/webm"
    assert "immutable" in r.headers["cache-control"]
    assert len(r.content) > 0


# -- produced on first request, cached (one ffmpeg run) on repeat -----------


async def test_webm_produced_on_first_request_and_cached_on_second(client, monkeypatch):
    await _seed_doc(client)
    await _write_ready_audio()
    await audio_store.set_status(
        client.app.state.db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0, "ready",
        duration_s=1.0, timing_source="native",
    )

    wpath = audio_store.webm_path(DOC_ID, "kokoro", "af_heart", 1.0, CHUNK["id"])
    assert not wpath.exists()

    calls = {"n": 0}
    real_remux = audio_store.remux_opus_to_webm_file

    async def counting_remux(opus_bytes: bytes, out_path) -> None:
        calls["n"] += 1
        await real_remux(opus_bytes, out_path)

    monkeypatch.setattr(audio_store, "remux_opus_to_webm_file", counting_remux)

    r1 = await client.get(_url("webm"))
    assert r1.status_code == 200
    assert wpath.exists()
    assert calls["n"] == 1

    r2 = await client.get(_url("webm"))
    assert r2.status_code == 200
    assert calls["n"] == 1  # served the cached file, no second ffmpeg run
    assert r2.content == r1.content


# -- correctness: lossless remux ---------------------------------------------


async def test_webm_duration_matches_opus_duration(client):
    await _seed_doc(client)
    await _write_ready_audio(duration_s=2.5)
    await audio_store.set_status(
        client.app.state.db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0, "ready",
        duration_s=2.5, timing_source="native",
    )

    r = await client.get(_url("webm"))
    assert r.status_code == 200

    opath = audio_store.opus_path(DOC_ID, "kokoro", "af_heart", 1.0, CHUNK["id"])
    wpath = audio_store.webm_path(DOC_ID, "kokoro", "af_heart", 1.0, CHUNK["id"])

    opus_probe = _ffprobe_json(opath)
    webm_probe = _ffprobe_json(wpath)
    assert webm_probe["streams"][0]["codec_name"] == "opus"

    opus_duration = float(opus_probe["format"]["duration"])
    webm_duration = float(webm_probe["format"]["duration"])
    # "within a millisecond or two" -- measured drift on a real remux is
    # ~1.5ms (Opus's own granule-position duration vs. WebM's Segment Info
    # Duration rounding to the millisecond); 10ms leaves headroom without
    # being loose enough to hide a real problem (e.g. a re-encode, or a
    # dropped/duplicated packet).
    assert webm_duration == pytest.approx(opus_duration, abs=0.01)


async def test_webm_decoded_audio_byte_identical_to_opus(client):
    """`-c:a copy` must be a true container remux: decoding both files back
    to raw PCM must produce identical bytes -- proof (not assertion) that
    no re-encode happened."""
    await _seed_doc(client)
    await _write_ready_audio(duration_s=1.0)
    await audio_store.set_status(
        client.app.state.db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0, "ready",
        duration_s=1.0, timing_source="native",
    )

    r = await client.get(_url("webm"))
    assert r.status_code == 200

    opath = audio_store.opus_path(DOC_ID, "kokoro", "af_heart", 1.0, CHUNK["id"])
    wpath = audio_store.webm_path(DOC_ID, "kokoro", "af_heart", 1.0, CHUNK["id"])

    opus_pcm = _decode_to_pcm(opath)
    webm_pcm = _decode_to_pcm(wpath)
    assert len(opus_pcm) > 0
    assert opus_pcm == webm_pcm
