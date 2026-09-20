"""Unit tests for epub.py's HTML-to-Box mapping, TOC resolution, and
pipeline.py's format dispatch/stitching gate for EPUB input.

samples/outline.epub / samples/outline-notoc.epub are covered end-to-end
by tests/test_golden.py; these tests exercise smaller, purpose-built EPUBs
(built in-memory with ebooklib) against narrower behavior: per-element
kind mapping, href->page TOC resolution, the no-TOC heading fallback, OPF
metadata, the unsupported-suffix error, and cross-page stitching staying
off for EPUB "pages" (separate spine documents).
"""

from __future__ import annotations

import struct
import zipfile
from pathlib import Path

import pytest
from ebooklib import epub

from textpipe import pipeline
from textpipe.epub import extract_epub
from textpipe.types import PipelineOptions

from .conftest import SAMPLES_DIR


def _write_epub(tmp_path: Path, docs: list[epub.EpubHtml], *, toc=(), name: str = "book.epub") -> Path:
    book = epub.EpubBook()
    book.set_identifier(f"test-{name}")
    book.set_title("Test Book")
    book.set_language("en")
    book.add_author("Test Author")
    for d in docs:
        book.add_item(d)
    book.toc = tuple(toc)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", *docs]
    out = tmp_path / name
    epub.write_epub(str(out), book)
    return out


def _html_doc(uid: str, file_name: str, body: str) -> epub.EpubHtml:
    doc = epub.EpubHtml(uid=uid, title=uid, file_name=file_name, lang="en")
    doc.content = body
    return doc


# --------------------------------------------------------------------------
# Per-element kind mapping
# --------------------------------------------------------------------------


def test_kind_mapping_headings_paragraphs_lists(tmp_path):
    doc = _html_doc(
        "d1",
        "d1.xhtml",
        "<h1>Main Title</h1>"
        "<p>A body paragraph.</p>"
        "<h2>A Section</h2>"
        "<ul><li>First item</li><li>Second item</li></ul>"
        "<h4>Deep heading</h4>",
    )
    path = _write_epub(tmp_path, [doc])
    raw = extract_epub(path)

    boxes = raw.pages[0].boxes
    kinds = [(b.boxclass, b.raw_text, b.header_level) for b in boxes]
    assert kinds == [
        ("title", "Main Title", 1),
        ("text", "A body paragraph.", 0),
        ("section-header", "A Section", 2),
        ("list-item", "First item", 0),
        ("list-item", "Second item", 0),
        ("section-header", "Deep heading", 3),
    ]
    # h1 is the only boxclass "title" -- a later h1 in the same or another
    # document must fall back to "section-header" (see next test).


def test_only_first_h1_in_whole_document_is_title(tmp_path):
    doc1 = _html_doc("d1", "d1.xhtml", "<h1>First Heading</h1><p>Text one.</p>")
    doc2 = _html_doc("d2", "d2.xhtml", "<h1>Second Heading</h1><p>Text two.</p>")
    path = _write_epub(tmp_path, [doc1, doc2])
    raw = extract_epub(path)

    assert raw.pages[0].boxes[0].boxclass == "title"
    assert raw.pages[1].boxes[0].boxclass == "section-header"


def test_kind_mapping_figcaption_footnote_table_metadata(tmp_path):
    doc = _html_doc(
        "d1",
        "d1.xhtml",
        '<section epub:type="copyright-page"><p>All rights reserved.</p></section>'
        "<figure><img src=\"x.png\" alt=\"ignored\"/><figcaption>A caption.</figcaption></figure>"
        '<aside epub:type="footnote"><p>A footnote body.</p></aside>'
        "<table>"
        "<tr><th>A</th><th>B</th></tr>"
        "<tr><td>1</td><td>2</td></tr>"
        "</table>",
    )
    path = _write_epub(tmp_path, [doc])
    raw = extract_epub(path)
    boxes = raw.pages[0].boxes
    kinds = [(b.boxclass, b.raw_text, b.has_table) for b in boxes]
    assert kinds == [
        ("metadata", "All rights reserved.", False),
        ("caption", "A caption.", False),
        ("footnote", "A footnote body.", False),
        ("table", "A · B · 1 · 2", True),
    ]


def test_caption_class_on_p_also_maps_to_caption(tmp_path):
    doc = _html_doc("d1", "d1.xhtml", '<p class="caption">Styled caption text.</p>')
    path = _write_epub(tmp_path, [doc])
    raw = extract_epub(path)
    assert raw.pages[0].boxes[0].boxclass == "caption"


def test_br_becomes_space_and_img_alt_ignored(tmp_path):
    doc = _html_doc("d1", "d1.xhtml", '<p>Line one<br/>Line two <img src="x.png" alt="should not appear"/> end.</p>')
    path = _write_epub(tmp_path, [doc])
    raw = extract_epub(path)
    text = raw.pages[0].boxes[0].raw_text
    assert text == "Line one Line two end."
    assert "should not appear" not in text


def test_nav_and_toc_landmarks_sections_dropped_entirely(tmp_path):
    doc = _html_doc(
        "d1",
        "d1.xhtml",
        "<p>Before.</p>"
        '<nav epub:type="landmarks"><ol><li><a href="d1.xhtml">Should not appear</a></li></ol></nav>'
        '<section epub:type="toc"><p>Also should not appear</p></section>'
        "<p>After.</p>",
    )
    path = _write_epub(tmp_path, [doc])
    raw = extract_epub(path)
    texts = [b.raw_text for b in raw.pages[0].boxes]
    assert texts == ["Before.", "After."]


def test_empty_boxes_skipped(tmp_path):
    doc = _html_doc("d1", "d1.xhtml", "<p>Real text.</p><p>   </p><div></div>")
    path = _write_epub(tmp_path, [doc])
    raw = extract_epub(path)
    assert [b.raw_text for b in raw.pages[0].boxes] == ["Real text."]


# --------------------------------------------------------------------------
# Image extraction (manifest-backed <img>/SVG <image>)
# --------------------------------------------------------------------------


def _png_bytes(color=(200, 50, 50), size=(300, 200)) -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _write_epub_with_image(tmp_path: Path, body: str, *, image_href="images/pic.png", image_bytes=None, media_type="image/png"):
    doc = _html_doc("d1", "d1.xhtml", body)
    img_item = epub.EpubItem(
        uid="img1", file_name=image_href, media_type=media_type, content=image_bytes or _png_bytes()
    )
    book = epub.EpubBook()
    book.set_identifier("test-images")
    book.set_title("Test Images")
    book.set_language("en")
    book.add_item(img_item)
    book.add_item(doc)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", doc]
    out = tmp_path / "book.epub"
    epub.write_epub(str(out), book)
    return out


def _corrupt_zip_entry(path: Path, name: str) -> None:
    """Flips one byte inside `name`'s *compressed data* (never its local
    header) in the zip at `path`, so re-reading it raises
    `zipfile.BadZipFile: Bad CRC-32 for file '<name>'` -- the exact
    real-world failure mode of a truncated/corrupted embedded image in an
    otherwise-valid EPUB. Sizes are untouched, so the zip's structure
    stays intact; only that one entry's content decodes to garbage."""
    data = bytearray(path.read_bytes())
    with zipfile.ZipFile(path) as zf:
        try:
            info = zf.getinfo(name)
        except KeyError:
            # ebooklib's writer stores content under an "EPUB/" prefix.
            info = zf.getinfo(f"EPUB/{name}")
    header_offset = info.header_offset
    fname_len, extra_len = struct.unpack_from("<HH", data, header_offset + 26)
    data_start = header_offset + 30 + fname_len + extra_len
    assert info.compress_size > 0
    flip_at = data_start + info.compress_size // 2
    data[flip_at] ^= 0xFF
    path.write_bytes(bytes(data))


def test_corrupt_image_crc_does_not_abort_extraction(tmp_path):
    """A `Bad CRC-32` on one embedded image must not take down extraction
    for the whole book -- the corrupt item becomes empty bytes (silently
    skipped by `_try_make_image_box`), and the surrounding text is
    unaffected."""
    path = _write_epub_with_image(
        tmp_path,
        '<p>Before the image.</p><img src="images/pic.png" alt="broken"/><p>After the image.</p>',
    )
    _corrupt_zip_entry(path, "images/pic.png")

    raw = extract_epub(path)
    boxes = raw.pages[0].boxes
    assert [b.boxclass for b in boxes] == ["text", "text"]
    assert [b.raw_text for b in boxes] == ["Before the image.", "After the image."]


def test_img_resolved_against_manifest_produces_image_box_before_caption(tmp_path):
    path = _write_epub_with_image(
        tmp_path,
        '<figure><img src="images/pic.png" alt="A red square"/>'
        "<figcaption>Fig. 1.</figcaption></figure>",
    )
    raw = extract_epub(path)
    boxes = raw.pages[0].boxes
    kinds = [b.boxclass for b in boxes]
    assert kinds == ["image", "caption"]
    image_box = boxes[0]
    assert image_box.image_data is not None
    assert image_box.image_ext == "png"
    assert image_box.alt == "A red square"
    assert image_box.img_width == 300
    assert image_box.img_height == 200


def test_dangling_img_reference_produces_no_block(tmp_path):
    """A manifest miss (e.g. outline.epub's own `<figure>` fixture, whose
    `cover-placeholder.png` is never actually added as a manifest item) is
    silently skipped -- no "image" box, no crash."""
    doc = _html_doc("d1", "d1.xhtml", '<p>Text.</p><img src="nowhere.png" alt="gone"/>')
    path = _write_epub(tmp_path, [doc])
    raw = extract_epub(path)
    assert [b.boxclass for b in raw.pages[0].boxes] == ["text"]


def test_tiny_decoration_image_skipped(tmp_path):
    tiny = _png_bytes(size=(20, 20))
    path = _write_epub_with_image(
        tmp_path, '<img src="images/pic.png" alt="tiny"/>', image_bytes=tiny
    )
    raw = extract_epub(path)
    assert raw.pages[0].boxes == []


def test_svg_wrapped_image_skipped_without_cairosvg(tmp_path):
    """An inline SVG `<image xlink:href>` pointing at a real `.svg`
    manifest item is skipped (no `cairosvg` dependency -- see module
    docstring), not crashed on."""
    svg_bytes = b"<svg xmlns='http://www.w3.org/2000/svg'><rect width='10' height='10'/></svg>"
    path = _write_epub_with_image(
        tmp_path,
        '<svg><image xlink:href="images/pic.svg" width="100" height="100"/></svg>',
        image_href="images/pic.svg",
        image_bytes=svg_bytes,
        media_type="image/svg+xml",
    )
    raw = extract_epub(path)
    assert raw.pages[0].boxes == []


def test_duplicate_image_bytes_dedupe_to_same_path(tmp_path):
    """Two <img> tags pointing at manifest items with byte-identical
    content hash to the same `image_path` once `pipeline._finalize_images`
    runs, and only one file is written."""
    data = _png_bytes()
    doc = _html_doc(
        "d1",
        "d1.xhtml",
        '<img src="images/a.png" alt="one"/><img src="images/b.png" alt="two"/>',
    )
    book = epub.EpubBook()
    book.set_identifier("test-dedupe")
    book.set_title("Test Dedupe")
    book.set_language("en")
    book.add_item(epub.EpubItem(uid="imgA", file_name="images/a.png", media_type="image/png", content=data))
    book.add_item(epub.EpubItem(uid="imgB", file_name="images/b.png", media_type="image/png", content=data))
    book.add_item(doc)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", doc]
    out = tmp_path / "book.epub"
    epub.write_epub(str(out), book)

    assets_dir = tmp_path / "images-out"
    document_text, _ = pipeline.run(out, PipelineOptions(), assets_dir=assets_dir)
    image_blocks = [b for b in document_text.blocks if b.kind == "image"]
    assert len(image_blocks) == 2
    assert image_blocks[0].image_path == image_blocks[1].image_path
    assert list(assets_dir.glob("*")).__len__() == 1


def test_metadata_and_footnote_boxes_land_skippable_after_classify():
    """Contract: the "metadata" kind lands skippable (like "footnote"
    already does) once layout.classify runs -- run the real pipeline on
    the committed sample rather than re-deriving classify() by hand."""
    document_text, _ = pipeline.run(SAMPLES_DIR / "outline.epub")
    by_kind = {b.kind: b.skippable for b in document_text.blocks}
    assert by_kind["metadata"] is True
    assert by_kind["footnote"] is True


# --------------------------------------------------------------------------
# TOC -> page resolution
# --------------------------------------------------------------------------


def test_toc_maps_href_to_1_based_spine_page(tmp_path):
    doc1 = _html_doc("d1", "d1.xhtml", "<h1>One</h1><p>Text.</p>")
    doc2 = _html_doc("d2", "d2.xhtml", "<h1>Two</h1><p>Text.</p>")
    toc = (
        epub.Link("d1.xhtml", "One", "d1"),
        epub.Link("d2.xhtml", "Two", "d2"),
    )
    path = _write_epub(tmp_path, [doc1, doc2], toc=toc)
    raw = extract_epub(path)
    assert raw.toc == [(1, "One", 1), (1, "Two", 2)]


def test_toc_anchor_within_document_maps_to_that_documents_page(tmp_path):
    doc1 = _html_doc("d1", "d1.xhtml", "<h1>One</h1><p>Text.</p>")
    doc2 = _html_doc("d2", "d2.xhtml", '<h1 id="mid">Two</h1><p>Text.</p>')
    toc = (epub.Link("d2.xhtml#mid", "Two (anchor)", "d2"),)
    path = _write_epub(tmp_path, [doc1, doc2], toc=toc)
    raw = extract_epub(path)
    assert raw.toc == [(1, "Two (anchor)", 2)]


# --------------------------------------------------------------------------
# No-TOC chapter fallback
# --------------------------------------------------------------------------


def test_notoc_sample_falls_back_to_heading_boxes_with_same_chapters_as_toc_sample():
    with_toc, _ = pipeline.run(SAMPLES_DIR / "outline.epub", PipelineOptions())
    without_toc, _ = pipeline.run(SAMPLES_DIR / "outline-notoc.epub", PipelineOptions())

    assert [c.title for c in with_toc.chapters] == [c.title for c in without_toc.chapters]
    assert [c.start_page for c in with_toc.chapters] == [c.start_page for c in without_toc.chapters]


def test_notoc_epub_has_empty_raw_toc(tmp_path):
    doc = _html_doc("d1", "d1.xhtml", "<h1>Only Heading</h1><p>Body text here.</p>")
    path = _write_epub(tmp_path, [doc], toc=())
    raw = extract_epub(path)
    assert raw.toc == []


# --------------------------------------------------------------------------
# OPF metadata
# --------------------------------------------------------------------------


def test_metadata_title_authors_language(tmp_path):
    doc = _html_doc("d1", "d1.xhtml", "<p>Body.</p>")
    book = epub.EpubBook()
    book.set_identifier("meta-test")
    book.set_title("A Custom Title")
    book.set_language("fr")
    book.add_author("Ada Lovelace")
    book.add_author("Alan Turing")
    book.add_item(doc)
    book.toc = ()
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", doc]
    out = tmp_path / "meta.epub"
    epub.write_epub(str(out), book)

    raw = extract_epub(out)
    assert raw.metadata["format"] == "epub"
    assert raw.metadata["title"] == "A Custom Title"
    assert raw.metadata["language"] == "fr"
    assert set(raw.metadata["authors"]) == {"Ada Lovelace", "Alan Turing"}


def test_pdf_metadata_also_carries_format_key():
    from textpipe.extract import extract_document

    raw = extract_document(SAMPLES_DIR / "outline.pdf", use_ocr=False)
    assert raw.metadata["format"] == "pdf"


# --------------------------------------------------------------------------
# Unsupported suffix
# --------------------------------------------------------------------------


def test_unsupported_suffix_raises_value_error(tmp_path):
    bogus = tmp_path / "doc.xyz"
    bogus.write_text("not a real document")
    with pytest.raises(ValueError, match=r"unsupported input format: \.xyz"):
        pipeline.run(bogus, PipelineOptions())


# --------------------------------------------------------------------------
# Cross-page stitching must not join across EPUB spine documents
# --------------------------------------------------------------------------


def test_stitch_cross_page_noop_for_epub_even_when_boundary_looks_joinable():
    """clean.should_stitch would normally join these two blocks (the first
    doesn't end in sentence-ending punctuation, the second starts with a
    lowercase letter) -- but pipeline._stitch_cross_page must gate that off
    entirely for EPUB, since each "page" is a separate spine document (a
    whole XHTML file/chapter) and a paragraph never legitimately continues
    across that boundary."""
    from textpipe.pipeline import DraftBlock, _stitch_cross_page

    drafts = [
        DraftBlock(kind="text", page=0, skippable=False, text="This trails off and", box_ref=(0, 0)),
        DraftBlock(kind="text", page=1, skippable=False, text="continues here.", box_ref=(1, 0)),
    ]
    stitched_pdf_style = _stitch_cross_page(list(drafts), is_epub=False)
    assert len(stitched_pdf_style) == 1  # sanity: this boundary IS joinable

    stitched_epub = _stitch_cross_page(list(drafts), is_epub=True)
    assert len(stitched_epub) == 2
    assert stitched_epub[0].text == "This trails off and"
    assert stitched_epub[1].text == "continues here."


# --------------------------------------------------------------------------
# Spine items declared as plain text/html (not application/xhtml+xml)
# --------------------------------------------------------------------------


def test_spine_item_declared_as_text_html_is_still_parsed(tmp_path):
    """Some real EPUBs (e.g. Longitude.epub) declare every content
    document's manifest media-type as plain 'text/html' -- ebooklib then
    builds a bare `EpubItem`, not an `EpubHtml`, for it (see
    `ebooklib.epub.EpubReader._load_manifest`'s final `else` branch). The
    spine filter must still accept it (by media-type, since
    `isinstance(item, EpubHtml)` is false), rather than silently dropping
    the whole spine (page_count=0)."""
    html_doc = (
        "<html><body><h1>Only Chapter</h1><p>Body paragraph text.</p></body></html>"
    )
    item = epub.EpubItem(
        uid="d1", file_name="d1.html", media_type="text/html", content=html_doc.encode("utf-8")
    )
    book = epub.EpubBook()
    book.set_identifier("test-texthtml")
    book.set_title("Text HTML Spine")
    book.set_language("en")
    book.add_item(item)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", item]
    out = tmp_path / "book.epub"
    epub.write_epub(str(out), book)

    raw = extract_epub(out)
    assert raw.page_count == 1
    texts = [b.raw_text for b in raw.pages[0].boxes]
    assert texts == ["Only Chapter", "Body paragraph text."]


# --------------------------------------------------------------------------
# Mixed content: bare text nodes under <body>, and inline-tag-only headings
# --------------------------------------------------------------------------


def test_bare_body_text_and_span_only_heading_are_captured(tmp_path):
    """Calibre-generated markup (e.g. verne.epub) puts prose directly as
    text nodes under <body> (no wrapping <p>), and writes headings as
    ``<div class="bs1"><span>Chapter III</span><p class="calibre2"/></div>``
    -- the `<span>` has no dedicated tag branch and the sibling `<p>` is
    empty, so without mixed-content handling nothing is emitted for either.
    All prose must come through, in document order.

    Built as a raw `epub.EpubItem` (like the text/html spine test above)
    rather than via `EpubHtml.content=` -- ebooklib's own `EpubHtml.
    get_content()` re-templates the document and, in doing so, only ever
    copies the body's *element children* across (never `body.text` itself,
    see `ebooklib.epub.EpubHtml.get_content`), which would silently defeat
    this specific test regardless of `epub.py`'s own handling. A plain
    `EpubItem`'s `get_content()` returns its stored bytes verbatim, so the
    real leading `body.text` genuinely reaches `extract_epub`."""
    html_doc = (
        "<html><body>"
        "Introductory text before any heading."
        '<div class="bs1"><span>Chapter III</span><p class="calibre2"/></div>'
        "This is the first paragraph of prose, as a bare text node."
        "<div>More prose in a second bare text run.</div>"
        "</body></html>"
    )
    item = epub.EpubItem(
        uid="d1", file_name="d1.xhtml", media_type="text/html", content=html_doc.encode("utf-8")
    )
    book = epub.EpubBook()
    book.set_identifier("test-mixed")
    book.set_title("Mixed Content")
    book.set_language("en")
    book.add_item(item)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", item]
    out = tmp_path / "book.epub"
    epub.write_epub(str(out), book)

    raw = extract_epub(out)
    texts = [b.raw_text for b in raw.pages[0].boxes]
    assert texts == [
        "Introductory text before any heading.",
        "Chapter III",
        "This is the first paragraph of prose, as a bare text node.",
        "More prose in a second bare text run.",
    ]


def test_mixed_content_does_not_duplicate_block_childs_own_text(tmp_path):
    """A recognized block child (e.g. <p>) inside a container must have its
    text emitted only once, by its own recursion -- never also folded into
    the surrounding inline buffer."""
    doc = _html_doc(
        "d1",
        "d1.xhtml",
        "<div>Lead-in text. <p>A real paragraph.</p> Trailing text.</div>",
    )
    path = _write_epub(tmp_path, [doc])
    raw = extract_epub(path)
    texts = [b.raw_text for b in raw.pages[0].boxes]
    assert texts == ["Lead-in text.", "A real paragraph.", "Trailing text."]


# --------------------------------------------------------------------------
# DRM detection
# --------------------------------------------------------------------------


_ADEPT_ENCRYPTION_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <EncryptedData xmlns="http://www.w3.org/2001/04/xmlenc#">
    <EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/>
    <KeyInfo xmlns="http://www.w3.org/2000/09/xmldsig#">
      <resource xmlns="http://ns.adobe.com/adept">d1.xhtml</resource>
    </KeyInfo>
    <CipherData>
      <CipherReference URI="d1.xhtml"/>
    </CipherData>
  </EncryptedData>
</encryption>
"""

_FONT_OBFUSCATION_ENCRYPTION_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <EncryptedData xmlns="http://www.w3.org/2001/04/xmlenc#">
    <EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/>
    <CipherData>
      <CipherReference URI="fonts/font.ttf"/>
    </CipherData>
  </EncryptedData>
</encryption>
"""


def _add_encryption_xml(path: Path, payload: bytes) -> None:
    with zipfile.ZipFile(path, "a") as zf:
        zf.writestr("META-INF/encryption.xml", payload)


def test_adept_drm_encryption_raises_value_error(tmp_path):
    doc = _html_doc("d1", "d1.xhtml", "<p>Some protected prose.</p>")
    path = _write_epub(tmp_path, [doc])
    _add_encryption_xml(path, _ADEPT_ENCRYPTION_XML)

    with pytest.raises(ValueError, match="DRM-protected"):
        extract_epub(path)


def test_font_obfuscation_only_encryption_does_not_raise(tmp_path):
    """A legitimate embedded-font obfuscation entry (IDPF's algorithm,
    covering only a .ttf) must never be mistaken for DRM."""
    doc = _html_doc("d1", "d1.xhtml", "<p>Ordinary unencrypted prose.</p>")
    path = _write_epub(tmp_path, [doc])
    _add_encryption_xml(path, _FONT_OBFUSCATION_ENCRYPTION_XML)

    raw = extract_epub(path)
    assert raw.pages[0].boxes[0].raw_text == "Ordinary unencrypted prose."
