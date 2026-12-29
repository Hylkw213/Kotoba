"""Collections: CRUD, items, ordering, `collection_ids` on the listing, trash."""

from __future__ import annotations

import asyncio

from tests.dbwrite import write


async def add_doc(client, doc_id):
    db = client.app.state.db
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) VALUES (?,?,?,?,?)",
        (doc_id, doc_id, "f.pdf", "ready", f"2026-01-01T00:00:0{len(doc_id)}"),
    )


async def test_crud_and_membership(client):
    await add_doc(client, "a")
    await add_doc(client, "bb")
    r = await client.post("/api/collections", json={"name": "  Sci   fi "})
    assert r.status_code == 201
    c = r.json()
    assert c["name"] == "Sci fi" and c["book_count"] == 0
    assert (await client.post("/api/collections", json={"name": " "})).status_code == 422
    c2 = (await client.post("/api/collections", json={"name": "Second"})).json()

    assert (await client.put(f"/api/collections/{c['id']}/items/a")).json()["document_ids"] == ["a"]
    r = await client.put(f"/api/collections/{c['id']}/items/bb")
    assert r.json()["document_ids"] == ["a", "bb"]
    # idempotent
    assert (await client.put(f"/api/collections/{c['id']}/items/a")).json()["book_count"] == 2
    assert (await client.put(f"/api/collections/{c['id']}/items/nope")).status_code == 404
    assert (await client.put("/api/collections/nope/items/a")).status_code == 404

    docs = {d["id"]: d for d in (await client.get("/api/docs")).json()}
    assert docs["a"]["collection_ids"] == [c["id"]]

    r = await client.put("/api/collections/order", json={"ids": [c2["id"]]})
    assert [x["id"] for x in r.json()] == [c2["id"], c["id"]]

    r = await client.patch(f"/api/collections/{c['id']}", json={"name": "Renamed"})
    assert r.json()["name"] == "Renamed"
    r = await client.delete(f"/api/collections/{c['id']}/items/a")
    assert r.json()["document_ids"] == ["bb"]

    assert (await client.delete(f"/api/collections/{c['id']}")).status_code == 204
    assert (await client.delete(f"/api/collections/{c['id']}")).status_code == 404
    ids = {d["id"] for d in (await client.get("/api/docs")).json()}
    assert ids == {"a", "bb"}  # books survive
    docs = {d["id"]: d for d in (await client.get("/api/docs")).json()}
    assert docs["bb"]["collection_ids"] == []


async def test_trash_keeps_rows_and_restore_brings_back(client):
    await add_doc(client, "a")
    c = (await client.post("/api/collections", json={"name": "X"})).json()
    await client.put(f"/api/collections/{c['id']}/items/a")
    assert (await client.delete("/api/docs/a")).status_code in (200, 204)
    got = (await client.get("/api/collections")).json()[0]
    assert got["book_count"] == 0 and got["document_ids"] == []
    r = await client.post("/api/docs/a/restore")
    assert r.status_code in (200, 204)
    got = (await client.get("/api/collections")).json()[0]
    assert got["document_ids"] == ["a"]
    docs = (await client.get("/api/docs")).json()
    assert docs[0]["collection_ids"] == [c["id"]]


async def test_books_in_a_collection_get_the_users_order(client):
    for d in ("a", "bb", "ccc", "dddd"):
        await add_doc(client, d)
    c = (await client.post("/api/collections", json={"name": "X"})).json()
    for d in ("a", "bb", "ccc", "dddd"):
        await client.put(f"/api/collections/{c['id']}/items/{d}")

    async def order(*ids):
        r = await client.put(f"/api/collections/{c['id']}/order", json={"ids": list(ids)})
        return r.json()["document_ids"]

    assert await order("dddd", "a", "bb", "ccc") == ["dddd", "a", "bb", "ccc"]
    # Only some of them (a filter hides the rest): the others keep their place.
    assert await order("ccc", "dddd", "nope", "ccc") == ["ccc", "a", "bb", "dddd"]
    # A new one still comes last.
    await add_doc(client, "eeeee")
    r = await client.put(f"/api/collections/{c['id']}/items/eeeee")
    assert r.json()["document_ids"][-1] == "eeeee"
    assert (await client.put("/api/collections/nope/order", json={"ids": []})).status_code == 404


async def test_two_collections_cant_have_one_name(client):
    first = (await client.post("/api/collections", json={"name": "Caf\u00e9 Books"})).json()
    for same in ("caf\u00e9  books", "Cafe\u0301 Books", "CAF\u00c9 BOOKS "):
        r = await client.post("/api/collections", json={"name": same})
        assert r.status_code == 409 and "Caf\u00e9 Books" in r.json()["detail"]
    other = (await client.post("/api/collections", json={"name": "Other"})).json()
    assert (await client.patch(f"/api/collections/{other['id']}", json={"name": "caf\u00e9 books"})).status_code == 409
    # Its own name in another case is fine.
    r = await client.patch(f"/api/collections/{first['id']}", json={"name": "caf\u00e9 books"})
    assert r.status_code == 200 and r.json()["name"] == "caf\u00e9 books"
    assert len((await client.get("/api/collections")).json()) == 2


async def test_of_many_at_once_one_gets_the_name(client):
    answers = await asyncio.gather(*[client.post("/api/collections", json={"name": "Race"}) for _ in range(20)])
    assert sorted(r.status_code for r in answers) == [201] + [409] * 19
