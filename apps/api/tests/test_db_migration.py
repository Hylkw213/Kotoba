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
