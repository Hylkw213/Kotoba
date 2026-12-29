"""Per-book audio mode (ADR 0033): migration, endpoint, queue sync, stream purge."""

from __future__ import annotations

import asyncio
import json
import re

import aiosqlite
import pytest

from app.config import get_docs_dir
from app.db import SCHEMA_PATH, SCHEMA_VERSION, open_db
from app.services import audio_store
from tests.test_audio_retention import _make_audio
from tests.test_export import CHUNKS, _insert_doc, _write_doc_files
from tests.dbwrite import write


async def _doc(client, doc_id: str, mode: str = "save") -> None:
    _write_doc_files(doc_id)
    await _insert_doc(client.app.state.db, doc_id, title=doc_id)
    await write(client.app.state.db, "UPDATE documents SET audio_mode = ? WHERE id = ?", (mode, doc_id))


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
            await write(migrated, "UPDATE documents SET audio_mode = 'bogus'")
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

    client.app.state.scheduler.set_downloads_paused(True)  # the parts are put there by hand below
    await _doc(client, "d1")
    await write(
        client.app.state.db,
        "UPDATE documents SET engine_id = 'kokoro', voice_id = 'af_heart' WHERE id = 'd1'"
    )
    await client.post("/api/docs/d1/audio-mode", json={"mode": "full"})
    await _ready_rows(client, "d1", "af_heart")
    _make_all_audio("d1", "af_heart")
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
        await write(app.state.db, "UPDATE documents SET audio_mode='stream' WHERE id='s-start'")
        _make_audio("s-start")
    assert _has_audio("s-start")
    async with app.router.lifespan_context(app):
        assert not _has_audio("s-start")


# -- voice change on a downloaded book ----------------------------------------


async def _downloaded(client, doc_id: str, voice: str = "af_heart") -> None:
    """A book that finished downloading in `voice`: 'full', out of the queue,
    `prepared_at` set, every chunk ready on disk and in `chunk_audio`."""
    await _doc(client, doc_id, "full")
    db = client.app.state.db
    await write(
        db,
        "UPDATE documents SET engine_id = 'kokoro', voice_id = ?, prepared_at = 'then' WHERE id = ?",
        (voice, doc_id),
    )
    await _ready_rows(client, doc_id, voice)
    _make_all_audio(doc_id, voice)


async def _ready_rows(client, doc_id: str, voice: str) -> None:
    db = client.app.state.db
    for c in CHUNKS:
        await write(
            db,
            "INSERT OR REPLACE INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status)"
            " VALUES (?, ?, 'kokoro', ?, 1.0, 'ready')",
            (doc_id, c["id"], voice),
        )


def _make_all_audio(doc_id: str, voice: str) -> None:
    """Audio for every chunk that the app accepts as current. The scheduler
    runs during these tests: a part with a `ready` row but no valid audio
    (`_make_audio`) is one it may start making again at any moment, and then
    the book isn't complete."""
    d = audio_store.chunk_audio_dir(doc_id, "kokoro", voice, 1.0)
    d.mkdir(parents=True, exist_ok=True)
    for c in CHUNKS:
        (d / f"{c['id']}.opus").write_bytes(b"x" * 100)
        (d / f"{c['id']}.json").write_text(json.dumps({"chunk_id": c["id"], "text_hash": c["text_hash"]}))


def _voices_on_disk(doc_id: str) -> set[str]:
    d = get_docs_dir() / doc_id / "audio" / "kokoro"
    return {p.name for p in d.iterdir()} if d.exists() else set()


async def _row(client, doc_id: str):
    cur = await client.app.state.db.execute(
        "SELECT audio_mode, prepared_at, queue_position FROM documents WHERE id = ?", (doc_id,)
    )
    return await cur.fetchone()


async def test_new_voice_on_downloaded_book_redownloads_and_keeps_old_until_done(client):
    from app.services import generation

    client.app.state.scheduler.set_downloads_paused(True)  # the parts are put there by hand below
    await _downloaded(client, "d1")
    r = await client.patch("/api/docs/d1/settings", json={"voice_id": "af_bella"})
    assert r.status_code == 200
    assert r.json()["background_synthesis"] is True and r.json()["prepared_at"] is None
    assert [i["doc_id"] for i in (await client.get("/api/generation")).json()["items"]] == ["d1"]
    assert _voices_on_disk("d1") == {"af_heart"}  # still there while af_bella downloads

    await _ready_rows(client, "d1", "af_bella")
    _make_all_audio("d1", "af_bella")
    await generation.handle_doc_complete(client.app, "d1")
    row = await _row(client, "d1")
    assert row["audio_mode"] == "full" and row["prepared_at"] and row["queue_position"] is None
    assert _voices_on_disk("d1") == {"af_bella"}
    cur = await client.app.state.db.execute(
        "SELECT COUNT(*) FROM chunk_audio WHERE doc_id = 'd1' AND voice_id = 'af_heart'"
    )
    assert (await cur.fetchone())[0] == 0


async def test_switching_back_to_a_complete_voice_finishes_at_once(client):
    await _downloaded(client, "d1")
    await client.patch("/api/docs/d1/settings", json={"voice_id": "af_bella"})
    _make_audio("d1", n=1, voice="af_bella")  # partly downloaded
    r = await client.patch("/api/docs/d1/settings", json={"voice_id": "af_heart"})
    assert r.json()["background_synthesis"] is False and r.json()["prepared_at"]
    assert (await client.get("/api/generation")).json()["items"] == []
    assert _voices_on_disk("d1") == {"af_heart"}


async def test_downloading_a_book_already_fully_made_finishes_at_once(client):
    """Every part was already made (listened through, or read ahead) when
    the book is set to 'full': no part will land to fire completion, so the
    mode switch itself must, or the book sits in the queue, never shown as
    downloaded."""
    await _doc(client, "d1", "save")
    await write(
        client.app.state.db,
        "UPDATE documents SET engine_id = 'kokoro', voice_id = 'af_heart' WHERE id = 'd1'"
    )
    await _ready_rows(client, "d1", "af_heart")
    _make_all_audio("d1", "af_heart")
    r = await client.post("/api/docs/d1/audio-mode", json={"mode": "full"})
    assert r.status_code == 200
    row = await _row(client, "d1")
    assert row["audio_mode"] == "full" and row["prepared_at"] and row["queue_position"] is None
    assert (await client.get("/api/generation")).json()["items"] == []


async def test_new_voice_on_a_save_book_queues_nothing(client):
    await _doc(client, "d1", "save")
    await write(
        client.app.state.db,
        "UPDATE documents SET engine_id = 'kokoro', voice_id = 'af_heart' WHERE id = 'd1'"
    )
    _make_audio("d1")
    r = await client.patch("/api/docs/d1/settings", json={"voice_id": "af_bella"})
    assert r.json()["background_synthesis"] is False and r.json()["audio_mode"] == "save"
    assert _voices_on_disk("d1") == {"af_heart"}


async def test_same_voice_again_leaves_a_downloaded_book_alone(client):
    await _downloaded(client, "d1")
    r = await client.patch("/api/docs/d1/settings", json={"voice_id": "af_heart", "speed": 1.2})
    assert r.json()["background_synthesis"] is False and r.json()["prepared_at"] == "then"


async def test_prune_waits_for_a_running_export_then_hourly_pass_catches_up(client):
    from app.services import audio_retention

    await _downloaded(client, "d1", voice="af_bella")
    _make_audio("d1", voice="af_heart")  # left over from before the switch
    db = client.app.state.db
    await write(
        db,
        "INSERT INTO jobs (id, kind, doc_id, status, created_at) VALUES ('j1', 'export', 'd1', 'running', 'now')"
    )
    assert await audio_retention.prune_finished_downloads(client.app) == 0
    assert _voices_on_disk("d1") == {"af_bella", "af_heart"}

    await write(db, "UPDATE jobs SET status = 'done' WHERE id = 'j1'")
    assert await audio_retention.prune_finished_downloads(client.app) == 1
    assert _voices_on_disk("d1") == {"af_bella"}
