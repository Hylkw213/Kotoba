"""Text past an engine's `max_chars` (a stored chunk that a normalization
backfill lengthened) is synthesized in pieces and joined, instead of
failing the part permanently with the engine's 400."""

from __future__ import annotations

import base64
import io
import wave

from app.config import EngineConfig
from app.engine_schemas import SynthesizeResponse
from app.services import synth_split
from app.services.engines import EngineManager
from app.services.events import EventBus
from tests.fake_engine import FakeEngine, evenly_spaced_words, make_transport, make_wav_b64

# 305 chars, like the real failures: a sentence normalization grew past 300.
LONG = (
    "In the year two hundred and thirty-five to eight, uncertainty boiled into outright civil war, "
    "and the frontier armies, unpaid and restless, raised their own emperors one after another; "
    "the senate looked on, powerless, while the cities of the east counted the cost of every "
    "campaign and the price of grain rose beyond reach."
)


def _frames(b64: str) -> int:
    with wave.open(io.BytesIO(base64.b64decode(b64)), "rb") as wf:
        return wf.getnframes()


def _mgr(engine: FakeEngine) -> EngineManager:
    cfg = EngineConfig(id=engine.engine_id, display_name=engine.engine_id, url=engine.base_url, coresident=True)
    return EngineManager(EventBus(), [cfg], transport=make_transport([engine]))


def test_split_for_engine_pieces_fit_and_cover_the_words():
    assert len(LONG) > 300
    ranges = synth_split.split_for_engine(LONG, 300)
    assert len(ranges) == 2
    assert all(e - s <= 300 for s, e in ranges)
    assert all(LONG[s:e] == LONG[s:e].strip() for s, e in ranges)
    assert " ".join(LONG[s:e] for s, e in ranges).split() == LONG.split()


def test_max_chars_from_error():
    assert synth_split.max_chars_from_error('{"detail":"text exceeds max_chars (305 > 300)"}') == 300
    assert synth_split.max_chars_from_error('{"detail":"text must not be empty"}') is None


def test_join_shifts_words_in_time_and_text():
    a_text, b_text = "Hello there.", "General Kenobi."
    offset_b = 13

    def resp(text: str, dur: float) -> SynthesizeResponse:
        return SynthesizeResponse.model_validate(
            {
                "sample_rate": 24000, "duration_s": dur, "audio_wav_b64": make_wav_b64(dur),
                "words": evenly_spaced_words(text, dur), "timing_source": "native",
                "meta": {"gen_time_s": 0.5, "retries": 1, "degraded": False},
            }
        )

    a, b = resp(a_text, 1.0), resp(b_text, 2.0)
    out = synth_split.join_synths([(0, a), (offset_b, b)], seed=7)
    assert _frames(out.audio_wav_b64) == _frames(a.audio_wav_b64) + _frames(b.audio_wav_b64)
    assert abs(out.duration_s - 3.0) < 0.01
    assert out.meta.gen_time_s == 1.0 and out.meta.retries == 2 and out.meta.seed == 7
    assert out.words is not None and len(out.words) == len(a.words) + len(b.words)
    first_b = out.words[len(a.words)]
    assert abs(first_b.s - (b.words[0].s + 1.0)) < 0.01
    assert first_b.char_start == b.words[0].char_start + offset_b
    full = a_text + " " + b_text
    assert full[first_b.char_start:first_b.char_end] == "General"


def test_join_drops_words_when_a_piece_has_none():
    with_words = SynthesizeResponse.model_validate(
        {"sample_rate": 24000, "duration_s": 1.0, "audio_wav_b64": make_wav_b64(1.0),
         "words": evenly_spaced_words("Hi there", 1.0), "timing_source": "native",
         "meta": {"gen_time_s": 0.1}}
    )
    without = SynthesizeResponse.model_validate(
        {"sample_rate": 24000, "duration_s": 1.0, "audio_wav_b64": make_wav_b64(1.0),
         "words": None, "timing_source": "none", "meta": {"gen_time_s": 0.1}}
    )
    out = synth_split.join_synths([(0, with_words), (9, without)], seed=None)
    assert out.words is None and out.timing_source == "none"


async def test_manager_splits_text_over_the_engine_limit():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    mgr = _mgr(kokoro)
    try:
        resp = await mgr.synthesize("kokoro", LONG, "v1", 1.0)
        texts = [t for t, _, _ in kokoro.synth_calls]
        assert len(texts) == 2 and all(len(t) <= 300 for t in texts)
        assert resp.words is not None
        for w in resp.words:  # every word's span points at that word in the full text
            assert LONG[w.char_start:w.char_end] == w.w
        assert resp.words == sorted(resp.words, key=lambda w: w.s)
    finally:
        await mgr.stop()


async def test_manager_learns_the_limit_from_the_engine_400():
    """No cached /info yet: the engine's own 400 names the limit and the
    call is redone in pieces."""
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True, max_chars=200)
    mgr = _mgr(kokoro)
    try:
        for inst in mgr._pool(mgr.configs["kokoro"]):
            inst.cache = None
        resp = await mgr.synthesize("kokoro", LONG, "v1", 1.0)
        assert resp.duration_s > 0
        assert all(len(t) <= 200 for t, _, _ in kokoro.synth_calls)
    finally:
        await mgr.stop()


async def test_short_text_is_one_call():
    kokoro = FakeEngine("kokoro", "http://kokoro.test", coresident=True, initially_loaded=True)
    mgr = _mgr(kokoro)
    try:
        await mgr.synthesize("kokoro", "A short sentence.", "v1", 1.0)
        assert len(kokoro.synth_calls) == 1
    finally:
        await mgr.stop()
