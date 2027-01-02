"""Author / series metadata: detection from the source file, the
metadata-only backfill, "Edit details" overrides, and re-extract safety."""

from __future__ import annotations

import zipfile

import pytest

from app import config
from app.services import book_details
from tests.dbwrite import write

CONTAINER = (
    '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
    '<rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/>'
    "</rootfiles></container>"
)
OPF = (
    '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="i">'
    '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="i">x</dc:identifier>'
    "<dc:title>T</dc:title><dc:creator>Ann Author</dc:creator>"
    '<meta name="calibre:series" content="Saga"/><meta name="calibre:series_index" content="4"/>'
    '</metadata><manifest><item id="c" href="c.xhtml" media-type="application/xhtml+xml"/></manifest>'
    '<spine><itemref idref="c"/></spine></package>'
)


def write_epub(path):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", CONTAINER)
        zf.writestr("content.opf", OPF)
        zf.writestr("c.xhtml", "<html><body><p>Hi there.</p></body></html>")


async def add_doc(client, doc_id="d1", **cols):
    db = client.app.state.db
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) VALUES (?,?,?,?,?)",
        (doc_id, "T", "f.epub", "ready", "now"),
    )
    for k, v in cols.items():
        await write(db, f"UPDATE documents SET {k} = ? WHERE id = ?", (v, doc_id))


async def test_listing_has_effective_fields(client):
    await add_doc(client, author="A. Writer", series="Saga", series_index=2.0)
    doc = (await client.get("/api/docs/d1")).json()
    assert (doc["author"], doc["series"], doc["series_index"]) == ("A. Writer", "Saga", 2.0)


async def test_no_series_means_no_index(client):
    await add_doc(client, series_index=3.0)
    doc = (await client.get("/api/docs/d1")).json()
    assert doc["series"] is None and doc["series_index"] is None and doc["author"] is None


async def test_edit_details_override_and_clear(client):
    await add_doc(client, author="Detected", series="Saga", series_index=2.0)
    r = await client.patch(
        "/api/docs/d1/details",
        json={"title": "New Title", "author": "Me", "series": "Other", "series_index": 5},
    )
    assert r.status_code == 200
    d = r.json()
    assert (d["title"], d["author"], d["series"], d["series_index"]) == ("New Title", "Me", "Other", 5.0)

    # Typing the detected value back drops the override.
    d = (await client.patch("/api/docs/d1/details", json={"author": "Detected"})).json()
    assert d["author"] == "Detected"
    cur = await client.app.state.db.execute("SELECT author_override FROM documents WHERE id='d1'")
    assert (await cur.fetchone())[0] is None

    # Clearing beats the detected value.
    d = (await client.patch("/api/docs/d1/details", json={"series": "", "series_index": None})).json()
    assert d["series"] is None and d["series_index"] is None
    assert d["author"] == "Detected"  # untouched fields stay


async def test_edit_details_rejects_empty_title(client):
    await add_doc(client)
    assert (await client.patch("/api/docs/d1/details", json={"title": "  "})).status_code == 400
    assert (await client.patch("/api/docs/nope/details", json={"author": "x"})).status_code == 404


async def test_title_override_survives_reextract_rule():
    from app.services.extraction import resolve_title

    assert resolve_title("Mine", "From PDF", "Mine") == "Mine"
    assert resolve_title("stem", "From PDF") == "From PDF"


async def test_backfill_reads_source_metadata_only(client):
    await add_doc(client, "e1")
    await add_doc(client, "nosrc")
    d = config.get_docs_dir() / "e1"
    d.mkdir(parents=True, exist_ok=True)
    write_epub(d / "source.epub")

    db = client.app.state.db
    assert await book_details.backfill(db, config.get_docs_dir()) == 1
    doc = (await client.get("/api/docs/e1")).json()
    assert (doc["author"], doc["series"], doc["series_index"]) == ("Ann Author", "Saga", 4.0)
    cur = await db.execute("SELECT metadata_version FROM documents WHERE id='nosrc'")
    assert (await cur.fetchone())[0] == book_details.METADATA_VERSION  # not retried forever
    assert await book_details.backfill(db, config.get_docs_dir()) == 0


async def test_startup_cleans_leftover_pdf_titles_and_authors(client):
    from app.services.startup_repairs import backfill_titles

    db = client.app.state.db
    junk = "Microsoft Word - 10000.doc"
    await add_doc(client, "junk", title=junk, filename="Common Stocks.pdf", author="Administrator", metadata_version=1)
    await add_doc(client, "mine", title="Document", title_override="Document", filename="x.pdf", author="Ann",
                  author_override="Administrator", metadata_version=1)
    await add_doc(client, "epub", title="Document", filename="y.epub", author="Administrator", metadata_version=1)
    # Its old text.json still has the leftover: the next start must not bring it back.
    d = config.get_docs_dir() / "junk"
    d.mkdir(parents=True, exist_ok=True)
    (d / "text.json").write_text('{"title": "Microsoft Word - 10000.doc"}')

    assert await backfill_titles(db, config.get_docs_dir()) == 1
    assert await backfill_titles(db, config.get_docs_dir()) == 0
    await book_details.backfill(db, config.get_docs_dir())

    async def shown(doc_id):
        doc = (await client.get(f"/api/docs/{doc_id}")).json()
        return doc["title"], doc["author"]

    assert await shown("junk") == ("Common Stocks", None)
    assert await shown("mine") == ("Document", "Administrator")
    assert await shown("epub") == ("Document", "Administrator")


@pytest.mark.parametrize("sender", [{"x-kotoba-client": "cli"}, {"x-kotoba-device-id": "phone-1"}])
async def test_only_others_make_the_window_fetch_books_again(client, monkeypatch, sender):
    """`kotoba books edit` (ADR 55) and the phone; the window's own edits don't need it."""
    await add_doc(client)
    seen = []

    async def publish(topic, event, data):
        seen.append((event, data))

    monkeypatch.setattr(client.app.state.bus, "publish", publish)
    for path, body in (("details", {"author": "A"}), ("settings", {"finished": True})):
        assert (await client.patch(f"/api/docs/d1/{path}", json=body)).status_code == 200
        assert ("settings.changed", {"reason": "books"}) not in seen
        r = await client.patch(f"/api/docs/d1/{path}", json=body, headers=sender)
        assert r.status_code == 200
        # Not always the last one: engines tell how they are in between.
        assert ("settings.changed", {"reason": "books"}) in seen
        seen.clear()
