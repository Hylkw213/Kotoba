"""A long book opens with its first chapters while the rest of its text is
still being prepared (services/early_text.py, #73)."""

from __future__ import annotations

import asyncio
import io
import threading
import zipfile

import pytest

from app.config import get_docs_dir
from app.services import audio_rematch, early_text
from app.services.events import GLOBAL_TOPIC
from tests.dbwrite import write

P = "The lamp went out at nine, and nobody in the house said a word about it. Then the bell rang twice. "


def _epub(chapters: int = 9) -> bytes:
    names = [f"c{i}.xhtml" for i in range(chapters)]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0"><rootfiles>'
            '<rootfile full-path="c.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        items = "".join(f'<item id="i{n}" href="{n}" media-type="application/xhtml+xml"/>' for n in names)
        refs = "".join(f'<itemref idref="i{n}"/>' for n in names)
        z.writestr(
            "c.opf",
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0"><metadata '
            'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>The Lamp</dc:title>'
            f"<dc:language>en</dc:language></metadata><manifest>{items}</manifest><spine>{refs}</spine></package>",
        )
        for i, n in enumerate(names):
            body = f"<h1>Chapter {i + 1}</h1>" + f"<p>{P * 4}</p>" * 15
            z.writestr(n, f'<html xmlns="http://www.w3.org/1999/xhtml"><body>{body}</body></html>')
    return out.getvalue()


@pytest.fixture
def hold_rest(monkeypatch):
    """Holds the complete text back until `.set()`; the early part goes through."""
    release = threading.Event()
    real = audio_rematch.install

    def install(doc_dir, suffix=audio_rematch.NEW_SUFFIX):
        if suffix == audio_rematch.NEW_SUFFIX:
            assert release.wait(60)
        return real(doc_dir, suffix)

    monkeypatch.setattr(audio_rematch, "install", install)
    yield release
    release.set()


async def _until(client, doc_id, test, timeout=60.0):
    async with asyncio.timeout(timeout):
        while not test(doc := (await client.get(f"/api/docs/{doc_id}")).json()):
            await asyncio.sleep(0.05)
    return doc


async def _open_early(client) -> dict:
    r = await client.post("/api/docs", files={"file": ("lamp.epub", _epub(), "application/epub+zip")})
    assert r.status_code < 300 and r.json()["readable"] is False
    return await _until(client, r.json()["id"], lambda d: d["readable"])


async def test_a_long_book_opens_before_it_is_complete(client, hold_rest):
    sub = await client.app.state.bus.subscribe(GLOBAL_TOPIC)
    doc = await _open_early(client)
    doc_id = doc["id"]
    assert doc["status"] == "extracting" and doc["title"] == "The Lamp" and doc["language"] == "en"
    text = (await client.get(f"/api/docs/{doc_id}/text")).json()
    chunks = (await client.get(f"/api/docs/{doc_id}/chunks")).json()["chunks"]
    assert [c["title"] for c in text["chapters"]] == ["Chapter 1"] and chunks

    # What needs the whole book keeps waiting.
    body = {"engine_id": "kokoro", "voice_id": "af_heart", "format": "m4b"}
    assert (await client.post(f"/api/docs/{doc_id}/exports", json=body)).status_code == 409
    assert (await client.post(f"/api/docs/{doc_id}/reextract")).status_code == 409

    spot = chunks[-1]["sentence_ids"][-1]
    r = await client.put(f"/api/docs/{doc_id}/position", json={"position_sentence_id": spot, "position_offset_s": 1.5})
    assert r.status_code == 200
    early_progress = r.json()["reading_progress"]

    hold_rest.set()
    doc = await _until(client, doc_id, lambda d: d["status"] == "ready")
    assert doc["readable"] and not early_text.is_open(doc_id) and doc["total_words"] > 10_000
    full_text = (await client.get(f"/api/docs/{doc_id}/text")).json()
    full_chunks = (await client.get(f"/api/docs/{doc_id}/chunks")).json()["chunks"]
    assert len(full_text["chapters"]) == 9
    assert full_text["blocks"][: len(text["blocks"])] == text["blocks"]
    assert full_chunks[: len(chunks)] == chunks and len(full_chunks) > len(chunks)
    # The position stays where it was, now as a part of the whole book.
    assert (doc["position_sentence_id"], doc["position_offset_s"]) == (spot, 1.5)
    assert 0 < doc["reading_progress"] < early_progress
    assert not list((get_docs_dir() / doc_id).glob("*.early"))

    names = []
    while not sub.queue.empty():
        names.append(sub.queue.get_nowait())
    order = [n for n in map(str, names) if "extract.readable" in n or "extract.done" in n]
    assert len(order) == 2 and "extract.readable" in order[0]


async def test_a_row_read_before_the_book_opened_does_not_show_it_open(client, hold_rest, monkeypatch):
    """#260: the row was read just before the first chapters were written into
    it, and the book was opened while the request went on."""
    from app.routers import documents as documents_router

    real = documents_router.fetch_doc_row
    stale = {}

    async def fetch_doc_row(db, doc_id, **kw):
        row = await real(db, doc_id, **kw)
        if not stale and row["language_version"] is None:
            async with asyncio.timeout(60):
                while not early_text.is_open(doc_id):
                    await asyncio.sleep(0.01)
            stale["row"] = row
        return row

    monkeypatch.setattr(documents_router, "fetch_doc_row", fetch_doc_row)
    r = await client.post("/api/docs", files={"file": ("lamp.epub", _epub(), "application/epub+zip")})
    doc_id = r.json()["id"]
    doc = (await client.get(f"/api/docs/{doc_id}")).json()
    assert stale and early_text.is_open(doc_id)
    assert doc["readable"] is False and doc["language"] is None
    doc = (await client.get(f"/api/docs/{doc_id}")).json()
    assert doc["readable"] and doc["language"] == "en"


async def test_a_download_is_not_complete_while_text_is_missing(client, hold_rest):
    doc = await _open_early(client)
    doc_id = doc["id"]
    db, scheduler = client.app.state.db, client.app.state.scheduler
    await write(
        db,
        "UPDATE documents SET background_synthesis = 1, engine_id = 'kokoro', voice_id = 'v' WHERE id = ?", (doc_id,)
    )
    for c in (await client.get(f"/api/docs/{doc_id}/chunks")).json()["chunks"]:
        await write(
            db,
            "INSERT OR REPLACE INTO chunk_audio (doc_id, chunk_id, engine_id, voice_id, speed, status) "
            "VALUES (?, ?, 'kokoro', 'v', 1.0, 'ready')",
            (doc_id, c["id"]),
        )
    assert await scheduler.complete_if_finished(doc_id) is False
    hold_rest.set()
    await _until(client, doc_id, lambda d: d["status"] == "ready")
    assert await scheduler.complete_if_finished(doc_id) is False  # the new parts aren't made yet


async def test_deleting_a_book_that_is_open_early(client, hold_rest):
    doc = await _open_early(client)
    assert (await client.delete(f"/api/docs/{doc['id']}")).status_code == 204
    hold_rest.set()
    async with asyncio.timeout(60):
        while early_text.is_open(doc["id"]):
            await asyncio.sleep(0.05)
    assert (await client.get(f"/api/docs/{doc['id']}")).status_code == 404


async def test_a_failure_after_opening_closes_the_book(client, monkeypatch):
    real, opened = audio_rematch.install, threading.Event()

    def install(doc_dir, suffix=audio_rematch.NEW_SUFFIX):
        if suffix == audio_rematch.NEW_SUFFIX:
            assert opened.wait(60)
            raise OSError("No space left on device")
        return real(doc_dir, suffix)

    monkeypatch.setattr(audio_rematch, "install", install)
    doc = await _open_early(client)
    opened.set()
    doc = await _until(client, doc["id"], lambda d: d["status"] == "failed")
    assert doc["readable"] is False and "No space left" in doc["error"]


async def test_an_interrupted_reextraction_keeps_the_whole_text(client):
    """Its old text is complete: the first chapters must not replace it."""
    from app.services.documents import requeue_interrupted_extractions

    doc = await _open_early(client)
    await _until(client, doc["id"], lambda d: d["status"] == "ready")
    db = client.app.state.db
    await write(db, "UPDATE documents SET status = 'extracting' WHERE id = ?", (doc["id"],))
    sub = await client.app.state.bus.subscribe(GLOBAL_TOPIC)
    assert await requeue_interrupted_extractions(client.app) == 1
    await _until(client, doc["id"], lambda d: d["status"] == "ready")
    seen = []
    while not any("extract.done" in s for s in seen):  # sent a moment after the book is ready
        seen.append(str(await asyncio.wait_for(sub.queue.get(), 30)))
    assert not any("extract.readable" in s for s in seen)


async def test_a_quiet_reextraction_that_was_interrupted_leaves_the_book_open(client):
    from app.config import get_docs_dir
    from app.services.documents import requeue_interrupted_extractions
    from app.services.extraction import QUICK_SENTENCES

    doc = await _open_early(client)
    await _until(client, doc["id"], lambda d: d["status"] == "ready")
    (get_docs_dir() / doc["id"] / QUICK_SENTENCES).touch()
    await write(client.app.state.db, "UPDATE documents SET status = 'extracting' WHERE id = ?", (doc["id"],))
    assert await requeue_interrupted_extractions(client.app) == 0
    assert (await client.get(f"/api/docs/{doc['id']}")).json()["status"] == "ready"
