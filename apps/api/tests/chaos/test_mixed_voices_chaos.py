"""Chaos for the voice timeline (#161): random voice changes, stretches given
another voice, removals, flips of the switch, listening and queueing, on the
real app and scheduler with an engine that is a stub. A part's "audio" says
which voice read which text, so the wrong voice, the wrong text and a mix-up
between a file and its sidecar all show.

`CHAOS_SEED` picks the first seed, `CHAOS_SEEDS` how many run."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import random

import pytest

from app.config import get_docs_dir
from app.services import audio_rematch, audio_retention, audio_store, chunk_store, export, mixed_voices, voice_making
from app.services.engines import EngineUnreachableError
from app.engine_schemas import SynthesizeResponse
from tests.chaos.conftest import wait_until
from tests.test_export import _chunk, _insert_doc

pytestmark = pytest.mark.chaos

BASE = int(os.environ.get("CHAOS_SEED", "1"))
SEEDS = list(range(BASE, BASE + int(os.environ.get("CHAOS_SEEDS", "20"))))
DOC, N = "d-chaos", 30
TEXTS = [f"This is part number {i} of a book that is used for chaos" for i in range(N)]
CHUNKS = [_chunk(i, f"ch-{i // 10}", "fn1" if i % 7 == 3 else f"b{i}", t) for i, t in enumerate(TEXTS)]
VOICES = [f"v{i}" for i in range(6)]


@pytest.fixture
async def app_with_book(chaos_client, monkeypatch):
    client = chaos_client
    engines, sched = client.app.state.engines, client.app.state.scheduler
    client.fail = 0.0
    monkeypatch.setattr(voice_making, "TRY_AGAIN_AFTER_S", (0.01, 0.02))
    client.rng = random.Random(0)
    client.stale_ok = False  # a row can outlive audio of old text until somebody asks for it

    async def synth(_engine, text, voice, _speed):
        await asyncio.sleep(client.rng.random() * 0.012)
        if client.rng.random() < client.fail:
            raise EngineUnreachableError("chaos: engine gone")
        return SynthesizeResponse.model_validate({
            "sample_rate": 24000, "duration_s": 3.0 + VOICES.index(voice) / 10,
            "audio_wav_b64": base64.b64encode(f"{voice}|{text}".encode()).decode(),
            "words": None, "timing_source": "none", "meta": {"gen_time_s": 0.01},
        })

    async def as_is(wav):
        await asyncio.sleep(0)
        return wav

    async def none(*_a, **_k):
        return []

    monkeypatch.setattr(engines, "synthesize", synth)
    monkeypatch.setattr(engines, "synthesize_instance", synth)
    monkeypatch.setattr(engines, "acquire_instance", none)
    monkeypatch.setattr(engines, "acquire", none)
    monkeypatch.setattr(engines, "voices", none)
    monkeypatch.setattr(audio_store, "encode_wav_to_opus", as_is)
    d = get_docs_dir() / DOC
    d.mkdir(parents=True)
    blocks = [{"id": c["block_id"], "kind": "footnote" if c["block_id"] == "fn1" else "paragraph",
               "skippable": c["block_id"] == "fn1", "text": c["text"], "sentences": []} for c in CHUNKS]
    (d / "chunks.json").write_text(json.dumps(CHUNKS))
    (d / "text.json").write_text(json.dumps({"title": "t", "page_count": 1, "chapters": [], "blocks": blocks}))
    await _insert_doc(client.app.state.db, DOC)
    async with client.app.state.db.transaction() as tx:
        await tx.execute(
            "UPDATE documents SET engine_id='kokoro', voice_id='v0', skip_footnotes=1 WHERE id=?", (DOC,))
    client.sched = sched
    return client


async def ok(coro):
    r = await coro
    assert r.status_code < 300, (r.status_code, r.text)
    return r.json() if r.content else None


def switch(c, voice, at):
    return ok(c.patch(f"/api/docs/{DOC}/settings", json={"voice_id": voice, "from_chunk_id": CHUNKS[at]["id"]}))


async def stretch(c, a, b, voice):
    body = {"first_chunk_id": CHUNKS[a]["id"], "last_chunk_id": CHUNKS[b]["id"]}
    return await ok(c.put(f"/api/docs/{DOC}/mixed-voices/range",
                          json=body | ({"engine_id": "kokoro", "voice_id": voice} if voice else {})))


def flip(c, on):
    return ok(c.put("/api/settings", json={"keep_earlier_voices": on}))


def one_voice(c):
    return ok(c.delete(f"/api/docs/{DOC}/mixed-voices"))


async def tidy_up(c):
    r = await c.delete(f"/api/docs/{DOC}/audio/unused")
    assert r.status_code in (204, 409), r.text  # 409: parts are being made


def listen(c, ids):
    return ok(c.post(f"/api/docs/{DOC}/synthesis/priority", json={"chunk_ids": [CHUNKS[i]["id"] for i in ids]}))


def timeline(c):
    return ok(c.get(f"/api/docs/{DOC}/mixed-voices"))


async def quiet(c):
    async def done():
        tasks = getattr(c.app.state, "mixed_voices_tasks", {})
        if tasks or c.sched._job_tasks:
            return False
        await asyncio.sleep(0.02)
        return not c.sched._job_tasks and not tasks
    assert await wait_until(done, 20, 0.01), "never went quiet"


def now() -> list[dict]:
    """The book's parts as they are now (it can have been read again)."""
    return chunk_store.load_chunks_sync(DOC)


def read(voice, speed=1.0) -> tuple[dict[int, str], list[str]]:
    """Part -> the voice its audio really is in, and what is wrong. Audio of
    older text is not served, and left out."""
    out, bad = {}, []
    for i, chunk in enumerate(now()):
        o = audio_store.opus_path(DOC, "kokoro", voice, speed, chunk["id"])
        j = audio_store.json_path(DOC, "kokoro", voice, speed, chunk["id"])
        if not o.exists() and not j.exists():
            continue
        if not (o.exists() and j.exists()):
            bad.append(f"{voice}@{speed} part {i}: half a pair")
            continue
        made_by, text = o.read_text().split("|", 1)
        side = json.loads(j.read_text())
        if side["text_hash"] != chunk["text_hash"]:
            continue
        if text != chunk["normalized_text"]:
            bad.append(f"{voice}@{speed} part {i}: other text")
        if side["voice_id"] != made_by:
            bad.append(f"{voice}@{speed} part {i}: sidecar {side['voice_id']}, audio {made_by}")
        out[i] = made_by
    return out, bad


async def check(c) -> tuple[list[str], dict[int, str], dict[int, str]]:
    found = await check_now(c)
    if found[0]:  # a cancelled job's last database write may still be on its way
        await asyncio.sleep(0.5)
        await quiet(c)
        found = await check_now(c)
    return found


async def check_now(c) -> tuple[list[str], dict[int, str], dict[int, str]]:
    voice = (await ok(c.get(f"/api/docs/{DOC}")))["voice_id"]
    m = await timeline(c)
    plays, bad = read(voice)
    says = {i: s["voice_id"] for s in m["segments"] for i in range(s["first_index"], s["end_index"])}
    skipped = {i for i, x in enumerate(now()) if x["block_id"] == "fn1"}
    if any(s["to_make"] for s in m["segments"]):
        bad.append("parts still to make although nothing is running")
    ends = [(s["first_index"], s["end_index"]) for s in m["segments"]]
    if any(a[1] > b[0] for a, b in zip(ends, ends[1:])):
        bad.append(f"stretches overlap {ends}")
    for i in set(range(len(now()))) - skipped:
        if i in plays and plays[i] != says.get(i):
            bad.append(f"part {i} plays {plays[i]}, timeline says {says.get(i)}")
        if i not in plays and says.get(i) != voice:
            bad.append(f"part {i} has no audio, timeline says {says.get(i)}")
    for v in VOICES:
        if v != voice:
            own, wrong = read(v)
            bad += wrong + [f"{v} holds {x} at {i}" for i, x in own.items() if x != v]
        aside, wrong = read(v, mixed_voices.OWN_SPEED)
        bad += wrong + [f"{v} set aside {x} at {i}" for i, x in aside.items() if x != v]
        rows = await c.app.state.db.execute_fetchall(
            "SELECT chunk_id, status FROM chunk_audio WHERE doc_id=? AND voice_id=? AND speed=1.0", (DOC, v))
        ready = {r["chunk_id"] for r in rows if r["status"] in ("ready", "degraded")}
        ids = [x["id"] for x in now()]
        files = {ids[i] for i in read(v)[0]}
        if files - ready or (not c.stale_ok and ready - files):
            bad.append(f"{v} (book in {voice}): rows without files {sorted(ready - files)}, files without rows "
                       f"{[(f, [r['status'] for r in rows if r['chunk_id'] == f]) for f in sorted(files - ready)]}")
        bad += [f"{v} {r['chunk_id']}: stuck synthesizing" for r in rows if r["status"] == "synthesizing"]
    bad += [f"left behind: {p.name}" for p in (get_docs_dir() / DOC).rglob("*.tmp")]
    return bad, plays, says


@pytest.mark.parametrize("seed", SEEDS)
async def test_one_at_a_time_matches_the_rules(app_with_book, seed):
    """Against a model of the rules, part by part."""
    c, rng = app_with_book, random.Random(seed)
    c.rng = random.Random(seed)
    voice, on = "v0", True
    given: dict[int, str] = {}  # part -> the voice it keeps
    made = {v: set() for v in VOICES}
    log = []
    for _ in range(40):
        op = rng.choice(["switch", "switch", "range", "range", "range", "remove", "flip", "one voice", "tidy", "listen", "listen", "listen"])
        a, b = sorted((rng.randrange(N), rng.randrange(N)))
        v = rng.choice(VOICES)
        log.append((op, a, b, v))
        if op == "listen":
            await listen(c, range(a, min(b, a + 8) + 1))
            made[voice] |= {i for i in range(a, min(b, a + 8) + 1) if i not in given}
        elif op == "switch" and v != voice:
            await switch(c, v, a)
            now = {i: given.get(i, voice) for i in range(a) if on and (i in given or i in made[voice])}
            given, voice = {i: x for i, x in now.items() if x != v}, v
        elif op == "range":
            await stretch(c, a, b, v)
            for i in range(a, b + 1):
                if v == voice:
                    given.pop(i, None)
                elif i % 7 != 3:
                    given[i] = v
                    made[v].add(i)
        elif op == "one voice":
            await one_voice(c)
            given = {}
        elif op == "tidy":
            await tidy_up(c)
            # Only what the book plays is left.
            made = {x: {i for i in made[x] if x == voice and i not in given} for x in VOICES}
            state = await ok(c.get("/api/storage/audio"))
            assert all(d["unused_bytes"] == 0 for d in state["docs"]), state
        elif op == "remove":
            await stretch(c, a, b, None)
            for i in range(a, b + 1):
                given.pop(i, None)
        elif op == "flip":
            on = not on
            await flip(c, on)
        await quiet(c)
        # The queue reads ahead while listening: only the book's own voice.
        _, plays, _ = await check(c)
        made[voice] |= {i for i, x in plays.items() if x == voice}
        want = {i: given.get(i, voice) for i in range(N)}
        wrong = {i: (x, want[i]) for i, x in plays.items() if x != want[i]}
        missing = [i for i in range(N) if i not in plays and (i in made[voice] or i in given)]
        bad = (await check(c))[0]
        assert not (bad or wrong or missing), (
            f"seed {seed} after {log[-6:]}\n{bad[:8]}\nplays/should {wrong}\nmissing {missing}")


@pytest.mark.parametrize("fail", [0.0, 0.1])
@pytest.mark.parametrize("seed", SEEDS)
async def test_all_at_once(app_with_book, seed, fail):
    """Several people clicking at the same time, with and without an engine
    that keeps failing; checked each time it goes quiet."""
    c, rng = app_with_book, random.Random(seed)
    c.rng, c.fail = random.Random(seed), fail

    async def click():
        for _ in range(rng.randint(3, 8)):
            a, b = sorted((rng.randrange(N), rng.randrange(N)))
            op = rng.random()
            if op < 0.25:
                await switch(c, rng.choice(VOICES), a)
            elif op < 0.6:
                await stretch(c, a, b, rng.choice(VOICES))
            elif op < 0.7:
                await stretch(c, a, b, None)
            elif op < 0.74:
                await flip(c, rng.random() < 0.6)
            elif op < 0.76:
                await one_voice(c)
            elif op < 0.79:
                await tidy_up(c)
            elif op < 0.95:
                await listen(c, range(a, min(b, a + 8) + 1))
            else:
                await timeline(c)
            await asyncio.sleep(rng.random() * 0.03)

    for round_ in range(6):
        await asyncio.gather(*(click() for _ in range(4)))
        await quiet(c)
        bad, _, _ = await check(c)
        assert not bad, f"seed {seed} fail {fail} round {round_}: {bad[:10]}"
    # And the book still completes, each part in the voice it should have.
    c.fail = 0.0
    await listen(c, range(N))

    async def whole():
        await quiet(c)
        return len(read((await ok(c.get(f'/api/docs/{DOC}')))["voice_id"])[0]) == N
    assert await wait_until(whole, 20), "the book never completes"
    bad, _, _ = await check(c)
    assert not bad, f"seed {seed} fail {fail} at the end: {bad[:10]}"


def reread(c, rng) -> None:
    """The book is read again: parts gone, added and moved."""
    parts = [dict(x) for x in now()]
    for _ in range(rng.randint(1, 4)):
        if len(parts) > 12:
            del parts[rng.randrange(len(parts))]
    for _ in range(rng.randint(1, 4)):
        c.texts += 1
        at = rng.randrange(len(parts))
        parts.insert(at, {**_chunk(0, "ch-0", "b0", f"New text number {c.texts} that was not there before"),
                          "text_hash": f"new-{c.texts}"})
        if rng.random() < 0.3:  # the same sentence twice in one book
            parts.insert(rng.randrange(len(parts)), dict(parts[at]))
    parts = [{**x, "id": f"chunk-{i:05d}", "index": i} for i, x in enumerate(parts)]
    d = get_docs_dir() / DOC
    (d / "chunks.json.tmp").write_text(json.dumps(parts))


async def world_op(c, rng, op) -> None:
    db, app = c.app.state.db, c.app
    if op == "reread":
        async with c.reading:
            if rng.random() < 0.4:  # the first chapters come first
                reread(c, rng)
                d = get_docs_dir() / DOC
                all_parts = json.loads((d / "chunks.json.tmp").read_text())
                (d / "chunks.json.early").write_text(json.dumps(all_parts[:10]))
                done = await asyncio.to_thread(
                    audio_rematch.install, d, audio_rematch.EARLY_SUFFIX)
                async with db.transaction() as tx:
                    await audio_rematch.sync_rows(tx, DOC, done)
                await mixed_voices.settle_doc(db, DOC)
                c.sched.invalidate_doc(DOC)
                await asyncio.sleep(rng.random() * 0.05)
            else:
                reread(c, rng)
            done = await asyncio.to_thread(audio_rematch.install, get_docs_dir() / DOC)
            async with db.transaction() as tx:
                await audio_rematch.sync_rows(tx, DOC, done)
            await mixed_voices.settle_doc(db, DOC)
            c.sched.invalidate_doc(DOC)
    elif op == "language":
        async with c.reading:
            parts, changed = [dict(x) for x in now()], []
            for x in rng.sample(parts, 6):
                c.texts += 1
                x["normalized_text"] = f"{x['text']} said differently {c.texts}"
                x["text_hash"] = f"lang-{c.texts}"
                changed.append((DOC, x["id"]))
            d = get_docs_dir() / DOC
            (d / "chunks.json.lang-tmp").write_text(json.dumps(parts))
            with audio_store.AUDIO_DELETE_LOCK:
                os.replace(d / "chunks.json.lang-tmp", d / "chunks.json")
                chunk_store.invalidate_dir(d)
            async with db.transaction() as tx:
                await tx.executemany("DELETE FROM chunk_audio WHERE doc_id=? AND chunk_id=?", changed)
            await mixed_voices.settle_doc(db, DOC)
            c.sched.retarget(DOC)
    elif op == "trash":
        await c.delete(f"/api/docs/{DOC}")
        await asyncio.sleep(rng.random() * 0.05)
        await c.post(f"/api/docs/{DOC}/restore")
    elif op == "forget audio":
        await audio_retention.delete_doc_audio(app, DOC)
    elif op == "prune":
        async with db.transaction() as tx:
            await tx.execute("UPDATE documents SET audio_mode='full' WHERE id=?", (DOC,))
        await audio_retention.prune_other_voices(app, DOC)
        async with db.transaction() as tx:
            await tx.execute("UPDATE documents SET audio_mode='save' WHERE id=?", (DOC,))
    elif op == "restart":  # the background work is cut off anywhere
        for entry in list(getattr(app.state, "mixed_voices_tasks", {}).values()):
            entry[0].cancel()
            await asyncio.wait([entry[0]])
        await voice_making.resume(app)


WORLD = ["reread", "reread", "language", "trash", "forget audio", "prune", "restart", "restart"]


@pytest.mark.parametrize("seed", SEEDS)
async def test_with_the_rest_of_kotoba(app_with_book, seed):
    """The same clicking while the book is read again, changes language, goes
    to the trash and back, loses its audio, is cleaned up, and the app stops."""
    c, rng = app_with_book, random.Random(seed)
    c.rng, c.fail, c.texts, c.stale_ok = random.Random(seed), rng.choice([0.0, 0.05]), 0, True
    c.reading = asyncio.Lock()  # one extraction at a time, as in the app

    async def click():
        for _ in range(rng.randint(3, 8)):
            parts = now()
            a, b = sorted((rng.randrange(len(parts)), rng.randrange(len(parts))))
            first, last, op = parts[a]["id"], parts[b]["id"], rng.random()
            url = f"/api/docs/{DOC}"
            if op < 0.25:
                r = await c.patch(f"{url}/settings", json={"voice_id": rng.choice(VOICES), "from_chunk_id": first})
            elif op < 0.65:
                voice = {} if op > 0.58 else {"engine_id": "kokoro", "voice_id": rng.choice(VOICES)}
                r = await c.put(f"{url}/mixed-voices/range", json={"first_chunk_id": first, "last_chunk_id": last, **voice})
            elif op < 0.72:
                r = await rng.choice([
                    lambda: c.put("/api/settings", json={"keep_earlier_voices": rng.random() < 0.7}),
                    lambda: c.delete(f"{url}/mixed-voices"), lambda: c.delete(f"{url}/audio/unused")])()
            else:
                r = await c.post(f"{url}/synthesis/priority", json={"chunk_ids": [x["id"] for x in parts[a:a + 8]]})
            assert r.status_code < 500, r.text
            await asyncio.sleep(rng.random() * 0.03)

    async def world():
        for _ in range(3):
            op = rng.choice(WORLD)
            c.done.append(op)
            await world_op(c, rng, op)
            await asyncio.sleep(rng.random() * 0.05)

    c.done = []
    for round_ in range(5):
        c.done.append("|")
        await asyncio.gather(click(), click(), click(), world())
        await quiet(c)
        bad, _, _ = await check(c)
        assert not bad, f"seed {seed} round {round_}: {bad[:8]} {c.done}"
        left = mixed_voices.load_state(DOC)["pending"]
        assert not left, f"seed {seed} round {round_}: never made {left} {c.done}"


@pytest.mark.parametrize("one", [False, True])
@pytest.mark.parametrize("seed", SEEDS)
async def test_an_export_survives_it(app_with_book, seed, one, monkeypatch, tmp_path):
    """An export in the voice the book had (or in one voice) keeps going
    while the voice is changed again and again."""
    c, rng = app_with_book, random.Random(seed)
    c.rng = random.Random(seed)
    missing, voices = [], []
    taken = asyncio.Event()

    async def began():
        return taken.is_set()

    def take(*args):
        out = real_take(*args)
        c.loop.call_soon_threadsafe(taken.set)
        return out

    c.loop, real_take = asyncio.get_running_loop(), export._take_parts
    monkeypatch.setattr(export, "_take_parts", take)

    async def assemble(*, chunks, parts_dir, **_):
        for x in chunks:
            await asyncio.sleep(0.01)
            p = parts_dir / f"{x['id']}.opus"
            if p.exists():
                voices.append(p.read_text().split("|")[0])
            else:
                missing.append(x["index"])
        out = tmp_path / "out.mp3"
        out.write_bytes(b"x")
        return out, 1000

    monkeypatch.setattr(export, "_assemble", assemble)
    skip = {i for i, x in enumerate(CHUNKS) if x["block_id"] == "fn1"}
    heard = {i: "v0" if i < 12 else "v2" if 14 <= i <= 18 else "v1" for i in range(N) if i not in skip}

    async def plays(voice, want):  # `quiet` alone can be between two parts
        await listen(c, range(N))

        async def all_made():
            have = read(voice)[0]
            return all(have.get(i) == v for i, v in want.items())
        assert await wait_until(all_made, 10, 0.01), f"seed {seed}: {read(voice)[0]} isn't {want}"
        await quiet(c)

    await plays("v0", dict.fromkeys(heard, "v0"))
    await switch(c, "v1", 12)
    await stretch(c, 14, 18, "v2")
    await plays("v1", heard)
    r = await c.post(f"/api/docs/{DOC}/exports", json={"format": "mp3", "engine_id": "kokoro", "voice_id": "v1", "one_voice": one})
    assert r.status_code < 300, r.text
    assert await wait_until(began, 10, 0.001)
    for _ in range(12):
        a, b = sorted((rng.randrange(N), rng.randrange(N)))
        op = rng.random()
        if op < 0.5:
            await switch(c, rng.choice(["v3", "v4", "v1"]), a)
        elif op < 0.8:
            await stretch(c, a, b, rng.choice([None, "v4", "v5"]))
        else:
            await rng.choice([one_voice, tidy_up])(c)
        await asyncio.sleep(rng.random() * 0.04)

    async def done():
        rows = await c.app.state.db.execute_fetchall("SELECT status, message FROM jobs WHERE doc_id=?", (DOC,))
        return [tuple(x) for x in rows] if all(x["status"] in ("done", "error", "failed", "cancelled") for x in rows) else None
    jobs = await wait_until(done, 20, 0.05)
    assert jobs and jobs[0][0] == "done" and not missing, f"seed {seed}: {jobs} missing {missing}"
    want = ["v1" if one else v for v in heard.values()]
    assert voices == want, f"seed {seed}: the export isn't what the book was when it began: {voices}"

    async def tidy():  # just after the export is marked done
        return not list((get_docs_dir() / DOC / "exports").glob(".parts-*"))
    assert await wait_until(tidy, 5, 0.01), "the export's own copies are left behind"
    await quiet(c)
    bad, _, _ = await check(c)
    assert not bad, f"seed {seed}: {bad[:8]}"
