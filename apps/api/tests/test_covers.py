"""`GET /api/docs/{id}/cover` and the cover-generation/backfill machinery
in `app/services/extraction.py`.

Cover generation runs through the SAME extraction process pool as the main
pipeline (`_extract_cover_in_worker`, dispatched via `loop.run_in_executor
(pool, ...)`, see extraction.py's module docstring) -- a `ProcessPoolExecutor`
forks its workers once, at `extraction_pool.init_pool()` (app startup), so
monkeypatching `textpipe.covers` functions in THIS (test) process cannot
intercept what runs inside an already-forked worker. Rather than fight
that, the "no cover" scenarios here reuse this repo's existing pattern for
sidestepping real extraction entirely (`test_documents_epub.py`'s
`run_extraction`-monkeypatch trick, adapted locally): a doc that reaches
`ready` without ever calling `run_extraction` never gets a cover.* file,
which is exactly the "extracted but coverless" state these tests need --
no need to mock textpipe internals at all. The "real cover" scenarios use
genuine (unmocked) extraction against `samples/outline.pdf`, since a
single-page PNG render is fast and this repo's existing tests already
tolerate real extraction's latency (see `_poll_status` below).
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from app.services import documents as documents_service, extraction_pool, startup_repairs, covers
from app.services import extraction
from app.services.events import GLOBAL_TOPIC
from tests.conftest import OUTLINE_PDF
from tests.dbwrite import write


async def _poll_status(client, doc_id: str, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = await client.get(f"/api/docs/{doc_id}")
        assert r.status_code == 200
        doc = r.json()
        if doc["status"] in ("ready", "failed"):
            return doc
        await asyncio.sleep(0.2)
    raise TimeoutError(f"document {doc_id} did not finish extracting in {timeout}s")


async def _poll_has_cover(client, doc_id: str, timeout: float = 10.0) -> dict:
    """Cover generation runs *after* a document is already marked `ready`
    (see extraction.py's module docstring's "Cover generation" section --
    deliberate, so a slow render never delays playability: `run_extraction`
    commits `status='ready'` and publishes `extract.done` BEFORE awaiting
    the cover-generation executor call). That means `has_cover` can still
    be `False` for a brief window right after `_poll_status` returns
    `ready` -- poll it separately here with its own short timeout rather
    than asserting it immediately, which would race the still-in-flight
    cover generation."""
    deadline = time.monotonic() + timeout
    doc: dict = {}
    while time.monotonic() < deadline:
        r = await client.get(f"/api/docs/{doc_id}")
        assert r.status_code == 200
        doc = r.json()
        if doc["has_cover"]:
            return doc
        await asyncio.sleep(0.1)
    raise TimeoutError(f"document {doc_id} did not get a cover within {timeout}s (last seen: {doc})")


async def _fake_run_extraction_no_cover(*, db, bus, doc_id, doc_dir, source_file_path, opts_dict, engines=None, scheduler=None):
    """Stand-in for `extraction.run_extraction` that flips a doc straight
    to `ready` without ever calling the real pipeline OR the cover-
    generation step -- so the doc ends up `ready` with no `cover.*` file,
    deterministically, regardless of what `textpipe.covers` would actually
    find in `source_file_path` (same idea as `test_documents_epub.py`'s
    `_fake_run_extraction`, kept local here to avoid cross-test-module
    coupling)."""
    doc_dir.mkdir(parents=True, exist_ok=True)
    title = opts_dict.get("fallback_title") or "Untitled"
    (doc_dir / "text.json").write_text(
        json.dumps({"title": title, "page_count": 1, "chapters": [], "blocks": []}), encoding="utf-8"
    )
    (doc_dir / "chunks.json").write_text(json.dumps([]), encoding="utf-8")
    await write(
        db,
        "UPDATE documents SET status = 'ready', title = ?, page_count = ?, total_words = ? WHERE id = ?",
        (title, 1, 2, doc_id),
    )
    await bus.publish(
        f"doc:{doc_id}",
        "extract.done",
        {"doc_id": doc_id, "title": title, "page_count": 1, "chapter_count": 0, "chunk_count": 0, "elapsed_s": 0.0},
    )


@pytest.fixture
def no_cover_extraction(monkeypatch):
    monkeypatch.setattr(documents_service, "run_extraction", _fake_run_extraction_no_cover)


async def _upload_outline(client) -> str:
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ---- GET /api/docs/{id}/cover ---------------------------------------------


async def test_cover_endpoint_404_for_unknown_doc(client):
    r = await client.get("/api/docs/doc-does-not-exist/cover")
    assert r.status_code == 404


async def test_cover_endpoint_404_when_doc_has_no_cover(client, no_cover_extraction):
    doc_id = await _upload_outline(client)
    doc = await _poll_status(client, doc_id)
    assert doc["status"] == "ready", doc
    assert doc["has_cover"] is False

    r = await client.get(f"/api/docs/{doc_id}/cover")
    assert r.status_code == 404


async def test_cover_endpoint_200_with_real_cover_bytes(client):
    """Real (unmocked) extraction against samples/outline.pdf -- cover
    generation piggybacks on the same process-pool call `run_extraction`
    already makes, so by the time the doc is `ready` its cover.png should
    already be written."""
    doc_id = await _upload_outline(client)
    doc = await _poll_status(client, doc_id)
    assert doc["status"] == "ready", doc
    doc = await _poll_has_cover(client, doc_id)
    assert doc["has_cover"] is True

    r = await client.get(f"/api/docs/{doc_id}/cover")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "image/png"
    assert len(r.content) > 0
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"  # real PNG magic bytes


async def test_document_has_cover_field_matches_list_endpoint(client, no_cover_extraction):
    doc_id = await _upload_outline(client)
    await _poll_status(client, doc_id)

    r = await client.get("/api/docs")
    listed = next(d for d in r.json() if d["id"] == doc_id)
    assert listed["has_cover"] is False


async def test_reextract_regenerates_cover_file(client, data_dir):
    doc_id = await _upload_outline(client)
    doc = await _poll_status(client, doc_id)
    doc = await _poll_has_cover(client, doc_id)
    assert doc["has_cover"] is True

    doc_dir = data_dir / "docs" / doc_id
    cover_files = list(doc_dir.glob("cover.*"))
    assert len(cover_files) == 1
    cover_files[0].unlink()  # prove reextract actually regenerates it, not "still there from before"
    assert list(doc_dir.glob("cover.*")) == []

    r = await client.post(f"/api/docs/{doc_id}/reextract")
    assert r.status_code == 202, r.text

    doc = await _poll_status(client, doc_id, timeout=120.0)
    assert doc["status"] == "ready", doc
    doc = await _poll_has_cover(client, doc_id)
    assert doc["has_cover"] is True
    assert len(list(doc_dir.glob("cover.*"))) == 1

    r = await client.get(f"/api/docs/{doc_id}/cover")
    assert r.status_code == 200


# ---- backfill_covers --------------------------------------------------


async def test_backfill_covers_generates_for_legacy_doc_dir(client, data_dir):
    """A doc directory that predates the cover feature (real source.pdf on
    disk, no cover.* file, as if the row/dir were created before this
    feature existed) gets a cover generated by the backfill."""
    import shutil

    db = client.app.state.db
    doc_dir = data_dir / "docs" / "doc-legacy-cover"
    doc_dir.mkdir(parents=True)
    shutil.copyfile(OUTLINE_PDF, doc_dir / "source.pdf")
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-legacy-cover', 'legacy', 'legacy.pdf', 'ready', '2024-01-01T00:00:00Z')"
    )

    assert list(doc_dir.glob("cover.*")) == []

    generated = await startup_repairs.backfill_covers(db, data_dir / "docs")
    assert generated == 1
    assert len(list(doc_dir.glob("cover.*"))) == 1

    r = await client.get("/api/docs/doc-legacy-cover/cover")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"


async def test_backfill_covers_is_idempotent(client, data_dir):
    import shutil

    db = client.app.state.db
    doc_dir = data_dir / "docs" / "doc-legacy-cover-2"
    doc_dir.mkdir(parents=True)
    shutil.copyfile(OUTLINE_PDF, doc_dir / "source.pdf")
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-legacy-cover-2', 'legacy2', 'legacy2.pdf', 'ready', '2024-01-01T00:00:00Z')"
    )

    first = await startup_repairs.backfill_covers(db, data_dir / "docs")
    assert first == 1

    second = await startup_repairs.backfill_covers(db, data_dir / "docs")
    assert second == 0  # already has a cover.* file -- skipped fast, nothing regenerated


async def test_backfill_covers_looks_once_for_a_cover_that_isnt_there(client, data_dir, monkeypatch):
    """Every start would open each of those books again."""
    db = client.app.state.db
    doc_dir = data_dir / "docs" / "doc-plain"
    doc_dir.mkdir(parents=True)
    (doc_dir / "source.txt").write_text("No cover here.")
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-plain', 'x', 'x.txt', 'ready', '2024-01-01T00:00:00Z')"
    )
    looked = []

    async def run(_fn, src, _doc_dir):
        looked.append(src)

    monkeypatch.setattr(startup_repairs.book_checks, "run", run)
    assert await startup_repairs.backfill_covers(db, data_dir / "docs") == 0
    assert await startup_repairs.backfill_covers(db, data_dir / "docs") == 0
    assert len(looked) == 1

    (doc_dir / "source.txt").write_text("Another file now, so it is looked at again.")
    await startup_repairs.backfill_covers(db, data_dir / "docs")
    assert len(looked) == 2


async def test_backfill_covers_skips_doc_with_no_source_file(client, data_dir):
    db = client.app.state.db
    doc_dir = data_dir / "docs" / "doc-no-source"
    doc_dir.mkdir(parents=True)
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-no-source', 'x', 'x.pdf', 'ready', '2024-01-01T00:00:00Z')"
    )

    generated = await startup_repairs.backfill_covers(db, data_dir / "docs")
    assert generated == 0
    assert list(doc_dir.glob("cover.*")) == []


async def test_cover_is_served_for_a_document_in_the_trash(client, data_dir):
    """A soft-deleted document still shows its cover in the Trash view --
    every *other* endpoint treats a trashed doc as gone (404), but the
    thumbnail is exactly what makes the trash readable, and its `cover.*`
    is still on disk. Regression: `GET /api/docs/{id}/cover` went through
    the plain `fetch_doc_row`, so every card in the trash rendered a
    broken image despite reporting `has_cover: true`."""
    db = client.app.state.db
    doc_dir = data_dir / "docs" / "doc-trashed-cover"
    doc_dir.mkdir(parents=True)
    (doc_dir / "cover.jpg").write_bytes(b"\xff\xd8\xff\xe0 not really a jpeg")
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at, deleted_at) "
        "VALUES ('doc-trashed-cover', 'gone', 'gone.pdf', 'ready', "
        "'2024-01-01T00:00:00Z', '2024-02-01T00:00:00Z')"
    )

    trashed = (await client.get("/api/docs/trash")).json()
    assert [d["id"] for d in trashed] == ["doc-trashed-cover"]
    assert trashed[0]["has_cover"] is True

    r = await client.get("/api/docs/doc-trashed-cover/cover")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("image/jpeg")

    # The document itself is still hidden everywhere else.
    assert (await client.get("/api/docs/doc-trashed-cover")).status_code == 404


# ---- `cover.ready` SSE event -------------------------------------------
#
# These exercise `run_extraction`'s real cover-publishing branch (not the
# `no_cover_extraction` bypass above, which replaces `run_extraction`
# entirely and so never reaches it) without paying for a real PDF render:
# `extraction_pool.get_pool` is monkeypatched to return `None`, which makes
# `loop.run_in_executor(pool, ...)` fall back to the default in-process
# thread pool instead of submitting to the real (spawned, separate-
# process) `ProcessPoolExecutor` -- the same reason `_fake_run_extraction_
# no_cover` above exists: a `monkeypatch.setattr` in THIS process can't
# reach code already re-imported fresh inside a spawned worker process,
# but it *can* reach a plain function call made from a thread in this
# same process. That lets `_run_pipeline_in_worker`/
# `_extract_cover_in_worker` -- both looked up by bare (module-global)
# name at call time in `extraction.py` -- be swapped for deterministic
# stubs, isolating the publish-ordering/payload logic under test from
# textpipe's real PDF/EPUB pipeline.


async def _insert_stub_document(db, doc_id: str) -> None:
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES (?, 'stub', 'stub.pdf', 'uploaded', '2024-01-01T00:00:00Z')",
        (doc_id,),
    )


def _fake_pipeline_success(source_file_path, opts_dict, doc_dir, progress_queue, open_early=False):
    """Stand-in for `_run_pipeline_in_worker`: a successful extraction
    with a few chunks (so `run_extraction` doesn't treat it as the
    "no readable text" failure case), writing no files -- nothing after
    it in the success branch needs them for these tests."""
    return {"title": "Stub Title", "page_count": 1, "chapter_count": 1, "chunk_count": 3, "total_words": 10}


def _drain(sub) -> list[tuple[str, dict]]:
    events = []
    while not sub.queue.empty():
        events.append(sub.queue.get_nowait())
    return events


async def test_cover_ready_published_after_extract_done(client, data_dir, monkeypatch):
    """A successful extraction whose cover IS generated publishes
    `cover.ready` with `{"doc_id": ...}` on both the per-doc and global
    topics, strictly after `extract.done` -- see extraction.py's updated
    comment above the cover block for why the ordering matters (the web
    frontend refetches the doc on `extract.done`, which lands before the
    cover file does)."""
    db = client.app.state.db
    bus = client.app.state.bus
    doc_id = "doc-cover-ready-ok"
    doc_dir = data_dir / "docs" / doc_id

    await _insert_stub_document(db, doc_id)

    monkeypatch.setattr(extraction_pool, "get_pool", lambda: None)
    monkeypatch.setattr(extraction, "_run_pipeline_in_worker", _fake_pipeline_success)
    monkeypatch.setattr(covers, "generate_cover_in_worker", lambda src, d: "png")

    global_sub = await bus.subscribe(GLOBAL_TOPIC)
    doc_sub = await bus.subscribe(f"doc:{doc_id}")

    await extraction.run_extraction(
        db=db,
        bus=bus,
        doc_id=doc_id,
        doc_dir=doc_dir,
        source_file_path=doc_dir / "source.pdf",
        opts_dict={},
    )

    global_events = _drain(global_sub)
    global_names = [name for name, _ in global_events]
    assert "extract.done" in global_names, global_events
    assert "cover.ready" in global_names, global_events
    assert global_names.index("extract.done") < global_names.index("cover.ready")
    cover_payload = next(data for name, data in global_events if name == "cover.ready")
    assert cover_payload == {"doc_id": doc_id}

    doc_names = [name for name, _ in _drain(doc_sub)]
    assert "cover.ready" in doc_names


async def test_cover_ready_not_published_when_no_cover_found(client, data_dir, monkeypatch):
    """When cover generation yields nothing (`_extract_cover_in_worker`
    returns `None` -- unsupported source, no embedded image, render
    failure, etc.), no `cover.ready` is published, even though the
    extraction itself still succeeds and publishes `extract.done`."""
    db = client.app.state.db
    bus = client.app.state.bus
    doc_id = "doc-cover-ready-none"
    doc_dir = data_dir / "docs" / doc_id

    await _insert_stub_document(db, doc_id)

    monkeypatch.setattr(extraction_pool, "get_pool", lambda: None)
    monkeypatch.setattr(extraction, "_run_pipeline_in_worker", _fake_pipeline_success)
    monkeypatch.setattr(covers, "generate_cover_in_worker", lambda src, d: None)

    global_sub = await bus.subscribe(GLOBAL_TOPIC)

    await extraction.run_extraction(
        db=db,
        bus=bus,
        doc_id=doc_id,
        doc_dir=doc_dir,
        source_file_path=doc_dir / "source.pdf",
        opts_dict={},
    )

    names = [name for name, _ in _drain(global_sub)]
    assert "extract.done" in names, names
    assert "cover.ready" not in names, names


async def test_cover_version_and_cache_headers(client):
    doc_id = await _upload_outline(client)
    await _poll_status(client, doc_id)
    doc = await _poll_has_cover(client, doc_id)
    assert isinstance(doc["cover_version"], int) and doc["cover_version"] > 0

    plain = await client.get(f"/api/docs/{doc_id}/cover")
    assert plain.headers["cache-control"] == "public, max-age=3600"
    versioned = await client.get(f"/api/docs/{doc_id}/cover?v={doc['cover_version']}")
    assert versioned.status_code == 200
    assert versioned.headers["cache-control"] == "public, max-age=31536000, immutable"


async def test_cover_version_null_without_cover(client, no_cover_extraction):
    doc_id = await _upload_outline(client)
    doc = await _poll_status(client, doc_id)
    assert doc["cover_version"] is None
    r = await client.get(f"/api/docs/{doc_id}/cover?v=1")
    assert r.status_code == 404


def test_generate_cover_never_recreates_a_deleted_doc_dir(tmp_path):
    """A document is `ready` before its cover is made, so it can be deleted
    in between; the cover step must not bring its folder back."""
    from tests.conftest import OUTLINE_PDF

    doc_dir = tmp_path / "docs" / "doc-gone"
    assert covers.generate_cover(OUTLINE_PDF, doc_dir) is None
    assert not doc_dir.exists()

    doc_dir.mkdir(parents=True)
    ext = covers.generate_cover(OUTLINE_PDF, doc_dir)
    assert ext is not None and (doc_dir / f"cover.{ext}").is_file()
