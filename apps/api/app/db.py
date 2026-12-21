"""SQLite access: connection lifecycle + `PRAGMA user_version` migrations.

One `aiosqlite` connection is opened at app startup (lifespan) and shared
across requests — SQLite serializes writes internally, and `PRAGMA
journal_mode=WAL` lets reads proceed concurrently with a writer. No ORM:
`schema.sql` is hand-written and versioned via `PRAGMA user_version`, per
the plan's Stack section.
"""

from __future__ import annotations

from pathlib import Path

import aiosqlite

SCHEMA_PATH = Path(__file__).parent / "schema.sql"

# Bump this and add a migration branch in `_migrate` when schema.sql changes
# in a way existing databases need to catch up on. schema.sql itself always
# holds the full CURRENT-version shape, applied in one shot for a fresh DB.
SCHEMA_VERSION = 43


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


# Web articles and feeds (#140, proof of concept). Not in schema.sql and no
# SCHEMA_VERSION bump, on purpose: the version stays what `main` has, so a
# library opened with this branch still opens in every other build, which
# ignores these tables. A real version of the feature gets a normal migration.
_WEB_DDL = """
CREATE TABLE IF NOT EXISTS web_articles (
    document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    url TEXT NOT NULL,
    url_key TEXT NOT NULL,
    requested_key TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_web_articles_key ON web_articles (url_key);
CREATE INDEX IF NOT EXISTS idx_web_articles_requested ON web_articles (requested_key);
CREATE TABLE IF NOT EXISTS feeds (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    site_url TEXT,
    added_at TEXT NOT NULL,
    refreshed_at TEXT
);
CREATE TABLE IF NOT EXISTS feed_items (
    feed_id TEXT NOT NULL REFERENCES feeds(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    url TEXT,
    url_key TEXT,
    title TEXT NOT NULL,
    author TEXT,
    published_at TEXT,
    summary TEXT NOT NULL DEFAULT '',
    content_html TEXT,
    first_seen_at TEXT NOT NULL,
    PRIMARY KEY (feed_id, id)
);
"""


async def open_db(db_path: Path) -> aiosqlite.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(db_path)
    conn.row_factory = aiosqlite.Row
    try:
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA foreign_keys=ON")
        await _migrate(conn)
        await conn.executescript(_WEB_DDL)
        await conn.commit()
    except BaseException:
        # Its worker thread would otherwise keep the process (and the file) open.
        await conn.close()
        raise
    return conn


async def _migrate(conn: aiosqlite.Connection) -> None:
    cur = await conn.execute("PRAGMA user_version")
    row = await cur.fetchone()
    version = row[0] if row else 0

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
        # Audio retention (docs/audio-retention-plan.md): the two global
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

    # Future migrations: `if version < 21: ... ALTER TABLE ...`
