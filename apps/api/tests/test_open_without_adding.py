"""Opening a book without adding it: `once`, and `opened` ("Open with > Kotoba")."""

from __future__ import annotations

from tests.conftest import OUTLINE_PDF


async def _send(client, **params) -> dict:
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", params={"reuse": "true", **params}, files={"file": ("outline.pdf", f, "application/pdf")})
    assert r.status_code in (200, 201, 202), r.text
    return r.json()


async def test_once_only_opens_it_and_adding_it_later_keeps_it(client):
    doc = await _send(client, once="true", library="true")
    assert doc["ephemeral"] is True
    assert (await _send(client, once="true"))["id"] == doc["id"]
    added = await _send(client, library="true")
    assert added["id"] == doc["id"] and added["ephemeral"] is False
    # In the library now: opening it again doesn't undo that.
    assert (await _send(client, once="true"))["ephemeral"] is False


async def test_an_opened_file_is_added_only_when_asked_for(client):
    doc = await _send(client, opened="true", library="true")
    assert doc["ephemeral"] is True
    await client.delete(f"/api/docs/{doc['id']}")
    r = await client.put("/api/settings", json={"add_opened_files": True})
    assert r.json()["add_opened_files"] is True
    again = await _send(client, opened="true", library="true")
    assert again["id"] != doc["id"] and again["ephemeral"] is False
