"""`Document.text_damaged`: from the extraction, and for books from before it
(app/services/text_damage.py)."""

from __future__ import annotations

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
