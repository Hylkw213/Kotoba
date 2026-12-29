"""The "Read next" list: adding, its order, and what finishing a book does."""

from __future__ import annotations

import pytest

from tests.dbwrite import write
from tests.test_collections import add_doc


@pytest.fixture
async def books(client):
    for d in ("a", "bb", "ccc"):
        await add_doc(client, d)
        await client.put(f"/api/read-next/items/{d}")
    return client


async def ids(client):
    return (await client.get("/api/read-next")).json()["document_ids"]


async def test_add_move_reorder_remove(books):
    assert await ids(books) == ["a", "bb", "ccc"]
    assert (await books.put("/api/read-next/items/ccc?position=0")).json()["document_ids"] == ["ccc", "a", "bb"]
    assert (await books.put("/api/read-next/items/ccc?position=1")).json()["document_ids"] == ["a", "ccc", "bb"]
    assert (await books.put("/api/read-next/items/a?position=99")).json()["document_ids"] == ["ccc", "bb", "a"]
    r = await books.put("/api/read-next/order", json={"ids": ["a", "bb", "ccc"]})
    assert r.json()["document_ids"] == ["a", "bb", "ccc"]
    assert (await books.delete("/api/read-next/items/bb")).json()["document_ids"] == ["a", "ccc"]
    assert (await books.delete("/api/read-next/items/bb")).status_code == 200
    assert (await books.put("/api/read-next/items/nope")).status_code == 404
    assert (await books.put("/api/read-next/items/a?position=-1")).status_code == 422


async def test_a_finished_book_drops_out_and_comes_back_in_its_place(books):
    await books.patch("/api/docs/bb/settings", json={"finished": True})
    assert await ids(books) == ["a", "ccc"]
    # Moving the others around leaves its place alone.
    await books.put("/api/read-next/order", json={"ids": ["ccc", "a"]})
    await books.patch("/api/docs/bb/settings", json={"finished": False})
    assert await ids(books) == ["ccc", "bb", "a"]


async def test_reaching_the_end_drops_it_out(books):
    await write(books.app.state.db, "UPDATE documents SET reading_progress = 1.0 WHERE id = 'a'")
    assert await ids(books) == ["bb", "ccc"]
    await write(books.app.state.db, "UPDATE documents SET finished_at = '2999-01-01T00:00:00+00:00' WHERE id = 'bb'")
    assert await ids(books) == ["ccc"]


async def test_a_finished_book_can_be_added_to_read_again(books):
    db = books.app.state.db
    await books.patch("/api/docs/a/settings", json={"finished": True})
    await write(db, "UPDATE documents SET reading_progress = 1.0, last_active_at = '2020-01-01T00:00:00+00:00' WHERE id = 'a'")
    assert (await books.put("/api/read-next/items/a?position=0")).json()["document_ids"] == ["a", "bb", "ccc"]
    # Its end reached once more.
    await write(db, "UPDATE documents SET last_active_at = '2999-01-01T00:00:00+00:00' WHERE id = 'a'")
    assert await ids(books) == ["bb", "ccc"]


async def test_marking_a_book_to_read_again_as_finished(books):
    db = books.app.state.db
    await write(db, "UPDATE documents SET reading_progress = 1.0, last_active_at = NULL WHERE id = 'a'")
    await books.put("/api/read-next/items/a")
    await write(db, "UPDATE documents SET reading_progress = 0.4 WHERE id = 'a'")
    assert await ids(books) == ["bb", "ccc", "a"]
    await books.patch("/api/docs/a/settings", json={"finished": True})
    assert await ids(books) == ["bb", "ccc"]


async def test_trash_and_restore(books):
    await books.delete("/api/docs/a")
    assert await ids(books) == ["bb", "ccc"]
    await books.post("/api/docs/a/restore")
    assert await ids(books) == ["a", "bb", "ccc"]


async def test_a_book_read_to_its_end_can_be_marked_as_unfinished(books):
    await write(books.app.state.db, "UPDATE documents SET reading_progress = 1 WHERE id = 'a'")
    doc = (await books.patch("/api/docs/a/settings", json={"finished": False})).json()
    assert doc["finished"] is False
    assert doc["reading_progress"] < 0.99
