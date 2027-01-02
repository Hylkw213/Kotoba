"""`/api/docs` end-to-end: upload the real `samples/outline.pdf` (extraction
runs in-process via the real textpipe pipeline — fast, no mocking), poll
until `ready`, check `text`/`chunks`, settings/position, then delete.
"""

from __future__ import annotations

import asyncio
import time

import httpx

from tests.conftest import OUTLINE_PDF, PAPER_PDF
from tests.dbwrite import write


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

    # Soft delete: the doc disappears from every normal lookup, but its
    # data isn't actually gone yet -- see test_delete_is_soft_and_
    # restorable / test_trash.py for the full recycle-bin lifecycle.
    from app.config import get_docs_dir

    assert (get_docs_dir() / doc_id).exists()


async def test_upload_rejects_non_pdf(client):
    r = await client.post("/api/docs", files={"file": ("notes.rtf", b"{}", "application/rtf")})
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


async def test_delete_is_soft_and_restorable(client):
    """DELETE /api/docs/{id} is a soft delete: the directory and DB row
    stick around (real removal is `app/services/trash.py`'s purge job's
    job, see test_trash.py), the doc disappears from `GET /api/docs` but
    shows up in `GET /api/docs/trash`, and `POST .../restore` undoes it."""
    from app.config import get_docs_dir

    with OUTLINE_PDF.open("rb") as f:
        r = await client.post(
            "/api/docs", files={"file": ("outline.pdf", f, "application/pdf")}
        )
    assert r.status_code == 201
    doc_id = r.json()["id"]

    await _poll_status(client, doc_id)

    doc_dir = get_docs_dir() / doc_id
    assert doc_dir.exists(), "document directory should exist before delete"

    r = await client.delete(f"/api/docs/{doc_id}")
    assert r.status_code == 204
    assert doc_id in client._transport.app.state.scheduler._deleted_docs

    assert doc_dir.exists(), "soft delete must not remove the directory"

    r = await client.get(f"/api/docs/{doc_id}")
    assert r.status_code == 404

    r = await client.get("/api/docs")
    assert all(d["id"] != doc_id for d in r.json())

    r = await client.get("/api/docs/trash")
    assert r.status_code == 200
    trashed = next(d for d in r.json() if d["id"] == doc_id)
    assert trashed["deleted_at"] is not None

    r = await client.post(f"/api/docs/{doc_id}/restore")
    assert r.status_code == 200
    assert r.json()["deleted_at"] is None
    # Restore must lift the scheduler's stop mark, else every job is discarded.
    assert doc_id not in client._transport.app.state.scheduler._deleted_docs

    r = await client.get(f"/api/docs/{doc_id}")
    assert r.status_code == 200

    r = await client.get("/api/docs/trash")
    assert all(d["id"] != doc_id for d in r.json())


def _drain(sub) -> list[tuple[str, dict]]:
    events = []
    while not sub.queue.empty():
        events.append(sub.queue.get_nowait())
    return events


async def test_delete_and_restore_publish_on_the_global_topic(client):
    """A delete or restore from any client (the phone, through the desktop
    proxy) reaches every other one, so the desktop drops or re-adds the
    card and stops the book if it is playing it (#264)."""
    from app.services.events import GLOBAL_TOPIC

    db = client.app.state.db
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-gone', 't', 't.pdf', 'ready', '2024-01-01T00:00:00Z')",
    )
    sub = await client.app.state.bus.subscribe(GLOBAL_TOPIC)

    assert (await client.delete("/api/docs/doc-gone")).status_code == 204
    assert ("doc.deleted", {"doc_id": "doc-gone"}) in _drain(sub)

    assert (await client.post("/api/docs/doc-gone/restore")).status_code == 200
    assert ("doc.restored", {"doc_id": "doc-gone"}) in _drain(sub)

    # A failed restore (not in the trash) tells nobody anything.
    assert (await client.post("/api/docs/doc-gone/restore")).status_code == 400
    assert not [e for e in _drain(sub) if e[0].startswith("doc.")]


async def test_deleting_a_listen_only_book_publishes_doc_deleted(client):
    """An ephemeral book is purged at once instead of trashed: it is gone
    from the other clients' libraries just the same."""
    from app.services.events import GLOBAL_TOPIC

    db = client.app.state.db
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at, ephemeral) "
        "VALUES ('doc-eph', 't', 't.pdf', 'ready', '2024-01-01T00:00:00Z', 1)",
    )
    sub = await client.app.state.bus.subscribe(GLOBAL_TOPIC)

    assert (await client.delete("/api/docs/doc-eph")).status_code == 204
    assert ("doc.deleted", {"doc_id": "doc-eph"}) in _drain(sub)
    assert (await client.get("/api/docs/trash")).json() == []


async def test_restore_404s_for_unknown_doc_and_400s_for_non_deleted(client):
    r = await client.post("/api/docs/doc-does-not-exist/restore")
    assert r.status_code == 404

    with OUTLINE_PDF.open("rb") as f:
        r = await client.post(
            "/api/docs", files={"file": ("outline.pdf", f, "application/pdf")}
        )
    doc_id = r.json()["id"]

    r = await client.post(f"/api/docs/{doc_id}/restore")
    assert r.status_code == 400


async def test_title_is_updated_from_pdf_metadata_after_extraction(client):
    """documents.title starts out as the filename stem ("outline"); once
    extraction finishes it should be replaced by the PDF's own title, from
    textpipe's text.json (see extraction.resolve_title)."""
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post(
            "/api/docs", files={"file": ("outline.pdf", f, "application/pdf")}
        )
    doc_id = r.json()["id"]
    assert r.json()["title"] == "outline"

    doc = await _poll_status(client, doc_id)
    assert doc["status"] == "ready", doc
    assert doc["title"] == "The Annex Diaries (sample outline PDF)"

    # the library list reflects the updated title too, not just the single-doc fetch
    r = await client.get("/api/docs")
    listed = next(d for d in r.json() if d["id"] == doc_id)
    assert listed["title"] == "The Annex Diaries (sample outline PDF)"


async def test_title_falls_back_to_first_heading_when_pdf_has_no_title_metadata(client):
    """samples/paper.pdf carries no PDF /Title metadata at all; textpipe's
    pipeline falls back to the first heading box that looks like a real
    title rather than leaving the filename
    stem "paper" -- see textpipe.pipeline._guess_title."""
    with PAPER_PDF.open("rb") as f:
        r = await client.post(
            "/api/docs", files={"file": ("paper.pdf", f, "application/pdf")}
        )
    doc_id = r.json()["id"]
    assert r.json()["title"] == "paper"

    doc = await _poll_status(client, doc_id, timeout=120.0)
    assert doc["status"] == "ready", doc
    assert doc["title"] == (
        "Knowledge-Infused LLM-Powered Conversational Health Agent: A Case Study for Diabetes Patients"
    )


async def test_backfill_titles_updates_existing_ready_docs(client, data_dir):
    """The startup backfill (app.main's lifespan -> startup_repairs.backfill_titles)
    retroactively fixes docs extracted before documents.title tracked the
    PDF's own title: a `ready` doc whose title still equals its filename
    stem gets it re-derived from its already-written text.json, with no
    re-extraction needed. Second call is a no-op (idempotent)."""
    import json

    from app.services.startup_repairs import backfill_titles

    db = client.app.state.db
    doc_dir = data_dir / "docs" / "doc-legacy"
    doc_dir.mkdir(parents=True)
    (doc_dir / "text.json").write_text(
        json.dumps({"title": "A Real Extracted Title", "page_count": 1, "chapters": [], "blocks": []})
    )
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-legacy', 'legacy', 'legacy.pdf', 'ready', '2024-01-01T00:00:00Z')"
    )

    updated = await backfill_titles(db, data_dir / "docs")
    assert updated == 1

    r = await client.get("/api/docs/doc-legacy")
    assert r.json()["title"] == "A Real Extracted Title"

    # idempotent: running it again touches nothing
    updated_again = await backfill_titles(db, data_dir / "docs")
    assert updated_again == 0


async def test_backfill_keeps_and_restores_titles_typed_by_the_user(client, data_dir):
    """Naming files after their books makes the filename equal the edited
    title, which the backfill took for a book without a real title."""
    import json

    from app.services.startup_repairs import backfill_titles

    db = client.app.state.db
    for doc_id, title, filename in (
        ("doc-kept", "Typed", "Typed.epub"),
        ("doc-lost", "Original", "Original.epub"),
        ("doc-pdf", "Typed", "Typed.pdf"),
    ):
        doc_dir = data_dir / "docs" / doc_id
        doc_dir.mkdir(parents=True)
        (doc_dir / "text.json").write_text(json.dumps({"title": "Original"}))
        await write(
            db,
            "INSERT INTO documents (id, title, title_override, filename, status, created_at) "
            "VALUES (?, ?, 'Typed', ?, 'ready', '2024-01-01T00:00:00Z')",
            (doc_id, title, filename),
        )

    assert await backfill_titles(db, data_dir / "docs") == 1
    assert {d["title"] for d in (await client.get("/api/docs")).json()} == {"Typed"}
    assert await backfill_titles(db, data_dir / "docs") == 0


async def test_upload_blank_pdf_fails_with_friendly_message(client):
    """A PDF with no readable text (blank pages, or image-only pages OCR
    couldn't read) used to land `status=ready` with 0 chunks, hanging the
    UI forever. It must instead fail with a clear, actionable message."""
    import io

    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.showPage()  # one empty page
    c.save()
    blank_pdf_bytes = buf.getvalue()

    r = await client.post(
        "/api/docs", files={"file": ("blank.pdf", blank_pdf_bytes, "application/pdf")}
    )
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]

    result = await _poll_status(client, doc_id)
    assert result["status"] == "failed", result
    assert "no readable text" in result["error"].lower()


async def test_upload_encrypted_pdf_fails_with_friendly_message(client, tmp_path):
    """An encrypted/password-protected PDF fails deep inside pdfium with
    the raw message "Failed to load document (PDFium: Incorrect password
    error)."; that must be mapped to something a user can act on."""
    import io

    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 720, "Secret content")
    c.showPage()
    c.save()
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(buf.getvalue())))
    writer.encrypt(user_password="secret", owner_password="secret", algorithm="AES-256")
    encrypted_path = tmp_path / "encrypted.pdf"
    with encrypted_path.open("wb") as f:
        writer.write(f)

    with encrypted_path.open("rb") as f:
        r = await client.post(
            "/api/docs", files={"file": ("encrypted.pdf", f, "application/pdf")}
        )
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]

    result = await _poll_status(client, doc_id)
    assert result["status"] == "failed", result
    assert "password-protected" in result["error"].lower()


def test_friendly_error_maps_password_errors_and_passes_others_through():
    from app.services.extraction import _friendly_error

    friendly = "This PDF is password-protected — remove the password and upload again"
    # pypdfium2 (the current PDF backend)
    assert (
        _friendly_error("PdfiumError: Failed to load document (PDFium: Incorrect password error).")
        == friendly
    )
    # PyMuPDF's wording, from before the switch
    assert _friendly_error("RuntimeError: cannot initialize - document still encrypted") == friendly
    assert _friendly_error("ValueError: something else") == "ValueError: something else"


def test_friendly_error_explains_ocr_that_cannot_run():
    from app.services.extraction import _friendly_error

    assert "Tesseract, which is not installed" in _friendly_error("tesseract is not installed")
    assert "language data" in _friendly_error("tesseract exited 1: Failed loading language 'eng'")


async def test_skip_front_matter_defaults_true_and_is_patchable(client):
    """Front matter (metadata blocks: copyright page, bylines/affiliations,
    dedication...) is skipped by default for new documents -- unlike the
    other skip_* toggles, which all default off. See schema.sql."""
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]
    assert r.json()["skip_front_matter"] is True
    assert r.json()["skip_captions"] is False
    assert r.json()["skip_footnotes"] is False
    assert r.json()["skip_tables"] is False

    r = await client.get(f"/api/docs/{doc_id}")
    assert r.json()["skip_front_matter"] is True

    r = await client.patch(f"/api/docs/{doc_id}/settings", json={"skip_front_matter": False})
    assert r.status_code == 200, r.text
    assert r.json()["skip_front_matter"] is False

    r = await client.get(f"/api/docs/{doc_id}")
    assert r.json()["skip_front_matter"] is False

    r = await client.patch(f"/api/docs/{doc_id}/settings", json={"skip_front_matter": True})
    assert r.status_code == 200, r.text
    assert r.json()["skip_front_matter"] is True


async def test_patch_settings_rejects_speed_out_of_range(client):
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    doc_id = r.json()["id"]

    r = await client.patch(f"/api/docs/{doc_id}/settings", json={"speed": 9})
    assert r.status_code == 422, r.text

    r = await client.patch(f"/api/docs/{doc_id}/settings", json={"speed": 0.05})
    assert r.status_code == 422, r.text

    # the full 0.5-3.5 range is accepted
    r = await client.patch(f"/api/docs/{doc_id}/settings", json={"speed": 0.5})
    assert r.status_code == 200, r.text
    assert r.json()["speed"] == 0.5

    r = await client.patch(f"/api/docs/{doc_id}/settings", json={"speed": 3.0})
    assert r.status_code == 200, r.text
    assert r.json()["speed"] == 3.0

    r = await client.patch(f"/api/docs/{doc_id}/settings", json={"speed": 3.5})
    assert r.status_code == 200, r.text
    assert r.json()["speed"] == 3.5

    r = await client.patch(f"/api/docs/{doc_id}/settings", json={"speed": 3.55})
    assert r.status_code == 422, r.text


async def test_patch_settings_rounds_speed_to_0_05(client):
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    doc_id = r.json()["id"]

    r = await client.patch(f"/api/docs/{doc_id}/settings", json={"speed": 1.23})
    assert r.status_code == 200, r.text
    assert r.json()["speed"] == 1.25


async def _upload_and_configure(client) -> tuple[str, str]:
    """Uploads outline.pdf, waits for it to be ready, sets engine/voice/
    speed/skip settings, and returns (doc_id, a real sentence id from its
    current chunks) -- shared setup for the reextract tests below."""
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    doc_id = r.json()["id"]
    await _poll_status(client, doc_id)

    r = await client.patch(
        f"/api/docs/{doc_id}/settings",
        json={"engine_id": "kokoro", "voice_id": "af_heart", "speed": 1.3, "skip_footnotes": True},
    )
    assert r.status_code == 200, r.text

    r = await client.get(f"/api/docs/{doc_id}/chunks")
    assert r.status_code == 200
    sentence_id = r.json()["chunks"][0]["sentence_ids"][0]
    return doc_id, sentence_id


async def test_reextract_ready_doc_ends_ready_with_settings_and_position_preserved(client):
    doc_id, sentence_id = await _upload_and_configure(client)

    r = await client.put(
        f"/api/docs/{doc_id}/position",
        json={"position_sentence_id": sentence_id, "position_offset_s": 2.5},
    )
    assert r.status_code == 200, r.text

    r = await client.post(f"/api/docs/{doc_id}/reextract")
    assert r.status_code == 202, r.text
    # The router flips status -> 'extracting' synchronously before the
    # background task even starts, so this response already reflects it.
    assert r.json()["status"] == "extracting"

    doc = await _poll_status(client, doc_id, timeout=120.0)
    assert doc["status"] == "ready", doc
    # engine/voice/speed/skip settings are untouched by re-extraction.
    assert doc["engine_id"] == "kokoro"
    assert doc["voice_id"] == "af_heart"
    assert doc["speed"] == 1.3
    assert doc["skip_footnotes"] is True
    # outline.pdf re-extracted against the same textpipe pipeline produces
    # the same block/sentence numbering, so the saved position survives.
    assert doc["position_sentence_id"] == sentence_id
    assert doc["position_offset_s"] == 2.5

    r = await client.get(f"/api/docs/{doc_id}/text")
    assert r.status_code == 200
    assert len(r.json()["blocks"]) > 0


async def test_reextract_clears_position_that_no_longer_resolves(client):
    doc_id, _sentence_id = await _upload_and_configure(client)

    r = await client.put(
        f"/api/docs/{doc_id}/position",
        json={"position_sentence_id": "b999:s999", "position_offset_s": 4.0},
    )
    assert r.status_code == 200, r.text
    assert r.json()["position_sentence_id"] == "b999:s999"

    r = await client.post(f"/api/docs/{doc_id}/reextract")
    assert r.status_code == 202, r.text

    doc = await _poll_status(client, doc_id, timeout=120.0)
    assert doc["status"] == "ready", doc
    assert doc["position_sentence_id"] is None
    assert doc["position_offset_s"] == 0.0


async def test_reextract_moves_the_position_with_its_sentence(client, data_dir):
    """The stored text is made to look like an older extraction with one
    block fewer in front; the position, saved on that text, must name the
    same sentence afterwards (#107)."""
    import json

    from app.services import audio_store, chunk_store

    doc_id, _ = await _upload_and_configure(client)
    doc_dir = data_dir / "docs" / doc_id
    text = json.loads((doc_dir / "text.json").read_text())
    real_ids = [b["id"] for b in text["blocks"]]
    target = text["blocks"][3]["sentences"][0]["id"]

    # Older extraction: block 1 wasn't there, so everything after it is one lower.
    del text["blocks"][1]
    chunks = [c for c in json.loads((doc_dir / "chunks.json").read_text()) if c["block_id"] != real_ids[1]]
    rename = {b["id"]: real_ids[i] for i, b in enumerate(text["blocks"])}
    for b in text["blocks"]:
        b["id"] = rename[b["id"]]
        for s in b["sentences"]:
            s["id"] = f"{b['id']}:{s['id'].split(':')[1]}"
    for c in chunks:
        c["block_id"] = rename[c["block_id"]]
        c["sentence_ids"] = [f"{c['block_id']}:{sid.split(':')[1]}" for sid in c["sentence_ids"]]
    for i, c in enumerate(chunks):  # chunk ids count on through the book
        c["id"] = f"chunk-{i:05d}"
    (doc_dir / "text.json").write_text(json.dumps(text))
    (doc_dir / "chunks.json").write_text(json.dumps(chunks))
    chunk_store.invalidate_dir(doc_dir)
    saved = text["blocks"][2]["sentences"][0]["id"]
    assert saved != target
    audio = audio_store.chunk_audio_dir(doc_id, "kokoro", "af_heart", 1.0)
    audio.mkdir(parents=True)
    for c in chunks:
        (audio / f"{c['id']}.opus").write_text(c["text_hash"])
        (audio / f"{c['id']}.json").write_text(json.dumps({"chunk_id": c["id"], "text_hash": c["text_hash"]}))

    r = await client.put(
        f"/api/docs/{doc_id}/position", json={"position_sentence_id": saved, "position_offset_s": 2.5}
    )
    assert r.status_code == 200, r.text
    progress = r.json()["reading_progress"]
    assert (await client.post(f"/api/docs/{doc_id}/reextract")).status_code == 202
    doc = await _poll_status(client, doc_id, timeout=120.0)
    assert doc["status"] == "ready", doc
    assert doc["position_sentence_id"] == target
    assert doc["position_offset_s"] == 2.5
    assert doc["reading_progress"] >= progress > 0

    # The audio moved along too (#98): only the block that is new has none.
    new_chunks = (await client.get(f"/api/docs/{doc_id}/chunks")).json()["chunks"]
    hashes = {c["text_hash"] for c in chunks}
    for c in new_chunks:
        ready = audio_store.status(c, doc_id, "kokoro", "af_heart", 1.0) == "ready"
        assert ready == (c["text_hash"] in hashes)
        if ready:
            assert (audio / f"{c['id']}.opus").read_text() == c["text_hash"]
    assert len(new_chunks) > len(chunks) > 1


async def test_reextract_while_already_extracting_returns_409(client):
    doc_id, _sentence_id = await _upload_and_configure(client)

    r1 = await client.post(f"/api/docs/{doc_id}/reextract")
    assert r1.status_code == 202, r1.text

    # The first call already flipped status -> 'extracting' synchronously
    # (before its own background extraction even started), so this second
    # call deterministically sees it, regardless of how fast the real
    # pipeline finishes.
    r2 = await client.post(f"/api/docs/{doc_id}/reextract")
    assert r2.status_code == 409, r2.text

    await _poll_status(client, doc_id, timeout=120.0)


async def test_reextract_unknown_doc_404s(client):
    r = await client.post("/api/docs/doc-does-not-exist/reextract")
    assert r.status_code == 404


async def test_reextract_preserves_cached_audio_for_unchanged_chunk_text(client):
    """Re-extracting the identical source PDF reproduces identical chunk
    text/hashes, so `audio_store.status()` (keyed by `text_hash`, not
    chunk id) should keep reporting cached audio as ready across a
    reextract -- proving the scheduler cache invalidation the router does
    (`stop_document`/`resume_document`) doesn't itself delete anything on
    disk."""
    import json

    from app.services import audio_store

    doc_id, _sentence_id = await _upload_and_configure(client)

    r = await client.get(f"/api/docs/{doc_id}/chunks")
    chunk = r.json()["chunks"][0]

    # Write the sidecar directly (bypassing ffmpeg/a real engine) -- only
    # `audio_store.status()`'s text_hash check matters for this test.
    # Non-1.0 speed files only exist as legacy ffmpeg atempo derivations
    # now, and `status()` treats a non-base-speed sidecar with no `derived_from == "1.0"` marker as a
    # stale native-speed leftover -- so a hand-written sidecar at 1.3 must
    # carry that marker too, or it's (correctly) reported as not ready.
    d = audio_store.chunk_audio_dir(doc_id, "kokoro", "af_heart", 1.3)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{chunk['id']}.opus").write_bytes(b"fake-opus")
    (d / f"{chunk['id']}.json").write_text(
        json.dumps(
            {
                "chunk_id": chunk["id"],
                "engine_id": "kokoro",
                "voice_id": "af_heart",
                "speed": 1.3,
                "duration_s": 1.0,
                "timing_source": "none",
                "words": [],
                "text_hash": chunk["text_hash"],
                "degraded": False,
                "meta": {"degraded": False},
                "derived_from": "1.0",
            }
        ),
        encoding="utf-8",
    )
    assert audio_store.status(chunk, doc_id, "kokoro", "af_heart", 1.3) == "ready"

    r = await client.post(f"/api/docs/{doc_id}/reextract")
    assert r.status_code == 202, r.text
    doc = await _poll_status(client, doc_id, timeout=120.0)
    assert doc["status"] == "ready", doc

    r = await client.get(f"/api/docs/{doc_id}/chunks")
    new_chunks = r.json()["chunks"]
    new_chunk = next(c for c in new_chunks if c["id"] == chunk["id"])
    # Identical source PDF -> identical text -> identical text_hash -> the
    # cached opus/json pair is still reported ready (not evicted).
    assert new_chunk["text_hash"] == chunk["text_hash"]
    assert audio_store.status(new_chunk, doc_id, "kokoro", "af_heart", 1.3) == "ready"


async def test_chunks_readiness_is_base_speed_whatever_the_doc_speed(client):
    """The player fetches 1.0 audio and applies the doc's speed itself, and
    the scheduler only produces 1.0 -- so `/chunks` readiness for a doc set
    to 1.3x must report the 1.0 files, not a 1.3 variant nothing makes."""
    import json

    from app.services import audio_store

    doc_id, _sentence_id = await _upload_and_configure(client)  # speed 1.3

    r = await client.get(f"/api/docs/{doc_id}/chunks")
    chunk = r.json()["chunks"][0]
    d = audio_store.chunk_audio_dir(doc_id, "kokoro", "af_heart", 1.0)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{chunk['id']}.opus").write_bytes(b"fake-opus")
    (d / f"{chunk['id']}.json").write_text(
        json.dumps({"chunk_id": chunk["id"], "speed": 1.0, "text_hash": chunk["text_hash"]}),
        encoding="utf-8",
    )

    r = await client.get(f"/api/docs/{doc_id}/chunks")
    assert r.json()["readiness"][chunk["id"]] == "ready"


async def test_pdf_figures_extracted_as_images_and_served(client, data_dir):
    """samples/paper.pdf (a CC BY 4.0 arXiv paper) has several figures
    -- the PDF backend's "picture" boxes, extracted as real `kind: "image"`
    blocks (see textpipe.pipeline._finalize_images / pdf_heuristic.py's
    `_attach_image`). Covers the whole
    chain: extraction writes `data/docs/<id>/images/*`, `/text` carries
    `image_path` pointing at those files, and `GET .../images/<name>`
    actually serves the bytes with long-cache headers."""
    with PAPER_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("paper.pdf", f, "application/pdf")})
    doc_id = r.json()["id"]
    doc = await _poll_status(client, doc_id, timeout=120.0)
    assert doc["status"] == "ready", doc

    r = await client.get(f"/api/docs/{doc_id}/text")
    blocks = r.json()["blocks"]
    image_blocks = [b for b in blocks if b["kind"] == "image"]
    assert len(image_blocks) > 0
    for b in image_blocks:
        assert b["skippable"] is True
        assert b["text"] == ""
        assert b["image_path"]

    images_dir = data_dir / "docs" / doc_id / "images"
    on_disk = {p.name for p in images_dir.glob("*")}
    assert on_disk  # something was actually written
    for b in image_blocks:
        assert b["image_path"].split("/")[-1] in on_disk

    name = image_blocks[0]["image_path"].split("/")[-1]
    r = await client.get(f"/api/docs/{doc_id}/images/{name}")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/")
    assert "immutable" in r.headers["cache-control"]
    assert len(r.content) > 0

    r = await client.get(f"/api/docs/{doc_id}/images/does-not-exist.png")
    assert r.status_code == 404

    r = await client.get(f"/api/docs/{doc_id}/images/..%2F..%2Fsource.pdf")
    assert r.status_code in (400, 404)

    r = await client.get(f"/api/docs/{doc_id}/images/%00")
    assert r.status_code == 400


async def test_reextract_clears_stale_images_directory(client, data_dir):
    """A re-extraction must not leave behind image files the new
    extraction no longer references -- `_run_pipeline_in_worker` removes
    them once the new text is there (see services/extraction.py).
    Simulated here by dropping in a fake stray file before reextracting a
    plain PDF with no figures at all (outline.pdf) and confirming it's
    gone afterward."""
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    doc_id = r.json()["id"]
    doc = await _poll_status(client, doc_id)
    assert doc["status"] == "ready", doc

    images_dir = data_dir / "docs" / doc_id / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    stray = images_dir / "stale0123456789ab.png"
    stray.write_bytes(b"stale")
    assert stray.exists()

    r = await client.post(f"/api/docs/{doc_id}/reextract")
    assert r.status_code == 202, r.text
    doc = await _poll_status(client, doc_id, timeout=60.0)
    assert doc["status"] == "ready", doc

    assert not stray.exists()


async def test_startup_requeues_interrupted_extractions(client, data_dir):
    """A doc left `extracting` (or `uploaded`) by a previous process --
    e.g. the api restarted mid-library-import -- is re-run through the
    normal extraction path on the next startup instead of sitting at
    "extracting" forever; one with no stored source becomes `failed`."""
    from app.config import get_docs_dir
    from app.services.documents import requeue_interrupted_extractions

    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    doc_id = r.json()["id"]
    doc = await _poll_status(client, doc_id)
    assert doc["status"] == "ready"

    # Simulate the previous process dying mid-way: status stuck, no task.
    db = client.app.state.db
    await write(db, "UPDATE documents SET status = 'extracting', page_count = NULL WHERE id = ?", (doc_id,))
    (get_docs_dir() / "doc-orphan").mkdir()
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-orphan', 'orphan', 'orphan.pdf', 'uploaded', '2026-01-01T00:00:00Z')"
    )

    assert await requeue_interrupted_extractions(client.app) == 1

    doc = await _poll_status(client, doc_id)
    assert doc["status"] == "ready"
    assert doc["page_count"] == 6

    r = await client.get("/api/docs/doc-orphan")
    assert r.json()["status"] == "failed"
    assert "interrupted" in r.json()["error"]


async def test_upload_sniffs_magic_bytes_415(client):
    r = await client.post("/api/docs", files={"file": ("a.pdf", b"GIF89a not a pdf", "application/pdf")})
    assert r.status_code == 415
    # Named as one format, starting as another: read as what it is (#204).
    r = await client.post("/api/docs", files={"file": ("a.epub", b"%PDF-1.4 hi", "application/epub+zip")})
    assert r.status_code == 201
    assert r.json()["format"] == "pdf"


async def test_upload_size_cap_413_and_partial_removed(client, monkeypatch):
    from app.config import get_docs_dir

    monkeypatch.setenv("KOTOBA_MAX_UPLOAD_BYTES", "1000")
    r = await client.post("/api/docs", files={"file": ("a.pdf", b"%PDF-1.4\n" + b"x" * 5000, "application/pdf")})
    assert r.status_code == 413
    # Only the upload's own doc dir matters: a startup job (audio_store's
    # sidecar compaction) may drop its marker file into the docs dir as soon
    # as the upload creates it.
    docs = get_docs_dir()
    assert not docs.exists() or not any(p.name.startswith("doc-") for p in docs.iterdir())


async def test_upload_pdf_with_tiny_first_chunk(client, monkeypatch):
    from app.routers import documents

    monkeypatch.setattr(documents, "UPLOAD_CHUNK_BYTES", 2)
    from tests.conftest import OUTLINE_PDF

    data = OUTLINE_PDF.read_bytes()
    r = await client.post("/api/docs", files={"file": ("t.pdf", data, "application/pdf")})
    assert r.status_code == 201, r.text
    r = await client.post("/api/docs", files={"file": ("t.pdf", b"%P", "application/pdf")})
    assert r.status_code == 415


async def test_chunks_carry_skipped_flag(client):
    """`skipped` follows the doc's skip_* toggles and the global
    skip_credits setting, for blocks marked `skippable` only."""
    import json

    from app.config import get_docs_dir

    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    doc_id = r.json()["id"]
    await _poll_status(client, doc_id)
    chunks = (await client.get(f"/api/docs/{doc_id}/chunks")).json()["chunks"]
    assert all(c["skipped"] is False for c in chunks)

    text_path = get_docs_dir() / doc_id / "text.json"
    text = json.loads(text_path.read_text(encoding="utf-8"))
    by_id = {b["id"]: b for b in text["blocks"]}
    first, second = chunks[0]["block_id"], chunks[-1]["block_id"]
    assert first != second
    by_id[first].update(kind="metadata", skippable=True)
    by_id[second].update(kind="footnote", skippable=True)
    text_path.write_text(json.dumps(text), encoding="utf-8")

    got = {c["block_id"]: c["skipped"] for c in (await client.get(f"/api/docs/{doc_id}/chunks")).json()["chunks"]}
    assert got[first] is True  # skip_front_matter defaults on
    assert got[second] is False  # skip_footnotes defaults off

    await client.patch(f"/api/docs/{doc_id}/settings", json={"skip_footnotes": True})
    got = {c["block_id"]: c["skipped"] for c in (await client.get(f"/api/docs/{doc_id}/chunks")).json()["chunks"]}
    assert got[second] is True

    by_id[second].update(kind="reference")
    text_path.write_text(json.dumps(text), encoding="utf-8")
    got = {c["block_id"]: c["skipped"] for c in (await client.get(f"/api/docs/{doc_id}/chunks")).json()["chunks"]}
    assert got[second] is True  # skip_references defaults on
    r = await client.patch(f"/api/docs/{doc_id}/settings", json={"skip_references": False})
    assert r.json()["skip_references"] is False
    got = {c["block_id"]: c["skipped"] for c in (await client.get(f"/api/docs/{doc_id}/chunks")).json()["chunks"]}
    assert got[second] is False


async def test_put_position_publishes_doc_position_on_global_topic(client):
    from app.services.events import GLOBAL_TOPIC

    db = client.app.state.db
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-pos', 't', 't.pdf', 'ready', '2024-01-01T00:00:00Z')"
    )
    sub = await client.app.state.bus.subscribe(GLOBAL_TOPIC)

    r = await client.put(
        "/api/docs/doc-pos/position",
        json={"position_sentence_id": "b1:s0", "position_offset_s": 1.5},
    )
    assert r.status_code == 200

    events = []
    while not sub.queue.empty():
        events.append(sub.queue.get_nowait())
    name, data = next(e for e in events if e[0] == "doc.position")
    assert data["doc_id"] == "doc-pos"
    assert data["position_sentence_id"] == "b1:s0"
    assert data["position_offset_s"] == 1.5
    assert data["reading_progress"] == r.json()["reading_progress"]
    assert data["finished"] is False
    assert data["last_active_at"] == r.json()["last_active_at"]


async def test_put_position_reaches_the_phone_stream_with_its_device(client):
    """#246: the phone's Continue card follows the computer's place, and a
    phone can tell its own pushes (proxied with X-Kotoba-Device-Id) apart."""
    from app.routers.phone import REMOTE_TOPIC

    db = client.app.state.db
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-rp', 't', 't.pdf', 'ready', '2024-01-01T00:00:00Z')"
    )
    sub = await client.app.state.bus.subscribe(REMOTE_TOPIC)

    body = {"position_sentence_id": "b1:s0", "position_offset_s": 0.0}
    assert (await client.put("/api/docs/doc-rp/position", json=body)).status_code == 200
    assert (
        await client.put("/api/docs/doc-rp/position", json=body, headers={"x-kotoba-device-id": "phone-1"})
    ).status_code == 200

    events = []
    while not sub.queue.empty():
        events.append(sub.queue.get_nowait())
    got = [(name, d["doc_id"], d["device_id"]) for name, d in events]
    assert got == [("doc.position", "doc-rp", None), ("doc.position", "doc-rp", "phone-1")]
    assert "reading_progress" in events[0][1]


def test_upload_names_are_read_the_same_on_every_os():
    # Windows' Path would read "a:b.pdf" as drive "a:" + "b.pdf".
    from app.services.source_files import filename_name

    assert filename_name("a:b.pdf").stem == "a:b"
    assert filename_name("..\\..\\evil.pdf").stem == "evil"
    assert filename_name("dir/sub/My Book.epub").suffix == ".epub"
    assert filename_name("O'Brien Łódź.pdf").stem == "O'Brien Łódź"


async def _upload(client, path, name: str, **params) -> httpx.Response:
    return await client.post(
        "/api/docs", params=params, files={"file": (name, path.read_bytes(), "application/octet-stream")}
    )


async def test_upload_keeps_a_double_quote_in_the_file_name(client):
    body = (
        b'--b\r\nContent-Disposition: form-data; name="file"; filename="The %22Best%22 100%25.txt"\r\n'
        b"Content-Type: text/plain\r\n\r\nA short book.\r\n--b--\r\n"
    )
    res = await client.post("/api/docs", content=body, headers={"content-type": "multipart/form-data; boundary=b"})
    assert res.status_code == 201
    assert res.json()["filename"] == 'The "Best" 100%25.txt'
    doc = await _poll_status(client, res.json()["id"])
    assert doc["title"] == 'The "Best" 100%25'


async def test_upload_reads_a_line_break_in_the_file_name_as_a_space(client):
    body = (
        b'--b\r\nContent-Disposition: form-data; name="file"; filename="The%0ABest%0D%0ABook.txt"\r\n'
        b"Content-Type: text/plain\r\n\r\nA short book.\r\n--b--\r\n"
    )
    res = await client.post("/api/docs", content=body, headers={"content-type": "multipart/form-data; boundary=b"})
    assert res.json()["filename"] == "The Best Book.txt"
    doc = await _poll_status(client, res.json()["id"])
    assert doc["title"] == "The Best Book"


async def test_upload_reuse_returns_the_book_made_from_the_same_file(client, data_dir):
    """"Open with > Kotoba" (#93): the same file again is the same book,
    whatever it's called now; other uploads still add a copy."""
    first = (await _upload(client, OUTLINE_PDF, "outline.pdf", reuse=True)).json()
    other = await _upload(client, PAPER_PDF, "outline.pdf", reuse=True)
    assert other.status_code == 201

    again = await _upload(client, OUTLINE_PDF, "renamed 本.pdf", reuse=True)
    assert again.status_code == 200
    assert again.json()["id"] == first["id"]

    copy = await _upload(client, OUTLINE_PDF, "outline.pdf")
    assert copy.status_code == 201
    ids = {first["id"], other.json()["id"], copy.json()["id"]}
    assert len(ids) == 3
    assert {d["id"] for d in (await client.get("/api/docs")).json()} == ids
    # The compared upload leaves nothing behind.
    assert {p.name for p in (data_dir / "docs").iterdir() if p.is_dir()} == ids
    for doc_id in ids:
        await _poll_status(client, doc_id)


async def test_upload_reuse_at_the_same_moment_is_one_book(client):
    answers = await asyncio.gather(*(_upload(client, OUTLINE_PDF, "outline.pdf", reuse=True, once=i % 2 == 0) for i in range(6)))
    assert sorted(a.status_code for a in answers) == [200] * 5 + [201]
    assert len({a.json()["id"] for a in answers}) == 1
    doc = (await client.get("/api/docs")).json()
    assert len(doc) == 1
    assert doc[0]["ephemeral"] is False  # some of them added it
    await _poll_status(client, doc[0]["id"])


async def test_upload_reuse_reads_a_file_that_failed_before_again(client):
    first = (await _upload(client, OUTLINE_PDF, "outline.pdf", reuse=True)).json()
    await _poll_status(client, first["id"])
    await write(client.app.state.db, "UPDATE documents SET status = 'failed' WHERE id = ?", (first["id"],))
    again = await _upload(client, OUTLINE_PDF, "outline.pdf", reuse=True)
    assert again.status_code == 201
    assert again.json()["id"] != first["id"]
    await _poll_status(client, again.json()["id"])


async def test_upload_reuse_ignores_books_in_the_trash(client):
    first = (await _upload(client, OUTLINE_PDF, "outline.pdf", reuse=True)).json()
    await _poll_status(client, first["id"])
    assert (await client.delete(f"/api/docs/{first['id']}")).status_code in (200, 204)
    again = await _upload(client, OUTLINE_PDF, "outline.pdf", reuse=True)
    assert again.status_code == 201
    assert again.json()["id"] != first["id"]
    await _poll_status(client, again.json()["id"])


async def test_the_last_sentence_that_is_read_is_the_end_of_the_book(client):
    """Not the last one of the references, which are left out; and a short
    book's last chunk starts long before 99%."""
    with PAPER_PDF.open("rb") as f:
        doc_id = (await client.post("/api/docs", files={"file": ("paper.pdf", f, "application/pdf")})).json()["id"]
    await _poll_status(client, doc_id)
    blocks = [b for b in (await client.get(f"/api/docs/{doc_id}/text")).json()["blocks"] if b["sentences"]]
    assert blocks[-1]["kind"] == "reference"
    everything = blocks[-1]["sentences"][-1]["id"]
    kinds = {"caption": "skip_captions", "footnote": "skip_footnotes", "metadata": "skip_front_matter", "table": "skip_tables", "reference": "skip_references"}
    await client.patch(f"/api/docs/{doc_id}/settings", json=dict.fromkeys(kinds.values(), True))
    read = [b for b in blocks if not (b["skippable"] and b["kind"] in {*kinds, "credit"})]

    async def progress(sentence_id: str) -> float:
        r = await client.put(f"/api/docs/{doc_id}/position", json={"position_sentence_id": sentence_id, "position_offset_s": 0})
        return r.json()["reading_progress"]

    assert await progress(read[-1]["sentences"][-1]["id"]) == 1
    assert 0 < await progress(read[-2]["sentences"][-1]["id"]) < 0.99
    assert await progress(blocks[-3]["sentences"][0]["id"]) == 1  # somewhere in the references
    await client.patch(f"/api/docs/{doc_id}/settings", json={"skip_references": False})
    assert await progress(read[-1]["sentences"][-1]["id"]) < 0.99
    assert await progress(everything) == 1


async def test_quick_position_saves_are_stored_and_announced_in_order(client, monkeypatch):
    """The first of two takes longer to work out: it must not land last, nor
    be announced with the place of the second."""
    from app.services import reading_progress
    from app.services.events import GLOBAL_TOPIC

    await write(
        client.app.state.db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-quick', 't', 't.pdf', 'ready', '2024-01-01T00:00:00Z')",
    )
    monkeypatch.setattr(reading_progress, "fraction_for_sentence", lambda _dir, _sid: 0.5)

    def slow(_dir, sentence_id, _kinds):
        time.sleep(0.3 if sentence_id == "b1:s0" else 0)
        return False

    monkeypatch.setattr(reading_progress, "is_last_read", slow)
    sub = await client.app.state.bus.subscribe(GLOBAL_TOPIC)

    async def save(sentence_id):
        body = {"position_sentence_id": sentence_id, "position_offset_s": 0}
        return await client.put("/api/docs/doc-quick/position", json=body)

    first = asyncio.create_task(save("b1:s0"))
    await asyncio.sleep(0.1)
    second = await save("b1:s1")
    assert (await first).json()["position_sentence_id"] == "b1:s0"
    assert second.json()["position_sentence_id"] == "b1:s1"
    assert (await client.get("/api/docs/doc-quick")).json()["position_sentence_id"] == "b1:s1"
    told = []
    while not sub.queue.empty():
        event, data = sub.queue.get_nowait()
        if event == "doc.position":
            told.append(data["position_sentence_id"])
    assert told == ["b1:s0", "b1:s1"]


async def test_a_place_sent_late_only_counts_when_nothing_is_newer(client):
    await write(
        client.app.state.db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-late', 't', 't.pdf', 'ready', '2024-01-01T00:00:00Z')",
    )

    async def save(sentence_id, **more):
        body = {"position_sentence_id": sentence_id, "position_offset_s": 0, **more}
        r = await client.put("/api/docs/doc-late/position", json=body)
        assert r.status_code == 200, r.text
        return r.json()

    first = await save("b1:s0", age_s=600)
    assert first["position_sentence_id"] == "b1:s0"
    newer = await save("b1:s1", age_s=300)  # picked after it: it counts, as of then
    assert newer["position_sentence_id"] == "b1:s1"
    assert newer["last_active_at"] > first["last_active_at"]
    late = await save("b1:s2", age_s=450)  # picked before that one
    assert late["position_sentence_id"] == "b1:s1"
    assert late["last_active_at"] == newer["last_active_at"]
    assert (await save("b1:s2"))["position_sentence_id"] == "b1:s2"


async def test_places_from_one_phone_count_in_the_order_they_were_read(client):
    """However long each was on its way: a place can sit in a connection that
    stalled, come in seconds later, and then look newer than the next one."""
    await write(
        client.app.state.db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-order', 't', 't.pdf', 'ready', '2024-01-01T00:00:00Z')",
    )

    async def save(sentence_id, device="phone-1", **more):
        headers = {"X-Kotoba-Device-Id": device} if device else {}
        body = {"position_sentence_id": sentence_id, "position_offset_s": 0, **more}
        r = await client.put("/api/docs/doc-order/position", json=body, headers=headers)
        assert r.status_code == 200, r.text
        return r.json()["position_sentence_id"]

    t = 1_800_000_000_000
    assert await save("b1:s0", at_ms=t, age_s=0) == "b1:s0"  # sent 8 s ago, by the phone's clock
    assert await save("b1:s1", at_ms=t + 3000, age_s=5) == "b1:s1"  # read 3 s after it
    assert await save("b1:s0", at_ms=t, age_s=0) == "b1:s1"  # the first one again, held up
    assert await save("b1:s0", at_ms=t - 41_000, age_s=0) == "b1:s1"  # held up for most of a minute
    assert await save("b1:s0", at_ms=t - 1_200_000, age_s=1200) == "b1:s1"  # really read 20 min before
    assert await save("b1:s2", at_ms=t - 240_000, age_s=0) == "b1:s2"  # the clock was set back 4 min
    assert await save("b1:s0", at_ms=t - 3_600_000, age_s=60) == "b1:s2"  # and back more, but old anyway
    assert await save("b1:s2", at_ms=t - 3_600_000, age_s=0) == "b1:s2"
    # Its clock was corrected a little back, and the app started again.
    assert await save("b1:s4", client="start-1", at_ms=t + 60_000, age_s=0) == "b1:s4"
    assert await save("b1:s3", client="start-2", at_ms=t + 30_000, age_s=0) == "b1:s3"
    assert await save("b1:s2", at_ms=t - 3_600_000, age_s=0) == "b1:s2"
    # Another phone, or the computer, goes by how old the place is.
    assert await save("b1:s3", device="phone-2", at_ms=t + 9000, age_s=60) == "b1:s2"
    assert await save("b1:s4", device=None) == "b1:s4"
    # A window's own saves too: the first took 3 s to get here.
    assert await save("b1:s1", device=None, client="w1", at_ms=t) == "b1:s1"
    assert await save("b1:s6", device=None, client="w1", at_ms=t + 1000, age_s=9) == "b1:s6"
    assert await save("b1:s0", device=None, client="w2", at_ms=t + 2000, age_s=9) == "b1:s6"
    assert await save("b1:s4", device=None) == "b1:s4"
    assert await save("b1:s5", at_ms=t + 9000, age_s=60) == "b1:s4"
