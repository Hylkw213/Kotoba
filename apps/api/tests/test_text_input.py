"""Control characters in what people name things, and listening sessions
with impossible times: a 422, never a saved value (#270)."""

from __future__ import annotations

import pytest

from app.text_input import has_control, without_control
from tests.test_stats import add_doc, sess

CONTROL = ["\x00", "\x1b", "\x7f", "\x85"]


@pytest.mark.parametrize("char", CONTROL)
async def test_a_collection_name_with_a_control_character_is_a_422(client, char):
    r = await client.post("/api/collections", json={"name": f"bad{char}"})
    assert r.status_code == 422, r.text
    assert "control characters" in r.json()["detail"][0]["msg"]
    assert (await client.get("/api/collections")).json() == []

    r = await client.post("/api/collections", json={"name": "Fine"})
    cid = r.json()["id"]
    r = await client.patch(f"/api/collections/{cid}", json={"name": f"x{char}"})
    assert r.status_code == 422, r.text
    assert (await client.get("/api/collections")).json()[0]["name"] == "Fine"


@pytest.mark.parametrize(
    ("method", "url", "body"),
    [
        ("PATCH", "/api/docs/nope/details", {"title": "a\x00"}),
        ("PATCH", "/api/docs/nope/details", {"author": "a\x00"}),
        ("PATCH", "/api/docs/nope/details", {"series": "a\x00"}),
        ("POST", "/api/docs/nope/bookmarks", {"sentence_id": "s1", "note": "a\x00"}),
        ("POST", "/api/docs/nope/bookmarks", {"sentence_id": "s1", "quote": "a\x00"}),
        ("POST", "/api/docs/nope/bookmarks", {"sentence_id": "s1", "chapter_title": "a\x00"}),
        ("PATCH", "/api/bookmarks/nope", {"note": "a\x1b"}),
        ("PUT", "/api/phone/now-playing", {"doc_id": "d", "title": "a\x00"}),
        ("PUT", "/api/phone/now-playing", {"doc_id": "d", "chapter_title": "a\x00"}),
        ("PUT", "/api/desktop/now-playing", {"doc_id": "d", "device_name": "a\x00"}),
        ("POST", "/api/engines/nope/voices/blends", {"name": "a\x00", "components": []}),
        ("POST", "/api/engines/nope/voices/designs/takes", {"description": "a voice\x00", "language": "en"}),
    ],
)
async def test_other_names_with_a_control_character_are_a_422(client, method, url, body):
    r = await client.request(method, url, json=body)
    assert r.status_code == 422, r.text
    assert "control characters" in r.text


async def test_a_cloned_voice_name_with_a_control_character_is_a_422(client):
    r = await client.post(
        "/api/engines/nope/voices/clones",
        data={"name": "a\x00", "language": "en"},
        files={"file": ("a.wav", b"RIFF", "audio/wav")},
    )
    assert r.status_code == 422, r.text


async def test_a_note_keeps_its_lines_and_tabs(client):
    assert not has_control("line one\nline two\r\n\tindented")
    assert without_control("ph\x00one\x1b") == "phone"
    r = await client.post("/api/collections", json={"name": "Two\twords"})
    assert r.status_code == 201 and r.json()["name"] == "Two words"


@pytest.mark.parametrize(
    ("started_at", "ended_at", "problem"),
    [
        ("2026-12-01T12:10:00+00:00", "2026-12-01T12:00:00+00:00", "before started_at"),
        ("0001-01-01T00:00:00+00:00", "0001-01-01T00:10:00+00:00", "before 2000"),
        ("9999-12-31T00:00:00+00:00", "9999-12-31T00:10:00+00:00", "future"),
        ("2026-12-01T12:00:00+00:00", "9999-12-31T00:00:00+00:00", "future"),
        # A time zone away from UTC at the edges of datetime: not a 500.
        ("0001-01-01T00:00:00+05:00", "2026-12-01T12:00:00+00:00", "ISO timestamps"),
        ("2026-12-01T12:00:00+00:00", "9999-12-31T23:59:59-05:00", "ISO timestamps"),
    ],
)
async def test_a_session_with_impossible_times_is_a_422(client, started_at, ended_at, problem):
    await add_doc(client)
    body = dict(sess("session-0270"), started_at=started_at, ended_at=ended_at)
    r = await client.post("/api/stats/sessions", json=body)
    assert r.status_code == 422, r.text
    assert problem in r.json()["detail"]
    assert (await client.get("/api/stats")).json()["total_listened_s"] == 0
