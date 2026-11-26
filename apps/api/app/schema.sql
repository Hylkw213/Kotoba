-- Kotoba — SQLite schema.
--
-- Migrations are applied by app/db.py based on PRAGMA user_version. This
-- file always holds the FULL schema for the CURRENT `SCHEMA_VERSION` (a
-- fresh DB runs this file in one shot rather than replaying every
-- historical migration) -- when the schema changes, bump SCHEMA_VERSION in
-- db.py, add an `if version < N: ALTER TABLE ...` branch there for
-- existing databases, AND update the shape here to match for new ones.

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    filename TEXT NOT NULL,
    page_count INTEGER,
    status TEXT NOT NULL DEFAULT 'uploaded',   -- uploaded|extracting|ready|failed
    error TEXT,
    created_at TEXT NOT NULL,
    engine_id TEXT,
    voice_id TEXT,
    speed REAL NOT NULL DEFAULT 1.0,
    skip_captions INTEGER NOT NULL DEFAULT 0,
    skip_footnotes INTEGER NOT NULL DEFAULT 0,
    skip_tables INTEGER NOT NULL DEFAULT 0,
    -- Front matter (metadata blocks: copyright page, bylines/affiliations,
    -- dedication...) is skipped by default for NEW documents -- unlike the
    -- other skip_* toggles, which default off. Existing databases get this
    -- column backfilled to 1 too (see db.py's SCHEMA_VERSION 3 migration)
    -- so upgrading doesn't retroactively turn front matter back on for
    -- docs a user already had playing.
    skip_front_matter INTEGER NOT NULL DEFAULT 1,
    position_sentence_id TEXT,
    position_offset_s REAL NOT NULL DEFAULT 0,
    total_words INTEGER,
    -- The imported file's path relative to the library folder root (e.g.
    -- "Asimov/Foundation/Foundation.epub"), stored as TEXT like every
    -- other id column here -- NULL for documents that weren't imported
    -- from a library folder (every plain upload). Set once, at auto-
    -- import time, by `POST /api/library/sync` (or the startup sync, see
    -- app/main.py's lifespan); used to skip a book already imported on a
    -- later sync, and by the frontend to split the "Documents"/"Library"
    -- sidebar tabs. See app/db.py's SCHEMA_VERSION 7 migration and
    -- app/services/library_sync.py.
    library_book_id TEXT,
    -- 1 = the scheduler may synthesize this whole document in the
    -- background ("Generate" on a library card / "Generate all"). 0 (the
    -- default) = audio is only synthesized while the document is actually
    -- being played -- opening a book, or merely having it in the library,
    -- never starts the GPU. See app/services/scheduler/queue_selection.py::QueueSelector.docs_for_engine
    -- and app/db.py's SCHEMA_VERSION 8 migration.
    background_synthesis INTEGER NOT NULL DEFAULT 0,
    -- Place in the explicit generation queue (M11): NULL = not queued,
    -- otherwise a non-negative integer that orders this document against
    -- every other queued one (ascending; gaps are fine, ties break by
    -- rowid). Set whenever `background_synthesis` is turned on and
    -- cleared when it's turned off -- `background_synthesis` stays the
    -- single "is this book queued?" flag (`PATCH /api/docs/{id}/settings`
    -- keeps working unchanged); this column only says *in what order*. The invariant
    -- "background_synthesis=1 <=> queue_position IS NOT NULL" is
    -- maintained entirely by app/services/generation.py -- no other code
    -- writes this column. See app/db.py's SCHEMA_VERSION 13 migration and
    -- app/services/scheduler/queue_selection.py::QueueSelector.doc_rank_key, which reads it to rank
    -- queued documents against each other.
    queue_position INTEGER,
    -- Per-book audio mode (ADR 0033), cycled by the reader's top-bar icon:
    --   'stream' = listen only: <= BALANCED_BUFFER_S ahead of the playhead,
    --              audio deleted once another book becomes the playing one
    --              (and at startup);
    --   'save'   = same 15-min lookahead, audio kept (normal retention);
    --   'full'   = in the generation queue, whole book, speed per the
    --              global gpu_mode.
    -- 'full' is kept in step with `background_synthesis` / `queue_position`
    -- by app/services/generation.py (enqueue sets it, an explicit dequeue
    -- resets it to 'save'; a book that finishes generating stays 'full').
    -- Distinct from `ephemeral`, which discards the whole document.
    audio_mode TEXT NOT NULL DEFAULT 'save' CHECK (audio_mode IN ('stream', 'save', 'full')),
    -- Where the book's real content starts (textpipe.body_start); NULL ids =
    -- nothing to skip. `body_start_version` NULL = not computed yet (see
    -- app/services/body_start.py::BODY_START_VERSION).
    body_start_chapter_id TEXT,
    body_start_sentence_id TEXT,
    body_start_reason TEXT,
    body_start_version INTEGER,
    -- How far through the document's text `position_sentence_id` is, as
    -- a 0..1 fraction -- recomputed on every position write (see
    -- app/services/reading_progress.py) so the library grid can show
    -- "31% read" for every card without opening its chunks.json. NULL =
    -- never computed (a doc that predates the column, or whose position
    -- couldn't be located). See app/db.py's SCHEMA_VERSION 9 migration.
    reading_progress REAL,
    -- mtime of the KOReader `.sdr/metadata.<ext>.lua` sidecar last
    -- imported for this library book (see app/services/koreader_sidecar.py)
    -- -- a library sync re-applies a sidecar only when this differs, so a
    -- position moved inside the app isn't clobbered by an unchanged
    -- sidecar on the next sync. NULL for plain uploads / books with no
    -- sidecar.
    koreader_sidecar_mtime REAL,
    -- `koreader_sidecar.RESOLVER_VERSION` that produced the stored
    -- position, so improving the xpointer -> sentence resolution can
    -- re-import sidecars that haven't changed (the mtime check above
    -- would otherwise keep a wrong sentence forever). NULL = written
    -- before this column existed, treated as version 1. See app/db.py's
    -- SCHEMA_VERSION 12 migration.
    koreader_resolver_version INTEGER,
    -- 1 = the user explicitly marked this book finished (library card's
    -- hamburger menu). Independent of `reading_progress` -- it doesn't
    -- move `position_sentence_id`, so resuming playback later doesn't
    -- silently clear it, and it isn't cleared by further reading either;
    -- only another explicit toggle changes it. See app/db.py's
    -- SCHEMA_VERSION 10 migration.
    finished INTEGER NOT NULL DEFAULT 0,
    -- NULL = active. Set to "now" (UTC isoformat, like every other
    -- timestamp column here) by `DELETE /api/docs/{id}` instead of
    -- actually removing the row -- the document disappears from every
    -- normal listing/lookup (see routers/documents.py's `_fetch_doc_row`/
    -- `list_documents`) but is recoverable via `POST
    -- /api/docs/{id}/restore` until app/services/trash.py's periodic
    -- purge (TRASH_RETENTION_DAYS after this timestamp) deletes it for
    -- real -- DB rows, the docs/{id} dir, and, for a library import, the
    -- source file itself. See db.py's SCHEMA_VERSION 11 migration.
    deleted_at TEXT,
    -- 1 = "listen only": the user doesn't want this book kept. Copied from
    -- `settings.default_ephemeral` at upload time (plain uploads only --
    -- library imports never are). `DELETE /api/docs/{id}` on one removes
    -- it for good instead of moving it to the trash, and the frontend
    -- issues that DELETE as soon as the book is closed; app/services/
    -- trash.py's purge also sweeps any left behind (tab closed mid-listen)
    -- once `last_active_at` is EPHEMERAL_IDLE_HOURS old. PATCH
    -- `ephemeral: false` ("Keep this book") turns it into a normal
    -- document. See db.py's SCHEMA_VERSION 14 migration.
    ephemeral INTEGER NOT NULL DEFAULT 0,
    -- Last time a reading position was written for this document (UTC
    -- isoformat), NULL = never -- the purge above falls back to
    -- `created_at`. Only read for ephemeral documents.
    last_active_at TEXT,
    -- Latest extraction progress while `status = 'extracting'` -- mirrors
    -- the `extract.progress` SSE payload (`{stage, pct}`, see
    -- app/services/extraction.py's `on_progress`/textpipe.pipeline.run's
    -- stages: extract|ocr|structure|blocks|chunk) so the library grid can
    -- show a freshly-loaded page's current stage without waiting for the
    -- next SSE tick. Both NULL once extraction finishes (ready or failed)
    -- -- there's nothing to show once a doc leaves `extracting`. See
    -- app/db.py's SCHEMA_VERSION 15 migration.
    extract_stage TEXT,
    extract_pct REAL,
    -- Last time this document's chunk audio was served, synthesized into or
    -- exported (UTC isoformat, bumped at most once a minute) -- the clock
    -- for app/services/audio_retention.py's auto-cleanup. NULL = no audio
    -- (or not yet backfilled at startup). See db.py's SCHEMA_VERSION 19
    -- migration and docs/audio-retention-plan.md.
    audio_last_used_at TEXT
);

-- Per-(engine, voice, speed) synthesis status for each chunk. Unused until
-- M3 (the audio pipeline), but created now so the schema doesn't need a
-- migration to add it later.
CREATE TABLE IF NOT EXISTS chunk_audio (
    doc_id TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    engine_id TEXT NOT NULL,
    voice_id TEXT NOT NULL,
    speed REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',    -- pending|synthesizing|ready|failed|degraded
    duration_s REAL,
    timing_source TEXT,                        -- native|interpolated|none
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    path TEXT,
    PRIMARY KEY (doc_id, chunk_id, engine_id, voice_id, speed)
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL,
    kind TEXT NOT NULL,                        -- extract|export
    status TEXT NOT NULL DEFAULT 'pending',    -- pending|running|done|failed|cancelled
    progress REAL NOT NULL DEFAULT 0,
    message TEXT,
    params_json TEXT,
    result_path TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    -- Latest `services.progress.ProgressTracker.snapshot()` for this job,
    -- as JSON -- richer than `progress`/`message` (stage, done/total unit
    -- counts, current rate, ETA). `progress`/`message` are kept as-is for
    -- older readers; added in SCHEMA_VERSION 2, see app/db.py.
    progress_json TEXT,
    -- Export jobs: when the phone confirmed it saved the file
    -- (`POST /api/exports/{id}/delivered`). NULL = not delivered.
    delivered_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_doc_id ON jobs (doc_id);
-- Not (doc_id) alone: the primary key already leads with doc_id. See
-- db.py's SCHEMA_VERSION 17 migration.
CREATE INDEX IF NOT EXISTS idx_chunk_audio_doc_engine_voice_speed
    ON chunk_audio (doc_id, engine_id, voice_id, speed, status);
-- Backs the "already imported?" lookup a library sync does against every
-- id it scans (a folder can hold thousands of files) -- see
-- app/services/library_sync.py::sync_library.
CREATE INDEX IF NOT EXISTS idx_documents_library_book_id ON documents (library_book_id);

-- Library books the user deleted from the app -- a later sync must not
-- re-import them, even once app/services/trash.py has purged the
-- document row and (for a library import) the source file itself, so
-- this is never cleaned up by the purge. `DELETE /api/docs/{id}` on a
-- library-imported document adds its library_book_id here; `POST
-- /api/docs/{id}/restore` removes it again. See app/services/
-- library_sync.py.
CREATE TABLE IF NOT EXISTS library_ignored (
    library_book_id TEXT PRIMARY KEY,
    ignored_at TEXT NOT NULL
);

-- App-level defaults applied to NEWLY uploaded documents (see
-- `routers/documents.py::upload_document`) -- a single row (id=1),
-- never a per-user table (single-user app per the plan). Changing these
-- via `PUT /api/settings` never touches existing documents' own
-- engine_id/voice_id/speed/skip_* -- those are copied onto each document
-- at upload time and from then on are that document's own settings.
-- `gpu_mode` ("full"|"balanced"|"paused") is the "free the GPU" control (see
-- app/services/engines.py::EngineManager.set_gpu_mode and app/services/
-- scheduler/queue_selection.py's gpu_mode branches in `next_job`) -- unlike every other
-- column here it is NOT a per-document default: it's a live, global
-- switch that takes effect immediately on `PUT /api/settings` (unloads
-- engines / retargets the scheduler), independent of any document.
CREATE TABLE IF NOT EXISTS settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    default_engine_id TEXT NOT NULL DEFAULT 'kokoro',
    default_voice_id TEXT NOT NULL DEFAULT 'af_heart',
    default_speed REAL NOT NULL DEFAULT 1.0,
    default_skip_captions INTEGER NOT NULL DEFAULT 0,
    default_skip_footnotes INTEGER NOT NULL DEFAULT 0,
    default_skip_tables INTEGER NOT NULL DEFAULT 0,
    default_skip_front_matter INTEGER NOT NULL DEFAULT 1,
    gpu_mode TEXT NOT NULL DEFAULT 'balanced',
    -- VRAM (MB) the governor keeps free for the desktop/games (see
    -- app/services/vram.py) -- a live switch like gpu_mode, not a
    -- per-document default; default mirrors GPU_VRAM_RESERVE_MB's own
    -- default (config.py), see db.py's SCHEMA_VERSION 6 migration.
    vram_reserve_mb INTEGER NOT NULL DEFAULT 4096,
    -- The actual, specific absolute host path to the folder to scan for
    -- PDF/EPUB files -- live/user-editable via Settings. NULL (no default,
    -- unlike every other column here) means "not configured yet"; must
    -- resolve to a subpath of (or exactly) the host's home directory,
    -- which is bind-mounted into the api container automatically, or
    -- `app/services/library_scan.py::resolve_library_path` rejects it.
    -- See db.py's SCHEMA_VERSION 7 migration.
    library_folder_path TEXT,
    -- "Listen only": 1 = new uploads are created `ephemeral` (see the
    -- documents column) -- discarded once closed rather than kept.
    default_ephemeral INTEGER NOT NULL DEFAULT 0,
    -- GLOBAL (not per-document): 1 = photo-credit blocks ("credit" kind) are
    -- skipped by playback, synthesis and export. See db.py's SCHEMA_VERSION 18
    -- migration.
    skip_credits INTEGER NOT NULL DEFAULT 1,
    -- GLOBAL audio retention (see app/services/audio_retention.py): 1 = never
    -- auto-delete synthesized audio / delivered exports. Otherwise chunk
    -- audio unused for `audio_retention_days` days is removed. See db.py's
    -- SCHEMA_VERSION 19 migration.
    keep_synthesized_audio INTEGER NOT NULL DEFAULT 0,
    audio_retention_days INTEGER NOT NULL DEFAULT 7,
    -- GLOBAL: 1 = books start at their first chapter (documents.body_start_*).
    start_at_body INTEGER NOT NULL DEFAULT 1
);

INSERT OR IGNORE INTO settings (id) VALUES (1);
