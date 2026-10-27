"""Unit tests for `textpipe.covers` -- PDF page-0 rendering and EPUB
cover-image resolution (the four fallback strategies), plus the
defensive "never raises, returns None on any failure" contract both
functions promise.

None of `samples/*.epub` happen to declare a real cover image (checked
against `outline.epub`/`outline-images.epub`/etc. -- none set an OPF
`<meta name="cover">`, an EPUB3 `cover-image` manifest property, a
`<guide>` `type="cover"` reference, or embed an image in their very first
spine document), so the four EPUB resolution-path tests build small
purpose-built fixtures with `tests/epub_builder.py`, the same way
`test_epub.py` does for its own.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from textpipe import covers
from textpipe.epub_reader import open_epub

from .conftest import SAMPLES_DIR
from .epub_builder import Doc, Res, write_epub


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
# extract_epub_cover -- four resolution paths
# --------------------------------------------------------------------------


def test_epub_cover_via_opf_meta_declaration(tmp_path):
    """Path 1: `<meta name="cover" content="<item-id>"/>` in the OPF
    metadata, pointing at a plain (not `cover-image`-flagged) manifest
    image item."""
    out = write_epub(
        tmp_path / "meta.epub",
        [Doc("d1", "d1.xhtml", "<p>Hello.</p>")],
        resources=[Res("coverimg", "images/cover.png", "image/png", _png_bytes())],
        cover_meta_id="coverimg",
    )

    result = covers.extract_epub_cover(out)
    assert result is not None
    data, ext = result
    assert ext == "png"
    assert len(data) > 0


def test_epub_cover_via_manifest_cover_image_property(tmp_path):
    """Path 2: EPUB3-style `properties="cover-image"` on the manifest
    item -- no `<meta name="cover">` declared at all."""
    out = write_epub(
        tmp_path / "prop.epub",
        [Doc("d1", "d1.xhtml", "<p>Hello.</p>")],
        resources=[Res("coverimg", "images/cover.png", "image/png", _png_bytes(), properties="cover-image")],
    )

    # Confirm the fixture really exercises path 2 (not path 1 or 3).
    with open_epub(out) as book:
        assert not book.cover_meta_ids
        assert [i.id for i in book.items if i.is_cover_image] == ["coverimg"]

    result = covers.extract_epub_cover(out)
    assert result is not None
    data, ext = result
    assert ext == "png"
    assert len(data) > 0


def test_epub_cover_via_guide_pointing_at_image_directly(tmp_path):
    """Path 3a: an EPUB2 `<guide><reference type="cover" href="..."/>`
    whose href names a raster-image manifest item directly (no cover-page
    wrapper document in between). Not reachable via spine traversal --
    the image is only ever referenced through the guide -- so this only
    passes if the guide strategy itself resolves it."""
    out = write_epub(
        tmp_path / "guide_image.epub",
        [Doc("d1", "d1.xhtml", "<p>Hello.</p>")],
        resources=[Res("coverimg", "images/cover.png", "image/png", _png_bytes())],
        guide=[("cover", "images/cover.png")],
    )

    result = covers.extract_epub_cover(out)
    assert result is not None
    data, ext = result
    assert ext == "png"
    assert len(data) > 0


def test_epub_cover_via_guide_pointing_at_cover_page_with_img(tmp_path):
    """Path 3b (the common case): the guide href names an XHTML "cover
    page" wrapper document -- not itself in the spine, so only the guide
    can lead to it -- which is parsed in turn for its first `<img src>`."""
    out = write_epub(
        tmp_path / "guide_page_img.epub",
        [
            Doc("cover", "cover.xhtml", '<img src="images/cover.png" alt="cover"/>', in_spine=False),
            Doc("d1", "d1.xhtml", "<p>Hello.</p>"),
        ],
        resources=[Res("coverimg", "images/cover.png", "image/png", _png_bytes())],
        guide=[("cover", "cover.xhtml")],
    )

    result = covers.extract_epub_cover(out)
    assert result is not None
    data, ext = result
    assert ext == "png"
    assert len(data) > 0


def test_epub_cover_via_guide_pointing_at_cover_page_with_inline_svg_image(tmp_path):
    """Path 3b via the classic Calibre-style cover page markup: an inline
    SVG wrapping the raster image as `<image xlink:href>` rather than a
    plain `<img>`."""
    svg_body = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        'width="600" height="800" viewBox="0 0 600 800">'
        '<image width="600" height="800" xlink:href="images/cover.png"/>'
        "</svg>"
    )
    out = write_epub(
        tmp_path / "guide_page_svg.epub",
        [
            Doc("cover", "cover.xhtml", svg_body, in_spine=False),
            Doc("d1", "d1.xhtml", "<p>Hello.</p>"),
        ],
        resources=[Res("coverimg", "images/cover.png", "image/png", _png_bytes())],
        guide=[("cover", "cover.xhtml")],
    )

    result = covers.extract_epub_cover(out)
    assert result is not None
    data, ext = result
    assert ext == "png"
    assert len(data) > 0


def test_epub_cover_guide_dangling_href_falls_through_to_next_strategy(tmp_path):
    """A `<guide>` cover reference whose href doesn't resolve to any real
    manifest item (dangling/broken) must not raise and must not win
    outright -- it falls through to the next strategy (here, the
    first-spine-image fallback)."""
    out = write_epub(
        tmp_path / "guide_broken.epub",
        [Doc("d1", "d1.xhtml", '<p><img src="images/pic.png"/></p>')],
        resources=[Res("pic", "images/pic.png", "image/png", _png_bytes())],
        guide=[("cover", "images/does-not-exist.png")],
    )

    result = covers.extract_epub_cover(out)
    assert result is not None
    data, ext = result
    assert ext == "png"
    assert len(data) > 0


def test_epub_cover_opf_meta_outranks_guide(tmp_path):
    """Ordering: a book declaring both a `<meta name="cover">` and a
    `<guide>` cover reference, pointing at two different images, must use
    the `<meta name="cover">` one -- the guide is an explicit authored
    hint, but formal metadata still outranks it."""
    out = write_epub(
        tmp_path / "meta_and_guide.epub",
        [Doc("d1", "d1.xhtml", "<p>Hello.</p>")],
        resources=[
            Res("metacover", "images/meta.png", "image/png", _png_bytes((100, 100), (10, 20, 30))),
            Res("guidecover", "images/guide.png", "image/png", _png_bytes((300, 400), (200, 30, 30))),
        ],
        cover_meta_id="metacover",
        guide=[("cover", "images/guide.png")],
    )

    result = covers.extract_epub_cover(out)
    assert result is not None
    data, ext = result
    with Image.open(io.BytesIO(data)) as im:
        assert im.size == (100, 100)


def test_epub_cover_via_first_spine_document_image_fallback(tmp_path):
    """Path 4: no cover metadata/property/guide at all -- falls back to
    the first raster image referenced by the first spine CONTENT document
    (not the nav document, which is always spine[0])."""
    out = write_epub(
        tmp_path / "spine.epub",
        [Doc("d1", "d1.xhtml", '<p><img src="images/pic.png" alt="a pic"/></p>')],
        resources=[Res("pic", "images/pic.png", "image/png", _png_bytes())],
    )

    result = covers.extract_epub_cover(out)
    assert result is not None
    data, ext = result
    assert ext == "png"
    assert len(data) > 0


def test_epub_cover_only_consults_first_spine_document_not_later_ones(tmp_path):
    """A cover must not be pulled from chapter 2 just because chapter 1
    (the actual first spine content document) has no image -- that would
    be a much worse guess than no cover at all."""
    out = write_epub(
        tmp_path / "spine2.epub",
        [
            Doc("d1", "d1.xhtml", "<p>No image here.</p>"),
            Doc("d2", "d2.xhtml", '<p><img src="images/pic.png"/></p>'),
        ],
        resources=[Res("pic", "images/pic.png", "image/png", _png_bytes())],
    )

    assert covers.extract_epub_cover(out) is None


def test_epub_no_cover_anywhere_returns_none(tmp_path):
    out = write_epub(tmp_path / "none.epub", [Doc("d1", "d1.xhtml", "<p>Just text, no images anywhere.</p>")])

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
