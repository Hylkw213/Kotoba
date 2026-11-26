""""Start books at the first chapter": setting, per-document detection and
backfill, Document.start_*, queue start index, export chapter selection."""

from __future__ import annotations

import json

from app import config
from app.db import open_db
from app.services import body_start
from app.services.export import skipped_chapter_ids
from app.services.scheduler.queue_selection import QueueSelector

PROSE = "It was a bright cold day in April, and the clocks were striking thirteen. " * 10


def text_json() -> dict:
    spec = [
        ("Copyright", "All rights reserved. Copyright 2020 by Someone. Published by Press. ISBN 123."),
        ("Contents", "Chapter 1\nChapter 2"),
        ("Chapter 1", PROSE),
    ]
    chapters, blocks, pos = [], [], 0
    for i, (title, txt) in enumerate(spec):
        bid, cid = f"b{i}", f"ch{i}"
        chapters.append(dict(id=cid, index=i, title=title, level=1, start_page=i + 1, block_ids=[bid]))
        blocks.append(dict(
            id=bid, chapter_id=cid, kind="text", page=i + 1, text=txt, char_start=pos,
            char_end=pos + len(txt),
            sentences=[dict(id=f"s{i}", block_id=bid, char_start=pos, char_end=pos + len(txt))],
        ))
        pos += len(txt) + 1
    return dict(title="T", page_count=3, chapters=chapters, blocks=blocks)


def write_doc(doc_id: str) -> None:
    d = config.get_docs_dir() / doc_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "text.json").write_text(json.dumps(text_json()))


async def add_doc(db, doc_id: str, version=None, chapter=None, sentence=None) -> None:
    await db.execute(
        "INSERT INTO documents (id, title, filename, status, created_at, body_start_chapter_id, "
        "body_start_sentence_id, body_start_version) VALUES (?,?,?,?,?,?,?,?)",
        (doc_id, "T", "f.pdf", "ready", "now", chapter, sentence, version),
    )
    await db.commit()


async def test_setting_default_update_and_event(client):
    assert (await client.get("/api/settings")).json()["start_at_body"] is True
    r = await client.put("/api/settings", json={"start_at_body": False})
    assert r.status_code == 200 and r.json()["start_at_body"] is False
    assert (await client.get("/api/settings")).json()["start_at_body"] is False


async def test_setting_change_publishes_event(client):
    sub = await client.app.state.bus.subscribe("*")
    await client.put("/api/settings", json={"start_at_body": False})
    seen = []
    while not sub.queue.empty():  # other global events (engine status...) may interleave
        seen.append(sub.queue.get_nowait())
    assert ("settings.changed", {"reason": "start_at_body"}) in seen


async def test_document_start_fields_follow_setting(client):
    await add_doc(client.app.state.db, "d1", version=1, chapter="ch2", sentence="s2")
    doc = (await client.get("/api/docs/d1")).json()
    assert doc["start_chapter_id"] == "ch2" and doc["start_sentence_id"] == "s2"
    await client.put("/api/settings", json={"start_at_body": False})
    for doc in ((await client.get("/api/docs/d1")).json(), (await client.get("/api/docs")).json()[0]):
        assert doc["start_chapter_id"] is None and doc["start_sentence_id"] is None


async def test_backfill_computes_and_skips_current(client):
    db = client.app.state.db
    write_doc("old")
    write_doc("cur")
    await add_doc(db, "old", version=None)
    await add_doc(db, "cur", version=body_start.BODY_START_VERSION, chapter="keep", sentence=None)
    n = await body_start.backfill(db, config.get_docs_dir())
    assert n == 1
    doc = (await client.get("/api/docs/old")).json()
    assert doc["start_chapter_id"] == "ch2" and doc["start_sentence_id"] == "s2"
    cur = await db.execute("SELECT body_start_version, body_start_reason FROM documents WHERE id='old'")
    row = await cur.fetchone()
    assert row["body_start_version"] == body_start.BODY_START_VERSION and row["body_start_reason"]
    assert (await client.get("/api/docs/cur")).json()["start_chapter_id"] == "keep"


async def test_backfill_older_version_and_errors(client, monkeypatch):
    db = client.app.state.db
    await add_doc(db, "broken", version=0)  # no text.json on disk: skipped, untouched
    write_doc("bad")
    (config.get_docs_dir() / "bad" / "text.json").write_text("{not json")
    await add_doc(db, "bad", version=None)
    await body_start.backfill(db, config.get_docs_dir())
    cur = await db.execute("SELECT body_start_version, body_start_chapter_id FROM documents WHERE id='bad'")
    row = await cur.fetchone()
    assert row["body_start_version"] == body_start.BODY_START_VERSION and row["body_start_chapter_id"] is None
    cur = await db.execute("SELECT body_start_version FROM documents WHERE id='broken'")
    assert (await cur.fetchone())["body_start_version"] == 0


def test_queue_start_index(data_dir, tmp_path):
    import asyncio

    async def run():
        db = await open_db(tmp_path / "q.sqlite")
        await add_doc(db, "q", chapter="ch2", sentence="s2")
        cur = await db.execute("SELECT * FROM documents WHERE id='q'")
        row = await cur.fetchone()
        sel = QueueSelector.__new__(QueueSelector)
        sel.start_at_body = True
        chunks = [{"index": i, "sentence_ids": [f"s{i}"]} for i in range(3)]
        assert sel.position_index(sel.effective_position_sentence(row), chunks) == 2
        sel.start_at_body = False
        assert sel.position_index(sel.effective_position_sentence(row), chunks) == 0
        await db.execute("UPDATE documents SET position_sentence_id='s1' WHERE id='q'")
        cur = await db.execute("SELECT * FROM documents WHERE id='q'")
        row = await cur.fetchone()
        sel.start_at_body = True
        assert sel.position_index(sel.effective_position_sentence(row), chunks) == 1
        await db.close()

    asyncio.run(run())


def test_skipped_chapter_ids_pure():
    chs = [{"id": "a", "index": 0}, {"id": "c", "index": 2}, {"id": "b", "index": 1}]
    assert skipped_chapter_ids(chs, "c") == {"a", "b"}
    assert skipped_chapter_ids(chs, "a") == set()
    assert skipped_chapter_ids(chs, None) == set()
    assert skipped_chapter_ids(chs, "zzz") == set()
