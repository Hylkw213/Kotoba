"""Who can't use a book before its text is checked after an update waits for
that, and nobody else does (ADR 56)."""

from __future__ import annotations

import asyncio
import json
import shutil
import threading
import time

import pytest

from app.config import get_docs_dir
from app.services import (
    audio_retention, audio_store, book_checks, chunk_store, doc_language, export, generation, pronunciation, shutdown,
    startup_repairs, text_checks, unsettled, voice_making,
)
from app.services.scheduler import Scheduler
from tests.dbwrite import write


@pytest.fixture(autouse=True)
def _not_shutting_down():
    shutdown.reset()  # an earlier test's app leaves it set


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def test_a_book_someone_waits_for_is_next():
    await text_checks.checked("a")  # nothing checks it
    with text_checks.new_round() as books:
        early = asyncio.create_task(text_checks.checked("new"))
        await _settle()
        assert not early.done(), "not known yet which books there are"
        turns = books.in_turn([{"id": i} for i in "abcd"])
        assert next(turns)["id"] == "a"
        await asyncio.wait_for(early, 5)  # read in by this version
        waiting = [asyncio.create_task(text_checks.checked(i)) for i in "da"]
        await _settle()
        assert not any(w.done() for w in waiting)
        assert next(turns)["id"] == "d"
        await asyncio.wait_for(waiting[1], 5)
        assert not waiting[0].done() and text_checks.waits("d") and not text_checks.waits("a")
        assert next(turns)["id"] == "b"
        await asyncio.wait_for(waiting[0], 5)
        last = asyncio.create_task(text_checks.checked("c"))
        await _settle()
    await asyncio.wait_for(last, 5)
    assert not text_checks.waits("c")


async def test_a_check_that_fails_lets_everyone_go_on():
    with pytest.raises(OSError):
        with text_checks.new_round():
            waiting = asyncio.create_task(text_checks.checked("a"))
            await _settle()
            raise OSError("a disk error")
    async with asyncio.timeout(5):
        await waiting


@pytest.mark.parametrize("by", ["cancelled", "worker gone"])
async def test_closing_kotoba_lets_nobody_go_on(by):
    """They start again next time, with the new text."""
    async def check():
        with text_checks.new_round():
            await asyncio.Event().wait() if by == "cancelled" else await asyncio.sleep(0.01)

    task = asyncio.create_task(check())
    await _settle()
    waiting = asyncio.create_task(text_checks.checked("a"))
    await _settle()
    try:
        if by == "cancelled":
            task.cancel()
        else:
            shutdown.mark_shutting_down()
        await asyncio.gather(task, return_exceptions=True)
        await _settle()
        assert not waiting.done()
        if by == "worker gone":  # the queue goes on for a moment
            assert text_checks.waits("a"), "left the queue now, its changed parts are never made"
    finally:
        shutdown.reset()
        waiting.cancel()
    assert not text_checks.waits("a")


async def test_the_check_starts_before_whoever_waits_for_it(data_dir, monkeypatch):
    from app.main import app

    seen = {}

    async def no_books_yet(*_args):
        await asyncio.Event().wait()

    async def look(what, *_args, **_kwargs):
        seen[what] = text_checks.waits("any")
        return 0

    monkeypatch.setattr(startup_repairs, "_check_books", no_books_yet)
    monkeypatch.setattr(export, "resume_interrupted_exports", lambda **kw: look("exports"))
    monkeypatch.setattr(voice_making, "resume", lambda app: look("voices"))
    monkeypatch.setattr(Scheduler, "complete_finished_queued_docs", lambda self: look("queue"))
    async with asyncio.timeout(20), app.router.lifespan_context(app):
        assert seen == {"exports": True, "voices": True, "queue": True}


OLD, NEW = "v-old", "v-new"
run_the_check = startup_repairs.run_normalization_fixes  # `client` replaces it


async def _old_version_book(app, doc_id: str, *, queued: bool, parts: int = 2) -> None:
    """All of it made in two voices by an older version, that said its first
    part differently. The book is in the second one now."""
    # The app's own scheduler would make the changed parts at the same time as
    # the test does, and say `synthesizing` over its `ready`.
    app.state.scheduler.set_downloads_paused(True)
    texts = ["buy Nasser\u02bcs body", *(f"Nothing odd here, part {i}." for i in range(1, parts))]
    chunks = [
        {"id": f"c{i}", "index": i, "block_id": "b", "sentence_ids": [f"s{i}"], "language": "en", "text": t,
         "normalized_text": t, "text_hash": pronunciation.chunk_hash(t)}
        for i, t in enumerate(texts)
    ]
    folder = get_docs_dir() / doc_id
    folder.mkdir(parents=True)
    (folder / "chunks.json").write_text(json.dumps(chunks))
    db = app.state.db
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at, engine_id, voice_id, audio_mode, "
        "background_synthesis, queue_position, prepared_at) "
        "VALUES (?, 't', 't.epub', 'ready', '2024-01-01T00:00:00Z', 'kokoro', ?, 'full', ?, ?, ?)",
        (doc_id, NEW, *((1, 1, None) if queued else (0, None, "2024-01-02T00:00:00Z"))),
    )
    for voice in (OLD, NEW):
        for c in chunks:
            await _make(db, doc_id, c, voice)


async def _make(db, doc_id: str, chunk: dict, voice: str) -> None:
    path = audio_store.opus_path(doc_id, "kokoro", voice, 1.0, chunk["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.with_suffix(".json").write_text(json.dumps({"text_hash": chunk["text_hash"], "duration_s": 1.0}))
    path.write_bytes(b"opus")
    await audio_store.set_status(db, doc_id, chunk["id"], "kokoro", voice, 1.0, "ready", duration_s=1.0)


async def _ready(db, doc_id: str) -> set[tuple[str, str]]:
    rows = await db.execute_fetchall(
        "SELECT chunk_id, voice_id FROM chunk_audio WHERE doc_id = ? AND status = 'ready'", (doc_id,)
    )
    return {(r["chunk_id"], r["voice_id"]) for r in rows}


async def _doc(db, doc_id: str):
    return (await db.execute_fetchall("SELECT * FROM documents WHERE id = ?", (doc_id,)))[0]


@pytest.fixture
def in_this_process(monkeypatch):
    async def run(fn, *args):
        return fn(*args)

    monkeypatch.setattr(book_checks, "run", run)


async def test_a_prepared_book_leaves_the_queue_only_with_its_changed_parts(client, in_this_process):
    """Leaving it deletes the audio of the voice it had before, and nothing
    makes the parts that changed."""
    app = client.app
    db, sched = app.state.db, app.state.scheduler
    await _old_version_book(app, "doc-q", queued=True)
    assert await sched.queued_and_finished("doc-q")
    with text_checks.new_round() as books:
        next(books.in_turn([{"id": "doc-q"}]))
        assert not await sched.queued_and_finished("doc-q")

    await run_the_check(app)
    assert await _ready(db, "doc-q") == {("c1", OLD), ("c1", NEW)}
    doc = await _doc(db, "doc-q")
    assert doc["background_synthesis"] == 1 and doc["prepared_at"] is None
    assert audio_store.opus_path("doc-q", "kokoro", OLD, 1.0, "c1").exists()

    await _make(db, "doc-q", (await chunk_store.load_chunks("doc-q"))[0], NEW)
    assert await sched.complete_if_finished("doc-q")
    doc = await _doc(db, "doc-q")
    assert doc["background_synthesis"] == 0 and doc["prepared_at"] is not None
    assert not audio_store.opus_path("doc-q", "kokoro", OLD, 1.0, "c1").exists()


async def test_a_check_that_fails_still_lets_prepared_books_leave_the_queue(client, monkeypatch):
    app = client.app
    await _old_version_book(app, "doc-f", queued=True)

    async def fails(*_args):
        assert not await app.state.scheduler.complete_if_finished("doc-f")  # its last part lands now
        raise OSError("a disk error")

    monkeypatch.setattr(startup_repairs, "_check_books", fails)
    await run_the_check(app)
    assert (await _doc(app.state.db, "doc-f"))["background_synthesis"] == 0


async def test_a_book_prepared_before_the_update_stays_out_of_the_queue(client, in_this_process):
    """Its changed parts are made when they are listened to, as before."""
    app = client.app
    await _old_version_book(app, "doc-p", queued=False)
    await run_the_check(app)
    assert await _ready(app.state.db, "doc-p") == {("c1", OLD), ("c1", NEW)}
    doc = await _doc(app.state.db, "doc-p")
    assert doc["background_synthesis"] == 0 and doc["prepared_at"] == "2024-01-02T00:00:00Z"


async def test_closing_kotoba_between_a_books_text_and_its_rows(client, in_this_process, monkeypatch):
    """The next start finds nothing to change in the text any more."""
    app = client.app
    await _old_version_book(app, "doc-c", queued=True)
    put, there = chunk_store.put_file_sync, threading.Event()

    def slow_put(*args, **kwargs):
        there.set()
        time.sleep(0.2)
        put(*args, **kwargs)

    monkeypatch.setattr(chunk_store, "put_file_sync", slow_put)
    check = asyncio.create_task(startup_repairs.backfill_normalization_fixes(app.state.db, get_docs_dir()))
    assert await asyncio.to_thread(there.wait, 5)
    check.cancel()
    await asyncio.gather(check, return_exceptions=True)
    assert await _ready(app.state.db, "doc-c") == {("c1", OLD), ("c1", NEW)}


async def test_parts_in_another_voice_wait_for_the_check(client, monkeypatch):
    """Made before it, they lose that voice again when their text changes."""
    looked = []
    real = voice_making.mixed_voices.load_state
    monkeypatch.setattr(voice_making.mixed_voices, "load_state", lambda d: looked.append(d) or real(d))
    with text_checks.new_round():
        making = asyncio.create_task(voice_making.make_pending(client.app, "doc-v"))
        await asyncio.sleep(0.05)
        assert looked == []
    async with asyncio.timeout(5):
        await making
    assert looked == ["doc-v"]


async def _book_to_repair(app, doc_id: str):
    """Not queued, in Dutch as far as Kotoba knows. Returns its chunks.json."""
    await _old_version_book(app, doc_id, queued=False)
    path = get_docs_dir() / doc_id / "chunks.json"
    path.write_text(json.dumps([{**c, "chapter_id": "ch"} for c in json.loads(path.read_text())]))
    await write(app.state.db, "UPDATE documents SET language = 'nl' WHERE id = ?", (doc_id,))
    return path


async def test_a_book_whose_language_is_chosen_during_its_check_is_checked_again(client, monkeypatch):
    """Whoever waited for the check gets the new text, in that language."""
    app = client.app
    path = await _book_to_repair(app, "doc-l")
    raw = json.loads(path.read_text())
    for c in raw:
        del c["language"]  # from before chunks had one
    path.write_text(json.dumps(raw))
    languages = []

    async def chosen_meanwhile(fn, path, language, out):
        languages.append(language)
        found = fn(path, language, out)
        if len(languages) == 1:
            await doc_language.set_override(app.state.db, path.parent, "doc-l", "en")
        return found

    monkeypatch.setattr(book_checks, "run", chosen_meanwhile)
    with text_checks.new_round() as books:
        waiting = asyncio.create_task(text_checks.checked("doc-l"))
        told: list[str] = []
        await startup_repairs._check_books(app.state.db, get_docs_dir(), books, told.append)
        async with asyncio.timeout(5):
            await waiting
    assert languages == ["nl", "en"] and told == ["doc-l"]
    first = json.loads(path.read_text())[0]
    assert (first["normalized_text"], first["language"]) == ("buy Nasser\u2019s body", "en")


@pytest.mark.parametrize("then", ["keeps changing", "deleted", "read in again"])
async def test_a_book_that_changes_during_its_check_does_not_hold_up_the_others(client, monkeypatch, then):
    app = client.app
    path, other = await _book_to_repair(app, "doc-1"), await _book_to_repair(app, "doc-2")
    tries = []

    async def run(fn, chunks, *args):
        found = fn(chunks, *args)
        if chunks == path:
            tries.append(1)
            assert len(tries) < 50
            chunks.write_text(chunks.read_text() + " ")
            if then == "deleted":
                shutil.rmtree(chunks.parent)
            elif then == "read in again":
                await write(app.state.db, "UPDATE documents SET status = 'extracting' WHERE id = 'doc-1'")
        return found

    monkeypatch.setattr(book_checks, "run", run)
    async with asyncio.timeout(10):
        assert await startup_repairs.backfill_normalization_fixes(app.state.db, get_docs_dir()) == 1
    assert len(tries) == (startup_repairs.CHECK_TRIES if then == "keeps changing" else 1)
    assert "Nasser\u2019s" in json.loads(other.read_text())[0]["normalized_text"]


@pytest.mark.parametrize("lands", ["while the choice is worked out", "just before it is written"])
async def test_choosing_a_language_does_not_undo_a_repair_that_lands_meanwhile(client, in_this_process, monkeypatch, lands):
    """Working out what a language changes takes seconds with a long book."""
    app = client.app
    path = await _book_to_repair(app, "doc-u")
    loop, checks = asyncio.get_running_loop(), []

    def check() -> None:  # in the thread that works out the choice
        if not checks:
            checks.append(1)
            asyncio.run_coroutine_threadsafe(
                startup_repairs.backfill_normalization_fixes(app.state.db, get_docs_dir()), loop
            ).result(10)

    retag, write_file = doc_language._retag, chunk_store.write_file_sync

    def slow_retag(*args):
        found = retag(*args)
        if lands == "while the choice is worked out":
            check()
        return found

    def slow_write(out, chunks):
        write_file(out, chunks)
        if lands == "just before it is written" and chunks[0]["language"] == "fr":
            check()

    monkeypatch.setattr(doc_language, "_retag", slow_retag)
    monkeypatch.setattr(chunk_store, "write_file_sync", slow_write)
    await doc_language.set_override(app.state.db, path.parent, "doc-u", "fr")
    first = json.loads(path.read_text())[0]
    assert checks and (first["normalized_text"], first["language"]) == ("buy Nasser\u2019s body", "fr")


@pytest.mark.parametrize("fails", ["its worker dies", "it keeps changing", "the whole check"])
async def test_a_book_that_could_not_be_checked_loses_no_audio(client, monkeypatch, fails):
    """It leaves the queue, or it would stay there for ever. But parts of it can
    have the old text, so the voice it had before stays."""
    app = client.app
    await _old_version_book(app, "doc-n", queued=True)
    path = get_docs_dir() / "doc-n" / "chunks.json"

    async def run(fn, *args):
        if fails == "its worker dies":
            raise book_checks.NoAnswer("its worker process died")
        found = fn(*args)
        path.write_text(path.read_text() + " ")
        return found

    async def no_check(*_args):
        raise OSError("a disk error")

    monkeypatch.setattr(book_checks, "run", run)
    if fails == "the whole check":
        monkeypatch.setattr(startup_repairs, "_check_books", no_check)
    await run_the_check(app)
    await asyncio.wait_for(text_checks.checked("doc-n"), 5)  # an export goes on
    doc = await _doc(app.state.db, "doc-n")
    assert doc["background_synthesis"] == 0 and doc["queue_position"] is None
    assert doc["prepared_at"] is None, "not known"
    assert audio_store.opus_path("doc-n", "kokoro", OLD, 1.0, "c1").exists()
    await audio_retention.prune_finished_downloads(app)  # every hour
    assert audio_store.opus_path("doc-n", "kokoro", OLD, 1.0, "c1").exists()

    # Read in again, it has today's text.
    text_checks.read_in("doc-n")
    await write(app.state.db, "UPDATE documents SET background_synthesis = 1, queue_position = 1 WHERE id = 'doc-n'")
    assert await app.state.scheduler.complete_if_finished("doc-n")
    assert (await _doc(app.state.db, "doc-n"))["prepared_at"] is not None
    assert not audio_store.opus_path("doc-n", "kokoro", OLD, 1.0, "c1").exists()


async def test_a_check_whose_worker_dies_once_is_done_again(client, monkeypatch):
    """Its memory was taken for a moment, say."""
    app = client.app
    await _old_version_book(app, "doc-o", queued=True)
    tries = []

    async def run(fn, *args):
        tries.append(1)
        if len(tries) == 1:
            raise book_checks.NoAnswer("its worker process died")
        return fn(*args)

    monkeypatch.setattr(book_checks, "run", run)
    await run_the_check(app)
    assert await _ready(app.state.db, "doc-o") == {("c1", OLD), ("c1", NEW)}
    assert (await _doc(app.state.db, "doc-o"))["background_synthesis"] == 1


async def test_killed_between_a_books_text_and_its_rows(client, in_this_process, monkeypatch):
    """The next start finds the text in order, but not yet the rows."""
    class Killed(BaseException):
        pass

    async def killed(*_args):
        raise Killed

    app = client.app
    await _old_version_book(app, "doc-k", queued=True)
    with monkeypatch.context() as m:
        m.setattr(startup_repairs.mixed_voices, "settle_voices", killed)
        with pytest.raises(Killed):
            await startup_repairs.backfill_normalization_fixes(app.state.db, get_docs_dir())
    path = get_docs_dir() / "doc-k" / "chunks.json"
    assert "Nasser\u2019s" in json.loads(path.read_text())[0]["normalized_text"]
    assert len(await _ready(app.state.db, "doc-k")) == 4

    await run_the_check(app)
    assert await _ready(app.state.db, "doc-k") == {("c1", OLD), ("c1", NEW)}
    assert (await _doc(app.state.db, "doc-k"))["background_synthesis"] == 1
    assert {p.name for p in path.parent.iterdir()} == {"chunks.json", "audio"}


async def test_a_failed_part_gets_another_try_with_its_new_text(client, in_this_process):
    """The engine refused the old text. One whose text stays the same stays failed."""
    app = client.app
    db = app.state.db
    await _old_version_book(app, "doc-e", queued=True, parts=3)
    for chunk_id in ("c0", "c1"):
        await audio_store.set_status(db, "doc-e", chunk_id, "kokoro", NEW, 1.0, "failed", attempts=3, error="400")
        audio_store.opus_path("doc-e", "kokoro", NEW, 1.0, chunk_id).unlink()
    await run_the_check(app)
    failed = await db.execute_fetchall("SELECT chunk_id FROM chunk_audio WHERE doc_id = 'doc-e' AND status = 'failed'")
    assert [r["chunk_id"] for r in failed] == ["c1"]


@pytest.mark.parametrize("when", ["with the new text", "left by the last run"])
async def test_a_book_whose_rows_could_not_be_corrected_loses_no_audio(client, in_this_process, monkeypatch, when):
    """The disk is full, say. Its changed part still counts as `ready`."""
    app = client.app
    await _old_version_book(app, "doc-r", queued=True)
    told: list[str] = []
    monkeypatch.setattr(app.state.scheduler, "text_changed", told.append)
    settle, tries = startup_repairs.mixed_voices.settle_voices, []

    async def fails(*_args):
        tries.append(1)
        raise OSError("database or disk is full")

    with monkeypatch.context() as m:
        m.setattr(startup_repairs.mixed_voices, "settle_voices", fails)
        if when == "left by the last run":
            await startup_repairs.backfill_normalization_fixes(app.state.db, get_docs_dir())
        await run_the_check(app)
    assert len(tries) == (1 if when == "with the new text" else 2)
    path = get_docs_dir() / "doc-r" / "chunks.json"
    assert "Nasser\u2019s" in json.loads(path.read_text())[0]["normalized_text"]
    assert told == (["doc-r"] if when == "with the new text" else []), "its text did change"
    assert (await _doc(app.state.db, "doc-r"))["prepared_at"] is None
    assert audio_store.opus_path("doc-r", "kokoro", OLD, 1.0, "c1").exists()

    assert startup_repairs.mixed_voices.settle_voices is settle
    await run_the_check(app)  # the next start
    assert await _ready(app.state.db, "doc-r") == {("c1", OLD), ("c1", NEW)}
    assert not text_checks.unsure("doc-r")


async def test_a_books_text_is_checked_also_when_its_rows_cannot_be_corrected(client, in_this_process, monkeypatch):
    app = client.app
    await _old_version_book(app, "doc-s", queued=True)
    path = get_docs_dir() / "doc-s" / "chunks.json"
    unsettled.marker(path.parent).touch()
    settle, tries = startup_repairs.mixed_voices.settle_voices, []

    async def fails_once(*args):
        tries.append(1)
        if len(tries) == 1:
            raise OSError("database is locked")
        await settle(*args)

    monkeypatch.setattr(startup_repairs.mixed_voices, "settle_voices", fails_once)
    await run_the_check(app)
    assert "Nasser\u2019s" in json.loads(path.read_text())[0]["normalized_text"]
    assert await _ready(app.state.db, "doc-s") == {("c1", OLD), ("c1", NEW)}
    assert not text_checks.unsure("doc-s"), "it was corrected with the new text"


@pytest.mark.parametrize("killed", ["not", "before the new text", "after the new text"])
async def test_a_changed_part_that_failed_gets_another_try_also_after_a_kill(client, in_this_process, monkeypatch, killed):
    """It was the old text that the engine refused."""
    class Killed(BaseException):
        pass

    app = client.app
    db = app.state.db
    await _old_version_book(app, "doc-e", queued=True, parts=3)
    for part in ("c0", "c2"):
        await audio_store.set_status(db, "doc-e", part, "kokoro", NEW, 1.0, "failed", attempts=3, error="400")
        audio_store.opus_path("doc-e", "kokoro", NEW, 1.0, part).unlink()
    put = startup_repairs.chunk_store.put_file_sync

    def dies(*args, **kwargs):
        if killed == "after the new text":
            put(*args, **kwargs)
        raise Killed

    if killed != "not":
        with monkeypatch.context() as m:
            m.setattr(startup_repairs.chunk_store, "put_file_sync", dies)
            with pytest.raises(Killed):
                await startup_repairs.backfill_normalization_fixes(db, get_docs_dir())
    await run_the_check(app)  # the next start
    rows = await db.execute_fetchall("SELECT chunk_id FROM chunk_audio WHERE doc_id = 'doc-e' AND status = 'failed'")
    assert [r["chunk_id"] for r in rows] == ["c2"], "only the one whose text changed"
    assert not unsettled.marker(get_docs_dir() / "doc-e").exists()


@pytest.mark.parametrize("meanwhile", ["it got the same text", "it is read in again"])
async def test_a_book_that_was_written_during_its_check_is_in_order(client, monkeypatch, meanwhile):
    """By something else, with nothing left to change."""
    app = client.app
    await _old_version_book(app, "doc-w", queued=True)
    path = get_docs_dir() / "doc-w" / "chunks.json"
    tries = []

    async def run(fn, source, language, out):
        tries.append(1)
        changed = fn(source, language, out)
        if len(tries) == 1:
            assert changed
            path.write_text(out.read_text() + " ")
            if meanwhile == "it is read in again":
                await write(app.state.db, "UPDATE documents SET status = 'extracting' WHERE id = 'doc-w'")
        return changed

    monkeypatch.setattr(book_checks, "run", run)
    await run_the_check(app)
    assert not text_checks.unsure("doc-w")
    assert not unsettled.marker(path.parent).exists()


async def test_what_the_last_run_left_is_kept_when_a_book_is_written_during_its_check(client, monkeypatch):
    app = client.app
    await _old_version_book(app, "doc-x", queued=True)
    path = get_docs_dir() / "doc-x" / "chunks.json"
    unsettled.marker(path.parent).write_text('["c1"]')

    async def fails(*_args):
        raise OSError("database or disk is full")

    async def run(fn, *args):
        changed = fn(*args)
        path.write_text(path.read_text() + " ")
        return changed

    monkeypatch.setattr(startup_repairs.mixed_voices, "settle_voices", fails)
    monkeypatch.setattr(book_checks, "run", run)
    await run_the_check(app)
    assert "c1" in unsettled.parts(path.parent)
    assert text_checks.unsure("doc-x")


@pytest.mark.parametrize("text", ["was right", "changes", "still can't be checked"])
async def test_a_book_that_left_the_queue_unchecked_is_finished_by_the_next_start(client, monkeypatch, text):
    app, doc_id = client.app, "doc-y"
    db = app.state.db
    await _old_version_book(app, doc_id, queued=True)
    await _old_version_book(app, "doc-z", queued=True)
    async with db.transaction() as tx:  # taken out by hand
        await generation.dequeue_tx(tx, "doc-z")
    # As a book is that was in the trash in a backup without audio.
    await _old_version_book(app, "doc-t", queued=False)
    await write(db, "UPDATE documents SET prepared_at = NULL WHERE id = 'doc-t'")
    path = get_docs_dir() / doc_id / "chunks.json"
    if text == "was right":
        path.write_text(json.dumps([c for c in json.loads(path.read_text()) if c["id"] != "c0"]))

    async def dies(*_args):
        raise book_checks.NoAnswer("its worker process died")

    async def runs(fn, *args):
        return fn(*args)

    monkeypatch.setattr(book_checks, "run", dies)
    await run_the_check(app)
    assert (await _doc(db, doc_id))["prepared_at"] is None

    if text != "still can't be checked":
        monkeypatch.setattr(book_checks, "run", runs)
    await run_the_check(app)
    old_voice = audio_store.opus_path(doc_id, "kokoro", OLD, 1.0, "c1")
    doc = await _doc(db, doc_id)
    if text == "was right":
        assert doc["prepared_at"] is not None and not doc["background_synthesis"] and not old_voice.exists()
    else:
        # Its changed part is still to be made: it is in the queue for that.
        assert doc["prepared_at"] is None and doc["background_synthesis"] == (text == "changes")
        assert old_voice.exists()
    for other in ("doc-z", "doc-t"):
        assert not (await _doc(db, other))["background_synthesis"], "nobody asked for that"
