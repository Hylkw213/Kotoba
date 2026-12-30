""""Start books at the first chapter": setting, per-document detection and
backfill, Document.start_*, queue start index, export chapter selection."""

from __future__ import annotations

import json

from app import config
from app.db import open_db
from app.services import body_start
from app.services.export import chunks_from_start, skipped_chapter_ids
from app.services.scheduler.queue_selection import QueueSelector
from tests.dbwrite import write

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
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at, body_start_chapter_id, "
        "body_start_sentence_id, body_start_version) VALUES (?,?,?,?,?,?,?,?)",
        (doc_id, "T", "f.pdf", "ready", "now", chapter, sentence, version),
    )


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
        await write(db, "UPDATE documents SET position_sentence_id='s1' WHERE id='q'")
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


def test_chunks_from_start_in_chapter_and_at_chapter_start():
    chs = [{"id": "a", "index": 0}, {"id": "b", "index": 1}, {"id": "c", "index": 2}]
    chunks = [
        {"index": 0, "chapter_id": "a", "sentence_ids": ["a0"]},
        {"index": 1, "chapter_id": "b", "sentence_ids": ["b0"]},
        {"index": 2, "chapter_id": "b", "sentence_ids": ["b1", "b2"]},
        {"index": 3, "chapter_id": "b", "sentence_ids": ["b3"]},
        {"index": 4, "chapter_id": "c", "sentence_ids": ["c0"]},
    ]
    idx = lambda *a: [c["index"] for c in chunks_from_start(chunks, chs, *a)]  # noqa: E731
    # inside chapter b: its chunks before the start sentence's chunk go too
    assert idx("b", "b2") == [2, 3, 4]
    # start at the chapter's first sentence: only earlier chapters dropped
    assert idx("b", "b0") == [1, 2, 3, 4]
    # chapter only / unknown sentence / nothing
    assert idx("b", None) == [1, 2, 3, 4]
    assert idx("b", "zzz") == [1, 2, 3, 4]
    assert idx(None, None) == [0, 1, 2, 3, 4]


def test_compute_export_plan_in_chapter_start(data_dir):
    from app.services import export

    d = config.get_docs_dir() / "plan"
    d.mkdir(parents=True)
    chapters = [
        {"id": "ch-0", "index": 0, "title": "One", "level": 1, "start_page": 1, "block_ids": ["b0", "b1"]},
        {"id": "ch-1", "index": 1, "title": "Two", "level": 1, "start_page": 2, "block_ids": ["b2"]},
    ]
    blocks = [{"id": f"b{i}", "chapter_id": "ch-0" if i < 2 else "ch-1", "kind": "text", "page": 1,
               "skippable": False} for i in range(3)]
    chunks = [{"id": f"c{i}", "index": i, "block_id": f"b{i}", "chapter_id": blocks[i]["chapter_id"],
               "sentence_ids": [f"s{i}"], "text": "x", "normalized_text": "x", "text_hash": "h",
               "char_start": 0, "char_end": 1} for i in range(3)]
    (d / "chunks.json").write_text(json.dumps(chunks))
    (d / "text.json").write_text(json.dumps({"title": "t", "page_count": 1, "chapters": chapters, "blocks": blocks}))
    ids = lambda *a: [c["id"] for c in export.compute_export_plan("plan", "k", "v", 1.0, False, True, *a)[0]]  # noqa: E731
    assert ids() == ["c0", "c1", "c2"]
    assert ids("ch-0", "s1") == ["c1", "c2"]
    assert ids("ch-1", "s2") == ["c2"]


async def test_closing_kotoba_during_the_backfill_stores_nothing(client, closing_pool):
    db = client.app.state.db
    for doc_id in ("one", "two"):
        write_doc(doc_id)
        await add_doc(db, doc_id, version=None)
    calls = closing_pool()
    assert await body_start.backfill(db, config.get_docs_dir()) == 0
    rows = await db.execute_fetchall("SELECT id FROM documents WHERE body_start_version IS NULL")
    assert len(rows) == 2 and len(calls) == 1


async def test_a_worker_that_dies_says_nothing_about_the_book(client, dying_worker):
    db = client.app.state.db
    for doc_id in ("one", "two"):
        write_doc(doc_id)
        await add_doc(db, doc_id, version=None)
    dying = dying_worker("one")
    assert await body_start.backfill(db, config.get_docs_dir()) == 1
    rows = await db.execute_fetchall("SELECT id FROM documents WHERE body_start_version IS NULL")
    assert [r["id"] for r in rows] == ["one"]
    dying.clear()
    assert await body_start.backfill(db, config.get_docs_dir()) == 1, "the next start tries again"
