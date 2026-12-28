"""FastAPI app entrypoint.

M2 scope: documents (upload/extract/text/chunks/settings/position) + SSE,
on top of M0's `/api/health` + `/api/engines`. The lifespan opens the
SQLite connection, starts the extraction process pool, and starts the
engine-status poller; it also serves the built SPA (`apps/web`'s `dist/`,
copied to `STATIC_DIR` by the Dockerfile — default `/app/static`) with an
SPA fallback to `index.html` for any non-`/api` path, so client-side
routing (`#/doc/<id>`) works on a hard reload too.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import math
import os
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from app.config import allow_newer_schema, get_api_token, get_data_dir, get_db_path, get_docs_dir, load_engine_configs
from app import json_body, openapi_errors
from app.db import open_db
from app.routers import audio, bookmarks, collections, documents, engines, events, exports, learning, library, phone, settings, stats, storage
from app.routers import backup as backup_router
from app.routers import generation as generation_router
from app.routers import lifecycle
from app.routers import models as models_router
from app.security import LocalGuardMiddleware, warn_if_no_token
from app.services import (
    audio_retention, audio_store, body_start, book_details, doc_language, extraction, generation, library_scan,
    library_sync, mixed_voices, text_damage, trash,
)
from app.services import backup, disk_space
from app.services import shutdown as shutdown_state
from app.services import export as export_service
from app.services.documents import requeue_interrupted_extractions
from app.services.engine_scaler import EngineScaler
from app.services.host_load import HostLoad, available_memory
from app.services.engine_speed import EngineSpeed
from app.services.engines import EngineManager
from app.services.learning import dictionary
from app.services.learning.editions import LearningEditions
from app.services.voice_models import VoiceModels
from app.services.events import EventBus
from app.services.scheduler import Scheduler, reclassify_stale_degraded_chunks, reconcile_stale_synthesizing

STATIC_DIR = Path(os.environ.get("STATIC_DIR", str(Path(__file__).parent.parent / "static")))

_log = logging.getLogger(__name__)

# How often the recycle-bin purge loop below checks for documents past
# `trash.TRASH_RETENTION_DAYS` -- hourly precision is plenty against a
# 7-day window, and cheap enough to just always run (unlike the library
# sync task, this isn't gated on a configured library folder: plain
# uploads need purging too).
TRASH_PURGE_INTERVAL_S = 3600


async def _run_startup_library_sync(app: FastAPI) -> None:
    """Best-effort auto-import of the configured library folder at API
    startup -- scheduled as a background task (see the lifespan below) so
    a slow scan/import of a large folder never blocks the app from coming
    up. Every failure (folder no longer resolvable, a per-file import
    error, anything else) is logged, never raised -- this must not be able
    to crash the app it's just trying to keep in sync.

    A folder that doesn't answer (a network share that hangs or dropped)
    fails it after `library_io.STALL_TIMEOUT_S` at most, without holding up
    anything else; `library_sync` then tries again until it answers (#251).
    """
    try:
        result = await library_sync.sync_library(app)
        _log.info(
            "library startup sync: imported=%d skipped=%d errors=%d (total=%d)",
            result.imported,
            result.skipped,
            result.errors,
            result.total,
        )
    except library_scan.LibraryUnreachable as exc:
        _log.warning("library startup sync gave up: %s -- it is tried again until it answers", exc.detail)
    except library_scan.LibraryScanError as exc:
        _log.warning("library startup sync skipped: %s", exc.detail)
    except Exception:
        _log.warning("library startup sync failed", exc_info=True)


async def _trash_purge_loop(app: FastAPI) -> None:
    """Runs `trash.purge_expired` once immediately, then every
    `TRASH_PURGE_INTERVAL_S` -- started unconditionally in the lifespan
    below and cancelled on shutdown, same pattern as the library sync
    task. A failed purge attempt is logged and retried on the next tick
    rather than raised -- this must not be able to crash the app."""
    while True:
        try:
            result = await trash.purge_expired(app)
            if result.purged or result.errors:
                _log.info("trash purge: purged=%d errors=%d", result.purged, result.errors)
        except Exception:
            _log.warning("trash purge failed", exc_info=True)
        try:
            # Export files nothing references any more (see the docstring).
            if removed := await export_service.sweep_orphan_exports(app.state.db):
                _log.info("removed %d orphaned export files", removed)
        except Exception:
            _log.warning("orphaned export sweep failed", exc_info=True)
        await asyncio.sleep(TRASH_PURGE_INTERVAL_S)


async def _remove_saved_padded_opus() -> None:
    try:
        removed = await asyncio.to_thread(audio_store.remove_saved_padded_opus_sync)
    except Exception:
        _log.warning("removing saved padded .opus copies failed", exc_info=True)
        return
    if removed and removed[0]:
        _log.info("removed %d saved padded .opus copies (%.1f MB)", removed[0], removed[1] / 1e6)


async def _compact_sidecars() -> None:
    try:
        done = await asyncio.to_thread(audio_store.compact_sidecars_sync)
    except Exception:
        _log.warning("compacting word-timing sidecars failed", exc_info=True)
        return
    if done and done[0]:
        _log.info("compacted %d word-timing files: %.1f MB -> %.1f MB", done[0], done[1] / 1e6, done[2] / 1e6)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # The flag is process-wide and set at the end of every lifespan; a new
    # app in the same process (tests start many) must not inherit it, or
    # every real failure is recorded as a shutdown interruption.
    shutdown_state.reset()
    unwatch_signals = shutdown_state.watch_signals()
    warn_if_no_token(get_api_token())
    # A restore prepared by the previous run takes effect here, while nothing
    # has the library open (services/backup.py).
    restored = await asyncio.to_thread(backup.apply_pending_restore, get_data_dir())
    try:
        app.state.db = await open_db(get_db_path(), allow_newer=allow_newer_schema())
    except Exception:
        if not restored or not await asyncio.to_thread(backup.roll_back, get_data_dir()):
            raise
        _log.exception("the restored library couldn't be opened; went back to the previous one")
        restored = False
        app.state.db = await open_db(get_db_path(), allow_newer=allow_newer_schema())
    # The library's format, for /api/health: the desktop's version picker
    # compares it with a release's (#320). Above SCHEMA_VERSION only when a
    # downgrade was forced (#317).
    app.state.library_schema = int((await app.state.db.execute_fetchall("PRAGMA user_version"))[0][0])
    # Before the engines are asked for their voices, so they list these too.
    await asyncio.to_thread(backup.install_voices, get_data_dir())
    app.state.backup = backup_router.BackupJobs(restored)
    app.state.bus = EventBus()
    app.state.now_playing = None
    app.state.background_tasks = set()

    # One-off idempotent backfill: docs extracted before documents.title
    # started tracking the PDF's own title (see extraction.resolve_title)
    # get it applied retroactively from their already-written text.json.
    await extraction.backfill_titles(app.state.db, get_docs_dir())

    # One-off idempotent backfill: docs whose directory predates the
    # cover-thumbnail feature get a cover.<ext> generated from their
    # already-stored source.pdf/source.epub -- see backfill_covers'
    # docstring for why this runs synchronously, before init_pool() below.
    await extraction.backfill_covers(app.state.db, get_docs_dir())

    # One-off idempotent backfill of author / series metadata for books
    # extracted before those columns existed (reads only the stored source
    # file's metadata, no extraction).
    try:
        await book_details.backfill(app.state.db, get_docs_dir())
    except Exception:
        _log.warning("author/series metadata backfill failed", exc_info=True)

    # Idempotent repair of stored chunks: apostrophe lookalikes (U+02BC etc.)
    # between letters get U+2019, regnal numerals ("Henry VIII") are spelled
    # out, and text_hash gets the pronunciation version for chunks with names
    # the Kokoro names layer changes; changed chunks' cached audio goes stale
    # and is re-synthesized.
    await extraction.backfill_normalization_fixes(app.state.db, get_docs_dir())

    # One-off idempotent repair for chunks the synthesis guard mislabeled
    # `degraded` while it bounded duration against the source `text`
    # instead of `normalized_text` (see scheduler/__init__.py's GUARD_* comment).
    await reclassify_stale_degraded_chunks(app.state.db)
    # Rows a previous run left "synthesizing" (see the function's docstring).
    await reconcile_stale_synthesizing(app.state.db)

    extraction.init_pool()

    app.state.engines = EngineManager(app.state.bus, load_engine_configs())
    app.state.engines.speed = EngineSpeed(get_data_dir())
    app.state.engines.keep_known_in(get_data_dir() / "engine_voices.json")
    await app.state.engines.start()
    # Voice models (ADR 0038): which are downloaded, and which engines
    # should run now (only while something needs them).
    app.state.models = VoiceModels(app.state.engines, app.state.db, app.state.bus)
    await app.state.models.start()

    # The Queue page's "waiting for another app" banner follows VRAM pressure.
    app.state.engines.on_pressure_change = lambda: generation.refresh_and_publish(app)
    # A full disk (#243) and room again reach the player and the Queue page
    # the same way.
    disk_space.reset()
    disk_space.add_listener(lambda: generation.refresh_and_publish(app))
    # A data folder Kotoba can't write to (#244) used to go unnoticed at
    # start: say so now, once, rather than with every failed write later.
    if (problem := await disk_space.check_writable(app.state.db)) is not None:
        _log.error("at start: %s", problem)

    app.state.scheduler = Scheduler(app.state.db, app.state.bus, app.state.engines)
    await app.state.scheduler.start()
    # Automatic engine pool size (the desktop acts on it; see the module).
    app.state.scaler = EngineScaler(
        app.state.engines, app.state.scheduler, app.state.db, app.state.bus, host_load=HostLoad(),
        available_memory=available_memory,
    )
    app.state.scaler.start()
    # A3.4: a queued document that finishes generating on its own leaves
    # the generation queue on its own too -- see `services/generation.py::
    # handle_doc_complete` and `Scheduler.add_completion_listener`'s
    # docstring for why this is a callback rather than an import (the
    # scheduler never needs to know `generation.py`, or `app`, exist).
    app.state.scheduler.add_completion_listener(
        lambda doc_id: generation.handle_doc_complete(app, doc_id)
    )
    # Queued books already fully prepared (e.g. their last chunk's status
    # was only just repaired above) complete now instead of sitting in the
    # queue at 100% forever: completion otherwise only fires as a chunk lands.
    await app.state.scheduler.complete_finished_queued_docs()

    # A queued book whose last remaining parts failed shows up as "failed".
    app.state.scheduler.add_stuck_listener(lambda doc_id: generation.refresh_and_publish(app))

    # Per-book 'stream' audio mode (ADR 0033): drop a stream book's audio as
    # soon as another book becomes the playing one.
    app.state.scheduler.add_activation_listener(
        lambda doc_id: audio_retention.schedule_stream_purge(app, except_doc_id=doc_id)
    )

    # Auto-import the configured library folder once at startup, in the
    # background -- fired here (after the DB is open and the extraction
    # pool is initialized) rather than blocking `yield` on it, since a
    # large folder's first sync could otherwise noticeably delay the app
    # coming up. Tracked on `app.state` (not the general `background_tasks`
    # set) so it's specifically what gets cancelled/awaited on shutdown
    # below -- important for the test suite, which starts/stops this
    # lifespan once per test. `None` (the default: no folder configured
    # yet) means no task is ever created.
    # Docs left mid-extraction by the previous process (see
    # requeue_interrupted_extractions) go back through the normal
    # extraction path before the library sync below adds more.
    requeued = await requeue_interrupted_extractions(app)
    if requeued:
        _log.info("re-queued %d interrupted extraction(s) from the previous run", requeued)

    try:
        await mixed_voices.resume(app)
    except Exception:
        _log.warning("going on with parts in another voice failed", exc_info=True)

    # Reference editions being matched or translated go on where they were.
    app.state.dictionary_jobs = {}
    app.state.dictionary_tries = {}
    await asyncio.to_thread(dictionary.clean_up)
    app.state.editions = LearningEditions(app.state.db, app.state.bus)
    await app.state.editions.start()

    app.state.library_sync_task = None
    settings_cur = await app.state.db.execute("SELECT library_folder_path, opus_bitrate_kbps FROM settings WHERE id = 1")
    settings_row = await settings_cur.fetchone()
    if settings_row:
        audio_store.set_opus_bitrate_kbps(settings_row["opus_bitrate_kbps"])
    if settings_row and settings_row["library_folder_path"]:
        app.state.library_sync_task = asyncio.create_task(_run_startup_library_sync(app))

    app.state.trash_purge_task = asyncio.create_task(_trash_purge_loop(app))

    # Exports interrupted by the previous process (shutdown or crash) resume
    # under their original job ids.
    try:
        n_exports = await export_service.resume_interrupted_exports(
            db=app.state.db,
            bus=app.state.bus,
            engines=app.state.engines,
            background_tasks=app.state.background_tasks,
        )
        if n_exports:
            _log.info("resumed %d interrupted export(s) from the previous run", n_exports)
    except Exception:
        _log.warning("resuming interrupted exports failed", exc_info=True)

    # Audio nobody keeps (stream books, replaced voices): now, then again ~1 min
    # after startup and hourly.
    try:
        await audio_retention.purge_stream_docs(app)  # stream books keep nothing across restarts
    except Exception:
        _log.warning("stream audio purge at startup failed", exc_info=True)
    app.state.audio_cleanup_task = asyncio.create_task(audio_retention.cleanup_loop(app))
    # One-off: padded Ogg/Opus copies are made per request now; delete the
    # ones earlier versions saved (see audio_store.remove_saved_padded_opus_sync).
    # Same for the word-timing sidecars: rewrite old ones in the compact
    # format (audio_store.compact_sidecars_sync).
    # And the library a restore replaced, and which books are bad scans.
    for one_off in (
        _remove_saved_padded_opus(),
        _compact_sidecars(),
        asyncio.to_thread(backup.remove_previous, get_data_dir()),
        text_damage.run_backfill(app),
    ):
        task = asyncio.create_task(one_off)
        app.state.background_tasks.add(task)
        task.add_done_callback(app.state.background_tasks.discard)
    app.state.body_start_task = asyncio.create_task(body_start.run_backfill(app))
    fitting: set[asyncio.Task] = app.state.background_tasks

    def fit_voices() -> None:
        task = asyncio.create_task(doc_language.run_fit_voices(app))
        fitting.add(task)
        task.add_done_callback(fitting.discard)

    app.state.engines.on_voices_known = fit_voices
    app.state.language_task = asyncio.create_task(doc_language.run_backfill(app))

    try:
        yield
    finally:
        shutdown_state.mark_shutting_down()
        unwatch_signals()
        await app.state.backup.stop()
        await app.state.editions.stop()
        if app.state.library_sync_task is not None:
            app.state.library_sync_task.cancel()
            await asyncio.gather(app.state.library_sync_task, return_exceptions=True)
        await library_sync.stop_retry(app)
        app.state.body_start_task.cancel()
        await asyncio.gather(app.state.body_start_task, return_exceptions=True)
        app.state.language_task.cancel()
        await asyncio.gather(app.state.language_task, return_exceptions=True)
        app.state.audio_cleanup_task.cancel()
        await asyncio.gather(app.state.audio_cleanup_task, return_exceptions=True)
        app.state.trash_purge_task.cancel()
        await asyncio.gather(app.state.trash_purge_task, return_exceptions=True)
        await app.state.scaler.stop()
        await app.state.scheduler.stop()
        await app.state.engines.stop()
        if app.state.engines.speed is not None:
            app.state.engines.speed.save()
        pending = [t for t in app.state.background_tasks if not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            # Cancelling a task that's currently `await`ing an
            # ALREADY-RUNNING `loop.run_in_executor(pool, ...)` future
            # (e.g. `run_extraction`'s cover-generation tail, see
            # extraction.py -- it deliberately runs *after* a document is
            # already marked ready, so it's very often still in flight
            # right here) does NOT stop the underlying worker process:
            # `concurrent.futures.Future.cancel()` only succeeds for a
            # future that hasn't started yet, so the coroutine's
            # CancelledError is only actually delivered once that future
            # completes. Without giving pending tasks a chance to reach
            # that point first, `extraction.shutdown_pool()`'s
            # `wait=False` below abandons the still-running worker
            # process outright -- a leak that (harmlessly in production,
            # but consequentially under a test suite creating/tearing
            # down a pool per test) accumulates orphaned worker
            # processes. Bounded so a genuinely abandoned, still-slow
            # pipeline run can't hang shutdown indefinitely.
            await asyncio.wait(pending, timeout=10.0)
        extraction.shutdown_pool()
        await app.state.db.close()


app = FastAPI(title="Kotoba API", lifespan=lifespan)

# A 195k-word EPUB's `text.json`/`chunks.json` are ~4.7 MB each of highly
# compressible JSON, fetched on every document open -- gzip cuts that to a
# fraction of the size. `minimum_size=1024` skips compressing tiny
# responses (not worth the CPU).
#
# Nothing else needs to opt out explicitly: Starlette's `GZipMiddleware`
# already excludes `text/event-stream` (our SSE endpoints,
# `routers/events.py`) and `audio/*` (chunk `.opus` audio and `.m4b`/`.mp3`
# exports) by content-type via its `DEFAULT_EXCLUDED_CONTENT_TYPES`
# (starlette/middleware/gzip.py), and it never compresses
# `http.response.pathsend` messages -- how `FileResponse` (exports/audio
# downloads, including HEAD) serves files -- so both stream through
# untouched with no path-based exclusion needed here.
app.add_middleware(GZipMiddleware, minimum_size=1024)

# Added last so it is the outermost layer: Host/Origin checks and the
# per-launch bearer token (ADR 0029) run before anything else sees a request.
# FastAPI's own schema/doc pages sit outside /api/ but describe all of it:
# with a token they need it too (on Windows any local program can reach the
# api's loopback port, ADR 0037).
app.add_middleware(LocalGuardMiddleware, token=get_api_token, also=("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"))

app.include_router(engines.router)
app.include_router(models_router.router)
app.include_router(documents.router)
app.include_router(audio.router)
app.include_router(events.router)
app.include_router(phone.router)
app.include_router(phone.desktop_router)
app.include_router(exports.router)
app.include_router(storage.router)
app.include_router(settings.router)
app.include_router(library.router)
app.include_router(bookmarks.router)
app.include_router(collections.router)
app.include_router(learning.router)
app.include_router(stats.router)
app.include_router(generation_router.router)
app.include_router(backup_router.router)
app.include_router(lifecycle.router)
openapi_errors.install(app)


def _json_safe(value: Any) -> Any:
    """`value` with every NaN/Infinity turned into its string spelling, which
    strict JSON (what `JSONResponse` writes) can't carry as a number, and
    every lone surrogate in a string turned into U+FFFD, which UTF-8 can't
    carry (#262; `app/json_body.py` already turns such bodies away)."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, str):
        return json_body.without_surrogates(value)
    if isinstance(value, dict):
        return {_json_safe(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


@app.exception_handler(RequestValidationError)
async def request_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's own 422, except that a body holding NaN or Infinity (Python's
    `json.loads` accepts both) no longer makes it fail: its errors echo the
    input back, and encoding that raised a ValueError, so the client got a
    500 and a reset connection instead of the 422 (#202)."""
    return JSONResponse(status_code=422, content={"detail": _json_safe(jsonable_encoder(exc.errors()))})


def _storage_problem(exc: BaseException) -> disk_space.Kind | None:
    """What an HTTP request's error says about where Kotoba writes: the disk
    is full (#243), or the data folder or database is read-only (#244). Not
    a bare EACCES: reading a file Kotoba isn't allowed to is no such thing."""
    if disk_space.is_disk_full(exc):
        return "full"
    if isinstance(exc, sqlite3.OperationalError) and disk_space.is_not_writable(exc):
        return "not_writable"
    if isinstance(exc, OSError) and exc.errno == errno.EROFS:
        return "not_writable"
    return None


@app.exception_handler(OSError)
@app.exception_handler(sqlite3.OperationalError)
async def storage_error(_request: Request, exc: Exception) -> JSONResponse:
    """A write that failed because the disk is full (#243) or the data
    folder can't be written to (#244) is a 507 with plain words, not a bare
    500 "Internal Server Error": an upload, the player's padded audio, a
    setting, anything that saves. Every other error goes on to be the 500
    it always was."""
    kind = _storage_problem(exc)
    if kind is None:
        raise exc
    await (disk_space.report_full() if kind == "full" else disk_space.report_not_writable())
    return JSONResponse(status_code=507, content={"detail": disk_space.describe(kind=kind)})


if STATIC_DIR.exists():
    if (STATIC_DIR / "assets").exists():
        app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="static-assets")

    @app.get("/{full_path:path}")
    async def spa_fallback(full_path: str) -> FileResponse:
        """Serves the built SPA, falling back to `index.html` for any
        client-side route (`#/doc/<id>` is a hash route so this mostly
        matters for `/` and any future path-based routes)."""
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(404)
        candidate = (STATIC_DIR / full_path).resolve()
        if full_path and candidate.is_relative_to(STATIC_DIR.resolve()) and candidate.is_file():
            return FileResponse(candidate)
        # index.html names the content-hashed bundles, so it must be
        # revalidated: without this header a browser (or the desktop app's
        # Electron cache) heuristically keeps an old copy and runs the
        # previous release's JS against the new api.
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})
