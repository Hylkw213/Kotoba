"""Schema 17: the redundant `idx_chunk_audio_doc_id` is replaced by
`idx_chunk_audio_doc_engine_voice_speed`; a migrated DB ends with the same
index set as a fresh one."""

from __future__ import annotations

import json

import pytest

from app.db import SCHEMA_VERSION, open_db
from tests.dbwrite import write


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
        await write(fresh, "DROP INDEX idx_chunk_audio_doc_engine_voice_speed")
        await write(fresh, "CREATE INDEX idx_chunk_audio_doc_id ON chunk_audio (doc_id)")
        await write(fresh, "PRAGMA user_version = 16")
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
        await write(conn, "ALTER TABLE settings DROP COLUMN skip_credits")
        await write(conn, "PRAGMA user_version = 17")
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


async def test_v42_drops_the_audio_retention_columns(tmp_path):
    """Schema 43: audio is kept until deleted; the books and the other
    settings are untouched."""
    path = tmp_path / "v42.sqlite"
    conn = await open_db(path)
    try:
        await write(conn, "ALTER TABLE settings ADD COLUMN keep_synthesized_audio INTEGER NOT NULL DEFAULT 0")
        await write(conn, "ALTER TABLE settings ADD COLUMN audio_retention_days INTEGER NOT NULL DEFAULT 7")
        await write(conn, "ALTER TABLE documents ADD COLUMN audio_last_used_at TEXT")
        await write(conn, "UPDATE settings SET default_speed = 1.5")
        await write(
            conn,
            "INSERT INTO documents (id, title, filename, status, created_at, audio_last_used_at) "
            "VALUES ('a', 't', 'f.pdf', 'ready', '2026-01-01', '2026-02-02')"
        )
        await write(conn, "PRAGMA user_version = 42")
    finally:
        await conn.close()

    migrated = await open_db(path)
    try:
        for table in ("settings", "documents"):
            cur = await migrated.execute(f"PRAGMA table_info({table})")
            assert not {"keep_synthesized_audio", "audio_retention_days", "audio_last_used_at"} & {
                r[1] for r in await cur.fetchall()
            }
        cur = await migrated.execute("SELECT default_speed FROM settings")
        assert (await cur.fetchone())["default_speed"] == 1.5
        cur = await migrated.execute("SELECT id FROM documents")
        assert [r["id"] for r in await cur.fetchall()] == ["a"]
    finally:
        await migrated.close()


async def test_v26_gets_listening_stats(tmp_path):
    """Schema 27: sessions table + documents.finished_at, with already
    finished books dated from their last activity."""
    path = tmp_path / "v26.sqlite"
    conn = await open_db(path)
    try:
        await write(
            conn,
            "INSERT INTO documents (id, title, filename, status, created_at, finished, last_active_at) "
            "VALUES ('d', 'T', 'f.pdf', 'ready', '2026-01-01T00:00:00+00:00', 1, '2026-02-02T00:00:00+00:00')"
        )
        await write(conn, "DROP TABLE listening_sessions")
        await write(conn, "ALTER TABLE documents DROP COLUMN finished_at")
        await write(conn, "PRAGMA user_version = 26")
    finally:
        await conn.close()

    migrated = await open_db(path)
    try:
        cur = await migrated.execute("SELECT finished_at FROM documents WHERE id = 'd'")
        assert (await cur.fetchone())["finished_at"] == "2026-02-02T00:00:00+00:00"
        cur = await migrated.execute("SELECT COUNT(*) FROM listening_sessions")
        assert (await cur.fetchone())[0] == 0
    finally:
        await migrated.close()


async def test_v27_gets_bookmark_synced_at(tmp_path):
    """Schema 28: bookmarks.synced_at (server-clock sync cursor), backfilled
    from updated_at."""
    path = tmp_path / "v27.sqlite"
    conn = await open_db(path)
    try:
        await write(
            conn,
            "INSERT INTO documents (id, title, filename, status, created_at) "
            "VALUES ('d', 'T', 'f.pdf', 'ready', '2026-01-01T00:00:00+00:00')"
        )
        await write(conn, "DROP INDEX idx_bookmarks_synced")
        await write(conn, "ALTER TABLE bookmarks DROP COLUMN synced_at")
        await write(
            conn,
            "INSERT INTO bookmarks (id, document_id, sentence_id, quote, context_hash, created_at, updated_at) "
            "VALUES ('b1', 'd', 's', 'q', 'h', '2026-01-01T00:00:00+00:00', '2026-03-03T00:00:00+00:00')"
        )
        await write(conn, "PRAGMA user_version = 27")
    finally:
        await conn.close()

    migrated = await open_db(path)
    try:
        cur = await migrated.execute("SELECT synced_at FROM bookmarks WHERE id = 'b1'")
        assert (await cur.fetchone())["synced_at"] == "2026-03-03T00:00:00+00:00"
    finally:
        await migrated.close()


async def test_v28_gets_downloads_paused_default_off(tmp_path):
    """Schema 29: settings.downloads_paused ("Pause all downloads"), off."""
    path = tmp_path / "v28.sqlite"
    conn = await open_db(path)
    try:
        await write(conn, "ALTER TABLE settings DROP COLUMN downloads_paused")
        await write(conn, "PRAGMA user_version = 28")
    finally:
        await conn.close()

    migrated = await open_db(path)
    try:
        cur = await migrated.execute("SELECT downloads_paused FROM settings WHERE id = 1")
        assert (await cur.fetchone())["downloads_paused"] == 0
        cur = await migrated.execute("PRAGMA user_version")
        assert (await cur.fetchone())[0] == SCHEMA_VERSION
    finally:
        await migrated.close()


async def test_v29_gets_prepared_at_backfilled_for_prepared_books(tmp_path):
    """Schema 30: documents.prepared_at; prepared ('full', unqueued) books are
    backfilled, everything else stays NULL."""
    path = tmp_path / "v29.sqlite"
    conn = await open_db(path)
    try:
        await write(conn, "ALTER TABLE documents ADD COLUMN audio_last_used_at TEXT")
        for doc_id, mode, qpos in (("a", "full", None), ("b", "full", 0), ("c", "save", None)):
            await write(
                conn,
                "INSERT INTO documents (id, title, filename, status, created_at, audio_mode, queue_position, "
                "audio_last_used_at) VALUES (?, 't', 'f.pdf', 'ready', '2026-01-01T00:00:00+00:00', ?, ?, "
                "'2026-02-02T00:00:00+00:00')",
                (doc_id, mode, qpos),
            )
        await write(conn, "ALTER TABLE documents DROP COLUMN prepared_at")
        await write(conn, "PRAGMA user_version = 29")
    finally:
        await conn.close()

    migrated = await open_db(path)
    try:
        cur = await migrated.execute("SELECT id, prepared_at FROM documents ORDER BY id")
        got = {r["id"]: r["prepared_at"] for r in await cur.fetchall()}
        assert got == {"a": "2026-02-02T00:00:00+00:00", "b": None, "c": None}
        cur = await migrated.execute("PRAGMA user_version")
        assert (await cur.fetchone())[0] == SCHEMA_VERSION
    finally:
        await migrated.close()


async def test_v31_parallel_prepare_resets_to_null_limit(tmp_path):
    """Schema 32: parallel_prepare (NOT NULL DEFAULT 1 in v31) becomes a
    nullable limit; the old default 1 was never a user's choice -> NULL."""
    path = tmp_path / "v31.sqlite"
    conn = await open_db(path)
    try:
        await write(conn, "ALTER TABLE settings DROP COLUMN parallel_prepare")
        await write(conn, "ALTER TABLE settings ADD COLUMN parallel_prepare INTEGER NOT NULL DEFAULT 1")
        await write(conn, "UPDATE settings SET parallel_prepare = 3")
        await write(conn, "PRAGMA user_version = 31")
    finally:
        await conn.close()

    migrated = await open_db(path)
    try:
        cur = await migrated.execute("SELECT parallel_prepare FROM settings WHERE id = 1")
        assert (await cur.fetchone())["parallel_prepare"] is None
        await write(migrated, "UPDATE settings SET parallel_prepare = NULL")  # nullable now
        cur = await migrated.execute("PRAGMA user_version")
        assert (await cur.fetchone())[0] == SCHEMA_VERSION
    finally:
        await migrated.close()


async def test_v32_gets_chunk_audio_updated_at(tmp_path):
    """Schema 33: chunk_audio.updated_at (nullable); existing rows keep NULL."""
    path = tmp_path / "v32.sqlite"
    conn = await open_db(path)
    try:
        await write(conn, "ALTER TABLE chunk_audio DROP COLUMN updated_at")
        await write(
            conn,
            "INSERT INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status, error) "
            "VALUES ('d','c','e','v',1.0,'failed','boom')"
        )
        await write(conn, "PRAGMA user_version = 32")
    finally:
        await conn.close()

    migrated = await open_db(path)
    try:
        cur = await migrated.execute("SELECT error, updated_at FROM chunk_audio")
        row = await cur.fetchone()
        assert (row["error"], row["updated_at"]) == ("boom", None)
        cur = await migrated.execute("PRAGMA user_version")
        assert (await cur.fetchone())[0] == SCHEMA_VERSION
    finally:
        await migrated.close()


async def test_v35_gets_opus_bitrate_24(tmp_path):
    db_path = tmp_path / "v35.db"
    migrated = await open_db(db_path)
    await write(migrated, "ALTER TABLE settings DROP COLUMN opus_bitrate_kbps")
    await write(migrated, "PRAGMA user_version = 35")
    await migrated.close()
    migrated = await open_db(db_path)
    try:
        cur = await migrated.execute("SELECT opus_bitrate_kbps FROM settings WHERE id = 1")
        assert (await cur.fetchone())[0] == 24
        cur = await migrated.execute("PRAGMA user_version")
        assert (await cur.fetchone())[0] == SCHEMA_VERSION
    finally:
        await migrated.close()


async def test_v36_gets_document_language_columns(tmp_path):
    db_path = tmp_path / "v36.db"
    migrated = await open_db(db_path)
    await write(migrated, "ALTER TABLE documents DROP COLUMN language")
    await write(migrated, "ALTER TABLE documents DROP COLUMN language_version")
    await write(migrated, "PRAGMA user_version = 36")
    await migrated.close()
    migrated = await open_db(db_path)
    try:
        cur = await migrated.execute("PRAGMA table_info(documents)")
        cols = {r[1] for r in await cur.fetchall()}
        assert {"language", "language_version"} <= cols
        cur = await migrated.execute("PRAGMA user_version")
        assert (await cur.fetchone())[0] == SCHEMA_VERSION
    finally:
        await migrated.close()


async def test_v37_gets_empty_preferred_voices(tmp_path):
    db_path = tmp_path / "v37.db"
    migrated = await open_db(db_path)
    await write(migrated, "ALTER TABLE settings DROP COLUMN preferred_voices_json")
    await write(migrated, "PRAGMA user_version = 37")
    await migrated.close()
    migrated = await open_db(db_path)
    try:
        cur = await migrated.execute("SELECT preferred_voices_json FROM settings WHERE id = 1")
        assert (await cur.fetchone())[0] == "{}"
        cur = await migrated.execute("PRAGMA user_version")
        assert (await cur.fetchone())[0] == SCHEMA_VERSION
    finally:
        await migrated.close()


async def test_v47_drops_the_voice_models_turned_on(tmp_path):
    """Schema 48 (#340): no on/off for voice models any more."""
    db_path = tmp_path / "v47.db"
    migrated = await open_db(db_path)
    await write(migrated, "ALTER TABLE settings ADD COLUMN enabled_engines_json TEXT NOT NULL DEFAULT '[]'")
    await write(migrated, "PRAGMA user_version = 47")
    await migrated.close()
    migrated = await open_db(db_path)
    try:
        cur = await migrated.execute("PRAGMA table_info(settings)")
        assert "enabled_engines_json" not in {r[1] for r in await cur.fetchall()}
        cur = await migrated.execute("PRAGMA user_version")
        assert (await cur.fetchone())[0] == SCHEMA_VERSION
    finally:
        await migrated.close()


async def test_v39_gets_skip_references_default_on(tmp_path):
    """Schema 40: books added before it skip reference lists too."""
    path = tmp_path / "v39.sqlite"
    conn = await open_db(path)
    try:
        await write(conn, "ALTER TABLE settings DROP COLUMN default_skip_references")
        await write(conn, "ALTER TABLE documents DROP COLUMN skip_references")
        await write(
            conn,
            "INSERT INTO documents (id, title, filename, status, created_at) VALUES ('d', 't', 't.pdf', 'ready', '2026-01-01')"
        )
        await write(conn, "PRAGMA user_version = 39")
    finally:
        await conn.close()

    migrated = await open_db(path)
    try:
        cur = await migrated.execute("SELECT default_skip_references FROM settings WHERE id = 1")
        assert (await cur.fetchone())[0] == 1
        cur = await migrated.execute("SELECT skip_references FROM documents WHERE id = 'd'")
        assert (await cur.fetchone())[0] == 1
    finally:
        await migrated.close()


async def test_v41_gets_no_favourite_voices(tmp_path):
    path = tmp_path / "v41.sqlite"
    conn = await open_db(path)
    try:
        await write(conn, "ALTER TABLE settings DROP COLUMN favourite_voices_json")
        await write(conn, "PRAGMA user_version = 41")
    finally:
        await conn.close()

    migrated = await open_db(path)
    try:
        cur = await migrated.execute("SELECT favourite_voices_json FROM settings WHERE id = 1")
        assert (await cur.fetchone())[0] == "[]"
    finally:
        await migrated.close()


async def test_v45_zonos_english_voices_become_native(tmp_path):
    """Schema 46: in the settings, Zonos voices that read a language with an
    English preset (`uk_Savannah`) become that language's native voice of the
    same gender. Books keep their voice id (their audio is filed under it)."""
    db_path = tmp_path / "v45.db"
    migrated = await open_db(db_path)
    await write(
        migrated,
        "INSERT INTO documents (id, title, filename, created_at, engine_id, voice_id)"
        " VALUES ('a', 'A', 'a', 'now', 'zonos', 'uk_Savannah'), ('b', 'B', 'b', 'now', 'zonos', 'tr_Wyatt'),"
        " ('c', 'C', 'c', 'now', 'zonos', 'de_Liesel'), ('d', 'D', 'd', 'now', 'kokoro', 'uk_Savannah')",
    )
    await write(
        migrated,
        "UPDATE settings SET default_engine_id = 'zonos', default_voice_id = 'nl_Rupert',"
        """ preferred_voices_json = '{"zonos": {"uk": "uk_Imogen", "de": "de_Wolfgang"}, "kokoro": {"en": "af_heart"}}',"""
        """ favourite_voices_json = '[{"engine_id": "zonos", "voice_id": "sv_Savannah"},"""
        """ {"engine_id": "zonos", "voice_id": "sv_Imogen"}, {"engine_id": "kokoro", "voice_id": "af_heart"}]'"""
        " WHERE id = 1",
    )
    await write(migrated, "PRAGMA user_version = 45")
    await migrated.close()
    migrated = await open_db(db_path)
    try:
        cur = await migrated.execute("SELECT id, voice_id FROM documents ORDER BY id")
        assert [tuple(r) for r in await cur.fetchall()] == [
            ("a", "uk_Savannah"),
            ("b", "tr_Wyatt"),
            ("c", "de_Liesel"),
            ("d", "uk_Savannah"),
        ]
        cur = await migrated.execute(
            "SELECT default_voice_id, preferred_voices_json, favourite_voices_json FROM settings WHERE id = 1"
        )
        default, preferred, favourites = await cur.fetchone()
        assert default == "nl_Joris"
        assert json.loads(preferred) == {"zonos": {"uk": "uk_Oksana", "de": "de_Wolfgang"}, "kokoro": {"en": "af_heart"}}
        assert json.loads(favourites) == [
            {"engine_id": "zonos", "voice_id": "sv_Astrid"},
            {"engine_id": "kokoro", "voice_id": "af_heart"},
        ]
    finally:
        await migrated.close()


@pytest.mark.parametrize("version", [48, 49, 50])
async def test_a_database_without_the_tidying_gets_it(tmp_path, version):
    """Schemas 49-51: an older database, and those of test builds of #325, where
    version 49 (50) was the learning and not the tidying of the library folder."""
    path = tmp_path / "db.sqlite"
    conn = await open_db(path)
    try:
        for table, column in (
            ("settings", "organize_library"), ("settings", "tidied_folder"), ("documents", "placed_path"), ("documents", "to_library"),
            ("settings", "collection_folders"), ("settings", "collection_folders_in"), ("documents", "placed_folder"), ("documents", "home_path"),
        ):
            await write(conn, f"ALTER TABLE {table} DROP COLUMN {column}")
        await write(conn, "DROP TABLE library_moves")
        if version == 48:
            await write(conn, "ALTER TABLE settings DROP COLUMN languages_read_json")
            await write(conn, "ALTER TABLE documents DROP COLUMN learning")
        await write(conn, "INSERT INTO documents (id, title, filename, created_at) VALUES ('d', 't', 't.pdf', '2026-01-01')")
        await write(conn, f"PRAGMA user_version = {version}")
    finally:
        await conn.close()

    migrated = await open_db(path)
    try:
        cur = await migrated.execute("SELECT learning, placed_path, to_library FROM documents")
        assert tuple(await cur.fetchone()) == (0, None, 0)
        cur = await migrated.execute("SELECT languages_read_json, organize_library, tidied_folder FROM settings")
        assert tuple(await cur.fetchone()) == ("[]", 0, None)
        cur = await migrated.execute("SELECT collection_folders, collection_folders_in FROM settings")
        assert tuple(await cur.fetchone()) == (0, None)
        cur = await migrated.execute("SELECT placed_folder, home_path FROM documents")
        assert tuple(await cur.fetchone()) == (None, None)
        cur = await migrated.execute("SELECT count(*) FROM library_moves")
        assert (await cur.fetchone())[0] == 0
    finally:
        await migrated.close()


async def test_v57_gets_library_files_on(tmp_path):
    path = tmp_path / "v57.sqlite"
    conn = await open_db(path)
    try:
        await write(conn, "ALTER TABLE settings DROP COLUMN library_files")
        await write(conn, "DROP TABLE library_files")
        await write(conn, "PRAGMA user_version = 57")
    finally:
        await conn.close()
    migrated = await open_db(path)
    try:
        assert (await (await migrated.execute("SELECT library_files FROM settings")).one())[0] == 1
        assert await migrated.execute_fetchall("SELECT * FROM library_files") == []
    finally:
        await migrated.close()
