"""Covers, titles and authors of new books come before their text
(`services/import_preview.py`)."""

from __future__ import annotations

import asyncio
import os

import pytest

from app.services import import_preview, extraction_pool, source_files
from app.services.events import GLOBAL_TOPIC
from tests.conftest import OUTLINE_PDF
from tests.dbwrite import write


async def _upload(client, name="outline.pdf") -> str:
    r = await client.post("/api/docs", files={"file": (name, OUTLINE_PDF.read_bytes(), "application/pdf")})
    assert r.status_code in (200, 201, 202), r.text
    return r.json()["id"]


async def _until(check, timeout=30.0):
    async with asyncio.timeout(timeout):
        while not (found := await check()):
            await asyncio.sleep(0.05)
    return found


async def test_a_waiting_book_already_has_its_cover(client, monkeypatch):
    no_slots = extraction_pool._Slots(0)
    monkeypatch.setattr(extraction_pool, "get_slots", lambda: no_slots)
    sub = await client.app.state.bus.subscribe(GLOBAL_TOPIC)
    doc_id = await _upload(client)

    async def previewed():
        while not sub.queue.empty():
            if sub.queue.get_nowait() == ("doc.preview", {"doc_id": doc_id}):
                return True

    await _until(previewed)
    doc = (await client.get(f"/api/docs/{doc_id}")).json()
    assert doc["status"] == "uploaded"
    assert doc["has_cover"] is True

    no_slots.release()

    async def ready():
        d = (await client.get(f"/api/docs/{doc_id}")).json()
        return d if d["status"] == "ready" else None

    # Made once: a new version would make every client load it again.
    assert (await _until(ready))["cover_version"] == doc["cover_version"]


async def _row(db, doc_id, **values):
    values = {"title": "file name", "filename": "x.epub", "status": "uploaded", "created_at": "2026-01-01", **values}
    cols = ", ".join(values)
    await write(
        db,
        f"INSERT INTO documents (id, {cols}) VALUES (?, {', '.join('?' * len(values))})", (doc_id, *values.values())
    )


@pytest.mark.parametrize(
    ("values", "title", "author"),
    [
        ({}, "Real Title", "An Author"),
        ({"title": "Mine", "title_override": "Mine"}, "Mine", "An Author"),
        ({"status": "ready", "title": "From the text"}, "From the text", None),  # came too late
    ],
)
async def test_title_and_author(client, monkeypatch, tmp_path, values, title, author):
    async def read(source, doc_dir):
        return {"title": "Real Title", "author": "An Author", "series": None, "series_index": None}

    monkeypatch.setattr(import_preview, "_read", read)
    db = client.app.state.db
    await _row(db, "d1", **values)
    await import_preview.run(db, client.app.state.bus, "d1", tmp_path, tmp_path / "x.epub")
    doc = (await client.get("/api/docs/d1")).json()
    assert (doc["title"], doc["author"]) == (title, author)


def _die(source, doc_dir):
    os._exit(1)


async def test_a_file_that_crashes_the_process_costs_only_itself(client, monkeypatch, tmp_path):
    import_preview.close()
    db, bus = client.app.state.db, client.app.state.bus
    for doc_id in ("bad", "good"):
        await _row(db, doc_id)
    good_dir = tmp_path / "good"
    good_dir.mkdir()
    with monkeypatch.context() as m:
        m.setattr(import_preview, "_read_in_worker", _die)
        bad = asyncio.create_task(import_preview.run(db, bus, "bad", tmp_path, OUTLINE_PDF))
        await _until(lambda: asyncio.sleep(0, import_preview._pool is not None))
    good = asyncio.create_task(import_preview.run(db, bus, "good", good_dir, OUTLINE_PDF))
    await asyncio.gather(bad, good)
    assert list(good_dir.glob("cover.*"))


@pytest.mark.parametrize(
    ("filename", "title"),
    [
        (
            "The Lost City of the Monkey God_ A True Story -- Preston, Douglas -- 2017 -- Grand Central -- 0f2b.epub",
            "The Lost City of the Monkey God: A True Story",
        ),
        ("The Triathlete's Training Bible - Joe Friel (12).epub", "The Triathlete's Training Bible - Joe Friel (12)"),
        ("Surely You_re Joking -- one dash pair.pdf", "Surely You_re Joking -- one dash pair"),
        ("The Author_s Cut.pdf", "The Author's Cut"),
        ("my_notes_s.pdf", "my_notes_s"),
        (" -- a -- b.pdf", " -- a -- b"),
        ("new\nline.txt", "new line"),
        ("a\ttab and \r\n more.txt", "a tab and more"),
        (".pdf", ".pdf"),
    ],
)
def test_title_from_filename(filename, title):
    assert source_files.title_from_filename(filename) == title
