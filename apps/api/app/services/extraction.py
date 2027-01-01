"""Runs `textpipe.pipeline.run` for an uploaded PDF in a background worker
process, persists `text.json`/`chunks.json`/`extract.log`, and updates the
`jobs`/`documents` rows + SSE events as it goes. The processes themselves:
`extraction_pool`.

Progress bridging: `textpipe.pipeline.run`'s `progress_cb` is a plain
synchronous callback invoked *inside the worker process* — it can't touch
this process's asyncio loop or EventBus directly. The simplest bridge that
works: hand the worker a `multiprocessing.Manager().Queue()`; its callback
puts `(stage, current, total)` tuples on it. Back in this process, a daemon
thread (via `loop.run_in_executor`) blocks on `queue.get()` and forwards
each item to the event loop with `loop.call_soon_threadsafe`, which calls
`on_progress` (in `_run_extraction_admitted`). A final `None` sentinel
stops the drain thread once the worker is done.

`on_progress` itself is throttled (`_PROGRESS_MIN_PCT_DELTA`/
`_PROGRESS_MIN_INTERVAL_S`) -- `blocks` (sentence-splitting) ticks once per
paragraph, ~98% of a book's extraction time, so an untamed 1,600-paragraph
book would publish 1,600 events and write the DB 1,600 times. A tick that
passes the throttle is persisted onto `documents.extract_stage`/
`extract_pct` (so a freshly-loaded library grid shows the current stage
without waiting for the next SSE tick) and `jobs.progress`/`progress_json`,
then published on BOTH the per-doc topic (`doc:{id}`, for whichever
document is currently open) and the global topic (`doc_id` included in the
payload -- for the library grid, which shows every extracting/waiting
document at once and can't hold one SSE connection per document). See
`_publish_extract_progress`.

Re-extraction: `routers/documents.py`'s `POST /{id}/reextract` calls this
same function against the doc's already-stored `source.pdf` to rebuild
`text.json`/`chunks.json` after a `textpipe` improvement, without losing
the document row (settings, cached audio). Two things specific to that
path live here rather than there:

- The worker writes its results next to the current files
  (`_write_new_outputs`, not `textpipe.pipeline.write`, which writes both
  in place); back in this process `audio_rematch.install` renames them into
  place and, in the same step, renames the book's cached audio to the new
  chunk ids. So a `GET .../text` or `.../chunks` request never sees a
  half-written file, and no status check sees new chunk ids next to audio
  still named after the old ones (it would delete that audio as stale).
- the `position_sentence_id` reconciliation at the end of the success
  branch below: sentence ids are `b<block-index>:s<sentence-index-within-
  block>`, assigned in document order at extraction time (see
  `textpipe.pipeline.run`), so ANY change in block count/order changes
  every id from that point on, and an id that still exists may name other
  text. The old sentences are read before the worker replaces `text.json`,
  and the position is moved to the same sentence in the new text, or near
  it when it is gone (`_relocate_position`).

Cover generation: a new book's cover, title and author are read before its
text, see `import_preview`. After a successful re-extraction, `run_extraction`
renders a small cover-thumbnail image (`data/docs/<id>/cover.<ext>`) via
`textpipe.covers`, dispatching on `source_path(doc_dir)`'s extension the
same way the rest of this file already dispatches pdf-vs-epub. It runs in
the same worker process pool as the main pipeline (cover rendering is
CPU-bound like everything else in `_run_pipeline_in_worker`), and is
wrapped in its own `try/except` at the call site -- a cover is a
nice-to-have for the library grid, never allowed to fail extraction as a
whole; a failure just logs a warning and leaves the doc coverless.
`startup_repairs.backfill_covers` covers documents whose directory predates
this feature.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any


from app.db import Database, Transaction
from app.services import (
    audio_locations, audio_rematch, book_details, bookmarks, chunk_store, covers, doc_files, doc_language, early_text, extraction_pool,
    import_preview, koreader_sidecar, later_packages, library_io, mixed_voices, pronunciation, reading_progress, shutdown,
    text_checks, unsettled,
)
from app.services.background import start_task
from app.services.events import GLOBAL_TOPIC, EventBus

_log = logging.getLogger(__name__)

# Throttle for `on_progress` below: `blocks` (sentence-splitting) ticks once
# per paragraph -- a 1,600-paragraph book would otherwise publish 1,600 SSE
# events (now on TWO topics, see `_publish_extract_progress`) and write the
# DB 1,600 times. A tick is let through when the stage changed, the percent
# moved by at least this much, or this long has passed since the last one
# -- whichever comes first -- so the UI still feels live without flooding
# either the event bus or the shared sqlite connection.
_PROGRESS_MIN_PCT_DELTA = 1.0
_PROGRESS_MIN_INTERVAL_S = 0.5

# In a book's folder: it was read in while the sentence model was still being
# downloaded. `quick_sentences` reads it in again.
QUICK_SENTENCES = ".quick-sentences"


def resolve_title(current_title: str, extracted_title: str, title_override: str | None = None) -> str:
    """`documents.title` starts out as the upload filename stem (set by the
    upload endpoint before extraction has even run). Once extraction
    finishes, prefer textpipe's title -- PDF `/Title` metadata, or its own
    first-heading-box fallback, see `textpipe.pipeline._guess_title` --
    whenever it's non-empty and actually different from what's already
    stored. Shared with `startup_repairs.backfill_titles` so both
    apply the exact same rule to old and new documents alike. A title the
    user edited by hand (`title_override`) always wins."""
    if title_override:
        return title_override
    extracted_title = (extracted_title or "").strip()
    if extracted_title and extracted_title != current_title:
        return extracted_title
    return current_title


def _relocate_position(
    old_sentences: list[bookmarks.Sent] | None, position_sentence_id: str, doc_dir: Path
) -> tuple[str, bool] | None:
    """The saved position's sentence id in `doc_dir`'s just-written text, and
    whether that is the same sentence (so the offset into it still fits).
    None when the position means nothing any more. Only ids that are in a
    chunk count: those are what playback and `reading_progress` look up.

    When the old text can't tell what the id named (no readable `text.json`,
    or the id wasn't in it), an id that exists in the new text is kept."""
    try:
        chunks = chunk_store.load_chunks_from_dir_sync(doc_dir)
    except (OSError, ValueError):
        return None
    ids = {sid for c in chunks for sid in c.get("sentence_ids") or []}
    if old_sentences or (doc_dir / bookmarks.ANCHOR_FILE).exists():
        new_sentences = [s for s in bookmarks.load_sentences(doc_dir) or [] if s.id in ids]
        if old_sentences:
            moved = bookmarks.relocate(old_sentences, new_sentences, position_sentence_id)
        else:  # restored from a backup without its text
            moved = bookmarks.relocate_by_anchor(doc_dir, new_sentences, position_sentence_id)
        if moved is not None:
            return moved
    return (position_sentence_id, True) if position_sentence_id in ids else None


def _moved_position(
    old_sentences: list[bookmarks.Sent] | None, old_position: str, doc_dir: Path
) -> tuple[str, list[Any]]:
    """The part of the `documents` update that moves the saved position
    along to the new text, and its parameters. Reads the new files."""
    moved = _relocate_position(old_sentences, old_position, doc_dir)
    if moved is None:
        return ", position_sentence_id = NULL, position_offset_s = 0.0, reading_progress = 0.0", []
    new_position, same_sentence = moved
    sql = ", position_sentence_id = ?"
    params: list[Any] = [new_position]
    if not same_sentence:  # the offset is seconds into the old sentence
        sql += ", position_offset_s = 0.0"
    fraction = reading_progress.fraction_for_sentence(doc_dir, new_position)
    if fraction is not None:
        sql += ", reading_progress = ?"
        params.append(fraction)
    return sql, params


async def _store_extracted(
    tx: Transaction,
    doc_id: str,
    job_id: str,
    result: dict[str, Any],
    *,
    installed: audio_rematch.Installed | None,
    new_sentences: list[bookmarks.Sent] | None,
    body_start: Any,
    voice: doc_language.VoiceChoice | None,
    position_sql: str,
    position_params: list[Any],
    message: str,
    finished_at: str,
) -> str:
    """Everything a finished extraction changes in the database. Returns the
    document's title. The audio rows and the bookmarks are best effort: when
    one of them fails, all of its own changes are undone and the book still
    becomes `ready`."""
    from app.services.body_start import BODY_START_VERSION

    if installed is not None:
        try:
            async with tx.savepoint():
                await audio_rematch.sync_rows(tx, doc_id, installed)
        except Exception:
            _log.warning("updating the audio rows of document %s failed", doc_id, exc_info=True)
    # Bookmarks anchor on those same positional ids: re-resolve them.
    try:
        async with tx.savepoint():
            await bookmarks.reanchor(tx, doc_id, new_sentences)
    except Exception:
        _log.warning("bookmark re-anchoring failed for document %s", doc_id, exc_info=True)
    if voice is not None:
        await doc_language.store_voice(tx, doc_id, voice)

    cur = await tx.execute("SELECT title, title_override FROM documents WHERE id = ?", (doc_id,))
    row = await cur.fetchone()
    title = resolve_title(row["title"] if row else "", result["title"], row["title_override"] if row else None)
    await tx.execute(
        "UPDATE documents SET status = 'ready', title = ?, page_count = ?, total_words = ?, error = NULL, "
        "extract_stage = NULL, extract_pct = NULL, language = ?, language_version = ?, "
        "body_start_chapter_id = ?, body_start_sentence_id = ?, body_start_reason = ?, "
        f"body_start_version = ?, text_damaged = ?{position_sql} WHERE id = ?",
        (
            title, result["page_count"], result["total_words"],
            result.get("language"), doc_language.LANGUAGE_VERSION,
            body_start.chapter_id, body_start.sentence_id, body_start.reason, BODY_START_VERSION,
            int(bool(result.get("text_damaged"))),
            *position_params, doc_id,
        ),
    )
    await tx.execute(
        "UPDATE jobs SET status = 'done', progress = 100, message = ?, finished_at = ? WHERE id = ?",
        (message, finished_at, job_id),
    )
    return title


def _friendly_error(raw_error: str) -> str:
    """Map known-ugly exception text from the extraction worker to a
    message fit for `documents.error` / the UI. pypdfium2 raises
    PdfiumError("Failed to load document (PDFium: Incorrect password
    error).") for a password-protected PDF opened without a password
    (PyMuPDF's "document still encrypted", from before the switch to
    pdfium, is matched too); everything else passes through unchanged."""
    lowered = raw_error.lower()
    if "incorrect password" in lowered or "still encrypted" in lowered:
        return "This PDF is password-protected — remove the password and upload again"
    if "tesseract is not installed" in lowered:
        return "This file has scanned pages. Reading them needs Tesseract, which is not installed"
    if "failed loading language" in lowered:
        return "This file has scanned pages, but Tesseract's language data for reading them is missing"
    if "data format error" in lowered:
        # PDFium on a file that isn't a PDF, or is a damaged one (#204).
        return "This file can't be read as a PDF: it is damaged, or another kind of file with a .pdf name"
    return raw_error


def _write_new_outputs(
    document_text: Any, chunks: list[Any], outdir: Path, suffix: str = audio_rematch.NEW_SUFFIX
) -> None:
    """Writes `text.json.tmp`/`chunks.json.tmp` with the content
    `textpipe.pipeline.write` would give `text.json`/`chunks.json`;
    `audio_rematch.install` puts them in place (see the module docstring's
    "Re-extraction" section)."""
    outdir.mkdir(parents=True, exist_ok=True)
    tmp_text_path = outdir / f"text.json{suffix}"
    tmp_chunks_path = outdir / f"chunks.json{suffix}"

    tmp_text_path.write_text(document_text.model_dump_json(indent=2), encoding="utf-8")
    chunks_payload = [c.model_dump() for c in chunks]
    for c in chunks_payload:  # pronunciation-aware cache key, see pronunciation.py
        c["text_hash"] = pronunciation.chunk_hash(c["normalized_text"])
    tmp_chunks_path.write_text(json.dumps(chunks_payload, indent=2), encoding="utf-8")


def _run_pipeline_in_worker(
    source_file_path: str,
    opts_dict: dict[str, Any],
    doc_dir: str,
    progress_queue: Any,
    open_early: bool = False,
) -> dict[str, Any]:
    """Runs in the worker process. Must be picklable (module-level, plain
    args only — no queue/DB/event-loop objects other than the Manager queue
    proxy, which is designed to cross process boundaries).
    """
    from textpipe import damage, language, pipeline
    from textpipe.types import PipelineOptions

    opts = PipelineOptions(**opts_dict)
    outdir = Path(doc_dir)
    images_dir = outdir / "images"

    # First chapters an interrupted run never got to open.
    for left in outdir.glob(f"*{audio_rematch.EARLY_SUFFIX}"):
        left.unlink(missing_ok=True)
    # Left by a run that was interrupted: an e-book writes none, so it would
    # be taken for this run's.
    positions_path = outdir / f"positions.json{audio_rematch.NEW_SUFFIX}"
    positions_path.unlink(missing_ok=True)

    def progress(stage: str, current: int, total: int) -> None:
        try:
            progress_queue.put_nowait((stage, current, total))
        except Exception:
            pass

    def early(part: Any) -> None:
        """The first chapters are done: the api opens the book with them
        (`_open_early`). Never fails the import."""
        from app.services import body_start

        try:
            _write_new_outputs(part.text, part.chunks, outdir, audio_rematch.EARLY_SUFFIX)
            start = body_start.resolve(part.text, part.body_start)
            progress_queue.put_nowait({
                "title": part.text.title,
                "page_count": part.text.page_count,
                "language": part.text.language,
                "body_start": (start.chapter_id, start.sentence_id, start.reason),
            })
        except Exception:
            _log.warning("couldn't hand over the first chapters of %s", outdir.name, exc_info=True)

    document_text, chunks = pipeline.run(
        source_file_path,
        opts,
        progress_cb=progress,
        extract_log_path=outdir / "extract.log",
        assets_dir=images_dir,
        early_cb=early if open_early else None,
        positions_path=positions_path,
    )
    _write_new_outputs(document_text, chunks, outdir)
    # A re-extraction must not leave behind images that the new text no longer
    # has. Only now: the book can be open meanwhile, and keeps its text and
    # images when this run fails.
    used = {Path(b.image_path).name for b in document_text.blocks if b.image_path}
    for image in images_dir.glob("*"):
        if image.name not in used:
            image.unlink(missing_ok=True)

    total_words = sum(language.count_words(b.text) for b in document_text.blocks)
    return {
        "title": document_text.title,
        "page_count": document_text.page_count,
        "chapter_count": len(document_text.chapters),
        "chunk_count": len(chunks),
        "total_words": total_words,
        "text_damaged": damage.is_damaged(b.text for b in document_text.blocks),
        "language": document_text.language,
        "quick_sentences": os.environ.get(later_packages.SENTENCES_ENV) == "punkt",
    }


async def _publish_extract_progress(
    db: Database,
    bus: EventBus,
    doc_id: str,
    job_id: str,
    stage: str,
    pct: float | None,
) -> None:
    """Persists `{stage, pct}` onto `documents`/`jobs` and publishes it on
    both the per-doc topic (`Reader.tsx`'s own progress panel, already
    subscribed while that doc is open) and the global topic (`doc_id`
    included in the payload -- `Library.tsx`'s grid, which shows every
    extracting/waiting card at once and can't practically hold one SSE
    connection per document). Called at most every `_PROGRESS_MIN_INTERVAL_S`
    / `_PROGRESS_MIN_PCT_DELTA` per document -- see `on_progress` in
    `_run_extraction_admitted`."""
    async with db.transaction() as tx:
        await tx.execute(
            "UPDATE documents SET extract_stage = ?, extract_pct = ? WHERE id = ?",
            (stage, pct, doc_id),
        )
        await tx.execute(
            "UPDATE jobs SET progress = ?, progress_json = ? WHERE id = ?",
            (pct or 0, json.dumps({"stage": stage, "pct": pct}), job_id),
        )
    await bus.publish(f"doc:{doc_id}", "extract.progress", {"stage": stage, "pct": pct})
    await bus.publish(GLOBAL_TOPIC, "extract.progress", {"doc_id": doc_id, "stage": stage, "pct": pct})


async def _open_early(
    db: Database,
    bus: EventBus,
    doc_id: str,
    doc_dir: Path,
    part: dict[str, Any],
    engines: Any,
    scheduler: Any,
) -> None:
    """Puts the first chapters of a book in place and lets it be opened,
    while the worker goes on with the rest. They are exactly how the finished
    text begins, so positions, bookmarks and audio made now stay valid.
    Never raises: at worst the book opens when it is complete."""
    try:
        from app.services import body_start as body_start_service

        find = "SELECT title, title_override, language_override FROM documents WHERE id = ? AND deleted_at IS NULL"
        row = await (await db.execute(find, (doc_id,))).fetchone()
        if row is None:
            return
        installed = await asyncio.to_thread(audio_rematch.install, doc_dir, audio_rematch.EARLY_SUFFIX)
        voice = await doc_language.choose_voice(db, engines, doc_id, row["language_override"] or part["language"])
        async with db.transaction() as tx:
            row = await (await tx.execute(find, (doc_id,))).fetchone()
            if row is None:
                return
            await audio_rematch.sync_rows(tx, doc_id, installed)
            # Together with the text, like for a finished book: nothing may
            # be made in the old voice.
            if voice is not None:
                await doc_language.store_voice(tx, doc_id, voice)
            # `total_words` stays empty: it marks a completed import.
            await tx.execute(
                "UPDATE documents SET title = ?, page_count = ?, language = ?, language_version = ?, "
                "body_start_chapter_id = ?, body_start_sentence_id = ?, body_start_reason = ?, "
                "body_start_version = ? WHERE id = ?",
                (
                    resolve_title(row["title"], part["title"], row["title_override"]), part["page_count"],
                    part["language"], doc_language.LANGUAGE_VERSION, *part["body_start"],
                    body_start_service.BODY_START_VERSION, doc_id,
                ),
            )
        await mixed_voices.settle_doc(db, doc_id)
        scheduler.invalidate_doc(doc_id)
        early_text.opened(doc_id)
        await bus.publish(f"doc:{doc_id}", "extract.readable", {"doc_id": doc_id})
        await bus.publish(GLOBAL_TOPIC, "extract.readable", {"doc_id": doc_id})
    except Exception:
        _log.warning("couldn't open document %s early", doc_id, exc_info=True)


def _drain_progress(queue: Any, loop: asyncio.AbstractEventLoop, on_progress) -> None:
    """Runs in a plain thread (via run_in_executor). Blocks on the
    Manager queue and hands each item to the event loop thread-safely.
    """
    while True:
        try:
            item = queue.get()
        except (EOFError, OSError):
            # The Manager process is gone (the api shutting down, or it was
            # killed): no more progress will come.
            return
        if item is None:
            return
        try:
            loop.call_soon_threadsafe(on_progress, item)
        except RuntimeError:  # the loop closed under us (shutdown)
            return


async def run_extraction(
    *,
    db: Database,
    bus: EventBus,
    doc_id: str,
    doc_dir: Path,
    source_file_path: Path,
    opts_dict: dict[str, Any],
    engines: Any = None,
    scheduler: Any = None,
    keep_text: bool = False,
) -> None:
    """Drives one document's extraction end to end. Fire-and-forget from the
    upload endpoint (`asyncio.create_task`); updates `documents`/`jobs` and
    publishes `extract.progress` / `extract.done` / `extract.failed` on the
    doc's SSE topic as it goes.

    Waits for one of the admission slots first (see `extraction_pool._slots`);
    the doc stays `uploaded` ("queued" in the UI) until then.

    `engines` (the app's `EngineManager`), when given, lets a document's
    first extraction switch it to a voice in its language (see
    `doc_language.choose_voice`); re-extraction leaves it out.

    `scheduler`, when given, lets a first extraction open a long book as
    soon as its first chapters are done (`_open_early`); re-extraction
    leaves it out, its book has a complete text already.

    `keep_text`: nobody asked for this one, and the book is fine as it is.
    When it fails, the book stays `ready` with the text it has.
    """
    with extraction_pool.in_use():  # the books waiting for a slot count too
        preview: asyncio.Task[None] | None = None
        # A book restored from a backup was complete, but has no cover yet.
        if scheduler is not None and (not any(doc_dir.glob("cover.*")) or not await _was_complete(db, doc_id)):
            preview = asyncio.create_task(import_preview.run(db, bus, doc_id, doc_dir, source_file_path))
        try:
            slots = extraction_pool.get_slots()
            if slots.full:
                extraction_pool.warm_spare()
            async with slots.hold(doc_id):
                try:
                    await _run_extraction_admitted(
                        db=db, bus=bus, doc_id=doc_id, doc_dir=doc_dir,
                        source_file_path=source_file_path, opts_dict=opts_dict, engines=engines,
                        scheduler=scheduler, make_cover=preview is None, keep_text=keep_text,
                    )
                finally:
                    early_text.closed(doc_id)
            if preview is not None:
                await preview
        finally:
            if preview is not None and not preview.done():
                preview.cancel()
                await asyncio.gather(preview, return_exceptions=True)
            # Deleted for good meanwhile: what was still written goes too.
            if doc_dir.exists() and await (await db.execute("SELECT 1 FROM documents WHERE id = ?", (doc_id,))).fetchone() is None:
                await asyncio.to_thread(doc_files.remove_doc_dir, doc_id)


async def _was_complete(db: Database, doc_id: str) -> bool:
    """Whether the book's text was ever read to the end: every successful
    extraction sets `total_words`."""
    cur = await db.execute("SELECT total_words FROM documents WHERE id = ?", (doc_id,))
    row = await cur.fetchone()
    return row is None or row["total_words"] is not None


async def _run_extraction_admitted(
    *,
    db: Database,
    bus: EventBus,
    doc_id: str,
    doc_dir: Path,
    source_file_path: Path,
    opts_dict: dict[str, Any],
    engines: Any = None,
    scheduler: Any = None,
    make_cover: bool = True,
    keep_text: bool = False,
) -> None:
    job_id = f"job-{uuid.uuid4().hex[:12]}"
    now = _now_iso()
    async with doc_language.lock(doc_id), db.transaction() as tx:
        await tx.execute(
            "INSERT INTO jobs (id, doc_id, kind, status, progress, message, created_at) "
            "VALUES (?, ?, 'extract', 'running', 0, 'starting', ?)",
            (job_id, doc_id, now),
        )
        await tx.execute(
            "UPDATE documents SET status = 'extracting', extract_stage = 'starting', extract_pct = NULL "
            "WHERE id = ?",
            (doc_id,),
        )
    await bus.publish(f"doc:{doc_id}", "extract.progress", {"stage": "starting", "pct": None})
    await bus.publish(GLOBAL_TOPIC, "extract.progress", {"doc_id": doc_id, "stage": "starting", "pct": None})

    # A language chosen in "Edit details" (it can't change while extracting).
    cur = await db.execute("SELECT language_override FROM documents WHERE id = ?", (doc_id,))
    row = await cur.fetchone()
    chosen_language = row["language_override"] if row else None
    if chosen_language:
        opts_dict = {**opts_dict, "language": chosen_language}

    loop = asyncio.get_running_loop()
    manager = await loop.run_in_executor(None, extraction_pool.get_manager)
    progress_queue = manager.Queue()

    # Throttle state for `on_progress` -- see `_PROGRESS_MIN_*` above. Plain
    # mutable locals rather than a class: `on_progress` is a one-off closure
    # for this single extraction run, same as `progress_queue` etc.
    last_stage: str | None = "starting"
    last_pct: float | None = None
    last_published_at = time.monotonic()

    # Never for a book that was complete once (an interrupted re-extraction):
    # that would put its first chapters in place of the whole text.
    open_early = scheduler is not None and not await _was_complete(db, doc_id)
    opening: asyncio.Task[None] | None = None

    def on_progress(item: tuple[str, int, int] | dict[str, Any]) -> None:
        nonlocal last_stage, last_pct, last_published_at, opening
        if isinstance(item, dict):
            if opening is None:
                opening = asyncio.ensure_future(_open_early(db, bus, doc_id, doc_dir, item, engines, scheduler))
            return
        stage, current, total = item
        pct = round(current / total * 100, 1) if total else None
        now_mono = time.monotonic()
        stage_changed = stage != last_stage
        pct_moved = (
            pct is not None
            and (last_pct is None or abs(pct - last_pct) >= _PROGRESS_MIN_PCT_DELTA)
        )
        time_elapsed = now_mono - last_published_at >= _PROGRESS_MIN_INTERVAL_S
        if not (stage_changed or pct_moved or time_elapsed):
            return
        last_stage, last_pct, last_published_at = stage, pct, now_mono
        start_task(_publish_extract_progress(db, bus, doc_id, job_id, stage, pct))

    # What the saved position's id means now; the worker replaces this file.
    # All of it, not just that sentence: the position can still move while
    # the extraction runs.
    old_sentences: list[bookmarks.Sent] | None = None
    try:
        old_sentences = await asyncio.to_thread(bookmarks.load_sentences, doc_dir)
    except Exception:  # an odd old file must not stop it being replaced
        _log.warning("couldn't read the old text of document %s", doc_id, exc_info=True)

    drain_future = loop.run_in_executor(None, _drain_progress, progress_queue, loop, on_progress)

    start = time.perf_counter()
    error: str | None = None
    result: dict[str, Any] | None = None
    installed: audio_rematch.Installed | None = None
    try:
        result = await extraction_pool.run_in_pool(
            _run_pipeline_in_worker,
            str(source_file_path),
            opts_dict,
            str(doc_dir),
            progress_queue,
            open_early,
        )
        if opening is not None:
            await opening
        installed = await asyncio.to_thread(audio_rematch.install, doc_dir)
        quick = doc_dir / QUICK_SENTENCES
        if result and result.get("quick_sentences"):
            quick.touch()
        else:
            quick.unlink(missing_ok=True)
        text_checks.read_in(doc_id)
        if scheduler is not None:
            scheduler.invalidate_doc(doc_id)
    except BrokenProcessPool:
        # `run_in_pool` already tried it twice in a fresh pool.
        error = (
            f"Kotoba's text reader crashed on this file ({source_file_path.name}): "
            "it may be damaged, or too big for this computer's memory"
        )
    except audio_locations.AudioAway as exc:
        # Nothing was replaced. A first import has only its first chapters.
        error, keep_text = str(exc), keep_text or await _was_complete(db, doc_id)
    except Exception as exc:  # noqa: BLE001 - surface any worker failure to the doc
        error = _friendly_error(str(exc) or exc.__class__.__name__)
    finally:
        try:
            progress_queue.put(None)
        except (EOFError, OSError):
            # The Manager is gone (shutdown, or it was killed); the drain
            # thread notices that by itself.
            pass
        await drain_future

    if error is not None and shutdown.is_shutting_down():
        # Its worker was stopped along with us. Still `extracting`: the next
        # start reads the book again (`requeue_interrupted_extractions`).
        return

    elapsed = time.perf_counter() - start
    finished_at = _now_iso()

    if error is None and result is not None and result["chunk_count"] == 0:
        # Blank pages, image-only pages OCR couldn't read, etc. -- extraction
        # "succeeded" in the sense that the PDF backend didn't raise, but there is
        # nothing to play; surface it as a failure rather than a `ready` doc
        # with 0 chunks (which used to hang the UI forever).
        ext = source_file_path.suffix.lower().lstrip(".")
        if ext != "pdf":
            name = {"txt": "text file", "md": "Markdown file", "docx": "Word document"}.get(ext, ext.upper())
            error = f"No readable text found in this {name} (empty or unsupported content)"
        else:
            error = (
                "No readable text found in this PDF (blank or image-only pages "
                "that OCR could not read)"
            )
        result = None

    if error is None and result is not None:
        from app.services import body_start as body_start_service

        # The slow parts first, then everything is saved in one transaction.
        row_cur = await db.execute("SELECT library_book_id, total_words FROM documents WHERE id = ?", (doc_id,))
        doc_row = await row_cur.fetchone()
        new_sentences = await asyncio.to_thread(bookmarks.load_sentences, doc_dir)
        bs = await body_start_service.compute(doc_dir)
        # First extraction only (`total_words` is set by every successful
        # one): a re-extraction never changes a book's voice.
        voice: doc_language.VoiceChoice | None = None
        if engines is not None and doc_row is not None and doc_row["total_words"] is None:
            try:
                voice = await doc_language.choose_voice(
                    db, engines, doc_id, chosen_language or result.get("language")
                )
            except Exception:
                _log.warning("picking a voice for document %s failed", doc_id, exc_info=True)
        # Char offsets shift even when the position's id doesn't.
        reading_progress.invalidate(doc_dir)

        find_position = "SELECT position_sentence_id, prepare_from_sentence_id FROM documents WHERE id = ?"
        while True:
            pos_row = await (await db.execute(find_position, (doc_id,))).fetchone()
            old_position, old_start = tuple(pos_row) if pos_row else (None, None)
            position_sql, position_params = "", []
            if old_position:
                position_sql, position_params = await asyncio.to_thread(
                    _moved_position, old_sentences, old_position, doc_dir
                )
            if old_start:  # "From where you are": the same sentence in the new text
                moved = await asyncio.to_thread(_relocate_position, old_sentences, old_start, doc_dir)
                position_sql += ", prepare_from_sentence_id = ?"
                position_params = [*position_params, moved[0] if moved else None]
            async with db.transaction() as tx:
                pos_row = await (await tx.execute(find_position, (doc_id,))).fetchone()
                if (tuple(pos_row) if pos_row else (None, None)) != (old_position, old_start):
                    continue  # saved during any of the above: move that one
                new_title = await _store_extracted(
                    tx, doc_id, job_id, result,
                    installed=installed, new_sentences=new_sentences, body_start=bs, voice=voice,
                    position_sql=position_sql, position_params=position_params,
                    message=f"extracted in {elapsed:.2f}s", finished_at=finished_at,
                )
            break
        doc_language.change_note(doc_dir).unlink(missing_ok=True)  # it was read in the language the book says
        if unsettled.marker(doc_dir).exists():  # of the text before this one
            await unsettled.settle(db, doc_id, doc_dir)
        try:
            await mixed_voices.settle_doc(db, doc_id)
        except Exception:
            _log.warning("checking the audio rows of document %s failed", doc_id, exc_info=True)
        (doc_dir / bookmarks.ANCHOR_FILE).unlink(missing_ok=True)  # the text is here now
        early_text.closed(doc_id)  # only now: `readable` must not drop out in between
        # Author / series from the source file (overrides stay untouched).
        await book_details.store_detected(db, doc_id, source_file_path)
        done_payload = {
            "doc_id": doc_id,
            "title": new_title,
            "page_count": result["page_count"],
            "chapter_count": result["chapter_count"],
            "chunk_count": result["chunk_count"],
            "elapsed_s": round(elapsed, 2),
        }
        await bus.publish(f"doc:{doc_id}", "extract.done", done_payload)
        # Also on the global topic (payload already carries `doc_id`) --
        # `Library.tsx`'s grid needs to flip a card from "extracting" to
        # "ready" for every document, not just whichever one is currently
        # open (the only one the per-doc topic above reaches).
        await bus.publish(GLOBAL_TOPIC, "extract.done", done_payload)
        if scheduler is not None and opening is not None:
            # Chunks were added while it may have been playing or queued.
            await scheduler.complete_if_finished(doc_id)
            scheduler.wake_all_engines()

        # A library book may have a KOReader `.sdr` sidecar next to it in
        # the library folder: now that text.json/chunks.json exist its
        # position can be mapped (the sync that imported this file
        # couldn't -- see services/koreader_sidecar.py). Best-effort, like
        # the cover below.
        if doc_row is not None and doc_row["library_book_id"]:
            try:
                library_path = await library_io.resolve_configured_library(db)
                await koreader_sidecar.apply_sidecar(db, doc_id, doc_row["library_book_id"], library_path)
            except Exception:
                _log.warning("KOReader sidecar import failed for document %s", doc_id, exc_info=True)

        if not make_cover:  # `import_preview` does
            return
        # Best-effort cover thumbnail for the library grid -- never allowed
        # to fail extraction itself (already `ready`/committed above), so
        # any failure here just logs a warning and leaves the doc
        # coverless (see `covers.generate_cover`'s docstring / the module
        # docstring's "Cover generation" section). The web frontend
        # refetches the document on `extract.done`, published above --
        # which lands before the cover file exists, since cover rendering
        # shares this same bounded pool and can queue behind other
        # extractions and must never delay the "ready" flip. That refetch
        # would otherwise see `has_cover: false` and the library grid
        # would show a blank placeholder until a full page reload. So:
        # publish a second, dedicated event once the cover is actually
        # written, and only then -- never on failure or a "no cover
        # found" result -- so the frontend can flip the thumbnail in
        # without needing to poll or reload.
        try:
            cover_ext = await extraction_pool.run_in_pool(covers.generate_cover_in_worker, str(source_file_path), str(doc_dir))
            if cover_ext is not None:
                cover_payload = {"doc_id": doc_id}
                await bus.publish(f"doc:{doc_id}", "cover.ready", cover_payload)
                # Also on the global topic -- see the matching comment on
                # `extract.done` above; same reasoning applies here.
                await bus.publish(GLOBAL_TOPIC, "cover.ready", cover_payload)
        except Exception:
            _log.warning("cover generation failed for document %s", doc_id, exc_info=True)
    elif keep_text and (doc_dir / "text.json").exists():
        _log.warning("document %s couldn't be read in again and keeps its text: %s", doc_id, error)
        async with db.transaction() as tx:
            await tx.execute(
                "UPDATE documents SET status = 'ready', extract_stage = NULL, extract_pct = NULL WHERE id = ?",
                (doc_id,),
            )
            await tx.execute(
                "UPDATE jobs SET status = 'failed', message = ?, finished_at = ? WHERE id = ?",
                (error, finished_at, job_id),
            )
        early_text.closed(doc_id)
        kept = {"doc_id": doc_id, "error": error}
        await bus.publish(f"doc:{doc_id}", "extract.done", kept)
        await bus.publish(GLOBAL_TOPIC, "extract.done", kept)
    else:
        early_text.closed(doc_id)
        async with db.transaction() as tx:
            await tx.execute(
                "UPDATE documents SET status = 'failed', error = ?, extract_stage = NULL, extract_pct = NULL "
                "WHERE id = ?",
                (error, doc_id),
            )
            await tx.execute(
                "UPDATE jobs SET status = 'failed', message = ?, finished_at = ? WHERE id = ?",
                (error, finished_at, job_id),
            )
        failed_payload = {"doc_id": doc_id, "error": error}
        await bus.publish(f"doc:{doc_id}", "extract.failed", failed_payload)
        # See the matching comment on `extract.done` above.
        await bus.publish(GLOBAL_TOPIC, "extract.failed", failed_payload)


def _now_iso() -> str:
    import datetime

    return datetime.datetime.now(datetime.timezone.utc).isoformat()
