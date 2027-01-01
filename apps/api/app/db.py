"""SQLite access: two connections, transactions, `PRAGMA user_version` migrations.

`open_db` returns a `Database`, opened at app startup (lifespan) and shared
by every request and background task. It holds two connections to one file
(`PRAGMA journal_mode=WAL` lets them work at the same time):

- the **reader**, for `db.execute(...)`. It is `query_only`: a write on it
  fails at once.
- the **writer**, only reachable through `db.transaction()`, one transaction
  at a time. A change that fails or is cancelled halfway is rolled back.

A transaction belongs to a connection, not to the coroutine that started it.
When everything shared one connection, any commit also saved whatever another
task had written so far, or had left behind when it failed (ADR 14).

Rules for writing:

1. A read that decides a write goes inside the transaction, on `tx`.
2. No engine calls, downloads, text extraction or other slow work inside a
   transaction: every other write waits for it. Do that first, then write.
3. A helper that writes takes `tx` and never commits. Only the outermost
   caller opens a transaction; nesting raises.
4. Publish events, start tasks and wake the scheduler after the block.
5. Files can't be rolled back. When deleting, commit the rows first, then
   delete the files.

No ORM: `schema.sql` is hand-written and versioned via `PRAGMA user_version`.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiosqlite

_log = logging.getLogger(__name__)

SCHEMA_PATH = Path(__file__).parent / "schema.sql"

# Bump this and add a migration branch in `_migrate` when schema.sql changes
# in a way existing databases need to catch up on. schema.sql itself always
# holds the full CURRENT-version shape, applied in one shot for a fresh DB.
SCHEMA_VERSION = 59

# Zonos voices renamed in schema 46: languages without a Zonos preset of their
# own were read with the English presets, which read them with an English
# accent, often past understanding. They have native voices now
# (engines/zonos/engine.py NATIVE); an old voice id becomes the native voice of
# the same gender.
_ZONOS_NATIVE = {
    "cs": ("Tereza", "Jakub"),
    "da": ("Freja", "Mads"),
    "fi": ("Aino", "Eero"),
    "nl": ("Femke", "Joris"),
    "no": ("Ingrid", "Lars"),
    "pl": ("Zofia", "Piotr"),
    "ro": ("Ioana", "Andrei"),
    "ru": ("Natalia", "Dmitri"),
    "sv": ("Astrid", "Erik"),
    "tr": ("Elif", "Emre"),
    "uk": ("Oksana", "Taras"),
}
ZONOS_RENAMED = {
    f"{code}_{old}": f"{code}_{names[0] if old in ('Savannah', 'Imogen') else names[1]}"
    for code, names in _ZONOS_NATIVE.items()
    for old in ("Savannah", "Imogen", "Wyatt", "Rupert")
}


# Same statements as the bookmarks block in schema.sql (kept here so a
# migration doesn't have to re-run the whole schema file).
_BOOKMARKS_DDL = """
CREATE TABLE IF NOT EXISTS bookmarks (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    sentence_id TEXT NOT NULL,
    offset_s REAL NOT NULL DEFAULT 0,
    end_sentence_id TEXT,
    quote TEXT NOT NULL,
    context_hash TEXT NOT NULL,
    chapter_title TEXT,
    note TEXT,
    lost INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_bookmarks_doc ON bookmarks (document_id, deleted_at);
CREATE INDEX IF NOT EXISTS idx_bookmarks_updated ON bookmarks (updated_at);
"""


# "Listening stats": same statements as the listening_sessions block in schema.sql.
_STATS_DDL = """
CREATE TABLE IF NOT EXISTS listening_sessions (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    device TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    listened_s REAL NOT NULL DEFAULT 0,
    content_s REAL NOT NULL DEFAULT 0,
    start_sentence_id TEXT,
    end_sentence_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_listening_sessions_started ON listening_sessions (started_at);
CREATE INDEX IF NOT EXISTS idx_listening_sessions_doc ON listening_sessions (document_id);
"""


# "Collections": same statements as the collections block in schema.sql.
_COLLECTIONS_DDL = """
CREATE TABLE IF NOT EXISTS collections (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS collection_items (
    collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    sort_order INTEGER NOT NULL DEFAULT 0,
    added_at TEXT NOT NULL,
    PRIMARY KEY (collection_id, document_id)
);
CREATE INDEX IF NOT EXISTS idx_collection_items_doc ON collection_items (document_id);
"""


# "Language learning": same statements as in schema.sql.
_LEARNING_DDL = """
CREATE TABLE IF NOT EXISTS book_references (
    document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    reference_document_id TEXT REFERENCES documents(id) ON DELETE CASCADE,
    language TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',
    error TEXT,
    chapters_json TEXT NOT NULL DEFAULT '{}',
    fixes_json TEXT NOT NULL DEFAULT '[]',
    covered REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS words (
    language TEXT NOT NULL,
    lemma TEXT NOT NULL,
    status TEXT NOT NULL,
    saved INTEGER NOT NULL DEFAULT 0,
    surface TEXT,
    reading TEXT,
    definition TEXT,
    note TEXT,
    document_id TEXT REFERENCES documents(id) ON DELETE SET NULL,
    document_title TEXT,
    sentence_id TEXT,
    sentence TEXT,
    reference TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    synced_at TEXT NOT NULL,
    PRIMARY KEY (language, lemma)
);
CREATE INDEX IF NOT EXISTS idx_words_synced ON words (synced_at);
CREATE TABLE IF NOT EXISTS word_splits (
    language TEXT NOT NULL,
    text TEXT NOT NULL,
    parts_json TEXT NOT NULL,
    PRIMARY KEY (language, text)
);
"""


class Rows:
    """The rows of a finished statement, with the part of a cursor's
    interface the app uses. Read to the end already: an open cursor would
    keep its connection on an old view of the data, so that later reads
    missed what a transaction had just committed."""

    def __init__(self, rows: Iterable[aiosqlite.Row], rowcount: int = -1) -> None:
        self._rows = iter(rows)
        self.rowcount = rowcount

    async def fetchone(self) -> aiosqlite.Row | None:
        return next(self._rows, None)

    async def one(self) -> aiosqlite.Row:
        """For a query that always returns a row (a COUNT, a row this very
        transaction has seen). `fetchone` when there may be none."""
        row = next(self._rows, None)
        if row is None:
            raise LookupError("a query that always returns a row returned none")
        return row

    async def fetchall(self) -> list[aiosqlite.Row]:
        return list(self._rows)


class Transaction:
    """What `Database.transaction()` hands out. Useless once it has ended."""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self._conn: aiosqlite.Connection | None = conn

    def _open(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("this database transaction has already ended")
        if not self._conn.in_transaction:
            # SQLite ends it by itself on some errors (a full disk). Anything
            # written after that would be saved on its own.
            raise RuntimeError("this database transaction was rolled back")
        return self._conn

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> Rows:
        cur = await self._open().execute(sql, params)
        try:
            return Rows(await cur.fetchall() if cur.description else (), cur.rowcount)
        finally:
            await cur.close()

    async def execute_fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[aiosqlite.Row]:
        return list(await self._open().execute_fetchall(sql, params))

    async def executemany(self, sql: str, params: Iterable[Sequence[Any]]) -> None:
        await (await self._open().executemany(sql, params)).close()

    @asynccontextmanager
    async def savepoint(self) -> AsyncIterator[None]:
        """For a best-effort part of the transaction: when the block fails,
        only its own writes are undone. The error still propagates; catch it
        outside the block to go on with the rest."""
        conn = self._open()
        await conn.execute("SAVEPOINT part")
        try:
            yield
        except asyncio.CancelledError:
            raise  # the whole transaction is rolled back
        except BaseException:
            await conn.execute("ROLLBACK TO part")
            await conn.execute("RELEASE part")
            raise
        await conn.execute("RELEASE part")


class Database:
    """See the module docstring."""

    def __init__(self, reader: aiosqlite.Connection, writer: aiosqlite.Connection) -> None:
        self._reader = reader
        self._writer = writer
        self._tx_owner: asyncio.Task | None = None
        self._tx_lock: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> Rows:
        """Reads only."""
        return Rows(await self._reader.execute_fetchall(sql, params))

    async def execute_fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[aiosqlite.Row]:
        """Reads only."""
        return list(await self._reader.execute_fetchall(sql, params))

    def _transaction_lock(self) -> asyncio.Lock:
        # An asyncio.Lock binds to the first loop it is contended on, and
        # the test suite can run one app (hence one database) across
        # several loops.
        loop = asyncio.get_running_loop()
        held = self._tx_lock
        if held is None or held[0] is not loop:
            held = (loop, asyncio.Lock())
            self._tx_lock = held
        return held[1]

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Transaction]:
        # A task that already holds the transaction gets an error at once,
        # not a hang. Compare tasks, not a contextvar: a task started from
        # inside the body must not inherit the mark.
        task = asyncio.current_task()
        if task is not None and self._tx_owner is task:
            raise RuntimeError(
                "nested database transaction: this task already holds one; "
                "pass `tx` down instead"
            )
        async with self._transaction_lock():
            self._tx_owner = task
            tx = Transaction(self._writer)
            try:
                await self._writer.execute("BEGIN IMMEDIATE")
                yield tx
                tx._conn = None
                await self._writer.execute("COMMIT")
            except BaseException:
                # Includes CancelledError: the rollback must finish before
                # the lock is released, whatever happens to this task.
                await self._wait_rollback()
                raise
            finally:
                tx._conn = None
                self._tx_owner = None

    async def _wait_rollback(self) -> None:
        # The rollback runs as its own task and is waited on through
        # asyncio.shield in a loop: a (repeated) cancellation of this task
        # cuts the wait short but never the rollback, and the original
        # exception is what propagates.
        rollback = asyncio.create_task(self._rollback())
        while not rollback.done():
            try:
                await asyncio.shield(rollback)
            except asyncio.CancelledError:
                pass
            except Exception:
                # Logged, not raised: the caller needs the error that caused
                # the rollback. If the transaction is still open, the next
                # BEGIN fails and tries the rollback again.
                _log.exception("rolling back a database transaction failed")

    async def _rollback(self) -> None:
        # A cancelled `await execute()` still ran its statement on the
        # writer's thread; run something harmless first, so every earlier
        # queued statement has finished before we look at the state.
        await self._writer.execute("SELECT 1")
        if self._writer.in_transaction:
            await self._writer.execute("ROLLBACK")

    async def close(self) -> None:
        # Both connections, even if closing the first raises.
        try:
            await self._reader.close()
        finally:
            await self._writer.close()


# For helpers that only read, and are called inside and outside a transaction.
Reads = Database | Transaction


class NewerLibraryError(RuntimeError):
    """The library was written by a newer Kotoba (#317). Its database has
    migrations this version doesn't know, so reading and writing it could
    lose or mangle data. The desktop app recognises this message in the
    api's log (apps/desktop/src/startfailure.js): keep its wording in step."""

    def __init__(self, found: int, known: int = SCHEMA_VERSION) -> None:
        self.found, self.known = found, known
        super().__init__(
            f"this library was written by a newer Kotoba (library format {found}; "
            f"this version knows up to {known})"
        )


async def open_db(db_path: Path, *, allow_newer: bool = False) -> Database:
    """`allow_newer`: open a library from a newer Kotoba anyway, only because
    the user forced a downgrade (KOTOBA_ALLOW_NEWER_SCHEMA). Without it such
    a library raises `NewerLibraryError`."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    reader = await aiosqlite.connect(db_path)
    writer: aiosqlite.Connection | None = None
    try:
        reader.row_factory = aiosqlite.Row
        await reader.execute("PRAGMA journal_mode=WAL")
        await reader.execute("PRAGMA foreign_keys=ON")
        await _migrate(reader, allow_newer=allow_newer)
        await reader.execute("PRAGMA query_only=ON")
        # isolation_level=None: Python must not start transactions itself.
        # busy_timeout: a backup may hold the file for a moment.
        writer = await aiosqlite.connect(db_path, isolation_level=None)
        writer.row_factory = aiosqlite.Row
        await writer.execute("PRAGMA foreign_keys=ON")
        await writer.execute("PRAGMA busy_timeout=5000")
    except BaseException:
        # Their worker threads would otherwise keep the process (and the
        # file) open.
        if writer is not None:
            await writer.close()
        await reader.close()
        raise
    return Database(reader, writer)


async def _add_column(conn: aiosqlite.Connection, table: str, column: str, kind: str) -> None:
    cur = await conn.execute(f"PRAGMA table_info({table})")
    if column not in {r[1] for r in await cur.fetchall()}:
        await conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


async def _add_tidy(conn: aiosqlite.Connection) -> None:
    await _add_column(conn, "settings", "organize_library", "INTEGER NOT NULL DEFAULT 0")
    await _add_column(conn, "settings", "tidied_folder", "TEXT")
    await _add_column(conn, "documents", "placed_path", "TEXT")
    await conn.execute(
        "CREATE TABLE IF NOT EXISTS library_moves (id INTEGER PRIMARY KEY, folder TEXT NOT NULL, "
        "from_path TEXT NOT NULL, to_path TEXT NOT NULL, moved_at TEXT NOT NULL)"
    )


async def _migrate(conn: aiosqlite.Connection, *, allow_newer: bool = False) -> None:
    cur = await conn.execute("PRAGMA user_version")
    row = await cur.fetchone()
    version = row[0] if row else 0

    if version > SCHEMA_VERSION:
        # Every migration below only moves upward, so nothing would stop an
        # older Kotoba from running on a newer library and quietly damaging
        # it (#317). Forced: leave user_version alone, so the newer version
        # still sees its own format when it comes back.
        if not allow_newer:
            raise NewerLibraryError(version)
        _log.warning(
            "FORCED: opening a library written by a newer Kotoba (library format %d; this version "
            "knows up to %d). Progress, bookmarks and other data may be lost or wrong, and errors are "
            "likely. Install the newer version again, or restore the backup made before the downgrade.",
            version,
            SCHEMA_VERSION,
        )
        return

    if version < 1:
        # schema.sql always reflects the latest shape, so a fresh DB is
        # fully migrated by this one script -- return early rather than
        # falling into the `version < 2` branch below, which would try to
        # ALTER a column schema.sql already created.
        await conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        await conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        await conn.commit()
        return

    if version < 2:
        # Adds `jobs.progress_json` (see schema.sql) for existing DBs
        # created before ProgressTracker snapshots existed.
        await conn.execute("ALTER TABLE jobs ADD COLUMN progress_json TEXT")
        await conn.execute("PRAGMA user_version = 2")
        await conn.commit()

    if version < 3:
        # Adds `documents.skip_front_matter` (see schema.sql), defaulting
        # to 1 -- SQLite applies a column's DEFAULT to every existing row
        # when the column is added, same as every other skip_* column got
        # its (0) default when the table was first created.
        await conn.execute("ALTER TABLE documents ADD COLUMN skip_front_matter INTEGER NOT NULL DEFAULT 1")
        await conn.execute("PRAGMA user_version = 3")
        await conn.commit()

    if version < 4:
        # Adds the singleton `settings` table (see schema.sql) -- app-level
        # defaults applied to newly uploaded documents. `CREATE TABLE IF NOT
        # EXISTS` + `INSERT OR IGNORE` rather than a bare CREATE/INSERT so
        # this branch is safe to run even if a partially-applied prior
        # attempt already left the table (or its row) in place.
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                default_engine_id TEXT NOT NULL DEFAULT 'kokoro',
                default_voice_id TEXT NOT NULL DEFAULT 'af_heart',
                default_speed REAL NOT NULL DEFAULT 1.0,
                default_skip_captions INTEGER NOT NULL DEFAULT 0,
                default_skip_footnotes INTEGER NOT NULL DEFAULT 0,
                default_skip_tables INTEGER NOT NULL DEFAULT 0,
                default_skip_front_matter INTEGER NOT NULL DEFAULT 1
            )
            """
        )
        await conn.execute("INSERT OR IGNORE INTO settings (id) VALUES (1)")
        await conn.execute("PRAGMA user_version = 4")
        await conn.commit()

    if version < 5:
        # Adds `settings.gpu_mode` ("full"|"shared"|"paused" at the time -- the "free
        # the GPU" control, see schema.sql's comment above it) for existing
        # DBs, defaulting every row (there's only ever one) to "full" --
        # today's behavior, unchanged until a user opts into sharing.
        await conn.execute("ALTER TABLE settings ADD COLUMN gpu_mode TEXT NOT NULL DEFAULT 'full'")
        await conn.execute("PRAGMA user_version = 5")
        await conn.commit()

    if version < 6:
        # Adds `settings.vram_reserve_mb` (see schema.sql's comment above
        # it) -- the VRAM governor's user-editable reserve, defaulting
        # every existing row to 4096 (GPU_VRAM_RESERVE_MB's own default;
        # see config.get_gpu_vram_reserve_mb_default) until a user changes
        # it via Settings.
        await conn.execute("ALTER TABLE settings ADD COLUMN vram_reserve_mb INTEGER NOT NULL DEFAULT 4096")
        await conn.execute("PRAGMA user_version = 6")
        await conn.commit()

    if version < 7:
        # Adds the library-import columns (see app/services/library_scan.py):
        #
        # - `settings.library_folder_path` -- the live, user-editable
        #   Settings field naming the folder to scan for PDF/EPUB files
        #   (must resolve under the host's home directory, see config.
        #   get_host_home_dir). Nullable with NO default (unlike every
        #   other `settings` column) -- NULL means "not configured yet",
        #   and there's no sane default path to guess, unlike e.g.
        #   vram_reserve_mb.
        # - `documents.library_book_id` -- the imported file's path
        #   relative to the library folder root (e.g. "Asimov/Foundation/
        #   Foundation.epub"), stored as TEXT like every other id column in
        #   this schema. Nullable: NULL for every document that didn't come
        #   from a library import (every pre-existing document, and every
        #   plain upload from here on); non-NULL for a document auto-
        #   imported by a library sync (originally `POST /api/library/
        #   books/{id}/import`'s manual per-book step at the time this
        #   migration was written, since replaced by `POST /api/library/
        #   sync` -- see app/services/library_sync.py), which uses it to
        #   skip a book that's already been imported on a later sync.
        #
        # The accompanying index (idx_documents_library_book_id, see
        # schema.sql) backs that "already imported?" lookup, which checks
        # many ids at once against a folder that can hold thousands of
        # files.
        await conn.execute("ALTER TABLE settings ADD COLUMN library_folder_path TEXT")
        await conn.execute("ALTER TABLE documents ADD COLUMN library_book_id TEXT")
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_documents_library_book_id ON documents (library_book_id)"
        )
        await conn.execute("PRAGMA user_version = 7")
        await conn.commit()

    if version < 8:
        # - `documents.background_synthesis` -- opt-in whole-document
        #   background synthesis (see schema.sql's comment on the column and
        #   scheduler/queue_selection.py::QueueSelector.docs_for_engine). Defaults every existing row to
        #   0: before this migration every doc with an engine set was
        #   forward-filled in the background whether or not anyone was
        #   reading it; from here on that only happens when asked for.
        # - `library_ignored` -- library_book_ids the user deleted from the
        #   app, so a later library sync doesn't re-import them. Outlives
        #   the document row itself once the trash purge removes it (see
        #   the SCHEMA_VERSION 11 migration below).
        await conn.execute(
            "ALTER TABLE documents ADD COLUMN background_synthesis INTEGER NOT NULL DEFAULT 0"
        )
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS library_ignored ("
            "library_book_id TEXT PRIMARY KEY, ignored_at TEXT NOT NULL)"
        )
        await conn.execute("PRAGMA user_version = 8")
        await conn.commit()

    if version < 9:
        # - `documents.reading_progress` -- 0..1 fraction of the text the
        #   saved position is at, stored so the library grid can show "31%
        #   read" without opening every doc's chunks.json (see
        #   services/reading_progress.py). NULL = not yet computed; the
        #   next position write fills it in.
        # - `documents.koreader_sidecar_mtime` -- mtime of the KOReader
        #   `.sdr/metadata.*.lua` sidecar last imported for a library book,
        #   so a sync only re-applies a sidecar that actually changed (see
        #   services/koreader_sidecar.py).
        await conn.execute("ALTER TABLE documents ADD COLUMN reading_progress REAL")
        await conn.execute("ALTER TABLE documents ADD COLUMN koreader_sidecar_mtime REAL")
        await conn.execute("PRAGMA user_version = 9")
        await conn.commit()

    if version < 10:
        # - `documents.finished` -- explicit "mark as finished" toggle
        #   (library card's hamburger menu), independent of
        #   `reading_progress`/`position_sentence_id` -- see schema.sql's
        #   comment on the column. Defaults every existing row to 0.
        await conn.execute("ALTER TABLE documents ADD COLUMN finished INTEGER NOT NULL DEFAULT 0")
        await conn.execute("PRAGMA user_version = 10")
        await conn.commit()

    if version < 11:
        # `documents.deleted_at` -- soft-delete timestamp for the recycle
        # bin (see schema.sql's comment on the column). NULL for every
        # existing row: nothing already in the DB was "deleted" under the
        # old hard-delete behavior, since a hard-deleted row no longer
        # exists to migrate.
        await conn.execute("ALTER TABLE documents ADD COLUMN deleted_at TEXT")
        await conn.execute("PRAGMA user_version = 11")
        await conn.commit()

    if version < 12:
        # `documents.koreader_resolver_version` -- which
        # `koreader_sidecar.RESOLVER_VERSION` resolved the stored position
        # (see schema.sql's comment on the column). Left NULL for existing
        # rows on purpose: NULL reads as version 1, so the next library
        # sync re-imports every already-applied sidecar once with the
        # current resolver, correcting positions the first version placed
        # in the wrong spot.
        await conn.execute("ALTER TABLE documents ADD COLUMN koreader_resolver_version INTEGER")
        await conn.execute("PRAGMA user_version = 12")
        await conn.commit()

    if version < 13:
        # `documents.queue_position` -- explicit place in the generation
        # queue (see schema.sql's comment on the column and
        # app/services/generation.py, the one place that writes it from
        # here on). NULL for every existing row by default (ALTER TABLE's
        # usual column-with-no-DEFAULT behavior).
        #
        # Backfill: a document already `background_synthesis = 1` under
        # the old boolean-only model was already being generated in the
        # background -- give it a `queue_position` too (stable order:
        # `created_at`, then `id`) so upgrading doesn't silently produce an
        # all-NULL queue for books a user already had generating. Without
        # this, `services/scheduler/queue_selection.py::QueueSelector.doc_rank_key`'s "queued docs
        # without a position sort last" fallback would push every one of
        # them to the back at once, behind any newly-queued book.
        await conn.execute("ALTER TABLE documents ADD COLUMN queue_position INTEGER")
        cur = await conn.execute(
            "SELECT id FROM documents WHERE background_synthesis = 1 ORDER BY created_at, id"
        )
        rows = await cur.fetchall()
        for position, row in enumerate(rows):
            await conn.execute(
                "UPDATE documents SET queue_position = ? WHERE id = ?", (position, row["id"])
            )
        await conn.execute("PRAGMA user_version = 13")
        await conn.commit()

    if version < 14:
        # "Listen only" uploads: `documents.ephemeral`/`last_active_at` and
        # `settings.default_ephemeral` (see schema.sql's comments). Every
        # existing document is a kept one (0), and the setting starts off.
        await conn.execute("ALTER TABLE documents ADD COLUMN ephemeral INTEGER NOT NULL DEFAULT 0")
        await conn.execute("ALTER TABLE documents ADD COLUMN last_active_at TEXT")
        await conn.execute("ALTER TABLE settings ADD COLUMN default_ephemeral INTEGER NOT NULL DEFAULT 0")
        await conn.execute("PRAGMA user_version = 14")
        await conn.commit()

    if version < 15:
        # `documents.extract_stage`/`extract_pct` -- latest extraction
        # progress, mirrored from the `extract.progress` SSE payload (see
        # schema.sql's comment on the columns and app/services/
        # extraction.py's `on_progress`) so a freshly-loaded library grid
        # shows a document's current stage instead of nothing until the
        # next SSE tick. NULL for every existing row -- none of them are
        # mid-extraction right now (any that were got interrupted by the
        # restart this migration runs on, and re-queued extraction starts
        # fresh with `starting` anyway, see `_run_extraction_admitted`).
        await conn.execute("ALTER TABLE documents ADD COLUMN extract_stage TEXT")
        await conn.execute("ALTER TABLE documents ADD COLUMN extract_pct REAL")
        await conn.execute("PRAGMA user_version = 15")
        await conn.commit()

    if version < 16:
        # `settings.gpu_mode`: "shared" is gone, replaced by "balanced" (a
        # time-based buffer ahead of the playhead with a refill threshold,
        # see scheduler/__init__.py's BALANCED_* constants), which is also the new
        # default. "full" moves over too: it was the column default, so a
        # stored "full" almost always means "never touched", not "chose
        # unbounded prefetch" -- a one-time switch, re-selectable in
        # Settings. "paused" is an explicit choice and is kept.
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "gpu_mode" in {r[1] for r in await cur.fetchall()}:  # v35 drops it again
            await conn.execute(
                "UPDATE settings SET gpu_mode = 'balanced' WHERE gpu_mode IN ('shared', 'full')"
            )
        await conn.execute("PRAGMA user_version = 16")
        await conn.commit()

    if version < 17:
        # The (doc_id)-only index is redundant with the primary key's
        # leading column; the hot queries filter (doc_id, engine_id,
        # voice_id, speed) and often status, so index exactly that.
        await conn.execute("DROP INDEX IF EXISTS idx_chunk_audio_doc_id")
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_chunk_audio_doc_engine_voice_speed "
            "ON chunk_audio (doc_id, engine_id, voice_id, speed, status)"
        )
        await conn.execute("PRAGMA user_version = 17")
        await conn.commit()

    if version < 18:
        # Global `settings.skip_credits` (default on): don't speak photo-credit
        # blocks ("credit" kind). Not a per-document column.
        # Guarded: tests (and downgrade/upgrade round trips) rewind
        # `user_version` on a DB that already has the column.
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "skip_credits" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute(
                "ALTER TABLE settings ADD COLUMN skip_credits INTEGER NOT NULL DEFAULT 1"
            )
        await conn.execute("PRAGMA user_version = 18")
        await conn.commit()

    if version < 19:
        # Audio retention (docs/archive/audio-retention-plan.md): the two global
        # settings, `documents.audio_last_used_at` and
        # `jobs.delivered_at`. Guarded like v18 (tests rewind user_version
        # on DBs that already have the columns). All but `delivered_at` are
        # dropped again in v43.
        async def _cols(table: str) -> set[str]:
            cur = await conn.execute(f"PRAGMA table_info({table})")
            return {r[1] for r in await cur.fetchall()}

        settings_cols = await _cols("settings")
        if "keep_synthesized_audio" not in settings_cols:
            await conn.execute(
                "ALTER TABLE settings ADD COLUMN keep_synthesized_audio INTEGER NOT NULL DEFAULT 0"
            )
        if "audio_retention_days" not in settings_cols:
            await conn.execute(
                "ALTER TABLE settings ADD COLUMN audio_retention_days INTEGER NOT NULL DEFAULT 7"
            )
        doc_cols = await _cols("documents")
        if doc_cols and "audio_last_used_at" not in doc_cols:
            await conn.execute("ALTER TABLE documents ADD COLUMN audio_last_used_at TEXT")
        job_cols = await _cols("jobs")
        if job_cols and "delivered_at" not in job_cols:
            await conn.execute("ALTER TABLE jobs ADD COLUMN delivered_at TEXT")
        await conn.execute("PRAGMA user_version = 19")
        await conn.commit()

    if version < 20:
        # Per-book audio mode (ADR 0033): 'stream' | 'save' | 'full'.
        # Additive and guarded like v18/v19. Documents currently in the
        # generation queue (`background_synthesis = 1` or a
        # `queue_position`) become 'full'; everything else keeps 'save'
        # (today's behaviour: audio kept, whole-book work only when queued).
        cur = await conn.execute("PRAGMA table_info(documents)")
        if "audio_mode" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute(
                "ALTER TABLE documents ADD COLUMN audio_mode TEXT NOT NULL DEFAULT 'save' "
                "CHECK (audio_mode IN ('stream', 'save', 'full'))"
            )
        await conn.execute(
            "UPDATE documents SET audio_mode = 'full' "
            "WHERE background_synthesis = 1 OR queue_position IS NOT NULL"
        )
        await conn.execute("PRAGMA user_version = 20")
        await conn.commit()

    if version < 21:
        # "Start books at the first chapter": global `settings.start_at_body`
        # (default on) and the per-document detector result
        # (`documents.body_start_*`; version NULL = not computed yet, see
        # app/services/body_start.py). Guarded like v18-v20.
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "start_at_body" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE settings ADD COLUMN start_at_body INTEGER NOT NULL DEFAULT 1")
        cur = await conn.execute("PRAGMA table_info(documents)")
        doc_cols = {r[1] for r in await cur.fetchall()}
        for col, decl in (
            ("body_start_chapter_id", "TEXT"),
            ("body_start_sentence_id", "TEXT"),
            ("body_start_reason", "TEXT"),
            ("body_start_version", "INTEGER"),
        ):
            if col not in doc_cols:
                await conn.execute(f"ALTER TABLE documents ADD COLUMN {col} {decl}")
        await conn.execute("PRAGMA user_version = 21")
        await conn.commit()

    if version < 22:
        # "Auto-rewind on resume": global `settings.auto_rewind` (default on).
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "auto_rewind" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE settings ADD COLUMN auto_rewind INTEGER NOT NULL DEFAULT 1")
        await conn.execute("PRAGMA user_version = 22")
        await conn.commit()

    if version < 23:
        # "Configurable skip intervals": global skip back / forward seconds.
        cur = await conn.execute("PRAGMA table_info(settings)")
        cols = {r[1] for r in await cur.fetchall()}
        for col, default in (("skip_back_s", 15), ("skip_forward_s", 30)):
            if col not in cols:
                await conn.execute(f"ALTER TABLE settings ADD COLUMN {col} INTEGER NOT NULL DEFAULT {default}")
        await conn.execute("PRAGMA user_version = 23")
        await conn.commit()

    if version < 24:
        # "Bookmarks and notes": see schema.sql.
        await conn.executescript(_BOOKMARKS_DDL)
        await conn.execute("PRAGMA user_version = 24")
        await conn.commit()

    if version < 25:
        # "Group by author / series": detected metadata + user overrides.
        cur = await conn.execute("PRAGMA table_info(documents)")
        doc_cols = {r[1] for r in await cur.fetchall()}
        for col, decl in (
            ("author", "TEXT"),
            ("series", "TEXT"),
            ("series_index", "REAL"),
            ("title_override", "TEXT"),
            ("author_override", "TEXT"),
            ("series_override", "TEXT"),
            ("series_index_override", "REAL"),
            ("metadata_version", "INTEGER"),
        ):
            if col not in doc_cols:
                await conn.execute(f"ALTER TABLE documents ADD COLUMN {col} {decl}")
        await conn.execute("PRAGMA user_version = 25")
        await conn.commit()

    if version < 26:
        # "Collections": see schema.sql.
        await conn.executescript(_COLLECTIONS_DDL)
        await conn.execute("PRAGMA user_version = 26")
        await conn.commit()

    if version < 27:
        # "Listening stats": the sessions table + `documents.finished_at`.
        cur = await conn.execute("PRAGMA table_info(documents)")
        if "finished_at" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE documents ADD COLUMN finished_at TEXT")
            # Books already marked finished get a date so they count somewhere.
            await conn.execute(
                "UPDATE documents SET finished_at = COALESCE(last_active_at, created_at) WHERE finished = 1"
            )
        await conn.executescript(_STATS_DDL)
        await conn.execute("PRAGMA user_version = 27")
        await conn.commit()

    if version < 28:
        # Bookmark sync cursor on the SERVER clock (`synced_at`), so a phone
        # with a fast clock can't push `updated_at` past later desktop edits.
        cur = await conn.execute("PRAGMA table_info(bookmarks)")
        if "synced_at" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE bookmarks ADD COLUMN synced_at TEXT")
        await conn.execute("UPDATE bookmarks SET synced_at = updated_at WHERE synced_at IS NULL")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_bookmarks_synced ON bookmarks (synced_at)")
        await conn.execute("PRAGMA user_version = 28")
        await conn.commit()

    if version < 29:
        # "Pause all downloads": global `settings.downloads_paused`. While 1
        # the scheduler synthesizes nothing for queued ("full" audio mode)
        # books except what live playback of the playing book needs.
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "downloads_paused" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE settings ADD COLUMN downloads_paused INTEGER NOT NULL DEFAULT 0")
        await conn.execute("PRAGMA user_version = 29")
        await conn.commit()

    if version < 30:
        # `documents.prepared_at`: when a queued book finished preparing (the
        # Queue page's "Completed" list). Books already prepared ("full" audio
        # mode, no longer queued) get their last-used time so they show up.
        cur = await conn.execute("PRAGMA table_info(documents)")
        if "prepared_at" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE documents ADD COLUMN prepared_at TEXT")
            await conn.execute(
                "UPDATE documents SET prepared_at = COALESCE(audio_last_used_at, created_at) "
                "WHERE audio_mode = 'full' AND queue_position IS NULL"
            )
        await conn.execute("PRAGMA user_version = 30")
        await conn.commit()

    if version < 31:
        # "Prepare up to N books at once": global `settings.parallel_prepare`
        # (1-4). The desktop app reads it at launch (mirrored to
        # `launch.json`, see services/launch_settings.py) to decide how many
        # engine processes to start.
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "parallel_prepare" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE settings ADD COLUMN parallel_prepare INTEGER NOT NULL DEFAULT 1")
        await conn.execute("PRAGMA user_version = 31")
        await conn.commit()

    if version < 32:
        # `parallel_prepare` stopped being a fixed engine count (1-4, default
        # 1) and became an optional upper LIMIT on the automatic engine pool
        # (1-24, NULL = no limit, the default). Every existing row carries
        # the v31 default 1, which was never a user's choice (the setting
        # shipped the same day), so all rows reset to NULL. The column was
        # NOT NULL DEFAULT 1; rebuild it nullable.
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "parallel_prepare" in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE settings DROP COLUMN parallel_prepare")
        await conn.execute("ALTER TABLE settings ADD COLUMN parallel_prepare INTEGER")
        await conn.execute("PRAGMA user_version = 32")
        await conn.commit()

    if version < 33:
        # `chunk_audio.updated_at`: when a chunk's status last changed, for the
        # Queue page's "Couldn't finish" details (failed parts). NULL for
        # existing rows.
        cur = await conn.execute("PRAGMA table_info(chunk_audio)")
        if "updated_at" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE chunk_audio ADD COLUMN updated_at TEXT")
        await conn.execute("PRAGMA user_version = 33")
        await conn.commit()

    if version < 34:
        # `settings.learn_pool_size`: whether the engine pool remembers what
        # size held before (services/pool_history.py). On by default; off
        # stops recording and deletes the history file.
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "learn_pool_size" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE settings ADD COLUMN learn_pool_size INTEGER NOT NULL DEFAULT 1")
        await conn.execute("PRAGMA user_version = 34")
        await conn.commit()

    if version < 35:
        # `settings.gpu_mode` (full/balanced/paused) is gone (ADR 35): each
        # book's audio mode sets its lookahead, the engine pool scaler and
        # the idle unload give VRAM back, and "Pause all downloads" is the
        # one pause. A stored "paused" carries over as `downloads_paused`,
        # the closest remaining switch.
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "gpu_mode" in {r[1] for r in await cur.fetchall()}:
            await conn.execute("UPDATE settings SET downloads_paused = 1 WHERE gpu_mode = 'paused'")
            await conn.execute("ALTER TABLE settings DROP COLUMN gpu_mode")
        await conn.execute("PRAGMA user_version = 35")
        await conn.commit()

    if version < 36:
        # `settings.opus_bitrate_kbps`: the bitrate new audio is encoded at
        # (16/24/32/48). 24, the default: Kokoro's 24 kHz mono speech sounds
        # the same as at 48 (what earlier versions used) at half the size.
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "opus_bitrate_kbps" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE settings ADD COLUMN opus_bitrate_kbps INTEGER NOT NULL DEFAULT 24")
        await conn.execute("PRAGMA user_version = 36")
        await conn.commit()

    if version < 37:
        # `documents.language` / `language_version` (app/services/
        # doc_language.py). NULL for existing rows; the lifespan's language
        # backfill fills them from each document's text.json.
        cur = await conn.execute("PRAGMA table_info(documents)")
        doc_cols = {r[1] for r in await cur.fetchall()}
        if "language" not in doc_cols:
            await conn.execute("ALTER TABLE documents ADD COLUMN language TEXT")
        if "language_version" not in doc_cols:
            await conn.execute("ALTER TABLE documents ADD COLUMN language_version INTEGER")
        await conn.execute("PRAGMA user_version = 37")
        await conn.commit()

    if version < 38:
        # `settings.preferred_voices_json`: preferred voice per book
        # language (app/services/doc_language.py). Empty = automatic.
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "preferred_voices_json" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute(
                "ALTER TABLE settings ADD COLUMN preferred_voices_json TEXT NOT NULL DEFAULT '{}'"
            )
        await conn.execute("PRAGMA user_version = 38")
        await conn.commit()

    if version < 39:
        # `settings.enabled_engines_json`: the voice models turned on in
        # Settings besides Kokoro (app/services/voice_models.py, ADR 0038).
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "enabled_engines_json" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute(
                "ALTER TABLE settings ADD COLUMN enabled_engines_json TEXT NOT NULL DEFAULT '[]'"
            )
        await conn.execute("PRAGMA user_version = 39")
        await conn.commit()

    if version < 40:
        # `skip_references` per document and its default for new ones: reference
        # lists ("reference" blocks) aren't read aloud unless asked for.
        for table, column in (("documents", "skip_references"), ("settings", "default_skip_references")):
            cur = await conn.execute(f"PRAGMA table_info({table})")
            if column not in {r[1] for r in await cur.fetchall()}:
                await conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER NOT NULL DEFAULT 1")
        await conn.execute("PRAGMA user_version = 40")
        await conn.commit()

    if version < 41:
        # `documents.language_override`: the language chosen in "Edit details"
        # (app/services/doc_language.py).
        cur = await conn.execute("PRAGMA table_info(documents)")
        if "language_override" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE documents ADD COLUMN language_override TEXT")
        await conn.execute("PRAGMA user_version = 41")
        await conn.commit()

    if version < 42:
        # `settings.favourite_voices_json`: voices marked as favourites, as
        # a JSON list of {engine_id, voice_id}.
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "favourite_voices_json" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute(
                "ALTER TABLE settings ADD COLUMN favourite_voices_json TEXT NOT NULL DEFAULT '[]'"
            )
        await conn.execute("PRAGMA user_version = 42")
        await conn.commit()

    if version < 43:
        # Audio made while listening is no longer removed after some days
        # without use: it stays until the user deletes it. The settings and
        # the "last used" clock go.
        for table, column in (
            ("settings", "keep_synthesized_audio"),
            ("settings", "audio_retention_days"),
            ("documents", "audio_last_used_at"),
        ):
            cur = await conn.execute(f"PRAGMA table_info({table})")
            if column in {r[1] for r in await cur.fetchall()}:
                await conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        await conn.execute("PRAGMA user_version = 43")
        await conn.commit()

    if version < 44:
        # `settings.keep_earlier_voices`: parts already heard keep their voice
        # when a book gets another (app/services/mixed_voices.py, ADR 46).
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "keep_earlier_voices" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE settings ADD COLUMN keep_earlier_voices INTEGER NOT NULL DEFAULT 1")
        await conn.execute("PRAGMA user_version = 44")
        await conn.commit()

    if version < 45:
        # `library_ignored.size`/`sha256`: the deleted book's identity, so the
        # entry ignores that file rather than its name (#263, schema.sql).
        cur = await conn.execute("PRAGMA table_info(library_ignored)")
        cols = {r[1] for r in await cur.fetchall()}
        if "size" not in cols:
            await conn.execute("ALTER TABLE library_ignored ADD COLUMN size INTEGER")
        if "sha256" not in cols:
            await conn.execute("ALTER TABLE library_ignored ADD COLUMN sha256 TEXT")
        await conn.execute("PRAGMA user_version = 45")
        await conn.commit()

    if version < 46:
        # Zonos voices of languages without a preset: the English presets they
        # were read with gave way to native voices (`ZONOS_RENAMED`). Only the
        # settings move to them. A book keeps its voice id: its audio lives in
        # that voice's folder (services/mixed_voices.py), and the engine reads
        # the old id with the native voice of the same gender from now on.
        for old, new in ZONOS_RENAMED.items():
            await conn.execute(
                "UPDATE settings SET default_voice_id = ? WHERE default_engine_id = 'zonos' AND default_voice_id = ?",
                (new, old),
            )
        cur = await conn.execute("SELECT preferred_voices_json, favourite_voices_json FROM settings WHERE id = 1")
        row = await cur.fetchone()
        if row is not None:
            preferred, favourites = json.loads(row[0] or "{}"), json.loads(row[1] or "[]")
            zonos = preferred.get("zonos")
            if isinstance(zonos, dict):
                preferred["zonos"] = {lang: ZONOS_RENAMED.get(v, v) for lang, v in zonos.items()}
            kept: list = []
            for fav in favourites:
                if isinstance(fav, dict) and fav.get("engine_id") == "zonos" and fav.get("voice_id") in ZONOS_RENAMED:
                    fav = {**fav, "voice_id": ZONOS_RENAMED[fav["voice_id"]]}
                if fav not in kept:
                    kept.append(fav)
            await conn.execute(
                "UPDATE settings SET preferred_voices_json = ?, favourite_voices_json = ? WHERE id = 1",
                (json.dumps(preferred), json.dumps(kept)),
            )
        await conn.execute("PRAGMA user_version = 46")
        await conn.commit()

    if version < 47:
        # `settings.learn_pool_size` is gone (#342): the automatic engine
        # pool decides from the video memory free right now and keeps no
        # history. The history files are deleted at startup
        # (engine_scaler.remove_old_history).
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "learn_pool_size" in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE settings DROP COLUMN learn_pool_size")
        await conn.execute("PRAGMA user_version = 47")
        await conn.commit()

    if version < 48:
        # `settings.enabled_engines_json` (the voice models turned on) is gone
        # (ADR 0038, #340): a downloaded model can be used, and its engine
        # runs only while something needs it (services/voice_models.py).
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "enabled_engines_json" in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE settings DROP COLUMN enabled_engines_json")
        await conn.execute("PRAGMA user_version = 48")
        await conn.commit()

    if version < 49:
        # Tidying the library folder (app/services/library_tidy.py, ADR 50):
        # the setting, the folder it was agreed to for, what each book was
        # named, and every rename so it can be undone.
        await _add_tidy(conn)
        await conn.execute("PRAGMA user_version = 49")
        await conn.commit()

    if version < 50:
        # "Language learning" (#325): reference editions, words, and the
        # languages the user reads. See schema.sql.
        cur = await conn.execute("PRAGMA table_info(settings)")
        if "languages_read_json" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE settings ADD COLUMN languages_read_json TEXT NOT NULL DEFAULT '[]'")
        await conn.executescript(_LEARNING_DDL)
        await conn.execute("PRAGMA user_version = 50")
        await conn.commit()

    if version < 51:
        # `documents.learning`: the books in Learning; and
        # `documents.to_library`: added in the app, to be put in the library
        # folder (services/library_add.py).
        # A database of a test build of #325 had learning as its version 49
        # and never got the tidying.
        await _add_tidy(conn)
        cur = await conn.execute("PRAGMA table_info(documents)")
        if "learning" not in {r[1] for r in await cur.fetchall()}:
            await conn.execute("ALTER TABLE documents ADD COLUMN learning INTEGER NOT NULL DEFAULT 0")
            await conn.execute("UPDATE documents SET learning = 1 WHERE id IN (SELECT document_id FROM book_references)")
        await _add_column(conn, "documents", "to_library", "INTEGER NOT NULL DEFAULT 0")
        await conn.execute("PRAGMA user_version = 51")
        await conn.commit()

    if version < 52:
        # A folder for each collection (app/services/library_folders.py, ADR 52).
        await _add_column(conn, "settings", "collection_folders", "INTEGER NOT NULL DEFAULT 0")
        await _add_column(conn, "settings", "collection_folders_in", "TEXT")
        await _add_column(conn, "documents", "placed_folder", "TEXT")
        await _add_column(conn, "documents", "home_path", "TEXT")
        await conn.execute("PRAGMA user_version = 52")
        await conn.commit()

    if version < 53:
        # A bad scan's text (app/services/text_damage.py); its backfill fills it.
        await _add_column(conn, "documents", "text_damaged", "INTEGER")
        await conn.execute("PRAGMA user_version = 53")
        await conn.commit()

    if version < 54:
        # "Open with > Kotoba" only opens a file, unless this is on.
        await _add_column(conn, "settings", "add_opened_files", "INTEGER NOT NULL DEFAULT 0")
        await conn.execute("PRAGMA user_version = 54")
        await conn.commit()

    if version < 55:
        # "From where you are" in the Prepare dialog (services/generation.py).
        await _add_column(conn, "documents", "prepare_from_sentence_id", "TEXT")
        await conn.execute("PRAGMA user_version = 55")
        await conn.commit()

    if version < 56:
        # "Read next" (app/services/next_books.py).
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS read_next ("
            "document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE, "
            "sort_order INTEGER NOT NULL DEFAULT 0, added_at TEXT NOT NULL, again INTEGER NOT NULL DEFAULT 0)"
        )
        await conn.execute("PRAGMA user_version = 56")
        await conn.commit()

    if version < 57:
        # When a book that was only opened was last opened (services/trash.py).
        await _add_column(conn, "documents", "opened_at", "TEXT")
        await conn.execute("PRAGMA user_version = 57")
        await conn.commit()

    if version < 58:
        # Collections and details as files in the library folder
        # (app/services/library_files.py, ADR 61).
        await _add_column(conn, "settings", "library_files", "INTEGER NOT NULL DEFAULT 1")
        await conn.execute("CREATE TABLE IF NOT EXISTS library_files (id INTEGER PRIMARY KEY CHECK (id = 1), seen TEXT NOT NULL)")
        await conn.execute("PRAGMA user_version = 58")
        await conn.commit()

    if version < 59:
        # Audiobooks read by a person (app/services/recordings, ADR 63).
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS recordings ("
            "document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE, voice_id TEXT NOT NULL UNIQUE, "
            "title TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT '', narrator TEXT NOT NULL DEFAULT '', "
            "language TEXT, duration_s REAL NOT NULL DEFAULT 0, files_json TEXT NOT NULL, "
            "own_text INTEGER NOT NULL DEFAULT 0, text_s REAL NOT NULL DEFAULT 0, heard INTEGER NOT NULL DEFAULT 0, "
            "fitted INTEGER NOT NULL DEFAULT 0, used INTEGER NOT NULL DEFAULT 0, error TEXT, match_json TEXT, "
            "created_at TEXT NOT NULL)"
        )
        await conn.execute("PRAGMA user_version = 59")
        await conn.commit()

    # Future migrations: `if version < 21: ... ALTER TABLE ...`
