"""The `documents` rows: reading one, making one from a source file, and the
extraction tasks a row starts.

Used by the routers and by `services/library_sync.py`, which makes books
without a request. A service never imports a router
(`tests/test_layers.py`).
"""

from __future__ import annotations

import asyncio
import datetime
import json
from pathlib import Path
from typing import Any, cast, get_args

import aiosqlite
from fastapi import FastAPI, HTTPException

from app.config import get_docs_dir
from app.db import Database, Reads, Transaction
from app.models import Document, DocumentFormat
from app.services import audio_locations, book_details, doc_language, early_text
from app.services.background import track_background_task
from app.services.export import read_skip_credits
from app.services.extraction import QUICK_SENTENCES, run_extraction
from app.services.recording_parts import ENGINE_ID as RECORDING, unread_parts
from app.services.source_files import source_extension, source_path, title_from_filename

_FORMATS = frozenset(get_args(DocumentFormat))


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _format_from_filename(filename: str) -> DocumentFormat:
    """Derived from the stored filename's extension rather than a DB column
    -- cheap, and the extension is exactly what decided which `source.<ext>`
    was written at upload time (see `upload_document`)."""
    ext = source_extension(filename)
    return cast(DocumentFormat, ext) if ext in _FORMATS else "pdf"


def find_cover_path(doc_id: str) -> Path | None:
    """The doc's `cover.<ext>` file, if `app/services/covers.py`
    (or `startup_repairs.backfill_covers`) has produced one
    -- purely a filesystem fact, no DB column (see `Document.has_cover`'s
    docstring in app/models.py). At most one `cover.*` ever exists per doc
    (`generate_cover` removes any stale one before writing a new one), so
    the first glob match is authoritative."""
    return next(iter((get_docs_dir() / doc_id).glob("cover.*")), None)


def _cover_version(cover: Path | None) -> int | None:
    """The cover file's mtime in integer milliseconds (None: no cover).
    Clients put it in `?v=` so a cover URL is immutable."""
    if cover is None:
        return None
    try:
        return int(cover.stat().st_mtime * 1000)
    except OSError:
        return None


def _text_version(doc_id: str) -> int | None:
    """`text.json`'s mtime in integer milliseconds (None: no text yet)."""
    try:
        return int((get_docs_dir() / doc_id / "text.json").stat().st_mtime * 1000)
    except OSError:
        return None


async def starts_at_body(db: Reads) -> bool:
    cur = await db.execute("SELECT start_at_body FROM settings WHERE id = 1")
    row = await cur.fetchone()
    return True if row is None else bool(row["start_at_body"])


# `SELECT *` plus the live bookmark count (`Document.bookmark_count`).
DOC_COLS = (
    "d.*, (SELECT COUNT(*) FROM bookmarks b WHERE b.document_id = d.id "
    "AND b.deleted_at IS NULL) AS bookmark_count, "
    "(SELECT group_concat(ci.collection_id) FROM collection_items ci WHERE ci.document_id = d.id) "
    "AS collection_ids_csv, "
    "(SELECT r.voice_id FROM recordings r WHERE r.document_id = d.id AND r.used = 1) AS recording_voice_id, "
    "EXISTS (SELECT 1 FROM recordings r WHERE r.document_id = d.id AND r.own_text = 1 AND r.fitted = 0 AND r.error IS NULL) "
    "AS text_growing"
)


def _split_ids(csv: str | None) -> list[str]:
    return csv.split(",") if csv else []


def row_to_document(row: aiosqlite.Row, start_at_body: bool = True) -> Document:
    cover = find_cover_path(row["id"])
    details = book_details.effective(row)
    return Document(
        id=row["id"],
        title=row["title"],
        filename=row["filename"],
        format=_format_from_filename(row["filename"]),
        page_count=row["page_count"],
        status=row["status"],
        readable=row["status"] == "ready" or early_text.shows_open(row),
        error=row["error"],
        created_at=row["created_at"],
        engine_id=row["engine_id"],
        voice_id=row["voice_id"],
        speed=row["speed"],
        skip_captions=bool(row["skip_captions"]),
        skip_footnotes=bool(row["skip_footnotes"]),
        skip_tables=bool(row["skip_tables"]),
        skip_front_matter=bool(row["skip_front_matter"]),
        skip_references=bool(row["skip_references"]),
        position_sentence_id=row["position_sentence_id"],
        position_offset_s=row["position_offset_s"],
        start_sentence_id=row["body_start_sentence_id"] if start_at_body else None,
        start_chapter_id=row["body_start_chapter_id"] if start_at_body else None,
        last_active_at=row["last_active_at"],
        total_words=row["total_words"],
        language=doc_language.effective(row),
        detected_language=row["language"],
        language_override=row["language_override"],
        learning=bool(row["learning"]),
        text_damaged=bool(row["text_damaged"]),
        library_book_id=row["library_book_id"],
        background_synthesis=bool(row["background_synthesis"]),
        has_cover=cover is not None,
        cover_version=_cover_version(cover),
        text_version=_text_version(row["id"]),
        reading_progress=row["reading_progress"],
        finished=bool(row["finished"]),
        deleted_at=row["deleted_at"],
        ephemeral=bool(row["ephemeral"]),
        audio_mode=row["audio_mode"],
        prepared_at=row["prepared_at"],
        prepare_from_sentence_id=row["prepare_from_sentence_id"],
        bookmark_count=row["bookmark_count"] if "bookmark_count" in row.keys() else 0,
        collection_ids=_split_ids(row["collection_ids_csv"] if "collection_ids_csv" in row.keys() else None),
        recording_voice_id=row["recording_voice_id"] if "recording_voice_id" in row.keys() else None,
        text_growing=bool(row["text_growing"]) if "text_growing" in row.keys() else False,
        extract_stage=row["extract_stage"],
        extract_pct=row["extract_pct"],
        **details,
    )


async def fetch_doc_row(
    db: Reads, doc_id: str, *, include_deleted: bool = False
) -> aiosqlite.Row:
    """404s for a doc that doesn't exist -- and, unless `include_deleted`
    (only the delete/restore endpoints below pass it), also 404s for one
    that's currently in the trash (`deleted_at` set), so every other
    endpoint treats a soft-deleted document as gone, same as before it
    had a recycle bin at all."""
    cur = await db.execute(f"SELECT {DOC_COLS} FROM documents d WHERE d.id = ?", (doc_id,))
    row = await cur.fetchone()
    if row is None or (row["deleted_at"] is not None and not include_deleted):
        raise HTTPException(404, f"document {doc_id!r} not found")
    return row


async def _extract(app: FastAPI, *, db: Database, doc_id: str, **kwargs: Any) -> None:
    """`run_extraction`, and then whoever waits for the book hears of it: the
    library folder (`library_sync.book_read`, set in `app/startup.py`). A callback,
    because that module makes books through this one."""
    await run_extraction(db=db, doc_id=doc_id, **kwargs)
    await app.state.on_book_read(app, doc_id)


async def create_document_from_source(
    app: FastAPI,
    *,
    doc_id: str,
    stored_source_path: Path,
    filename: str,
    library_book_id: str | None = None,
    to_library: bool = False,
    once: bool = False,
) -> Document:
    """Shared tail of "I already have a source file written to disk at
    `stored_source_path` (`source.<ext>` in the book's folder), now make it a
    `documents` row and kick off extraction" -- used by `upload_document`
    above (after it finishes streaming+validating the uploaded file) and by
    `services/library_sync.py`'s sync (after it copies a file straight off
    the scanned library folder; no need to re-validate a file that's
    already sitting on disk there). Looks up the `settings` (id=1)
    defaults, INSERTs the `documents` row (`once`: an ephemeral one), and fires `run_extraction` as a
    background task -- exactly what `upload_document` always did.

    Takes `app` rather than `Request` so a caller with no request of its
    own (the library sync's startup background task, see `app/startup.py`'s
    lifespan) can call this too -- everything this function needs
    (`app.state.db`/`bus`/`background_tasks`) is reachable the same way
    either kind of caller reaches it (`request.app` for a request handler).
    """
    db: Database = app.state.db
    title = title_from_filename(filename)
    async with db.transaction() as tx:
        await insert_document(
            tx, doc_id, title=title, filename=filename, library_book_id=library_book_id, to_library=to_library, once=once
        )
        # Read here: once the task has started it may be further along.
        row = await fetch_doc_row(tx, doc_id)
    start_first_extraction(app, doc_id, stored_source_path, title)
    return row_to_document(row, await starts_at_body(db))


def start_first_extraction(app: FastAPI, doc_id: str, source_file_path: Path, title: str) -> None:
    track_background_task(
        app,
        _extract(
            app,
            db=app.state.db,
            bus=app.state.bus,
            doc_id=doc_id,
            doc_dir=get_docs_dir() / doc_id,
            source_file_path=source_file_path,
            opts_dict={"fallback_title": title},
            engines=getattr(app.state, "engines", None),
            scheduler=getattr(app.state, "scheduler", None),
        ),
    )


async def insert_document(
    tx: Transaction, doc_id: str, *, title: str, filename: str, library_book_id: str | None = None,
    to_library: bool = False, once: bool = False,
) -> None:
    # New documents start with the app-level defaults (`settings`, id=1 —
    # see `routers/settings.py`) instead of null engine_id/voice_id, so a
    # freshly uploaded doc is playable immediately rather than showing
    # "Choose engine" until the user picks one. Existing documents are
    # never touched when these defaults change later.
    settings_cur = await tx.execute("SELECT * FROM settings WHERE id = 1")
    settings_row = await settings_cur.fetchone()
    if settings_row is None:
        defaults = {
            "engine_id": "kokoro",
            "voice_id": "af_heart",
            "speed": 1.0,
            "skip_captions": 0,
            "skip_footnotes": 0,
            "skip_tables": 0,
            "skip_front_matter": 1,
            "skip_references": 1,
        }
    else:
        defaults = {
            "engine_id": settings_row["default_engine_id"],
            "voice_id": settings_row["default_voice_id"],
            "speed": settings_row["default_speed"],
            "skip_captions": settings_row["default_skip_captions"],
            "skip_footnotes": settings_row["default_skip_footnotes"],
            "skip_tables": settings_row["default_skip_tables"],
            "skip_front_matter": settings_row["default_skip_front_matter"],
            "skip_references": settings_row["default_skip_references"],
        }

    await tx.execute(
        """
        INSERT INTO documents
            (id, title, filename, status, created_at, engine_id, voice_id, speed,
             skip_captions, skip_footnotes, skip_tables, skip_front_matter, skip_references,
             library_book_id, ephemeral, to_library)
        VALUES (?, ?, ?, 'uploaded', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            doc_id,
            title,
            filename,
            now_iso(),
            defaults["engine_id"],
            defaults["voice_id"],
            defaults["speed"],
            defaults["skip_captions"],
            defaults["skip_footnotes"],
            defaults["skip_tables"],
            defaults["skip_front_matter"],
            defaults["skip_references"],
            library_book_id,
            int(once),
            to_library,
        ),
    )


async def _keep_quick_texts(db: Database) -> None:
    rows = await db.execute_fetchall(
        "SELECT id FROM documents WHERE status IN ('uploaded', 'extracting') AND total_words IS NOT NULL"
    )

    def complete(folder: Path) -> bool:
        return all((folder / name).exists() for name in (QUICK_SENTENCES, "text.json", "chunks.json"))

    kept = [(r["id"],) for r in rows if complete(get_docs_dir() / r["id"])]
    async with db.transaction() as tx:
        await tx.executemany(
            "UPDATE documents SET status = 'ready', extract_stage = NULL, extract_pct = NULL WHERE id = ?", kept
        )


# Interrupted ones whose drive wasn't there at start.
waiting_for_drive: set[str] = set()


async def requeue_interrupted_extractions(app: FastAPI, only: set[str] | None = None) -> int:
    """Startup repair: every document still `uploaded`/`extracting` when
    the api last stopped (a restart mid-way through a big library import,
    say) would otherwise sit at "extracting" forever -- the in-flight
    `run_extraction` tasks died with the old process and nothing recreated
    them. Re-queues each one through the normal `run_extraction` path
    (same admission gate as fresh uploads, so a restart with 50 queued
    books doesn't start 50 extractions at once). A doc whose stored source
    file is missing is marked `failed` instead. Returns how many were
    re-queued.

    One that `quick_sentences` was reading in again has a complete text: it is
    `ready` with that, and gets its turn there.

    A new book on a drive that isn't there waits for it (`waiting_for_drive`);
    one that was complete goes back to its text (`run_extraction`).
    `only`: those, when it is back."""
    db: Database = app.state.db
    if only is None:
        waiting_for_drive.clear()
        await _keep_quick_texts(db)
    cur = await db.execute(
        "SELECT id, title, total_words FROM documents WHERE status IN ('uploaded', 'extracting') ORDER BY created_at, id"
    )
    # Their text is still to be written, by `recordings.jobs`.
    from_recordings = {
        r["document_id"] for r in await db.execute_fetchall("SELECT document_id FROM recordings WHERE own_text = 1")
    }
    sources: list[tuple[aiosqlite.Row, Path]] = []
    missing: list[str] = []
    for row in await cur.fetchall():
        if only is not None and row["id"] not in only:
            continue
        try:
            sources.append((row, source_path(get_docs_dir() / row["id"])))
        except FileNotFoundError:
            if row["id"] not in from_recordings:
                missing.append(row["id"])
    async with db.transaction() as tx:
        await tx.executemany(
            "UPDATE documents SET status = 'failed', error = ?, extract_stage = NULL, "
            "extract_pct = NULL WHERE id = ?",
            [("Extraction was interrupted and the stored source file is missing", i) for i in missing],
        )
        # Back to `uploaded` ("queued" in the UI) until the gate admits it,
        # so the badge reflects reality rather than a stale "extracting" --
        # and clear any extract_stage/pct left over from before the
        # restart, so a doc sitting `uploaded` never carries a stale stage
        # (harmless today, since the UI only reads these while `status ==
        # "extracting"`, but `run_extraction` resets them to "starting"/
        # NULL on admission anyway -- this just keeps the row honest in
        # the meantime).
        await tx.executemany(
            "UPDATE documents SET status = 'uploaded', extract_stage = NULL, extract_pct = NULL WHERE id = ?",
            [(row["id"],) for row, _ in sources],
        )
    started = 0
    for row, stored_source_path in sources:
        if row["total_words"] is None and await asyncio.to_thread(
            audio_locations.is_away, get_docs_dir() / row["id"]
        ):
            waiting_for_drive.add(row["id"])
            continue
        started += 1
        track_background_task(
            app,
            _extract(
                app,
                db=db,
                bus=app.state.bus,
                doc_id=row["id"],
                doc_dir=get_docs_dir() / row["id"],
                source_file_path=stored_source_path,
                opts_dict={"fallback_title": row["title"]},
                engines=getattr(app.state, "engines", None),
                scheduler=getattr(app.state, "scheduler", None),
            ),
        )
    return started


class AlreadyExtracting(Exception):
    pass


async def start_reextract(app: FastAPI, doc_id: str, source_file_path: Path, title: str, *, quietly: bool = False) -> aiosqlite.Row:
    """Reads a book in again, in the background. Returns its row, which says
    `extracting` already: a second call right after this one raises
    `AlreadyExtracting`, and an answer made of it is up to date.

    `quietly`: nobody asked for it. The book can be opened all the while, with
    the text it has, and keeps that when it fails.

    Raises `AudioAway` for a book on a drive that isn't connected."""
    folder = get_docs_dir() / doc_id
    if await asyncio.to_thread(audio_locations.is_away, folder):
        raise audio_locations.AudioAway(audio_locations.describe_away(folder))
    db: Database = app.state.db
    scheduler = app.state.scheduler
    async with db.transaction() as tx:
        if (await fetch_doc_row(tx, doc_id))["status"] == "extracting":
            raise AlreadyExtracting(doc_id)
        await tx.execute("UPDATE documents SET status = 'extracting' WHERE id = ?", (doc_id,))
        # Read here: after the task has started it may be `ready` again.
        extracting = await fetch_doc_row(tx, doc_id)
    if quietly:
        early_text.opened(doc_id)
    # No part may be made while the text is replaced. Not deleted, unlike what
    # this is for otherwise: `reextract_and_resume` takes it back.
    scheduler.stop_document(doc_id)
    await app.state.audio_moves.settled(doc_id)  # no other move starts from here on
    track_background_task(
        app,
        reextract_and_resume(
            db=db,
            bus=app.state.bus,
            doc_id=doc_id,
            doc_dir=get_docs_dir() / doc_id,
            source_file_path=source_file_path,
            fallback_title=title,
            scheduler=scheduler,
            keep_text=quietly,
        ),
    )
    return extracting


async def reextract_and_resume(
    *,
    db: Database,
    bus,
    doc_id: str,
    doc_dir: Path,
    source_file_path: Path,
    fallback_title: str,
    scheduler,
    keep_text: bool = False,
) -> None:
    """Background-task body for `POST /{id}/reextract`: runs the normal
    `run_extraction` (same worker-pool path as upload -- flips status
    `extracting -> ready`/`failed`, rewrites `text.json`/`chunks.json`
    atomically, moves `position_sentence_id` along with its sentence, see
    `services/extraction.py`), then always resumes the scheduler
    regardless of outcome (`start_reextract` called
    `scheduler.stop_document(doc_id)` before this task was even scheduled,
    so in-flight synthesis can't race the rewrite) -- a
    `finally` rather than only the success path, so a worker crash doesn't
    leave the document's synthesis permanently stuck as "deleted"."""
    try:
        await run_extraction(
            db=db,
            bus=bus,
            doc_id=doc_id,
            doc_dir=doc_dir,
            source_file_path=source_file_path,
            opts_dict={"fallback_title": fallback_title},
            keep_text=keep_text,
        )
    finally:
        scheduler.resume_document(doc_id)


async def skip_kinds(db: Database, row) -> dict[str, bool]:
    """Which skippable block kinds this doc leaves out of playback."""
    return {
        "caption": bool(row["skip_captions"]),
        "footnote": bool(row["skip_footnotes"]),
        "metadata": bool(row["skip_front_matter"]),
        "table": bool(row["skip_tables"]),
        "reference": bool(row["skip_references"]),
        "credit": await read_skip_credits(db),
        # Read by a person: what they left out is skipped, and nothing else.
        "unread": row["engine_id"] == RECORDING,
    }


async def with_skipped(db: Database, doc_id: str, row, chunks: list[dict]) -> list[dict]:
    by_kind = await skip_kinds(db, row)
    return await asyncio.to_thread(with_skipped_sync, doc_id, by_kind, chunks)


def with_skipped_sync(doc_id: str, by_kind: dict[str, bool], chunks: list[dict]) -> list[dict]:
    """`chunks` with a `skipped` flag each. Reads and parses the whole
    `text.json` (multi-MB for a big book): call off the event loop."""
    if by_kind.get("unread"):
        unread = unread_parts(get_docs_dir() / doc_id)
        return [{**c, "skipped": c["id"] in unread and unread[c["id"]] == c.get("text_hash")} for c in chunks]
    text_path = get_docs_dir() / doc_id / "text.json"
    try:
        blocks = json.loads(text_path.read_text(encoding="utf-8")).get("blocks", [])
    except (OSError, ValueError):
        return [{**c, "skipped": False} for c in chunks]
    block_by_id = {b["id"]: b for b in blocks}

    def skipped(c: dict) -> bool:
        b = block_by_id.get(c.get("block_id"))
        return bool(b and b.get("skippable") and by_kind.get(b.get("kind"), False))

    return [{**c, "skipped": skipped(c)} for c in chunks]
