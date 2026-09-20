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
    from app.config import get_docs_dir
    # Create the doc directory (as would happen in real usage)
    doc_dir = get_docs_dir() / "doc-1"
    doc_dir.mkdir(parents=True, exist_ok=True)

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
    from app.config import get_docs_dir
    # Create the doc directory (as would happen in real usage)
    doc_dir = get_docs_dir() / "doc-1"
    doc_dir.mkdir(parents=True, exist_ok=True)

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
    from app.config import get_docs_dir
    # Create the doc directory (as would happen in real usage)
    doc_dir = get_docs_dir() / "doc-2"
    doc_dir.mkdir(parents=True, exist_ok=True)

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
    # `status()` keys a non-base speed's readiness off this marker (see
    # test_status_treats_non_base_speed_without_derived_from_marker_as_stale
    # below) -- a legitimately-derived variant must carry it.
    assert sidecar["derived_from"] == "1.0"


# -- every engine synthesizes only at 1.0; every other speed is a derived
# -- atempo variant (see audio_store.BASE_SPEED) -----------------------------


def test_atempo_factors_chains_for_ratios_outside_0_5_to_2_0():
    assert audio_store._atempo_factors(1.5) == [1.5]
    assert audio_store._atempo_factors(0.8) == [0.8]
    assert audio_store._atempo_factors(3.0) == pytest.approx([2.0, 1.5])
    assert audio_store._atempo_factors(2.5) == pytest.approx([2.0, 1.25])
    assert audio_store._atempo_factors(0.3) == pytest.approx([0.5, 0.6])


async def test_derive_speed_variant_chains_atempo_above_2x(data_dir):
    from app.config import get_docs_dir
    doc_dir = get_docs_dir() / "doc-3"
    doc_dir.mkdir(parents=True, exist_ok=True)

    chunk_id = "chunk-00003"
    synth = _synth_response(6.0)  # 6s base
    await audio_store.write(
        doc_id="doc-3", chunk_id=chunk_id, engine_id="kokoro", voice_id="af_heart", speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash="h",
    )

    # 3.0x is above the single-`atempo`-instance ceiling of 2.0 -- must
    # chain (2.0 then 1.5, per _atempo_factors) rather than fail/clamp.
    opath = await audio_store.derive_speed_variant(
        doc_id="doc-3", chunk_id=chunk_id, engine_id="kokoro", voice_id="af_heart",
        from_speed=1.0, to_speed=3.0,
    )
    assert opath.exists()
    probe = _ffprobe_json(opath)
    derived_duration = float(probe["format"]["duration"])
    # 6s / 3.0 = 2.0s expected; ffmpeg/opus framing means this isn't exact.
    assert abs(derived_duration - 2.0) < 0.2

    sidecar = json.loads(audio_store.json_path("doc-3", "kokoro", "af_heart", 3.0, chunk_id).read_text())
    assert sidecar["derived_from"] == "1.0"
    assert sidecar["duration_s"] == pytest.approx(2.0)


async def test_status_treats_non_base_speed_without_derived_from_marker_as_stale(data_dir):
    """Regression test for the hybrid-speed-removal fix: before it, Kokoro
    synthesized non-1.0 speeds natively, so a `.../kokoro/<voice>/1.5/`
    cache directory could hold real, playable-but-never-derived audio with
    no `derived_from` sidecar marker. `status()` must not serve that file
    as `speed=1.5` any more (native Kokoro speed smears words past ~1.5x)
    -- it must be treated exactly like stale/missing audio, forcing a
    fresh atempo derivation from the 1.0 base on next request."""
    from app.config import get_docs_dir
    doc_dir = get_docs_dir() / "doc-4"
    doc_dir.mkdir(parents=True, exist_ok=True)

    chunk = {"id": "chunk-00004", "text": "Hello world", "text_hash": "hash-b"}
    synth = _synth_response(1.0)
    # `write()` directly at speed=1.5 -- simulates a pre-fix cached file
    # that was synthesized *natively* at 1.5x, so its sidecar has no
    # `derived_from` marker (only `derive_speed_variant` sets that).
    await audio_store.write(
        doc_id="doc-4", chunk_id=chunk["id"], engine_id="kokoro", voice_id="af_heart", speed=1.5,
        synth=synth, words=[], timing_source="native", text_hash=chunk["text_hash"],
    )
    opath = audio_store.opus_path("doc-4", "kokoro", "af_heart", 1.5, chunk["id"])
    jpath = audio_store.json_path("doc-4", "kokoro", "af_heart", 1.5, chunk["id"])
    assert opath.exists() and jpath.exists()

    assert audio_store.status(chunk, "doc-4", "kokoro", "af_heart", 1.5) == "pending"
    assert not opath.exists()
    assert not jpath.exists()


async def test_status_ready_for_legitimately_derived_variant(data_dir):
    from app.config import get_docs_dir
    doc_dir = get_docs_dir() / "doc-5"
    doc_dir.mkdir(parents=True, exist_ok=True)

    chunk = {"id": "chunk-00005", "text": "Hello world", "text_hash": "hash-c"}
    synth = _synth_response(2.0)
    await audio_store.write(
        doc_id="doc-5", chunk_id=chunk["id"], engine_id="kokoro", voice_id="af_heart", speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash=chunk["text_hash"],
    )
    await audio_store.derive_speed_variant(
        doc_id="doc-5", chunk_id=chunk["id"], engine_id="kokoro", voice_id="af_heart",
        from_speed=1.0, to_speed=1.5,
    )
    assert audio_store.status(chunk, "doc-5", "kokoro", "af_heart", 1.5) == "ready"
    # the 1.0 base itself is never subject to the derived_from check.
    assert audio_store.status(chunk, "doc-5", "kokoro", "af_heart", 1.0) == "ready"


# -- bulk status resolution (synthesis_summary/readiness_map perf fix) -----


async def test_bulk_file_status_matches_per_chunk_status_for_ready_stale_and_pending(data_dir):
    """`_bulk_file_status` (the batched resolver `synthesis_summary`/
    `readiness_map` use to check a whole document's chunks against one
    directory listing instead of 2 stats + a sidecar parse each) must
    report exactly what individual `status()` calls would -- same
    stale-pair-deletion behavior, via the shared `_chunk_ready` helper, not
    a second implementation of the rule."""
    from app.config import get_docs_dir
    doc_dir = get_docs_dir() / "doc-bulk"
    doc_dir.mkdir(parents=True, exist_ok=True)

    ready_chunk = {"id": "c-ready", "text": "hi", "text_hash": "hash-ready"}
    stale_chunk = {"id": "c-stale", "text": "hi", "text_hash": "hash-stale-new"}
    pending_chunk = {"id": "c-pending", "text": "hi", "text_hash": "hash-pending"}

    synth = _synth_response(1.0)
    await audio_store.write(
        doc_id="doc-bulk", chunk_id="c-ready", engine_id="kokoro", voice_id="v1", speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash="hash-ready",
    )
    await audio_store.write(
        doc_id="doc-bulk", chunk_id="c-stale", engine_id="kokoro", voice_id="v1", speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash="hash-stale-old",
    )
    # c-pending: never synthesized.

    chunks = [ready_chunk, stale_chunk, pending_chunk]
    result = audio_store._bulk_file_status(chunks, "doc-bulk", "kokoro", "v1", 1.0)

    assert result == {"c-ready": "ready", "c-stale": "pending", "c-pending": "pending"}
    # the stale pair was deleted, exactly like a direct status() call would.
    assert not audio_store.opus_path("doc-bulk", "kokoro", "v1", 1.0, "c-stale").exists()
    assert not audio_store.json_path("doc-bulk", "kokoro", "v1", 1.0, "c-stale").exists()

    for chunk in [ready_chunk, pending_chunk]:
        assert audio_store.status(chunk, "doc-bulk", "kokoro", "v1", 1.0) == result[chunk["id"]]


async def test_sidecar_field_cache_avoids_reparsing_unchanged_sidecar(data_dir, monkeypatch):
    """A repeat `status()` check against an unchanged sidecar must not
    re-open/re-parse its JSON -- `synthesis_summary`/`readiness_map`
    re-resolve every chunk's status on every poll, so this cache (keyed by
    `(path, mtime_ns, size)`) is what keeps a mostly-ready document's
    repeat checks cheap instead of re-reading the whole ready prefix from
    disk every time."""
    from pathlib import Path

    from app.config import get_docs_dir

    doc_dir = get_docs_dir() / "doc-cache"
    doc_dir.mkdir(parents=True, exist_ok=True)

    chunk = {"id": "c0", "text": "hi", "text_hash": "hash-0"}
    synth = _synth_response(1.0)
    await audio_store.write(
        doc_id="doc-cache", chunk_id="c0", engine_id="kokoro", voice_id="v1", speed=1.0,
        synth=synth, words=[], timing_source="native", text_hash="hash-0",
    )

    # First call primes the cache.
    assert audio_store.status(chunk, "doc-cache", "kokoro", "v1", 1.0) == "ready"

    calls = {"n": 0}
    real_read_text = Path.read_text

    def counting_read_text(self, *args, **kwargs):
        if self.suffix == ".json":
            calls["n"] += 1
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read_text)

    for _ in range(5):
        assert audio_store.status(chunk, "doc-cache", "kokoro", "v1", 1.0) == "ready"

    assert calls["n"] == 0
