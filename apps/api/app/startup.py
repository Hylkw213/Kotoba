"""What the api starts, in which order, and how it stops: `lifespan`.

Everything started here says right there how it is stopped (`stop`, an
`AsyncExitStack`), so stopping always is the exact reverse of starting. That
also goes for a start that fails halfway: what was running is stopped, and the
process can end (the database's threads would keep it alive).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Coroutine
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request

from app.config import allow_newer_schema, get_api_token, get_data_dir, get_db_path, get_docs_dir, load_engine_configs
from app.db import open_db
from app.models import SettingsUpdate
from app.routers import settings as settings_page
from app.routers.backup import BackupJobs
from app.security import warn_if_no_token
from app.services import (
    audio_locations, audio_moves, audio_retention, audio_store, backup, body_start, book_details, disk_space, doc_language, export,
    extraction_pool, generation, later_packages, library_files, library_scan, library_sync, quick_sentences, startup_repairs,
    text_damage, trash, voice_making,
)
from app.services import shutdown as shutdown_state
from app.services.background import running_tasks
from app.services.documents import requeue_interrupted_extractions
from app.services.engine_scaler import EngineScaler
from app.services.engine_speed import EngineSpeed
from app.services.engines import EngineManager
from app.services.events import EventBus
from app.services.host_load import HostLoad, available_memory
from app.services.learning import dictionary
from app.services.learning.editions import LearningEditions
from app.services.recordings.jobs import Recordings
from app.services.scheduler import Scheduler, reclassify_stale_degraded_chunks, reconcile_stale_synthesizing
from app.services.voice_models import VoiceModels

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
            if removed := await export.sweep_orphan_exports(app.state.db):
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


async def _after_restore(app: FastAPI) -> None:
    """Then moving books: what a restore brought goes back to its drive."""
    try:
        await asyncio.to_thread(backup.remove_previous, get_data_dir())
    finally:
        app.state.audio_moves.begin()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # The flag is process-wide and set at the end of every lifespan; a new
    # app in the same process (tests start many) must not inherit it, or
    # every real failure is recorded as a shutdown interruption.
    shutdown_state.reset()
    warn_if_no_token(get_api_token())
    later_packages.begin()
    async with AsyncExitStack() as stop:
        stop.callback(shutdown_state.watch_signals())
        try:
            await _open_library(app, stop)
            await _repair_books(app)
            await _start_extraction(app, stop)
            await _start_engines(app, stop)
            await _start_scheduler(app, stop)
            await _go_on_with_work(app, stop)
            await _start_upkeep(app, stop)
            yield
        finally:
            shutdown_state.mark_shutting_down()


def _run(stop: AsyncExitStack, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
    """A task that runs until it is done or the api stops."""
    task = asyncio.create_task(coro)

    async def end() -> None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    stop.push_async_callback(end)
    return task


async def _open_library(app: FastAPI, stop: AsyncExitStack) -> None:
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
    stop.push_async_callback(app.state.db.close)
    # The library's format, for /api/health: the desktop's version picker
    # compares it with a release's (#320). Above SCHEMA_VERSION only when a
    # downgrade was forced (#317).
    app.state.library_schema = int((await app.state.db.execute_fetchall("PRAGMA user_version"))[0][0])
    # Before the engines are asked for their voices, so they list these too.
    await asyncio.to_thread(backup.install_voices, get_data_dir())
    app.state.backup = BackupJobs(restored)
    await asyncio.to_thread(audio_locations.clean_up)
    app.state.bus = EventBus()
    app.state.now_playing = None
    app.state.background_tasks = set()
    app.state.on_book_read = library_sync.book_read
    await _prepare_library_files(app, bool(restored))
    # Before anything can make audio.
    row = await (await app.state.db.execute("SELECT opus_bitrate_kbps FROM settings WHERE id = 1")).fetchone()
    if row:
        audio_store.set_opus_bitrate_kbps(row["opus_bitrate_kbps"])


async def _prepare_library_files(app: FastAPI, restored: bool) -> None:
    """Handed the settings page's own functions: services don't use routers."""
    request = Request({"type": "http", "app": app, "headers": []})

    async def read() -> dict[str, Any]:
        return (await settings_page.get_settings(request)).model_dump()

    async def save(changed: dict[str, Any]) -> None:
        await settings_page.update_settings(SettingsUpdate.model_validate(changed), request)

    app.state.library_files = library_files.LibraryFiles(app, read, save)
    if restored:
        await app.state.library_files.library_was_restored()


async def _repair_books(app: FastAPI) -> None:
    """Before anything uses the books: what earlier versions, or a run that
    was cut off, left behind. All of it is idempotent. The window waits for
    this, so only what takes no time: reading every book's text goes on in the
    background (`_start_scheduler`, `_start_upkeep`)."""
    # One-off idempotent backfill of author / series metadata for books
    # extracted before those columns existed (reads only the stored source
    # file's metadata, no extraction).
    try:
        await book_details.backfill(app.state.db, get_docs_dir())
    except Exception:
        _log.warning("author/series metadata backfill failed", exc_info=True)

    # One-off idempotent repair for chunks the synthesis guard mislabeled
    # `degraded` while it bounded duration against the source `text`
    # instead of `normalized_text` (see scheduler/__init__.py's GUARD_* comment).
    await reclassify_stale_degraded_chunks(app.state.db)
    # Rows a previous run left "synthesizing" (see the function's docstring).
    await reconcile_stale_synthesizing(app.state.db)


async def _start_extraction(app: FastAPI, stop: AsyncExitStack) -> None:
    extraction_pool.init_pool()
    if later_packages.pending():  # else its processes are fine, and can be warm already
        later_packages.when_there(extraction_pool.renew_pool)
    stop.callback(lambda: extraction_pool.shutdown_pool())
    # Stopped before the pool: they use it.
    stop.push_async_callback(_stop_background_tasks, app)


async def _stop_background_tasks(app: FastAPI) -> None:
    # `running_tasks`: progress still being saved, say. The database closes next.
    pending = [t for t in app.state.background_tasks if not t.done()] + running_tasks()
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
        # that point first, `extraction_pool.shutdown_pool()`'s
        # `wait=False` abandons the still-running worker
        # process outright -- a leak that (harmlessly in production,
        # but consequentially under a test suite creating/tearing
        # down a pool per test) accumulates orphaned worker
        # processes. Bounded so a genuinely abandoned, still-slow
        # pipeline run can't hang shutdown indefinitely.
        await asyncio.wait(pending, timeout=10.0)


async def _start_engines(app: FastAPI, stop: AsyncExitStack) -> None:
    app.state.engines = EngineManager(app.state.bus, load_engine_configs())
    app.state.engines.speed = EngineSpeed(get_data_dir())
    app.state.engines.keep_known_in(get_data_dir() / "engine_voices.json")
    stop.callback(app.state.engines.speed.save)
    stop.push_async_callback(app.state.engines.stop)
    await app.state.engines.start()
    # Voice models (ADR 0038): which are downloaded, and which engines
    # should run now (only while something needs them).
    app.state.models = VoiceModels(app.state.engines, app.state.db, app.state.bus)
    await app.state.models.start()

    # A full disk (#243) and room again reach the player and the Queue page
    # the same way.
    disk_space.reset()
    disk_space.add_listener(lambda: generation.refresh_and_publish(app))
    # A data folder Kotoba can't write to (#244) used to go unnoticed at
    # start: say so now, once, rather than with every failed write later.
    if (problem := await disk_space.check_writable(app.state.db)) is not None:
        _log.error("at start: %s", problem)


async def _start_scheduler(app: FastAPI, stop: AsyncExitStack) -> None:
    app.state.scheduler = Scheduler(app.state.db, app.state.bus, app.state.engines)
    # The Queue page's "waiting for another app" banner follows the graphics card.
    app.state.engines.on_pressure_change = lambda: generation.refresh_and_publish(app)
    # How the books' text is spoken, after an update changed that. Changed
    # parts are made again when they are next needed. Started before anything
    # that uses the text, and stopped after it: some of it waits for this
    # (`text_checks`), the start doesn't.
    _run(stop, startup_repairs.run_normalization_fixes(app))
    stop.push_async_callback(app.state.scheduler.stop)
    await app.state.scheduler.start()
    # Automatic engine pool size (the desktop acts on it; see the module).
    app.state.scaler = EngineScaler(
        app.state.engines, app.state.scheduler, app.state.db, app.state.bus, host_load=HostLoad(),
        available_memory=available_memory,
    )
    stop.push_async_callback(app.state.scaler.stop)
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


async def _go_on_with_work(app: FastAPI, stop: AsyncExitStack) -> None:
    """What the previous run was still doing."""
    app.state.audio_moves = audio_moves.AudioMoves(app)
    app.state.audio_moves.there = await asyncio.to_thread(audio_locations.look)
    export.settled = app.state.audio_moves.settled
    # Docs left mid-extraction by the previous process (see
    # requeue_interrupted_extractions) go back through the normal
    # extraction path before the library sync below adds more.
    requeued = await requeue_interrupted_extractions(app)
    if requeued:
        _log.info("re-queued %d interrupted extraction(s) from the previous run", requeued)

    try:
        await voice_making.resume(app)
    except Exception:
        _log.warning("going on with parts in another voice failed", exc_info=True)

    # Reference editions being matched or translated go on where they were.
    app.state.dictionary_jobs = {}
    app.state.dictionary_tries = {}
    await asyncio.to_thread(dictionary.clean_up)
    app.state.editions = LearningEditions(app.state.db, app.state.bus)
    stop.push_async_callback(app.state.editions.stop)
    await app.state.editions.start()

    # Audiobooks read by a person: listened to and cut from where that was.
    app.state.recordings = Recordings(app)
    stop.push_async_callback(app.state.recordings.stop)
    await app.state.recordings.start()

    # Exports interrupted by the previous process (shutdown or crash) resume
    # under their original job ids.
    try:
        n_exports = await export.resume_interrupted_exports(
            db=app.state.db,
            bus=app.state.bus,
            engines=app.state.engines,
            background_tasks=app.state.background_tasks,
            on_part_made=app.state.scheduler.complete_if_finished,
        )
        if n_exports:
            _log.info("resumed %d interrupted export(s) from the previous run", n_exports)
    except Exception:
        _log.warning("resuming interrupted exports failed", exc_info=True)


async def _start_upkeep(app: FastAPI, stop: AsyncExitStack) -> None:
    """The loops that keep things in order, and the one-off jobs that can go
    on while the app is already in use."""
    # Auto-import the configured library folder once, in the background: a
    # large folder's first sync would otherwise hold up the start. `None`: no
    # folder configured.
    app.state.library_sync_task = None
    stop.push_async_callback(library_sync.stop_retry, app)
    row = await (await app.state.db.execute("SELECT library_folder_path FROM settings WHERE id = 1")).fetchone()
    if row and row["library_folder_path"]:
        app.state.library_sync_task = _run(stop, _run_startup_library_sync(app))
    _run(stop, app.state.library_files.run())
    _run(stop, _trash_purge_loop(app))

    # Audio nobody keeps (stream books, replaced voices): now, then again ~1 min
    # after startup and hourly.
    try:
        await audio_retention.purge_stream_docs(app)  # stream books keep nothing across restarts
    except Exception:
        _log.warning("stream audio purge at startup failed", exc_info=True)
    _run(stop, audio_retention.cleanup_loop(app))
    _run(stop, app.state.audio_moves.run())
    # One-off: padded Ogg/Opus copies are made per request now; delete the
    # ones earlier versions saved (see audio_store.remove_saved_padded_opus_sync).
    # Same for the word-timing sidecars: rewrite old ones in the compact
    # format (audio_store.compact_sidecars_sync).
    # And the library a restore replaced, and which books are bad scans.
    for one_off in (
        _remove_saved_padded_opus(),
        _compact_sidecars(),
        _after_restore(app),
        text_damage.run_backfill(app),
    ):
        task = asyncio.create_task(one_off)
        app.state.background_tasks.add(task)
        task.add_done_callback(app.state.background_tasks.discard)
    _run(stop, quick_sentences.run(app))
    _run(stop, startup_repairs.run_book_backfills(app))
    _run(stop, body_start.run_backfill(app))
    fitting: set[asyncio.Task] = app.state.background_tasks

    def fit_voices() -> None:
        task = asyncio.create_task(doc_language.run_fit_voices(app))
        fitting.add(task)
        task.add_done_callback(fitting.discard)

    app.state.engines.on_voices_known = fit_voices
    _run(stop, doc_language.run_backfill(app))
    # First to stop: it copies the library.
    stop.push_async_callback(app.state.backup.stop)
