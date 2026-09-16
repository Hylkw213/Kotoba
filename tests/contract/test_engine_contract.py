"""Engine HTTP contract test — run against ANY `engines/*` container.

Same suite for every engine image (see the plan's "Testing strategy ->
Engine contract"). Deliberately dependency-light (httpx, numpy, stdlib
`wave`/`base64`) so `scripts/contract-test.sh` can run it via
`uv run --with pytest --with httpx --with numpy` with no project install.

Usage:
    pytest tests/contract --engine-url http://localhost:8101
"""

from __future__ import annotations

import base64
import io
import wave

import httpx
import numpy as np
import pytest

SAMPLE_TEXT = "Hello world, this is a contract test of the speech engine."


def _client(engine_url: str) -> httpx.Client:
    return httpx.Client(base_url=engine_url, timeout=60.0)


def _decode_wav(audio_wav_b64: str) -> tuple[np.ndarray, int, int]:
    """Returns (int16 samples, sample_rate, n_channels)."""
    raw = base64.b64decode(audio_wav_b64)
    with wave.open(io.BytesIO(raw), "rb") as wf:
        assert wf.getsampwidth() == 2, "audio must be 16-bit PCM"
        n_channels = wf.getnchannels()
        sample_rate = wf.getframerate()
        frames = wf.readframes(wf.getnframes())
    samples = np.frombuffer(frames, dtype=np.int16)
    return samples, sample_rate, n_channels


def _get_info(engine_url: str) -> dict:
    with _client(engine_url) as client:
        r = client.get("/info")
        r.raise_for_status()
        return r.json()


def _get_voices(engine_url: str) -> list[dict]:
    with _client(engine_url) as client:
        r = client.get("/voices")
        r.raise_for_status()
        return r.json()


def _default_voice(engine_url: str) -> str:
    voices = _get_voices(engine_url)
    assert voices, "expected at least one voice to run synth-dependent tests"
    return voices[0]["id"]


# --- /health -----------------------------------------------------------


def test_health_answers_even_when_not_loaded(engine_url: str) -> None:
    with _client(engine_url) as client:
        r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    for field in ("engine_id", "status", "loaded", "warm", "device"):
        assert field in body, f"/health missing '{field}'"
    assert body["status"] in {"idle", "loading", "ready", "error"}
    assert isinstance(body["loaded"], bool)
    assert isinstance(body["warm"], bool)


# --- /info ---------------------------------------------------------------


def test_info_fields(engine_url: str) -> None:
    info = _get_info(engine_url)
    required = {
        "engine_id",
        "display_name",
        "version",
        "license",
        "max_chars",
        "supports_speed",
        "timing_source",
        "coresident",
        "voice_kind",
        "sample_rate",
    }
    missing = required - info.keys()
    assert not missing, f"/info missing fields: {missing}"
    assert info["max_chars"] > 0
    assert info["sample_rate"] > 0
    assert info["timing_source"] in {"native", "aligned", "none"}
    assert info["voice_kind"] in {"preset", "reference"}
    assert isinstance(info["supports_speed"], bool)
    assert isinstance(info["coresident"], bool)
    # `languages` is optional-with-default on the wire (an unrebuilt engine
    # image predating this field, e.g. Chatterbox, simply won't send it —
    # see CLAUDE.md's contract note) — assert its shape only when present.
    if "languages" in info:
        assert isinstance(info["languages"], list) and info["languages"], (
            "languages, if present, must be a non-empty list"
        )
        assert all(isinstance(code, str) and code for code in info["languages"])


# --- /voices ---------------------------------------------------------------


def test_voices_list_shape(engine_url: str) -> None:
    voices = _get_voices(engine_url)
    assert isinstance(voices, list)
    info = _get_info(engine_url)
    if info["voice_kind"] == "preset":
        assert voices, "preset-voice engines must list at least one voice"
    for v in voices:
        assert "id" in v and "name" in v
        # `language`/`language_label` are optional-with-default on the wire
        # (same rationale as `languages` on /info above) — assert their
        # shape only when the engine actually sends them.
        if "language" in v:
            assert isinstance(v["language"], str) and v["language"]
        if "language_label" in v:
            assert isinstance(v["language_label"], str) and v["language_label"]


# --- /synthesize: validation --------------------------------------------


def test_synthesize_empty_text_is_400(engine_url: str) -> None:
    voice = _default_voice(engine_url)
    with _client(engine_url) as client:
        r = client.post("/synthesize", json={"text": "", "voice": voice})
    assert r.status_code == 400


def test_synthesize_over_max_chars_is_400(engine_url: str) -> None:
    info = _get_info(engine_url)
    voice = _default_voice(engine_url)
    too_long = "a" * (info["max_chars"] + 1)
    with _client(engine_url) as client:
        r = client.post("/synthesize", json={"text": too_long, "voice": voice})
    assert r.status_code == 400


# --- /synthesize: happy path --------------------------------------------


def test_synthesize_decodable_and_in_duration_bounds(engine_url: str) -> None:
    info = _get_info(engine_url)
    voice = _default_voice(engine_url)
    with _client(engine_url) as client:
        r = client.post("/synthesize", json={"text": SAMPLE_TEXT, "voice": voice})
    assert r.status_code == 200, r.text
    body = r.json()

    for field in ("sample_rate", "duration_s", "audio_wav_b64", "timing_source", "meta"):
        assert field in body, f"/synthesize response missing '{field}'"

    samples, wav_rate, n_channels = _decode_wav(body["audio_wav_b64"])
    assert n_channels == 1, "audio must be mono"
    assert wav_rate == body["sample_rate"] == info["sample_rate"]
    assert samples.size > 0
    assert np.any(samples != 0), "decoded audio is pure silence"

    n_chars = len(SAMPLE_TEXT)
    lower, upper = n_chars / 30, n_chars / 4
    assert lower <= body["duration_s"] <= upper, (
        f"duration_s={body['duration_s']} outside plausible bounds "
        f"[{lower:.2f}, {upper:.2f}] for {n_chars} chars"
    )

    meta = body["meta"]
    assert meta["gen_time_s"] >= 0
    assert meta["retries"] >= 0


def test_synthesize_words_well_formed(engine_url: str) -> None:
    info = _get_info(engine_url)
    voice = _default_voice(engine_url)
    with _client(engine_url) as client:
        r = client.post("/synthesize", json={"text": SAMPLE_TEXT, "voice": voice})
    assert r.status_code == 200, r.text
    body = r.json()

    if info["timing_source"] == "none" or body["words"] is None:
        pytest.skip("engine reports no word timings (timing_source=none)")

    words = body["words"]
    assert words, "timing_source != none but words is empty"
    duration_s = body["duration_s"]
    n_chars = len(SAMPLE_TEXT)

    prev_char_end = -1
    prev_s = -1.0
    for w in words:
        for field in ("w", "s", "e", "char_start", "char_end"):
            assert field in w, f"word missing '{field}': {w}"
        assert w["s"] is not None and w["e"] is not None, f"word has null timestamp: {w}"
        assert w["s"] <= w["e"], f"word start after end: {w}"
        # small tolerance for trailing-silence trim rounding
        assert w["e"] <= duration_s + 0.25, f"word end past audio duration: {w}"
        assert 0 <= w["char_start"] < w["char_end"] <= n_chars, f"word char offsets out of range: {w}"
        assert w["s"] >= prev_s, f"word start times not monotonic: {w}"
        assert w["char_start"] >= prev_char_end - 1, f"word char offsets not roughly monotonic: {w}"
        prev_s = w["s"]
        prev_char_end = w["char_end"]


# --- seed determinism (optional per contract) ---------------------------


def test_seed_determinism_where_supported(engine_url: str) -> None:
    voice = _default_voice(engine_url)
    with _client(engine_url) as client:
        r1 = client.post(
            "/synthesize", json={"text": SAMPLE_TEXT, "voice": voice, "seed": 12345}
        )
        r2 = client.post(
            "/synthesize", json={"text": SAMPLE_TEXT, "voice": voice, "seed": 12345}
        )
    assert r1.status_code == 200 and r2.status_code == 200
    samples1, _, _ = _decode_wav(r1.json()["audio_wav_b64"])
    samples2, _, _ = _decode_wav(r2.json()["audio_wav_b64"])
    if samples1.shape != samples2.shape or not np.array_equal(samples1, samples2):
        pytest.skip(
            "engine does not produce bit-identical output for a fixed seed "
            "(contract only requires determinism 'where supported')"
        )


# --- /unload -------------------------------------------------------------


def test_unload_makes_health_report_not_loaded(engine_url: str) -> None:
    with _client(engine_url) as client:
        r = client.post("/unload")
        assert r.status_code == 200
        health = client.get("/health").json()
    assert health["loaded"] is False
