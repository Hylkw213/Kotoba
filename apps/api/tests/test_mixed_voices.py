"""Earlier parts keep their voice when a book's
voice changes (services/mixed_voices.py). Audio is written as plain files:
nothing is synthesized."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app.config import get_docs_dir
from app.services import audio_rematch, audio_retention, audio_store, mixed_voices, part_synthesis, voice_making
from app.services.engines import EngineUnreachableError
from tests.test_export import CHUNKS, _insert_doc, _write_doc_files

DOC = "d-mix"
HEART, ALLOY, NOVA = "af_heart", "af_alloy", "af_nova"


async def _audio(client, voice: str, ids: range, duration: float) -> None:
    folder = audio_store.chunk_audio_dir(DOC, "kokoro", voice, 1.0)
    folder.mkdir(parents=True, exist_ok=True)
    for i in ids:
        c = CHUNKS[i]
        (folder / f"{c['id']}.opus").write_bytes(f"{voice}-{i}".encode())
        (folder / f"{c['id']}.json").write_text(audio_store.pack_sidecar({
            "chunk_id": c["id"], "engine_id": "kokoro", "voice_id": voice, "duration_s": duration,
            "timing_source": "native", "text_hash": c["text_hash"], "words": [], "degraded": False,
        }))
        await audio_store.set_status(
            client.app.state.db, DOC, c["id"], "kokoro", voice, 1.0, "ready", duration_s=duration
        )


@pytest.fixture
async def book(client, monkeypatch):
    _write_doc_files(DOC)
    db = client.app.state.db
    await _insert_doc(db, DOC)
    async with db.transaction() as tx:
        await tx.execute("UPDATE documents SET engine_id='kokoro', voice_id=? WHERE id=?", (HEART, DOC))

    async def voices(_engine_id):
        return []  # nothing to validate against

    monkeypatch.setattr(client.app.state.engines, "voices", voices)
    # Nothing may be synthesized or loaded behind the test's back.
    monkeypatch.setattr("app.routers.documents.track_acquire", lambda *a: None)
    monkeypatch.setattr(client.app.state.scheduler, "retarget", lambda _d: None)
    return client


async def _switch(client, voice: str, at: int | None) -> None:
    body = {"voice_id": voice}
    if at is not None:
        body["from_chunk_id"] = CHUNKS[at]["id"]
    assert (await client.patch(f"/api/docs/{DOC}/settings", json=body)).status_code == 200


def _heard(voice: str) -> list[str | None]:
    """What each part plays as, for a book in `voice`: the file's content."""
    folder = audio_store.chunk_audio_dir(DOC, "kokoro", voice, 1.0)
    out = []
    for c in CHUNKS:
        ready = audio_store.status(c, DOC, "kokoro", voice, 1.0) == "ready"
        out.append((folder / f"{c['id']}.opus").read_text() if ready else None)
    return out


async def _three_voices(client) -> None:
    await _audio(client, HEART, range(0, 3), 10.0)
    await _switch(client, ALLOY, 2)
    await _audio(client, ALLOY, range(2, 5), 20.0)
    await _switch(client, NOVA, 4)
    await _audio(client, NOVA, range(4, 6), 30.0)


async def test_three_voices_play_through_without_making_anything_again(book):
    await _three_voices(book)
    assert _heard(NOVA) == ["af_heart-0", "af_heart-1", "af_alloy-2", "af_alloy-3", "af_nova-4", "af_nova-5"]
    r = (await book.get(f"/api/docs/{DOC}/audio/durations", params={"e": "kokoro", "v": NOVA})).json()
    assert [int(d // 10) for d in r["durations"]] == [1, 1, 2, 2, 3, 3]
    s = (await book.get(f"/api/docs/{DOC}/synthesis")).json()
    assert (s["ready"], s["pending"]) == (6, 0)
    m = (await book.get(f"/api/docs/{DOC}/mixed-voices")).json()
    assert m["total_parts"] == 6 and m["mix_id"]
    assert {(k["voice_id"], k["parts"]) for k in m["kept"]} == {(HEART, 2), (ALLOY, 2)}
    # The voices the book left hold only their own audio again.
    assert _heard(ALLOY) == [None, None, "af_alloy-2", "af_alloy-3", "af_alloy-4", None]
    assert _heard(HEART)[:3] == ["af_heart-0", "af_heart-1", "af_heart-2"]


async def test_from_the_position_on_the_new_voice_even_if_the_old_has_audio(book):
    await _audio(book, HEART, range(6), 1.0)
    await _switch(book, ALLOY, 3)
    assert _heard(ALLOY) == ["af_heart-0", "af_heart-1", "af_heart-2", None, None, None]


async def test_without_a_part_the_saved_position_is_used(book):
    await _audio(book, HEART, range(6), 1.0)
    db = book.app.state.db
    async with db.transaction() as tx:
        await tx.execute("UPDATE documents SET position_sentence_id=? WHERE id=?", (CHUNKS[2]["sentence_ids"][0], DOC))
    start = mixed_voices.index_of(CHUNKS, None, CHUNKS[2]["sentence_ids"][0])
    await _switch(book, ALLOY, None)
    assert _heard(ALLOY) == [f"af_heart-{i}" if i < start else None for i in range(6)]


async def test_the_new_voices_own_audio_is_set_aside_not_lost(book):
    await _audio(book, HEART, range(6), 1.0)
    await _audio(book, ALLOY, range(6), 2.0)
    await _switch(book, ALLOY, 2)
    mixed = ["af_heart-0", "af_heart-1", "af_alloy-2", "af_alloy-3", "af_alloy-4", "af_alloy-5"]
    assert _heard(ALLOY) == mixed
    m = (await book.get(f"/api/docs/{DOC}/mixed-voices")).json()
    assert (m["remake_parts"], m["remake_seconds"]) == (0, 0)
    m = (await book.delete(f"/api/docs/{DOC}/mixed-voices")).json()
    assert m["mix_id"] is None and len(m["segments"]) == 1
    assert _heard(ALLOY) == [f"af_alloy-{i}" for i in range(6)]


async def test_one_voice_for_the_whole_book_says_what_has_to_be_made(book):
    await _three_voices(book)
    m = (await book.get(f"/api/docs/{DOC}/mixed-voices")).json()
    assert (m["remake_parts"], m["remake_seconds"]) == (4, 60.0)
    await book.delete(f"/api/docs/{DOC}/mixed-voices")
    assert _heard(NOVA) == [None] * 4 + ["af_nova-4", "af_nova-5"]


async def test_off_means_one_voice_from_the_next_change_on(book):
    await _three_voices(book)
    before = _heard(NOVA)
    r = await book.put("/api/settings", json={"keep_earlier_voices": False})
    assert r.json()["keep_earlier_voices"] is False
    assert _heard(NOVA) == before
    await _switch(book, "af_sky", 5)
    assert _heard("af_sky") == [None] * 6
    assert (await book.get(f"/api/docs/{DOC}/mixed-voices")).json()["mix_id"] is None


async def test_storage_counts_a_kept_part_once_and_deletes_only_what_is_not_heard(book):
    await _three_voices(book)
    heard = _heard(NOVA)
    audio = get_docs_dir() / DOC / "audio"

    def on_disk() -> int:
        return sum({(p.stat().st_ino): p.stat().st_size for p in audio.glob("*/*/*/*")}.values())

    async def stored() -> dict:
        return (await book.get("/api/storage/audio")).json()["docs"][0]

    d = await stored()
    assert d["audio_bytes"] == on_disk() and d["unused_bytes"] > 0
    assert {(p["voice_id"], p["parts"]) for p in d["plays"]} == {(HEART, 2), (ALLOY, 2), (NOVA, 2)}
    assert (await book.delete(f"/api/docs/{DOC}/audio/unused")).status_code == 204
    assert _heard(NOVA) == heard
    assert _heard(HEART) == _heard(ALLOY) == [None] * 6
    after = await stored()
    assert after["unused_bytes"] == 0
    assert after["audio_bytes"] == on_disk() == d["audio_bytes"] - d["unused_bytes"]
    s = (await book.get(f"/api/docs/{DOC}/synthesis")).json()
    assert (s["ready"], s["pending"]) == (6, 0)


async def test_unused_audio_stays_while_parts_are_being_made(book):
    await _three_voices(book)
    state = mixed_voices.load_state(DOC)
    mixed_voices._save_state(DOC, {**state, "pending": {CHUNKS[5]["id"]: ["kokoro", HEART]}})
    assert (await book.delete(f"/api/docs/{DOC}/audio/unused")).status_code == 409
    assert _heard(HEART)[0]


async def test_quick_changes_back_and_forth(book):
    await _audio(book, HEART, range(4), 1.0)
    for voice in (ALLOY, NOVA, ALLOY, HEART):
        await _switch(book, voice, 3)
    assert _heard(HEART) == ["af_heart-0", "af_heart-1", "af_heart-2", "af_heart-3", None, None]
    assert _heard(ALLOY) == _heard(NOVA) == [None] * 6


async def test_pruning_a_prepared_book_leaves_the_voices_still_heard(book):
    await _three_voices(book)
    db = book.app.state.db
    async with db.transaction() as tx:
        await tx.execute("UPDATE documents SET audio_mode='full' WHERE id=?", (DOC,))
    before = _heard(NOVA)
    assert set(await audio_retention.prune_other_voices(book.app, DOC)) == {("kokoro", HEART), ("kokoro", ALLOY)}
    assert _heard(NOVA) == before
    # And the next voice change still finds them.
    await _switch(book, HEART, 5)
    assert _heard(HEART)[:5] == before[:5]


async def test_reextracted_text_never_plays_the_wrong_audio(book):
    await _three_voices(book)
    # A new part up front: every part moves one place, the first text is gone.
    ids = [c["id"] for c in CHUNKS]
    new = [{**c, "id": ids[i], "text_hash": h} for i, (c, h) in enumerate(
        zip(CHUNKS, ["new-text"] + [c["text_hash"] for c in CHUNKS[1:4]] + ["other", CHUNKS[4]["text_hash"]])
    )]
    doc_dir = get_docs_dir() / DOC
    (doc_dir / f"chunks.json{audio_rematch.NEW_SUFFIX}").write_text(json.dumps(new))
    done = audio_rematch.install(doc_dir)
    db = book.app.state.db
    async with db.transaction() as tx:
        await audio_rematch.sync_rows(tx, DOC, done)

    def heard():
        folder = audio_store.chunk_audio_dir(DOC, "kokoro", NOVA, 1.0)
        return [
            (folder / f"{c['id']}.opus").read_text() if audio_store.status(c, DOC, "kokoro", NOVA, 1.0) == "ready" else None
            for c in new
        ]

    assert heard() == [None, "af_heart-1", "af_alloy-2", "af_alloy-3", None, "af_nova-4"]
    # Also with one voice again: a part may then need making again, but never
    # gets another part's audio.
    await book.delete(f"/api/docs/{DOC}/mixed-voices")
    by_text = {c["text_hash"]: i for i, c in enumerate(CHUNKS)}
    for c, h in zip(new, heard()):
        assert h is None or int(h[-1]) == by_text[c["text_hash"]]


def _timeline(m: dict) -> list[tuple]:
    return [(s["voice_id"], s["first_index"], s["end_index"], s["to_make"]) for s in m["segments"]]


async def _range(client, first: int, last: int, voice: str | None) -> dict:
    body = {"first_chunk_id": CHUNKS[first]["id"], "last_chunk_id": CHUNKS[last]["id"]}
    if voice:
        body |= {"engine_id": "kokoro", "voice_id": voice}
    r = await client.put(f"/api/docs/{DOC}/mixed-voices/range", json=body)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def made(book, monkeypatch):
    """A part made in the background is a plain file too."""
    made: list[tuple[str, str]] = []

    async def synth(*, chunk, voice_id, **_):
        if audio_store.status(chunk, DOC, "kokoro", voice_id, 1.0) != "ready":
            made.append((voice_id, chunk["id"]))
            await _audio(book, voice_id, range(chunk["index"], chunk["index"] + 1), 5.0)

    async def acquire(_engine_id):
        pass

    monkeypatch.setattr("app.services.part_synthesis.make_part", synth)
    monkeypatch.setattr(book.app.state.engines, "acquire", acquire)
    monkeypatch.setattr(voice_making, "TRY_AGAIN_AFTER_S", (0.0, 0.0))
    monkeypatch.setattr(voice_making, "start_making", lambda *_: None)  # the tests say when
    return made


async def test_the_timeline_names_each_stretch(book):
    await _three_voices(book)
    m = (await book.get(f"/api/docs/{DOC}/mixed-voices")).json()
    assert _timeline(m) == [(HEART, 0, 2, 0), (ALLOY, 2, 4, 0), (NOVA, 4, 6, 0)]


async def test_a_stretch_gets_another_voice_and_the_old_one_plays_until_then(book, made):
    await _three_voices(book)
    before = _heard(NOVA)
    m = await _range(book, 0, 1, "af_bella")
    assert _timeline(m)[0] == ("af_bella", 0, 2, 2)
    assert _heard(NOVA) == before
    await voice_making.make_pending(book.app, DOC)
    assert _heard(NOVA) == ["af_bella-0", "af_bella-1", *before[2:]]
    m = (await book.get(f"/api/docs/{DOC}/mixed-voices")).json()
    assert _timeline(m) == [("af_bella", 0, 2, 0), (ALLOY, 2, 4, 0), (NOVA, 4, 6, 0)]
    # Back to a voice that has the audio still: nothing is made.
    made.clear()
    await _range(book, 0, 1, HEART)
    await voice_making.make_pending(book.app, DOC)
    assert _heard(NOVA) == before and made == []


async def test_removing_a_stretch_gives_it_the_books_own_voice(book, made):
    await _audio(book, NOVA, range(0, 1), 30.0)  # had one of its own already
    await _three_voices(book)
    m = await _range(book, 0, 1, None)
    assert _timeline(m) == [(NOVA, 0, 2, 0), (ALLOY, 2, 4, 0), (NOVA, 4, 6, 0)]
    assert _heard(NOVA) == ["af_nova-0", None, "af_alloy-2", "af_alloy-3", "af_nova-4", "af_nova-5"]
    assert _heard(HEART)[:2] == ["af_heart-0", "af_heart-1"]  # still there to go back to


async def test_removing_while_it_is_being_made_stops_that(book, made):
    await _three_voices(book)
    await _range(book, 0, 3, "af_bella")
    await _range(book, 1, 3, None)
    await voice_making.make_pending(book.app, DOC)
    assert made == [("af_bella", CHUNKS[0]["id"])]


async def test_a_voice_change_of_the_book_keeps_what_was_chosen_earlier(book, made):
    await _three_voices(book)
    await _range(book, 0, 3, "af_bella")
    await _switch(book, "af_sky", 3)
    await voice_making.make_pending(book.app, DOC)
    assert _heard("af_sky") == ["af_bella-0", "af_bella-1", "af_bella-2", None, None, None]


async def test_when_making_fails_the_old_audio_stays_and_it_says_so(book, made, monkeypatch):
    await _three_voices(book)
    before = _heard(NOVA)
    await _range(book, 0, 1, "af_bella")

    async def broken(**_):
        raise RuntimeError("engine down")

    monkeypatch.setattr("app.services.part_synthesis.make_part", broken)
    await voice_making.make_pending(book.app, DOC)
    m = (await book.get(f"/api/docs/{DOC}/mixed-voices")).json()
    assert m["error"] == "The speech engine couldn't make them." and _heard(NOVA) == before
    assert _timeline(m)[0] == (HEART, 0, 2, 0)


async def test_parts_wait_for_room_on_the_graphics_card(book, made, monkeypatch):
    await _three_voices(book)
    await _range(book, 0, 2, "af_bella")
    engines, sleep, naps = book.app.state.engines, asyncio.sleep, []

    async def nap(s):
        if s == 5:
            assert made == []
            naps.append(s)
            engines._no_room.clear()
        await sleep(0)

    monkeypatch.setattr(engines, "_look_for_room", lambda _instance: None)  # there is no card here
    engines._no_room.add("kokoro")
    monkeypatch.setattr(voice_making, "asyncio", SimpleNamespace(sleep=nap, to_thread=asyncio.to_thread))
    await voice_making.make_pending(book.app, DOC)
    assert naps == [5] and len(made) == 3


@pytest.mark.parametrize("back", [True, False])
async def test_parts_wait_for_an_engine_that_stopped(book, made, monkeypatch, back):
    """The desktop app starts it again, which can take longer than the tries."""
    await _three_voices(book)
    await _range(book, 0, 2, "af_bella")
    make, state = part_synthesis.make_part, {"up": False, "waits": 0}

    async def stopped(**kw):
        if not state["up"]:
            raise httpx.ConnectError("no such socket")
        await make(**kw)

    async def wait_until_back(_engine_id):
        state["waits"] += 1
        state["up"] = back
        return back

    monkeypatch.setattr("app.services.part_synthesis.make_part", stopped)
    monkeypatch.setattr(book.app.state.engines, "wait_until_back", wait_until_back)
    book.app.state.engines._answered.add("kokoro")
    monkeypatch.setattr(voice_making, "TRY_AGAIN_AFTER_S", (0.0,))
    await voice_making.make_pending(book.app, DOC)
    m = (await book.get(f"/api/docs/{DOC}/mixed-voices")).json()
    assert state["waits"] == 1, "not once more for every part"
    if back:
        assert m["error"] is None and _heard(NOVA)[:3] == ["af_bella-0", "af_bella-1", "af_bella-2"]
    else:
        assert m["error"] == "The speech engine isn't running."


async def test_parts_are_tried_again_when_the_engine_has_not_answered_yet(book, made, monkeypatch):
    """Kotoba just opened again, and the engine starts later than the api."""
    await _three_voices(book)
    await _range(book, 0, 2, "af_bella")
    make, tries = part_synthesis.make_part, []

    async def starts(**kw):
        tries.append(1)
        if len(tries) < 3:
            raise EngineUnreachableError("no such socket")
        await make(**kw)

    monkeypatch.setattr("app.services.part_synthesis.make_part", starts)
    book.app.state.engines._answered.discard("kokoro")
    await voice_making.make_pending(book.app, DOC)
    m = (await book.get(f"/api/docs/{DOC}/mixed-voices")).json()
    assert m["error"] is None and _heard(NOVA)[:3] == ["af_bella-0", "af_bella-1", "af_bella-2"]


async def test_parts_are_given_up_when_the_engine_never_answers(book, made, monkeypatch):
    await _three_voices(book)
    await _range(book, 0, 5, "af_bella")
    tries = []

    async def not_there(**_kw):
        tries.append(1)
        raise EngineUnreachableError("no such socket")

    monkeypatch.setattr("app.services.part_synthesis.make_part", not_there)
    book.app.state.engines._answered.discard("kokoro")
    await voice_making.make_pending(book.app, DOC)
    m = (await book.get(f"/api/docs/{DOC}/mixed-voices")).json()
    assert m["error"] == "The speech engine isn't running."
    assert len(tries) == 5, "three for the first part, then two parts more"


@pytest.mark.parametrize("how", ["404", "gone from the list"])
async def test_a_deleted_voice_is_named_as_the_reason(book, made, monkeypatch, how):
    """#216: the raw httpx text was shown ("Client error '404 Not Found' for
    url ...")."""
    await _three_voices(book)
    await _range(book, 0, 1, "af_bella")

    async def broken(**_):
        req = httpx.Request("POST", "http://kotoba/synthesize")
        raise httpx.HTTPStatusError("404", request=req, response=httpx.Response(404 if how == "404" else 500, request=req))

    async def voices(_engine_id):
        return [{"id": NOVA}, {"id": HEART}]

    monkeypatch.setattr("app.services.part_synthesis.make_part", broken)
    monkeypatch.setattr(book.app.state.engines, "voices", voices)
    await voice_making.make_pending(book.app, DOC)
    m = (await book.get(f"/api/docs/{DOC}/mixed-voices")).json()
    assert m["error"] == "The voice for these parts was deleted."


async def test_a_part_that_changes_while_it_is_fetched_is_not_an_error(book, monkeypatch):
    await _audio(book, HEART, range(6), 1.0)
    url = f"/api/docs/{DOC}/audio/{CHUNKS[0]['id']}"

    async def gone(*_a, **_k):
        raise FileNotFoundError("just replaced")

    monkeypatch.setattr(audio_store, "ensure_padded", gone)
    monkeypatch.setattr(audio_store, "padded_opus_bytes", gone)
    monkeypatch.setattr(audio_store, "load_sidecar", lambda _p: (_ for _ in ()).throw(FileNotFoundError()))
    for ext in ("webm", "opus", "json"):
        r = await book.get(f"{url}.{ext}", params={"e": "kokoro", "v": HEART, "s": 1.0})
        assert r.status_code == 404 and r.json()["status"] == "pending", ext


async def test_starting_again_repairs_a_part_whose_row_was_never_written(book):
    await _audio(book, HEART, range(6), 1.0)
    mixed_voices._save_state(DOC, {"parts": {}, "pending": {}, "loose": []})
    db = book.app.state.db
    async with db.transaction() as tx:
        await tx.execute("DELETE FROM chunk_audio WHERE doc_id=? AND chunk_id=?", (DOC, CHUNKS[2]["id"]))
    await voice_making.resume(book.app)
    await asyncio.wait([book.app.state.mixed_voices_tasks[DOC][0]])
    rows = await db.execute_fetchall("SELECT 1 FROM chunk_audio WHERE doc_id=? AND status='ready'", (DOC,))
    assert len(rows) == 6


async def test_work_cancelled_before_it_began_can_start_again(book):
    voice_making.start_making(book.app, DOC)
    task = book.app.state.mixed_voices_tasks[DOC][0]
    task.cancel()
    await asyncio.wait([task])
    assert DOC not in book.app.state.mixed_voices_tasks


async def test_a_book_keeps_to_one_engine(book):
    await _three_voices(book)
    r = await book.put(f"/api/docs/{DOC}/mixed-voices/range", json={
        "first_chunk_id": CHUNKS[0]["id"], "last_chunk_id": CHUNKS[1]["id"], "engine_id": "kitten", "voice_id": "x",
    })
    assert r.status_code == 400, r.text
    # Another engine for the whole book: nothing is kept, and Kokoro's own
    # audio is Kokoro's again.
    r = await book.patch(f"/api/docs/{DOC}/settings", json={
        "engine_id": "kitten", "voice_id": "x", "from_chunk_id": CHUNKS[4]["id"]})
    assert r.status_code == 200, r.text
    state = mixed_voices.load_state(DOC)
    assert not state["parts"] and not state["pending"]
    assert not (get_docs_dir() / DOC / "audio" / "kitten").exists()
    assert all(x is None or x.startswith(NOVA) for x in _heard(NOVA))


async def test_a_cancelled_change_is_finished_before_the_next_one_starts():
    import threading

    began, go_on, done = threading.Event(), threading.Event(), []

    def move():
        began.set()
        go_on.wait(5)
        done.append(True)

    task = asyncio.create_task(mixed_voices.to_the_end(move))
    await asyncio.to_thread(began.wait, 5)
    task.cancel()
    await asyncio.sleep(0.05)
    assert not task.done()
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert done


async def test_audio_left_in_a_voices_folder_by_a_killed_app_is_not_played(book):
    """Killed while the book went to Alloy: Heart's parts are in Alloy's
    folder, the book is still in Heart."""
    await _audio(book, HEART, range(5), 1.0)
    await asyncio.to_thread(
        mixed_voices._change_voice_sync, DOC, ("kokoro", HEART), ("kokoro", ALLOY), CHUNKS[4]["id"], None)
    await _switch(book, ALLOY, 1)
    assert _heard(ALLOY) == [f"{HEART}-0"] + [None] * (len(CHUNKS) - 1)


async def test_parts_are_made_from_where_the_listener_is(book, made, monkeypatch):
    async with book.app.state.db.transaction() as tx:
        await tx.execute("UPDATE documents SET position_sentence_id=? WHERE id=?", (CHUNKS[2]["sentence_ids"][0], DOC))
    waiting = {CHUNKS[i]["id"]: ["kokoro", NOVA] for i in (0, 1, 2, 4)}
    assert await voice_making._next_to_make(book.app, DOC, waiting) == CHUNKS[2]["id"]
    del waiting[CHUNKS[2]["id"]]
    assert await voice_making._next_to_make(book.app, DOC, waiting) == CHUNKS[4]["id"]
    del waiting[CHUNKS[4]["id"]]
    assert await voice_making._next_to_make(book.app, DOC, waiting) == CHUNKS[0]["id"]
    assert await voice_making._next_to_make(book.app, DOC, {"gone": ["kokoro", NOVA]}) == "gone"


async def test_one_voice_also_counts_for_chapters_still_being_read_in(book):
    await _three_voices(book)
    mixed_voices._save_state(DOC, {**mixed_voices.load_state(DOC), "loose": [["later", "kokoro", HEART]]})
    await book.delete(f"/api/docs/{DOC}/mixed-voices")
    assert mixed_voices.load_state(DOC) == {"parts": {}, "pending": {}, "loose": []}


async def test_a_voice_change_cleans_up_parts_the_state_does_not_know(book):
    """A book being read again has only its first chapters: the kept parts of
    the others are still in the folder, but not in the list."""
    await _three_voices(book)
    state = mixed_voices.load_state(DOC)
    mixed_voices._save_state(DOC, {**state, "parts": {}, "loose": [["later", "kokoro", HEART]]})
    await book.put("/api/settings", json={"keep_earlier_voices": False})
    await _switch(book, "af_sky", 5)
    assert _heard(NOVA) == [None] * 4 + ["af_nova-4", "af_nova-5"]


async def test_a_voice_change_that_is_not_saved_leaves_the_audio_as_it_was(book, monkeypatch):
    """The book goes to the trash between the two, for example."""
    await _three_voices(book)
    heard, change = _heard(NOVA), mixed_voices.change_voice

    async def and_trash(app, doc_id, old, new, **at):
        await change(app, doc_id, old, new, **at)
        async with app.state.db.transaction() as tx:
            await tx.execute("UPDATE documents SET deleted_at = 'now' WHERE id = ?", (doc_id,))

    monkeypatch.setattr(mixed_voices, "change_voice", and_trash)
    r = await book.patch(f"/api/docs/{DOC}/settings", json={"voice_id": "af_sky", "from_chunk_id": CHUNKS[5]["id"]})
    assert r.status_code == 404
    assert _heard(NOVA) == heard
    assert _heard("af_sky") == [None] * 6


async def test_a_backup_brings_back_which_parts_keep_which_voice(book, tmp_path):
    """#198: `mix.json` goes in a backup with the audio."""
    import shutil
    import threading

    from app.config import get_data_dir
    from app.services import backup

    await _three_voices(book)
    before = (await book.get(f"/api/docs/{DOC}/mixed-voices")).json()
    assert before["kept"]
    target = tmp_path / "b.zip"
    backup.create_backup(
        data_dir=get_data_dir(), target=target, home=None, app_version="dev", include_audio=True,
        include_library=False, window_settings={}, cancel=threading.Event(),
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    await backup.prepare_restore(source=target, data_dir=elsewhere, home=None, library_folder=None, cancel=threading.Event())
    assert backup.apply_pending_restore(elsewhere) is True
    # The restored book's files in place of these (the database stays).
    shutil.rmtree(get_docs_dir() / DOC)
    shutil.copytree(elsewhere / "docs" / DOC, get_docs_dir() / DOC)
    assert (await book.get(f"/api/docs/{DOC}/mixed-voices")).json() == before
    assert _heard(NOVA) == ["af_heart-0", "af_heart-1", "af_alloy-2", "af_alloy-3", "af_nova-4", "af_nova-5"]


async def test_the_banner_says_that_parts_in_another_voice_wait(book, made, monkeypatch):
    await _three_voices(book)
    await _range(book, 0, 2, "af_bella")
    engines = book.app.state.engines
    monkeypatch.setattr(engines, "_look_for_room", lambda _i: None)  # the app's own look at the card
    engines._no_room.add("kokoro")
    making = asyncio.create_task(voice_making.make_pending(book.app, DOC))
    try:
        await asyncio.sleep(0.3)
        assert made == []
        assert (await book.get("/api/gpu")).json()["pressure"]
        engines._no_room.discard("kokoro")
        assert not (await book.get("/api/gpu")).json()["pressure"], "there is room again"
        engines._no_room.add("kokoro")
    finally:
        making.cancel()
        await asyncio.gather(making, return_exceptions=True)
    assert not (await book.get("/api/gpu")).json()["pressure"], "nothing waits any more"
