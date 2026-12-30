"""`Document.text_damaged`: from the extraction, and for books from before it
(app/services/text_damage.py)."""

from __future__ import annotations

import json

from app import config
from app.services import text_damage
from tests.dbwrite import write
from tests.test_documents_epub import _poll_status

CLEAN = "Most investors would like a better return with less risk than the market offers.\n\n"
CUT = "Mos t inves tors wou ld like a bet ter return w ith less risk than the market offers.\n\n"


async def _upload(client, name: str, text: str) -> str:
    r = await client.post("/api/docs", files={"file": (name, text.encode(), "text/plain")})
    assert r.status_code == 201, r.text
    assert (await _poll_status(client, r.json()["id"]))["status"] == "ready"
    return r.json()["id"]


async def test_a_bad_scan_is_marked_when_added_and_by_the_backfill(client):
    good = await _upload(client, "good.txt", CLEAN * 50)
    bad = await _upload(client, "bad.txt", CLEAN * 40 + CUT * 10)

    async def damaged() -> dict[str, bool]:
        return {d["id"]: d["text_damaged"] for d in (await client.get("/api/docs")).json()}

    assert await damaged() == {good: False, bad: True}

    db = client.app.state.db
    await write(db, "UPDATE documents SET text_damaged = NULL")
    assert await damaged() == {good: False, bad: False}
    assert await text_damage.backfill(db, config.get_docs_dir()) == 1
    assert await damaged() == {good: False, bad: True}
    # Done once.
    assert await text_damage.backfill(db, config.get_docs_dir()) == 0


async def test_closing_kotoba_during_the_check_stores_nothing(client, closing_pool):
    """The workers get the SIGTERM too: that says nothing about the books."""
    ids = [await _upload(client, name, CLEAN * 50) for name in ("a.txt", "b.txt")]
    db = client.app.state.db
    await write(db, "UPDATE documents SET text_damaged = NULL")
    calls = closing_pool()
    assert await text_damage.backfill(db, config.get_docs_dir()) == 0
    rows = await db.execute_fetchall("SELECT id FROM documents WHERE text_damaged IS NULL")
    assert {r["id"] for r in rows} == set(ids)
    assert [c[0] for c in calls].count(text_damage._check_sync) == 1, "nor is the next book tried"


async def test_a_worker_that_dies_says_nothing_about_the_book(client, dying_worker):
    """It can be a lack of memory."""
    db = client.app.state.db
    for doc_id in ("one", "two"):
        await write(
            db,
            "INSERT INTO documents (id, title, filename, status, created_at) VALUES (?, 'T', 't.txt', 'ready', 'now')",
            (doc_id,),
        )
        (config.get_docs_dir() / doc_id).mkdir(parents=True)
        blocks = [{"text": line} for line in (CLEAN * 40 + CUT * 10).split("\n\n")]
        (config.get_docs_dir() / doc_id / "text.json").write_text(json.dumps({"blocks": blocks}))
    dying = dying_worker("one")
    assert await text_damage.backfill(db, config.get_docs_dir()) == 1, "the other book is still checked"
    rows = await db.execute_fetchall("SELECT id, text_damaged FROM documents")
    assert {r["id"]: r["text_damaged"] for r in rows} == {"one": None, "two": 1}
    dying.clear()
    assert await text_damage.backfill(db, config.get_docs_dir()) == 1, "the next start checks it"
