"""Unit tests for `textpipe.covers` -- PDF page-0 rendering and EPUB
cover-image resolution (the three fallback strategies), plus the
defensive "never raises, returns None on any failure" contract both
functions promise.

None of `samples/*.epub` happen to declare a real cover image (checked
against `outline.epub`/`outline-images.epub`/etc. -- none set an OPF
`<meta name="cover">`, an EPUB3 `cover-image` manifest property, or embed
an image in their very first spine document), so the three EPUB
resolution-path tests build small purpose-built fixtures with `ebooklib`,
the same way `test_epub.py` already does for its own fixtures.
"""

from __future__ import annotations

import io
from collections import OrderedDict
from pathlib import Path

import pytest
from ebooklib import epub
from PIL import Image

from textpipe import covers

from .conftest import SAMPLES_DIR


def _png_bytes(size: tuple[int, int] = (300, 200), color=(200, 30, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


# --------------------------------------------------------------------------
# extract_pdf_cover
# --------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["outline.pdf", "paper.pdf", "book.pdf", "scanned.pdf"])
def test_pdf_cover_renders_non_empty_bytes(name):
    result = covers.extract_pdf_cover(SAMPLES_DIR / name)
    assert result is not None
    data, ext = result
    assert ext == "png"
    assert len(data) > 0
    # Actually decodable, and within the cover thumbnail size cap.
    with Image.open(io.BytesIO(data)) as im:
        assert max(im.size) <= covers.COVER_MAX_DIMENSION


def test_pdf_cover_missing_file_returns_none():
    assert covers.extract_pdf_cover(Path("/no/such/file.pdf")) is None


def test_pdf_cover_corrupt_file_returns_none(tmp_path):
    bad = tmp_path / "corrupt.pdf"
    bad.write_bytes(b"not actually a pdf")
    assert covers.extract_pdf_cover(bad) is None


# --------------------------------------------------------------------------
# extract_epub_cover -- three resolution paths
# --------------------------------------------------------------------------


def _base_book(uid: str, title: str) -> epub.EpubBook:
    book = epub.EpubBook()
    book.set_identifier(uid)
    book.set_title(title)
    book.set_language("en")
    return book


def _html_doc(uid: str, file_name: str, body: str) -> epub.EpubHtml:
    doc = epub.EpubHtml(uid=uid, file_name=file_name, lang="en")
    doc.content = body
    return doc


def test_epub_cover_via_opf_meta_declaration(tmp_path):
    """Path 1: `<meta name="cover" content="<item-id>"/>` in the OPF
    metadata, pointing at a plain (not `cover-image`-flagged) manifest
    image item."""
    book = _base_book("t-meta", "Meta Cover Book")
    doc = _html_doc("d1", "d1.xhtml", "<p>Hello.</p>")
    cover_img = epub.EpubItem(
        uid="coverimg", file_name="images/cover.png", media_type="image/png", content=_png_bytes()
    )
    book.add_item(cover_img)
    book.add_item(doc)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", doc]
    book.add_metadata(None, "meta", "", OrderedDict([("name", "cover"), ("content", "coverimg")]))

    out = tmp_path / "meta.epub"
    epub.write_epub(str(out), book)

    result = covers.extract_epub_cover(out)
    assert result is not None
    data, ext = result
    assert ext == "png"
    assert len(data) > 0


def test_epub_cover_via_manifest_cover_image_property(tmp_path):
    """Path 2: EPUB3-style `properties="cover-image"` on the manifest
    item -- no `<meta name="cover">` declared at all. Round-tripping
    through `write_epub`/`read_epub` turns this into an `EpubCover` item
    (`get_type() == ebooklib.ITEM_COVER`) on read."""
    book = _base_book("t-prop", "Property Cover Book")
    doc = _html_doc("d1", "d1.xhtml", "<p>Hello.</p>")
    cover_img = epub.EpubItem(
        uid="coverimg", file_name="images/cover.png", media_type="image/png", content=_png_bytes()
    )
    cover_img.properties = ["cover-image"]
    book.add_item(cover_img)
    book.add_item(doc)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", doc]

    out = tmp_path / "prop.epub"
    epub.write_epub(str(out), book)

    # Confirm the fixture actually round-trips to ITEM_COVER (i.e. this
    # test exercises path 2, not path 1 or 3) before checking our result.
    import ebooklib

    reread = epub.read_epub(str(out))
    assert any(item.get_type() == ebooklib.ITEM_COVER for item in reread.get_items())
    assert not reread.get_metadata("OPF", "cover")

    result = covers.extract_epub_cover(out)
    assert result is not None
    data, ext = result
    assert ext == "png"
    assert len(data) > 0


def test_epub_cover_via_first_spine_document_image_fallback(tmp_path):
    """Path 3: no cover metadata/property at all -- falls back to the
    first raster image referenced by the first spine CONTENT document
    (not the nav document, which is always spine[0])."""
    book = _base_book("t-spine", "Spine Fallback Book")
    doc = _html_doc("d1", "d1.xhtml", '<p><img src="images/pic.png" alt="a pic"/></p>')
    pic = epub.EpubItem(uid="pic", file_name="images/pic.png", media_type="image/png", content=_png_bytes())
    book.add_item(pic)
    book.add_item(doc)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", doc]

    out = tmp_path / "spine.epub"
    epub.write_epub(str(out), book)

    result = covers.extract_epub_cover(out)
    assert result is not None
    data, ext = result
    assert ext == "png"
    assert len(data) > 0


def test_epub_cover_only_consults_first_spine_document_not_later_ones(tmp_path):
    """A cover must not be pulled from chapter 2 just because chapter 1
    (the actual first spine content document) has no image -- that would
    be a much worse guess than no cover at all."""
    book = _base_book("t-spine2", "No Cover In First Doc")
    doc1 = _html_doc("d1", "d1.xhtml", "<p>No image here.</p>")
    doc2 = _html_doc("d2", "d2.xhtml", '<p><img src="images/pic.png"/></p>')
    pic = epub.EpubItem(uid="pic", file_name="images/pic.png", media_type="image/png", content=_png_bytes())
    book.add_item(pic)
    book.add_item(doc1)
    book.add_item(doc2)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", doc1, doc2]

    out = tmp_path / "spine2.epub"
    epub.write_epub(str(out), book)

    assert covers.extract_epub_cover(out) is None


def test_epub_no_cover_anywhere_returns_none(tmp_path):
    book = _base_book("t-none", "No Cover Book")
    doc = _html_doc("d1", "d1.xhtml", "<p>Just text, no images anywhere.</p>")
    book.add_item(doc)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", doc]

    out = tmp_path / "none.epub"
    epub.write_epub(str(out), book)

    assert covers.extract_epub_cover(out) is None


@pytest.mark.parametrize(
    "name", ["outline.epub", "outline-notoc.epub", "outline-plain.epub", "outline-images.epub", "outline-calibre.epub"]
)
def test_sample_epubs_have_no_cover_or_return_gracefully(name):
    """None of the checked-in sample EPUBs declare a real cover -- this
    just confirms resolution against real, non-fixture files never raises
    and returns a sane (possibly-None) result either way."""
    result = covers.extract_epub_cover(SAMPLES_DIR / name)
    assert result is None or (isinstance(result[0], bytes) and len(result[0]) > 0)


def test_epub_cover_missing_file_returns_none():
    assert covers.extract_epub_cover(Path("/no/such/file.epub")) is None


def test_epub_cover_corrupt_file_returns_none(tmp_path):
    bad = tmp_path / "corrupt.epub"
    bad.write_bytes(b"not a zip, not an epub")
    assert covers.extract_epub_cover(bad) is None
