"""A lone surrogate in a JSON string, and offsets that aren't finite or are
below zero: a 422, never a 500 or a saved value (#262)."""

from __future__ import annotations

import pytest
from fastapi.routing import APIRoute

from app.json_body import StrictJSONRoute
from app.main import _json_safe, app

LONE = "\\ud800"


def _routes(routes):
    for r in routes:
        if hasattr(r, "original_router"):  # an included router
            yield from _routes(r.original_router.routes)
        elif isinstance(r, APIRoute):
            yield r


def test_every_api_route_reads_its_body_strictly():
    routes = [r for r in _routes(app.routes) if r.path.startswith("/api")]
    assert len(routes) > 50
    assert [r.path for r in routes if not isinstance(r, StrictJSONRoute)] == []


async def _send(client, method, url, raw):
    return await client.request(method, url, content=raw, headers={"Content-Type": "application/json"})


@pytest.mark.parametrize(
    ("method", "url", "raw"),
    [
        # valid apart from the surrogate: it used to reach SQLite
        ("POST", "/api/collections", f'{{"name": "bad{LONE}name"}}'),
        ("PUT", "/api/settings", f'{{"default_voice_id": "v{LONE}"}}'),
        # invalid as well: the 422 used to echo the input back and fail
        ("PUT", "/api/engines/-1/pool", f'{{"sockets": "{LONE}"}}'),
        ("POST", "/api/collections", f'{{"name": 5, "x{LONE}": [1, "{LONE}"]}}'),
        # in a key, and nested
        ("PUT", "/api/phone/now-playing", f'{{"meta": {{"{LONE}": 1}}}}'),
        ("PATCH", "/api/docs/nope/details", f'{{"title": "t{LONE}"}}'),
    ],
)
async def test_a_lone_surrogate_is_a_422(client, method, url, raw):
    r = await _send(client, method, url, raw)
    assert r.status_code == 422, r.text
    (error,) = r.json()["detail"]
    assert error["type"] == "json_invalid" and "lone surrogate" in error["ctx"]["error"]


async def test_a_surrogate_pair_is_text(client):
    r = await _send(client, "POST", "/api/collections", '{"name": "Books \\ud83d\\udcda"}')
    assert r.status_code == 201, r.text
    assert r.json()["name"] == "Books \U0001f4da"


def test_the_422_can_always_be_written():
    assert _json_safe({"a\ud800": ["\udfff", 1.0, float("nan")]}) == {"a\ufffd": ["\ufffd", 1.0, "nan"]}


async def _ready_doc(client) -> str:
    from tests.test_documents import OUTLINE_PDF, _poll_status

    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    doc_id = r.json()["id"]
    await _poll_status(client, doc_id)
    return doc_id


@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity", "-5"])
async def test_a_position_offset_must_be_a_finite_number_from_zero(client, raw):
    doc_id = await _ready_doc(client)
    before = (await client.get(f"/api/docs/{doc_id}")).json()["position_offset_s"]
    r = await _send(client, "PUT", f"/api/docs/{doc_id}/position", f'{{"position_offset_s": {raw}}}')
    assert r.status_code == 422, r.text
    assert r.json()["detail"][0]["loc"] == ["body", "position_offset_s"]
    assert (await client.get(f"/api/docs/{doc_id}")).json()["position_offset_s"] == before

    r = await _send(client, "PUT", f"/api/docs/{doc_id}/position", '{"position_offset_s": 0}')
    assert r.status_code == 200


@pytest.mark.parametrize(
    ("method", "url", "field"),
    [
        ("POST", "/api/docs/nope/bookmarks", "offset_s"),
        ("PATCH", "/api/bookmarks/nope", "offset_s"),
        ("PUT", "/api/phone/now-playing", "offset_s"),
        ("PUT", "/api/desktop/now-playing", "offset_s"),
        ("POST", "/api/phone/command", "offset_s"),
        ("POST", "/api/desktop/command", "offset_s"),
    ],
)
async def test_other_offsets_must_be_finite(client, method, url, field):
    body = f'{{"sentence_id": "s1", "action": "seek", "{field}": Infinity}}'
    r = await _send(client, method, url, body)
    assert r.status_code == 422, r.text
    assert ["body", field] in [e["loc"] for e in r.json()["detail"]]
