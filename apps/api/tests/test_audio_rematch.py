"""`services/audio_rematch.py`: a re-extraction that renumbers chunks keeps
the audio of every chunk whose text didn't change (#98)."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from app import config
from app.services import audio_rematch, audio_store, chunk_store
from tests.dbwrite import write

DOC = "d1"
KOKORO = ("kokoro", "af_heart", 1.0)


def _chunks(texts: list[str]) -> list[dict]:
    return [{"id": f"chunk-{i:05d}", "index": i, "text": t, "text_hash": f"h:{t}"} for i, t in enumerate(texts)]


def _doc_dir() -> Path:
    d = config.get_docs_dir() / DOC
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_chunks(texts: list[str], name: str = "chunks.json") -> list[dict]:
    chunks = _chunks(texts)
    (_doc_dir() / name).write_text(json.dumps(chunks))
    return chunks


def _add_audio(chunk: dict, combo=KOKORO, *, sound: str | None = None, **extra) -> None:
    """Audio whose bytes say which text it speaks."""
    d = audio_store.chunk_audio_dir(DOC, *combo)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{chunk['id']}.opus").write_text(sound or chunk["text"])
    (d / f"{chunk['id']}.json").write_text(json.dumps({
        "chunk_id": chunk["id"], "text_hash": chunk["text_hash"], "duration_s": 1.0, "timing_source": "native",
        "words": [], "degraded": False, "derived_from": "1.0", **extra,
    }))


def _reextract(texts: list[str]) -> tuple[list[dict], audio_rematch.Installed]:
    _write_chunks(texts, "chunks.json.tmp")
    done = audio_rematch.install(_doc_dir())
    assert not list(_doc_dir().glob("*.tmp"))
    return chunk_store.load_chunks_sync(DOC), done


def _sounds(chunks: list[dict], combo=KOKORO) -> list[str | None]:
    """What each chunk would play; None when it has no audio."""
    status = audio_store._bulk_file_status(chunks, DOC, *combo)
    out = []
    for c in chunks:
        if status[c["id"]] != "ready":
            out.append(None)
            continue
        assert json.loads(audio_store.json_path(DOC, *combo, c["id"]).read_text())["chunk_id"] == c["id"]
        out.append(audio_store.opus_path(DOC, *combo, c["id"]).read_text())
    return out


TEXTS = [f"Paragraph {i}." for i in range(10)]


@pytest.mark.parametrize("new", [
    [*TEXTS[:2], "New.", *TEXTS[2:]],  # one block more
    [*TEXTS[:1], *TEXTS[2:]],  # one fewer
    [TEXTS[1], TEXTS[0], *TEXTS[:1:-1]],  # swaps
])
def test_every_voice_keeps_the_audio_of_unchanged_text(data_dir, new):
    combos = [KOKORO, ("kokoro", "bella", 1.0), ("kitten", "v1", 1.0), ("kokoro", "af_heart", 1.5)]
    for c in _write_chunks(TEXTS):
        for combo in combos:
            _add_audio(c, combo)
    chunks, _ = _reextract(new)
    for combo in combos:
        assert _sounds(chunks, combo) == [None if t == "New." else t for t in new]
        left = {p.name for p in audio_store.chunk_audio_dir(DOC, *combo).iterdir()}
        assert not [n for n in left if n.startswith(".")]


def test_changed_text_is_pending_and_never_plays_other_audio(data_dir):
    for c in _write_chunks(TEXTS):
        _add_audio(c)
    chunks, _ = _reextract(["Paragraph 0, reworded.", "New.", *TEXTS[1:]])
    assert _sounds(chunks) == [None, None, *TEXTS[1:]]


def test_repeated_passages_each_get_their_own_file(data_dir):
    texts = ["* * *", "A.", "* * *", "B.", "* * *"]
    for c in _write_chunks(texts):
        _add_audio(c)
    chunks, _ = _reextract(["New.", *texts, "* * *"])
    # Three files for four places: the last one is made again.
    assert _sounds(chunks) == [None, *texts, None]


def _padded(chunk_id: str):
    return audio_store._levelled_path(audio_store.opus_path(DOC, *KOKORO, chunk_id), 400, "webm")[0]


def test_padded_copies_of_moved_audio_are_dropped(data_dir):
    for c in _write_chunks(TEXTS[:3]):
        _add_audio(c)
        _padded(c["id"]).write_text(c["text"])
    chunks, _ = _reextract([TEXTS[0], "New.", *TEXTS[1:3]])
    left = [_padded(c["id"]).exists() for c in chunks]
    assert left == [True, False, False, False]


@pytest.mark.parametrize("fail_at", range(1, 13))
def test_interrupted_rematch_is_finished_by_the_next_one(data_dir, monkeypatch, fail_at):
    """The process dies at any rename: the extraction runs again at the next
    start and finds all the audio but, at most, the pair it was busy with."""
    for c in _write_chunks(TEXTS[:4]):
        _add_audio(c)
    new = ["New.", *TEXTS[:4]]

    class Killed(BaseException):
        pass

    calls = 0

    def dying(real):
        def call(self, target):
            nonlocal calls
            calls += 1
            if calls == fail_at:
                raise Killed
            return real(self, target)
        return call

    with monkeypatch.context() as m:
        m.setattr(Path, "rename", dying(Path.rename))
        m.setattr(Path, "replace", dying(Path.replace))
        _write_chunks(new, "chunks.json.tmp")
        with pytest.raises(Killed):
            audio_rematch.install(_doc_dir())
    chunk_store.clear()
    chunks, _ = _reextract(new)
    sounds = _sounds(chunks)
    assert all(s in (None, t) for s, t in zip(sounds, new))
    assert sum(s is not None for s in sounds) >= 3


def test_status_checks_during_a_rematch_delete_nothing(data_dir):
    """Checks with the chunk list from before and after the change, all
    through it (the library page and the queue poll this)."""
    texts = [f"Paragraph {i}." for i in range(150)]
    old = _write_chunks(texts)
    for c in old:
        _add_audio(c)
    stop = threading.Event()
    errors: list[BaseException] = []

    def poll(get):
        while not stop.is_set():
            try:
                audio_store._bulk_file_status(get(), DOC, *KOKORO)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
                return

    threads = [threading.Thread(target=poll, args=(get,)) for get in
               (lambda: old, lambda: chunk_store.load_chunks_sync(DOC))]
    for t in threads:
        t.start()
    try:
        for i in range(8):
            texts = [f"New {i}.", *texts]
            _reextract(texts)
    finally:
        stop.set()
        for t in threads:
            t.join()
    assert not errors
    assert [s for s in _sounds(chunk_store.load_chunks_sync(DOC)) if s] == texts[8:]


def test_a_full_disk_still_installs_the_new_text(data_dir, monkeypatch):
    for c in _write_chunks(TEXTS):
        _add_audio(c)
    real = Path.mkdir

    def mkdir(self, *a, **k):
        if self.name.startswith(".moving-"):
            raise OSError(28, "No space left on device")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    chunks, _ = _reextract([TEXTS[0], "New.", *TEXTS[1:]])
    assert len(chunks) == 11 and _sounds(chunks)[0] == TEXTS[0]


@pytest.mark.parametrize("busy", ["chunk-00003.opus", "chunk-00003.json", "chunk-00003.pad400.webm"])
def test_a_file_in_use_costs_only_its_own_audio(data_dir, monkeypatch, busy):
    """Windows refuses to rename or delete a file that is being played."""
    for c in _write_chunks(TEXTS):
        _add_audio(c)
    folder = audio_store.chunk_audio_dir(DOC, *KOKORO)
    (folder / "chunk-00003.pad400.webm").write_text(TEXTS[3])

    def refusing(real):
        def call(self, *a, **k):
            if folder / busy in (self, *a):
                raise PermissionError(13, "in use", str(self))
            return real(self, *a, **k)
        return call

    new = ["New.", *TEXTS]
    with monkeypatch.context() as m:
        for name in ("rename", "replace", "unlink"):
            m.setattr(Path, name, refusing(getattr(Path, name)))
        chunks, done = _reextract(new)
    sounds = _sounds(chunks)
    assert all(s in (None, t) for s, t in zip(sounds, new))
    assert sum(s is None for s in sounds) <= 3  # the new one, and who left or wanted the busy file
    assert set(done.audio[("kokoro", "af_heart", "1.0")]) == {c["id"] for c, s in zip(chunks, sounds) if s}


async def test_rows_follow_the_audio(client):
    db = client.app.state.db
    old = _write_chunks(["A.", "B.", "C.", "D."])
    for c in old[:3]:
        _add_audio(c)
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) VALUES (?, 'T', 'f.pdf', 'ready', 'now')",
        (DOC,),
    )
    for c, status in zip(old, ("ready", "degraded", "ready", "failed")):
        await audio_store.set_status(db, DOC, c["id"], *KOKORO, status, duration_s=1.0)
    chunks, done = _reextract(["A.", "New.", "B.", "C.", "D."])
    async with db.transaction() as tx:
        await audio_rematch.sync_rows(tx, DOC, done)
    rows = await db.execute_fetchall("SELECT chunk_id, status, path FROM chunk_audio ORDER BY chunk_id")
    # D's failure is forgotten: its row's id is C's now.
    assert [(r["chunk_id"], r["status"]) for r in rows] == [
        ("chunk-00000", "ready"), ("chunk-00002", "degraded"), ("chunk-00003", "ready"),
    ]
    assert os.path.basename(rows[1]["path"]) == "chunk-00002.opus"
    assert await audio_store.readiness_map(db, DOC, chunks, *KOKORO) == {
        "chunk-00000": "ready", "chunk-00001": "pending", "chunk-00002": "degraded", "chunk-00003": "ready",
        "chunk-00004": "pending",
    }

    # Nothing changed: nothing is touched, a failed row included.
    await audio_store.set_status(db, DOC, "chunk-00004", *KOKORO, "failed", error="x", attempts=3)
    _, done = _reextract(["A.", "New.", "B.", "C.", "D."])
    async with db.transaction() as tx:
        await audio_rematch.sync_rows(tx, DOC, done)
    row = await audio_store.get_chunk_audio(db, DOC, "chunk-00004", *KOKORO)
    assert row["status"] == "failed" and row["attempts"] == 3


def test_a_part_that_is_back_after_the_plan_keeps_its_timings(data_dir, monkeypatch):
    """A part changing voice is out of the folder for a moment, and then the
    very same file (a hard link) is back. Its audio used to be moved to the new
    part without the timings (found by the chaos tests)."""
    old = _write_chunks(["a", "b"])
    for c in old:
        _add_audio(c)
    real, reads = audio_rematch._read, []

    def read(path):
        reads.append(path.name)
        if reads.count("chunk-00000.json") == 2 and path.name == "chunk-00000.json":  # 1: `_pairs_in`
            raise FileNotFoundError(path)
        return real(path)

    monkeypatch.setattr(audio_rematch, "_read", read)
    chunks, _ = _reextract(["new", "a", "b"])
    assert reads.count("chunk-00000.json") == 2
    folder = audio_store.chunk_audio_dir(DOC, *KOKORO)
    assert {p.stem for p in folder.glob("*.opus")} == {p.stem for p in folder.glob("*.json")}
    assert _sounds(chunks)[2] == "b"
