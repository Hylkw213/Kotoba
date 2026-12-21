"""Every voice at about the same volume (services/voice_levels.py)."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from app.config import get_data_dir
from app.services import audio_store, export, ogg_opus, voice_levels

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")
DOC = "d-levels"


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    return tmp_path


def _part(voice: str, name: str, volume_db: float, seconds: float = 5.0, made_by: str | None = None):
    path = audio_store.opus_path(DOC, "kokoro", voice, 1.0, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"sine=f=440:r=24000:d={seconds}",
         "-af", f"volume={volume_db}dB", "-c:a", "libopus", "-b:a", "24k", str(path)], check=True)
    path.with_suffix(".json").write_text(json.dumps(
        {"v": 2, "engine_id": "kokoro", "voice_id": made_by or voice, "duration_s": seconds, "words": []}))
    return path


def _loudness(data: bytes, path) -> float:
    path.write_bytes(data)
    return voice_levels.measure(path)[0]


async def test_quiet_and_loud_voices_are_served_and_exported_alike(data):
    files = {}
    for voice, volume in (("quiet", -9.0), ("loud", 6.0)):
        files[voice] = [_part(voice, f"c{i}", volume) for i in range(2)][0]
    before = {v: voice_levels.measure(p)[0] for v, p in files.items()}
    assert before["loud"] - before["quiet"] > 12
    stored = {v: p.read_bytes() for v, p in files.items()}
    for voice, path in files.items():
        opus = await audio_store.padded_opus_bytes(DOC, "kokoro", voice, 1.0, "c0", 300)
        webm = await audio_store.ensure_padded(DOC, "kokoro", voice, 1.0, "c0", "webm", 300)
        wav = data / "x.wav"
        await export._decode_opus_to_wav(path, wav, 300, voice_levels.gain_db(path))
        for got in (_loudness(opus, data / "x.opus"), voice_levels.measure(webm)[0], voice_levels.measure(wav)[0]):
            assert got == pytest.approx(voice_levels.TARGET_LUFS, abs=0.6), voice
        assert path.read_bytes() == stored[voice]


def test_a_voice_keeps_its_level_and_its_loud_heading():
    text = _part("v", "c1", -6.0, 9.0)
    gain = voice_levels.gain_db(text)
    heading = _part("v", "c0", 0.0, 1.0)
    voice_levels._levels.clear()  # the app starts again
    assert voice_levels.gain_db(heading) == gain != 0
    assert list(json.loads((get_data_dir() / "voice-levels.json").read_text())) == ["kokoro|v"]


def test_a_kept_part_has_the_level_of_its_own_voice():
    own = voice_levels.gain_db(_part("quiet", "c0", -9.0, 9.0))
    _part("loud", "c0", 6.0, 9.0)
    kept = _part("loud", "c1", -9.0, 9.0, made_by="quiet")
    assert voice_levels.gain_db(kept) == own
    assert voice_levels.gain_db(kept.with_name("c0.opus")) < own


def test_too_little_speech_is_measured_again_later():
    voice_levels.gain_db(_part("v", "c0", 0.0, 1.0))
    assert not (get_data_dir() / "voice-levels.json").exists()


def test_what_cannot_be_measured_is_left_alone():
    path = _part("v", "c0", -90.0, 3.0)
    assert voice_levels.gain_db(path) == 0
    path.write_bytes(b"not audio")
    assert voice_levels.gain_db(path) == 0
    with pytest.raises(ValueError):
        ogg_opus.with_gain(b"not audio", 3.0)


def test_never_louder_than_the_peak_allows():
    path = _part("v", "c0", 0.0, 9.0)
    voice_levels._load(voice_levels._path())["kokoro|v"] = [-30.0, -3.0]
    assert voice_levels.gain_db(path) == 2.0


async def test_a_part_that_changes_voice_while_it_is_measured(data, monkeypatch):
    """The level belongs to the voice whose audio was read, and the response is that audio."""
    quiet, loud = _part("quiet", "c0", -9.0), _part("loud", "c0", 6.0)
    was, right = quiet.read_bytes(), voice_levels.TARGET_LUFS - voice_levels.measure(quiet)[0]
    real = voice_levels.gain_db

    def swapped_first(opus, part=None):
        for ext in (".opus", ".json"):
            audio_store.link_or_copy(loud.with_suffix(ext), quiet.with_suffix(ext))
        return real(opus, part)

    monkeypatch.setattr(voice_levels, "gain_db", swapped_first)
    part = audio_store.read_part(quiet)
    served = audio_store.padded_opus_bytes_sync(
        DOC, "kokoro", "quiet", 1.0, "c0", 300, await audio_store.opus_silence(), part)
    assert ogg_opus._audio_packets(served)[1][:50] == ogg_opus._audio_packets(was)[1][:50]
    assert _loudness(served, data / "x.opus") == pytest.approx(voice_levels.TARGET_LUFS, abs=1)
    assert real(quiet, part) == pytest.approx(right, abs=0.5)


def test_a_sample_is_as_loud_as_the_voice_is_in_a_book(data):
    clip = _part("quiet", "sample", -9.0).read_bytes()
    assert _loudness(voice_levels.level_clip(clip, "kokoro", "quiet"), data / "x.opus") == pytest.approx(
        voice_levels.TARGET_LUFS, abs=1)
    voice_levels._save(voice_levels._path(), {"kokoro|quiet": [voice_levels.TARGET_LUFS - 3, -20.0]})
    voice_levels._levels.clear()
    before = voice_levels.measure(data / "x.opus") and voice_levels.measure(clip)[0]
    assert _loudness(voice_levels.level_clip(clip, "kokoro", "quiet"), data / "x.opus") == pytest.approx(before + 3, abs=0.5)
    # Deleted: another voice can get its id.
    voice_levels.forget("kokoro", "quiet")
    voice_levels._levels.clear()
    assert "kokoro|quiet" not in voice_levels._load(voice_levels._path())
