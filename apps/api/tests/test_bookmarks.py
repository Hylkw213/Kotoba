"""Bookmarks and notes: endpoints, `updated_since` sync semantics,
`bookmark_count`, and re-anchoring after a re-extract that renumbers ids."""

from __future__ import annotations

import asyncio
import json

from app import config
from app.services import bookmarks as svc
from tests.dbwrite import write

S = [
    "The harbour was quiet that morning.",
    "Nobody had seen the ship arrive.",
    "A bell rang twice from the tower.",
    "The captain stepped onto the pier.",
]


def text_json(blocks: list[list[str]]) -> dict:
    chapters = [dict(id="ch0", index=0, title="One", level=1, start_page=1, block_ids=[])]
    out, pos = [], 0
    for i, sents in enumerate(blocks):
        bid = f"b{i}"
        text = " ".join(sents)
        sd, p = [], pos
        for k, s in enumerate(sents):
            sd.append(dict(id=f"{bid}:s{k}", block_id=bid, char_start=p, char_end=p + len(s)))
            p += len(s) + 1
        out.append(dict(id=bid, chapter_id="ch0", kind="text", page=1, text=text, char_start=pos,
                        char_end=pos + len(text), sentences=sd))
        chapters[0]["block_ids"].append(bid)
        pos += len(text) + 2
    return dict(title="T", page_count=1, chapters=chapters, blocks=out)


def write_text(doc_id: str, blocks: list[list[str]]) -> None:
    d = config.get_docs_dir() / doc_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "text.json").write_text(json.dumps(text_json(blocks)))


async def add_doc(client, doc_id="d1", blocks=None):
    write_text(doc_id, blocks or [S[:2], S[2:]])
    db = client.app.state.db
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) VALUES (?,?,?,?,?)",
        (doc_id, "T", "f.pdf", "ready", "now"),
    )


async def test_create_list_update_delete(client):
    await add_doc(client)
    r = await client.post("/api/docs/d1/bookmarks", json={"sentence_id": "b0:s1", "offset_s": 1.5})
    assert r.status_code == 201
    bm = r.json()
    assert bm["quote"] == S[1] and bm["chapter_title"] == "One" and bm["note"] is None
    assert bm["end_sentence_id"] is None and bm["lost"] is False

    docs = (await client.get("/api/docs")).json()
    assert docs[0]["bookmark_count"] == 1

    r = await client.patch(f"/api/bookmarks/{bm['id']}", json={"note": " remember this "})
    assert r.json()["note"] == "remember this"
    assert (await client.get("/api/docs/d1/bookmarks")).json()[0]["note"] == "remember this"

    assert (await client.delete(f"/api/bookmarks/{bm['id']}")).status_code == 204
    assert (await client.delete(f"/api/bookmarks/{bm['id']}")).status_code == 204  # idempotent
    assert (await client.get("/api/docs/d1/bookmarks")).json() == []
    assert (await client.get("/api/docs")).json()[0]["bookmark_count"] == 0
    assert (await client.get("/api/docs/d1")).json()["bookmark_count"] == 0


async def test_range_and_bad_ids(client):
    await add_doc(client)
    r = await client.post("/api/docs/d1/bookmarks", json={"sentence_id": "b0:s1", "end_sentence_id": "b1:s0"})
    bm = r.json()
    assert bm["end_sentence_id"] == "b1:s0" and bm["quote"] == f"{S[1]} {S[2]}"
    # An end before the start collapses to a point.
    r = await client.post("/api/docs/d1/bookmarks", json={"sentence_id": "b1:s0", "end_sentence_id": "b0:s0"})
    assert r.json()["end_sentence_id"] is None
    assert (await client.post("/api/docs/d1/bookmarks", json={"sentence_id": "b9:s9"})).status_code == 422
    assert (await client.post("/api/docs/nope/bookmarks", json={"sentence_id": "b0:s0"})).status_code == 404


async def test_updated_since_sync_and_last_write_wins(client):
    await add_doc(client)
    t1 = "2026-11-01T10:00:00.000Z"
    r = await client.post("/api/docs/d1/bookmarks", json={
        "id": "11111111-aaaa", "sentence_id": "b0:s0", "note": "phone", "created_at": t1, "updated_at": t1})
    assert r.status_code == 201 and r.json()["updated_at"].startswith("2026-11-01T10:00:00")
    # Re-posting the same id with an older stamp is ignored, a newer one wins.
    old = await client.post("/api/docs/d1/bookmarks", json={
        "id": "11111111-aaaa", "sentence_id": "b0:s0", "note": "stale", "updated_at": "2026-10-01T00:00:00Z"})
    assert old.status_code == 200 and old.json()["note"] == "phone"
    new = await client.post("/api/docs/d1/bookmarks", json={
        "id": "11111111-aaaa", "sentence_id": "b0:s0", "note": "newer", "updated_at": "2026-11-02T00:00:00Z"})
    assert new.json()["note"] == "newer"
    # Stale PATCH ignored.
    r = await client.patch("/api/bookmarks/11111111-aaaa", json={"note": "x", "updated_at": "2026-11-01T00:00:00Z"})
    assert r.json()["note"] == "newer"

    since = (await client.get("/api/docs/d1/bookmarks", params={"updated_since": "2026-11-01T12:00:00Z"})).json()
    assert [b["id"] for b in since] == ["11111111-aaaa"]
    cursor = since[0]["synced_at"]
    assert (await client.get("/api/bookmarks", params={"updated_since": "2999-01-01T00:00:00Z"})).json() == []

    await client.delete("/api/bookmarks/11111111-aaaa")
    since = (await client.get("/api/bookmarks", params={"updated_since": cursor})).json()
    assert len(since) == 1 and since[0]["deleted_at"] is not None
    assert (await client.get("/api/bookmarks")).json() == []


async def test_offline_quote_fallback(client):
    db = client.app.state.db
    await write(db, "INSERT INTO documents (id, title, filename, status, created_at) VALUES ('d2','T','f.pdf','ready','now')")
    r = await client.post("/api/docs/d2/bookmarks", json={"sentence_id": "b0:s0", "quote": "Hello  there."})
    assert r.status_code == 201 and r.json()["quote"] == "Hello there."
    assert (await client.post("/api/docs/d2/bookmarks", json={"sentence_id": "b0:s0"})).status_code == 409


async def _reanchor(client, doc_id="d1"):
    db = client.app.state.db
    async with db.transaction() as tx:
        return await svc.reanchor(tx, doc_id, svc.load_sentences(config.get_docs_dir() / doc_id))


async def _by_quote(client, doc_id="d1"):
    return {b["quote"]: b for b in (await client.get(f"/api/docs/{doc_id}/bookmarks")).json()}


async def test_reanchor_after_earlier_blocks_change(client):
    await add_doc(client)
    for sid, end in (("b0:s1", None), ("b1:s0", None), ("b1:s0", "b1:s1"), ("b0:s0", None)):
        await client.post("/api/docs/d1/bookmarks", json={"sentence_id": sid, "end_sentence_id": end})
    # Re-extract: two new blocks in front shift every id by two, one sentence
    # is slightly reworded, and the last one is gone altogether.
    reworded = "Nobody had seen that ship arrive."
    gone = S[0]
    write_text("d1", [["Preface line one.", "Preface line two."], ["Another new block."],
                      ["Intro.", reworded], [S[2], S[3]]])
    before = {b["id"]: b["synced_at"] for b in (await client.get("/api/docs/d1/bookmarks")).json()}
    changed = await _reanchor(client)
    assert changed == 4
    got = await _by_quote(client)
    assert all(b["synced_at"] > before[b["id"]] for b in got.values())  # reanchor bumps the cursor
    assert got[S[2]]["sentence_id"] == "b3:s0" and not got[S[2]]["lost"]
    assert got[f"{S[2]} {S[3]}"]["sentence_id"] == "b3:s0"
    assert got[f"{S[2]} {S[3]}"]["end_sentence_id"] == "b3:s1"
    # fuzzy: reworded sentence found at its new id, quote refreshed
    assert got[reworded]["sentence_id"] == "b2:s1" and not got[reworded]["lost"]
    # S[0] is not in the new text: kept, flagged, ids untouched
    assert got[gone]["lost"] is True and got[gone]["sentence_id"] == "b0:s0"
    # Idempotent; and the lost one recovers if the passage comes back.
    assert await _reanchor(client) == 0
    write_text("d1", [[gone], [S[2], S[3]]])
    await _reanchor(client)
    back = await _by_quote(client)
    assert back[gone]["lost"] is False and back[gone]["sentence_id"] == "b0:s0"


async def test_reanchor_duplicate_text_prefers_nearest(client):
    await add_doc(client, blocks=[["Same line."], ["Filler."], ["Same line."]])
    await client.post("/api/docs/d1/bookmarks", json={"sentence_id": "b2:s0"})
    write_text("d1", [["Same line."], ["Filler."], ["More."], ["Same line."]])
    await _reanchor(client)
    bm = (await client.get("/api/docs/d1/bookmarks")).json()[0]
    assert bm["sentence_id"] == "b3:s0"  # nearest to the old b2, not b0


async def test_unparseable_timestamps_are_422(client):
    await add_doc(client)
    r = await client.post("/api/docs/d1/bookmarks", json={
        "id": "22222222-bbbb", "sentence_id": "b0:s0", "note": "a", "updated_at": "2026-11-01T00:00:00Z"})
    assert r.status_code == 201
    bad = await client.post("/api/docs/d1/bookmarks", json={
        "id": "22222222-bbbb", "sentence_id": "b0:s0", "note": "x", "updated_at": "10/02/2026"})
    assert bad.status_code == 422
    bad = await client.post("/api/docs/d1/bookmarks", json={"sentence_id": "b0:s0", "created_at": "garbage"})
    assert bad.status_code == 422
    assert (await client.patch("/api/bookmarks/22222222-bbbb", json={"note": "x", "updated_at": "junk"})).status_code == 422
    assert (await client.delete("/api/bookmarks/22222222-bbbb", params={"deleted_at": "junk"})).status_code == 422
    got = (await client.get("/api/docs/d1/bookmarks")).json()
    assert len(got) == 1 and got[0]["note"] == "a"
    # Absent timestamps still mean "now".
    assert (await client.patch("/api/bookmarks/22222222-bbbb", json={"note": "b"})).json()["note"] == "b"
    assert (await client.delete("/api/bookmarks/22222222-bbbb")).status_code == 204


async def test_upsert_with_vanished_sentence_keeps_row_lost(client):
    await add_doc(client)
    await client.post("/api/docs/d1/bookmarks", json={
        "id": "33333333-cccc", "sentence_id": "b0:s0", "updated_at": "2026-11-01T00:00:00Z"})
    r = await client.post("/api/docs/d1/bookmarks", json={
        "id": "33333333-cccc", "sentence_id": "b9:s9", "note": "n", "updated_at": "2026-11-02T00:00:00Z"})
    assert r.status_code == 200
    bm = r.json()
    assert bm["lost"] is True and bm["sentence_id"] == "b9:s9" and bm["quote"] == S[0] and bm["note"] == "n"
    # A brand-new bookmark on a missing id is still rejected.
    assert (await client.post("/api/docs/d1/bookmarks", json={"sentence_id": "b9:s9"})).status_code == 422


async def test_concurrent_first_posts_do_not_500(client):
    import asyncio

    await add_doc(client)
    payload = {"id": "44444444-dddd", "sentence_id": "b0:s0", "updated_at": "2026-11-01T00:00:00Z"}
    rs = await asyncio.gather(*[client.post("/api/docs/d1/bookmarks", json=payload) for _ in range(4)])
    assert all(r.status_code in (200, 201) for r in rs)
    assert len((await client.get("/api/docs/d1/bookmarks")).json()) == 1


async def test_reanchor_fuzzy_resets_offset(client):
    await add_doc(client, blocks=[["The harbour was quiet that morning."], ["Filler."]])
    await client.post("/api/docs/d1/bookmarks", json={"sentence_id": "b0:s0", "offset_s": 12.0})
    await client.post("/api/docs/d1/bookmarks", json={"sentence_id": "b1:s0", "offset_s": 3.0})
    write_text("d1", [["The harbour was very quiet that morning."], ["Filler."]])
    await _reanchor(client)
    got = {b["sentence_id"]: b for b in (await client.get("/api/docs/d1/bookmarks")).json()}
    assert got["b0:s0"]["quote"].startswith("The harbour was very") and got["b0:s0"]["offset_s"] == 0.0
    assert got["b1:s0"]["offset_s"] == 3.0  # exact match keeps its offset


async def test_synced_at_cursor_ignores_client_clock_skew(client):
    await add_doc(client)
    future = "2099-01-01T00:00:00Z"  # a phone whose clock is far ahead
    r = await client.post("/api/docs/d1/bookmarks", json={
        "id": "skew-0001-aaaa", "sentence_id": "b0:s0", "created_at": future, "updated_at": future})
    assert r.status_code == 201
    first = r.json()
    assert first["synced_at"] and first["synced_at"] < "2099"
    cursor = first["synced_at"]

    # A desktop edit (server-stamped, so "now" < the phone's future updated_at,
    # which would normally lose last-write-wins) is hidden from a naive
    # updated_at cursor but a second row written later must still show up.
    r2 = await client.post("/api/docs/d1/bookmarks", json={"id": "desk-0001-aaaa", "sentence_id": "b0:s1"})
    assert r2.status_code == 201
    since = (await client.get("/api/bookmarks", params={"updated_since": cursor})).json()
    assert {b["id"] for b in since} == {"skew-0001-aaaa", "desk-0001-aaaa"}  # inclusive

    cursor = max(b["synced_at"] for b in since)
    d = await client.patch("/api/bookmarks/desk-0001-aaaa", json={"note": "edited on desktop"})
    assert d.json()["synced_at"] >= cursor
    since = (await client.get("/api/bookmarks", params={"updated_since": cursor})).json()
    assert [b["id"] for b in since if b["note"] == "edited on desktop"] == ["desk-0001-aaaa"]

    cursor = d.json()["synced_at"]
    await client.delete("/api/bookmarks/desk-0001-aaaa")
    since = (await client.get("/api/bookmarks", params={"updated_since": cursor})).json()
    assert any(b["id"] == "desk-0001-aaaa" and b["deleted_at"] for b in since)


async def test_bookmark_changes_reach_the_phone_remote_topic(client):
    from app.routers.phone import REMOTE_TOPIC

    await add_doc(client)
    bus = client.app.state.bus
    sub = await bus.subscribe(REMOTE_TOPIC)
    try:
        r = await client.post("/api/docs/d1/bookmarks", json={"sentence_id": "b0:s0"})
        event, data = await asyncio.wait_for(sub.queue.get(), timeout=2)
        assert event == "bookmarks.changed"
        assert data == {"doc_id": "d1", "id": r.json()["id"]}
    finally:
        await bus.unsubscribe(REMOTE_TOPIC, sub)


async def test_a_restored_books_bookmarks_come_with_the_next_sync(client):
    """The phone synced while the book was in the Trash: its cursor is past
    the bookmarks then, and they have to come all the same."""
    from app.routers.phone import REMOTE_TOPIC

    await add_doc(client, "d1")
    await add_doc(client, "d2")
    mine = (await client.post("/api/docs/d1/bookmarks", json={"sentence_id": "b0:s0", "note": "mine"})).json()
    await client.delete("/api/docs/d1")
    await client.post("/api/docs/d2/bookmarks", json={"sentence_id": "b0:s0"})
    seen = (await client.get("/api/bookmarks")).json()
    assert [b["document_id"] for b in seen] == ["d2"]
    cursor = seen[0]["synced_at"]

    sub = await client.app.state.bus.subscribe(REMOTE_TOPIC)
    try:
        assert (await client.post("/api/docs/d1/restore")).status_code == 200
        event, data = await asyncio.wait_for(sub.queue.get(), timeout=2)
        assert (event, data) == ("bookmarks.changed", {"doc_id": "d1"})
    finally:
        await client.app.state.bus.unsubscribe(REMOTE_TOPIC, sub)
    since = (await client.get("/api/bookmarks", params={"updated_since": cursor})).json()
    back = next(b for b in since if b["id"] == mine["id"])
    # The same bookmark: an edit made on the phone meanwhile is still newer.
    assert (back["note"], back["updated_at"]) == ("mine", mine["updated_at"])


# -- the reading position across a re-extract (`bookmarks.relocate`) --------


def _sents(blocks: list[list[str]]) -> list[svc.Sent]:
    return [svc.Sent(f"b{i}:s{k}", t, None) for i, ss in enumerate(blocks) for k, t in enumerate(ss)]


def test_relocate_follows_the_sentence_when_blocks_are_added_or_removed():
    old = [[f"Paragraph {i}."] for i in range(10)]
    assert svc.relocate(_sents(old), _sents(old), "b5:s0") == ("b5:s0", True)
    inserted = [*old[:2], ["New."], *old[2:]]
    assert svc.relocate(_sents(old), _sents(inserted), "b5:s0") == ("b6:s0", True)
    assert svc.relocate(_sents(old), _sents(old[3:]), "b5:s0") == ("b2:s0", True)


def test_relocate_tells_repeated_sentences_apart():
    # "Yes." is b1, b3 and b4. One block more in front: b4 is now the second
    # one, and both the same-id and the nearest-id rule would pick it.
    old = [["One."], ["Yes."], ["Two."], ["Yes."], ["Yes."], ["Three."], ["Four."]]
    new = [["New."], *old[:5], ["Three, reworded."], ["Four."]]
    for before, after in (("b1:s0", "b2:s0"), ("b3:s0", "b4:s0"), ("b4:s0", "b5:s0")):
        assert svc.relocate(_sents(old), _sents(new), before) == (after, True)


def test_relocate_lands_near_a_sentence_that_is_gone():
    old = [[f"Paragraph {i}."] for i in range(10)]
    # Gone: the one that followed it. Gone at the very end: the last one left.
    assert svc.relocate(_sents(old), _sents([["New."], *old[:5], *old[6:]]), "b5:s0") == ("b6:s0", False)
    assert svc.relocate(_sents(old), _sents(old[:7]), "b9:s0") == ("b6:s0", False)
    # Not the other "Yes." far away.
    old[5] = ["Yes."]
    old[0] = ["Yes."]
    assert svc.relocate(_sents(old), _sents([*old[:5], *old[6:]]), "b5:s0") == ("b5:s0", False)


def test_relocate_reworded_sentence_restarts_it():
    old = [[S[0]], [S[1]], [S[2]]]
    new = [["New."], [S[0]], ["Also new here.", "Nobody had seen that ship arrive."], [S[2]]]
    assert svc.relocate(_sents(old), _sents(new), "b1:s0") == ("b2:s1", False)


def test_relocate_unknown_id_or_empty_text():
    assert svc.relocate(_sents([["A."]]), _sents([["A."]]), "b9:s9") is None
    assert svc.relocate(_sents([["A."]]), [], "b0:s0") is None


async def test_a_time_no_calendar_has_is_refused(client):
    for value in ("9999-12-31T23:59:59-14:00", "0001-01-01T00:00:00+14:00"):
        assert (await client.get("/api/bookmarks", params={"updated_since": value})).status_code in (400, 422)
        assert (await client.get("/api/words", params={"updated_since": value})).status_code == 422
