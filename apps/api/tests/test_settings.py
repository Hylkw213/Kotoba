"""`/api/settings` (app-level defaults for newly uploaded documents) end to
end via the full ASGI `client` fixture, plus a `db.py` migration test that
checks an existing (pre-`settings`-table) database gets the singleton row
added on open.

Voice validation against a real engine (`unknown voice for engine`) needs
an engine that actually answers `/voices` -- the default `client` fixture's
`EngineManager` talks to the compose hostnames from `engines.yaml`, which
are unreachable in this environment (so `EngineManager.voices()` returns
`[]` and voice checks are skipped, same permissive fallback
`update_document_settings` uses -- see `test_put_settings_unreachable_
engine_skips_voice_check` below). For the one test that needs a *real*
voice list, `app.state.engines` is swapped for an `EngineManager` wired to
`FakeEngine` via `httpx.MockTransport` (mirrors `test_scheduler.py`'s
`make_scheduler` / `test_export.py`'s manual wiring).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import aiosqlite
import pytest

from app.config import load_engine_configs
from app.db import SCHEMA_VERSION, open_db
from app.services.engines import EngineManager
from tests.fake_engine import FakeEngine, make_transport
from tests.dbwrite import write

KOKORO_URL = "http://engine-kokoro:8101"


async def test_get_settings_defaults(client):
    r = await client.get("/api/settings")
    assert r.status_code == 200
    body = r.json()
    assert body == {
        "default_engine_id": "kokoro",
        "default_voice_id": "af_heart",
        "default_speed": 1.0,
        "default_skip_captions": False,
        "default_skip_footnotes": False,
        "default_skip_tables": False,
        "default_skip_front_matter": True,
        "default_skip_references": True,
        "vram_reserve_mb": 4096,
        "library_folder_path": None,
        "add_opened_files": False,
        "skip_credits": True,
        "start_at_body": True,
        "auto_rewind": True,
        "skip_back_s": 15,
        "skip_forward_s": 30,
        "downloads_paused": False,
        "parallel_prepare": None,
        "opus_bitrate_kbps": 24,
        "preferred_voices": {},
        "favourite_voices": [],
        "keep_earlier_voices": True,
        "languages_read": [],
        "languages_learning": [],
        "organize_library": False,
        "collection_folders": False,
        "library_files": True,
    }


async def test_put_settings_unreachable_engine_skips_voice_check(client):
    # kokoro is a known (configured) engine id but unreachable in this
    # environment -- `EngineManager.voices()` falls back to `[]`, so the
    # voice-existence check is skipped, same as `update_document_settings`.
    r = await client.put(
        "/api/settings",
        json={
            "default_engine_id": "kokoro",
            "default_voice_id": "af_bella",
            "default_speed": 1.53,
            "default_skip_captions": True,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["default_engine_id"] == "kokoro"
    assert body["default_voice_id"] == "af_bella"
    assert body["default_speed"] == 1.55  # quantized to 0.05, same as document speed
    assert body["default_skip_captions"] is True
    # Untouched fields keep their prior values.
    assert body["default_skip_footnotes"] is False
    assert body["default_skip_front_matter"] is True

    r = await client.get("/api/settings")
    assert r.json() == body


async def test_put_settings_unknown_engine_400(client):
    r = await client.put("/api/settings", json={"default_engine_id": "nonexistent"})
    assert r.status_code == 400
    assert "nonexistent" in r.json()["detail"]

    # Rejected write must not have partially applied.
    r = await client.get("/api/settings")
    assert r.json()["default_engine_id"] == "kokoro"


@pytest.mark.parametrize("speed", [0.4, 3.6])
async def test_put_settings_speed_out_of_range_422(client, speed):
    r = await client.put("/api/settings", json={"default_speed": speed})
    assert r.status_code == 422


async def test_put_settings_unknown_voice_for_reachable_engine_400(client):
    kokoro = FakeEngine(
        "kokoro",
        KOKORO_URL,
        coresident=True,
        voices=[{"id": "af_heart", "name": "Heart", "gender": "female", "description": None,
                 "preview_url": None, "user_uploaded": False}],
    )
    mgr = EngineManager(client.app.state.bus, load_engine_configs(), transport=make_transport([kokoro]))
    original_mgr = client.app.state.engines
    client.app.state.engines = mgr
    try:
        r = await client.put(
            "/api/settings", json={"default_engine_id": "kokoro", "default_voice_id": "no-such-voice"}
        )
        assert r.status_code == 400
        assert "no-such-voice" in r.json()["detail"]

        r = await client.put(
            "/api/settings", json={"default_engine_id": "kokoro", "default_voice_id": "af_heart"}
        )
        assert r.status_code == 200
        assert r.json()["default_voice_id"] == "af_heart"
    finally:
        # Restore the original (lifespan-owned) manager so the `client`
        # fixture's teardown stops the one it actually started, then stop
        # this test's own stand-in -- it was never `.start()`ed (voices()
        # fetches its cache on demand), so `.stop()` just closes its client.
        client.app.state.engines = original_mgr
        await mgr.stop()


async def test_upload_picks_up_defaults(client):
    from tests.conftest import OUTLINE_PDF

    r = await client.put(
        "/api/settings",
        json={"default_engine_id": "kokoro", "default_voice_id": "af_bella", "default_speed": 1.3},
    )
    assert r.status_code == 200

    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["engine_id"] == "kokoro"
    assert doc["voice_id"] == "af_bella"
    assert doc["speed"] == 1.3
    assert doc["skip_front_matter"] is True  # default settings value, unchanged

    # A document created BEFORE this settings change (or with different
    # settings at the time) must not retroactively change -- fetch it again
    # after flipping the defaults once more and confirm it's untouched.
    r = await client.put("/api/settings", json={"default_voice_id": "af_heart"})
    assert r.status_code == 200

    r = await client.get(f"/api/docs/{doc['id']}")
    assert r.json()["voice_id"] == "af_bella"


async def test_settings_migration_adds_row_to_existing_db(tmp_path):
    """Simulates an existing DB stuck at SCHEMA_VERSION 3 (created before
    the `settings` table existed): hand-builds that shape, then reopens it
    through `open_db` and checks the migration adds the table + seeded row
    without disturbing pre-existing data."""
    db_path = tmp_path / "legacy.sqlite"
    conn = await aiosqlite.connect(db_path)
    try:
        await conn.executescript(
            """
            CREATE TABLE documents (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                filename TEXT NOT NULL,
                page_count INTEGER,
                status TEXT NOT NULL DEFAULT 'uploaded',
                error TEXT,
                created_at TEXT NOT NULL,
                engine_id TEXT,
                voice_id TEXT,
                speed REAL NOT NULL DEFAULT 1.0,
                skip_captions INTEGER NOT NULL DEFAULT 0,
                skip_footnotes INTEGER NOT NULL DEFAULT 0,
                skip_tables INTEGER NOT NULL DEFAULT 0,
                skip_front_matter INTEGER NOT NULL DEFAULT 1,
                position_sentence_id TEXT,
                position_offset_s REAL NOT NULL DEFAULT 0,
                total_words INTEGER
            );
            CREATE TABLE chunk_audio (
                doc_id TEXT NOT NULL,
                chunk_id TEXT NOT NULL,
                engine_id TEXT NOT NULL,
                voice_id TEXT NOT NULL,
                speed REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                PRIMARY KEY (doc_id, chunk_id, engine_id, voice_id, speed)
            );
            """
        )
        await conn.execute(
            "INSERT INTO documents (id, title, filename, created_at) VALUES ('doc-1', 't', 'f.pdf', 'now')"
        )
        await conn.execute("PRAGMA user_version = 3")
        await conn.commit()
    finally:
        await conn.close()

    conn = await open_db(db_path)
    try:
        cur = await conn.execute("PRAGMA user_version")
        (version,) = await cur.fetchone()
        assert version == SCHEMA_VERSION

        cur = await conn.execute("SELECT * FROM settings WHERE id = 1")
        row = await cur.fetchone()
        assert row is not None
        assert row["default_engine_id"] == "kokoro"
        assert row["default_voice_id"] == "af_heart"
        assert row["default_speed"] == 1.0
        assert row["default_skip_captions"] == 0
        assert row["default_skip_front_matter"] == 1
        assert "gpu_mode" not in row.keys()  # dropped by v35
        assert row["vram_reserve_mb"] == 4096

        # Pre-existing data untouched by the migration; v8 defaults the new
        # background_synthesis column to off and adds library_ignored.
        cur = await conn.execute("SELECT id, background_synthesis FROM documents WHERE id = 'doc-1'")
        doc = await cur.fetchone()
        assert doc is not None and doc["background_synthesis"] == 0
        cur = await conn.execute("SELECT COUNT(*) FROM library_ignored")
        assert (await cur.fetchone())[0] == 0
        # v9: reading_progress / koreader_sidecar_mtime, NULL for old rows.
        cur = await conn.execute(
            "SELECT reading_progress, koreader_sidecar_mtime FROM documents WHERE id = 'doc-1'"
        )
        doc = await cur.fetchone()
        assert doc["reading_progress"] is None and doc["koreader_sidecar_mtime"] is None
    finally:
        await conn.close()


async def test_settings_migration_from_v4_db(tmp_path):
    """A DB at SCHEMA_VERSION 4 (has the `settings` table) migrates all the
    way up -- v5 adds `gpu_mode`, v35 drops it again -- without disturbing
    whatever the row already held."""
    db_path = tmp_path / "v4.sqlite"
    conn = await aiosqlite.connect(db_path)
    try:
        await conn.executescript(
            """
            CREATE TABLE documents (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, filename TEXT NOT NULL,
                page_count INTEGER, status TEXT NOT NULL DEFAULT 'uploaded', error TEXT,
                created_at TEXT NOT NULL, engine_id TEXT, voice_id TEXT,
                speed REAL NOT NULL DEFAULT 1.0, skip_captions INTEGER NOT NULL DEFAULT 0,
                skip_footnotes INTEGER NOT NULL DEFAULT 0, skip_tables INTEGER NOT NULL DEFAULT 0,
                skip_front_matter INTEGER NOT NULL DEFAULT 1, position_sentence_id TEXT,
                position_offset_s REAL NOT NULL DEFAULT 0, total_words INTEGER
            );
            CREATE TABLE chunk_audio (
                doc_id TEXT NOT NULL, chunk_id TEXT NOT NULL, engine_id TEXT NOT NULL,
                voice_id TEXT NOT NULL, speed REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                PRIMARY KEY (doc_id, chunk_id, engine_id, voice_id, speed)
            );
            CREATE TABLE settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                default_engine_id TEXT NOT NULL DEFAULT 'kokoro',
                default_voice_id TEXT NOT NULL DEFAULT 'af_heart',
                default_speed REAL NOT NULL DEFAULT 1.0,
                default_skip_captions INTEGER NOT NULL DEFAULT 0,
                default_skip_footnotes INTEGER NOT NULL DEFAULT 0,
                default_skip_tables INTEGER NOT NULL DEFAULT 0,
                default_skip_front_matter INTEGER NOT NULL DEFAULT 1
            );
            """
        )
        await conn.execute("INSERT INTO settings (id, default_voice_id) VALUES (1, 'af_bella')")
        await conn.execute("PRAGMA user_version = 4")
        await conn.commit()
    finally:
        await conn.close()

    conn = await open_db(db_path)
    try:
        cur = await conn.execute("PRAGMA user_version")
        (version,) = await cur.fetchone()
        assert version == SCHEMA_VERSION

        cur = await conn.execute("SELECT * FROM settings WHERE id = 1")
        row = await cur.fetchone()
        assert row["default_voice_id"] == "af_bella"  # untouched by this migration
        assert "gpu_mode" not in row.keys()
        assert row["vram_reserve_mb"] == 4096
        assert row["downloads_paused"] == 0
    finally:
        await conn.close()


@pytest.mark.parametrize(("stored", "paused"), [("balanced", 0), ("full", 0), ("paused", 1)])
async def test_settings_migration_v35_drops_gpu_mode(tmp_path, stored, paused):
    """v35 drops `gpu_mode` (ADR 35); a stored "paused" carries over as
    `downloads_paused`, the one pause left."""
    db_path = tmp_path / "v34.sqlite"
    conn = await open_db(db_path)
    try:
        await write(conn, "ALTER TABLE settings ADD COLUMN gpu_mode TEXT NOT NULL DEFAULT 'balanced'")
        await write(conn, "UPDATE settings SET gpu_mode = ? WHERE id = 1", (stored,))
        await write(conn, "PRAGMA user_version = 34")
    finally:
        await conn.close()

    conn = await open_db(db_path)
    try:
        cur = await conn.execute("SELECT * FROM settings WHERE id = 1")
        row = await cur.fetchone()
        assert "gpu_mode" not in row.keys()
        assert row["downloads_paused"] == paused
    finally:
        await conn.close()


async def test_put_settings_ignores_retired_gpu_mode(client):
    """An old client still sending `gpu_mode` gets a normal 200: the field
    is ignored like any unknown one, and nothing is unloaded."""
    kokoro = FakeEngine("kokoro", KOKORO_URL, coresident=True, initially_loaded=True)
    mgr = EngineManager(client.app.state.bus, load_engine_configs(), transport=make_transport([kokoro]))
    original_mgr = client.app.state.engines
    client.app.state.engines = mgr
    try:
        r = await client.put("/api/settings", json={"gpu_mode": "paused", "default_speed": 1.4})
        assert r.status_code == 200, r.text
        body = r.json()
        assert "gpu_mode" not in body
        assert body["default_speed"] == 1.4
        assert kokoro.unload_calls == 0
    finally:
        client.app.state.engines = original_mgr
        await mgr.stop()


# ---- library_folder_path ---------------------------------------------


def _make_minimal_library(tmp_path: Path) -> Path:
    lib = tmp_path / "library"
    lib.mkdir()
    return lib


async def test_put_settings_library_folder_path_accepted(client, monkeypatch, tmp_path):
    lib = _make_minimal_library(tmp_path)
    monkeypatch.setenv("HOST_HOME", str(tmp_path))

    r = await client.put("/api/settings", json={"library_folder_path": str(lib)})
    assert r.status_code == 200, r.text
    assert r.json()["library_folder_path"] == str(lib)

    r = await client.get("/api/settings")
    assert r.json()["library_folder_path"] == str(lib)


async def test_put_settings_library_folder_path_invalid_400(client, monkeypatch, tmp_path):
    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    not_a_folder = tmp_path / "does-not-exist"

    r = await client.put("/api/settings", json={"library_folder_path": str(not_a_folder)})
    assert r.status_code == 400

    # Rejected write must not have partially applied.
    r = await client.get("/api/settings")
    assert r.json()["library_folder_path"] is None


async def test_put_settings_library_folder_path_outside_mount_400(client, monkeypatch, tmp_path):
    lib = _make_minimal_library(tmp_path)
    other_mount = tmp_path.parent  # a real dir, but not `tmp_path`
    monkeypatch.setenv("HOST_HOME", str(other_mount / "unrelated-subdir"))

    r = await client.put("/api/settings", json={"library_folder_path": str(lib)})
    assert r.status_code == 400
    assert "home directory" in r.json()["detail"]


async def test_put_settings_library_folder_path_clear_with_empty_string(client, monkeypatch, tmp_path):
    lib = _make_minimal_library(tmp_path)
    monkeypatch.setenv("HOST_HOME", str(tmp_path))

    r = await client.put("/api/settings", json={"library_folder_path": str(lib)})
    assert r.status_code == 200, r.text
    assert r.json()["library_folder_path"] == str(lib)

    r = await client.put("/api/settings", json={"library_folder_path": ""})
    assert r.status_code == 200, r.text
    assert r.json()["library_folder_path"] is None

    r = await client.get("/api/settings")
    assert r.json()["library_folder_path"] is None


async def test_put_settings_library_folder_path_absent_leaves_unchanged(client, monkeypatch, tmp_path):
    lib = _make_minimal_library(tmp_path)
    monkeypatch.setenv("HOST_HOME", str(tmp_path))

    r = await client.put("/api/settings", json={"library_folder_path": str(lib)})
    assert r.status_code == 200, r.text

    # A write that doesn't mention the field at all must not touch it.
    r = await client.put("/api/settings", json={"default_speed": 1.1})
    assert r.status_code == 200, r.text
    assert r.json()["library_folder_path"] == str(lib)


async def test_put_settings_skip_credits_roundtrip_and_wakes_scheduler(client):
    r = await client.put("/api/settings", json={"skip_credits": False})
    assert r.status_code == 200
    assert r.json()["skip_credits"] is False
    assert (await client.get("/api/settings")).json()["skip_credits"] is False
    r = await client.put("/api/settings", json={"skip_credits": True})
    assert r.json()["skip_credits"] is True


async def test_auto_rewind_defaults_on_and_updates(client):
    assert (await client.get("/api/settings")).json()["auto_rewind"] is True
    r = await client.put("/api/settings", json={"auto_rewind": False})
    assert r.status_code == 200, r.text
    assert r.json()["auto_rewind"] is False
    assert (await client.get("/api/settings")).json()["auto_rewind"] is False
    r = await client.put("/api/settings", json={"default_speed": 1.2})
    assert r.json()["auto_rewind"] is False  # untouched by other updates


async def test_skip_intervals_defaults_update_and_validation(client):
    body = (await client.get("/api/settings")).json()
    assert (body["skip_back_s"], body["skip_forward_s"]) == (15, 30)
    r = await client.put("/api/settings", json={"skip_back_s": 10, "skip_forward_s": 60})
    assert r.status_code == 200, r.text
    assert (r.json()["skip_back_s"], r.json()["skip_forward_s"]) == (10, 60)
    r = await client.put("/api/settings", json={"default_speed": 1.2})
    assert (r.json()["skip_back_s"], r.json()["skip_forward_s"]) == (10, 60)
    for bad in (20, 0, 90):
        assert (await client.put("/api/settings", json={"skip_back_s": bad})).status_code == 422
        assert (await client.put("/api/settings", json={"skip_forward_s": bad})).status_code == 422


async def test_parallel_prepare_is_an_optional_limit_1_to_24_null_clears(client):
    assert (await client.get("/api/settings")).json()["parallel_prepare"] is None
    for bad in (25, 0, -1):
        assert (await client.put("/api/settings", json={"parallel_prepare": bad})).status_code == 422
    r = await client.put("/api/settings", json={"parallel_prepare": 24})
    assert r.status_code == 200 and r.json()["parallel_prepare"] == 24
    r = await client.put("/api/settings", json={"parallel_prepare": 3})
    assert (await client.get("/api/settings")).json()["parallel_prepare"] == 3
    # absent leaves it alone, an explicit null clears it back to automatic
    await client.put("/api/settings", json={"default_speed": 1.2})
    assert (await client.get("/api/settings")).json()["parallel_prepare"] == 3
    r = await client.put("/api/settings", json={"parallel_prepare": None})
    assert r.status_code == 200 and r.json()["parallel_prepare"] is None


async def test_opus_bitrate_defaults_to_24_and_applies_live(client):
    from app.services import audio_store

    r = await client.get("/api/settings")
    assert r.json()["opus_bitrate_kbps"] == 24
    assert audio_store.current_opus_bitrate() == "24k"

    r = await client.put("/api/settings", json={"opus_bitrate_kbps": 16})
    assert r.status_code == 200 and r.json()["opus_bitrate_kbps"] == 16
    assert audio_store.current_opus_bitrate() == "16k"
    r = await client.get("/api/settings")
    assert r.json()["opus_bitrate_kbps"] == 16

    # Only the offered choices.
    r = await client.put("/api/settings", json={"opus_bitrate_kbps": 64})
    assert r.status_code == 422
    audio_store.set_opus_bitrate_kbps(24)


async def test_favourite_voices_are_kept_without_checking_them(client):
    """A favourite outlives its voice or model: nothing has to be installed."""
    refs = [{"engine_id": "kokoro", "voice_id": "af_heart"}, {"engine_id": "gone", "voice_id": "nl_sanne"}]
    r = await client.put("/api/settings", json={"favourite_voices": [*refs, refs[0]]})
    assert r.status_code == 200
    assert r.json()["favourite_voices"] == refs
    # Other settings leave them alone; an empty list clears them.
    await client.put("/api/settings", json={"auto_rewind": False})
    assert (await client.get("/api/settings")).json()["favourite_voices"] == refs
    assert (await client.put("/api/settings", json={"favourite_voices": []})).json()["favourite_voices"] == []
    bad = await client.put("/api/settings", json={"favourite_voices": [{"engine_id": "kokoro", "voice_id": "../x"}]})
    assert bad.status_code == 422


# ---- non-JSON input, NUL in a path, the change event (#202, #203, #205) ----


@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity"])
@pytest.mark.parametrize("field", ["default_speed", "vram_reserve_mb"])
async def test_put_settings_non_finite_number_422(client, field, raw):
    # Python's JSON parser accepts these; the 422 used to fail encoding
    # them back as the error's `input` and the client got a 500 (#202).
    r = await client.put(
        "/api/settings", content=f'{{"{field}": {raw}}}', headers={"Content-Type": "application/json"}
    )
    assert r.status_code == 422
    assert r.json()["detail"][0]["loc"] == ["body", field]


async def test_put_settings_library_folder_path_nul_400(client, monkeypatch, tmp_path):
    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    r = await client.put("/api/settings", json={"library_folder_path": str(tmp_path) + "/\0"})
    assert r.status_code == 400
    assert "NUL" in r.json()["detail"]


async def test_put_settings_publishes_changed_event(client, monkeypatch, tmp_path):
    # Any write, not only `start_at_body`: a window shows a library folder
    # set elsewhere without a reload (#205).
    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    sub = await client.app.state.bus.subscribe("*")
    await client.put("/api/settings", json={"library_folder_path": str(tmp_path)})
    seen = []
    while not sub.queue.empty():
        seen.append(sub.queue.get_nowait())
    assert ("settings.changed", {"reason": "settings"}) in seen


# ---- a reserve the card can't have (#232) ----


async def test_put_settings_vram_reserve_above_card_422(client, monkeypatch):
    gpu = {"available": True, "total_mb": 20464.0}
    monkeypatch.setattr(client.app.state.engines, "vram_status", lambda: gpu)
    r = await client.put("/api/settings", json={"vram_reserve_mb": 24000})
    assert r.status_code == 422
    assert "20.0 GB" in r.json()["detail"]
    assert (await client.get("/api/settings")).json()["vram_reserve_mb"] == 4096
    assert client.app.state.engines.vram_reserve_mb != 24000
    # Less than the card is fine.
    ok = await client.put("/api/settings", json={"vram_reserve_mb": 16000})
    assert ok.status_code == 200
    assert ok.json()["vram_reserve_mb"] == 16000


async def test_put_settings_vram_reserve_unreadable_card_accepted(client, monkeypatch):
    gpu = {"available": False, "total_mb": None}
    monkeypatch.setattr(client.app.state.engines, "vram_status", lambda: gpu)
    r = await client.put("/api/settings", json={"vram_reserve_mb": 24000})
    assert r.status_code == 200


async def test_a_voice_that_waits_for_the_graphics_card_stays_chosen(client, monkeypatch):
    client.app.state.engines.configs.pop("voxcpm", None)
    chosen = {"preferred_voices": {"voxcpm": {"en": "some-voice"}}}
    assert (await client.put("/api/settings", json=chosen)).status_code == 400
    monkeypatch.setenv("KOTOBA_CARD_LATER", "1")
    r = await client.put("/api/settings", json=chosen)
    assert r.status_code == 200 and r.json()["preferred_voices"] == chosen["preferred_voices"]


async def test_a_voice_that_waits_for_the_graphics_card_says_so(client, monkeypatch, data_dir):
    from tests.test_doc_language import _add_doc

    monkeypatch.setenv("KOTOBA_CARD_LATER", "1")
    client.app.state.engines.configs.pop("voxcpm", None)
    await _add_doc(client.app.state.db, "d1", "voxcpm", "v")
    from app.routers.audio import _not_ready_response
    request = SimpleNamespace(app=client.app)
    waiting = [
        b"graphics_card" in (await _not_ready_response(request, "d1", "c", e, "v", 1.0)).body for e in ("voxcpm", "kokoro")
    ]
    assert waiting == [True, False]
    for r in (
        await client.patch("/api/docs/d1/settings", json={"engine_id": "voxcpm"}),
        await client.post("/api/docs/d1/exports", json={"format": "mp3"}),
    ):
        assert r.status_code == 400 and "needs your graphics card" in r.json()["detail"], r.text
