"""A finished extraction is saved in one transaction (#165)."""

from __future__ import annotations

import asyncio
import sqlite3

from app.config import get_db_path
from app.services import extraction
from tests.conftest import OUTLINE_PDF
from tests.dbwrite import write
from tests.test_documents import _poll_status, _upload_and_configure


async def _reextract(client, doc_id):
    assert (await client.post(f"/api/docs/{doc_id}/reextract")).status_code == 202
    doc = await _poll_status(client, doc_id, timeout=60.0)
    assert doc["status"] == "ready", doc


async def _sentences(client, doc_id) -> list[str]:
    chunks = (await client.get(f"/api/docs/{doc_id}/chunks")).json()["chunks"]
    return list(dict.fromkeys(sid for c in chunks for sid in c["sentence_ids"]))


async def test_no_bookmark_moves_when_moving_them_fails_halfway(client):
    doc_id, _ = await _upload_and_configure(client)
    db = client.app.state.db
    real = (await _sentences(client, doc_id))[:3]
    for n, sid in enumerate(real):
        r = await client.post(f"/api/docs/{doc_id}/bookmarks", json={"id": f"bookmark-{n}", "sentence_id": sid})
        assert r.status_code == 201, r.text
    # As if saved on an older text with other ids: all three have to move.
    await write(db, "UPDATE bookmarks SET sentence_id = 'b90' || substr(id, -1) || ':s0'")
    await write(
        db,
        "CREATE TRIGGER boom BEFORE UPDATE ON bookmarks WHEN NEW.id = 'bookmark-1' "
        "BEGIN SELECT RAISE(ABORT, 'boom'); END",
    )
    before = [tuple(r) for r in await db.execute_fetchall("SELECT * FROM bookmarks ORDER BY id")]
    await _reextract(client, doc_id)
    assert [tuple(r) for r in await db.execute_fetchall("SELECT * FROM bookmarks ORDER BY id")] == before

    await write(db, "DROP TRIGGER boom")
    await _reextract(client, doc_id)
    rows = await db.execute_fetchall("SELECT sentence_id FROM bookmarks ORDER BY id")
    assert [r["sentence_id"] for r in rows] == real


async def test_a_position_saved_while_the_old_one_is_being_moved(client, monkeypatch):
    doc_id, first = await _upload_and_configure(client)
    later = (await _sentences(client, doc_id))[2]
    r = await client.put(f"/api/docs/{doc_id}/position", json={"position_sentence_id": first, "position_offset_s": 1})
    assert r.status_code == 200
    moved = []
    real = extraction._moved_position

    def moving(old_sentences, position, doc_dir):
        if not moved:  # in a worker thread, so with a connection of its own
            db = sqlite3.connect(get_db_path(), timeout=5)
            with db:
                db.execute("UPDATE documents SET position_sentence_id = ? WHERE id = ?", (later, doc_id))
            db.close()
        moved.append(position)
        return real(old_sentences, position, doc_dir)

    monkeypatch.setattr(extraction, "_moved_position", moving)
    await _reextract(client, doc_id)
    assert moved == [first, later]
    assert (await client.get(f"/api/docs/{doc_id}")).json()["position_sentence_id"] == later


async def test_the_engine_is_not_asked_for_voices_inside_a_transaction(client, monkeypatch):
    db = client.app.state.db
    asked = []

    async def voices(engine_id):
        asked.append(db._tx_owner is asyncio.current_task())
        return [{"id": "af_heart", "language": "en-US"}]

    monkeypatch.setattr(client.app.state.engines, "voices", voices)
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    assert (await _poll_status(client, r.json()["id"]))["status"] == "ready"
    assert asked and not any(asked)


async def test_two_reextracts_at_once_start_one(client):
    doc_id, _ = await _upload_and_configure(client)
    answers = await asyncio.gather(*(client.post(f"/api/docs/{doc_id}/reextract") for _ in range(3)))
    assert sorted(r.status_code for r in answers) == [202, 409, 409]
    started = next(r for r in answers if r.status_code == 202)
    assert started.json()["status"] == "extracting"
    assert (await _poll_status(client, doc_id, timeout=60.0))["status"] == "ready"
