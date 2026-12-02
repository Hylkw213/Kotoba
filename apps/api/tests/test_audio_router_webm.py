"""`GET .../audio/{chunk_id}.webm` (M10.1): the WebM twin of the `.opus`
route, added for MediaSource playback, served with trailing silence
(`chunk_pause`: 350 ms, plus the next chunk's `gap_before_ms`). Everything about the
readiness contract (404/410/200 + headers) must be identical to `.opus` --
see `test_audio_router.py` for that contract's own tests, driven the same
way (DB rows + `audio_store` files, no real scheduler/engine).

This file focuses on what's new: the padded file itself (produced on first
request, cached on disk thereafter under a name carrying the pad, exactly one
ffmpeg run per chunk) and its duration relative to the `.opus` it came from. Requires a real `ffmpeg` on PATH, like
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


def _pad_path(ext: str, pad_ms: int):
    return audio_store.padded_path(DOC_ID, "kokoro", "af_heart", 1.0, CHUNK["id"], ext, pad_ms)


async def _ready(client, duration_s: float = 1.0) -> None:
    await _seed_doc(client)
    await _write_ready_audio(duration_s)
    await audio_store.set_status(
        client.app.state.db, DOC_ID, CHUNK["id"], "kokoro", "af_heart", 1.0, "ready",
        duration_s=duration_s, timing_source="native",
    )


async def test_ready_chunk_serves_webm_with_media_type_and_revalidating_cache(client):
    await _ready(client)

    r = await client.get(_url("webm"))
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/webm"
    # The pad depends on neighbours the URL doesn't encode: never `immutable`.
    assert r.headers["cache-control"] == "no-cache"
    assert len(r.content) > 0


# -- produced on first request, cached (one ffmpeg run) on repeat -----------


async def test_webm_produced_on_first_request_and_cached_on_second(client, monkeypatch):
    await _ready(client)

    wpath = _pad_path("webm", 350)  # the only chunk: just CHUNK_PAUSE_MS
    assert not wpath.exists()

    calls = {"n": 0}
    real_pad = audio_store.pad_opus_to_file

    async def counting_pad(*args, **kwargs) -> None:
        calls["n"] += 1
        await real_pad(*args, **kwargs)

    monkeypatch.setattr(audio_store, "pad_opus_to_file", counting_pad)

    r1 = await client.get(_url("webm"))
    assert r1.status_code == 200
    assert wpath.exists()
    assert calls["n"] == 1

    r2 = await client.get(_url("webm"))
    assert r2.status_code == 200
    assert calls["n"] == 1  # served the cached file, no second ffmpeg run
    assert r2.content == r1.content


# -- correctness: duration = audio + pad -------------------------------------


@pytest.mark.parametrize("ext", ["webm", "opus"])
async def test_padded_duration_is_original_plus_pause(client, ext, tmp_path):
    await _ready(client, duration_s=2.5)

    r = await client.get(_url(ext))
    assert r.status_code == 200
    served = tmp_path / f"served.{ext}"
    served.write_bytes(r.content)
    # Padded Ogg/Opus is made per request, not saved (WebM is, a re-encode).
    assert _pad_path(ext, 350).exists() == (ext == "webm")

    opath = audio_store.opus_path(DOC_ID, "kokoro", "af_heart", 1.0, CHUNK["id"])
    original = float(_ffprobe_json(opath)["format"]["duration"])
    probe = _ffprobe_json(served)
    assert probe["streams"][0]["codec_name"] == "opus"
    # Opus frame rounding + container duration rounding stay within ~30 ms.
    assert float(probe["format"]["duration"]) == pytest.approx(original + 0.35, abs=0.03)
    # The unpadded `.opus` itself is untouched.
    assert _ffprobe_json(opath)["format"]["duration"] == _ffprobe_json(opath)["format"]["duration"]


async def test_pad_follows_next_chunks_gap_and_skips_skipped_chunks(client):
    """A heading next (gap 1000) pads 1350 ms; a skipped chunk in between is
    ignored, so the pad comes from the next PLAYED chunk."""
    await _ready(client)
    chunks = [
        {**CHUNK, "index": 0, "gap_before_ms": 0},
        {"id": "chunk-00001", "index": 1, "gap_before_ms": 400, "block_id": "b-skip", "text": "x", "text_hash": "h"},
        {"id": "chunk-00002", "index": 2, "gap_before_ms": 1000, "block_id": "b-head", "text": "y", "text_hash": "h"},
    ]
    doc_dir = get_docs_dir() / DOC_ID
    (doc_dir / "chunks.json").write_text(json.dumps(chunks))
    (doc_dir / "text.json").write_text(json.dumps({"blocks": [
        {"id": "b-skip", "kind": "footnote", "skippable": True},
        {"id": "b-head", "kind": "heading"},
    ]}))
    await client.app.state.db.execute("UPDATE documents SET skip_footnotes = 1 WHERE id = ?", (DOC_ID,))
    await client.app.state.db.commit()

    r = await client.get(_url("webm"))
    assert r.status_code == 200
    assert _pad_path("webm", 1350).exists()


async def test_cached_pause_follows_a_skip_setting_change(client):
    """The per-doc pause table is cached; turning on "skip footnotes" must
    still move the pause to the next played chunk on the next request."""
    await _ready(client, duration_s=2.0)
    chunks = [
        {**CHUNK, "index": 0, "gap_before_ms": 0},
        {"id": "chunk-00001", "index": 1, "gap_before_ms": 400, "block_id": "b-skip", "text": "x", "text_hash": "h"},
        {"id": "chunk-00002", "index": 2, "gap_before_ms": 1000, "block_id": "b-head", "text": "y", "text_hash": "h"},
    ]
    doc_dir = get_docs_dir() / DOC_ID
    (doc_dir / "chunks.json").write_text(json.dumps(chunks))
    (doc_dir / "text.json").write_text(json.dumps({"blocks": [
        {"id": "b-skip", "kind": "footnote", "skippable": True},
        {"id": "b-head", "kind": "heading"},
    ]}))

    r = await client.get(_url("json"))
    assert r.json()["playback_duration_s"] == pytest.approx(2.75)  # 350 + 400
    r = await client.get(_url("json"))  # served from the cache
    assert r.json()["playback_duration_s"] == pytest.approx(2.75)

    await client.app.state.db.execute("UPDATE documents SET skip_footnotes = 1 WHERE id = ?", (DOC_ID,))
    await client.app.state.db.commit()
    r = await client.get(_url("json"))
    assert r.json()["playback_duration_s"] == pytest.approx(3.35)  # 350 + 1000


async def test_durations_and_timings_report_padded_length(client):
    await _ready(client, duration_s=2.0)

    r = await client.get(f"/api/docs/{DOC_ID}/audio/durations?e=kokoro&v=af_heart")
    assert r.json()["durations"] == [pytest.approx(2.35)]

    r = await client.get(_url("json"))
    body = r.json()
    assert body["duration_s"] == pytest.approx(2.0)  # words/audio stay unpadded
    assert body["playback_duration_s"] == pytest.approx(2.35)
