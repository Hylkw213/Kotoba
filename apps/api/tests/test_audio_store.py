"""`services/audio_store.py`: opus encoding, sidecar writing, stale-cache
invalidation via `text_hash`, and atempo-derived speed variants. Requires a
real `ffmpeg` on PATH (verified present in this environment)."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from app.engine_schemas import SynthesizeMeta, SynthesizeResponse
from app.services import audio_store
from tests.fake_engine import make_wav_b64

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")


def _synth_response(duration_s: float = 1.0) -> SynthesizeResponse:
    return SynthesizeResponse(
        sample_rate=24000,
        duration_s=duration_s,
        audio_wav_b64=make_wav_b64(duration_s),
        words=None,
        timing_source="native",
        meta=SynthesizeMeta(seed=None, gen_time_s=0.1, retries=0),
    )


def _ffprobe_json(path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, check=True,
    )
    return json.loads(out.stdout)


async def test_write_produces_opus_audio_and_sidecar(data_dir):
    chunk = {"id": "chunk-00000", "text": "Hello world", "text_hash": "hash-a"}
    words = [{"w": "Hello", "s": 0.0, "e": 0.5, "char_start": 0, "char_end": 5}]
    synth = _synth_response(1.0)

    opath = await audio_store.write(
        doc_id="doc-1", chunk_id=chunk["id"], engine_id="kokoro", voice_id="af_heart", speed=1.0,
        synth=synth, words=words, timing_source="native", text_hash=chunk["text_hash"],
    )

    assert opath.exists()
    probe = _ffprobe_json(opath)
    assert probe["streams"][0]["codec_name"] == "opus"
    assert float(probe["format"]["duration"]) > 0.5

    jpath = audio_store.json_path("doc-1", "kokoro", "af_heart", 1.0, chunk["id"])
    sidecar = json.loads(jpath.read_text())
    assert sidecar["chunk_id"] == chunk["id"]
    assert sidecar["engine_id"] == "kokoro"
    assert sidecar["text_hash"] == "hash-a"
    assert sidecar["words"] == words
    assert sidecar["degraded"] is False

    assert audio_store.status(chunk, "doc-1", "kokoro", "af_heart", 1.0) == "ready"


async def test_status_pending_when_no_file(data_dir):
    chunk = {"id": "chunk-missing", "text": "x", "text_hash": "h"}
    assert audio_store.status(chunk, "doc-1", "kokoro", "af_heart", 1.0) == "pending"


async def test_status_stale_hash_is_treated_as_pending_and_deleted(data_dir):
    chunk = {"id": "chunk-00001", "text": "Hello world", "text_hash": "old-hash"}
    synth = _synth_response(1.0)
    await audio_store.write(
        doc_id="doc-1", chunk_id=chunk["id"], engine_id="kokoro", voice_id="af_heart", speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash=chunk["text_hash"],
    )
    opath = audio_store.opus_path("doc-1", "kokoro", "af_heart", 1.0, chunk["id"])
    jpath = audio_store.json_path("doc-1", "kokoro", "af_heart", 1.0, chunk["id"])
    assert opath.exists() and jpath.exists()

    # Source re-extracted -> chunk's text_hash changed, but the cached
    # audio (encoded from the old text) is still sitting on disk.
    stale_chunk = {**chunk, "text_hash": "new-hash-after-re-extraction"}
    assert audio_store.status(stale_chunk, "doc-1", "kokoro", "af_heart", 1.0) == "pending"
    assert not opath.exists()
    assert not jpath.exists()


async def test_derive_speed_variant_scales_duration_and_word_timings(data_dir):
    chunk_id = "chunk-00002"
    words = [
        {"w": "Hello", "s": 0.0, "e": 0.5, "char_start": 0, "char_end": 5},
        {"w": "world", "s": 0.5, "e": 1.0, "char_start": 6, "char_end": 11},
    ]
    synth = _synth_response(2.0)
    await audio_store.write(
        doc_id="doc-2", chunk_id=chunk_id, engine_id="chatterbox", voice_id="v1", speed=1.0,
        synth=synth, words=words, timing_source="aligned", text_hash="h",
    )

    ratio = 1.5
    opath = await audio_store.derive_speed_variant(
        doc_id="doc-2", chunk_id=chunk_id, engine_id="chatterbox", voice_id="v1",
        from_speed=1.0, to_speed=ratio,
    )
    assert opath.exists()
    probe = _ffprobe_json(opath)
    assert probe["streams"][0]["codec_name"] == "opus"
    derived_duration = float(probe["format"]["duration"])
    # atempo=1.5 -> ~2/1.5s of audio; ffmpeg/opus framing means this isn't
    # exact, so allow some slack.
    assert 1.0 < derived_duration < 1.6

    sidecar = json.loads(audio_store.json_path("doc-2", "chatterbox", "v1", ratio, chunk_id).read_text())
    assert sidecar["speed"] == ratio
    assert sidecar["duration_s"] == pytest.approx(2.0 / ratio)
    assert sidecar["words"][0]["s"] == pytest.approx(0.0)
    assert sidecar["words"][0]["e"] == pytest.approx(0.5 / ratio)
    assert sidecar["words"][1]["s"] == pytest.approx(0.5 / ratio)
    assert sidecar["words"][1]["e"] == pytest.approx(1.0 / ratio)
    # word text/char offsets are untouched by a speed change
    assert sidecar["words"][0]["w"] == "Hello"
    assert sidecar["words"][1]["char_start"] == 6
