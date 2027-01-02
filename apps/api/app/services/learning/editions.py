"""Learning editions: keeps every book's reference text made and up to date.

One job at a time, in the order asked for. A job is a row of
`book_references` that is `waiting`; it downloads the model it needs first
(`assets.py`), then matches the two editions or translates the book. Nothing
is lost when the app stops: rows still `waiting` or `running` go again at
startup, and a translation continues where it was. When either book's text
is extracted again its matches are made again.

What the other edition doesn't have (a preface, a poem left out) is then
translated, once nothing is waiting: by itself when the translator is there,
else when the user asks (`translate_gaps`). The book stays `ready` meanwhile.

Progress goes out as `reference.changed` on the global topic and the book's.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

import aiosqlite

from app.config import get_data_dir, get_docs_dir
from app.db import Database
from app.services import doc_language, later_packages
from app.services.documents import now_iso
from app.services.events import GLOBAL_TOPIC, REMOTE_TOPIC, EventBus
from app.services.learning import assets, reference, translate, worker

_log = logging.getLogger(__name__)

# How often the reader gets the sentences translated since the last time.
TRANSLATION_WRITE_S = 15.0

# Under this share of matches it isn't the same book (`SAME_BOOK` in the web
# app): nothing is translated until the user asks.
SAME_BOOK = 0.45

# The time left is told by the last so many reports (a batch of 8
# sentences each): enough to even out long and short sentences.
PACE_REPORTS = 240


class Pace:
    """How long the rest takes, by how fast it went lately."""

    def __init__(self) -> None:
        self._seen: deque[tuple[float, int]] = deque(maxlen=PACE_REPORTS)

    def left(self, done: int, total: int, now: float) -> float | None:
        """Seconds; None until there is something to go by. The first report
        comes before the model is loaded, so that one doesn't count."""
        if not self._seen:
            self._seen.append((now, -1))
            return None
        if self._seen[0][1] < 0:
            self._seen.clear()
        self._seen.append((now, done))
        since, before = self._seen[0]
        if done <= before or now <= since:
            return None
        return round((total - done) * (now - since) / (done - before))


class LearningEditions:
    def __init__(self, db: Database, bus: EventBus) -> None:
        self.db = db
        self.bus = bus
        self._wake = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self._current: tuple[str, asyncio.Task] | None = None
        # Books whose gaps are to be translated, in order, and what went wrong.
        self._gaps: dict[str, None] = {}
        self._gap_error: dict[str, str] = {}
        # The running job's `{"stage", "pct"}`, and of a translation also
        # `{"done", "total", "eta_s"}` (sentences, seconds left).
        self._progress: dict[str, Any] = {}
        # Models being downloaded on their own (Settings), and how far.
        self._downloads: dict[str, asyncio.Task] = {}
        self._download_pct: dict[str, float] = {}
        self._download_error: dict[str, str] = {}

    async def start(self) -> None:
        async with self.db.transaction() as tx:
            await tx.execute("UPDATE book_references SET status = 'waiting' WHERE status = 'running'")
        # Kotoba can be killed between a book's new language and `language_changed`.
        others = await self.db.execute_fetchall(
            "SELECT DISTINCT reference_document_id FROM book_references WHERE reference_document_id IS NOT NULL"
        )
        for other in others:
            await self.language_changed(other["reference_document_id"])
        await self._queue_gaps()
        self._tasks = [asyncio.create_task(self._loop()), asyncio.create_task(self._follow_extractions())]
        self._wake.set()

    async def stop(self) -> None:
        tasks = [*self._tasks, *self._downloads.values()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # -- state -------------------------------------------------------------

    async def _row(self, doc_id: str) -> aiosqlite.Row | None:
        cur = await self.db.execute(
            "SELECT r.*, d.title AS reference_title FROM book_references r "
            "LEFT JOIN documents d ON d.id = r.reference_document_id WHERE r.document_id = ?",
            (doc_id,),
        )
        return await cur.fetchone()

    def _state(self, row: aiosqlite.Row) -> dict[str, Any]:
        running = self._current is not None and self._current[0] == row["document_id"]
        return {
            "document_id": row["document_id"],
            "kind": "edition" if row["reference_document_id"] else "translation",
            "reference_document_id": row["reference_document_id"],
            "reference_title": row["reference_title"],
            "language": row["language"],
            "status": row["status"],
            "stage": self._progress.get("stage") if running else None,
            "pct": self._progress.get("pct") if running else None,
            "done": self._progress.get("done") if running else None,
            "total": self._progress.get("total") if running else None,
            "eta_s": self._progress.get("eta_s") if running else None,
            "error": row["error"] or self._gap_error.get(row["document_id"]),
            "covered": row["covered"],
        }

    async def state(self, doc_id: str) -> dict[str, Any] | None:
        row = await self._row(doc_id)
        return self._state(row) if row is not None else None

    async def states(self) -> list[dict[str, Any]]:
        rows = await self.db.execute_fetchall(
            "SELECT r.*, d.title AS reference_title FROM book_references r "
            "LEFT JOIN documents d ON d.id = r.reference_document_id"
        )
        return [self._state(r) for r in rows]

    async def _publish(self, doc_id: str, *, text_changed: bool = False) -> None:
        data = {"doc_id": doc_id, "reference": await self.state(doc_id), "text_changed": text_changed}
        await self.bus.publish(GLOBAL_TOPIC, "reference.changed", data)
        await self.bus.publish(f"doc:{doc_id}", "reference.changed", data)
        await self.bus.publish(REMOTE_TOPIC, "reference.changed", data)

    # -- changes -----------------------------------------------------------

    async def set(self, doc_id: str, *, reference_document_id: str | None, language: str) -> None:
        """Gives a book its reference: another book, or (None) a machine
        translation into `language`. Replaces the one it had."""
        now = now_iso()
        await self._interrupt(doc_id)
        async with self.db.transaction() as tx:
            await tx.execute(
                "INSERT OR REPLACE INTO book_references "
                "(document_id, reference_document_id, language, status, created_at, updated_at) "
                "VALUES (?, ?, ?, 'waiting', ?, ?)",
                (doc_id, reference_document_id, language, now, now),
            )
        await asyncio.to_thread((get_docs_dir() / doc_id / reference.FILE).unlink, missing_ok=True)
        await self._publish(doc_id, text_changed=True)
        self._wake.set()

    async def remove(self, doc_id: str) -> None:
        await self._interrupt(doc_id)
        async with self.db.transaction() as tx:
            await tx.execute("DELETE FROM book_references WHERE document_id = ?", (doc_id,))
        await asyncio.to_thread((get_docs_dir() / doc_id / reference.FILE).unlink, missing_ok=True)
        await self._publish(doc_id, text_changed=True)

    async def again(self, doc_id: str) -> None:
        """Matches (or goes on translating) once more."""
        await self._interrupt(doc_id)
        async with self.db.transaction() as tx:
            await tx.execute(
                "UPDATE book_references SET status = 'waiting', error = NULL, updated_at = ? WHERE document_id = ?",
                (now_iso(), doc_id),
            )
        await self._publish(doc_id)
        self._wake.set()

    async def language_changed(self, doc_id: str) -> None:
        """A book has another language now (the user corrected it, or it was
        read again): so do the translations it is the other edition for."""
        rows = list(await self.db.execute_fetchall("SELECT * FROM documents WHERE id = ?", (doc_id,)))
        language = language_of(rows[0]) if rows else None
        if language is None:
            return
        async with self.db.transaction() as tx:
            cur = await tx.execute(
                # Waiting at once: after a kill before `again` nothing else would tell.
                "UPDATE book_references SET language = ?, status = 'waiting', error = NULL, updated_at = ? "
                "WHERE reference_document_id = ? AND language != ? RETURNING document_id",
                (language, now_iso(), doc_id, language),
            )
            changed = [r["document_id"] for r in await cur.fetchall()]
        for pair in changed:
            await self.again(pair)

    async def restored(self, doc_id: str) -> None:
        """A book is back from the Trash, where its turn was passed over."""
        await self._queue_gaps(doc_id)
        self._wake.set()

    async def set_chapters(self, doc_id: str, changes: dict[str, list[str] | None]) -> None:
        """Which reference chapters a chapter goes with, by hand (None: back
        to automatic), then matches again."""
        async with self.db.transaction() as tx:
            cur = await tx.execute("SELECT chapters_json FROM book_references WHERE document_id = ?", (doc_id,))
            if (row := await cur.fetchone()) is None:
                return  # removed just now
            chapters = json.loads(row["chapters_json"])
            for chapter, refs in changes.items():
                if refs is None:
                    chapters.pop(chapter, None)
                else:
                    chapters[chapter] = refs
            await tx.execute(
                "UPDATE book_references SET chapters_json = ? WHERE document_id = ?", (json.dumps(chapters), doc_id)
            )
        await self.again(doc_id)

    async def fix(self, doc_id: str, learning: list[str], theirs: list[str]) -> None:
        """Matches these sentences with each other, by hand. Raises KeyError
        for a sentence neither book has."""
        row = await self._row(doc_id)
        if row is None or not row["reference_document_id"]:
            return  # removed or replaced just now
        other, language = row["reference_document_id"], row["language"]
        docs = get_docs_dir()

        def apply() -> dict[str, Any]:
            a, b = reference.load_book(docs / doc_id), reference.load_book(docs / other)
            fix = reference.make_fix(a, b, learning, theirs)
            with reference.WRITING:
                data = reference.load(docs / doc_id)
                if data is not None:
                    data["matches"] = reference.with_fixes(data["matches"], [fix], a, b, language)
                    reference.save(docs / doc_id, data)
            # What the correction left without a match may be translated already.
            reference.fill_gaps(docs / doc_id, language)
            return fix

        fix = await asyncio.to_thread(apply)
        async with self.db.transaction() as tx:
            cur = await tx.execute("SELECT fixes_json FROM book_references WHERE document_id = ?", (doc_id,))
            if (row := await cur.fetchone()) is None:
                return
            named = set(learning)
            # A later fix takes the place of one about the same sentences. One that
            # names others too stays: they are applied in order.
            fixes = [
                f for f in json.loads(row["fixes_json"]) if not named.issuperset(i for i, _ in f["learning"])
            ]
            await tx.execute(
                "UPDATE book_references SET fixes_json = ? WHERE document_id = ?",
                (json.dumps([*fixes, fix], ensure_ascii=False), doc_id),
            )
        await self._queue_gaps(doc_id)
        await self._publish(doc_id, text_changed=True)

    async def translate_gaps(self, doc_id: str) -> None:
        """Translates what the other edition doesn't have, also when the
        translator has to be downloaded for it."""
        self._gap_error.pop(doc_id, None)
        self._gaps[doc_id] = None
        await self._publish(doc_id)
        self._wake.set()

    async def _queue_gaps(self, doc_id: str | None = None) -> None:
        """The gaps of this book, or of every book, when that needs no download."""
        if not assets.is_downloaded(assets.TRANSLATOR):
            return
        rows = await self.db.execute_fetchall(
            "SELECT document_id FROM book_references WHERE status = 'ready' AND reference_document_id IS NOT NULL "
            "AND covered >= ?1 AND (?2 IS NULL OR document_id = ?2) ORDER BY updated_at DESC",
            (SAME_BOOK, doc_id),
        )
        for r in rows:
            self._gaps[r["document_id"]] = None
        self._wake.set()

    async def _interrupt(self, doc_id: str) -> None:
        self._gaps.pop(doc_id, None)
        self._gap_error.pop(doc_id, None)
        if self._current is not None and self._current[0] == doc_id:
            task = self._current[1]
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # -- the jobs ----------------------------------------------------------

    async def _loop(self) -> None:
        await later_packages.wait()
        while True:
            await self._wake.wait()
            self._wake.clear()
            while (row := await self._next() or await self._next_gaps()) is not None:
                doc_id = row["document_id"]
                gaps = row["status"] == "ready"
                task = asyncio.create_task(self._run_gaps(row) if gaps else self._run(row))
                self._current = (doc_id, task)
                self._progress = {}
                try:
                    await asyncio.wait([task])
                except asyncio.CancelledError:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    raise
                finally:
                    self._current = None
                # Filling the gaps says itself when there is more to read.
                await self._publish(doc_id, text_changed=not gaps)

    async def _next(self) -> aiosqlite.Row | None:
        # Matching takes a minute, translating half an hour or more.
        cur = await self.db.execute(
            "SELECT r.*, d.position_sentence_id FROM book_references r JOIN documents d ON d.id = r.document_id "
            "WHERE r.status = 'waiting' AND d.status = 'ready' AND d.deleted_at IS NULL "
            "AND (r.reference_document_id IS NULL OR EXISTS "
            "(SELECT 1 FROM documents o WHERE o.id = r.reference_document_id AND o.status = 'ready')) "
            "ORDER BY r.reference_document_id IS NULL, r.updated_at LIMIT 1"
        )
        return await cur.fetchone()

    async def _next_gaps(self) -> aiosqlite.Row | None:
        while self._gaps:
            doc_id = next(iter(self._gaps))
            del self._gaps[doc_id]
            cur = await self.db.execute(
                "SELECT r.*, d.position_sentence_id FROM book_references r JOIN documents d ON d.id = r.document_id "
                "WHERE r.document_id = ? AND r.status = 'ready' AND r.reference_document_id IS NOT NULL "
                "AND d.status = 'ready' AND d.deleted_at IS NULL",
                (doc_id,),
            )
            if (row := await cur.fetchone()) is not None:
                return row
        return None

    async def _run_gaps(self, row: aiosqlite.Row) -> None:
        """The pair stays as good as it was when this fails."""
        doc_id, language = row["document_id"], row["language"]
        doc_dir = get_docs_dir() / doc_id

        async def fill() -> list[str]:
            todo, changed = await asyncio.to_thread(reference.fill_gaps, doc_dir, language, row["position_sentence_id"])
            if changed:
                await self._publish(doc_id, text_changed=True)
            return todo

        try:
            if not (todo := await fill()):
                return
            await self._need(assets.TRANSLATOR, doc_id)
            written, pace = time.monotonic(), Pace()

            async def on_event(_stage: str, done: int, total: int) -> None:
                nonlocal written
                await self._report_translated(doc_id, pace, done, total)
                if time.monotonic() - written > TRANSLATION_WRITE_S:
                    written = time.monotonic()
                    await fill()

            await worker.run(
                translate.translate,
                str(assets.folder(assets.TRANSLATOR)),
                language,
                todo,
                str(translate.cache_path(doc_dir, language)),
                on_event=on_event,
            )
            await fill()
        except Exception as exc:  # noqa: BLE001 -- shown with the book
            _log.warning("translating what the other edition of %s lacks failed", doc_id, exc_info=True)
            self._gap_error[doc_id] = str(exc) or type(exc).__name__

    async def _finish(self, row: aiosqlite.Row, status: str, *, error: str | None = None, covered: float | None = None) -> None:
        async with self.db.transaction() as tx:
            await tx.execute(
                "UPDATE book_references SET status = ?, error = ?, covered = COALESCE(?, covered) "
                "WHERE document_id = ? AND updated_at = ?",
                (status, error, covered, row["document_id"], row["updated_at"]),
            )

    async def _run(self, row: aiosqlite.Row) -> None:
        doc_id = row["document_id"]
        await self._finish(row, "running")
        try:
            covered = await (self._match(row) if row["reference_document_id"] else self._translate(row))
        except asyncio.CancelledError:
            raise  # whoever cancelled it decides what the row says
        except Exception as exc:  # noqa: BLE001 -- shown with the book
            _log.warning("the reference text of %s failed", doc_id, exc_info=True)
            await self._finish(row, "failed", error=str(exc) or type(exc).__name__)
        else:
            await self._finish(row, "ready", covered=covered)
            if row["reference_document_id"]:
                await self._queue_gaps(doc_id)

    async def _report(self, doc_id: str, stage: str, pct: float, **more: Any) -> None:
        progress = {"stage": stage, "pct": round(pct, 1), **more}
        if self._progress == progress:
            return
        self._progress = progress
        await self._publish(doc_id)

    async def _report_translated(self, doc_id: str, pace: Pace, done: int, total: int) -> None:
        left = pace.left(done, total, time.monotonic())
        await self._report(doc_id, "translating", 100 * done / max(1, total), done=done, total=total, eta_s=left)

    async def _match(self, row: aiosqlite.Row) -> float:
        doc_id = row["document_id"]
        await self._need(assets.MATCHER, doc_id)
        docs = get_docs_dir()

        async def on_event(stage: str, done: int, total: int) -> None:
            await self._report(doc_id, stage, 100 * done / max(1, total))

        await self._report(doc_id, "matching", 0)
        return await worker.run(
            reference.match_editions,
            {
                "doc_dir": str(docs / doc_id),
                "reference_dir": str(docs / row["reference_document_id"]),
                "reference_document_id": row["reference_document_id"],
                "language": row["language"],
                "chapters": json.loads(row["chapters_json"]),
                "fixes": json.loads(row["fixes_json"]),
                "model_dir": str(assets.folder(assets.MATCHER)),
                "cache_dir": str(get_data_dir() / "learning" / "embeddings"),
            },
            on_event=on_event,
        )

    async def _translate(self, row: aiosqlite.Row) -> float:
        doc_id, language = row["document_id"], row["language"]
        doc_dir = get_docs_dir() / doc_id
        await self._need(assets.TRANSLATOR, doc_id)
        written, pace = time.monotonic(), Pace()

        async def on_event(_stage: str, done: int, total: int) -> None:
            nonlocal written
            await self._report_translated(doc_id, pace, done, total)
            if time.monotonic() - written > TRANSLATION_WRITE_S:
                written = time.monotonic()
                await asyncio.to_thread(reference.write_translation, doc_dir, language)
                await self._publish(doc_id, text_changed=True)

        book = await asyncio.to_thread(reference.load_book, doc_dir)
        await worker.run(
            translate.translate,
            str(assets.folder(assets.TRANSLATOR)),
            language,
            reference.reading_order(book, row["position_sentence_id"]),
            str(translate.cache_path(doc_dir, language)),
            on_event=on_event,
        )
        return await asyncio.to_thread(reference.write_translation, doc_dir, language)

    async def _follow_extractions(self) -> None:
        """A book read again has other sentences: its matches, and those of
        books it is the reference of, are made again."""
        sub = await self.bus.subscribe(GLOBAL_TOPIC)
        try:
            while True:
                event, data = await sub.queue.get()
                if event != "extract.done":
                    continue
                await self.language_changed(data["doc_id"])
                rows = await self.db.execute_fetchall(
                    "SELECT document_id FROM book_references WHERE document_id = ?1 OR reference_document_id = ?1",
                    (data["doc_id"],),
                )
                for r in rows:
                    await self.again(r["document_id"])
        finally:
            await self.bus.unsubscribe(GLOBAL_TOPIC, sub)

    # -- downloads ---------------------------------------------------------

    async def _need(self, model: assets.Model, doc_id: str) -> None:
        await self.need(model, lambda pct: self._report(doc_id, "downloading", pct))

    async def need(self, model: assets.Model, report: Callable[[float], Awaitable[None]]) -> None:
        """Downloads the model unless it is there. Raises when that fails."""
        if assets.is_downloaded(model):
            return
        self.download(model)
        task = self._downloads[model.id]
        while not task.done():
            await report(self._download_pct.get(model.id, 0.0))
            await asyncio.wait([task], timeout=1.0)
        if error := self._download_error.get(model.id):
            raise RuntimeError(f"The {model.name.lower()} couldn't be downloaded: {error}")
        if not assets.is_downloaded(model):
            raise RuntimeError(f"The {model.name.lower()} isn't downloaded")

    def download(self, model: assets.Model) -> None:
        task = self._downloads.get(model.id)
        if task is None or task.done():
            self._download_error.pop(model.id, None)
            self._downloads[model.id] = asyncio.create_task(self._download(model))

    async def _download(self, model: assets.Model) -> None:
        async def on_event(_stage: str, pct: float) -> None:
            self._download_pct[model.id] = round(pct, 1)
            await self.bus.publish(GLOBAL_TOPIC, "learning.assets", {"models": self.describe_models()})

        self._download_pct[model.id] = 0.0
        try:
            await worker.run(assets.download, model.id, on_event=on_event)
        except worker.JobFailed as exc:
            _log.warning("downloading %s failed: %s", model.repo, exc)
            self._download_error[model.id] = str(exc)
        else:
            if model is assets.TRANSLATOR:
                await self._queue_gaps()
        finally:
            self._download_pct.pop(model.id, None)
            await self.bus.publish(GLOBAL_TOPIC, "learning.assets", {"models": self.describe_models()})

    async def cancel_download(self, model: assets.Model) -> bool:
        """Whether there was one to stop."""
        task = self._downloads.get(model.id)
        if task is None or task.done():
            return False
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return True

    def describe_models(self) -> list[dict[str, Any]]:
        return [
            {
                **assets.describe(m),
                "progress": self._download_pct.get(m.id),
                "error": self._download_error.get(m.id),
            }
            for m in assets.MODELS.values()
        ]


def language_of(row: Any) -> str | None:
    return doc_language.primary(doc_language.effective(row))
