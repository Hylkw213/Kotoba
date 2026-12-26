"""`services/word_stops.py`: where to stop after a word, and better word times
for audio that is there already."""

from __future__ import annotations

import base64
import io
import json
import wave
from typing import Any

import numpy as np
import pytest

from app.config import get_docs_dir
from app.engine_schemas import SynthesizeMeta, SynthesizeResponse, WordTiming
from app.services import audio_store, word_stops
from app.services.word_stops import RATE, loudness, silence_around, stop_times
from tests.dbwrite import write

DOC_ID = "doc-stops"
TEXT = "uno dos tres"
CHUNK = {"id": "chunk-00000", "text": TEXT, "normalized_text": TEXT, "text_hash": "h", "language": "es"}
URL = f"/api/docs/{DOC_ID}/audio/chunk-00000.json?e=kokoro&v=ef_dora&s=1.0"


def _sound(*spoken: tuple[float, float], length: float = 1.5) -> np.ndarray:
    """A tone at the times given, silence elsewhere."""
    t = np.arange(round(length * RATE)) / RATE
    on = np.zeros_like(t)
    for s, e in spoken:
        on[(t >= s) & (t < e)] = 1
    return 0.3 * np.sin(2 * np.pi * 200 * t) * on


def _words(*times: tuple[float, float]) -> list[dict[str, Any]]:
    out, at = [], 0
    for w, (s, e) in zip(TEXT.split(), times):
        out.append({"w": w, "s": s, "e": e, "char_start": at, "char_end": at + len(w)})
        at += len(w) + 1
    return out


def _stops(sound: np.ndarray, words: list[dict[str, Any]], source: str = "native") -> list[float]:
    return stop_times(words, loudness(sound), len(sound) / RATE, source)


def test_how_long_the_voice_is_silent_where_it_stops():
    sound = _sound((0.1, 0.5), (0.53, 0.9), (1.2, 1.4))
    short, comma, end = silence_around([0.515, 1.05, 1.45], loudness(sound))
    assert short <= 0.03 and comma == pytest.approx(0.3, abs=0.03) and end == pytest.approx(0.1, abs=0.03)
    assert silence_around([0.3], loudness(sound)) == [0.0]  # in the middle of a word
    assert silence_around([0.3], loudness(np.zeros(RATE))) == [0.0]


def test_the_stop_is_in_the_silence_near_the_boundary():
    # The words are timed 30 ms early: their end is inside the sound.
    sound = _sound((0.1, 0.5), (0.53, 0.9), (0.93, 1.4))
    stops = _stops(sound, _words((0.1, 0.48), (0.48, 0.88), (0.88, 1.38)))
    assert 0.5 <= stops[0] <= 0.53
    assert 0.9 <= stops[1] <= 0.93
    assert stops[2] >= 1.4


def test_in_a_pause_it_is_about_the_middle():
    sound = _sound((0.1, 0.4), (0.8, 1.0), (1.1, 1.4))
    assert _stops(sound, _words((0.1, 0.4), (0.8, 1.0), (1.1, 1.4)))[0] == pytest.approx(0.6, abs=0.03)


def test_without_a_silence_it_stays_at_the_boundary():
    stops = _stops(_sound((0.0, 1.5)), _words((0.0, 0.5), (0.5, 1.0), (1.0, 1.5)))
    assert stops[:2] == pytest.approx([0.5, 1.0], abs=0.01)


def test_a_silence_further_on_is_another_words():
    sound = _sound((0.0, 0.62), (0.68, 1.5))  # inside the second word: "a|t"
    assert _stops(sound, _words((0.0, 0.5), (0.5, 1.0), (1.0, 1.5)), "aligned")[0] < 0.55


@pytest.mark.parametrize("source", ["native", "aligned"])
def test_stops_are_in_order_and_inside_the_audio_whatever_the_times(source):
    rng = np.random.default_rng(1)
    sound = rng.normal(0, 0.1, RATE) * (rng.random(RATE) > 0.5)
    for _ in range(50):
        t = np.sort(rng.random(6) * 1.1)
        words = _words((t[0], t[1]), (t[2], t[3]), (t[4], t[5]))
        words[1]["e"] = words[1]["s"]  # a word without any length
        stops = _stops(sound, words, source)
        assert stops == sorted(stops) and stops[0] >= 0 and stops[-1] <= 1.0


def test_a_word_the_reader_has_as_two_is_cut_there():
    word = {"w": "一只鸟", "s": 1.0, "e": 1.6, "char_start": 4, "char_end": 7}
    a, b = word_stops.split_at([word], {4, 5, 7, 9})
    assert (a["w"], a["char_end"], b["w"], b["char_start"]) == ("一", 5, "只鸟", 5)
    assert (a["s"], a["e"], b["s"], b["e"]) == pytest.approx((1.0, 1.2, 1.2, 1.6))
    [same] = word_stops.split_at([word], {7})
    assert same == pytest.approx(word)


# -- the endpoint --------------------------------------------------------------


def _wav_b64(sound: np.ndarray) -> str:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((sound * 32767).astype(np.int16).tobytes())
    return base64.b64encode(out.getvalue()).decode()


SOUND = _sound((0.1, 0.5), (0.55, 0.9), (0.95, 1.4))
GOOD = _words((0.1, 0.52), (0.52, 0.92), (0.92, 1.4))


def _synth(words: list[dict[str, Any]] | None, duration_s: float = 1.5) -> SynthesizeResponse:
    return SynthesizeResponse(
        sample_rate=RATE, duration_s=duration_s, audio_wav_b64=_wav_b64(SOUND), timing_source="native",
        words=None if words is None else [WordTiming(**w) for w in words], meta=SynthesizeMeta(gen_time_s=0.1),
    )


async def _book(client, words: list[dict[str, Any]], source: str, times: int | None) -> None:
    db = client.app.state.db
    await write(
        db, "INSERT INTO documents (id, title, filename, status, created_at) VALUES (?,?,?,?,?)",
        (DOC_ID, "t", "f.epub", "ready", "now"),
    )
    folder = get_docs_dir() / DOC_ID
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "chunks.json").write_text(json.dumps([CHUNK]))
    where = dict(doc_id=DOC_ID, chunk_id=CHUNK["id"], engine_id="kokoro", voice_id="ef_dora", speed=1.0)
    await audio_store.write(**where, synth=_synth(None), words=words, timing_source=source, text_hash="h")
    if times is None:  # as it was written before
        path = audio_store.json_path(DOC_ID, "kokoro", "ef_dora", 1.0, CHUNK["id"])
        old = json.loads(path.read_text())
        del old["times"]
        path.write_text(json.dumps(old))
    await audio_store.set_status(
        db, DOC_ID, CHUNK["id"], "kokoro", "ef_dora", 1.0, "ready", duration_s=1.5, timing_source=source
    )


class _Engine:
    """In the place of `app.state.engines`' calls."""

    def __init__(self, monkeypatch, client, source: str, made: SynthesizeResponse | Exception, align: int = 501):
        self.calls: list[str] = []
        engines = client.app.state.engines

        async def acquire(_engine_id):
            self.calls.append("acquire")

        async def get_status(_engine_id):
            return {"timing_source": source}

        async def synthesize(*_):
            self.calls.append("synthesize")
            if isinstance(made, Exception):
                raise made
            return made

        async def manage_voices(_engine_id, _method, path, body):
            import httpx

            self.calls.append(path)
            assert body["text"] == TEXT and body["language"] == "es" and base64.b64decode(body["audio_wav_b64"])[:4] == b"RIFF"
            return httpx.Response(align, json={"words": GOOD}, request=httpx.Request("POST", "http://e/align"))

        for name, f in (("acquire", acquire), ("get_status", get_status), ("synthesize", synthesize), ("manage_voices", manage_voices)):
            monkeypatch.setattr(engines, name, f)


async def test_stops_only_when_asked_for(client):
    await _book(client, GOOD, "native", 2)
    assert all("stop" not in w for w in (await client.get(URL)).json()["words"])
    words = (await client.get(URL + "&stops=1")).json()["words"]
    assert [w["w"] for w in words] == ["uno", "dos", "tres"]
    assert 0.5 <= words[0]["stop"] <= 0.55 and 0.9 <= words[1]["stop"] <= 0.95
    assert [(w["s"], w["e"]) for w in words] == [(w["s"], w["e"]) for w in GOOD]  # the highlight's


async def test_guessed_times_are_replaced_once_and_the_audio_stays(client, monkeypatch):
    await _book(client, _words((0.0, 0.7), (0.7, 1.0), (1.0, 1.5)), "interpolated", None)
    engine = _Engine(monkeypatch, client, "native", _synth(GOOD))
    opus = audio_store.opus_path(DOC_ID, "kokoro", "ef_dora", 1.0, CHUNK["id"]).read_bytes()
    body = (await client.get(URL + "&stops=1")).json()
    assert body["timing_source"] == "native" and "stop" in body["words"][0]
    assert engine.calls == ["acquire", "synthesize"]
    # Kept: the plain answer has them too, and nobody is asked again.
    assert [w["s"] for w in (await client.get(URL)).json()["words"]] == [w["s"] for w in GOOD]
    await client.get(URL + "&stops=1")
    assert engine.calls == ["acquire", "synthesize"]
    assert audio_store.opus_path(DOC_ID, "kokoro", "ef_dora", 1.0, CHUNK["id"]).read_bytes() == opus
    row = await client.app.state.db.execute("SELECT timing_source FROM chunk_audio WHERE doc_id=?", (DOC_ID,))
    assert (await row.fetchone())["timing_source"] == "native"


async def test_old_kokoro_times_move_a_little_and_need_no_engine(client, monkeypatch):
    await _book(client, _words((0.05, 0.47), (0.47, 0.87), (0.87, 1.48)), "native", None)
    engine = _Engine(monkeypatch, client, "native", _synth(GOOD))
    words = (await client.get(URL + "&stops=1")).json()["words"]
    assert [(w["s"], w["e"]) for w in words] == [(0.1, 0.52), (0.52, 0.92), (0.92, 1.5)]
    assert engine.calls == []


async def test_a_take_of_another_length_is_listened_to_instead(client, monkeypatch):
    await _book(client, _words((0.0, 0.7), (0.7, 1.0), (1.0, 1.5)), "interpolated", None)
    engine = _Engine(monkeypatch, client, "native", _synth(GOOD, duration_s=1.8), align=200)
    body = (await client.get(URL + "&stops=1")).json()
    assert engine.calls == ["acquire", "synthesize", "/align"]
    assert body["timing_source"] == "aligned" and body["words"][0]["e"] == 0.52


async def test_an_engine_that_is_away_leaves_the_guess_and_is_asked_again(client, monkeypatch):
    guess = _words((0.0, 0.7), (0.7, 1.0), (1.0, 1.5))
    await _book(client, guess, "interpolated", None)
    engine = _Engine(monkeypatch, client, "native", RuntimeError("away"))
    for n in (1, 2):
        body = (await client.get(URL + "&stops=1")).json()
        assert body["timing_source"] == "interpolated" and body["words"] == guess
        assert engine.calls == ["acquire", "synthesize"] * n


async def test_audio_made_again_meanwhile_keeps_its_own_times(client):
    await _book(client, GOOD, "native", 2)
    where = (DOC_ID, "kokoro", "ef_dora", 1.0, CHUNK["id"])
    stale = {**audio_store.load_sidecar(audio_store.json_path(*where)), "duration_s": 9.0, "words": []}
    assert word_stops._keep(where, stale) is False
    assert len(audio_store.load_sidecar(audio_store.json_path(*where))["words"]) == 3
