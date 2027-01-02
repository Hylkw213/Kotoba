"""Audiobooks read by a person (`services/recordings`): each word is a beep of
its own pitch, and the recognizer of these tests knows which word that is."""

from __future__ import annotations

import asyncio
import errno
import io
import json
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
import zipfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.config import get_data_dir, get_docs_dir
from app.services import audio_locations, audio_moves, audio_retention, backup, documents
from app.services.events import GLOBAL_TOPIC
from app.services.learning import assets, worker
from app.services.recordings import files as audio_files
from app.services.recordings import hear, jobs, match, track, transcript_book, work
from app.services.recordings.files import AudioFile

RATE = 16000
WORD_S, PAUSE_S = 0.2, 0.1

TITLE = "The harbour"
CHAPTERS = {
    "One": [
        "Martha walked slowly down towards the harbour before sunrise. Nobody had seen her leave the yellow cottage.",
        "Seagulls were crying above the empty fishing boats. A cold wind carried salt and smoke across the water.",
    ],
    "Two": [
        "Her brother waited beside the old lighthouse with two lanterns. He looked tired, yet he smiled when she arrived.",
        "Together they pushed the smallest boat into the dark waves. Behind them every window in the village stayed black.",
    ],
}
UNREAD = "Copyright by the publisher, all rights reserved, printed in Norway."
BOOK = f"# {TITLE}\n\n## Imprint\n\n{UNREAD}\n\n" + "".join(
    f"## {name}\n\n" + "\n\n".join(text) + "\n\n" for name, text in CHAPTERS.items()
)
INTRO = "This recording is free for everyone."
READ = [INTRO, *(t for name, text in CHAPTERS.items() for t in (f"Chapter {name}.", *text))]
VOCABULARY: list[str] = []


def _pitch(word: str) -> float:
    if word not in VOCABULARY:
        VOCABULARY.append(word)
    return 300 + 25 * VOCABULARY.index(word)


def spoken(texts: list[str]) -> bytes:
    """A WAV of somebody "reading" these, with a longer pause after each."""
    t = np.arange(round(WORD_S * RATE)) / RATE
    out = [np.zeros(RATE // 2)]
    for text in texts:
        for word in text.split():
            out += [0.5 * np.sin(2 * np.pi * _pitch(word) * t), np.zeros(round(PAUSE_S * RATE))]
        out.append(np.zeros(RATE))
    f = io.BytesIO()
    with wave.open(f, "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        w.writeframes((np.concatenate(out) * 32767).astype("<i2").tobytes())
    return f.getvalue()


def _recognize(_pipeline, audio: np.ndarray, _language):
    loud = np.abs(audio.astype(np.float32)) > 200
    edges = np.flatnonzero(np.diff(np.concatenate([[0], np.convolve(loud, np.ones(400), "same") > 0, [0]]).astype(int)))
    words = []
    for a, b in zip(edges[::2], edges[1::2], strict=True):
        a, b = a + 200, b - 200
        if b - a < 0.15 * RATE:
            continue  # cut in two by the end of a stretch
        spectrum = np.abs(np.fft.rfft(audio[a:b].astype(np.float32), 16 * RATE))
        word = VOCABULARY[round((np.argmax(spectrum) / 16 - 300) / 25)]
        words.append([f" {word}", round(a * 1000 / RATE), round(b * 1000 / RATE)])
    return "en", words


@pytest.fixture
def listener(monkeypatch):
    """No model and no other process: jobs run in a thread, in this one."""

    async def run(fn, *args, on_event=None):
        loop = asyncio.get_running_loop()
        stopped = False
        from_here: list[Exception] = []  # as in `worker.run`, these come out as they are

        def report(*e):
            if stopped:
                raise RuntimeError("stopped")
            if on_event is not None:
                try:
                    asyncio.run_coroutine_threadsafe(on_event(*e), loop).result(20)
                except Exception as exc:
                    from_here.append(exc)
                    raise

        try:
            return await asyncio.to_thread(fn, *args, report)
        except asyncio.CancelledError:
            stopped = True
            raise
        except Exception as exc:
            if from_here:
                raise from_here[0] from None
            raise worker.JobFailed(str(exc)) from exc

    monkeypatch.setattr(worker, "run", run)
    monkeypatch.setattr(assets, "is_downloaded", lambda model: True)
    monkeypatch.setattr(hear, "_recognizer", lambda folder: None)
    monkeypatch.setattr(hear, "_words", _recognize)


async def until(client, doc_id: str, *, text: bool = False, seconds: float = 60):
    for _ in range(round(seconds / 0.05)):
        r = await client.get(f"/api/docs/{doc_id}/{'recording' if not text else ''}".rstrip("/"))
        state = r.json()
        if state["status"] in ("ready", "failed"):
            return state
        await asyncio.sleep(0.05)
    raise AssertionError(state)


async def book(client, text: str = BOOK, name: str = "harbour.md") -> str:
    r = await client.post("/api/docs", files={"file": (name, text.encode())})
    assert r.status_code == 201, r.text
    assert (await until(client, r.json()["id"], text=True))["status"] == "ready"
    return r.json()["id"]


async def add(client, audio: bytes | list[tuple[str, bytes]], doc_id: str | None = None):
    files = audio if isinstance(audio, list) else [("harbour.wav", audio)]
    return await client.post(
        "/api/recordings", files=[("files", f) for f in files], data={"document_id": doc_id} if doc_id else {}
    )


async def read_by(client, doc_id: str) -> tuple[dict, dict, list[dict]]:
    """The book, its recording and its parts, once it is listened to."""
    state = await until(client, doc_id)
    assert state["status"] == "ready", (state["error"], state["match"])
    doc = (await client.get(f"/api/docs/{doc_id}")).json()
    return doc, state, (await client.get(f"/api/docs/{doc_id}/chunks")).json()["chunks"]


def part(client, doc: dict, chunk: dict, kind: str):
    return client.get(f"/api/docs/{doc['id']}/audio/{chunk['id']}.{kind}", params={"e": doc["engine_id"], "v": doc["voice_id"], "s": "1.0"})


# -- the whole way ---------------------------------------------------------


async def test_a_recording_becomes_the_voice_of_its_book(client, listener):
    doc_id = await book(client)
    before = (await client.get(f"/api/docs/{doc_id}")).json()
    assert (await add(client, spoken(READ), doc_id)).status_code == 201
    doc, state, chunks = await read_by(client, doc_id)

    assert doc["engine_id"] == "recording" and doc["voice_id"] == state["voice_id"] != before["voice_id"]
    await client.patch(f"/api/docs/{doc_id}/settings", json={"engine_id": "kokoro", "voice_id": "af_heart"})
    [listed] = (await client.get("/api/docs")).json()
    assert listed["voice_id"] == "af_heart" and listed["recording_voice_id"] == state["voice_id"]
    await client.patch(f"/api/docs/{doc_id}/settings", json={"engine_id": "recording", "voice_id": state["voice_id"]})
    assert before["recording_voice_id"] is None
    left_out = {c["text"] for c in chunks if c["skipped"]}
    assert UNREAD in left_out and not any("Martha" in t or "brother" in t for t in left_out)
    # Every part can be played, one right after the other: the pauses are the narrator's.
    readiness = (await client.get(f"/api/docs/{doc_id}/chunks")).json()["readiness"]
    assert set(readiness.values()) == {"ready"}
    first = next(c for c in chunks if c["text"].startswith("Martha"))
    timings = (await part(client, doc, first, "json")).json()
    assert timings["playback_duration_s"] == timings["duration_s"]
    words = [w["w"] for w in timings["words"]]
    assert words[:3] == ["Martha", "walked", "slowly"]
    gaps = [b["s"] - a["s"] for a, b in zip(timings["words"], timings["words"][1:])]
    assert np.median(gaps) == pytest.approx(WORD_S + PAUSE_S, abs=0.03)
    for kind in ("opus", "webm"):
        r = await part(client, doc, first, kind)
        assert r.status_code == 200 and len(r.content) > 500
    # Nothing that is said is lost.
    placed = json.loads((get_docs_dir() / doc_id / "recording" / "placed.json").read_text())
    spans = sorted(p[:2] for p in placed["parts"].values())
    assert all(a[1] == b[0] for a, b in zip(spans, spans[1:]))
    # What the toggles skip is heard when it is read aloud.
    await client.patch(f"/api/docs/{doc_id}/settings", json={"skip_front_matter": False})
    again = (await client.get(f"/api/docs/{doc_id}/chunks")).json()["chunks"]
    assert {c["text"] for c in again if c["skipped"]} == left_out


async def test_only_audio_becomes_a_book_that_grows(client, listener, monkeypatch):
    monkeypatch.setattr(hear, "STRETCHES_S", (8,))
    monkeypatch.setattr(hear, "STRETCH_S", 8)
    monkeypatch.setattr(jobs, "TEXT_AT_S", (8, 20))
    halves = [(f"The Harbour - Part {n}.wav", spoken(t)) for n, t in ((10, READ[4:]), (2, READ[:4]))]
    r = await add(client, halves)
    assert r.status_code == 201 and r.json()["title"] == "The Harbour"
    doc, state, chunks = await read_by(client, r.json()["id"])
    text = " ".join(c["text"] for c in chunks)
    assert state["own_text"] and doc["engine_id"] == "recording" and doc["status"] == "ready"
    for said in READ:
        assert said in text
    assert text.index("Martha") < text.index("Her brother")  # part 2 before part 10
    assert state["match"]["words_heard"] == 1.0
    chapters = (await client.get(f"/api/docs/{doc['id']}/text")).json()["chapters"]
    assert len(chapters) == 2


async def test_another_book_isnt_used_and_can_become_its_own(client, listener):
    doc_id = await book(client)
    other = ["Quantum computers need extremely low temperatures. Engineers build refrigerators for them every single year.",
             "Most laboratories therefore share one machine. Students book their experiments several months ahead."]
    await add(client, spoken(other), doc_id)
    state = await until(client, doc_id)
    assert state["status"] == "failed" and "another book" in state["error"]
    assert (await client.get(f"/api/docs/{doc_id}")).json()["engine_id"] != "recording"

    moved = await client.post(f"/api/docs/{doc_id}/recording/move", json={"document_id": None})
    assert moved.status_code == 202 and moved.json()["id"] != doc_id
    doc, state, chunks = await read_by(client, moved.json()["id"])
    assert state["own_text"] and "Quantum computers" in " ".join(c["text"] for c in chunks)
    assert (await client.get(f"/api/docs/{doc_id}/recording")).status_code == 404


async def test_the_real_ebook_can_take_it_over(client, listener):
    own = (await add(client, spoken(READ))).json()["id"]
    await read_by(client, own)
    ebook = await book(client)
    assert (await client.post(f"/api/docs/{own}/recording/move", json={"document_id": ebook})).json()["id"] == ebook
    doc, state, _ = await read_by(client, ebook)
    assert doc["engine_id"] == "recording" and not state["own_text"]
    left = (await client.get(f"/api/docs/{own}")).json()
    assert left["engine_id"] != "recording" and left["status"] == "ready"


async def test_removing_gives_the_book_its_voice_back(client, listener):
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    await read_by(client, doc_id)
    assert (await client.delete(f"/api/docs/{doc_id}/recording")).status_code == 204
    doc = (await client.get(f"/api/docs/{doc_id}")).json()
    assert doc["engine_id"] != "recording"
    folder = get_docs_dir() / doc_id
    assert not (folder / "recording").exists() and not (folder / "audio" / "recording").exists()
    r = await client.patch(f"/api/docs/{doc_id}/settings", json={"engine_id": "recording", "voice_id": "rec-00000000"})
    assert r.status_code == 400


async def test_read_in_again_or_pronounced_differently_it_still_fits(client, listener):
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    doc, _, chunks = await read_by(client, doc_id)
    # Another language: other hashes, the same words.
    await client.patch(f"/api/docs/{doc_id}/details", json={"language": "nl"})
    await asyncio.sleep(0.3)
    doc, _, changed = await read_by(client, doc_id)
    for c in changed:
        assert (await part(client, doc, c, "json")).status_code == 200, c["text"]

    source = get_docs_dir() / doc_id / "source.md"
    source.write_text(source.read_text().replace("Seagulls were crying", "New words here. Seagulls were crying"))
    assert (await client.post(f"/api/docs/{doc_id}/reextract")).status_code in (200, 202)
    await until(client, doc_id, text=True)
    for _ in range(200):
        doc, _, chunks = await read_by(client, doc_id)
        found = [(await part(client, doc, c, "json")).status_code for c in chunks]
        if set(found) == {200}:
            break
        await asyncio.sleep(0.05)
    assert set(found) == {200}


async def test_its_parts_are_never_cleaned_up(client, listener):
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    doc, _, chunks = await read_by(client, doc_id)
    await client.post(f"/api/docs/{doc_id}/audio-mode", json={"mode": "stream"})
    await audio_retention.purge_stream_docs(client.app)
    await client.patch(f"/api/docs/{doc_id}/settings", json={"engine_id": "kokoro", "voice_id": "af_heart"})
    await audio_retention.delete_unused_audio(client.app, doc_id)
    for c in chunks:
        assert (await part(client, doc, c, "json")).status_code == 200


@pytest.mark.parametrize(("name", "data", "says"), [
    ("book.aax", b"x", "locked by Audible"),
    ("book.epub", b"x", "isn't an audio file"),
    ("book.mp3", b"not really", "damaged"),
])
async def test_what_cant_be_used_is_refused_at_once(client, listener, name, data, says):
    r = await add(client, [(name, data)])
    assert r.status_code == 415 and says in r.json()["detail"]
    assert (await client.get("/api/recordings")).json() == []
    assert list((get_data_dir() / "recording-uploads").iterdir()) == []


# -- what can go wrong -----------------------------------------------------

OTHER = ["Quantum computers need extremely low temperatures. Engineers build refrigerators for them every single year.",
         "Most laboratories therefore share one machine. Students book their experiments several months ahead."]


@pytest.fixture
def slowly(listener, monkeypatch):
    """Listening in pieces of 8 s that take a while. Returns the calls of `work.listen`."""
    monkeypatch.setattr(hear, "STRETCHES_S", (8,))
    monkeypatch.setattr(hear, "STRETCH_S", 8)
    listen, calls = work.listen, []

    def recognize(*args):
        time.sleep(0.4)
        return _recognize(*args)

    def counted(*args):
        calls.append(args[0])
        return listen(*args)

    monkeypatch.setattr(hear, "_words", recognize)
    monkeypatch.setattr(work, "listen", counted)
    return calls


async def reaches(check, seconds: float = 30):
    for _ in range(round(seconds / 0.02)):
        if got := await check():
            return got
        await asyncio.sleep(0.02)
    raise AssertionError("it didn't come to that")


async def heard_some(client, doc_id: str):
    async def check():
        return ((await client.get(f"/api/docs/{doc_id}/recording")).json()["pct"] or 0) > 0

    await reaches(check)


async def test_another_recording_while_the_first_is_listened_to(client, slowly):
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    await heard_some(client, doc_id)
    only_half = spoken(READ[:4])
    assert (await add(client, only_half, doc_id)).status_code == 201
    doc, state, chunks = await read_by(client, doc_id)
    assert len(slowly) == 2  # not the first one again
    assert state["duration_s"] == pytest.approx((len(only_half) - 44) / 2 / RATE, abs=0.1)
    assert any("brother" in c["text"] for c in chunks if c["skipped"])
    assert [p.name for p in (get_docs_dir() / doc_id).glob("recording*")] == ["recording"]


async def test_removed_while_it_is_listened_to(client, slowly):
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    await heard_some(client, doc_id)
    assert (await client.delete(f"/api/docs/{doc_id}/recording")).status_code == 204
    await asyncio.sleep(0.6)
    assert len(slowly) == 1 and not (get_docs_dir() / doc_id / "recording").exists()


async def test_in_the_trash_it_isnt_listened_to(client, slowly):
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    await heard_some(client, doc_id)
    await client.delete(f"/api/docs/{doc_id}")

    async def stopped():
        return client.app.state.recordings._listening is None

    await reaches(stopped, 2)
    await client.post(f"/api/docs/{doc_id}/restore")
    await read_by(client, doc_id)
    assert len(slowly) == 2


async def test_a_book_from_audio_says_it_grows_until_all_is_heard(client, slowly):
    doc_id = (await add(client, spoken(READ))).json()["id"]
    await heard_some(client, doc_id)
    assert (await client.get(f"/api/docs/{doc_id}")).json()["text_growing"] is True
    doc, _, _ = await read_by(client, doc_id)
    assert doc["text_growing"] is False


async def test_listening_stops_when_it_is_another_book(client, slowly, monkeypatch):
    monkeypatch.setattr(work, "SURE_AFTER_S", 1)
    doc_id = await book(client)
    await add(client, spoken(OTHER * 3), doc_id)
    state = await until(client, doc_id)
    assert state["status"] == "failed" and "another book" in state["error"]
    await asyncio.sleep(0.6)
    assert len(slowly) == 1 and client.app.state.recordings._listening is None
    assert (await client.get(f"/api/docs/{doc_id}/recording")).json()["status"] == "failed"


@pytest.mark.parametrize("failures", [1, 99])
async def test_a_text_that_couldnt_be_read_in_isnt_forgotten(client, listener, monkeypatch, failures):
    monkeypatch.setattr(hear, "STRETCHES_S", (8,))
    monkeypatch.setattr(hear, "STRETCH_S", 8)
    monkeypatch.setattr(jobs, "TEXT_AT_S", (8,))
    start, calls = documents.start_reextract, 0

    async def failing(app, doc_id, source, title, **kw):
        nonlocal calls
        calls += 1
        return await start(app, doc_id, source if calls > failures else source.with_name("none.md"), title, **kw)

    monkeypatch.setattr(documents, "start_reextract", failing)
    doc_id = (await add(client, spoken(READ))).json()["id"]
    state = await until(client, doc_id)
    if failures > 1:
        assert state["status"] == "failed" and state["error"].startswith(jobs.TEXT_FAILED) and calls == jobs.TEXT_TRIES
        failures = 0
        calls = 1
        await client.post(f"/api/docs/{doc_id}/recording/retry")
    _, _, chunks = await read_by(client, doc_id)
    text = " ".join(c["text"] for c in chunks)
    assert all(said in text for said in READ)


async def test_the_old_recording_stays_until_the_new_one_is_there(client, listener, monkeypatch):
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    doc, state, chunks = await read_by(client, doc_id)
    for step in ("_store_files", "_swap_in"):
        def full(*_):
            raise OSError(28, "No space left on device")

        with monkeypatch.context() as m:
            m.setattr(jobs, step, full)
            try:
                assert (await add(client, spoken(OTHER), doc_id)).status_code >= 500
            except OSError:
                pass
        again, same, _ = await read_by(client, doc_id)
        assert same["voice_id"] == state["voice_id"] == again["voice_id"]
        assert (await part(client, doc, chunks[-1], "json")).status_code == 200
        assert [p.name for p in (get_docs_dir() / doc_id).glob("recording*")] == ["recording"]


async def test_files_without_a_recording_are_no_obstacle(client, listener):
    doc_id = await book(client)
    left = get_docs_dir() / doc_id / "recording" / "original"
    left.mkdir(parents=True)
    (left / "0000.mp3").write_bytes(b"left")
    assert (await add(client, spoken(READ), doc_id)).status_code == 201
    await read_by(client, doc_id)
    assert not (left / "0000.mp3").exists()


@pytest.mark.parametrize(("row", "stays"), [("rec-new", "new"), ("rec-old", "old")])
def test_closed_while_one_takes_the_place_of_another(data_dir, row, stays):
    doc_dir = get_docs_dir() / "doc-a"
    for name, text in (("recording", "old"), ("recording-rec-new.new.tmp", "new")):
        (doc_dir / name).mkdir(parents=True)
        (doc_dir / name / "x").write_text(text)
    jobs._swap_in(doc_dir, "rec-new")
    jobs._settle_folders({"doc-a": row})
    assert [p.name for p in doc_dir.iterdir()] == ["recording"] and (doc_dir / "recording" / "x").read_text() == stays


async def test_a_book_with_a_recording_isnt_given_another_unasked(client, listener):
    first = await book(client)
    await add(client, spoken(READ), first)
    _, state, _ = await read_by(client, first)
    own = (await add(client, spoken(READ[:4]))).json()["id"]
    _, other, _ = await read_by(client, own)
    move = f"/api/docs/{own}/recording/move"
    r = await client.post(move, json={"document_id": first})
    assert r.status_code == 409 and "already has an audiobook" in r.json()["detail"]
    assert (await client.get(f"/api/docs/{first}/recording")).json()["voice_id"] == state["voice_id"]
    assert (await client.post(move, json={"document_id": first, "replace": True})).status_code == 202
    _, now, _ = await read_by(client, first)
    assert now["duration_s"] == other["duration_s"] != state["duration_s"]


async def test_one_that_is_partly_the_book_is_used_once_all_is_heard(client, listener):
    doc_id = await book(client)
    await add(client, spoken([*READ, *OTHER, *OTHER, *OTHER]), doc_id)
    doc, state, _ = await read_by(client, doc_id)
    assert jobs.SAME_BOOK <= state["match"]["share_of_speech"] < jobs.SURELY_SAME
    assert doc["engine_id"] == "recording"


@pytest.fixture
def other_drive(tmp_path, monkeypatch):
    """A folder that, as on another drive, nothing can be renamed into. Made the
    default place for audio; `.out()` takes it away, and gives what puts it back."""
    monkeypatch.setattr(audio_moves, "WATCH_S", 0.05)
    monkeypatch.setattr(audio_moves, "HEADROOM_BYTES", 0)
    replace, hdd = Path.replace, tmp_path / "hdd"

    def across(self, target):
        if self.parent.name == work.CUT and str(hdd) in str(Path(target).parent.resolve()):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return replace(self, target)

    def out():
        away = hdd.with_name("unplugged")
        hdd.rename(away)
        audio_locations.look()
        return lambda: (shutil.rmtree(hdd, ignore_errors=True), away.rename(hdd), audio_locations.look())

    monkeypatch.setattr(Path, "replace", across)
    hdd.mkdir()
    return SimpleNamespace(path=hdd, out=out)


async def _add_drive(client, drive) -> str:
    return (await client.post("/api/storage/locations", json={"path": str(drive.path)})).json()["locations"][-1]["id"]


def _on(drive) -> int:
    return len(list(drive.path.rglob("audio/recording/*/1.0/*.opus")))


async def test_its_parts_go_to_another_drive_and_back(client, listener, other_drive):
    at = await _add_drive(client, other_drive)
    await client.put(f"/api/storage/locations/{at}/default")
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    doc, _, chunks = await read_by(client, doc_id)
    assert _on(other_drive) == len(chunks)
    assert not list(other_drive.path.rglob("*.tmp"))
    assert all([(await part(client, doc, c, "opus")).status_code == 200 for c in chunks])

    await client.post("/api/storage/moves", json={"doc_ids": [doc_id], "to": "internal"})

    async def moved():
        return not (await client.get("/api/storage/locations")).json()["moves"]

    await reaches(moved)
    assert _on(other_drive) == 0
    assert all([(await part(client, doc, c, "opus")).status_code == 200 for c in chunks])


async def test_it_waits_for_the_drive_of_its_book(client, slowly, other_drive):
    at = await _add_drive(client, other_drive)
    await client.put(f"/api/storage/locations/{at}/default")
    doc_id = await book(client)
    audio_locations.ensure(get_docs_dir() / doc_id)
    back = other_drive.out()
    await add(client, spoken(READ), doc_id)
    recordings = client.app.state.recordings

    async def waits():
        return doc_id in recordings.without_drive and (await recordings.row(doc_id))["heard"]

    await reaches(waits)
    state = (await client.get(f"/api/docs/{doc_id}/recording")).json()
    assert state["status"] == "matching" and state["error"] is None
    assert not other_drive.path.exists()  # nothing written where the drive would be
    back()
    _, _, chunks = await read_by(client, doc_id)
    assert _on(other_drive) == len(chunks)


async def test_a_drive_given_up_its_parts_are_cut_again(client, listener, other_drive):
    at = await _add_drive(client, other_drive)
    await client.put(f"/api/storage/locations/{at}/default")
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    doc, _, chunks = await read_by(client, doc_id)
    other_drive.out()
    r = await client.delete(f"/api/storage/locations/{at}", params={"forget": True})
    assert r.status_code < 300, r.text

    async def there():
        return all([(await part(client, doc, c, "opus")).status_code == 200 for c in chunks])

    await reaches(there)


async def test_a_failed_cut_is_told(client, listener, monkeypatch):
    def broken(*_):
        raise ValueError("no cut")

    monkeypatch.setattr(work, "fit", broken)
    sub = await client.app.state.bus.subscribe(GLOBAL_TOPIC)
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    assert (await until(client, doc_id))["error"] == "no cut"
    await asyncio.sleep(0.1)
    told = []
    while not sub.queue.empty():
        event, data = sub.queue.get_nowait()
        if event == "recording.changed":
            told.append(data["recording"]["status"])
    assert told[-1] == "failed"


async def test_cutting_waits_for_more_in_a_long_recording(client, listener, monkeypatch):
    monkeypatch.setattr(hear, "STRETCHES_S", (4,))
    monkeypatch.setattr(hear, "STRETCH_S", 4)
    monkeypatch.setattr(jobs, "OFTEN_UNTIL_S", 8)
    monkeypatch.setattr(jobs, "MORE", 2)
    fit, seen = work.fit, []

    def counted(doc_dir, folder, *args):
        seen.append(hear.load_heard(Path(folder))[-1]["to"])
        return fit(doc_dir, folder, *args)

    monkeypatch.setattr(work, "fit", counted)
    monkeypatch.setattr(hear, "_words", lambda *a: (time.sleep(0.25), _recognize(*a))[1])
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    await until(client, doc_id)
    assert seen[0] < 5 and len([s for s in seen if s > 8]) <= 3, seen


async def test_silence_is_no_audiobook(client, listener):
    doc_id = await book(client)
    for to in (doc_id, None):
        r = await add(client, spoken([]), to)
        state = await until(client, r.json()["id"])
        assert state["status"] == "failed" and "Nobody is heard speaking" in state["error"]


async def test_a_damaged_file_goes_by_its_own_name(client, listener, monkeypatch):
    def cant(path, *_):
        raise hear.CantRead(f"{path.name} can't be read: it is damaged, or not an audio file")
        yield

    monkeypatch.setattr(hear, "stretches", cant)
    r = await add(client, [("My book.wav", spoken(READ[:1]))])
    assert "My book.wav can't be read" in (await until(client, r.json()["id"]))["error"]


def test_every_file_has_a_length_or_is_refused(tmp_path):
    (tmp_path / "a.wav").write_bytes(spoken(READ[:2]))
    length = audio_files.probe(tmp_path / "a.wav", "a.wav").duration_s
    for name, how in (("a.webm", ("-c:a", "libopus", "-f", "webm", "-live", "1")), ("a.aiff", ())):
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(tmp_path / "a.wav"), *how, str(tmp_path / name)], check=True)
        audio_files.check_name(name)
        assert audio_files.probe(tmp_path / name, name).duration_s == pytest.approx(length, abs=0.1)
    # ffprobe takes this for an MP3, without a length.
    (tmp_path / "b.mp3").write_bytes(random.Random(1).randbytes(30_000) + b"\xff\xfb\x90\x64" * 3)
    with pytest.raises(audio_files.Unusable):
        audio_files.probe(tmp_path / "b.mp3", "b.mp3")


async def test_an_upload_waits_in_the_data_folder(client, listener, monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "not-there"))
    big = spoken(READ * 2)
    assert len(big) > 1024 * 1024  # smaller ones stay in memory
    assert (await add(client, big)).status_code == 201


def _encode(source: str, target: str, _report) -> None:
    track.encode(Path(source), Path(target))


@pytest.mark.skipif(sys.platform != "linux", reason="looks in /proc")
async def test_ffmpeg_ends_with_the_job(tmp_path):
    source, target = tmp_path / "long.wav", tmp_path / "out.tmp"
    with wave.open(str(source), "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        w.writeframes(bytes(2 * RATE * 3600))

    def running() -> bool:
        for p in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                if str(source).encode() in (said := p.read_bytes()) and said.startswith(b"ffmpeg"):
                    return True
            except OSError:
                continue
        return False

    job = asyncio.create_task(worker.run(_encode, str(source), str(target)))

    async def started():
        return target.exists() and target.stat().st_size > 1000

    await reaches(started)
    assert running()
    job.cancel()
    await asyncio.gather(job, return_exceptions=True)

    async def gone():
        return not running()

    await reaches(gone, 5)


# -- export and backup -----------------------------------------------------


async def test_it_can_be_made_into_one_file(client, listener, tmp_path):
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    _, state, _ = await read_by(client, doc_id)
    job = (await client.post(f"/api/docs/{doc_id}/exports", json={"format": "m4b"})).json()["job_id"]

    async def done():
        got = (await client.get(f"/api/jobs/{job}")).json()
        assert got["status"] != "failed", got
        return got["status"] == "done"

    await reaches(done, 60)
    (tmp_path / "out.m4b").write_bytes((await client.get(f"/api/exports/{job}/download")).content)
    made = audio_files.probe(tmp_path / "out.m4b", "out.m4b")
    # The narrator's own pauses, and nothing of the parts that aren't read.
    assert made.duration_s == pytest.approx(state["duration_s"], abs=0.3)
    assert [title for _, title in made.chapters][-2:] == ["One", "Two"]
    # What the reader left out isn't missing from it.
    (listed,) = (await client.get(f"/api/docs/{doc_id}/exports")).json()
    assert not listed["outdated"]


async def backed_up(client, tmp_path, *, audio: bool) -> Path:
    target = tmp_path / "backup.zip"
    await asyncio.to_thread(
        backup.create_backup, data_dir=get_data_dir(), target=target, home=str(tmp_path), app_version="1",
        include_audio=audio, include_library=False, window_settings={}, cancel=threading.Event(), progress=lambda *_: None,
    )
    return target


async def restored(source: Path, to: Path) -> None:
    to.mkdir()
    await backup.prepare_restore(
        source=source, data_dir=to, home=str(to), library_folder=None, cancel=threading.Event(), progress=lambda *_: None
    )
    assert backup.apply_pending_restore(to)


@pytest.mark.parametrize("audio", [False, True])
async def test_a_backup_has_the_recording_too(client, listener, tmp_path, audio):
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    await read_by(client, doc_id)
    folder = get_docs_dir() / doc_id / "recording"
    for name in ("cut.tmp/c.opus", "x.tmp/y/z.json"):
        (folder / name).parent.mkdir(parents=True)
        (folder / name).write_bytes(b"of the moment")
    source = await backed_up(client, tmp_path, audio=audio)
    names = zipfile.ZipFile(source).namelist()
    assert not any(".tmp" in n for n in names)
    await restored(source, tmp_path / "new")
    there = tmp_path / "new" / "docs" / doc_id
    for name in ("original/0000.wav", "heard.jsonl", "levels.bin", "starts.json", "placed.json"):
        assert (there / "recording" / name).read_bytes() == (folder / name).read_bytes()
    assert bool(list(there.glob("audio/recording/*/1.0/*.opus"))) == audio


@pytest.mark.parametrize("change", [
    "voice_id = '../../x'", "voice_id = 'rec-0000000/'", "files_json = '[{\"stored\": \"../../../secret.mp3\"}]'",
    "files_json = '[{\"stored\": \"/etc/passwd\"}]'", "files_json = '[{}]'", "files_json = 'x'",
])
async def test_a_backup_cant_point_outside_the_book(client, listener, tmp_path, change):
    doc_id = await book(client)
    await add(client, spoken(READ[:3]), doc_id)
    await until(client, doc_id)
    async with client.app.state.db.transaction() as tx:
        await tx.execute(f"UPDATE recordings SET {change}")
    with pytest.raises(backup.BackupError):
        await restored(await backed_up(client, tmp_path, audio=False), tmp_path / "new")

# -- its pieces ------------------------------------------------------------


def test_listening_goes_on_where_it_was_stopped(tmp_path, listener, monkeypatch):
    monkeypatch.setattr(hear, "STRETCHES_S", (8,))
    monkeypatch.setattr(hear, "STRETCH_S", 8)
    files = []
    for n, texts in enumerate((READ[:4], READ[4:])):
        files.append(str(tmp_path / f"{n}.wav"))
        (tmp_path / f"{n}.wav").write_bytes(spoken(texts))
    whole, stopped = tmp_path / "whole", tmp_path / "stopped"
    whole.mkdir()
    stopped.mkdir()
    hear.hear(str(whole), files, "", None, lambda *_: None)

    for after in (1, 2, 3, 100):
        heard = 0

        def stop(*_):
            nonlocal heard
            heard += 1
            if heard == after:
                raise KeyboardInterrupt

        try:
            hear.hear(str(stopped), files, "", None, stop)
        except KeyboardInterrupt:
            assert not (stopped / "heard.jsonl").exists()
    for name in hear.NAMES:
        assert (stopped / name).read_bytes() == (whole / name).read_bytes()


def _words(text: str, at: int = 0) -> list[list]:
    return [[f" {w}", at + 300 * i, at + 300 * i + 200] for i, w in enumerate(text.split())]


def _levels(words: list[list], ms: int) -> bytes:
    out = np.zeros(ms // 20, np.uint8)
    for _, s, e in words:
        out[s // 20 : e // 20] = 200
    return out.tobytes()


def test_cuts_are_between_the_words():
    texts = [t for c in CHAPTERS.values() for t in c]
    words = _words(" ".join(texts))
    parts = [{"id": str(i), "text": t} for i, t in enumerate(texts)]
    found = match.place_parts(parts, words, _levels(words, words[-1][2] + 500))
    assert [p.id for p in found.parts] == ["0", "1", "2", "3"] and not found.unread
    at = 0
    for p, text in zip(found.parts[:-1], texts, strict=False):
        at += len(text.split())
        assert words[at - 1][2] <= p.end * 20 <= words[at][1]


def test_misheard_words_still_find_their_place():
    texts = [t for c in CHAPTERS.values() for t in c]
    words = _words(" ".join(texts))
    for i in range(3, len(words), 6):
        words[i][0] = " hmm"
    found = match.place_parts([{"id": str(i), "text": t} for i, t in enumerate(texts)], words, _levels(words, words[-1][2] + 500))
    assert len(found.parts) == 4 and found.words_heard < found.words
    for p, text in zip(found.parts, texts, strict=True):
        assert [w["w"] for w in p.words] == text.split()


def test_a_chapter_begins_with_its_file_though_the_one_before_says_its_name():
    first, second = (" ".join(c) for c in CHAPTERS.values())
    words = _words(f"{first} End of Stave One.")
    at = words[-1][2] + 4000
    words += _words(f"2. {second}", at + 1000)
    parts = [{"id": str(i), "text": t} for i, t in enumerate([first, "Stave Two", second])]
    found = match.place_parts(parts, words, _levels(words, words[-1][2] + 500), breaks=[at // 20])
    assert [(p.id, p.start) for p in found.parts][1] == ("1", at // 20)


def test_until_all_is_heard_the_end_waits():
    texts = [t for c in CHAPTERS.values() for t in c]
    parts = [{"id": str(i), "text": t} for i, t in enumerate(texts)]
    words = _words(" ".join(texts))
    some = words[: len(" ".join(texts[:3]).split()) - 2]
    found = match.place_parts(parts, some, _levels(some, some[-1][2] + 20), complete=False)
    assert [p.id for p in found.parts] == ["0"] or [p.id for p in found.parts] == ["0", "1"]
    whole = match.place_parts(parts, words, _levels(words, words[-1][2] + 500))
    for p, q in zip(found.parts, whole.parts, strict=False):
        assert (p.start, p.end) == (q.start, q.end)


def test_the_text_only_grows():
    text = " ".join(t for c in CHAPTERS.values() for t in c) + " "
    words = _words(text * 12)
    for i in range(0, len(words), 45):
        for w in words[i:]:
            w[1], w[2] = w[1] + 1500, w[2] + 1500
    chapters = [(0.0, "One"), (words[300][1] / 1000, "Two")]
    before = ""
    for n in (200, 320, 500, len(words)):
        out, _ = transcript_book.markdown(
            words[:n], chapters, title="T", author="", language="en", heard_s=words[n - 1][2] / 1000, complete=n == len(words)
        )
        assert out.startswith(before.rstrip("\n"))
        before = out
    assert before.count("## ") == 2


def test_markdown_in_what_is_said_stays_text():
    out, _ = transcript_book.markdown(
        _words("# 1. *Stars* and [links] are said. So is <b>."), [], title='A "T"', author="", language="en", heard_s=9, complete=True
    )
    assert "\\# 1. \\*Stars\\* and \\[links\\] are said. So is \\<b\\>." in out and "title: \"A 'T'\"" in out


def test_files_and_chapters_come_in_their_order():
    named = [AudioFile(n, 1) for n in ("Emma 10.mp3", "Emma 9.mp3", "Emma 1.mp3")]
    assert audio_files.in_order(named) == [2, 1, 0]
    numbered = [AudioFile("b.mp3", 1, track=1), AudioFile("a.mp3", 1, track=2)]
    assert audio_files.in_order(numbered) == [0, 1]
    assert audio_files.chapters_of([
        AudioFile("x.mp3", 1, title="Emma, Chapter 1"), AudioFile("y.mp3", 1, title="Emma, Chapter 2"),
    ]) == [(0, 0.0, "Chapter 1"), (1, 0.0, "Chapter 2")]
    inside = [(0.0, "Start"), (5.0, "End")]
    assert audio_files.chapters_of([AudioFile("x.m4b", 9, chapters=inside)]) == [(0, 0.0, "Start"), (0, 5.0, "End")]


def test_files_copied_from_cds_are_named_by_their_folders():
    discs = [AudioFile(f"Track 0{n}.mp3", 1, folder=f"Emma/CD {d}") for d in (1, 2) for n in (1, 2)]
    assert audio_files.title_of(discs)[0] == "Emma"
    assert [t for _, _, t in audio_files.chapters_of(discs)] == ["CD 1, 01", "CD 1, 02", "CD 2, 01", "CD 2, 02"]
    assert audio_files.title_of([AudioFile("01.mp3", 1, folder="Austen/Emma"), AudioFile("02.mp3", 1, folder="Austen/Emma")])[0] == "Emma"
    named = [AudioFile(f"Persuasion {n}.mp3", 1, folder="Downloads") for n in (1, 2)]
    assert audio_files.title_of(named)[0] == "Persuasion"
    assert audio_files.title_of([AudioFile("Track 01.mp3", 1, folder="CD 1")])[0] == "Track"


def test_parts_cut_from_the_opus_fit_together(tmp_path):
    (tmp_path / "a.wav").write_bytes(spoken(READ[:3]))
    assert track.encode(tmp_path / "a.wav", tmp_path / "track-0.tmp")
    work._whole(tmp_path, 0).touch()
    master = work._Master(tmp_path, [0])

    def samples(data: bytes) -> np.ndarray:
        out = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "s16le", "-ar", "48000", "-ac", "1", "-"],
            input=data, capture_output=True, check=True,
        ).stdout
        return np.frombuffer(out, "<i2").astype(float)

    borders = [0, 57, 58, 240, 500]
    cut = []
    for a, b in zip(borders, borders[1:], strict=False):
        made = master.part(a, b)
        assert made is not None and made[1] == pytest.approx((b - a) * 0.02)
        cut.append(samples(made[0]))
        assert len(cut[-1]) == (b - a) * 960
    whole = samples((tmp_path / "track-0.tmp").read_bytes())[: 500 * 960]
    assert np.sqrt(np.mean((np.concatenate(cut) - whole) ** 2)) < 0.02 * np.sqrt(np.mean(whole**2))


def test_the_text_is_written_when_the_first_stretches_were_heard():
    """A stretch ends up to 20 s early, at a quiet place."""
    heard, ends = 0.0, []
    for size in hear.STRETCHES_S:
        heard += size - 20
        ends.append(heard)
    assert ends[0] >= jobs.TEXT_AT_S[0] and ends[-1] >= jobs.TEXT_AT_S[1]


def test_chapter_marks_past_the_end_of_a_file_dont_count(tmp_path, monkeypatch):
    (tmp_path / "a.wav").write_bytes(spoken(READ[:1]))
    run = subprocess.run

    def marked(*args, **kw):
        done = run(*args, **kw)
        data = json.loads(done.stdout)
        data["chapters"] = [
            {"start_time": "0", "end_time": "500", "tags": {"title": "One"}},
            {"start_time": "500", "end_time": "900", "tags": {"title": "Two"}},
        ]
        return subprocess.CompletedProcess(done.args, 0, json.dumps(data).encode(), b"")

    monkeypatch.setattr(audio_files.subprocess, "run", marked)
    assert audio_files.probe(tmp_path / "a.wav", "a.wav").chapters == [(0.0, "One")]


async def test_the_opening_of_every_audiobook_comes_first(client, slowly, monkeypatch):
    monkeypatch.setattr(jobs, "OPENING_S", 5)
    first, second = await book(client), await book(client, name="other.md")
    await add(client, spoken([*READ, *OTHER]), first)
    await heard_some(client, first)
    await add(client, spoken(READ), second)
    # Being read: its rest goes before that of the older one.
    async with client.app.state.db.transaction() as tx:
        await tx.execute("UPDATE documents SET last_active_at = '2999' WHERE id = ?", (second,))
    await read_by(client, second)
    row = await client.app.state.recordings.row(first)
    assert not row["heard"], "the older one was finished first"
    await read_by(client, first)
    # It went on where it was: nothing was listened to twice.
    heard = hear.load_heard(get_docs_dir() / first / "recording")
    assert [a["to"] for a in heard[:-1]] == [b["from"] for b in heard[1:]]
    assert [Path(c).parent.name for c in slowly] == [first, second, first]


async def test_a_book_from_audio_that_failed_is_read_in_again_by_trying_again(client, listener, monkeypatch):
    def no_internet(*_):
        raise hear.CantRead("No internet connection")
        yield

    with monkeypatch.context() as m:
        m.setattr(hear, "stretches", no_internet)
        doc_id = (await add(client, spoken(READ))).json()["id"]
        assert (await until(client, doc_id))["status"] == "failed"
    assert (await client.post(f"/api/docs/{doc_id}/reextract")).status_code == 202
    doc, state, parts = await read_by(client, doc_id)
    assert doc["status"] == "ready" and parts and state["used"]


async def test_moved_while_others_are_listened_to_what_was_heard_is_used_at_once(client, slowly, monkeypatch):
    monkeypatch.setattr(jobs, "OPENING_S", 16)
    monkeypatch.setattr(jobs, "TEXT_AT_S", (8,))
    moving = (await add(client, spoken([*READ, *OTHER, *OTHER]))).json()["id"]
    recordings = client.app.state.recordings

    async def opening_heard():
        return recordings._heard_s.get(moving, 0) >= 16

    await reaches(opening_heard)
    ebook = await book(client)
    # Its turn never comes.
    async def another_first():
        return None

    monkeypatch.setattr(recordings, "_next", another_first)
    assert (await client.post(f"/api/docs/{moving}/recording/move", json={"document_id": ebook})).status_code == 202

    async def has_parts():
        state = (await client.get(f"/api/docs/{ebook}/recording")).json()
        return state["status"] == "waiting" and state["match"]

    await reaches(has_parts, 10)


async def test_stopped_right_after_the_parts_were_cut_their_lengths_are_known_later(client, listener, monkeypatch):
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    await read_by(client, doc_id)
    recordings = client.app.state.recordings
    async with client.app.state.db.transaction() as tx:
        await tx.execute("DELETE FROM chunk_audio WHERE doc_id = ? AND engine_id = 'recording'", (doc_id,))
    row = await recordings.row(doc_id)
    assert await recordings._parts_missing(row)
    await recordings.stop()
    await recordings.start()

    async def known():
        return not await recordings._parts_missing(row)

    await reaches(known, 10)


async def test_killed_while_it_moved_the_files_go_where_the_book_says(client, listener):
    first, second = await book(client), await book(client, name="other.md")
    await add(client, spoken(READ), first)
    await read_by(client, first)
    row = await client.app.state.recordings.row(first)
    docs = get_docs_dir()
    note = json.dumps({"from": [first, row["voice_id"]], "to": [second, "rec-00000000"]})
    (docs / first / "recording" / jobs.MOVING).write_text(note)
    (docs / first / "recording").rename(docs / second / "recording")
    jobs._settle_folders({first: row["voice_id"]})
    assert (docs / first / "recording" / "original").is_dir() and not (docs / second / "recording").exists()
    assert not (docs / first / "recording" / jobs.MOVING).exists()


async def test_a_book_that_loses_its_audio_before_it_has_a_text_says_so(client, slowly):
    doc_id = (await add(client, spoken(READ))).json()["id"]
    assert (await add(client, spoken(READ), doc_id)).status_code == 409
    assert (await client.delete(f"/api/docs/{doc_id}/recording")).status_code == 204
    doc = (await client.get(f"/api/docs/{doc_id}")).json()
    assert doc["status"] == "failed" and "audiobook" in doc["error"]


async def test_a_file_that_breaks_off_is_told(client, listener, monkeypatch):
    probe = audio_files.probe

    def longer(path, name):
        found = probe(path, name)
        found.duration_s *= 3
        return found

    monkeypatch.setattr(audio_files, "probe", longer)
    doc_id = await book(client)
    await add(client, spoken(READ), doc_id)
    _, state, _ = await read_by(client, doc_id)
    assert state["stated_s"] == pytest.approx(3 * state["duration_s"], rel=0.01)


def test_a_line_break_in_a_chapters_title_stays_in_the_heading():
    text, _ = transcript_book.markdown(
        [[" Hello.", 0, 500]], [(0.0, "Chapter\n- Two")], title="T", author="", language="en", heard_s=1, complete=True
    )
    assert "## Chapter - Two\n" in text


async def test_an_audiobook_in_a_folder_per_disc_is_in_order(client, listener):
    pieces = [("Oz/Disc 2/01.wav", READ[4:]), ("Oz/Disc 1/02.wav", READ[2:4]), ("Oz/Disc 1/01.wav", READ[:2])]
    book = (await add(client, [(name, spoken(t)) for name, t in pieces])).json()
    doc_id = book["id"]
    assert book["title"] == "Oz"
    _, _, chunks = await read_by(client, doc_id)
    text = " ".join(c["text"] for c in chunks)
    assert [text.index(t) for t in READ] == sorted(text.index(t) for t in READ)


async def test_at_the_end_of_a_recording_the_book_is_read_unless_much_is_left(client, listener):
    async def progress_at_the_end(text: str) -> float:
        doc_id = await book(client, text)
        await add(client, spoken(READ), doc_id)
        _, _, chunks = await read_by(client, doc_id)
        last = [c for c in chunks if not c["skipped"]][-1]
        await client.put(f"/api/docs/{doc_id}/position", json={"position_sentence_id": last["sentence_ids"][-1]})
        return (await client.get(f"/api/docs/{doc_id}")).json()["reading_progress"]

    assert await progress_at_the_end(BOOK + "## Afterword\n\nNobody reads this.\n") == 1
    assert await progress_at_the_end(BOOK + "## Part two\n\n" + "Nobody reads all of this either. " * 40) < 0.9


async def test_the_voice_the_book_had_comes_back(client, listener):
    doc_id = await book(client)
    await client.patch(f"/api/docs/{doc_id}/settings", json={"engine_id": "kokoro", "voice_id": "bm_george"})
    await add(client, spoken(READ), doc_id)
    _, state, _ = await read_by(client, doc_id)
    # Chosen by hand in between: that one it is then.
    await client.patch(f"/api/docs/{doc_id}/settings", json={"engine_id": "kokoro", "voice_id": "am_adam"})
    await client.patch(f"/api/docs/{doc_id}/settings", json={"engine_id": "recording", "voice_id": state["voice_id"]})
    await client.delete(f"/api/docs/{doc_id}/recording")
    assert (await client.get(f"/api/docs/{doc_id}")).json()["voice_id"] == "am_adam"


async def test_it_is_listened_to_again_for_a_text_of_its_own_and_in_another_language(client, listener, monkeypatch):
    languages = []

    def words(pipeline, audio, language):
        languages.append(language)
        return _recognize(pipeline, audio, language) if language != "ja" else ("ja", [[" nonsense", 100, 500]])

    monkeypatch.setattr(hear, "_words", words)
    doc_id = await book(client)
    await client.patch(f"/api/docs/{doc_id}/details", json={"language": "ja"})
    await add(client, spoken(READ), doc_id)
    assert (await until(client, doc_id))["status"] == "failed"
    await client.patch(f"/api/docs/{doc_id}/details", json={"language": "en"})
    await client.post(f"/api/docs/{doc_id}/recording/retry")
    doc, _, _ = await read_by(client, doc_id)
    assert doc["engine_id"] == "recording" and languages[0] == "ja" and languages[-1] == "en"

    other = await book(client, name="other.md")
    await client.patch(f"/api/docs/{other}/details", json={"language": "ja"})
    await add(client, spoken(READ), other)
    await until(client, other)
    own = (await client.post(f"/api/docs/{other}/recording/move", json={"document_id": None})).json()["id"]
    _, _, chunks = await read_by(client, own)
    assert languages[-1] in (None, "en") and "nonsense" not in " ".join(c["text"] for c in chunks)


async def test_words_here_and_there_dont_make_it_the_book(client, listener, monkeypatch):
    """Heard in the wrong language, some parts match; those in between are
    then taken to be read too."""
    texts = [t for c in CHAPTERS.values() for t in c]
    known = {w for t in texts for w in t.split()}

    def words(*args):
        language, out = _recognize(*args)
        return language, [[w if w.strip() in known else " zzz", s, e + 90] for w, s, e in out]

    monkeypatch.setattr(hear, "_words", words)
    read = [texts[0], *(OTHER * 4), texts[3]]
    doc_id = await book(client, "# Two\n\n" + "\n\n".join(read))
    await add(client, spoken(read), doc_id)
    state = await until(client, doc_id)
    assert state["match"]["share_of_book"] > work.MUCH_OF_THE_BOOK  # so that is no proof
    assert state["status"] == "failed" and "another book" in state["error"]
    assert (await client.get(f"/api/docs/{doc_id}")).json()["engine_id"] != "recording"


async def test_in_another_language_after_it_failed_halfway(client, slowly, monkeypatch):
    right = hear._words
    monkeypatch.setattr(hear, "_words", lambda p, audio, language: right(p, audio, language) if language != "ja" else ("ja", [[" nonsense", 100, 500]]))
    monkeypatch.setattr(work, "SURE_AFTER_S", 36)
    doc_id = await book(client)
    await client.patch(f"/api/docs/{doc_id}/details", json={"language": "ja"})
    await add(client, spoken(READ * 2), doc_id)
    state = await until(client, doc_id)
    assert state["status"] == "failed" and "another book" in state["error"]
    assert not (await client.app.state.recordings.row(doc_id))["heard"]
    await client.patch(f"/api/docs/{doc_id}/details", json={"language": "en"})
    await client.post(f"/api/docs/{doc_id}/recording/retry")
    doc, _, _ = await read_by(client, doc_id)
    assert doc["engine_id"] == "recording"


async def test_a_story_with_the_recording_of_a_whole_collection(client, slowly, monkeypatch):
    monkeypatch.setattr(work, "SURE_AFTER_S", 36)
    monkeypatch.setattr(work, "NOTHING_OF_IT", 0.5)
    doc_id = await book(client)
    await add(client, spoken([*READ, *(OTHER * 9)]), doc_id)
    doc, state, _ = await read_by(client, doc_id)
    assert state["match"]["share_of_speech"] < work.NOTHING_OF_IT and doc["engine_id"] == "recording"


async def test_a_recording_with_more_than_the_book_is_used(client, listener):
    doc_id = await book(client)
    await add(client, spoken([*READ, *(OTHER * 9)]), doc_id)
    doc, state, _ = await read_by(client, doc_id)
    assert state["match"]["share_of_speech"] < jobs.SAME_BOOK and doc["engine_id"] == "recording"


def test_an_mp3_that_doesnt_say_its_length_is_no_reason_for_a_warning(tmp_path):
    (tmp_path / "a.wav").write_bytes(spoken(READ[:3]))
    for xing in ("0", "1"):
        out = tmp_path / f"{xing}.mp3"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(tmp_path / "a.wav"), "-c:a", "libmp3lame", "-q:a", "5", "-write_xing", xing, str(out)],
            check=True,
        )
        assert audio_files.probe(out, out.name).estimated is (xing == "0")
