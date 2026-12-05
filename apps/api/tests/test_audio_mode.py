"""Per-book audio mode (ADR 0033): migration, endpoint, queue sync, stream purge."""

from __future__ import annotations

import asyncio
import re

import aiosqlite
import pytest

from app.config import get_docs_dir
from app.db import SCHEMA_PATH, SCHEMA_VERSION, open_db
from tests.test_audio_retention import _make_audio
from tests.test_export import _insert_doc, _write_doc_files


async def _doc(client, doc_id: str, mode: str = "save") -> None:
    _write_doc_files(doc_id)
    await _insert_doc(client.app.state.db, doc_id, title=doc_id)
    await client.app.state.db.execute("UPDATE documents SET audio_mode = ? WHERE id = ?", (mode, doc_id))
    await client.app.state.db.commit()


async def _mode(client, doc_id: str) -> str:
    cur = await client.app.state.db.execute("SELECT audio_mode FROM documents WHERE id = ?", (doc_id,))
    return (await cur.fetchone())["audio_mode"]


def _has_audio(doc_id: str) -> bool:
    d = get_docs_dir() / doc_id / "audio"
    return d.exists() and any(d.rglob("*.opus"))


# -- migration ---------------------------------------------------------------


async def test_v19_gets_audio_mode_queued_docs_become_full(tmp_path):
    path = tmp_path / "v19.sqlite"
    # A v19-shaped DB: current schema without the audio_mode column.
    old_sql = re.sub(r"\n    audio_mode TEXT NOT NULL[^\n]*", "", SCHEMA_PATH.read_text(encoding="utf-8"))
    assert "audio_mode TEXT" not in old_sql
    conn = await aiosqlite.connect(path)
    await conn.executescript(old_sql)
    for doc_id, bg, pos in (("queued", 1, 0), ("plain", 0, None)):
        await conn.execute(
            "INSERT INTO documents (id, title, filename, status, created_at, background_synthesis, queue_position)"
            " VALUES (?, 't', 'f.pdf', 'ready', 'now', ?, ?)",
            (doc_id, bg, pos),
        )
    await conn.execute("PRAGMA user_version = 19")
    await conn.commit()
    await conn.close()

    migrated = await open_db(path)
    try:
        cur = await migrated.execute("SELECT id, audio_mode FROM documents ORDER BY id")
        assert {r["id"]: r["audio_mode"] for r in await cur.fetchall()} == {"queued": "full", "plain": "save"}
        cur = await migrated.execute("PRAGMA user_version")
        assert (await cur.fetchone())[0] == SCHEMA_VERSION
        with pytest.raises(aiosqlite.IntegrityError):
            await migrated.execute("UPDATE documents SET audio_mode = 'bogus'")
    finally:
        await migrated.close()
    # Re-running on an already-migrated DB (version rewound) is harmless.
    again = await aiosqlite.connect(path)
    await again.execute("PRAGMA user_version = 19")
    await again.commit()
    await again.close()
    again = await open_db(path)
    await again.close()


# -- endpoint + queue sync ---------------------------------------------------


async def test_endpoint_validates_and_syncs_queue(client):
    await _doc(client, "d1")
    r = await client.get("/api/docs/d1")
    assert r.json()["audio_mode"] == "save"
    assert (await client.post("/api/docs/d1/audio-mode", json={"mode": "turbo"})).status_code == 422
    assert (await client.post("/api/docs/nope/audio-mode", json={"mode": "full"})).status_code == 404

    r = await client.post("/api/docs/d1/audio-mode", json={"mode": "full"})
    assert r.status_code == 200 and r.json()["audio_mode"] == "full"
    gen = (await client.get("/api/generation")).json()
    assert [i["doc_id"] for i in gen["items"]] == ["d1"]
    assert r.json()["background_synthesis"] is True

    r = await client.post("/api/docs/d1/audio-mode", json={"mode": "stream"})
    assert r.json()["audio_mode"] == "stream" and r.json()["background_synthesis"] is False
    assert (await client.get("/api/generation")).json()["items"] == []


async def test_generation_queue_endpoints_keep_mode_in_step(client):
    await _doc(client, "d1")
    await client.post("/api/generation/queue", json={"doc_id": "d1"})
    assert await _mode(client, "d1") == "full"
    await client.delete("/api/generation/queue/d1")
    assert await _mode(client, "d1") == "save"
    # The legacy per-document toggle goes through the same path.
    await client.patch("/api/docs/d1/settings", json={"background_synthesis": True})
    assert await _mode(client, "d1") == "full"
    await client.patch("/api/docs/d1/settings", json={"background_synthesis": False})
    assert await _mode(client, "d1") == "save"


async def test_finished_generation_leaves_queue_but_stays_full(client):
    from app.services import generation

    await _doc(client, "d1")
    await client.post("/api/docs/d1/audio-mode", json={"mode": "full"})
    await generation.handle_doc_complete(client.app, "d1")
    assert (await client.get("/api/generation")).json()["items"] == []
    assert await _mode(client, "d1") == "full"


# -- stream purge ------------------------------------------------------------


async def test_stream_audio_purged_when_another_doc_starts_playing(client):
    await _doc(client, "s1", "stream")
    await _doc(client, "k1", "save")
    await _doc(client, "other", "save")
    for d in ("s1", "k1"):
        _make_audio(d)
    sched = client.app.state.scheduler
    sched.resume("s1")
    await asyncio.sleep(0.1)
    assert _has_audio("s1")  # the playing doc is never purged
    sched.pause("s1")
    sched.resume("other")
    for _ in range(50):
        if not _has_audio("s1"):
            break
        await asyncio.sleep(0.05)
    assert not _has_audio("s1")
    assert _has_audio("k1")  # 'save' audio is kept
    cur = await client.app.state.db.execute("SELECT COUNT(*) c FROM chunk_audio WHERE doc_id = 's1'")
    assert (await cur.fetchone())["c"] == 0


async def test_purge_stream_docs_skips_playing_and_exporting(client):
    from app.services import audio_retention

    await _doc(client, "s-play", "stream")
    await _doc(client, "s-old", "stream")
    for d in ("s-play", "s-old"):
        _make_audio(d)
    client.app.state.scheduler.resume("s-play")
    # Making "s-play" the active book fires its own background purge
    # (activation listener); let it finish so it can't race the call below,
    # then give "s-old" audio again for that call to find.
    if audio_retention._purge_tasks:
        await asyncio.gather(*audio_retention._purge_tasks)
    _make_audio("s-old")
    deleted = await audio_retention.purge_stream_docs(client.app)
    assert deleted == ["s-old"]
    assert _has_audio("s-play") and not _has_audio("s-old")


async def test_stream_audio_purged_at_startup(data_dir):
    from app.main import app

    _write_doc_files("s-start")
    async with app.router.lifespan_context(app):
        await _insert_doc(app.state.db, "s-start", title="x")
        await app.state.db.execute("UPDATE documents SET audio_mode='stream' WHERE id='s-start'")
        await app.state.db.commit()
        _make_audio("s-start")
    assert _has_audio("s-start")
    async with app.router.lifespan_context(app):
        assert not _has_audio("s-start")
