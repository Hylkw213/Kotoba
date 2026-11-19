"""Schema 17: the redundant `idx_chunk_audio_doc_id` is replaced by
`idx_chunk_audio_doc_engine_voice_speed`; a migrated DB ends with the same
index set as a fresh one."""

from __future__ import annotations

from app.db import open_db


async def _indexes(conn) -> set[str]:
    cur = await conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
    )
    return {r[0] for r in await cur.fetchall()}


async def test_v16_chunk_audio_index_migrates_to_fresh_shape(tmp_path):
    fresh = await open_db(tmp_path / "fresh.sqlite")
    try:
        fresh_indexes = await _indexes(fresh)
        # Rewind to the v16 shape.
        await fresh.execute("DROP INDEX idx_chunk_audio_doc_engine_voice_speed")
        await fresh.execute("CREATE INDEX idx_chunk_audio_doc_id ON chunk_audio (doc_id)")
        await fresh.execute("PRAGMA user_version = 16")
        await fresh.commit()
    finally:
        await fresh.close()
    assert "idx_chunk_audio_doc_engine_voice_speed" in fresh_indexes
    assert "idx_chunk_audio_doc_id" not in fresh_indexes

    migrated = await open_db(tmp_path / "fresh.sqlite")
    try:
        assert await _indexes(migrated) == fresh_indexes
    finally:
        await migrated.close()


async def test_v17_gets_global_skip_credits_default_on(tmp_path):
    """Schema 18: `settings.skip_credits` (global, default on) is added to an
    existing DB; no per-document column."""
    path = tmp_path / "v17.sqlite"
    conn = await open_db(path)
    try:
        await conn.execute("ALTER TABLE settings DROP COLUMN skip_credits")
        await conn.execute("PRAGMA user_version = 17")
        await conn.commit()
    finally:
        await conn.close()

    migrated = await open_db(path)
    try:
        cur = await migrated.execute("SELECT skip_credits FROM settings WHERE id = 1")
        assert (await cur.fetchone())["skip_credits"] == 1
        cur = await migrated.execute("PRAGMA table_info(documents)")
        assert "skip_credits" not in {r[1] for r in await cur.fetchall()}
    finally:
        await migrated.close()


async def test_v18_gets_audio_retention_columns(tmp_path):
    """Schema 19: retention settings, documents.audio_last_used_at and
    jobs.delivered_at are added to an existing DB with the right defaults."""
    path = tmp_path / "v18.sqlite"
    conn = await open_db(path)
    try:
        await conn.execute("ALTER TABLE settings DROP COLUMN keep_synthesized_audio")
        await conn.execute("ALTER TABLE settings DROP COLUMN audio_retention_days")
        await conn.execute("ALTER TABLE documents DROP COLUMN audio_last_used_at")
        await conn.execute("ALTER TABLE jobs DROP COLUMN delivered_at")
        await conn.execute("PRAGMA user_version = 18")
        await conn.commit()
    finally:
        await conn.close()

    migrated = await open_db(path)
    try:
        cur = await migrated.execute(
            "SELECT keep_synthesized_audio, audio_retention_days FROM settings WHERE id = 1"
        )
        row = await cur.fetchone()
        assert (row["keep_synthesized_audio"], row["audio_retention_days"]) == (0, 7)
        cur = await migrated.execute("PRAGMA table_info(documents)")
        assert "audio_last_used_at" in {r[1] for r in await cur.fetchall()}
        cur = await migrated.execute("PRAGMA table_info(jobs)")
        assert "delivered_at" in {r[1] for r in await cur.fetchall()}
    finally:
        await migrated.close()
