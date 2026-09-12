-- Local Speechify — SQLite schema.
--
-- Migrations are applied by app/db.py based on PRAGMA user_version. This
-- file holds the schema for user_version=1 (the current version); when the
-- schema changes, bump SCHEMA_VERSION in db.py and add an `if version < N`
-- branch there rather than editing history here.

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
    status TEXT NOT NULL DEFAULT 'pending',    -- pending|running|done|failed
    progress REAL NOT NULL DEFAULT 0,
    message TEXT,
    params_json TEXT,
    result_path TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_doc_id ON jobs (doc_id);
CREATE INDEX IF NOT EXISTS idx_chunk_audio_doc_id ON chunk_audio (doc_id);
