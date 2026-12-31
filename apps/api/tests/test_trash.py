"""`app/services/trash.py`'s purge job: removes a document once it's sat
soft-deleted (`documents.deleted_at`, see `DELETE /api/docs/{id}` in
routers/documents.py) past `TRASH_RETENTION_DAYS`, leaves one still within
the window alone, and — for a library import — actually deletes the
source file off the (temp, fixture) library folder, but only while it is
still the book that was imported (#263).
"""

from __future__ import annotations

import asyncio
import datetime
import shutil

import pytest

from app.config import get_docs_dir
from app.services import doc_files, extraction_pool, trash
from tests.conftest import OUTLINE_PDF, PAPER_PDF
from tests.test_documents import _poll_status
from tests.test_library import fake_extraction  # noqa: F401 -- pytest fixture
from tests.dbwrite import write


def _iso(delta: datetime.timedelta) -> str:
    return (datetime.datetime.now(datetime.timezone.utc) + delta).isoformat()


async def _upload_and_delete(client) -> str:
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    doc_id = r.json()["id"]
    await _poll_status(client, doc_id)
    r = await client.delete(f"/api/docs/{doc_id}")
    assert r.status_code == 204
    return doc_id


async def _backdate(client, doc_id: str, *, days_ago: float) -> None:
    db = client.app.state.db
    await write(
        db,
        "UPDATE documents SET deleted_at = ? WHERE id = ?",
        (_iso(-datetime.timedelta(days=days_ago)), doc_id),
    )


async def test_purge_expired_removes_only_documents_past_retention(client):
    expired_id = await _upload_and_delete(client)
    await _backdate(client, expired_id, days_ago=trash.TRASH_RETENTION_DAYS + 1)

    recent_id = await _upload_and_delete(client)
    # Left at "just now" (the default DELETE sets) -- well within the window.

    result = await trash.purge_expired(client.app)
    assert result.purged == 1
    assert result.errors == 0

    docs_dir = get_docs_dir()
    assert not (docs_dir / expired_id).exists()
    assert (docs_dir / recent_id).exists()

    db = client.app.state.db
    cur = await db.execute("SELECT id FROM documents WHERE id = ?", (expired_id,))
    assert await cur.fetchone() is None
    cur = await db.execute("SELECT id FROM documents WHERE id = ?", (recent_id,))
    assert await cur.fetchone() is not None

    r = await client.get("/api/docs/trash")
    trashed_ids = {d["id"] for d in r.json()}
    assert expired_id not in trashed_ids
    assert recent_id in trashed_ids


async def test_purge_expired_respects_exact_retention_boundary(client):
    """A document that's exactly at the cutoff (not yet past it) survives
    this purge tick -- `<=` in the query means "past or at the deadline",
    so nudge just inside the window to prove the boundary isn't off by a
    day in the wrong direction."""
    doc_id = await _upload_and_delete(client)
    await _backdate(client, doc_id, days_ago=trash.TRASH_RETENTION_DAYS - 0.01)

    result = await trash.purge_expired(client.app)
    assert result.purged == 0
    assert (get_docs_dir() / doc_id).exists()


async def test_purge_expired_removes_library_source_file(client, monkeypatch, tmp_path, fake_extraction):
    library_root = tmp_path / "my-library"
    library_root.mkdir()
    shutil.copy(OUTLINE_PDF, library_root / "outline.pdf")

    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    r = await client.put("/api/settings", json={"library_folder_path": str(library_root)})
    assert r.status_code == 200, r.text

    r = await client.post("/api/library/sync")
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 1

    r = await client.get("/api/docs")
    doc = next(d for d in r.json() if d["library_book_id"] == "outline.pdf")
    doc_id = doc["id"]

    r = await client.delete(f"/api/docs/{doc_id}")
    assert r.status_code == 204
    await _backdate(client, doc_id, days_ago=trash.TRASH_RETENTION_DAYS + 1)

    source_path = library_root / "outline.pdf"
    assert source_path.exists(), "sanity: source file still there right after soft delete"

    result = await trash.purge_expired(client.app)
    assert result.purged == 1
    assert result.errors == 0

    assert not source_path.exists(), "purge should remove the library source file"
    assert not (get_docs_dir() / doc_id).exists()

    db = client.app.state.db
    cur = await db.execute("SELECT * FROM library_ignored WHERE library_book_id = ?", ("outline.pdf",))
    assert await cur.fetchone() is None, "the name is free once the file is deleted (#263)"

    # A resync must not bring the purged book back.
    r = await client.post("/api/library/sync")
    assert r.status_code == 200, r.text
    r = await client.get("/api/docs")
    assert all(d.get("library_book_id") != "outline.pdf" for d in r.json())


async def test_purge_expired_tolerates_missing_library_source_file(client, monkeypatch, tmp_path, fake_extraction):
    """The source file may already be gone by the time the purge gets to
    it (removed by hand outside Kotoba) -- that must not stop the
    document's own DB rows / dir from being cleaned up."""
    library_root = tmp_path / "my-library"
    library_root.mkdir()
    shutil.copy(OUTLINE_PDF, library_root / "outline.pdf")

    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    r = await client.put("/api/settings", json={"library_folder_path": str(library_root)})
    assert r.status_code == 200, r.text
    r = await client.post("/api/library/sync")
    assert r.status_code == 200, r.text

    r = await client.get("/api/docs")
    doc_id = next(d for d in r.json() if d["library_book_id"] == "outline.pdf")["id"]

    r = await client.delete(f"/api/docs/{doc_id}")
    assert r.status_code == 204
    await _backdate(client, doc_id, days_ago=trash.TRASH_RETENTION_DAYS + 1)

    (library_root / "outline.pdf").unlink()

    result = await trash.purge_expired(client.app)
    assert result.purged == 1
    assert result.errors == 0
    assert not (get_docs_dir() / doc_id).exists()


# -- Documents that were only opened (ephemeral) -----------------------------


async def _only_open(client) -> str:
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs?once=true", files={"file": ("outline.pdf", f, "application/pdf")})
    assert r.json()["ephemeral"] is True
    doc_id = r.json()["id"]
    await _poll_status(client, doc_id)
    return doc_id


async def _row(client, doc_id: str):
    cur = await client.app.state.db.execute("SELECT * FROM documents WHERE id = ?", (doc_id,))
    return await cur.fetchone()


async def test_uploads_are_kept(client):
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    assert r.json()["ephemeral"] is False


async def test_deleting_a_opened_document_skips_the_trash(client):
    doc_id = await _only_open(client)
    assert (get_docs_dir() / doc_id).exists()

    r = await client.delete(f"/api/docs/{doc_id}")
    assert r.status_code == 204

    assert not (get_docs_dir() / doc_id).exists()
    assert await _row(client, doc_id) is None
    r = await client.get("/api/docs/trash")
    assert all(d["id"] != doc_id for d in r.json())


async def test_keep_this_book_turns_a_opened_document_into_a_normal_one(client):
    doc_id = await _only_open(client)

    r = await client.patch(f"/api/docs/{doc_id}/settings", json={"ephemeral": False})
    assert r.status_code == 200 and r.json()["ephemeral"] is False

    # ...so deleting it now goes to the trash like any other document.
    r = await client.delete(f"/api/docs/{doc_id}")
    assert r.status_code == 204
    assert (get_docs_dir() / doc_id).exists()
    r = await client.get("/api/docs/trash")
    assert any(d["id"] == doc_id for d in r.json())


async def test_a_kept_document_cannot_be_made_an_opened_one(client):
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    doc_id = r.json()["id"]
    r = await client.patch(f"/api/docs/{doc_id}/settings", json={"ephemeral": True})
    assert r.status_code == 400
    assert (await client.get(f"/api/docs/{doc_id}")).json()["ephemeral"] is False


async def test_purge_sweeps_opened_documents_left_idle(client):
    """Kept until it wasn't opened or read for EPHEMERAL_IDLE_DAYS."""
    idle_id = await _only_open(client)
    opened_id = await _only_open(client)
    active_id = await _only_open(client)
    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    kept_id = r.json()["id"]
    await _poll_status(client, kept_id)

    long_ago = _iso(-datetime.timedelta(days=trash.EPHEMERAL_IDLE_DAYS, hours=1))
    db = client.app.state.db
    # Idle: created long ago, never played.
    await write(db, "UPDATE documents SET created_at = ? WHERE id IN (?, ?, ?, ?)", (long_ago, idle_id, opened_id, active_id, kept_id))
    # Opened just now, without going on from where they were.
    assert (await client.get(f"/api/docs/{opened_id}/text")).status_code == 200
    # Active: also created long ago, but a position was written just now.
    r = await client.put(f"/api/docs/{active_id}/position", json={"position_sentence_id": None, "position_offset_s": 0})
    assert r.status_code == 200

    result = await trash.purge_expired(client.app)
    assert result.purged == 1 and result.errors == 0
    assert await _row(client, idle_id) is None
    assert not (get_docs_dir() / idle_id).exists()
    assert await _row(client, active_id) is not None
    assert await _row(client, opened_id) is not None
    assert (await _row(client, opened_id))["last_active_at"] is None  # its place is as old as it was
    assert await _row(client, kept_id) is not None


async def test_purge_takes_an_opened_document_that_could_not_be_read_after_a_day(client):
    day_old, new, read = [await _only_open(client) for _ in range(3)]
    for doc_id in (day_old, new, read):
        await _poll_status(client, doc_id)
    db = client.app.state.db
    await write(db, "UPDATE documents SET status = 'failed' WHERE id IN (?, ?)", (day_old, new))
    await write(db, "UPDATE documents SET created_at = ? WHERE id IN (?, ?)", (_iso(-datetime.timedelta(days=1, hours=1)), day_old, read))
    assert (await trash.purge_expired(client.app)).purged == 1
    assert await _row(client, day_old) is None
    assert await _row(client, new) is not None
    assert await _row(client, read) is not None


def _break_rmtree(monkeypatch, name: str):
    """Make every file called `name` undeletable, as one that another
    program has open is on Windows. Returns a function that undoes it."""
    import os

    real = os.unlink

    def unlink(path, *args, **kw):
        if os.path.basename(os.fspath(path)) == name:
            raise PermissionError(13, "in use", name)
        return real(path, *args, **kw)

    monkeypatch.setattr(os, "unlink", unlink)
    return lambda: monkeypatch.setattr(os, "unlink", real)


async def test_one_undeletable_file_does_not_keep_a_document_in_the_trash(client, monkeypatch):
    doc_id = await _upload_and_delete(client)
    await _backdate(client, doc_id, days_ago=trash.TRASH_RETENTION_DAYS + 1)
    doc_dir = get_docs_dir() / doc_id
    # The cover is made just after the book is ready. Written after the purge,
    # it would be a second leftover.
    for _ in range(200):
        if any(doc_dir.glob("cover.*")):
            break
        await asyncio.sleep(0.05)
    (doc_dir / "audio").mkdir(exist_ok=True)
    (doc_dir / "audio" / "locked.opus").write_bytes(b"x")
    unlock = _break_rmtree(monkeypatch, "locked.opus")

    result = await trash.purge_expired(client.app)
    assert (result.purged, result.errors) == (1, 0)
    assert await _row(client, doc_id) is None
    assert [p.name for p in doc_dir.rglob("*") if p.is_file() and p.name != doc_files.LEFTOVER_MARKER] == ["locked.opus"]

    # Still locked: the next purge leaves it for later, without an error.
    assert (await trash.purge_expired(client.app)).errors == 0
    assert doc_dir.exists()
    # Free again: the next purge takes the rest of the folder away.
    unlock()
    await trash.purge_expired(client.app)
    assert not doc_dir.exists()


async def test_deleting_a_opened_document_with_an_undeletable_file(client, monkeypatch):
    doc_id = await _only_open(client)
    await _poll_status(client, doc_id)
    (get_docs_dir() / doc_id / "locked.opus").write_bytes(b"x")
    _break_rmtree(monkeypatch, "locked.opus")

    assert (await client.delete(f"/api/docs/{doc_id}")).status_code == 204
    assert await _row(client, doc_id) is None


async def test_leftover_sweep_never_touches_a_document_that_exists(client):
    doc_id = await _upload_and_delete(client)  # in the trash, still restorable
    (get_docs_dir() / doc_id / doc_files.LEFTOVER_MARKER).touch()
    await trash.purge_expired(client.app)
    assert (get_docs_dir() / doc_id / "text.json").exists()


async def test_a_failed_purge_removes_nothing(client):
    doc_id = await _upload_and_delete(client)
    await _backdate(client, doc_id, days_ago=trash.TRASH_RETENTION_DAYS + 1)
    db = client.app.state.db
    await write(db, "CREATE TRIGGER boom BEFORE DELETE ON jobs BEGIN SELECT RAISE(ABORT, 'boom'); END")
    result = await trash.purge_expired(client.app)
    assert (result.purged, result.errors) == (0, 1)
    assert await _row(client, doc_id) is not None
    assert (get_docs_dir() / doc_id / "text.json").exists()

    await write(db, "DROP TRIGGER boom")
    assert (await trash.purge_expired(client.app)).purged == 1
    assert not (get_docs_dir() / doc_id).exists()


async def test_a_crash_after_the_rows_are_gone_is_cleaned_up_later(client, monkeypatch, tmp_path):
    book = tmp_path / "library" / "Book.pdf"
    book.parent.mkdir()
    shutil.copy(OUTLINE_PDF, book)  # the book the document was made from

    async def folder(db):
        return book.parent

    monkeypatch.setattr(trash.library_io, "resolve_configured_library", folder)
    doc_id = await _upload_and_delete(client)
    db = client.app.state.db
    await write(db, "UPDATE documents SET library_book_id = 'Book.pdf' WHERE id = ?", (doc_id,))
    await _backdate(client, doc_id, days_ago=trash.TRASH_RETENTION_DAYS + 1)

    async def crash(*args):
        raise RuntimeError("crash")

    with monkeypatch.context() as m:
        m.setattr(trash, "_delete_library_source", crash)
        m.setattr(trash, "_sweep_leftovers", crash)
        with pytest.raises(RuntimeError):
            await trash.purge_expired(client.app)
    assert await _row(client, doc_id) is None
    assert book.exists() and (get_docs_dir() / doc_id).exists()

    await trash.purge_expired(client.app)
    assert not book.exists() and not (get_docs_dir() / doc_id).exists()


async def test_a_document_restored_just_before_its_purge_stays(client):
    doc_id = await _upload_and_delete(client)
    row = await _row(client, doc_id)
    assert (await client.post(f"/api/docs/{doc_id}/restore")).status_code == 200
    assert await trash.purge_document(client.app.state.db, row) is False
    assert (await client.get(f"/api/docs/{doc_id}")).status_code == 200
    assert (get_docs_dir() / doc_id / "text.json").exists()
    assert not (get_docs_dir() / doc_id / doc_files.LEFTOVER_MARKER).exists()


# -- #263: the purge and library_ignored go by the file, not its name -------


async def _import_and_trash(client, monkeypatch, tmp_path) -> tuple:
    library_root = tmp_path / "my-library"
    library_root.mkdir()
    shutil.copy(OUTLINE_PDF, library_root / "book.pdf")
    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    r = await client.put("/api/settings", json={"library_folder_path": str(library_root)})
    assert r.status_code == 200, r.text
    r = await client.post("/api/library/sync")
    assert r.json()["imported"] == 1, r.text
    r = await client.get("/api/docs")
    doc_id = next(d for d in r.json() if d["library_book_id"] == "book.pdf")["id"]
    r = await client.delete(f"/api/docs/{doc_id}")
    assert r.status_code == 204
    return library_root / "book.pdf", doc_id


async def _library_docs(client) -> list[dict]:
    r = await client.get("/api/docs")
    return [d for d in r.json() if d.get("library_book_id") == "book.pdf"]


async def test_trashed_book_still_in_the_folder_stays_ignored(client, monkeypatch, tmp_path, fake_extraction):
    book, _doc_id = await _import_and_trash(client, monkeypatch, tmp_path)
    r = await client.post("/api/library/sync")
    assert r.json()["imported"] == 0
    assert await _library_docs(client) == []
    assert book.exists()


async def test_the_purge_leaves_another_book_saved_under_the_name(client, monkeypatch, tmp_path, fake_extraction):
    book, doc_id = await _import_and_trash(client, monkeypatch, tmp_path)
    shutil.copy(PAPER_PDF, book)  # another book, saved before any sync
    await _backdate(client, doc_id, days_ago=trash.TRASH_RETENTION_DAYS + 1)

    result = await trash.purge_expired(client.app)
    assert result.purged == 1 and result.errors == 0
    assert book.read_bytes() == PAPER_PDF.read_bytes(), "the purge deleted a different book"

    r = await client.post("/api/library/sync")
    assert r.json()["imported"] == 1, "the name must not stay ignored"
    assert len(await _library_docs(client)) == 1


async def test_another_book_under_a_trashed_name_is_imported(client, monkeypatch, tmp_path, fake_extraction):
    book, doc_id = await _import_and_trash(client, monkeypatch, tmp_path)
    shutil.copy(PAPER_PDF, book)

    r = await client.post("/api/library/sync")
    assert r.json()["imported"] == 1, r.text
    [new] = await _library_docs(client)
    assert new["id"] != doc_id
    # The trashed document lets go of the name: the purge leaves the new
    # file alone, and a later sync doesn't take the two for duplicates.
    trashed = await _row(client, doc_id)
    assert trashed["library_book_id"] is None and trashed["deleted_at"] is not None

    await _backdate(client, doc_id, days_ago=trash.TRASH_RETENTION_DAYS + 1)
    assert (await trash.purge_expired(client.app)).purged == 1
    assert book.read_bytes() == PAPER_PDF.read_bytes()
    r = await client.post("/api/library/sync")
    assert r.json()["imported"] == 0 and r.json()["deduplicated"] == 0
    assert [d["id"] for d in await _library_docs(client)] == [new["id"]]


async def test_the_book_saved_again_after_the_purge_is_imported(client, monkeypatch, tmp_path, fake_extraction):
    book, doc_id = await _import_and_trash(client, monkeypatch, tmp_path)
    await _backdate(client, doc_id, days_ago=trash.TRASH_RETENTION_DAYS + 1)
    await trash.purge_expired(client.app)
    assert not book.exists()

    shutil.copy(PAPER_PDF, book)
    r = await client.post("/api/library/sync")
    assert r.json()["imported"] == 1, r.text


async def test_a_purge_that_cannot_reach_the_folder_keeps_the_book_ignored(
    client, monkeypatch, tmp_path, fake_extraction
):
    book, doc_id = await _import_and_trash(client, monkeypatch, tmp_path)
    await _backdate(client, doc_id, days_ago=trash.TRASH_RETENTION_DAYS + 1)

    async def unreachable(db):
        raise trash.library_scan.LibraryUnreachable(book.parent)

    with monkeypatch.context() as m:
        m.setattr(trash.library_io, "resolve_configured_library", unreachable)
        assert (await trash.purge_expired(client.app)).purged == 1
    assert book.exists() and not (get_docs_dir() / doc_id).exists()

    # The document's copy is gone, but the entry still knows the book.
    r = await client.post("/api/library/sync")
    assert r.json()["imported"] == 0
    shutil.copy(PAPER_PDF, book)
    r = await client.post("/api/library/sync")
    assert r.json()["imported"] == 1, r.text


async def test_an_entry_left_by_an_old_purge_frees_the_name(client, monkeypatch, tmp_path, fake_extraction):
    """Before #263 the purge kept the entry, with nothing to know the book by."""
    library_root = tmp_path / "my-library"
    library_root.mkdir()
    shutil.copy(OUTLINE_PDF, library_root / "book.pdf")
    await write(
        client.app.state.db,
        "INSERT INTO library_ignored (library_book_id, ignored_at) VALUES ('book.pdf', '2026-01-01T00:00:00+00:00')",
    )
    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    r = await client.put("/api/settings", json={"library_folder_path": str(library_root)})
    assert r.status_code == 200, r.text
    r = await client.post("/api/library/sync")
    assert r.json()["imported"] == 1, r.text


# -- "Delete forever" in the Trash -------------------------------------------


async def test_delete_forever_removes_a_trashed_book_now(client):
    doc_id = await _upload_and_delete(client)
    other = await _upload_and_delete(client)
    assert (await client.delete(f"/api/docs/trash/{doc_id}")).json() == {"file_left": None}
    assert await _row(client, doc_id) is None and not (get_docs_dir() / doc_id).exists()
    assert [d["id"] for d in (await client.get("/api/docs/trash")).json()] == [other]
    assert (await client.delete(f"/api/docs/trash/{doc_id}")).status_code == 404
    assert (await client.post(f"/api/docs/{doc_id}/restore")).status_code == 404


async def test_delete_forever_only_takes_books_in_the_trash(client):
    doc_id = await _upload_and_delete(client)
    await client.post(f"/api/docs/{doc_id}/restore")
    assert (await client.delete(f"/api/docs/trash/{doc_id}")).status_code == 409
    assert (await client.get(f"/api/docs/{doc_id}")).status_code == 200
    assert (get_docs_dir() / doc_id / "text.json").exists()


async def test_delete_forever_takes_the_library_file_and_frees_its_name(client, monkeypatch, tmp_path, fake_extraction):
    book, doc_id = await _import_and_trash(client, monkeypatch, tmp_path)
    assert (await client.delete(f"/api/docs/trash/{doc_id}")).json() == {"file_left": None}
    assert not book.exists()
    shutil.copy(OUTLINE_PDF, book)
    assert (await client.post("/api/library/sync")).json()["imported"] == 1


async def test_delete_forever_at_once_and_against_restore(client):
    """Many at the same moment: gone or restored, never half of each."""
    for _ in range(5):
        doc_id = await _upload_and_delete(client)
        answers = await asyncio.gather(
            client.delete(f"/api/docs/trash/{doc_id}"),
            client.post(f"/api/docs/{doc_id}/restore"),
            client.delete(f"/api/docs/trash/{doc_id}"),
        )
        assert all(r.status_code < 500 for r in answers)
        kept = answers[1].status_code == 200
        assert (await client.get(f"/api/docs/{doc_id}")).status_code == (200 if kept else 404)
        assert (get_docs_dir() / doc_id / "text.json").exists() == kept


async def test_delete_forever_while_it_is_still_read_in_leaves_nothing(client):
    with PAPER_PDF.open("rb") as f:
        doc_id = (await client.post("/api/docs", files={"file": ("paper.pdf", f, "application/pdf")})).json()["id"]
    await client.delete(f"/api/docs/{doc_id}")
    assert (await client.delete(f"/api/docs/trash/{doc_id}")).json() == {"file_left": None}
    for _ in range(600):
        if not extraction_pool._usage.users:
            break
        await asyncio.sleep(0.1)
    await asyncio.sleep(0.2)
    assert not (get_docs_dir() / doc_id).exists()


async def test_delete_forever_says_when_the_library_file_stays(client, monkeypatch, tmp_path, fake_extraction):
    book, doc_id = await _import_and_trash(client, monkeypatch, tmp_path)
    await client.put("/api/settings", json={"library_folder_path": ""})
    assert (await client.delete(f"/api/docs/trash/{doc_id}")).json() == {"file_left": "book.pdf"}
    assert book.exists() and await _row(client, doc_id) is None
    await client.put("/api/settings", json={"library_folder_path": str(book.parent)})
    assert (await client.post("/api/library/sync")).json()["imported"] == 0


async def test_a_book_only_opened_opens_also_when_nothing_can_be_written(client):
    doc_id = await _only_open(client)
    db = client.app.state.db
    await write(db, "CREATE TRIGGER full BEFORE UPDATE ON documents BEGIN SELECT RAISE(ABORT, 'full'); END")
    assert (await client.get(f"/api/docs/{doc_id}/text")).status_code == 200
    await write(db, "DROP TRIGGER full")
