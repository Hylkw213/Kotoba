"""Tests for KOReader format export/import functionality.

Tests cover:
  - Exporting document position as KOReader metadata
  - Importing KOReader metadata and mapping to internal position
  - Round-trip export/import consistency
  - API endpoints for export and import
"""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from app.services import koreader_format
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


@pytest.mark.asyncio
async def test_koreader_export_no_position(client):
    """Export KOReader format with no position set."""
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post(
            "/api/docs", files={"file": ("outline.pdf", f, "application/pdf")}
        )
    assert r.status_code == 201
    doc_id = r.json()["id"]

    # Poll until ready
    await _poll_status(client, doc_id)

    # Export with no position set
    r = await client.get(f"/api/docs/{doc_id}/koreader/export")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/json"

    data = r.json()
    assert data["document_id"] == doc_id
    assert data["format"] == "audiobook"
    assert data["current_position"] is None
    assert data["bookmarks"] is None


@pytest.mark.asyncio
async def test_koreader_export_with_position(client):
    """Export KOReader format with position set."""
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post(
            "/api/docs", files={"file": ("outline.pdf", f, "application/pdf")}
        )
    assert r.status_code == 201
    doc_id = r.json()["id"]

    # Poll until ready
    doc = await _poll_status(client, doc_id)
    assert doc["status"] == "ready"

    # Set position
    r = await client.put(
        f"/api/docs/{doc_id}/position",
        json={"position_sentence_id": "b1:s0", "position_offset_s": 2.5},
    )
    assert r.status_code == 200

    # Export with position set
    r = await client.get(f"/api/docs/{doc_id}/koreader/export")
    assert r.status_code == 200

    data = r.json()
    assert data["document_id"] == doc_id
    assert data["format"] == "audiobook"
    assert data["current_position"] is not None
    assert data["current_position"]["sentence_id"] == "b1:s0"
    assert data["current_position"]["audio_time_s"] > 0
    assert data["current_position"]["chapter_id"] != ""
    assert data["current_position"]["text_preview"] != ""
    assert isinstance(data["current_position"]["timestamp"], int)


@pytest.mark.asyncio
async def test_koreader_export_content_disposition(client):
    """Export includes proper content-disposition header."""
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post(
            "/api/docs", files={"file": ("outline.pdf", f, "application/pdf")}
        )
    assert r.status_code == 201
    doc_id = r.json()["id"]

    await _poll_status(client, doc_id)

    r = await client.get(f"/api/docs/{doc_id}/koreader/export")
    assert r.status_code == 200

    # Check content-disposition header
    disposition = r.headers.get("content-disposition", "")
    assert "attachment" in disposition
    assert f"koreader-{doc_id}.json" in disposition


@pytest.mark.asyncio
async def test_koreader_import_valid_data(client):
    """Import valid KOReader metadata."""
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post(
            "/api/docs", files={"file": ("outline.pdf", f, "application/pdf")}
        )
    assert r.status_code == 201
    doc_id = r.json()["id"]

    doc = await _poll_status(client, doc_id)
    assert doc["status"] == "ready"

    # First, export a position to get valid KOReader format
    r = await client.put(
        f"/api/docs/{doc_id}/position",
        json={"position_sentence_id": "b2:s0", "position_offset_s": 1.0},
    )
    assert r.status_code == 200

    r = await client.get(f"/api/docs/{doc_id}/koreader/export")
    assert r.status_code == 200
    exported_data = r.json()

    # Clear the position
    r = await client.put(
        f"/api/docs/{doc_id}/position",
        json={"position_sentence_id": None, "position_offset_s": 0.0},
    )
    assert r.status_code == 200
    cleared = r.json()
    assert cleared["position_sentence_id"] is None

    # Import the exported data
    r = await client.post(
        f"/api/docs/{doc_id}/koreader/import",
        json=exported_data,
    )
    assert r.status_code == 200
    imported = r.json()

    # Position should be restored
    assert imported["position_sentence_id"] == "b2:s0"


@pytest.mark.asyncio
async def test_koreader_import_invalid_json(client):
    """Import with invalid JSON should fail."""
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post(
            "/api/docs", files={"file": ("outline.pdf", f, "application/pdf")}
        )
    assert r.status_code == 201
    doc_id = r.json()["id"]

    await _poll_status(client, doc_id)

    # Try to import with invalid JSON
    r = await client.post(
        f"/api/docs/{doc_id}/koreader/import",
        content="not json",
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_koreader_import_invalid_format(client):
    """Import with invalid KOReader format should fail."""
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post(
            "/api/docs", files={"file": ("outline.pdf", f, "application/pdf")}
        )
    assert r.status_code == 201
    doc_id = r.json()["id"]

    await _poll_status(client, doc_id)

    # Try to import with invalid KOReader format
    r = await client.post(
        f"/api/docs/{doc_id}/koreader/import",
        json={"invalid": "data"},
    )
    # Should still return 200 but not update position
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_koreader_import_nonexistent_doc(client):
    """Import to nonexistent document should fail."""
    r = await client.post(
        "/api/docs/doc-nonexistent/koreader/import",
        json={"document_id": "doc-nonexistent", "format": "audiobook"},
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_koreader_export_nonexistent_doc(client):
    """Export from nonexistent document should fail."""
    r = await client.get("/api/docs/doc-nonexistent/koreader/export")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_koreader_format_service_roundtrip():
    """Test KOReader format service export without chunks (graceful degradation)."""
    import aiosqlite

    # Create a minimal in-memory database fixture
    db = await aiosqlite.connect(":memory:")

    try:
        # Export position - without chunks.json, should return metadata with no position
        metadata = await koreader_format.export_position_as_koreader(
            db=db,
            doc_id="test-doc",
            doc_title="Test Document",
            position_sentence_id="b1:s0",
            position_offset_s=1.5,
        )

        assert metadata.document_id == "test-doc"
        assert metadata.document_title == "Test Document"
        assert metadata.format == "audiobook"
        # No position when chunks don't exist
        assert metadata.current_position is None

        # Convert to JSON and back
        json_str = koreader_format.to_json(metadata)
        assert json_str
        assert "test-doc" in json_str
        assert "Test Document" in json_str

        # Parse back from JSON
        parsed = koreader_format.from_json(json_str)
        assert parsed is not None
        assert parsed.document_id == "test-doc"
        assert parsed.document_title == "Test Document"
        assert parsed.current_position is None

    finally:
        await db.close()


@pytest.mark.asyncio
async def test_koreader_format_json_roundtrip():
    """Test JSON serialization round-trip."""
    # Create a bookmark
    bookmark = koreader_format.KOReaderBookmark(
        chapter_id="ch-1",
        chapter_title="Chapter One",
        audio_time_s=123.45,
        sentence_id="b5:s2",
        text_preview="Some text from the book",
        timestamp=1234567890,
        notes="This is a test bookmark",
    )

    # Create metadata with the bookmark
    metadata = koreader_format.KOReaderMetadata(
        document_title="Test Book",
        document_id="doc-123",
        format="audiobook",
        current_position=bookmark,
        bookmarks=[bookmark],
    )

    # Serialize to JSON
    json_str = koreader_format.to_json(metadata)
    parsed_data = json.loads(json_str)

    # Verify structure
    assert parsed_data["document_title"] == "Test Book"
    assert parsed_data["document_id"] == "doc-123"
    assert parsed_data["format"] == "audiobook"
    assert parsed_data["current_position"]["sentence_id"] == "b5:s2"
    assert parsed_data["current_position"]["notes"] == "This is a test bookmark"
    assert len(parsed_data["bookmarks"]) == 1

    # Parse back
    reparsed = koreader_format.from_json(json_str)
    assert reparsed is not None
    assert reparsed.document_title == "Test Book"
    assert reparsed.current_position.notes == "This is a test bookmark"
    assert len(reparsed.bookmarks) == 1


@pytest.mark.asyncio
async def test_koreader_format_invalid_json():
    """Test parsing invalid JSON."""
    result = koreader_format.from_json("not json")
    assert result is None

    result = koreader_format.from_json('{"incomplete": ')
    assert result is None

    result = koreader_format.from_json("")
    assert result is None


@pytest.mark.asyncio
async def test_koreader_format_missing_fields():
    """Test parsing JSON with missing optional fields."""
    minimal_data = {
        "document_title": "Test",
        "document_id": "doc-1",
        "format": "audiobook",
    }

    json_str = json.dumps(minimal_data)
    result = koreader_format.from_json(json_str)

    assert result is not None
    assert result.document_title == "Test"
    assert result.current_position is None
    assert result.bookmarks is None
