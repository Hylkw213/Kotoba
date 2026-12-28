"""Chaos for the volume levelling and the one-engine rule (#161), with real
Opus audio: every voice hums at its own pitch and volume, every part a little
higher, so each response tells whose audio it is and how loud it must be.
Two books and two engines share the voices, one of them under the same id.

`CHAOS_SEED` picks the first seed, `CHAOS_SEEDS` how many run."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import random
import shutil
import struct
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.config import get_data_dir, get_docs_dir
from app.engine_schemas import SynthesizeResponse
from app.services import audio_store, mixed_voices, ogg_opus, voice_levels, voice_making
from tests.chaos.conftest import wait_until
from tests.test_export import _chunk, _insert_doc

pytestmark = [pytest.mark.chaos, pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")]

BASE = int(os.environ.get("CHAOS_SEED", "1"))
SEEDS = list(range(BASE, BASE + int(os.environ.get("CHAOS_SEEDS", "10"))))
DOCS, N, SECONDS = ("d-one", "d-two"), 12, 2.6
CHUNKS = [_chunk(i, f"ch-{i // 6}", f"b{i}", f"Part number {i} of a humming book") for i in range(N)]
# (engine, voice) -> (pitch, volume)
VOICES = {
    ("kokoro", "quiet"): (400, -9), ("kokoro", "loud"): (600, 9), ("kokoro", "same"): (800, 0),
    ("kokoro", "whisper"): (1000, -26), ("kitten", "same"): (1200, 14), ("kitten", "other"): (1400, -4),
}


@pytest.fixture(scope="module")
def hums():
    """(engine, voice, part) -> the .opus the "engine" makes."""
    def make(key):
        engine, voice, part = key
        pitch, volume = VOICES[engine, voice]
        return key, subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=f={pitch + part * 10}:r=24000:d={SECONDS}",
             "-af", f"volume={volume}dB", "-c:a", "libopus", "-b:a", "24k", "-f", "ogg", "-"],
            check=True, capture_output=True).stdout
    with ThreadPoolExecutor(4) as pool:
        return dict(pool.map(make, [(*v, i) for v in VOICES for i in range(N)]))


@pytest.fixture(scope="module")
def known(hums, tmp_path_factory):
    """Packets -> whose they are; and each voice's right gain."""
    who = {b"".join(ogg_opus._audio_packets(b)[1][5:40]): k for k, b in hums.items()}
    assert len(who) == len(hums)
    path, gains = tmp_path_factory.mktemp("hum") / "x.opus", {}
    for voice in VOICES:
        path.write_bytes(hums[(*voice, 5)])
        lufs, peak = voice_levels.measure(path)
        gains[voice] = min(voice_levels.TARGET_LUFS - lufs, voice_levels.PEAK_DB - peak, voice_levels.MAX_BOOST_DB)
    return who, gains


@pytest.fixture
def live_engine(live_engine, monkeypatch):
    monkeypatch.setenv("KOTOBA_ENGINES", "kokoro,kitten")
    monkeypatch.setenv("ENGINE_URL_KITTEN", os.environ["ENGINE_URL_KOKORO"])
    return live_engine


@pytest.fixture
async def books(chaos_client, monkeypatch, hums, known):
    c = chaos_client
    engines = c.app.state.engines
    c.rng, c.who, c.gains, c.wrong, c.served = random.Random(0), *known, [], 0
    monkeypatch.setattr(voice_making, "TRY_AGAIN_AFTER_S", (0.01, 0.02))
    monkeypatch.setattr(voice_levels, "_levels", {})

    async def synth(engine, text, voice, _speed):
        await asyncio.sleep(c.rng.random() * 0.012)
        engine = engine if isinstance(engine, str) else engine[0]
        return SynthesizeResponse.model_validate({
            "sample_rate": 24000, "duration_s": SECONDS, "audio_wav_b64":
            base64.b64encode(f"{engine}|{voice}|{text.split()[2]}".encode()).decode(),
            "words": None, "timing_source": "none", "meta": {"gen_time_s": 0.01}})

    async def encode(wav):
        engine, voice, part = wav.decode().split("|")
        return hums[engine, voice, int(part)]

    async def none(*_a, **_k):
        return []

    for name, value in {"synthesize": synth, "synthesize_instance": synth, "acquire_instance": none,
                        "acquire": none, "voices": none}.items():
        monkeypatch.setattr(engines, name, value)
    monkeypatch.setattr(audio_store, "encode_wav_to_opus", encode)
    for doc in DOCS:
        d = get_docs_dir() / doc
        d.mkdir(parents=True)
        blocks = [{"id": x["block_id"], "kind": "paragraph", "text": x["text"], "sentences": []} for x in CHUNKS]
        (d / "chunks.json").write_text(json.dumps(CHUNKS))
        (d / "text.json").write_text(json.dumps({"title": "t", "page_count": 1, "chapters": [], "blocks": blocks}))
        await _insert_doc(c.app.state.db, doc)
        async with c.app.state.db.transaction() as tx:
            await tx.execute("UPDATE documents SET engine_id='kokoro', voice_id='quiet' WHERE id=?", (doc,))
    return c


def heard(c, data: bytes, part: int, where: str) -> tuple[str, str] | None:
    """Whose audio an Ogg/Opus response is; it must be that part's, as loud
    as that voice has to be."""
    c.served += 1
    whose = c.who.get(b"".join(ogg_opus._audio_packets(data)[1][5:40]))
    if whose is None or whose[2] != part:
        c.wrong.append(f"{where} part {part}: audio of {whose}")
        return None
    (gain,) = struct.unpack_from("<h", data, data.index(b"OpusHead") + 16)
    if abs(gain / 256 - c.gains[whose[:2]]) > 1.0:
        c.wrong.append(f"{where} part {part} in {whose[:2]}: gain {gain / 256}, should be {c.gains[whose[:2]]:.1f}")
    return whose[:2]


def hum(webm: bytes, path) -> tuple[float, float]:
    """Pitch and loudness of a response to the player."""
    path.write_bytes(webm)
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-t", "2", "-ac", "1", "-ar", "24000",
                          "-f", "s16le", "-"], check=True, capture_output=True).stdout
    x = struct.unpack(f"<{len(raw) // 2}h", raw)[4800:43200]
    crossings = sum((a < 0) != (b < 0) for a, b in zip(x, x[1:]))
    return crossings / 2 / (len(x) / 24000), voice_levels.measure(path)[0]


def frames(body: bytes):
    at = 0
    while at < len(body):
        (n,) = struct.unpack_from(">I", body, at)
        head = json.loads(body[at + 4:at + 4 + n])
        at += 4 + n
        yield head, body[at:at + head["audio"]], body[at + head["audio"]:at + head["audio"] + head["meta"]]
        at += head["audio"] + head["meta"]


async def fetch(c, doc, rng) -> None:
    """What the player and the phone ask, in the voice the book has."""
    row = (await c.get(f"/api/docs/{doc}")).json()
    q = f"?e={row['engine_id']}&v={row['voice_id']}&s=1.0"
    parts, how = rng.sample(range(N), 4), rng.random()
    if how < 0.5:
        r = await c.post(f"/api/docs/{doc}/audio/bundle{q}", json={"chunk_ids": [CHUNKS[i]["id"] for i in parts]})
        assert r.status_code == 200, r.text
        for (head, audio, meta), i in zip(frames(r.content), parts, strict=True):
            if head["status"] == "ready":
                whose, meta = heard(c, audio, i, "bundle"), json.loads(meta)
                if whose and whose != (meta["engine_id"], meta["voice_id"]):
                    c.wrong.append(f"bundle part {i}: audio of {whose}, timings of {meta['voice_id']}")
        return
    ext = "opus" if how < 0.8 else "webm"
    for r, i in zip(await asyncio.gather(*(c.get(f"/api/docs/{doc}/audio/{CHUNKS[i]['id']}.{ext}{q}") for i in parts)), parts):
        assert r.status_code < 500, r.text
        if r.status_code == 200 and ext == "opus":
            heard(c, r.content, i, "opus")
        elif r.status_code == 200:
            await player(c, r.content, i, "webm")


async def player(c, data, part, where) -> tuple[str, str] | None:
    c.served += 1
    path = get_data_dir() / f"hum-{c.served}.webm"
    pitch, loudness = await asyncio.to_thread(hum, data, path)
    path.unlink()
    voice = min(VOICES, key=lambda v: abs(VOICES[v][0] + part * 10 - pitch))
    if abs(VOICES[voice][0] + part * 10 - pitch) > 4:
        c.wrong.append(f"{where} part {part}: pitch {pitch:.0f}")
        return None
    want = voice_levels.TARGET_LUFS if c.gains[voice] < voice_levels.MAX_BOOST_DB else None
    if want is not None and abs(loudness - want) > 1.5:
        c.wrong.append(f"{where} part {part} in {voice}: {loudness} LUFS")
    return voice


async def quiet(c) -> None:
    async def done():
        tasks = getattr(c.app.state, "mixed_voices_tasks", {})
        if tasks or c.app.state.scheduler._job_tasks:
            return False
        await asyncio.sleep(0.02)
        return not tasks and not c.app.state.scheduler._job_tasks
    assert await wait_until(done, 20, 0.01), "never went quiet"


async def settled(c, doc) -> list[str]:
    """What is wrong with a book nothing is happening to."""
    bad: list[str] = []
    row = (await c.get(f"/api/docs/{doc}")).json()
    m = (await c.get(f"/api/docs/{doc}/mixed-voices")).json()
    engine, q = row["engine_id"], f"?e={row['engine_id']}&v={row['voice_id']}&s=1.0"
    says = {i: (s["engine_id"], s["voice_id"]) for s in m["segments"] for i in range(s["first_index"], s["end_index"])}
    state = mixed_voices.load_state(doc)
    if state["pending"]:
        bad.append(f"never made: {state['pending']}")
    if {v[0] for v in says.values()} - {engine} or {v[0] for v in state["parts"].values()} - {engine}:
        bad.append(f"two engines in one book: {says} {state['parts']}")
    for i in range(N):
        url = f"/api/docs/{doc}/audio/{CHUNKS[i]['id']}"
        for ext in ("opus", "webm"):
            r = await c.get(f"{url}.{ext}{q}")
            if r.status_code != 200:
                if says[i] != (engine, row["voice_id"]):
                    bad.append(f"part {i} should be in {says[i]}: {r.status_code}")
                continue
            voice = heard(c, r.content, i, "opus") if ext == "opus" else await player(c, r.content, i, "webm")
            if voice != says[i]:
                bad.append(f"{ext} part {i} is {voice}, timeline says {says[i]}")
    bad += [f"left behind: {p.name}" for p in get_data_dir().rglob("*.tmp")]
    return bad


@pytest.mark.parametrize("seed", SEEDS)
async def test_every_response_is_one_voice_at_its_volume(books, seed):
    c, rng = books, random.Random(seed)
    c.rng = random.Random(seed)

    async def click():
        for _ in range(rng.randint(5, 10)):
            doc, op = rng.choice(DOCS), rng.random()
            url = f"/api/docs/{doc}"
            a, b = sorted((rng.randrange(N), rng.randrange(N)))
            first, last = CHUNKS[a]["id"], CHUNKS[b]["id"]
            engine = (await c.get(url)).json()["engine_id"]
            if op < 0.35:
                if rng.random() < 0.15:  # the whole book to the other engine
                    engine = "kitten" if engine == "kokoro" else "kokoro"
                voice = rng.choice([v for v in VOICES if v[0] == engine])
                r = await c.patch(f"{url}/settings", json={"engine_id": voice[0], "voice_id": voice[1], "from_chunk_id": first})
                assert r.status_code == 200, r.text
            elif op < 0.65:
                voice = rng.choice(list(VOICES))
                r = await c.put(f"{url}/mixed-voices/range", json={
                    "first_chunk_id": first, "last_chunk_id": last, "engine_id": voice[0], "voice_id": voice[1]})
                assert r.status_code in (200, 400), r.text
            elif op < 0.72:
                r = await c.put(f"{url}/mixed-voices/range", json={"first_chunk_id": first, "last_chunk_id": last})
                assert r.status_code == 200, r.text
            elif op < 0.78:
                r = await c.put("/api/settings", json={"keep_earlier_voices": rng.random() < 0.7})
                assert r.status_code == 200, r.text
                r = await rng.choice([lambda: c.delete(f"{url}/mixed-voices"), lambda: c.delete(f"{url}/audio/unused")])()
                assert r.status_code < 500, r.text
            else:
                await c.post(f"{url}/synthesis/priority", json={"chunk_ids": [x["id"] for x in CHUNKS[a:a + 6]]})
            await asyncio.sleep(rng.random() * 0.02)

    async def listener():
        while c.clicking:
            await fetch(c, rng.choice(DOCS), rng)
            await asyncio.sleep(0)

    for doc in DOCS:
        await c.post(f"/api/docs/{doc}/synthesis/priority", json={"chunk_ids": [x["id"] for x in CHUNKS]})
    for round_ in range(3):
        c.clicking = True
        listeners = [asyncio.create_task(listener()) for _ in range(4)]
        try:
            await asyncio.gather(*(click() for _ in range(4)))
        finally:
            c.clicking = False
            await asyncio.gather(*listeners)
        await quiet(c)
        bad = [f"{doc}: {x}" for doc in DOCS for x in await settled(c, doc)]
        assert not (bad or c.wrong), f"seed {seed} round {round_}, {c.served} responses\n" + "\n".join(
            [*bad[:8], "while clicking:", *c.wrong[:8]])
        if rng.random() < 0.4:  # started again, the levels lost or damaged
            voice_levels._levels.clear()
            (get_data_dir() / "voice-levels.json").write_text(rng.choice(["", "[]", '{"kokoro|quiet": null}', "{}"]))
