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
    -- Reference lists. On by default, for existing books too: their text has
    -- no "reference" blocks until it is extracted again.
    skip_references INTEGER NOT NULL DEFAULT 1,
    position_sentence_id TEXT,
    position_offset_s REAL NOT NULL DEFAULT 0,
    total_words INTEGER,
    -- The book's language as textpipe found it ("en", "es", "pt-BR"...;
    -- NULL = unknown), and whether it has been worked out yet
    -- (`language_version` NULL = not yet). See app/services/doc_language.py.
    language TEXT,
    language_version INTEGER,
    -- The language chosen in "Edit details" (NULL = automatic: `language`).
    -- A re-extract rewrites `language` only.
    language_override TEXT,
    -- The imported file's path relative to the library folder root (e.g.
    -- "Asimov/Foundation/Foundation.epub"), stored as TEXT like every
    -- other id column here -- NULL for documents that weren't imported
    -- from a library folder (every plain upload). Set once, at auto-
    -- import time, by `POST /api/library/sync` (or the startup sync, see
    -- app/startup.py's lifespan); used to skip a book already imported on a
    -- later sync, and by the frontend to split the "Documents"/"Library"
    -- sidebar tabs. See app/db.py's SCHEMA_VERSION 7 migration and
    -- app/services/library_sync.py.
    library_book_id TEXT,
    -- The path Kotoba gave the file when it tidied the library folder
    -- (services/library_tidy.py). NULL = never. Another file name than in
    -- `library_book_id`: the user renamed it since; left alone.
    placed_path TEXT,
    -- The collection's folder Kotoba put the file in, and the path without
    -- extension it had before that (services/library_folders.py). NULL = never.
    -- In another folder than `placed_folder`: the user moved it since.
    -- SCHEMA_VERSION 52.
    placed_folder TEXT,
    home_path TEXT,
    -- 1 = added in the app: its file still has to be put in the library
    -- folder (services/library_add.py). SCHEMA_VERSION 51.
    to_library INTEGER NOT NULL DEFAULT 0,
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
    --   'stream' = listen only: <= LOOKAHEAD_BUFFER_S ahead of the playhead,
    --              audio deleted once another book becomes the playing one
    --              (and at startup);
    --   'save'   = same 15-min lookahead, audio kept;
    --   'full'   = in the generation queue, whole book.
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
    -- 1 = the book is in Learning (#325): the reader has
    -- the translation, looking up words and the listening modes.
    learning INTEGER NOT NULL DEFAULT 0,
    -- 1 = the text is a bad scan, full of cut words (textpipe.damage); NULL =
    -- not checked yet (app/services/text_damage.py).
    text_damaged INTEGER,
    -- When the book was finished: set when `finished` flips on or playback
    -- reaches the end (a listening session with `reached_end`), cleared when
    -- `finished` flips off or the listening history is cleared. NULL = not
    -- finished. Feeds "books finished" in /api/stats (schema v27).
    finished_at TEXT,
    -- When a queued book finished preparing (set by services/generation.py::
    -- handle_doc_complete, cleared when its audio is removed / it leaves the
    -- queue by hand). Feeds the Queue page's Completed list (schema v30).
    prepared_at TEXT,
    -- Prepare only from this sentence on ("From where you are"): the reading
    -- position when the book was queued. NULL = the whole book. Written by
    -- services/generation.py; follows its sentence through a re-extraction.
    -- SCHEMA_VERSION 55.
    prepare_from_sentence_id TEXT,
    -- NULL = active. Set to "now" (UTC isoformat, like every other
    -- timestamp column here) by `DELETE /api/docs/{id}` instead of
    -- actually removing the row -- the document disappears from every
    -- normal listing/lookup (see routers/documents.py's `fetch_doc_row`/
    -- `list_documents`) but is recoverable via `POST
    -- /api/docs/{id}/restore` until app/services/trash.py's periodic
    -- purge (TRASH_RETENTION_DAYS after this timestamp) deletes it for
    -- real -- DB rows, the docs/{id} dir, and, for a library import, the
    -- source file itself. See db.py's SCHEMA_VERSION 11 migration.
    deleted_at TEXT,
    -- 1 = opened without adding it: the user hasn't asked to keep this book.
    -- From the upload's `once`/`opened` (library imports never are).
    -- `DELETE /api/docs/{id}` on one removes it for good instead of moving it
    -- to the trash, and app/services/trash.py's purge removes it once
    -- `last_active_at` and `opened_at` are EPHEMERAL_IDLE_DAYS old. PATCH `ephemeral: false`
    -- ("Add to library") turns it into a normal document. See db.py's
    -- SCHEMA_VERSION 14 migration.
    ephemeral INTEGER NOT NULL DEFAULT 0,
    -- Last time a reading position was written for this document (UTC
    -- isoformat), NULL = never -- the purge above falls back to
    -- `created_at`.
    last_active_at TEXT,
    -- When an ephemeral document was last opened (its text asked for), also
    -- without its place moving. NULL for others.
    opened_at TEXT,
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
    -- Bibliographic metadata read from the source file (textpipe.metadata):
    -- author(s) joined with ", ", series name and index within it. The
    -- *_override columns hold the user's manual edits ("Edit details"); a
    -- re-extract rewrites only the detected columns, so a fix survives.
    -- An override of '' (series_index_override: -1) means "cleared on
    -- purpose" and beats a detected value. NULL override = use detected.
    -- `title` itself stays the displayed title; `title_override` just stops
    -- a re-extract from replacing a hand-edited one.
    -- `metadata_version` NULL = the one-off backfill from the stored source
    -- file hasn't run yet (see extraction.backfill_metadata).
    author TEXT,
    series TEXT,
    series_index REAL,
    title_override TEXT,
    author_override TEXT,
    series_override TEXT,
    series_index_override REAL,
    metadata_version INTEGER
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
    -- Last status change (UTC ISO); shown in the failed-parts list. Added in
    -- SCHEMA_VERSION 33; NULL for rows written before that.
    updated_at TEXT,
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
-- re-import them while they are in the trash. `DELETE /api/docs/{id}` on
-- a library-imported document adds its library_book_id here; `POST
-- /api/docs/{id}/restore` removes it again. It ignores that file, not the
-- name (#263): a sync imports a different file saved under the name and
-- drops the entry (app/services/library_sync.py::_still_ignored), and
-- app/services/trash.py drops it once the purge has dealt with the file.
-- `size`/`sha256` are the book's, kept when the purge couldn't reach the
-- folder (the document's own copy is gone then); NULL otherwise, when the
-- trashed document's stored copy says what the book is. SCHEMA_VERSION 45.
CREATE TABLE IF NOT EXISTS library_ignored (
    library_book_id TEXT PRIMARY KEY,
    ignored_at TEXT NOT NULL,
    size INTEGER,
    sha256 TEXT
);

-- App-level defaults applied to NEWLY uploaded documents (see
-- `routers/documents.py::upload_document`) -- a single row (id=1),
-- never a per-user table (single-user app per the plan). Changing these
-- via `PUT /api/settings` never touches existing documents' own
-- engine_id/voice_id/speed/skip_* -- those are copied onto each document
-- at upload time and from then on are that document's own settings.
CREATE TABLE IF NOT EXISTS settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    default_engine_id TEXT NOT NULL DEFAULT 'kokoro',
    default_voice_id TEXT NOT NULL DEFAULT 'af_heart',
    default_speed REAL NOT NULL DEFAULT 1.0,
    default_skip_captions INTEGER NOT NULL DEFAULT 0,
    default_skip_footnotes INTEGER NOT NULL DEFAULT 0,
    default_skip_tables INTEGER NOT NULL DEFAULT 0,
    default_skip_front_matter INTEGER NOT NULL DEFAULT 1,
    default_skip_references INTEGER NOT NULL DEFAULT 1,
    -- VRAM (MB) the governor keeps free for the desktop/games (see
    -- app/services/vram.py) -- a live, global switch, not a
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
    -- No longer used: the "Listen only" setting. Opening a book without adding
    -- it took its place.
    default_ephemeral INTEGER NOT NULL DEFAULT 0,
    -- 1 = a file opened with Kotoba from the file manager is added to the
    -- library; 0 = it only opens (its document is `ephemeral`).
    add_opened_files INTEGER NOT NULL DEFAULT 0,
    -- GLOBAL (not per-document): 1 = photo-credit blocks ("credit" kind) are
    -- skipped by playback, synthesis and export. See db.py's SCHEMA_VERSION 18
    -- migration.
    skip_credits INTEGER NOT NULL DEFAULT 1,
    -- GLOBAL: 1 = books start at their first chapter (documents.body_start_*).
    start_at_body INTEGER NOT NULL DEFAULT 1,
    -- GLOBAL: 1 = playback resumes a few seconds back (apps' auto-rewind).
    auto_rewind INTEGER NOT NULL DEFAULT 1,
    -- GLOBAL: skip back / forward button seconds (10/15/30/45/60).
    skip_back_s INTEGER NOT NULL DEFAULT 15,
    skip_forward_s INTEGER NOT NULL DEFAULT 30,
    -- GLOBAL: 1 = "Pause all downloads": queued ("full" audio mode) books
    -- are not synthesized; the playing book still is. See db.py's
    -- SCHEMA_VERSION 29 migration and QueueSelector.downloads_paused.
    downloads_paused INTEGER NOT NULL DEFAULT 0,
    -- GLOBAL: "Engines per book" (1-24), an upper LIMIT on the automatic
    -- engine pool, which prepares one book at a time with every engine on it
    -- (ADR 36). NULL (default) = no limit. SCHEMA_VERSION 31/32.
    parallel_prepare INTEGER,
    -- GLOBAL: Opus bitrate (kbps) NEW audio is encoded at: 16/24/32/48
    -- (Settings > "Audio quality"). Existing parts keep theirs. SCHEMA_VERSION 36.
    opus_bitrate_kbps INTEGER NOT NULL DEFAULT 24,
    -- Preferred voice per book language, as JSON {engine_id: {"es":
    -- "ef_dora", ...}} keyed by primary language subtag. Used, without
    -- asking, when a new book in that language gets its voice
    -- (app/services/doc_language.py). SCHEMA_VERSION 38.
    preferred_voices_json TEXT NOT NULL DEFAULT '{}',
    -- Voices marked as favourites, as a JSON list of {engine_id, voice_id}.
    -- SCHEMA_VERSION 42.
    favourite_voices_json TEXT NOT NULL DEFAULT '[]',
    -- GLOBAL: 1 = when a book changes voice, the parts already heard keep
    -- theirs (app/services/mixed_voices.py, ADR 46). SCHEMA_VERSION 44.
    keep_earlier_voices INTEGER NOT NULL DEFAULT 1,
    -- Language learning (#325): a JSON list of primary language subtags.
    -- SCHEMA_VERSION 50.
    languages_read_json TEXT NOT NULL DEFAULT '[]',
    -- GLOBAL: 1 = books in the library folder are named after their title
    -- (app/services/library_tidy.py, ADR 50). `tidied_folder` is the folder
    -- the user agreed to that for: another one is asked about first.
    -- SCHEMA_VERSION 49.
    organize_library INTEGER NOT NULL DEFAULT 0,
    tidied_folder TEXT,
    -- GLOBAL: 1 = books in a collection are in a folder named after it
    -- (app/services/library_folders.py, ADR 52), and the library folder that
    -- was agreed to for. SCHEMA_VERSION 52.
    collection_folders INTEGER NOT NULL DEFAULT 0,
    collection_folders_in TEXT,
    -- GLOBAL: 1 = collections, book details and reading settings are also files
    -- in the library folder (app/services/library_files.py, ADR 61). On by default.
    -- SCHEMA_VERSION 58.
    library_files INTEGER NOT NULL DEFAULT 1
);

-- What those files said when they and the library were last the same (JSON), to
-- tell which side changed something. SCHEMA_VERSION 58.
CREATE TABLE IF NOT EXISTS library_files (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    seen TEXT NOT NULL
);

-- Every file Kotoba renamed in a library folder (paths relative to `folder`),
-- so the old names can be put back. SCHEMA_VERSION 49.
CREATE TABLE IF NOT EXISTS library_moves (
    id INTEGER PRIMARY KEY,
    folder TEXT NOT NULL,
    from_path TEXT NOT NULL,
    to_path TEXT NOT NULL,
    moved_at TEXT NOT NULL
);

INSERT OR IGNORE INTO settings (id) VALUES (1);

-- "Bookmarks and notes" (listening-features-plan item 6). Ids are created on
-- the client (the phone works offline). `sentence_id` is positional, so a
-- re-extract re-anchors each bookmark by `quote`/`context_hash`
-- (services/bookmarks.py); `lost` = "can't find this passage" after that.
-- Deletes are soft (`deleted_at`) so the phone's sync sees them.
CREATE TABLE IF NOT EXISTS bookmarks (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    sentence_id TEXT NOT NULL,
    offset_s REAL NOT NULL DEFAULT 0,
    end_sentence_id TEXT,          -- optional range end; NULL = a point
    quote TEXT NOT NULL,           -- the sentence text(s) at creation time
    context_hash TEXT NOT NULL,    -- hash of quote + the next sentence
    chapter_title TEXT,
    note TEXT,
    lost INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,      -- client-supplied; last-write-wins only
    deleted_at TEXT,
    synced_at TEXT                 -- SERVER clock of the last write; the sync cursor
);
CREATE INDEX IF NOT EXISTS idx_bookmarks_doc ON bookmarks (document_id, deleted_at);
CREATE INDEX IF NOT EXISTS idx_bookmarks_updated ON bookmarks (updated_at);
CREATE INDEX IF NOT EXISTS idx_bookmarks_synced ON bookmarks (synced_at);

-- "Collections" (listening-features-plan item 7). A book can be in any
-- number of collections. Trashing a book keeps its rows (the listing
-- filters on documents.deleted_at); a restore brings it back.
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

-- "Read next" (app/services/next_books.py): the books to read next, in the
-- user's own order. A finished book keeps its row and is left out of the list,
-- so "Mark as unfinished" puts it back. `again` = 1: it was finished already
-- when it was added, to read it again. SCHEMA_VERSION 56.
CREATE TABLE IF NOT EXISTS read_next (
    document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    sort_order INTEGER NOT NULL DEFAULT 0,
    added_at TEXT NOT NULL,
    again INTEGER NOT NULL DEFAULT 0
);

-- "Listening stats" (listening-features-plan item 9). One row per listening
-- session (not per tick); `id` is a client uuid so a resync upserts instead of
-- double counting. `listened_s` is wall-clock playing time, `content_s` the
-- book time covered (1 h at 2x = 2 h). `device` is 'desktop' or
-- 'phone:<pair id>'. Sessions outlive nothing: deleting the book cascades.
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

-- "Learning edition" (#325): the text shown next to a book in a language you
-- are learning. Either another book in the library (`reference_document_id`,
-- matched sentence by sentence) or, when there is none, a machine translation
-- into `language`. One per book. The matches themselves are in the document's
-- folder (`reference.json`, services/learning/reference.py); what the user
-- corrected is here, so matching again keeps it: `chapters_json` {chapter id:
-- [reference chapter ids]}, `fixes_json` a list of matches made by hand, with
-- the sentences' text so they can be found again after a re-extract.
CREATE TABLE IF NOT EXISTS book_references (
    document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    reference_document_id TEXT REFERENCES documents(id) ON DELETE CASCADE,
    language TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',    -- waiting|running|ready|failed
    error TEXT,
    chapters_json TEXT NOT NULL DEFAULT '{}',
    fixes_json TEXT NOT NULL DEFAULT '[]',
    covered REAL,                              -- 0..1: sentences that have a match
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Audiobooks read by a person: one more voice of a book (ADR 63,
-- app/services/recordings). The audio files are in `docs/<id>/recording/`.
-- SCHEMA_VERSION 59.
CREATE TABLE IF NOT EXISTS recordings (
    document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    voice_id TEXT NOT NULL UNIQUE,             -- the book's voice, of engine "recording"
    title TEXT NOT NULL DEFAULT '',            -- what the audio files say
    author TEXT NOT NULL DEFAULT '',
    narrator TEXT NOT NULL DEFAULT '',
    language TEXT,                             -- as heard; NULL = not yet
    duration_s REAL NOT NULL DEFAULT 0,
    files_json TEXT NOT NULL,                  -- [{stored, name, duration_s, chapters}], in order
    own_text INTEGER NOT NULL DEFAULT 0,       -- 1: the book's text was made from this recording
    text_s REAL NOT NULL DEFAULT 0,            -- ... from its first so many seconds
    heard INTEGER NOT NULL DEFAULT 0,          -- 1: listened to the end
    fitted INTEGER NOT NULL DEFAULT 0,         -- 1: cut into the parts the book has now
    used INTEGER NOT NULL DEFAULT 0,           -- 1: became the book's voice by itself (only once)
    error TEXT,
    match_json TEXT,                           -- how well it fits the book
    created_at TEXT NOT NULL
);

-- Words of the languages being learned, by base form ("hablar", not
-- "hablaba"). A word without a row is new. `saved` ones are in the word list,
-- with the sentence they were found in; its audio is a file in the book's
-- folder. Synced to the phone like bookmarks: soft deletes, last write wins on
-- `updated_at`, `synced_at` is the server's clock.
CREATE TABLE IF NOT EXISTS words (
    language TEXT NOT NULL,
    lemma TEXT NOT NULL,
    status TEXT NOT NULL,                      -- learning|known
    saved INTEGER NOT NULL DEFAULT 0,
    surface TEXT,                              -- as it stood in the sentence
    reading TEXT,
    definition TEXT,
    note TEXT,
    document_id TEXT REFERENCES documents(id) ON DELETE SET NULL,
    document_title TEXT,
    sentence_id TEXT,
    sentence TEXT,
    reference TEXT,                            -- the sentence in the reference edition
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    synced_at TEXT NOT NULL,
    PRIMARY KEY (language, lemma)
);
CREATE INDEX IF NOT EXISTS idx_words_synced ON words (synced_at);

-- Corrections to where words begin and end, for languages written without
-- spaces: `text` is always read as `parts_json` (one part = one word).
CREATE TABLE IF NOT EXISTS word_splits (
    language TEXT NOT NULL,
    text TEXT NOT NULL,
    parts_json TEXT NOT NULL,
    PRIMARY KEY (language, text)
);
