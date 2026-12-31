"""EPUB upload support for `/api/docs` (see the plan's "Feature: EPUB
input"). The textpipe side (`textpipe.pipeline.run` dispatching on
`.epub`) may not have landed yet when these run, so every test that needs
extraction to actually finish monkeypatches `services.documents.run_extraction`
with a fake that writes a minimal `text.json`/`chunks.json` and flips the
doc to `ready` -- this exercises the API's own upload validation,
`source_path` resolution, and `format` field independently of textpipe.
The one thing this file does NOT fake is EPUB *file* validity -- the
uploaded bytes are always a real (if minimal), well-formed EPUB built with
`zipfile`, or a deliberately broken one for the rejection tests.
"""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from app.config import get_docs_dir
from app.services import documents as documents_service
from tests.dbwrite import write


def _build_epub_bytes(*, include_mimetype: bool = True) -> bytes:
    """A minimal but well-formed EPUB: `mimetype` stored first and
    uncompressed (per the EPUB spec, and per `_is_valid_epub`'s primary
    check), a `META-INF/container.xml` pointing at one OPF, one OPF
    manifesting one XHTML chapter, and that XHTML itself."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        if include_mimetype:
            # ZIP_STORED (uncompressed), written first -- both required by
            # the EPUB spec and checked by `_is_valid_epub`.
            zf.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>""",
        )
        zf.writestr(
            "OEBPS/content.opf",
            """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="bookid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Test Book</dc:title>
    <dc:identifier id="bookid">urn:uuid:00000000-0000-0000-0000-000000000000</dc:identifier>
    <dc:language>en</dc:language>
  </metadata>
  <manifest>
    <item id="chap1" href="chap1.xhtml" media-type="application/xhtml+xml"/>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="chap1"/>
  </spine>
</package>""",
        )
        zf.writestr(
            "OEBPS/chap1.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Chapter 1</title></head>
<body><h1>Chapter 1</h1><p>Hello world.</p></body></html>""",
        )
        zf.writestr(
            "OEBPS/toc.ncx",
            """<?xml version="1.0" encoding="UTF-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap><navPoint id="np1"><navLabel><text>Chapter 1</text></navLabel>
  <content src="chap1.xhtml"/></navPoint></navMap>
</ncx>""",
        )
    return buf.getvalue()


async def _fake_run_extraction(
    *, db, bus, doc_id, doc_dir, source_file_path, opts_dict, engines=None, scheduler=None, keep_text=False
) -> None:
    """Stand-in for `extraction.run_extraction` that skips the real
    (possibly-not-yet-epub-aware) textpipe pipeline entirely: writes a
    trivial `text.json`/`chunks.json` pair and flips the doc straight to
    `ready`, mirroring just enough of the real function's DB/file side
    effects for these tests to exercise upload validation, `source_path`,
    and the `format` field."""
    doc_dir.mkdir(parents=True, exist_ok=True)
    title = opts_dict.get("fallback_title") or "Untitled"
    text_doc = {
        "title": title,
        "page_count": 3,
        "chapters": [
            {"id": "c0", "index": 0, "title": "Chapter 1", "level": 1, "start_page": 0, "block_ids": ["b0"]}
        ],
        "blocks": [
            {
                "id": "b0",
                "chapter_id": "c0",
                "kind": "text",
                "page": 0,
                "skippable": False,
                "text": "Hello world.",
                "char_start": 0,
                "char_end": 12,
                "sentences": [{"id": "b0:s0", "block_id": "b0", "char_start": 0, "char_end": 12}],
            }
        ],
    }
    chunks = [
        {
            "id": "chunk-0",
            "index": 0,
            "chapter_id": "c0",
            "block_id": "b0",
            "sentence_ids": ["b0:s0"],
            "char_start": 0,
            "char_end": 12,
            "text": "Hello world.",
            "normalized_text": "Hello world.",
            "text_hash": "deadbeef",
            "gap_before_ms": 0,
            "is_heading": False,
        }
    ]
    (doc_dir / "text.json").write_text(json.dumps(text_doc), encoding="utf-8")
    (doc_dir / "chunks.json").write_text(json.dumps(chunks), encoding="utf-8")
    await write(
        db,
        "UPDATE documents SET status = 'ready', title = ?, page_count = ?, total_words = ? WHERE id = ?",
        (title, 3, 2, doc_id),
    )
    await bus.publish(
        f"doc:{doc_id}",
        "extract.done",
        {"doc_id": doc_id, "title": title, "page_count": 3, "chapter_count": 1, "chunk_count": 1, "elapsed_s": 0.01},
    )


@pytest.fixture
def fake_extraction(monkeypatch):
    """Swaps `services.documents.run_extraction` for `_fake_run_extraction` so
    upload/reextract tests don't depend on textpipe's EPUB support having
    landed yet."""
    monkeypatch.setattr(documents_service, "run_extraction", _fake_run_extraction)


async def _poll_status(client, doc_id: str, timeout: float = 10.0) -> dict:
    import asyncio
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = await client.get(f"/api/docs/{doc_id}")
        assert r.status_code == 200
        doc = r.json()
        if doc["status"] in ("ready", "failed"):
            return doc
        await asyncio.sleep(0.05)
    raise TimeoutError(f"document {doc_id} did not finish in {timeout}s")


async def test_upload_valid_epub_reaches_ready_with_epub_format(client, fake_extraction):
    epub_bytes = _build_epub_bytes()
    r = await client.post(
        "/api/docs", files={"file": ("book.epub", epub_bytes, "application/epub+zip")}
    )
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["format"] == "epub"
    doc_id = created["id"]

    doc = await _poll_status(client, doc_id)
    assert doc["status"] == "ready", doc
    assert doc["format"] == "epub"
    assert doc["page_count"] == 3

    from app.config import get_docs_dir

    assert (get_docs_dir() / doc_id / "source.epub").exists()
    assert not (get_docs_dir() / doc_id / "source.pdf").exists()

    # library list also reflects the format
    r = await client.get("/api/docs")
    listed = next(d for d in r.json() if d["id"] == doc_id)
    assert listed["format"] == "epub"


async def test_upload_epub_accepts_case_insensitive_extension(client, fake_extraction):
    epub_bytes = _build_epub_bytes()
    r = await client.post(
        "/api/docs", files={"file": ("Book.EPUB", epub_bytes, "application/octet-stream")}
    )
    assert r.status_code == 201, r.text
    assert r.json()["format"] == "epub"


async def test_upload_epub_accepts_by_content_type_with_odd_filename(client, fake_extraction):
    """No `.epub` suffix at all, but the content-type is the EPUB mimetype
    -- per the plan, that alone should be accepted."""
    epub_bytes = _build_epub_bytes()
    r = await client.post(
        "/api/docs", files={"file": ("upload", epub_bytes, "application/epub+zip")}
    )
    assert r.status_code == 201, r.text
    assert r.json()["format"] == "epub"


async def test_upload_epub_missing_mimetype_but_with_container_xml_falls_back_valid(
    client, fake_extraction
):
    """Per the plan's validation rule, a zip missing the `mimetype` entry
    still passes if it contains `META-INF/container.xml` -- the documented
    fallback for slightly-off-but-genuine EPUBs."""
    epub_bytes = _build_epub_bytes(include_mimetype=False)
    r = await client.post(
        "/api/docs", files={"file": ("book.epub", epub_bytes, "application/epub+zip")}
    )
    assert r.status_code == 201, r.text
    assert r.json()["format"] == "epub"


async def test_upload_invalid_epub_zip_with_neither_marker_rejected(client):
    """A zip with no `mimetype` entry AND no `META-INF/container.xml` --
    the actually-invalid case, distinct from the fallback above."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("readme.txt", "just some random zip, not an epub")
    r = await client.post(
        "/api/docs", files={"file": ("book.epub", buf.getvalue(), "application/epub+zip")}
    )
    assert r.status_code == 400, r.text
    assert "not a valid epub" in r.json()["detail"].lower()


async def test_upload_invalid_epub_not_a_zip_at_all_rejected(client):
    r = await client.post(
        "/api/docs", files={"file": ("book.epub", b"this is not a zip file", "application/epub+zip")}
    )
    assert r.status_code == 415, r.text
    assert "not a valid epub" in r.json()["detail"].lower()


MOBI_BYTES = bytes(60) + b"BOOKMOBI" + bytes(100)


@pytest.mark.parametrize(
    "filename, content_type",
    [("Book.MOBI", "application/octet-stream"), ("download", "application/x-mobipocket-ebook")],
)
async def test_upload_mobi_reports_mobi_format(client, fake_extraction, filename, content_type):
    r = await client.post("/api/docs", files={"file": (filename, MOBI_BYTES, content_type)})
    assert r.status_code == 201, r.text
    assert r.json()["format"] == "mobi"
    doc = await _poll_status(client, r.json()["id"])
    assert doc["status"] == "ready", doc


@pytest.mark.parametrize("data", [b"whatever bytes", bytes(60) + b"TEXtREAd" + bytes(100)])
async def test_upload_invalid_mobi_rejected(client, data):
    r = await client.post("/api/docs", files={"file": ("book.mobi", data, "application/x-mobipocket-ebook")})
    assert r.status_code == 415, r.text
    assert "not a valid mobi" in r.json()["detail"].lower()


async def test_upload_other_format_rejected(client):
    r = await client.post("/api/docs", files={"file": ("book.azw3", MOBI_BYTES, "application/octet-stream")})
    assert r.status_code == 400, r.text
    assert "only pdf, epub, mobi, word" in r.json()["detail"].lower()


async def test_pdf_upload_still_reports_pdf_format(client):
    from tests.conftest import OUTLINE_PDF

    with OUTLINE_PDF.open("rb") as f:
        r = await client.post("/api/docs", files={"file": ("outline.pdf", f, "application/pdf")})
    assert r.status_code == 201, r.text
    assert r.json()["format"] == "pdf"


async def test_reextract_works_on_epub_doc(client, fake_extraction):
    epub_bytes = _build_epub_bytes()
    r = await client.post(
        "/api/docs", files={"file": ("book.epub", epub_bytes, "application/epub+zip")}
    )
    doc_id = r.json()["id"]
    before = (await _poll_status(client, doc_id))["text_version"]
    assert isinstance(before, int)
    assert (await client.get(f"/api/docs/{doc_id}")).json()["text_version"] == before

    r = await client.post(f"/api/docs/{doc_id}/reextract")
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "extracting"

    doc = await _poll_status(client, doc_id)
    assert doc["status"] == "ready", doc
    assert doc["format"] == "epub"
    # How the phone knows that its saved copy of the text is an older one.
    assert doc["text_version"] > before


DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _docx() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr("word/document.xml", "<w/>")
    return out.getvalue()


@pytest.mark.parametrize(
    "filename, content_type, data, fmt, stored",
    [
        ("notes.txt", "text/plain", b"Hello there.", "txt", "source.txt"),
        ("Notes.MARKDOWN", "application/octet-stream", b"# Hello", "md", "source.md"),
        ("notes.md", "text/plain", b"# Hello", "md", "source.md"),
        ("report.docx", DOCX_TYPE, _docx(), "docx", "source.docx"),
        ("download", DOCX_TYPE, _docx(), "docx", "source.docx"),
    ],
    ids=["txt", "markdown", "md", "docx", "docx-by-type"],  # a zip has the time in it
)
async def test_upload_text_and_word(client, fake_extraction, filename, content_type, data, fmt, stored):
    r = await client.post("/api/docs", files={"file": (filename, data, content_type)})
    assert r.status_code == 201, r.text
    assert r.json()["format"] == fmt
    assert (get_docs_dir() / r.json()["id"] / stored).read_bytes() == data


@pytest.mark.parametrize(
    "filename, data, message",
    [
        ("photo.txt", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(50), "isn't a text file"),
        ("a.docx", b"not a zip", "not a valid word document"),
        ("a.docx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600), "save it as .docx"),
        ("a.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600), "save it as .docx"),
        ("empty.txt", b"", "this file is empty"),
    ],
)
async def test_upload_unreadable_text_and_word_rejected(client, filename, data, message):
    r = await client.post("/api/docs", files={"file": (filename, data, "application/octet-stream")})
    assert r.status_code in (400, 415)
    assert message in r.json()["detail"].lower()
    assert not any(get_docs_dir().glob("doc-*"))


@pytest.mark.parametrize(
    "filename, fmt", [("book.pdf", "epub"), ("book.txt", "epub"), ("report.epub", "docx"), ("book.mobi", "epub")]
)
async def test_upload_with_the_wrong_extension_is_read_by_content(client, fake_extraction, filename, fmt):
    """#204: the first bytes decide, not the name."""
    data = _docx() if fmt == "docx" else _build_epub_bytes()
    r = await client.post("/api/docs", files={"file": (filename, data, "application/octet-stream")})
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["format"] == fmt
    assert doc["filename"] == f"{filename.rsplit('.', 1)[0]}.{fmt}"
    assert [p.name for p in (get_docs_dir() / doc["id"]).glob("source.*")] == [f"source.{fmt}"]
    assert (await _poll_status(client, doc["id"]))["status"] == "ready"


async def test_pdf_named_epub_is_read_as_pdf(client):
    from tests.conftest import OUTLINE_PDF

    r = await client.post(
        "/api/docs", files={"file": ("outline.epub", OUTLINE_PDF.read_bytes(), "application/epub+zip")}
    )
    assert r.status_code == 201, r.text
    assert r.json()["format"] == "pdf"


async def test_short_file_named_pdf_is_still_refused(client):
    r = await client.post("/api/docs", files={"file": ("tiny.pdf", b"hello", "application/pdf")})
    assert r.status_code == 415, r.text
    assert "not a valid pdf" in r.json()["detail"].lower()
    assert not any(get_docs_dir().glob("doc-*"))


def test_friendly_error_for_a_file_pdfium_cannot_read():
    from app.services.extraction import _friendly_error

    message = _friendly_error("Failed to load document (PDFium: Data format error).")
    assert "can't be read as a pdf" in message.lower()
