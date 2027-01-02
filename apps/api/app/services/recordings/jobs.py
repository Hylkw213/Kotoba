"""The recordings of the library: listened to one at a time, and cut into
parts that follow the book's text.

Two loops. One listens (`work.listen`, minutes to an hour for a book). The
other cuts (`work.fit`, seconds): each time more was heard, and whenever a
book was read in again, since its parts are others then. Nothing is lost when
the app stops: what was heard is in the book's `recording/` folder, and the
rows say what is still to be done.

A recording becomes its book's voice by itself, once: whoever adds one wants to
hear it. Not before the place the reader is at can be played, and not when it
turns out to be another book.

A recording without a book makes one of its own (`own_text`): its text is
written from what was heard, and written again, longer, a few times while the
rest is listened to (`transcript_book`).

Progress goes out as `recording.changed` on the global topic and the book's.
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import re
import shutil
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiosqlite
from fastapi import FastAPI

from app.atomic_write import write_atomic
from app.config import get_data_dir, get_docs_dir
from app.db import Transaction
from app.services import (
    audio_locations, audio_store, chunk_store, disk_space, documents, generation, later_packages, mixed_voices, voice_levels,
)
from app.services.events import GLOBAL_TOPIC, REMOTE_TOPIC
from app.services.learning import assets, worker
from app.services.recording_parts import BEFORE, ENGINE_ID, FOLDER, PLACED, remember_voice, voice_before
from app.services.recordings.files import AudioFile, chapters_of

_log = logging.getLogger(__name__)

# A book made from its recording is written again when this much was heard.
# Each time is a whole extraction, so the steps grow.
TEXT_AT_S = (35, 350, 1500, 4800, 14400, 43200)
# Under this share of what is said found in the book, it isn't that book.
SAME_BOOK = 0.35
# ... and from this share on it is used without waiting for the rest.
SURELY_SAME = 0.5
# Each pass goes through all that was heard so far (14 s for a book of 40
# hours), so after this much the next one waits until there is this much more.
OFTEN_UNTIL_S = 1800
MORE = 1.25
# Every audiobook is listened to this far before any goes on, so that each can be
# started soon. Less than the first three stretches of `hear.py`.
OPENING_S = 350
ORIGINALS = "original"
UPLOADS = "recording-uploads"  # in the data folder: where files wait until all are there


# Next to the `recording` folder while another one takes its place. A backup
# leaves out what has `.tmp` in its name.
_NEW, _OLD = ".new.tmp", ".old.tmp"
MOVING = "moving.tmp"  # in the `recording` folder while it goes to another book
# How often a text that can't be read in is written again before giving up.
TEXT_TRIES = 3
TEXT_FAILED = "The text made from this recording couldn't be read in"


class NotPossible(ValueError):
    """The message is for the user."""


class HasOne(NotPossible):
    """The other book has a recording already."""


class Recordings:
    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.db = app.state.db
        self.bus = app.state.bus
        self._wake = asyncio.Event()
        self._wake_fit = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []
        self._listening: tuple[str, asyncio.Task[None]] | None = None
        self._fitting: tuple[str, asyncio.Task[None]] | None = None
        self._to_fit: dict[str, None] = {}
        # Of what is running: `{"stage", "pct"}` per book.
        self._progress: dict[str, dict[str, Any]] = {}
        self._heard_s: dict[str, float] = {}
        self._changing = asyncio.Lock()
        # Books of which the recording is being changed: no job may start.
        self._held: Counter[str] = Counter()
        self._text_tries: dict[str, int] = {}
        self.without_drive: set[str] = set()  # their audio is on a drive that isn't connected

    async def start(self) -> None:
        from app.services.recordings import work

        rows = await self.db.execute_fetchall("SELECT * FROM recordings WHERE error IS NULL")
        # Of an upload the app was closed in.
        await asyncio.to_thread(shutil.rmtree, get_data_dir() / UPLOADS, True)
        voices = {r["document_id"]: r["voice_id"] for r in await self.db.execute_fetchall("SELECT * FROM recordings")}
        await asyncio.to_thread(_settle_folders, voices)
        for row in rows:
            # Restored from a backup without its audio, or stopped halfway.
            if not row["fitted"] or await self._parts_missing(row):
                self._to_fit[row["document_id"]] = None
            else:  # stopped before its last clearing up
                await asyncio.to_thread(work.remove_tracks, get_docs_dir() / row["document_id"] / FOLDER)
        self._tasks = [asyncio.create_task(x) for x in (self._listen_loop(), self._fit_loop(), self._follow_extractions())]
        self._wake.set()
        self._wake_fit.set()

    async def _parts_missing(self, row: aiosqlite.Row) -> bool:
        if await asyncio.to_thread(audio_locations.is_away, get_docs_dir() / row["document_id"]):
            return False  # not gone
        known = await self.db.execute_fetchall(
            "SELECT chunk_id FROM chunk_audio WHERE doc_id = ? AND engine_id = ? AND voice_id = ? "
            "AND status IN ('ready', 'degraded')", (row["document_id"], ENGINE_ID, row["voice_id"]),
        )
        return await asyncio.to_thread(
            _parts_missing, row["document_id"], row["voice_id"], {r["chunk_id"] for r in known}
        )

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    # -- state -------------------------------------------------------------

    async def row(self, doc_id: str) -> aiosqlite.Row | None:
        cur = await self.db.execute("SELECT * FROM recordings WHERE document_id = ?", (doc_id,))
        return await cur.fetchone()

    def describe(self, row: aiosqlite.Row) -> dict[str, Any]:
        doc_id = row["document_id"]
        running = self._progress.get(doc_id, {})
        if row["error"]:
            status = "failed"
        elif not row["heard"]:
            status = "listening" if self._listening and self._listening[0] == doc_id else "waiting"
        else:
            status = "ready" if row["fitted"] else "matching"
        files = json.loads(row["files_json"])
        stated_s = 0.0 if any(f.get("estimated") for f in files) else sum(f["duration_s"] for f in files)
        # Much less sound than the files say: one of them breaks off.
        short = bool(row["heard"]) and row["duration_s"] < 0.9 * stated_s and stated_s - row["duration_s"] > 20
        return {
            "stated_s": stated_s if short else None,
            "document_id": doc_id, "voice_id": row["voice_id"], "narrator": row["narrator"] or None,
            "status": status, "stage": running.get("stage"), "pct": running.get("pct"), "error": row["error"],
            "duration_s": row["duration_s"], "files": len(files),
            "own_text": bool(row["own_text"]), "used": bool(row["used"]), "match": json.loads(row["match_json"]) if row["match_json"] else None,
        }

    async def state(self, doc_id: str) -> dict[str, Any] | None:
        row = await self.row(doc_id)
        return self.describe(row) if row is not None else None

    async def states(self) -> list[dict[str, Any]]:
        rows = await self.db.execute_fetchall(
            "SELECT r.* FROM recordings r JOIN documents d ON d.id = r.document_id WHERE d.deleted_at IS NULL"
        )
        return [self.describe(r) for r in rows]

    async def _publish(self, doc_id: str, *, parts_changed: bool = False, voice_changed: bool = False) -> None:
        data = {
            "doc_id": doc_id, "recording": await self.state(doc_id), "parts_changed": parts_changed,
            "voice_changed": voice_changed,
        }
        for topic in (GLOBAL_TOPIC, f"doc:{doc_id}", REMOTE_TOPIC):
            await self.bus.publish(topic, "recording.changed", data)

    async def _report(self, doc_id: str, stage: str, pct: float) -> None:
        new = {"stage": stage, "pct": round(min(100.0, pct), 1)}
        if self._progress.get(doc_id) != new:
            self._progress[doc_id] = new
            await self._publish(doc_id)

    # -- changes -----------------------------------------------------------

    @asynccontextmanager
    async def _hold(self, *doc_ids: str, fitting: bool = True) -> AsyncIterator[None]:
        """Stops what is being done for these books' recordings, and starts
        nothing for them until the end of it. `fitting=False`: only the listening."""
        self._held.update(doc_ids)
        try:
            for doc_id in doc_ids:
                await self._interrupt(doc_id, fitting=fitting)
            yield
        finally:
            self._held.subtract(doc_ids)
            self._held += Counter()  # without those at 0
            for doc_id in doc_ids:
                self._go_on(doc_id)

    async def add(self, files: list[tuple[Path, AudioFile]], doc_id: str | None, title: str, author: str) -> str:
        """Takes the files (in order; they are moved) as the recording of a
        book, or as a book of their own. Returns the book's id. A recording the
        book had is deleted once the new one is in its place."""
        own = doc_id is None
        doc_id = doc_id or f"doc-{uuid.uuid4().hex[:12]}"
        doc_dir = get_docs_dir() / doc_id
        infos = [f for _, f in files]
        voice_id = f"rec-{uuid.uuid4().hex[:8]}"
        stored = [{"stored": _stored_name(i, p), **f.as_json()} for i, (p, f) in enumerate(files)]
        async with self._changing, self._hold(doc_id):
            old = await self.row(doc_id)
            if old is not None and old["own_text"] and not await self._has_text(doc_id):
                raise NotPossible("This book has no text yet. Add the other audiobook as a book of its own.")
            had = old is not None and await self._to_own_voice(doc_id)
            swapped = False
            try:
                await asyncio.to_thread(_store_files, doc_dir / f"{FOLDER}-{voice_id}{_NEW}", [p for p, _ in files])
                async with self.db.transaction() as tx:
                    if own:
                        await documents.insert_document(tx, doc_id, title=title, filename=f"{title}.md")
                        await tx.execute(
                            "UPDATE documents SET engine_id = ?, voice_id = ?, author = ?, status = 'extracting', "
                            "extract_stage = 'listening' WHERE id = ?",
                            (ENGINE_ID, voice_id, author or None, doc_id),
                        )
                    await self._forget_tx(tx, doc_id)
                    await tx.execute(
                        "INSERT INTO recordings (document_id, voice_id, title, author, narrator, duration_s, files_json, "
                        "own_text, used, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (
                            doc_id, voice_id, title, author, next((f.narrator for f in infos if f.narrator), ""),
                            sum(f.duration_s for f in infos), json.dumps(stored, ensure_ascii=False), int(own), int(own),
                            documents.now_iso(),
                        ),
                    )
                    # Last: a crash before the commit is put right by `_settle_folders`.
                    await mixed_voices.to_the_end(_swap_in, doc_dir, voice_id)
                    swapped = True
            except BaseException:
                await mixed_voices.to_the_end(_swap_back, doc_dir, voice_id, swapped)
                if own:
                    await asyncio.to_thread(shutil.rmtree, doc_dir, True)
                elif old is not None and had:
                    await self._give_voice(doc_id, (ENGINE_ID, old["voice_id"]))
                raise
            await asyncio.to_thread(shutil.rmtree, doc_dir / f"{FOLDER}-{voice_id}{_OLD}", True)
            if old is not None:
                await self._forget_audio(doc_id, old["voice_id"])
        await self._publish(doc_id, parts_changed=old is not None, voice_changed=old is not None)
        return doc_id

    async def remove(self, doc_id: str) -> bool:
        """Takes the recording off the book, files and all. The book goes back
        to Kotoba's own voice. Whether there was one."""
        async with self._changing, self._hold(doc_id):
            return await self._remove(doc_id)

    async def _remove(self, doc_id: str) -> bool:
        """Only while the book is held."""
        row = await self.row(doc_id)
        if row is None:
            return False
        await self._to_own_voice(doc_id)
        async with self.db.transaction() as tx:
            await self._forget_tx(tx, doc_id)
            await _without_text_tx(tx, doc_id)
        await self._forget_audio(doc_id, row["voice_id"])
        await asyncio.to_thread(shutil.rmtree, get_docs_dir() / doc_id / FOLDER, True)
        await self._publish(doc_id, parts_changed=True, voice_changed=True)
        return True

    async def _has_text(self, doc_id: str) -> bool:
        cur = await self.db.execute("SELECT total_words FROM documents WHERE id = ?", (doc_id,))
        doc = await cur.fetchone()
        return doc is not None and doc["total_words"] is not None

    async def _forget_tx(self, tx: Transaction, doc_id: str) -> None:
        await tx.execute("DELETE FROM recordings WHERE document_id = ?", (doc_id,))
        await tx.execute("DELETE FROM chunk_audio WHERE doc_id = ? AND engine_id = ?", (doc_id, ENGINE_ID))

    async def _forget_audio(self, doc_id: str, voice_id: str) -> None:
        await asyncio.to_thread(audio_store.remove_tree, get_docs_dir() / doc_id / "audio" / ENGINE_ID, True)
        await asyncio.to_thread(voice_levels.forget, ENGINE_ID, voice_id)
        self._heard_s.pop(doc_id, None)
        self._text_tries.pop(doc_id, None)

    async def move(self, doc_id: str, to: str | None, *, replace: bool = False) -> str:
        """Gives the recording to another book, or (None) makes it one of its
        own. What was heard goes along. Returns the book that has it now.
        `replace`: also when that book has a recording, which is deleted."""
        own = to is None
        new = to or f"doc-{uuid.uuid4().hex[:12]}"
        async with self._changing:
            row = await self.row(doc_id)
            if row is None:
                raise NotPossible("This book has no recording.")
            if to == doc_id or (own and row["own_text"]):
                return doc_id
            if not replace and await self.row(new) is not None:
                raise HasOne("That book already has an audiobook. Remove that one first, or replace it.")
            async with self._hold(doc_id, new):
                await self._remove(new)
                await self._to_own_voice(doc_id)
                old_folder, new_folder = (get_docs_dir() / d / FOLDER for d in (doc_id, new))
                voice_id = f"rec-{uuid.uuid4().hex[:8]}"
                moved = False
                # Until both agree, for `_settle_folders`: whose the folder is.
                note = {"from": [doc_id, row["voice_id"]], "to": [new, voice_id]}
                await asyncio.to_thread(write_atomic, old_folder / MOVING, json.dumps(note))
                try:
                    async with self.db.transaction() as tx:
                        if own:
                            await documents.insert_document(tx, new, title=row["title"], filename=f"{row['title']}.md")
                            await tx.execute(
                                "UPDATE documents SET engine_id = ?, voice_id = ?, author = ?, status = 'extracting', "
                                "extract_stage = 'listening' WHERE id = ?",
                                (ENGINE_ID, voice_id, row["author"] or None, new),
                            )
                        await tx.execute(
                            "UPDATE recordings SET document_id = ?, voice_id = ?, own_text = ?, used = ?, text_s = 0, "
                            "fitted = 0, error = NULL, match_json = NULL WHERE document_id = ?",
                            (new, voice_id, int(own), int(own), doc_id),
                        )
                        await tx.execute("DELETE FROM chunk_audio WHERE doc_id = ? AND engine_id = ?", (doc_id, ENGINE_ID))
                        await _without_text_tx(tx, doc_id)
                        if own:
                            # What is good enough to find sentences with isn't
                            # to read, and it was heard in the language of the
                            # other book: once more, with the larger model.
                            await tx.execute("UPDATE recordings SET heard = 0 WHERE document_id = ?", (new,))
                        await mixed_voices.to_the_end(_move_folder, old_folder, new_folder)
                        moved = True
                except BaseException:
                    if moved:
                        await mixed_voices.to_the_end(_move_folder, new_folder, old_folder)
                    await asyncio.to_thread((old_folder / MOVING).unlink, missing_ok=True)
                    raise
                if own:
                    await asyncio.to_thread(_forget_heard, new_folder)
                await asyncio.to_thread((new_folder / MOVING).unlink, missing_ok=True)
                await self._forget_audio(doc_id, row["voice_id"])
        await self._publish(doc_id, parts_changed=True, voice_changed=True)
        await self._publish(new)
        return new

    async def again(self, doc_id: str) -> None:
        """After it failed: goes on where it was. In another language than the
        book has now, it is listened to again."""
        from app.services.recordings import hear

        row = await self.row(doc_id)
        if row is not None and row["error"] and not row["own_text"]:
            cur = await self.db.execute(
                "SELECT COALESCE(language_override, language) AS language FROM documents WHERE id = ?", (doc_id,)
            )
            doc = await cur.fetchone()
            language = _whisper_language(doc["language"]) if doc is not None else None
            # Not what the row says: it can have failed before all was heard.
            heard = await asyncio.to_thread(hear.load_heard, get_docs_dir() / doc_id / FOLDER)
            if language is not None and any(line["language"] != language for line in heard):
                async with self._changing, self._hold(doc_id):
                    await self._set(row, heard=0, match_json=None)
                    await asyncio.to_thread(_forget_heard, get_docs_dir() / doc_id / FOLDER)
                    self._heard_s.pop(doc_id, None)
        async with self.db.transaction() as tx:
            # An own text is written once more: it can be that what failed.
            await tx.execute(
                "UPDATE recordings SET error = NULL, text_s = CASE WHEN fitted THEN text_s ELSE 0 END WHERE document_id = ?",
                (doc_id,),
            )
            await tx.execute(
                "UPDATE documents SET status = 'extracting', extract_stage = 'listening', error = NULL "
                "WHERE id = ? AND status = 'failed' AND total_words IS NULL "
                "AND EXISTS (SELECT 1 FROM recordings WHERE document_id = ?1 AND own_text = 1)",
                (doc_id,),
            )
        self._text_tries.pop(doc_id, None)
        await self._publish(doc_id)
        self._go_on(doc_id)

    def text_changed(self, doc_id: str) -> None:
        """The book's parts are others, or are pronounced differently."""
        self._go_on(doc_id)

    def drive_is_back(self, doc_ids: set[str]) -> None:
        self.without_drive -= doc_ids
        for doc_id in doc_ids:
            self._go_on(doc_id)

    def _go_on(self, doc_id: str) -> None:
        self._to_fit[doc_id] = None
        self._wake_fit.set()
        self._wake.set()

    async def _interrupt(self, doc_id: str, *, fitting: bool) -> None:
        self._to_fit.pop(doc_id, None)
        for running in (self._listening, self._fitting if fitting else None):
            if running is not None and running[0] == doc_id:
                running[1].cancel()
                await asyncio.gather(running[1], return_exceptions=True)
        self._progress.pop(doc_id, None)

    async def _set(self, row: aiosqlite.Row, **values: Any) -> None:
        """Of this recording only: the book can have another one by now."""
        names = ", ".join(f"{k} = ?" for k in values)
        async with self.db.transaction() as tx:
            await tx.execute(
                f"UPDATE recordings SET {names} WHERE document_id = ? AND voice_id = ?",
                (*values.values(), row["document_id"], row["voice_id"]),
            )

    # -- listening ---------------------------------------------------------

    async def _listen_loop(self) -> None:
        await later_packages.wait()
        while True:
            await self._wake.wait()
            self._wake.clear()
            while (row := await self._next()) is not None:
                doc_id = row["document_id"]
                # It can have got another recording while the next was looked for.
                now = await self.row(doc_id)
                if now is None or now["voice_id"] != row["voice_id"] or doc_id in self._held:
                    continue
                task = asyncio.create_task(self._listen(row))
                self._listening = (doc_id, task)
                await self._run(task, row, "listening to")
                self._listening = None
                self._progress.pop(doc_id, None)
                self._go_on(doc_id)
                await self._publish(doc_id)

    async def _run(self, task: asyncio.Task[None], row: aiosqlite.Row, doing: str) -> None:
        """Waits for a job, and notes with the book why it failed."""
        try:
            await asyncio.wait([task])
        except asyncio.CancelledError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
        if task.cancelled() or (exc := task.exception()) is None:
            return
        _log.warning("%s the recording of %s failed", doing, row["document_id"], exc_info=exc)
        await self._fail(row, disk_space.describe(kind="full") if disk_space.is_disk_full(exc) else str(exc) or type(exc).__name__)

    async def _fail(self, row: aiosqlite.Row, error: str) -> None:
        doc_id = row["document_id"]
        async with self.db.transaction() as tx:
            cur = await tx.execute(
                "UPDATE recordings SET error = ? WHERE document_id = ? AND voice_id = ?", (error, doc_id, row["voice_id"])
            )
            if not cur.rowcount:
                return  # removed or replaced meanwhile
            # A book without any text yet has nothing else to show.
            cur = await tx.execute(
                "UPDATE documents SET status = 'failed', error = ?, extract_stage = NULL, extract_pct = NULL "
                "WHERE id = ? AND status = 'extracting' AND extract_stage = 'listening'",
                (error, doc_id),
            )
        if cur.rowcount:
            for topic in (f"doc:{doc_id}", GLOBAL_TOPIC):
                await self.bus.publish(topic, "extract.failed", {"doc_id": doc_id, "error": error})
        self._progress.pop(doc_id, None)
        await self._publish(doc_id)

    async def _next(self) -> aiosqlite.Row | None:
        """What to listen to now: first the opening of each, then the rest of
        the book that was read last. Asked again after every stretch."""
        rows = await self.db.execute_fetchall(
            "SELECT r.*, COALESCE(d.language_override, d.language) AS book_language FROM recordings r "
            "JOIN documents d ON d.id = r.document_id "
            "WHERE r.heard = 0 AND r.error IS NULL AND d.deleted_at IS NULL "
            "ORDER BY d.last_active_at DESC NULLS LAST, r.created_at"
        )
        rows = [r for r in rows if r["document_id"] not in self._held]
        openings = [r for r in rows if await self._heard_so_far(r["document_id"]) < OPENING_S]
        return min(openings, key=lambda r: r["created_at"]) if openings else next(iter(rows), None)

    async def _heard_so_far(self, doc_id: str) -> float:
        from app.services.recordings import hear

        if doc_id not in self._heard_s:
            before = await asyncio.to_thread(hear.load_heard, get_docs_dir() / doc_id / FOLDER)
            self._heard_s[doc_id] = before[-1]["to"] if before else 0.0
        return self._heard_s[doc_id]

    async def _listen(self, row: aiosqlite.Row) -> None:
        from app.services.recordings import hear, work

        doc_id = row["document_id"]
        model = assets.WRITER if row["own_text"] else assets.LISTENER
        await self.app.state.editions.need(model, lambda pct: self._report(doc_id, "downloading", pct))
        folder = get_docs_dir() / doc_id / FOLDER
        files = json.loads(row["files_json"])
        total = row["duration_s"] or 1.0
        cut_s = await self._heard_so_far(doc_id)  # what was heard at the last pass of the cutting
        await self._report(doc_id, "listening", 100 * cut_s / total)

        async def on_event(_stage: str, heard_s: float) -> None:
            nonlocal cut_s
            cur = await self.db.execute("SELECT deleted_at FROM documents WHERE id = ?", (doc_id,))
            doc = await cur.fetchone()
            if doc is None or doc["deleted_at"] is not None:
                raise _Gone
            self._heard_s[doc_id] = heard_s
            await self._report(doc_id, "listening", 100 * heard_s / total)
            write = row["own_text"] and any(cut_s < at <= heard_s for at in TEXT_AT_S)
            if write or heard_s <= OFTEN_UNTIL_S or heard_s >= MORE * cut_s:
                cut_s = heard_s
                self._to_fit[doc_id] = None
                self._wake_fit.set()
            if heard_s < total - 1:
                first = await self._next()
                if first is not None and first["document_id"] != doc_id:
                    raise _AnotherFirst

        try:
            done = await worker.run(
                work.listen, str(folder), [str(folder / ORIGINALS / f["stored"]) for f in files],
                [f["name"] for f in files], str(assets.folder(model)),
                None if row["own_text"] else _whisper_language(row["book_language"]), on_event=on_event,
            )
        except _Gone:
            return  # in the trash: it goes on when it is taken out again
        except _AnotherFirst:
            return  # it goes on from here when its turn comes
        if not any(line["words"] for line in await asyncio.to_thread(hear.load_heard, folder)):
            raise NotPossible("Nobody is heard speaking in this recording.")
        await self._set(row, heard=1, language=done["language"], duration_s=done["duration_s"])

    # -- cutting -----------------------------------------------------------

    async def _follow_extractions(self) -> None:
        sub = await self.bus.subscribe(GLOBAL_TOPIC)
        try:
            while True:
                event, data = await sub.queue.get()
                try:
                    if event == "doc.restored":
                        self._go_on(data["doc_id"])
                    elif event == "doc.deleted":
                        async with self._hold(data["doc_id"]):
                            pass  # stops at once; `_next` passes over what is in the trash
                    elif event in ("extract.done", "extract.failed"):
                        await self._text_read(data["doc_id"], data.get("error"))
                except Exception:
                    _log.warning("the recording of %s didn't follow its text", data.get("doc_id"), exc_info=True)
        finally:
            await self.bus.unsubscribe(GLOBAL_TOPIC, sub)

    async def _text_read(self, doc_id: str, error: str | None) -> None:
        """The book was read in, or couldn't be. A text that was to take the
        place of a shorter one is then still missing, though the book says ready."""
        row = await self.row(doc_id)
        if row is None:
            return
        if error is None:
            self._text_tries.pop(doc_id, None)
            if (row["error"] or "").startswith(TEXT_FAILED):
                await self._set(row, error=None)
        elif row["own_text"] and row["text_s"] > 0 and not row["fitted"] and not row["error"]:
            tries = self._text_tries[doc_id] = self._text_tries.get(doc_id, 0) + 1
            cur = await self.db.execute("SELECT status FROM documents WHERE id = ?", (doc_id,))
            doc = await cur.fetchone()
            if doc is None or doc["status"] != "ready" or tries >= TEXT_TRIES:
                self._text_tries.pop(doc_id, None)
                await self._fail(row, f"{TEXT_FAILED}: {error}")
                return
            await self._set(row, text_s=0)  # so it is written once more
        self._go_on(doc_id)

    async def _fit_loop(self) -> None:
        await later_packages.wait()
        while True:
            await self._wake_fit.wait()
            self._wake_fit.clear()
            while (doc_id := next((d for d in self._to_fit if d not in self._held), None)) is not None:
                del self._to_fit[doc_id]
                row = await self.row(doc_id)
                if row is None or doc_id in self._held:
                    continue  # what holds it asks for it again
                task = asyncio.create_task(self._fit(doc_id))
                self._fitting = (doc_id, task)
                await self._run(task, row, "cutting")
                self._fitting = None

    async def _fit(self, doc_id: str) -> None:
        from app.services.recordings import work

        cur = await self.db.execute(
            "SELECT r.*, d.status AS doc_status, d.total_words, d.extract_stage FROM recordings r "
            "JOIN documents d ON d.id = r.document_id WHERE r.document_id = ? AND d.deleted_at IS NULL",
            (doc_id,),
        )
        row = await cur.fetchone()
        if row is None or row["error"]:
            return
        if row["own_text"] and await self._write_text(row):
            return  # goes on when that was read in
        if row["doc_status"] != "ready":
            return  # `extract.done` brings it back here
        doc_dir = get_docs_dir() / doc_id
        if await self._waits_for_drive(doc_id):
            return
        folder = doc_dir / FOLDER
        files = json.loads(row["files_json"])
        # The text of an own book stops before what was heard last.
        complete = bool(row["heard"])
        if not complete and not await self._heard_so_far(doc_id):
            return
        if complete:
            await self._set(row, fitted=0)

        async def on_event(stage: str, pct: float) -> None:
            if complete:
                await self._report(doc_id, stage, pct)

        done = await worker.run(
            work.fit, str(doc_dir), str(folder), [str(folder / ORIGINALS / f["stored"]) for f in files],
            row["voice_id"], [tuple(c) for c in _chapters(files)], complete, bool(row["used"]),
            on_event=on_event,
        )
        # Little of it is the book, and little of the book is in it: a story out
        # of a collection is a good match too.
        match = done["match"]
        too_little = (
            complete and not row["own_text"] and not row["used"]
            and match["share_of_speech"] < SAME_BOOK and work.book_heard(match) < work.MUCH_OF_THE_BOOK
        )
        if done["other_book"] or too_little:
            await self._other_book(row, done["match"])
            return
        try:
            landed = await mixed_voices.finish(self._land(row, done, complete))
        except OSError:
            if await self._waits_for_drive(doc_id):
                return  # it was taken out just now
            raise
        if landed is None:
            return  # the text was replaced just now: `extract.done` comes next
        for part in landed:
            self.app.state.scheduler.forget_chunk(doc_id, part)
        # Its text can have been read in again meanwhile: then once more.
        values: dict[str, Any] = {"match_json": json.dumps(done["match"])}
        if complete:
            values["fitted"] = 1
        # First this: once it says ready it is the book's voice.
        used = await self._use(doc_id, done["match"], complete)
        await self._set(row, **values)
        if complete:
            self._progress.pop(doc_id, None)
            await asyncio.to_thread(work.remove_tracks, folder)
            await self._finished(doc_id)
        await self._publish(doc_id, parts_changed=bool(landed) or used, voice_changed=used)

    async def _waits_for_drive(self, doc_id: str) -> bool:
        """`drive_is_back` goes on with it."""
        self.without_drive.add(doc_id)  # before looking: it can come back right after
        if await asyncio.to_thread(audio_locations.is_away, get_docs_dir() / doc_id):
            return True
        self.without_drive.discard(doc_id)
        return False

    async def _land(self, row: aiosqlite.Row, done: dict[str, Any], complete: bool) -> list[str] | None:
        """The parts in place, and the rows that say so: never only one of the two."""
        doc_id, voice_id = row["document_id"], row["voice_id"]
        landed = await asyncio.to_thread(_land, doc_id, voice_id, done)
        if landed is not None:
            # At the end all of them: the app can have been killed in between before.
            every = [*done["placed"]["parts"], *done["placed"]["unread"]] if complete else landed
            await mixed_voices.settle_rows(self.db, doc_id, every, (ENGINE_ID, voice_id))
        return landed

    async def _other_book(self, row: aiosqlite.Row, match: dict[str, Any]) -> None:
        async with self._hold(row["document_id"], fitting=False):  # this is the fitting
            await self._set(row, match_json=json.dumps(match))
            await self._fail(row, (
                f"Only {round(100 * match['share_of_speech'])}% of what is read aloud is in this book's text. "
                "It is another book, or a very different edition."
            ))

    async def _finished(self, doc_id: str) -> None:
        """A downloaded book that got this voice is complete now."""
        cur = await self.db.execute("SELECT engine_id, audio_mode, prepared_at FROM documents WHERE id = ?", (doc_id,))
        doc = await cur.fetchone()
        if doc is not None and doc["engine_id"] == ENGINE_ID and doc["audio_mode"] == "full" and not doc["prepared_at"]:
            await generation.revoice(self.app, doc_id)

    # -- the book's voice --------------------------------------------------

    async def _use(self, doc_id: str, match: dict[str, Any], complete: bool) -> bool:
        """Makes the recording the book's voice, once the place the reader is
        at can be played. Whether it did."""
        row = await self.row(doc_id)
        if row is None or row["used"] or (not complete and match["share_of_speech"] < SURELY_SAME):
            return False
        cur = await self.db.execute(
            "SELECT engine_id, voice_id, position_sentence_id, audio_mode FROM documents WHERE id = ?", (doc_id,)
        )
        doc = await cur.fetchone()
        if doc is None:
            return False
        if not complete:
            until = await asyncio.to_thread(_playable_until, doc_id)
            at = await mixed_voices.chunks_of(doc_id)
            here = mixed_voices.index_of(at, None, doc["position_sentence_id"]) if doc["position_sentence_id"] else 0
            if here >= until:
                return False
        # In this order: stopped in between, it is done once more.
        await self._give_voice(doc_id, (ENGINE_ID, row["voice_id"]))
        await self._set(row, used=1)
        return True

    async def _is_voice(self, voice: tuple[str, str]) -> bool:
        """Whether there (still) is such a voice."""
        try:
            voices = await self.app.state.engines.voices(voice[0])
        except KeyError:
            return False
        # An engine that isn't running may not know its voices. What is in the
        # file can come from a backup: never more than a name.
        return any(v["id"] == voice[1] for v in voices) or (not voices and re.fullmatch(r"\w[\w.+-]*", voice[1]) is not None)

    async def _to_own_voice(self, doc_id: str) -> bool:
        """Back to the voice the book had, or the usual one. Whether the recording was its voice."""
        cur = await self.db.execute(
            "SELECT d.engine_id, s.default_engine_id, s.default_voice_id FROM documents d LEFT JOIN settings s ON s.id = 1 "
            "WHERE d.id = ?", (doc_id,)
        )
        row = await cur.fetchone()
        if row is not None and row["engine_id"] == ENGINE_ID:
            own = (row["default_engine_id"] or "kokoro", row["default_voice_id"] or "af_heart")
            before = await asyncio.to_thread(voice_before, get_docs_dir() / doc_id)
            if before is not None and await self._is_voice(before):
                own = before
            await self._give_voice(doc_id, own)
            return True
        return False

    async def _give_voice(self, doc_id: str, voice: tuple[str, str]) -> None:
        find = "SELECT engine_id, voice_id, position_sentence_id, audio_mode FROM documents WHERE id = ?"
        async with mixed_voices.lock(self.app):
            doc = await (await self.db.execute(find, (doc_id,))).fetchone()
            if doc is None:
                return
            old = (doc["engine_id"], doc["voice_id"])
            if all(old) and old != voice:
                await mixed_voices.change_voice(
                    self.app, doc_id, old, voice, chunk_id=None, sentence_id=doc["position_sentence_id"]
                )
                if voice[0] == ENGINE_ID:
                    await asyncio.to_thread(remember_voice, get_docs_dir() / doc_id, old)
            async with self.db.transaction() as tx:
                await tx.execute("UPDATE documents SET engine_id = ?, voice_id = ? WHERE id = ?", (*voice, doc_id))
                if doc["audio_mode"] == "full":
                    await generation.dequeue_tx(tx, doc_id, keep_mode=voice[0] == ENGINE_ID)
                    await tx.execute("UPDATE documents SET prepared_at = NULL WHERE id = ?", (doc_id,))
        self.app.state.scheduler.retarget(doc_id)
        if doc["audio_mode"] == "full":
            await generation.refresh_and_publish(self.app)

    # -- a book of its own -------------------------------------------------

    async def _write_text(self, row: aiosqlite.Row) -> bool:
        """Writes the book's text from what was heard, when there is enough
        more than last time. Whether it is being read in now."""
        doc_id = row["document_id"]
        heard_s = row["duration_s"] if row["heard"] else await self._heard_so_far(doc_id)
        waiting = row["doc_status"] == "extracting" and row["extract_stage"] == "listening"
        if not waiting and row["doc_status"] != "ready":
            return True
        whole = bool(row["heard"])
        if whole:
            heard_s += 1  # so the last of it is written once more, and only once
        if row["text_s"] >= heard_s > 0:
            return False
        if not whole and not any(row["text_s"] < at <= heard_s for at in TEXT_AT_S):
            return waiting
        doc_dir = get_docs_dir() / doc_id
        cur = await self.db.execute("SELECT title FROM documents WHERE id = ?", (doc_id,))
        doc = await cur.fetchone()
        if doc is None:
            return True
        words = await asyncio.to_thread(_write_source, doc_dir, row, heard_s, whole)
        if words == 0:
            return True
        await self._set(row, text_s=heard_s)
        source = doc_dir / "source.md"
        if waiting:
            async with self.db.transaction() as tx:
                await tx.execute(
                    "UPDATE documents SET status = 'uploaded', extract_stage = NULL WHERE id = ?", (doc_id,)
                )
            documents.start_first_extraction(self.app, doc_id, source, doc["title"])
        else:
            try:
                await documents.start_reextract(self.app, doc_id, source, doc["title"], quietly=True)
            except documents.AlreadyExtracting:
                await self._set(row, text_s=row["text_s"])  # `extract.done` brings it back here
        return True


class _Gone(Exception):
    pass


class _AnotherFirst(Exception):
    pass


async def _without_text_tx(tx: Transaction, doc_id: str) -> None:
    """A book whose text was still to come from the recording that it loses."""
    await tx.execute(
        "UPDATE documents SET status = 'failed', extract_stage = NULL, error = 'Its audiobook was taken away before "
        "it had a text.' WHERE id = ? AND status = 'extracting' AND extract_stage = 'listening' AND total_words IS NULL",
        (doc_id,),
    )


def _chapters(files: list[dict[str, Any]]) -> list[tuple[int, float, str]]:
    known = AudioFile.__dataclass_fields__
    return chapters_of([
        AudioFile(**{**{k: v for k, v in f.items() if k in known}, "chapters": [tuple(c) for c in f["chapters"]]})
        for f in files
    ])


def _write_source(doc_dir: Path, row: aiosqlite.Row, heard_s: float, whole: bool) -> int:
    from app.services.recordings import hear, transcript_book

    folder = doc_dir / FOLDER
    heard = [line for line in hear.load_heard(folder) if line["to"] <= heard_s + 0.01]
    if not heard:
        return 0
    starts = hear.load_starts(folder)
    chapters = [
        (starts[i] / hear.FRAMES_PER_S + at, title)
        for i, at, title in _chapters(json.loads(row["files_json"])) if i < len(starts)
    ]
    text, words = transcript_book.markdown(
        [w for line in heard for w in line["words"]], chapters, title=row["title"], author=row["author"],
        language=heard[0]["language"], heard_s=heard[-1]["to"], complete=whole,
    )
    if words:
        write_atomic(doc_dir / "source.md", text)
    return words


def _stored_name(i: int, path: Path) -> str:
    return f"{i:04d}{path.suffix.lower()}"


def _store_files(folder: Path, files: list[Path]) -> None:
    originals = folder / ORIGINALS
    originals.mkdir(parents=True)
    for i, path in enumerate(files):
        shutil.move(path, originals / _stored_name(i, path))


def _swap_in(doc_dir: Path, voice_id: str) -> None:
    folder = doc_dir / FOLDER
    if folder.exists():
        folder.rename(doc_dir / f"{FOLDER}-{voice_id}{_OLD}")
    (doc_dir / f"{FOLDER}-{voice_id}{_NEW}").rename(folder)


def _swap_back(doc_dir: Path, voice_id: str, swapped: bool) -> None:
    """As it was before `_swap_in`, however far that came; the new files go.
    `swapped`: it was done, also when there was nothing to put aside."""
    folder, old, new = doc_dir / FOLDER, doc_dir / f"{FOLDER}-{voice_id}{_OLD}", doc_dir / f"{FOLDER}-{voice_id}{_NEW}"
    if swapped or (old.exists() and not new.exists()):
        shutil.rmtree(folder, ignore_errors=True)
    if old.exists():
        old.rename(folder)
    shutil.rmtree(new, ignore_errors=True)


def _settle_folders(voices: dict[str, str]) -> None:
    """The app was closed right while a recording took the place of another:
    the rows say whether it did. Or while it went to another book."""
    for note in get_docs_dir().glob(f"*/{FOLDER}/{MOVING}"):
        try:
            sides = json.loads(note.read_text(encoding="utf-8"))
            for doc_id, voice_id in (sides["from"], sides["to"]):
                if voices.get(doc_id) == voice_id and doc_id != note.parent.parent.name:
                    _move_folder(note.parent, get_docs_dir() / doc_id / FOLDER)
                    note = get_docs_dir() / doc_id / FOLDER / MOVING
                    break
            note.unlink(missing_ok=True)
        except (OSError, ValueError, KeyError, TypeError):
            _log.warning("couldn't settle %s", note, exc_info=True)
    for path in get_docs_dir().glob(f"*/{FOLDER}-*.tmp"):
        doc_dir = path.parent
        voice_id = path.name.removeprefix(f"{FOLDER}-").removesuffix(_OLD).removesuffix(_NEW)
        try:
            if path.name.endswith(_OLD) and voices.get(doc_dir.name, voice_id) != voice_id:
                _swap_back(doc_dir, voice_id, False)
            else:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            _log.warning("couldn't put %s back", path, exc_info=True)


def _move_folder(old: Path, new: Path) -> None:
    new.parent.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(new, ignore_errors=True)
    old.rename(new)
    # Of the other book.
    (new / PLACED).unlink(missing_ok=True)
    (new / BEFORE).unlink(missing_ok=True)


def _forget_heard(folder: Path) -> None:
    """So that all of it is listened to again."""
    from app.services.recordings import hear, work

    for name in hear.NAMES:
        (folder / name).unlink(missing_ok=True)
        (folder / f"{name}{hear.UNFINISHED}").unlink(missing_ok=True)
    work.remove_tracks(folder)


def _whisper_language(tag: str | None) -> str | None:
    """The book's language, as the recognizer calls it; None: it finds out."""
    from faster_whisper.tokenizer import _LANGUAGE_CODES

    code = (tag or "").split("-")[0].lower()
    code = {"nb": "no", "fil": "tl"}.get(code, code)
    return code if code in _LANGUAGE_CODES else None


def _audio_dir(doc_id: str, voice_id: str) -> Path:
    return audio_store.chunk_audio_dir(doc_id, ENGINE_ID, voice_id, audio_store.BASE_SPEED)


def _parts_missing(doc_id: str, voice_id: str, known: set[str]) -> bool:
    """`known`: the parts there is a row for."""
    try:
        ids = {c["id"] for c in chunk_store.load_chunks_sync(doc_id)}
    except (OSError, ValueError):
        return False  # no text yet
    try:
        if not (get_docs_dir() / doc_id / FOLDER / PLACED).exists():
            return True
        return not ids <= known & {p.stem for p in _audio_dir(doc_id, voice_id).glob("*.opus")}
    except OSError:
        return True


def _playable_until(doc_id: str) -> int:
    """How many parts from the start can be played, or are left out."""
    try:
        return int(json.loads((get_docs_dir() / doc_id / FOLDER / PLACED).read_text(encoding="utf-8"))["until"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def _put(made: Path, at: Path) -> None:
    """Moves a file, also to another drive."""
    try:
        made.replace(at)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        tmp = at.with_name(f"{at.name}.tmp")
        try:
            shutil.copyfile(made, tmp)
            tmp.replace(at)
        finally:
            tmp.unlink(missing_ok=True)
        made.unlink(missing_ok=True)


def _land(doc_id: str, voice_id: str, done: dict[str, Any]) -> list[str] | None:
    """Puts the parts that were cut in place. None: for a text the book doesn't
    have any more."""
    from app.services.recordings.work import CUT

    doc_dir = get_docs_dir() / doc_id
    folder, target = doc_dir / FOLDER, _audio_dir(doc_id, voice_id)
    placed = done["placed"]
    with audio_store.AUDIO_DELETE_LOCK:
        now = {c["id"]: c.get("text_hash") for c in chunk_store.load_chunks_sync(doc_id)}
        wanted = {**{i: p[2] for i, p in placed["parts"].items()}, **placed["unread"]}
        if any(now.get(i, "") != h for i, h in wanted.items()):
            return None
        audio_locations.ensure(doc_dir)
        target.mkdir(parents=True, exist_ok=True)
        derived = audio_store._index_derived(p.name for p in target.iterdir())
        for part in done["parts"]:
            audio_store._unlink_derived(target / f"{part}.opus", derived.get(part, ()))
            for ext in ("opus", "json"):
                _put(folder / CUT / f"{part}.{ext}", target / f"{part}.{ext}")
        write_atomic(folder / PLACED, json.dumps(placed, separators=(",", ":")))
    shutil.rmtree(folder / CUT, ignore_errors=True)
    return done["parts"]


