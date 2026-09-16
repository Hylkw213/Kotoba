-- Local Speechify — SQLite schema.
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
    total_words INTEGER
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
    timing_source TEXT,                        -- native|aligned|none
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
    progress_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_doc_id ON jobs (doc_id);
CREATE INDEX IF NOT EXISTS idx_chunk_audio_doc_id ON chunk_audio (doc_id);

-- App-level defaults applied to NEWLY uploaded documents (see
-- `routers/documents.py::upload_document`) -- a single row (id=1),
-- never a per-user table (single-user app per the plan). Changing these
-- via `PUT /api/settings` never touches existing documents' own
-- engine_id/voice_id/speed/skip_* -- those are copied onto each document
-- at upload time and from then on are that document's own settings.
-- `gpu_mode` ("full"|"shared"|"paused") is the "free the GPU" control (see
-- app/services/engines.py::EngineManager.set_gpu_mode and app/services/
-- scheduler.py's gpu_mode branches in `_next_job`) -- unlike every other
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
    gpu_mode TEXT NOT NULL DEFAULT 'full',
    -- VRAM (MB) the governor keeps free for the desktop/games (see
    -- app/services/vram.py) -- a live switch like gpu_mode, not a
    -- per-document default; default mirrors GPU_VRAM_RESERVE_MB's own
    -- default (config.py), see db.py's SCHEMA_VERSION 6 migration.
    vram_reserve_mb INTEGER NOT NULL DEFAULT 4096
);

INSERT OR IGNORE INTO settings (id) VALUES (1);
