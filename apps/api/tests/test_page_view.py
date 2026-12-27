"""What the reader's page view needs: `GET /api/docs/{id}/source` and
`GET /api/docs/{id}/positions`."""

from __future__ import annotations

from tests.conftest import OUTLINE_PDF, SAMPLES_DIR
from tests.test_documents import _poll_status


async def _import(client, path, media_type: str) -> str:
    with path.open("rb") as f:
        r = await client.post("/api/docs", files={"file": (path.name, f, media_type)})
    assert r.status_code == 201, r.text
    doc = await _poll_status(client, r.json()["id"])
    assert doc["status"] == "ready", doc
    return doc["id"]


async def test_pdf_source_and_positions(client, data_dir, monkeypatch):
    doc_id = await _import(client, OUTLINE_PDF, "application/pdf")
    original = OUTLINE_PDF.read_bytes()

    # compression would lose the length, which the viewer needs
    r = await client.get(f"/api/docs/{doc_id}/source", headers={"accept-encoding": "gzip"})
    assert r.status_code == 200
    assert r.content == original
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-length"] == str(len(original))
    assert r.headers["accept-ranges"] == "bytes"

    r = await client.get(f"/api/docs/{doc_id}/source", headers={"range": "bytes=100-299", "accept-encoding": "gzip"})
    assert r.status_code == 206
    assert r.content == original[100:300]
    assert r.headers["content-range"] == f"bytes 100-299/{len(original)}"
    r = await client.get(f"/api/docs/{doc_id}/source", headers={"range": f"bytes={len(original)}-"})
    assert r.status_code == 416

    text = (await client.get(f"/api/docs/{doc_id}/text")).json()
    found = (await client.get(f"/api/docs/{doc_id}/positions")).json()
    assert len(found["pages"]) == 6
    assert set(found["sentences"]) == {s["id"] for b in text["blocks"] for s in b["sentences"]}

    # imported before positions were kept
    (data_dir / "docs" / doc_id / "positions.json").unlink()
    r = await client.get(f"/api/docs/{doc_id}/positions")
    assert r.status_code == 200
    assert r.json() == {"version": 1, "pages": [], "sentences": {}}
    # ... until its text is extracted again
    assert (await client.post(f"/api/docs/{doc_id}/reextract")).status_code == 202
    assert (await _poll_status(client, doc_id))["status"] == "ready"
    assert (await client.get(f"/api/docs/{doc_id}/positions")).json() == found

    # like every other route
    monkeypatch.setenv("KOTOBA_API_TOKEN", "t" * 32)
    for route in ("source", "positions"):
        assert (await client.get(f"/api/docs/{doc_id}/{route}")).status_code == 401
        headers = {"authorization": f"Bearer {'t' * 32}"}
        assert (await client.get(f"/api/docs/{doc_id}/{route}", headers=headers)).status_code == 200
        assert (await client.get(f"/api/docs/{doc_id}/{route}", headers={**headers, "host": "evil.example"})).status_code == 421


async def test_epub_has_a_source_but_no_positions(client):
    doc_id = await _import(client, SAMPLES_DIR / "outline.epub", "application/epub+zip")
    r = await client.get(f"/api/docs/{doc_id}/source")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/epub+zip"
    assert (await client.get(f"/api/docs/{doc_id}/positions")).json()["sentences"] == {}


async def test_unknown_document(client):
    for route in ("source", "positions"):
        for doc_id in ("nope", "..", "%2e%2e", "..%2fdocs", "%2fetc"):
            assert (await client.get(f"/api/docs/{doc_id}/{route}")).status_code == 404, doc_id


async def test_the_source_of_a_text_file(client):
    r = await client.post("/api/docs", files={"file": ("a.md", b"One sentence.\n", "text/markdown")})
    r = await client.get(f"/api/docs/{r.json()['id']}/source")
    assert r.status_code == 200 and r.content == b"One sentence.\n"
    assert r.headers["content-type"].startswith("text/markdown")
