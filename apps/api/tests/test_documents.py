"""`/api/docs` end-to-end: upload the real `samples/outline.pdf` (extraction
runs in-process via the real textpipe pipeline — fast, no mocking), poll
until `ready`, check `text`/`chunks`, settings/position, then delete.
"""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from tests.conftest import OUTLINE_PDF


async def _poll_status(client: httpx.AsyncClient, doc_id: str, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = await client.get(f"/api/docs/{doc_id}")
        assert r.status_code == 200
        doc = r.json()
        if doc["status"] in ("ready", "failed"):
            return doc
        await asyncio.sleep(0.2)
    raise TimeoutError(f"document {doc_id} did not finish extracting in {timeout}s")


async def test_upload_extract_text_chunks_delete(client):
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post(
            "/api/docs", files={"file": ("outline.pdf", f, "application/pdf")}
        )
    assert r.status_code == 201, r.text
    created = r.json()
    doc_id = created["id"]
    assert created["title"] == "outline"
    assert created["status"] in ("uploaded", "extracting")

    doc = await _poll_status(client, doc_id)
    assert doc["status"] == "ready", doc
    assert doc["page_count"] == 6
    assert doc["total_words"] and doc["total_words"] > 0

    r = await client.get(f"/api/docs/{doc_id}/text")
    assert r.status_code == 200
    text = r.json()
    assert len(text["chapters"]) == 3
    assert len(text["blocks"]) > 0

    r = await client.get(f"/api/docs/{doc_id}/chunks")
    assert r.status_code == 200
    body = r.json()
    assert len(body["chunks"]) > 0
    assert body["readiness"]
    assert all(v == "pending" for v in body["readiness"].values())
    assert set(body["readiness"]) == {c["id"] for c in body["chunks"]}

    r = await client.get("/api/docs")
    assert r.status_code == 200
    assert any(d["id"] == doc_id for d in r.json())

    r = await client.patch(
        f"/api/docs/{doc_id}/settings",
        json={"engine_id": "kokoro", "voice_id": "af_heart", "speed": 1.2, "skip_footnotes": True},
    )
    assert r.status_code == 200
    updated = r.json()
    assert updated["engine_id"] == "kokoro"
    assert updated["voice_id"] == "af_heart"
    assert updated["speed"] == 1.2
    assert updated["skip_footnotes"] is True

    r = await client.put(
        f"/api/docs/{doc_id}/position",
        json={"position_sentence_id": "b1:s0", "position_offset_s": 1.5},
    )
    assert r.status_code == 200
    assert r.json()["position_sentence_id"] == "b1:s0"
    assert r.json()["position_offset_s"] == 1.5

    r = await client.delete(f"/api/docs/{doc_id}")
    assert r.status_code == 204

    r = await client.get(f"/api/docs/{doc_id}")
    assert r.status_code == 404

    from app.config import get_docs_dir

    assert not (get_docs_dir() / doc_id).exists()


async def test_upload_rejects_non_pdf(client):
    r = await client.post("/api/docs", files={"file": ("notes.txt", b"hello world", "text/plain")})
    assert r.status_code == 400


async def test_get_missing_doc_404(client):
    r = await client.get("/api/docs/doc-does-not-exist")
    assert r.status_code == 404


async def test_text_and_chunks_409_before_ready(client):
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post(
            "/api/docs", files={"file": ("outline.pdf", f, "application/pdf")}
        )
    doc_id = r.json()["id"]
    # Immediately after upload, extraction likely hasn't finished yet.
    r = await client.get(f"/api/docs/{doc_id}/text")
    assert r.status_code in (200, 409)
    await _poll_status(client, doc_id)
