"""Runs `textpipe.pipeline.run` for an uploaded PDF in a background worker
process, persists `text.json`/`chunks.json`/`extract.log`, and updates the
`jobs`/`documents` rows + SSE events as it goes.

Process pool: one module-level `ProcessPoolExecutor`, shared across
requests. It is made on first use and shut down again after `POOL_IDLE_S`
without work, because every worker keeps the sentence-splitting model
loaded (about 1 GB each); see `_in_use`. How many workers it gets depends
on the cores and free memory at that moment (`_choose_workers`), plus spare
ones for books the user opens (`_choose_spare`). The
`Manager()` below follows the same rule: made on the first extraction
(`get_manager`; starting it spawns a whole server process), closed with the
pool. Both are
built with an explicit `multiprocessing.get_context("spawn")` instead of
the platform default (`"fork"` on Linux) -- this process is long-lived and
multi-threaded (asyncio's default executor, the progress-drain thread,
aiosqlite's connection thread, etc.), and forking a multi-threaded process
risks the forked child deadlocking if another thread held a lock (malloc
arena, logging, ...) at the exact moment of `fork()`. `"forkserver"` was
tried first (fork from a single-threaded helper instead of this process
directly), but that helper is a long-lived singleton reused for every
worker/`Manager` this process ever spawns, and it was still observed to
hang under the test suite's rapid pool-create/destroy churn -- `spawn`
has no such reused fork source, so it's the one that's actually safe.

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

Title backfill: `documents.title` used to be set once, at upload, to the
filename stem, and never touched again -- see `resolve_title` for the fix
(applied going forward inside `run_extraction`). `backfill_titles`, called
once from `app.main`'s lifespan right after the DB opens, applies the same
rule retroactively to already-`ready` docs whose title still equals their
filename stem, using each doc's already-written `text.json` (no need to
re-run extraction). It's idempotent: a doc whose title has already been
updated (by this backfill or by a later `run_extraction`) no longer
matches the "title == stem" condition, so re-running it is a no-op.
It also repairs the older "title literally became the string 'source'"
bug (`textpipe.pipeline._guess_title` used to fall back to
`Path(pdf_path).stem`, and the API always ran extraction against the
stored copy `data/docs/<id>/source.pdf`) by resetting such docs' titles
to their real filename stem; also idempotent (a repaired doc's title no
longer equals "source", unless its real filename actually is
"source.pdf", in which case there's nothing to repair).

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
`backfill_covers` (mirrors `backfill_titles`'s shape, see below) covers
documents whose directory predates this feature.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import multiprocessing
import os
import re
import shutil
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
import threading
from multiprocessing.managers import SyncManager
from pathlib import Path, PurePosixPath
from typing import Any


from app.db import Database, Transaction
from app.services import audio_rematch, audio_store, bookmarks, chunk_store, doc_language, early_text, host_load, import_preview, mixed_voices, pronunciation, reading_progress, shutdown
from app.services.background import start_task
from app.services.child_process import exit_with_parent
from app.services.events import GLOBAL_TOPIC, EventBus

_log = logging.getLogger(__name__)

MAX_WORKERS = 4
# Workers on top of those, only for books the user opens while all are busy.
MAX_SPARE = 2
# One worker with the sentence-splitting model loaded and a book in it
# (900 MB idle, 1.2 GB measured while extracting).
WORKER_MEMORY_BYTES = 1_200_000_000
# How long the workers stay after the last import. Long enough that books
# added one after another don't each wait for the model to load again.
POOL_IDLE_S = 180.0

# Throttle for `on_progress` below: `blocks` (sentence-splitting) ticks once
# per paragraph -- a 1,600-paragraph book would otherwise publish 1,600 SSE
# events (now on TWO topics, see `_publish_extract_progress`) and write the
# DB 1,600 times. A tick is let through when the stage changed, the percent
# moved by at least this much, or this long has passed since the last one
# -- whichever comes first -- so the UI still feels live without flooding
# either the event bus or the shared sqlite connection.
_PROGRESS_MIN_PCT_DELTA = 1.0
_PROGRESS_MIN_INTERVAL_S = 0.5

_pool: ProcessPoolExecutor | None = None
_manager: SyncManager | None = None
# Guards the lazy `Manager()` start in `get_manager`, which runs in executor
# threads -- two extractions starting at once must not start two Managers.
_manager_lock = threading.Lock()


@dataclass(eq=False)
class _Waiting:
    doc_id: str
    turn: asyncio.Future[None]
    opened: bool = False


class _Slots:
    """`count` places, given out in order of arrival, and `extra` more that
    only go to books the user opened: those start at once, or go to the front
    when the extra places are taken too. Event loop only."""

    def __init__(self, count: int, extra: int = 0) -> None:
        self.count = count
        self.extra = extra
        self._free = count  # only above 0 while nobody waits
        self._extra_used = 0  # only above 0 while `_free` is 0
        self._waiting: list[_Waiting] = []

    @property
    def full(self) -> bool:
        return self._free == 0

    @contextlib.asynccontextmanager
    async def hold(self, doc_id: str) -> AsyncIterator[None]:
        if self._free:
            self._free -= 1
        else:
            entry = _Waiting(doc_id, asyncio.get_running_loop().create_future())
            self._waiting.append(entry)
            try:
                await entry.turn
            except asyncio.CancelledError:
                if not entry.turn.cancelled():  # its turn had just come
                    self.release()
                elif entry in self._waiting:
                    self._waiting.remove(entry)
                raise
        try:
            yield
        finally:
            self.release()

    def release(self) -> None:
        while self._waiting:
            first = self._waiting[0]
            if not first.turn.done():  # else cancelled, and about to leave the line
                if self._extra_used and not first.opened:
                    break  # back to `count` at once before the others go on
                self._waiting.pop(0)
                first.turn.set_result(None)
                return
            self._waiting.pop(0)
        if self._extra_used:
            self._extra_used -= 1
        else:
            self._free += 1

    def open(self, doc_id: str) -> None:
        """The user opened this book; nothing to do if it isn't waiting."""
        entry = next((e for e in self._waiting if e.doc_id == doc_id and not e.turn.done()), None)
        if entry is None:
            return
        self._waiting.remove(entry)
        if self._extra_used < self.extra:
            self._extra_used += 1
            entry.turn.set_result(None)
        else:
            entry.opened = True
            self._waiting.insert(0, entry)


# Admission gate for `run_extraction`: only as many extractions as
# there are workers (the spare ones aside) are "in flight" (job row, `extracting` status, Manager queue, drain thread)
# at once; the rest wait here still marked `uploaded` (the UI shows that as
# "queued"). Without it a 60-book library sync started 60 extractions at
# once, and each one parked a `_drain_progress` thread in the *default*
# asyncio executor (20 threads on a 16-core box) for as long as it sat
# behind the 4-worker process pool -- exhausting that executor and
# stalling every other `run_in_executor(None, ...)` in the api, the
# library sync's own file copies included. Made together with the pool,
# whose size it has.
_slots: _Slots | None = None
_workers = MAX_WORKERS  # the current pool's size, without the spare ones
_spare = 0  # workers on top of those, for books the user opens
_warmed: ProcessPoolExecutor | None = None  # the pool whose spare worker was started
_warming: asyncio.Task[None] | None = None  # kept, or it could be garbage collected


class _Usage:
    """Who is using the pool, from `init_pool` to `shutdown_pool`."""

    def __init__(self) -> None:
        self.users = 0
        self.timer: asyncio.TimerHandle | None = None

    def cancel_timer(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None


_usage: _Usage | None = None


def init_pool() -> None:
    """Allows extractions; the pool itself is made by the first one."""
    global _usage
    if _usage is None:
        _usage = _Usage()


def shutdown_pool() -> None:
    global _pool, _manager, _slots, _usage, _warmed
    if _usage is not None:
        _usage.cancel_timer()
        _usage = None
    import_preview.close()
    if _pool is not None:
        _pool.shutdown(wait=False, cancel_futures=True)
        _pool = None
    if _manager is not None:
        _manager.shutdown()
        _manager = None
    _slots = _warmed = None


def _choose_workers() -> int:
    """One worker per core up to MAX_WORKERS, as long as they fit in half of
    the memory that is free now; at least one."""
    workers = min(MAX_WORKERS, os.cpu_count() or 1)
    free = host_load.available_memory()
    if free is not None:
        workers = min(workers, free // 2 // WORKER_MEMORY_BYTES)
    return max(1, workers)


def _choose_spare(workers: int) -> int:
    """How many spare workers fit next to `workers`, in three quarters of the
    memory that is free now. May be none."""
    free = host_load.available_memory()
    if free is None:
        return 1
    return max(0, min(MAX_SPARE, free * 3 // 4 // WORKER_MEMORY_BYTES - workers))


def _start_worker() -> None:
    # Many books at once (a restored library) use every core: a voice model
    # that is loading or reading goes first.
    if hasattr(os, "nice"):
        os.nice(10)
    exit_with_parent()


def _new_pool() -> ProcessPoolExecutor:
    # It starts its processes one by one, as they are needed.
    return ProcessPoolExecutor(
        max_workers=_workers + _spare, mp_context=multiprocessing.get_context("spawn"), initializer=_start_worker
    )


def _ensure_pool() -> None:
    global _pool, _slots, _workers, _spare
    if _usage is None:
        raise RuntimeError("extraction process pool not initialized")
    if _pool is None:
        _workers = _choose_workers()
        _spare = _choose_spare(_workers)
        _pool = _new_pool()
    if _slots is None:
        _slots = _Slots(_workers, _spare)


def get_slots() -> _Slots:
    _ensure_pool()
    assert _slots is not None
    return _slots


def read_next(doc_id: str) -> None:
    """The user opened this book: a spare worker starts on it now, or if
    there is none the next free worker does. Nothing to do for a book that
    isn't waiting. Books already being read are never interrupted."""
    if _slots is not None:
        _slots.open(doc_id)


def _load_models() -> None:
    """In a worker: loads what reading a book needs, which takes many times
    longer than reading the first chapters does."""
    from textpipe import pipeline, sentences  # noqa: F401

    sentences.split_sentences("One sentence. And another one.")


def _warm_spare() -> None:
    """Starts one spare worker ahead of time, once per pool. Called when a
    book has to wait: the user may open it any moment."""
    global _warmed, _warming
    pool = get_pool()
    if _spare == 0 or _warmed is pool:
        return

    async def warm() -> None:
        try:
            await run_in_pool(_load_models)
        except Exception:
            _log.warning("couldn't start the spare extraction worker", exc_info=True)

    _warmed = pool
    _warming = asyncio.create_task(warm())


def get_pool() -> ProcessPoolExecutor:
    _ensure_pool()
    assert _pool is not None
    return _pool


@contextlib.contextmanager
def _in_use() -> Iterator[None]:
    """Keeps the pool while work is running or waiting for it. When the last
    user leaves, the idle countdown starts; the next one stops it. Event
    loop only, like everything that touches `_pool`."""
    usage = _usage
    if usage is None:
        raise RuntimeError("extraction process pool not initialized")
    usage.cancel_timer()
    usage.users += 1
    try:
        yield
    finally:
        usage.users -= 1
        if usage.users == 0 and usage is _usage:
            usage.timer = asyncio.get_running_loop().call_later(POOL_IDLE_S, _retire_pool, usage)


def _retire_pool(usage: _Usage) -> None:
    """Ends the idle workers and the Manager. The module forgets them first,
    with no `await` in between, so an import arriving while they close
    simply starts new ones."""
    global _pool, _slots, _manager, _warmed
    if usage is not _usage or usage.users:
        return
    usage.timer = None
    import_preview.close()
    pool, _pool, _slots, _warmed = _pool, None, None, None
    if pool is not None:
        pool.shutdown(wait=False)
    # Only busy if a cancelled extraction is still starting a Manager; then
    # that one stays until the next time.
    if _manager_lock.acquire(blocking=False):
        try:
            manager, _manager = _manager, None
        finally:
            _manager_lock.release()
        if manager is not None:  # waits for its process: not on the loop
            asyncio.get_running_loop().run_in_executor(None, manager.shutdown)


def _replace_broken_pool(broken: ProcessPoolExecutor) -> None:
    """When one worker process dies (the OOM killer; pdfium is C++ and a bad
    PDF can crash it), `concurrent.futures` marks the whole pool broken and
    every later submit fails with `BrokenProcessPool`. Swap in a fresh pool.
    Only if `broken` is still the current one: several extractions that ran
    in the same broken pool all call this, and only the first replaces it.
    Runs on the event loop with no `await`, so it can't interleave."""
    global _pool
    if _pool is not broken:
        return
    _log.warning("an extraction worker process died; starting a new process pool")
    broken.shutdown(wait=False, cancel_futures=True)
    _pool = _new_pool()


async def run_in_pool(fn: Any, *args: Any) -> Any:
    """`loop.run_in_executor(get_pool(), fn, *args)`, but if the pool is (or
    breaks while running it) broken, replace it and try once more. The
    second `BrokenProcessPool` propagates: then `fn` itself very likely
    killed its worker."""
    with _in_use():
        return await _run_in_pool(fn, *args)


async def _run_in_pool(fn: Any, *args: Any) -> Any:
    loop = asyncio.get_running_loop()
    pool = get_pool()
    try:
        return await loop.run_in_executor(pool, fn, *args)
    except BrokenProcessPool:
        if shutdown.is_shutting_down():
            raise
        _replace_broken_pool(pool)
    pool = get_pool()
    try:
        return await loop.run_in_executor(pool, fn, *args)
    except BrokenProcessPool:
        _replace_broken_pool(pool)  # so the next book gets a working pool
        raise


def get_manager() -> SyncManager:
    """The shared Manager, started on first use (and again if its process
    died). Blocks while the Manager process spawns, so call it from an
    executor thread, not the loop."""
    global _manager
    if _usage is None:
        raise RuntimeError("extraction process pool not initialized")
    with _manager_lock:
        process = getattr(_manager, "_process", None)
        if _manager is not None and process is not None and not process.is_alive():
            _log.warning("the extraction progress Manager process died; starting a new one")
            _manager = None
        if _manager is None:
            manager = SyncManager(ctx=multiprocessing.get_context("spawn"))
            manager.start(exit_with_parent)
            _manager = manager
        return _manager


_SOURCE_EXTENSIONS = ("pdf", "epub", "mobi", "docx", "md", "txt")


def source_extension(filename: str) -> str:
    """The format a file's name claims, as its `source.<ext>` is called."""
    ext = filename_name(filename).suffix.lower().lstrip(".")
    return "md" if ext == "markdown" else ext


# Enough of a file's start to tell the formats with magic bytes apart: a PDF
# starts with "%PDF", a zip (EPUB, Word) with "PK", and a MOBI is a Palm
# database whose type and creator follow a 60-byte header.
SNIFF_BYTES = 68


def sniff_head(head: bytes) -> str | None:
    """What a file's first `SNIFF_BYTES` say it is: "pdf", "mobi", "zip"
    (an EPUB or a Word document: `sniff_zip` tells which) or `None` (text,
    or something not supported)."""
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "zip"
    if head[60:68] == b"BOOKMOBI":
        return "mobi"
    return None


def sniff_zip(path: Path) -> str | None:
    """"epub" or "docx" for a zip, by what it holds; `None` for any other
    zip, or one that can't be read."""
    import zipfile

    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
    except (OSError, zipfile.BadZipFile):
        return None
    if "mimetype" in names or "META-INF/container.xml" in names:
        return "epub"
    if "word/document.xml" in names:
        return "docx"
    return None


def sniff_format(path: Path) -> str | None:
    """A file's format by its content rather than its name (#204): an EPUB
    called `.pdf` is an EPUB. `None` when the content doesn't say (text and
    Markdown have no magic bytes) or the file can't be read."""
    try:
        with path.open("rb") as f:
            head = f.read(SNIFF_BYTES)
    except OSError:
        return None
    kind = sniff_head(head)
    return sniff_zip(path) if kind == "zip" else kind


def source_path(doc_dir: Path) -> Path:
    """Returns the doc's stored source file -- `source.<ext>`,
    whichever of `_SOURCE_EXTENSIONS` exists on disk -- so every call site that used
    to hardcode `source.pdf` (upload, reextract, backfill, export) can
    support every input format without duplicating this lookup. Raises
    `FileNotFoundError` if none exists (a doc dir that was never fully
    written, or was deleted out from under a concurrent request)."""
    for ext in _SOURCE_EXTENSIONS:
        candidate = doc_dir / f"source.{ext}"
        if candidate.exists():
            return candidate
    raise FileNotFoundError(f"no source file in {doc_dir}")


def resolve_title(current_title: str, extracted_title: str, title_override: str | None = None) -> str:
    """`documents.title` starts out as the upload filename stem (set by the
    upload endpoint before extraction has even run). Once extraction
    finishes, prefer textpipe's title -- PDF `/Title` metadata, or its own
    first-heading-box fallback, see `textpipe.pipeline._guess_title` --
    whenever it's non-empty and actually different from what's already
    stored. Shared with `app.main`'s startup backfill migration so both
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

    # A re-extraction must not leave behind images from the previous run
    # that the new text.json no longer references (e.g. a figure removed
    # between textpipe versions, or a document that just changed) --
    # `pipeline._finalize_images` only ever adds/skips-if-present, it never
    # removes, so the directory is cleared first. A no-op for a fresh
    # upload (the directory doesn't exist yet).
    shutil.rmtree(images_dir, ignore_errors=True)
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

    total_words = sum(language.count_words(b.text) for b in document_text.blocks)
    return {
        "title": document_text.title,
        "page_count": document_text.page_count,
        "chapter_count": len(document_text.chapters),
        "chunk_count": len(chunks),
        "total_words": total_words,
        "text_damaged": damage.is_damaged(b.text for b in document_text.blocks),
        "language": document_text.language,
    }


def _generate_cover(source_file_path: Path, doc_dir: Path) -> str | None:
    """Dispatches on `source_file_path`'s suffix to `textpipe.covers`
    (same pdf-vs-epub dispatch this file already does elsewhere), writes
    `doc_dir/cover.<ext>` if a cover was found, and returns the extension
    written (or `None` if no cover could be generated). Any stale
    `cover.*` is removed first -- extension or cover-presence can change
    between (re-)extractions of the same doc, and a leftover file from a
    previous run must not linger next to (or instead of) a fresh one.

    Shared body for both call sites: `_extract_cover_in_worker` (used from
    the extraction process pool, by `run_extraction`) and `backfill_covers`
    below (which runs synchronously in-process, before the pool even
    exists -- see its own docstring). `textpipe.covers`' two functions are
    already fully defensive (broad try/except, log+return `None` on any
    failure) -- nothing here needs its own try/except beyond that.
    """
    from textpipe import covers as _covers

    for stale in doc_dir.glob("cover.*"):
        try:
            stale.unlink()
        except OSError:
            pass

    suffix = source_file_path.suffix.lower()
    if suffix == ".pdf":
        result = _covers.extract_pdf_cover(source_file_path)
    elif suffix.lstrip(".") in _SOURCE_EXTENSIONS:
        result = _covers.extract_epub_cover(source_file_path)
    else:
        result = None
    if result is None:
        return None

    data, ext = result
    # Never (re)create the folder: the document is `ready` before its cover
    # is made, so it can be deleted in between (a "listen only" book is
    # removed for good at once), and a mkdir here left an orphan
    # `docs/<id>/` holding only the cover.
    if not doc_dir.is_dir():
        return None
    try:
        (doc_dir / f"cover.{ext}").write_bytes(data)
    except FileNotFoundError:  # deleted between the check and the write
        return None
    return ext


def _extract_cover_in_worker(source_file_path: str, doc_dir: str) -> str | None:
    """Picklable wrapper around `_generate_cover` for the extraction
    process pool -- cover rendering is CPU-bound like the rest of
    extraction (PDF page render / EPUB zip read + image decode), so it
    runs in a worker process rather than blocking the event loop, exactly
    like `_run_pipeline_in_worker` above."""
    return _generate_cover(Path(source_file_path), Path(doc_dir))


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
) -> None:
    """Drives one document's extraction end to end. Fire-and-forget from the
    upload endpoint (`asyncio.create_task`); updates `documents`/`jobs` and
    publishes `extract.progress` / `extract.done` / `extract.failed` on the
    doc's SSE topic as it goes.

    Waits for one of the admission slots first (see `_slots`);
    the doc stays `uploaded` ("queued" in the UI) until then.

    `engines` (the app's `EngineManager`), when given, lets a document's
    first extraction switch it to a voice in its language (see
    `doc_language.choose_voice`); re-extraction leaves it out.

    `scheduler`, when given, lets a first extraction open a long book as
    soon as its first chapters are done (`_open_early`); re-extraction
    leaves it out, its book has a complete text already.
    """
    with _in_use():  # the books waiting for a slot count too
        preview: asyncio.Task[None] | None = None
        # A book restored from a backup was complete, but has no cover yet.
        if scheduler is not None and (not any(doc_dir.glob("cover.*")) or not await _was_complete(db, doc_id)):
            preview = asyncio.create_task(import_preview.run(db, bus, doc_id, doc_dir, source_file_path))
        try:
            slots = get_slots()
            if slots.full:
                _warm_spare()
            async with slots.hold(doc_id):
                try:
                    await _run_extraction_admitted(
                        db=db, bus=bus, doc_id=doc_id, doc_dir=doc_dir,
                        source_file_path=source_file_path, opts_dict=opts_dict, engines=engines,
                        scheduler=scheduler, make_cover=preview is None,
                    )
                finally:
                    early_text.closed(doc_id)
            if preview is not None:
                await preview
        finally:
            if preview is not None and not preview.done():
                preview.cancel()
                await asyncio.gather(preview, return_exceptions=True)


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
) -> None:
    job_id = f"job-{uuid.uuid4().hex[:12]}"
    now = _now_iso()
    async with db.transaction() as tx:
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
    manager = await loop.run_in_executor(None, get_manager)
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
        result = await run_in_pool(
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
        if scheduler is not None:
            scheduler.invalidate_doc(doc_id)
    except BrokenProcessPool:
        # `run_in_pool` already tried it twice in a fresh pool.
        error = (
            f"Kotoba's text reader crashed on this file ({source_file_path.name}): "
            "it may be damaged, or too big for this computer's memory"
        )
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
        try:
            await mixed_voices.settle_doc(db, doc_id)
        except Exception:
            _log.warning("checking the audio rows of document %s failed", doc_id, exc_info=True)
        (doc_dir / bookmarks.ANCHOR_FILE).unlink(missing_ok=True)  # the text is here now
        early_text.closed(doc_id)  # only now: `readable` must not drop out in between
        # Author / series from the source file (overrides stay untouched).
        from app.services import book_details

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
        # the cover below. Imported lazily: library_sync imports
        # services/documents.py, which imports this module.
        if doc_row is not None and doc_row["library_book_id"]:
            try:
                from app.services import koreader_sidecar
                from app.services.library_sync import resolve_configured_library

                library_path = await resolve_configured_library(db)
                await koreader_sidecar.apply_sidecar(db, doc_id, doc_row["library_book_id"], library_path)
            except Exception:
                _log.warning("KOReader sidecar import failed for document %s", doc_id, exc_info=True)

        if not make_cover:  # `import_preview` does
            return
        # Best-effort cover thumbnail for the library grid -- never allowed
        # to fail extraction itself (already `ready`/committed above), so
        # any failure here just logs a warning and leaves the doc
        # coverless (see `_generate_cover`'s docstring / the module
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
            cover_ext = await run_in_pool(_extract_cover_in_worker, str(source_file_path), str(doc_dir))
            if cover_ext is not None:
                cover_payload = {"doc_id": doc_id}
                await bus.publish(f"doc:{doc_id}", "cover.ready", cover_payload)
                # Also on the global topic -- see the matching comment on
                # `extract.done` above; same reasoning applies here.
                await bus.publish(GLOBAL_TOPIC, "cover.ready", cover_payload)
        except Exception:
            _log.warning("cover generation failed for document %s", doc_id, exc_info=True)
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


async def backfill_titles(db: Database, docs_dir: Path) -> int:
    """One-off, idempotent backfill for docs extracted before `resolve_title`
    started being applied in `run_extraction`: for every `ready` doc whose
    title still equals its filename stem, re-derive the title from its
    already-written `data/docs/<id>/text.json` (no re-extraction needed).
    A PDF's leftover title ("Microsoft Word - 10000.doc", from before
    `textpipe.pdf_info`) becomes the filename stem, unless the user typed it.
    Called once at app startup (see `app.main`'s lifespan). Returns the
    number of documents updated, purely so the caller can log it."""
    from textpipe.pdf_info import pdf_title

    cur = await db.execute("SELECT id, title, filename, title_override FROM documents WHERE status = 'ready'")
    rows = await cur.fetchall()
    new_titles: list[tuple[str, str, str]] = []  # (new, id, old)
    for row in rows:
        doc_id, title, filename = row["id"], row["title"], row["filename"]
        stem = filename_name(filename).stem or "Untitled"
        if title == "source" and stem != "source":
            # Repair the on-disk-stem bug: `_guess_title` used to fall back
            # to `Path(pdf_path).stem`, and the API always ran it on the
            # stored copy `data/docs/<id>/source.pdf` -- so any doc with no
            # metadata/heading title got the literal title "source"
            # regardless of its real filename. There's no real extracted
            # title to recover here (text.json's own "title" field carries
            # the same stale "source" value), so just use the filename stem.
            new_titles.append((stem, doc_id, title))
            continue
        is_pdf = filename_name(filename).suffix.lower() == ".pdf"
        if is_pdf and not row["title_override"] and title != stem:
            cleaned = pdf_title(title) or stem
            if cleaned != title:
                new_titles.append((cleaned, doc_id, title))
                continue
        if title != stem:
            continue  # already has a real title (either updated already, or user-set)
        text_path = docs_dir / doc_id / "text.json"
        if not text_path.exists():
            continue
        try:
            extracted_title = json.loads(text_path.read_text(encoding="utf-8")).get("title", "")
        except (OSError, ValueError):
            continue
        if is_pdf:
            extracted_title = pdf_title(extracted_title)
        new_title = resolve_title(title, extracted_title)
        if new_title != title:
            new_titles.append((new_title, doc_id, title))
    if new_titles:
        async with db.transaction() as tx:
            await tx.executemany("UPDATE documents SET title = ? WHERE id = ? AND title = ?", new_titles)
    return len(new_titles)


async def backfill_covers(db: Database, docs_dir: Path) -> int:
    """One-off, idempotent backfill for docs whose directory predates the
    cover-thumbnail feature: for every document row, generates
    `data/docs/<id>/cover.<ext>` from its already-stored `source.pdf`/
    `source.epub` if one doesn't already exist. Called once at app
    startup (see `app.main`'s lifespan), right after `backfill_titles` --
    deliberately BEFORE `extraction.init_pool()` runs, so unlike
    `run_extraction`'s own cover generation (which always goes through the
    extraction process pool), this calls `_generate_cover` directly,
    synchronously, in-process. That's fine: this is a startup-only cost,
    a doc that already has a cover skips almost for free (one `Path.glob`
    call, no textpipe import even needed), and a single page render / EPUB
    image fetch is only a few hundred ms (see `textpipe.covers`).

    Idempotent the same way `backfill_titles` is: a doc that already has a
    `cover.*` file (generated by this backfill, or by a normal
    `run_extraction`) is skipped, so re-running this is a no-op for it.
    Best-effort per doc -- a missing/unreadable source file, or a source
    with no findable cover, just skips that doc; never raises. Returns the
    number of covers actually generated, matching `backfill_titles`'s
    return-count convention."""
    # Unfinished imports get theirs from `import_preview`.
    cur = await db.execute("SELECT id FROM documents WHERE status NOT IN ('uploaded', 'extracting')")
    rows = await cur.fetchall()
    generated = 0
    for row in rows:
        doc_id = row["id"]
        doc_dir = docs_dir / doc_id
        if any(doc_dir.glob("cover.*")):
            continue
        try:
            src = source_path(doc_dir)
        except FileNotFoundError:
            continue
        if _generate_cover(src, doc_dir) is not None:
            generated += 1
    return generated


async def backfill_normalization_fixes(db: Database, docs_dir: Path) -> int:
    """Idempotent repair of stored chunks after textpipe / pronunciation
    changes. For every chunk it (1) applies each fix in `_TEXT_FIXES` to
    `normalized_text` (apostrophe lookalikes between letters, which Kokoro's
    G2P spells out letter by letter; regnal Roman numerals, "Henry VIII" ->
    "Henry the Eighth") and (2) recomputes `text_hash` with
    `pronunciation.chunk_hash` -- sha256 of the normalized text, plus the
    pronunciation version for chunks containing a name the Kokoro names layer
    pronounces differently. Chunks whose text or hash changes lazily read as
    pending (cached audio is keyed by the sidecar's `text_hash` vs the
    chunk's current one: `audio_store.status()` / `_chunk_ready`), so exactly
    those, and only those, are re-synthesized when next requested or
    scheduled; a chunk currently being streamed keeps its open file.

    A chunk stored before chunks recorded their language gets the book's
    language; in a book that isn't English it is then re-normalized from
    `text`, which leaves numbers, years and times as written instead of
    spelled out in English (`textpipe.normalize`). The English-only fixes
    are applied to English (or unknown-language) chunks only.

    Idempotent: every fix is a pure function whose output it leaves alone,
    and the hash is a pure function of the text; a doc with nothing to change
    is skipped after one JSON read. `chunks.json` is rewritten atomically
    (tmp + replace). Best-effort per doc; never raises. Returns the number
    of chunks changed."""
    from textpipe.normalize import (
        fix_apostrophes,
        fix_regnal_numerals,
        is_english,
        normalize,
        reads_otherwise,
    )

    fixes = (fix_apostrophes, fix_regnal_numerals)
    # Dash rewrites ("Sykes–Picot" -> "Sykes-Picot", "1914–18" -> "... to ...")
    # can't be applied to already-normalized text (the dash was long since
    # turned into ", "), so chunks whose DISPLAY text has an unspaced dash
    # between letters or digits are re-normalized from `text`. normalize() is
    # deterministic, so this is idempotent, and timings.py requires
    # normalize(text) == normalized_text anyway.
    dash_re = re.compile(
        r"(?<=[^\W_])[\u2012\u2013\u2015\u2212](?=[^\W_])|(?<=\d)-(?=\d)"
    )
    # The same goes for a number glued to the letter before it: "H2O" used to
    # become "Htwo O", which no longer shows where the number was.
    # And for the rules that came later (money, fractions, minus, "St."): `reads_otherwise`.
    glued_number_re = re.compile(r"[^\W\d_][$]?\d")
    cur = await db.execute("SELECT id, COALESCE(language_override, language) AS language FROM documents")
    rows = await cur.fetchall()
    changed_total = 0
    for row in rows:
        doc_dir = docs_dir / row["id"]
        path = doc_dir / "chunks.json"
        try:
            raw = path.read_text(encoding="utf-8")
            chunks = json.loads(raw)
            changed = 0
            tagged = False
            for c in chunks:
                nt = c.get("normalized_text")
                if not isinstance(nt, str):
                    continue
                src = c.get("text")
                renormalize = added_language = False
                if "language" not in c:
                    c["language"] = row["language"]
                    renormalize = not is_english(row["language"])
                    added_language = True
                fixed = nt
                if is_english(c["language"]):
                    for fix in fixes:
                        fixed = fix(fixed)
                if isinstance(src, str) and (renormalize or dash_re.search(src) or glued_number_re.search(src) or reads_otherwise(src, c["language"])):
                    fixed = normalize(src, c["language"]).text
                want = pronunciation.chunk_hash(fixed)
                tagged = tagged or added_language  # saved, but its audio still fits
                if fixed != nt or c.get("text_hash") != want:
                    c["normalized_text"] = fixed
                    c["text_hash"] = want
                    changed += 1
            if not changed and not tagged:
                continue
            chunk_store.write_dir_sync(doc_dir, chunks)
            changed_total += changed
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return changed_total


# Kept for callers/tests that used the old name.
backfill_apostrophes = backfill_normalization_fixes


def filename_name(filename: str) -> PurePosixPath:
    """An uploaded file's name as a path with no directory or drive: the
    part after the last `/` or `\\`, read the same way on every OS. A
    `Path(filename)` on Windows would read `a:b.pdf` as drive `a:` plus
    `b.pdf` (titling the book "b")."""
    return PurePosixPath(filename.replace("\\", "/").rsplit("/", 1)[-1])


def title_from_filename(filename: str) -> str:
    """What to call a book until (or unless) its file says. Names with a
    ` -- ` separated catalogue entry ("Title_ Subtitle -- Author -- 2017 --
    Publisher -- ...") keep the title only, and an underscore that stands for
    a character file names can't have is put back: "Rome_ Climate" is "Rome:
    Climate". A name without spaces is left alone."""
    stem = filename_name(filename).stem
    title = stem
    if " " in title:
        parts = re.split(r"\s+--\s+", title)
        if len(parts) >= 3:
            title = parts[0]
        title = re.sub(r"(?<=\w)_(?= )", ":", title)
        title = re.sub(r"(?<=\w)_s\b", "'s", title)
        title = title.strip(" _")
    return title or stem or "Untitled"


def delete_doc_dir(doc_dir: Path) -> None:
    chunk_store.invalidate_dir(doc_dir)
    if doc_dir.exists():
        audio_store.remove_tree(doc_dir)


def _now_iso() -> str:
    import datetime

    return datetime.datetime.now(datetime.timezone.utc).isoformat()
