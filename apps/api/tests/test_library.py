"""`app/services/library_scan.py` (plain-folder scan, no external catalog),
`app/services/library_sync.py` (the actual auto-import), and `/api/library`
end to end.

`run_extraction` is monkeypatched to a trivial fake (same approach as
`test_documents_epub.py::fake_extraction` / `test_covers.py`) for the
sync tests, so they don't depend on the real textpipe pipeline or the
extraction process pool -- these tests exercise the library-scan/sync-
specific code (folder resolution, filesystem walk, the sync endpoint and
its idempotency/error handling), not extraction itself.
"""

from __future__ import annotations

import asyncio
import functools
import io
import json
import shutil
import zipfile
from pathlib import Path

import httpx
import pytest

from app.config import get_docs_dir
from app.services import documents as documents_service
from app.services import library_scan, library_sync
from tests.dbwrite import write


@functools.cache  # the zip holds the time: built twice, it could differ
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
    import io

    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 720, "Hello Library PDF")
    c.showPage()
    c.save()
    return buf.getvalue()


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
    (root / "notes.rtf").write_text("not a book")

    return root


LIBRARY_BOOK_IDS = {
    "Fiction/Foundation.epub",
    "Fiction/Series/Second Foundation.epub",
    "Nonfiction/Report.PDF",
}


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


def test_resolve_library_path_expands_tilde_against_host_home(library_root, tmp_path):
    # `~/...` refers to the host's home (HOST_HOME), not the container's.
    rel = library_root.relative_to(tmp_path).as_posix()
    resolved = library_scan.resolve_library_path(f"~/{rel}", str(tmp_path))
    assert resolved == library_root.resolve()
    assert library_scan.resolve_library_path("~", str(tmp_path)) == tmp_path.resolve()


@pytest.mark.parametrize(
    "path",
    [r"\\10.0.2.2\share\books", "//10.0.2.2/share", r"\\?\UNC\host\share", r"\\.\PhysicalDrive0", r"\\?\C:\Users", r"/\host\share"],
)
def test_resolve_library_path_windows_refuses_unc_and_device_paths_without_io(path, tmp_path, monkeypatch):
    # Path.resolve() on a UNC path opens an SMB connection (and Windows then
    # tries NTLM), so these must be refused before anything is resolved.
    def no_io(*_a, **_k):
        raise AssertionError("resolve() called on a UNC/device path")

    monkeypatch.setattr(library_scan.Path, "resolve", no_io)
    with pytest.raises(library_scan.LibraryScanError, match="home directory"):
        library_scan.resolve_library_path(path, str(tmp_path), windows=True)


def test_resolve_library_path_windows_expands_backslash_tilde(library_root, tmp_path):
    rel = str(library_root.relative_to(tmp_path))
    resolved = library_scan.resolve_library_path("~\\" + rel, str(tmp_path), windows=True)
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
    ids = set(library_scan.scan_library(library_root))
    assert ids == LIBRARY_BOOK_IDS
    assert "notes.rtf" not in ids


def test_scan_library_case_insensitive_extension_match(library_root):
    assert "Nonfiction/Report.PDF" in library_scan.scan_library(library_root)


def test_scan_library_skips_mobi_next_to_its_epub(library_root):
    (library_root / "Fiction" / "Foundation.mobi").write_bytes(b"")
    (library_root / "Nonfiction" / "Only Here.mobi").write_bytes(b"")
    ids = set(library_scan.scan_library(library_root))
    assert ids == LIBRARY_BOOK_IDS | {"Nonfiction/Only Here.mobi"}


def test_scan_library_text_and_word_files(library_root):
    for name in (
        "Notes/a.txt", "Notes/b.md", "Notes/c.MARKDOWN", "Notes/d.docx",
        "Notes/d.txt",  # the same as d.docx
        "Notes/e.pdf", "Notes/e.txt",  # the same as e.pdf
        "Notes/~$d.docx", "Notes/.hidden.txt", "Notes/.obsidian/x.md",  # not books
        "Notes/old.doc",
    ):
        path = library_root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    ids = {i for i in library_scan.scan_library(library_root) if i.startswith("Notes/")}
    assert ids == {"Notes/a.txt", "Notes/b.md", "Notes/c.MARKDOWN", "Notes/d.docx", "Notes/e.pdf"}


def test_scan_library_sorted_case_insensitively(library_root):
    ids = library_scan.scan_library(library_root)
    assert ids == sorted(ids, key=str.lower)


def test_scan_library_empty_folder(tmp_path):
    empty = tmp_path / "empty-library"
    empty.mkdir()
    assert library_scan.scan_library(empty) == []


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


@pytest.mark.parametrize("book_id", [r"\\10.0.2.2\share\x.pdf", "C:/Windows/win.ini", r"C:secret.pdf", r"\Windows\win.ini"])
def test_resolve_book_path_rejects_windows_anchored_id_without_io(book_id, library_root, monkeypatch):
    def no_io(*_a, **_k):
        raise AssertionError("realpath() called on a Windows-anchored id")

    monkeypatch.setattr(library_scan.os.path, "realpath", no_io)
    with pytest.raises(library_scan.LibraryScanError, match="invalid library book id"):
        library_scan.resolve_book_path(library_root, book_id, windows=True)


def test_resolve_book_path_linux_allows_colon_names(library_root):
    (library_root / "C:notes.pdf").write_bytes(b"%PDF-1.4")
    assert library_scan.resolve_book_path(library_root, "C:notes.pdf", windows=False).name == "C:notes.pdf"


def test_resolve_book_path_rejects_empty_id(library_root):
    with pytest.raises(library_scan.LibraryScanError):
        library_scan.resolve_book_path(library_root, "")


# ---- fake extraction (sync tests don't need the real pipeline) -----------


async def _fake_run_extraction(*, db, bus, doc_id, doc_dir, source_file_path, opts_dict, engines=None, scheduler=None):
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
def fake_extraction(monkeypatch):
    monkeypatch.setattr(documents_service, "run_extraction", _fake_run_extraction)


async def _configure_library(client, monkeypatch, library_root, tmp_path) -> None:
    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    r = await client.put("/api/settings", json={"library_folder_path": str(library_root)})
    assert r.status_code == 200, r.text


async def _wait_until_all_ready(client) -> list[dict]:
    docs: list[dict] = []
    for _ in range(50):
        r = await client.get("/api/docs")
        docs = r.json()
        if docs and all(d["status"] == "ready" for d in docs):
            break
        await asyncio.sleep(0.05)
    return docs


# ---- router: POST /api/library/sync ---------------------------------------


async def test_sync_library_not_configured_400(client):
    r = await client.post("/api/library/sync")
    assert r.status_code == 400
    assert "not configured" in r.json()["detail"].lower()


async def test_sync_library_unresolvable_400(client, monkeypatch, library_root, tmp_path):
    await _configure_library(client, monkeypatch, library_root, tmp_path)
    monkeypatch.delenv("HOST_HOME", raising=False)
    r = await client.post("/api/library/sync")
    assert r.status_code == 400
    assert "HOST_HOME" in r.json()["detail"]


async def test_sync_library_not_a_directory_400(client, monkeypatch, library_root, tmp_path):
    await _configure_library(client, monkeypatch, library_root, tmp_path)
    # The folder existed (and validated) when Settings saved it -- simulate
    # it having since been replaced by a plain file.
    shutil.rmtree(library_root)
    library_root.write_text("no longer a folder")
    r = await client.post("/api/library/sync")
    assert r.status_code == 400


async def test_sync_library_imports_every_book_including_nested(
    client, monkeypatch, library_root, tmp_path, fake_extraction
):
    await _configure_library(client, monkeypatch, library_root, tmp_path)

    r = await client.post("/api/library/sync")
    assert r.status_code == 200, r.text
    assert r.json() == {"imported": 3, "skipped": 0, "total": 3, "errors": 0, "deduplicated": 0, "positions_updated": 0, "moved": 0}

    docs = await _wait_until_all_ready(client)
    assert len(docs) == 3
    assert {d["library_book_id"] for d in docs} == LIBRARY_BOOK_IDS
    assert {d["filename"] for d in docs} == {"Foundation.epub", "Second Foundation.epub", "Report.PDF"}


async def test_sync_library_reads_a_book_by_its_content(
    client, monkeypatch, library_root, tmp_path, fake_extraction
):
    """#204: an EPUB named `.pdf` in the library folder is read as an EPUB."""
    (library_root / "Nonfiction" / "Report.PDF").write_bytes(_build_epub_bytes())
    await _configure_library(client, monkeypatch, library_root, tmp_path)

    r = await client.post("/api/library/sync")
    assert r.status_code == 200, r.text
    docs = await _wait_until_all_ready(client)
    report = next(d for d in docs if d["library_book_id"].endswith("Report.PDF"))
    assert report["filename"] == "Report.epub"
    assert report["format"] == "epub"
    assert [p.name for p in (get_docs_dir() / report["id"]).glob("source.*")] == ["source.epub"]


async def test_sync_library_idempotent(client, monkeypatch, library_root, tmp_path, fake_extraction):
    await _configure_library(client, monkeypatch, library_root, tmp_path)

    r1 = await client.post("/api/library/sync")
    assert r1.json() == {"imported": 3, "skipped": 0, "total": 3, "errors": 0, "deduplicated": 0, "positions_updated": 0, "moved": 0}
    await _wait_until_all_ready(client)

    r2 = await client.post("/api/library/sync")
    assert r2.json() == {"imported": 0, "skipped": 3, "total": 3, "errors": 0, "deduplicated": 0, "positions_updated": 0, "moved": 0}

    r = await client.get("/api/docs")
    assert len(r.json()) == 3  # no duplicates


async def test_sync_library_concurrent_calls_import_each_book_once(
    client, monkeypatch, library_root, tmp_path, fake_extraction
):
    # Settings save + "Rescan now" + startup sync used to overlap and
    # each import the same books; syncs are now serialized per app.
    await _configure_library(client, monkeypatch, library_root, tmp_path)

    results = await asyncio.gather(*(client.post("/api/library/sync") for _ in range(3)))
    bodies = [r.json() for r in results]
    assert sum(b["imported"] for b in bodies) == 3
    assert all(b["total"] == 3 and b["errors"] == 0 for b in bodies)

    docs = await _wait_until_all_ready(client)
    assert sorted(d["library_book_id"] for d in docs) == sorted(LIBRARY_BOOK_IDS)


async def test_sync_library_removes_duplicate_imports(
    client, monkeypatch, library_root, tmp_path, fake_extraction
):
    from app.config import get_docs_dir

    await _configure_library(client, monkeypatch, library_root, tmp_path)
    r = await client.post("/api/library/sync")
    assert r.json()["imported"] == 3
    docs = await _wait_until_all_ready(client)
    keep = next(d for d in docs if d["library_book_id"] == "Fiction/Foundation.epub")

    # Fake the pre-lock bug: two extra rows for one book, one still
    # extracting and one ready-but-newer. The original ready doc must win.
    db = client.app.state.db
    for dup_id, status in (("doc-dup-extracting", "extracting"), ("doc-dup-ready", "ready")):
        (get_docs_dir() / dup_id).mkdir(parents=True, exist_ok=True)
        await write(
            db,
            "INSERT INTO documents (id, filename, title, status, created_at, library_book_id) "
            "SELECT ?, filename, title, ?, '2999-01-01T00:00:00Z', library_book_id "
            "FROM documents WHERE id = ?",
            (dup_id, status, keep["id"]),
        )
    assert len((await client.get("/api/docs")).json()) == 5

    r = await client.post("/api/library/sync")
    assert r.json() == {"imported": 0, "skipped": 3, "total": 3, "errors": 0, "deduplicated": 2, "positions_updated": 0, "moved": 0}
    docs = (await client.get("/api/docs")).json()
    assert len(docs) == 3
    assert {d["id"] for d in docs} >= {keep["id"]}
    assert not (get_docs_dir() / "doc-dup-extracting").exists()
    assert not (get_docs_dir() / "doc-dup-ready").exists()


async def test_sync_library_keeps_a_renamed_or_moved_book(
    client, monkeypatch, library_root, tmp_path, fake_extraction
):
    """#222: a book renamed, or moved into another folder, is matched to its
    new file by content and keeps its document (position, bookmarks, audio),
    instead of being imported again beside a book whose file is gone."""
    await _configure_library(client, monkeypatch, library_root, tmp_path)
    await client.post("/api/library/sync")
    docs = await _wait_until_all_ready(client)
    ids = {d["library_book_id"]: d["id"] for d in docs}

    (library_root / "Authors" / "Someone").mkdir(parents=True)
    (library_root / "Nonfiction" / "Report.PDF").rename(library_root / "Authors" / "Someone" / "The Report.pdf")
    (library_root / "Fiction" / "Foundation.epub").rename(library_root / "Fiction" / "Foundation (1951).epub")
    r = await client.post("/api/library/sync")
    assert r.json() == {
        "imported": 0, "skipped": 1, "total": 3, "errors": 0, "deduplicated": 0, "positions_updated": 0, "moved": 2,
    }
    docs = (await client.get("/api/docs")).json()
    assert len(docs) == 3
    by_id = {d["id"]: d for d in docs}
    assert by_id[ids["Nonfiction/Report.PDF"]]["library_book_id"] == "Authors/Someone/The Report.pdf"
    assert by_id[ids["Nonfiction/Report.PDF"]]["filename"] == "The Report.pdf"
    assert by_id[ids["Fiction/Foundation.epub"]]["library_book_id"] == "Fiction/Foundation (1951).epub"

    # The next sync finds nothing new.
    r = await client.post("/api/library/sync")
    assert r.json()["imported"] == 0 and r.json()["moved"] == 0 and r.json()["skipped"] == 3


async def test_sync_library_imports_a_changed_file_and_leaves_a_trashed_book(
    client, monkeypatch, library_root, tmp_path, fake_extraction
):
    """Only the same content counts as the same book, and a book in the
    trash isn't moved: emptying the trash deletes its file in the folder."""
    await _configure_library(client, monkeypatch, library_root, tmp_path)
    await client.post("/api/library/sync")
    docs = await _wait_until_all_ready(client)
    ids = {d["library_book_id"]: d["id"] for d in docs}

    report = library_root / "Nonfiction" / "Report.PDF"
    (library_root / "Nonfiction" / "Report v2.PDF").write_bytes(report.read_bytes() + b"\n%% edited\n")
    report.unlink()
    assert (await client.delete(f"/api/docs/{ids['Fiction/Foundation.epub']}")).status_code in (200, 204)
    (library_root / "Fiction" / "Foundation.epub").rename(library_root / "Fiction" / "Renamed.epub")
    r = await client.post("/api/library/sync")
    assert r.json()["moved"] == 0 and r.json()["imported"] == 2
    docs = (await client.get("/api/docs")).json()
    old = next(d for d in docs if d["id"] == ids["Nonfiction/Report.PDF"])
    assert old["library_book_id"] == "Nonfiction/Report.PDF"


async def test_sync_library_skips_unreadable_entry_without_failing(
    client, monkeypatch, library_root, tmp_path, fake_extraction
):
    await _configure_library(client, monkeypatch, library_root, tmp_path)

    original_copy = library_sync._copy_book

    def flaky_copy(src, dst, progress):
        if Path(src).name == "Foundation.epub":
            raise OSError("simulated unreadable file")
        return original_copy(src, dst, progress)

    monkeypatch.setattr(library_sync, "_copy_book", flaky_copy)

    r = await client.post("/api/library/sync")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body == {"imported": 2, "skipped": 0, "total": 3, "errors": 1, "deduplicated": 0, "positions_updated": 0, "moved": 0}

    docs = await _wait_until_all_ready(client)
    assert len(docs) == 2
    assert "Fiction/Foundation.epub" not in {d["library_book_id"] for d in docs}


# ---- startup auto-sync (app/main.py's lifespan) ---------------------------


async def test_startup_sync_noop_when_not_configured(client):
    """The default fixture DB has no `library_folder_path` configured --
    the `client` fixture already ran the lifespan to get here, so this is
    just asserting no task was ever created."""
    assert client.app.state.library_sync_task is None


async def test_startup_sync_imports_when_configured(data_dir, monkeypatch, library_root, tmp_path):
    """Unlike every other test here, the library folder must be configured
    in the DB *before* the app's lifespan runs (the startup sync only
    fires once, at lifespan entry) -- so this doesn't use the `client`
    fixture (which already drives the lifespan before the test body runs);
    it seeds the DB directly first, then drives the lifespan itself."""
    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    monkeypatch.setattr(documents_service, "run_extraction", _fake_run_extraction)

    from app.config import get_db_path
    from app.db import open_db

    seed_db = await open_db(get_db_path())
    await write(
        seed_db,
        "UPDATE settings SET library_folder_path = ? WHERE id = 1", (str(library_root),)
    )
    await seed_db.close()

    from app.main import app

    async with app.router.lifespan_context(app):
        assert app.state.library_sync_task is not None
        await asyncio.wait_for(app.state.library_sync_task, timeout=10.0)

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as ac:
            docs: list[dict] = []
            for _ in range(50):
                r = await ac.get("/api/docs")
                docs = r.json()
                if docs and all(d["status"] == "ready" for d in docs):
                    break
                await asyncio.sleep(0.05)
            assert {d["library_book_id"] for d in docs} == LIBRARY_BOOK_IDS


def test_scan_skips_linked_folders_but_keeps_linked_files(tmp_path):
    """A folder link back up the tree (an NTFS junction on Windows, which
    `rglob` used to follow) must not list every book once per level; a
    link to a single book file still counts, as it always did."""
    from app.services import library_scan

    lib = tmp_path / "lib"
    (lib / "sub").mkdir(parents=True)
    (lib / "sub" / "a.pdf").write_bytes(b"%PDF-1.4")
    (lib / "sub" / "loop").symlink_to(lib, target_is_directory=True)
    (tmp_path / "elsewhere.epub").write_bytes(b"PK")
    (lib / "linked.epub").symlink_to(tmp_path / "elsewhere.epub")
    assert library_scan.scan_library(lib) == ["linked.epub", "sub/a.pdf"]
    assert library_scan.resolve_book_path(lib, "sub/a.pdf") == (lib / "sub" / "a.pdf").resolve()
