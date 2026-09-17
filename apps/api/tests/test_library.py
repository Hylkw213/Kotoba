"""`app/services/library_scan.py` (plain-folder scan, no external catalog)
and `/api/library` end to end.

`run_extraction` is monkeypatched to a trivial fake (same approach as
`test_documents_epub.py::fake_extraction` / `test_covers.py`) for the
import-endpoint tests, so they don't depend on the real textpipe pipeline
or the extraction process pool -- these tests exercise the library-scan-
specific code (folder resolution, filesystem walk, the import/duplicate/
cover endpoints), not extraction itself.
"""

from __future__ import annotations

import asyncio
import io
import json
import zipfile
from pathlib import Path

import pytest

from app.routers import documents as documents_router
from app.services import library_scan


def _build_epub_bytes() -> bytes:
    """A minimal but well-formed EPUB (no cover image) -- same shape
    `test_documents_epub.py::_build_epub_bytes` uses."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            """<?xml version="1.0"?><container><rootfiles>
            <rootfile full-path="content.opf"/></rootfiles></container>""",
        )
        zf.writestr("content.opf", "<package></package>")
    return buf.getvalue()


def _build_pdf_bytes() -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Hello Library PDF")
    data = doc.tobytes()
    doc.close()
    return data


def _make_library(root: Path) -> Path:
    """Nested folder structure to prove recursion works:

        root/
          Fiction/
            Foundation.epub
            Series/
              Second Foundation.epub
          Nonfiction/
            Report.PDF          (uppercase extension -- case-insensitive match)
          notes.txt              (unsupported format -- must be excluded)
    """
    (root / "Fiction" / "Series").mkdir(parents=True, exist_ok=True)
    (root / "Nonfiction").mkdir(parents=True, exist_ok=True)

    (root / "Fiction" / "Foundation.epub").write_bytes(_build_epub_bytes())
    (root / "Fiction" / "Series" / "Second Foundation.epub").write_bytes(_build_epub_bytes())
    (root / "Nonfiction" / "Report.PDF").write_bytes(_build_pdf_bytes())
    (root / "notes.txt").write_text("not a book")

    return root


@pytest.fixture
def library_root(tmp_path) -> Path:
    return _make_library(tmp_path / "my-library")


# ---- resolve_library_path -------------------------------------------------


def test_resolve_library_path_happy(library_root, tmp_path):
    resolved = library_scan.resolve_library_path(str(library_root), str(tmp_path))
    assert resolved == library_root.resolve()


def test_resolve_library_path_exact_match_of_mount(library_root):
    resolved = library_scan.resolve_library_path(str(library_root), str(library_root))
    assert resolved == library_root.resolve()


def test_resolve_library_path_mount_unset(library_root):
    with pytest.raises(library_scan.LibraryScanError, match="HOST_HOME"):
        library_scan.resolve_library_path(str(library_root), None)
    with pytest.raises(library_scan.LibraryScanError, match="HOST_HOME"):
        library_scan.resolve_library_path(str(library_root), "")


def test_resolve_library_path_not_under_mount(library_root, tmp_path):
    other_mount = tmp_path / "somewhere-else"
    other_mount.mkdir()
    with pytest.raises(library_scan.LibraryScanError, match="home directory"):
        library_scan.resolve_library_path(str(library_root), str(other_mount))


def test_resolve_library_path_does_not_exist(tmp_path):
    missing = tmp_path / "does-not-exist"
    with pytest.raises(library_scan.LibraryScanError):
        library_scan.resolve_library_path(str(missing), str(tmp_path))


def test_resolve_library_path_not_a_directory(tmp_path):
    a_file = tmp_path / "im-a-file.txt"
    a_file.write_text("hi")
    with pytest.raises(library_scan.LibraryScanError):
        library_scan.resolve_library_path(str(a_file), str(tmp_path))


# ---- scan_library -----------------------------------------------------


def test_scan_library_finds_nested_files_and_excludes_unsupported(library_root):
    books = library_scan.scan_library(library_root, q=None, imported_ids=set())
    ids = {b.id for b in books}
    assert ids == {
        "Fiction/Foundation.epub",
        "Fiction/Series/Second Foundation.epub",
        "Nonfiction/Report.PDF",
    }
    assert "notes.txt" not in ids


def test_scan_library_format_and_title(library_root):
    books = {b.id: b for b in library_scan.scan_library(library_root, q=None, imported_ids=set())}
    assert books["Fiction/Foundation.epub"].format == "EPUB"
    assert books["Fiction/Foundation.epub"].title == "Foundation"
    assert books["Nonfiction/Report.PDF"].format == "PDF"
    assert books["Nonfiction/Report.PDF"].title == "Report"


def test_scan_library_case_insensitive_extension_match(library_root):
    books = library_scan.scan_library(library_root, q=None, imported_ids=set())
    assert any(b.id == "Nonfiction/Report.PDF" for b in books)


def test_scan_library_search_by_title_case_insensitive(library_root):
    books = library_scan.scan_library(library_root, q="foundation", imported_ids=set())
    ids = {b.id for b in books}
    assert ids == {"Fiction/Foundation.epub", "Fiction/Series/Second Foundation.epub"}


def test_scan_library_search_no_match(library_root):
    assert library_scan.scan_library(library_root, q="no such title anywhere", imported_ids=set()) == []


def test_scan_library_already_imported(library_root):
    books = {
        b.id: b
        for b in library_scan.scan_library(
            library_root, q=None, imported_ids={"Fiction/Foundation.epub"}
        )
    }
    assert books["Fiction/Foundation.epub"].already_imported is True
    assert books["Nonfiction/Report.PDF"].already_imported is False


def test_scan_library_sorted_by_title(library_root):
    books = library_scan.scan_library(library_root, q=None, imported_ids=set())
    titles = [b.title for b in books]
    assert titles == sorted(titles, key=str.lower)


def test_scan_library_has_cover_optimistically_true(library_root):
    """See scan_library's docstring: has_cover is reported True without
    actually rendering anything during a list scan -- the cover endpoint
    is the source of truth and 404s gracefully if there's really none."""
    books = library_scan.scan_library(library_root, q=None, imported_ids=set())
    assert all(b.has_cover is True for b in books)


# ---- resolve_book_path (path-traversal defense) --------------------------


def test_resolve_book_path_happy(library_root):
    resolved = library_scan.resolve_book_path(library_root, "Fiction/Foundation.epub")
    assert resolved == (library_root / "Fiction" / "Foundation.epub").resolve()


def test_resolve_book_path_unknown_file(library_root):
    with pytest.raises(library_scan.LibraryScanError, match="not found"):
        library_scan.resolve_book_path(library_root, "Fiction/NoSuchBook.epub")


def test_resolve_book_path_rejects_traversal_outside_library(library_root, tmp_path):
    # A secret file that exists just OUTSIDE the library root.
    secret = tmp_path / "secret.txt"
    secret.write_text("do not serve me")

    with pytest.raises(library_scan.LibraryScanError):
        library_scan.resolve_book_path(library_root, "../secret.txt")

    with pytest.raises(library_scan.LibraryScanError):
        library_scan.resolve_book_path(library_root, "Fiction/../../secret.txt")


def test_resolve_book_path_rejects_absolute_id(library_root):
    with pytest.raises(library_scan.LibraryScanError):
        library_scan.resolve_book_path(library_root, "/etc/passwd")


def test_resolve_book_path_rejects_empty_id(library_root):
    with pytest.raises(library_scan.LibraryScanError):
        library_scan.resolve_book_path(library_root, "")


# ---- router: fake extraction (import tests don't need the real pipeline) --


async def _fake_run_extraction(*, db, bus, doc_id, doc_dir, source_file_path, opts_dict):
    doc_dir.mkdir(parents=True, exist_ok=True)
    title = opts_dict.get("fallback_title") or "Untitled"
    (doc_dir / "text.json").write_text(
        json.dumps({"title": title, "page_count": 1, "chapters": [], "blocks": []}), encoding="utf-8"
    )
    (doc_dir / "chunks.json").write_text(json.dumps([]), encoding="utf-8")
    await db.execute(
        "UPDATE documents SET status = 'ready', title = ?, page_count = ?, total_words = ? WHERE id = ?",
        (title, 1, 2, doc_id),
    )
    await db.commit()
    await bus.publish(
        f"doc:{doc_id}",
        "extract.done",
        {"doc_id": doc_id, "title": title, "page_count": 1, "chapter_count": 0, "chunk_count": 0, "elapsed_s": 0.0},
    )


@pytest.fixture
def fake_extraction(monkeypatch):
    monkeypatch.setattr(documents_router, "run_extraction", _fake_run_extraction)


async def _configure_library(client, monkeypatch, library_root, tmp_path) -> None:
    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    r = await client.put("/api/settings", json={"library_folder_path": str(library_root)})
    assert r.status_code == 200, r.text


# ---- router: GET /api/library/books --------------------------------------


async def test_list_books_endpoint_not_configured_400(client):
    r = await client.get("/api/library/books")
    assert r.status_code == 400
    assert "not configured" in r.json()["detail"].lower()


async def test_list_books_endpoint_unresolvable_400(client, monkeypatch, library_root, tmp_path):
    await _configure_library(client, monkeypatch, library_root, tmp_path)
    monkeypatch.delenv("HOST_HOME", raising=False)
    r = await client.get("/api/library/books")
    assert r.status_code == 400
    assert "HOST_HOME" in r.json()["detail"]


async def test_list_books_endpoint_happy(client, monkeypatch, library_root, tmp_path):
    await _configure_library(client, monkeypatch, library_root, tmp_path)
    r = await client.get("/api/library/books")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 3
    ids = {b["id"] for b in body["books"]}
    assert ids == {
        "Fiction/Foundation.epub",
        "Fiction/Series/Second Foundation.epub",
        "Nonfiction/Report.PDF",
    }


async def test_list_books_endpoint_search_and_pagination(client, monkeypatch, library_root, tmp_path):
    await _configure_library(client, monkeypatch, library_root, tmp_path)
    r = await client.get("/api/library/books", params={"q": "foundation"})
    assert r.status_code == 200
    assert r.json()["total"] == 2

    r = await client.get("/api/library/books", params={"limit": 1, "offset": 0})
    assert r.status_code == 200
    assert r.json()["total"] == 3
    assert len(r.json()["books"]) == 1


# ---- router: GET /api/library/books/{id:path}/cover -----------------------


async def test_cover_endpoint_pdf_renders_real_bytes(client, monkeypatch, library_root, tmp_path):
    await _configure_library(client, monkeypatch, library_root, tmp_path)
    r = await client.get("/api/library/books/Nonfiction/Report.PDF/cover")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "image/png"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"


async def test_cover_endpoint_epub_with_no_cover_404(client, monkeypatch, library_root, tmp_path):
    """Our minimal fixture EPUB has no cover metadata/property/image at
    all -- extract_epub_cover legitimately finds nothing."""
    await _configure_library(client, monkeypatch, library_root, tmp_path)
    r = await client.get("/api/library/books/Fiction/Foundation.epub/cover")
    assert r.status_code == 404


async def test_cover_endpoint_unknown_book_404(client, monkeypatch, library_root, tmp_path):
    await _configure_library(client, monkeypatch, library_root, tmp_path)
    r = await client.get("/api/library/books/Fiction/NoSuchBook.epub/cover")
    assert r.status_code == 404


async def test_cover_endpoint_not_configured_400(client):
    r = await client.get("/api/library/books/Fiction/Foundation.epub/cover")
    assert r.status_code == 400


# ---- router: POST /api/library/books/{id:path}/import ---------------------


async def test_import_book_creates_document_and_triggers_extraction(
    client, monkeypatch, library_root, tmp_path, fake_extraction
):
    await _configure_library(client, monkeypatch, library_root, tmp_path)

    r = await client.post("/api/library/books/Fiction/Foundation.epub/import")
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["library_book_id"] == "Fiction/Foundation.epub"
    assert doc["filename"] == "Foundation.epub"
    doc_id = doc["id"]

    for _ in range(50):
        r = await client.get(f"/api/docs/{doc_id}")
        if r.json()["status"] == "ready":
            break
        await asyncio.sleep(0.05)
    assert r.json()["status"] == "ready", r.json()

    from app.config import get_docs_dir

    assert (get_docs_dir() / doc_id / "source.epub").exists()


async def test_import_book_duplicate_returns_409(client, monkeypatch, library_root, tmp_path, fake_extraction):
    await _configure_library(client, monkeypatch, library_root, tmp_path)

    r = await client.post("/api/library/books/Fiction/Foundation.epub/import")
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]

    r = await client.post("/api/library/books/Fiction/Foundation.epub/import")
    assert r.status_code == 409, r.text
    assert r.json() == {"detail": "already imported", "doc_id": doc_id}


async def test_import_book_unknown_id_400(client, monkeypatch, library_root, tmp_path):
    await _configure_library(client, monkeypatch, library_root, tmp_path)
    r = await client.post("/api/library/books/Fiction/NoSuchBook.epub/import")
    assert r.status_code == 400


async def test_import_book_not_configured_400(client):
    r = await client.post("/api/library/books/Fiction/Foundation.epub/import")
    assert r.status_code == 400


async def test_import_book_rejects_path_traversal(client, monkeypatch, library_root, tmp_path):
    """A crafted id trying to escape the library root must never succeed
    (never a 201) -- accept either a clean 400 (resolve_book_path's own
    rejection) or a 404 (if URL/route normalization already mangled the
    request before it reached the handler); the one outcome that must
    never happen is a successful import."""
    await _configure_library(client, monkeypatch, library_root, tmp_path)

    secret = tmp_path / "outside-secret.txt"
    secret.write_text("do not serve me")

    r = await client.post("/api/library/books/../outside-secret.txt/import")
    assert r.status_code != 201, r.text