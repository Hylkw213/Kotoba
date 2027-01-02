"""Unit tests for epub.py's HTML-to-Box mapping, TOC resolution, and
pipeline.py's format dispatch/stitching gate for EPUB input.

samples/outline.epub / samples/outline-notoc.epub are covered end-to-end
by tests/test_golden.py; these tests exercise smaller, purpose-built EPUBs
(built with tests/epub_builder.py) against narrower behavior: per-element
kind mapping, href->page TOC resolution, the no-TOC heading fallback, OPF
metadata, the unsupported-suffix error, and cross-page stitching staying
off for EPUB "pages" (separate spine documents).
"""

from __future__ import annotations

import struct
import zipfile
from pathlib import Path

import pytest

from textpipe import pipeline
from textpipe.epub import extract_epub
from textpipe.structure import detect_chapters
from textpipe.types import PipelineOptions

from .conftest import SAMPLES_DIR
from .epub_builder import Doc, Res, Toc, write_epub


def _write_epub(tmp_path: Path, docs: list[Doc], *, toc=(), name: str = "book.epub") -> Path:
    return write_epub(tmp_path / name, docs, toc=list(toc), identifier=f"test-{name}")


def _html_doc(uid: str, file_name: str, body: str) -> Doc:
    return Doc(uid, file_name, body)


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
    img_item = Res("img1", image_href, media_type, image_bytes or _png_bytes())
    return write_epub(tmp_path / "book.epub", [doc], resources=[img_item], title="Test Images", authors=())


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
            # epub_builder (like most writers) stores content under "EPUB/".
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


def test_img_wrapped_in_p_produces_image_box_before_caption(tmp_path):
    """Calibre's figure markup -- ``<p class="image"><img/></p>`` followed
    by a ``<p class="caption">`` -- keeps its image (the `<p>` branch used
    to flatten text only and drop it)."""
    path = _write_epub_with_image(
        tmp_path,
        '<p>Before.</p><p class="image"><img src="images/pic.png" alt="Map"/></p>'
        '<p class="caption"><i>Map 1.</i> The Empire</p>',
    )
    raw = extract_epub(path)
    boxes = raw.pages[0].boxes
    assert [b.boxclass for b in boxes] == ["text", "image", "caption"]
    assert boxes[1].alt == "Map"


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
    out = write_epub(
        tmp_path / "book.epub",
        [doc],
        resources=[Res("imgA", "images/a.png", "image/png", data), Res("imgB", "images/b.png", "image/png", data)],
    )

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
        Toc("d1.xhtml", "One"),
        Toc("d2.xhtml", "Two"),
    )
    path = _write_epub(tmp_path, [doc1, doc2], toc=toc)
    raw = extract_epub(path)
    assert raw.toc == [(1, "One", 1), (1, "Two", 2)]


def test_toc_anchor_within_document_maps_to_that_documents_page(tmp_path):
    doc1 = _html_doc("d1", "d1.xhtml", "<h1>One</h1><p>Text.</p>")
    doc2 = _html_doc("d2", "d2.xhtml", '<h1 id="mid">Two</h1><p>Text.</p>')
    toc = (Toc("d2.xhtml#mid", "Two (anchor)"),)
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


def test_split_chapter_headings_keep_number_as_start(tmp_path):
    doc = _html_doc(
        "d1", "d1.xhtml",
        "<h2>I</h2><h3>Marseille.—L'arrivée.</h3><p>First paragraph.</p>"
        "<h2>Chapter 2.</h2><h2>The return</h2><p>Second paragraph.</p>",
    )
    raw = extract_epub(_write_epub(tmp_path, [doc]))
    seeds = detect_chapters(raw)
    assert [(s.title, s.level, s.box_ref) for s in seeds] == [
        ("I. Marseille.—L'arrivée.", 2, (0, 0)),
        ("Chapter 2. The return", 2, (0, 3)),
    ]


def test_split_chapter_headings_respect_boundaries(tmp_path):
    first = _html_doc(
        "d1", "d1.xhtml",
        "<h1>BOOK ONE: 1805</h1><h2>CHAPTER I</h2><p>Some prose.</p>"
        "<h2>Interlude</h2><h2>II</h2><h2>III</h2>",
    )
    second = _html_doc("d2", "d2.xhtml", "<h2>Afterword</h2><p>The end.</p>")
    raw = extract_epub(_write_epub(tmp_path, [first, second]))
    assert [s.title for s in detect_chapters(raw)] == [
        "BOOK ONE: 1805", "CHAPTER I", "Interlude", "II", "III", "Afterword",
    ]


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
    out = write_epub(
        tmp_path / "meta.epub",
        [doc],
        title="A Custom Title",
        language="fr",
        authors=("Ada Lovelace", "Alan Turing"),
    )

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
    document's manifest media-type as plain 'text/html'. The spine filter
    must still accept it (by media-type), rather than silently dropping
    the whole spine (page_count=0)."""
    html_doc = (
        "<html><body><h1>Only Chapter</h1><p>Body paragraph text.</p></body></html>"
    )
    item = Doc("d1", "d1.html", raw=html_doc, media_type="text/html")
    out = write_epub(tmp_path / "book.epub", [item], title="Text HTML Spine")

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
    All prose must come through, in document order."""
    html_doc = (
        "<html><body>"
        "Introductory text before any heading."
        '<div class="bs1"><span>Chapter III</span><p class="calibre2"/></div>'
        "This is the first paragraph of prose, as a bare text node."
        "<div>More prose in a second bare text run.</div>"
        "</body></html>"
    )
    item = Doc("d1", "d1.xhtml", raw=html_doc, media_type="text/html")
    out = write_epub(tmp_path / "book.epub", [item], title="Mixed Content")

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


# --------------------------------------------------------------------------
# Inline footnote reference markers
# --------------------------------------------------------------------------


def _texts(tmp_path, body: str) -> list[str]:
    path = _write_epub(tmp_path, [_html_doc("d1", "d1.xhtml", body)])
    return [b.raw_text for b in extract_epub(path).pages[0].boxes if b.boxclass == "text"]


def test_noteref_anchor_removed(tmp_path):
    out = _texts(
        tmp_path,
        '<p>Divided into bands.<a epub:type="noteref" href="notes.xhtml#n2">2</a> Each tribe spoke.</p>',
    )
    assert out == ["Divided into bands. Each tribe spoke."]


def test_doc_noteref_role_removed(tmp_path):
    out = _texts(tmp_path, '<p>A claim<a role="doc-noteref" href="#fn1">[1]</a>, then more.</p>')
    assert out == ["A claim, then more."]


def test_linked_sup_digit_removed(tmp_path):
    out = _texts(
        tmp_path,
        '<p>First.<sup><a href="notes.xhtml#n3">3</a></sup> Second <a href="#n4"><sup>4</sup></a>.</p>',
    )
    assert out == ["First. Second."]


def test_linked_marker_with_note_class_removed(tmp_path):
    # HarperCollins: the marker is raised only by the stylesheet (span.ref).
    out = _texts(
        tmp_path,
        '<p>about removing shoes’.<a id="x1_40"/><a href="notes.xhtml#x1_40.">'
        '<span class="ref">40</span></a> In recent years.</p>'
        '<p>Blue.<a href="n.xhtml#q7"><span class="fn-marker">7</span></a> Next.</p>',
    )
    assert out == ["about removing shoes’. In recent years.", "Blue. Next."]


def test_linked_number_without_note_signal_kept(tmp_path):
    out = _texts(
        tmp_path,
        '<p>See part <a href="#p3"><span class="chapter">3</span></a> and '
        '<a href="#c2"><span class="preface">2</span></a>.</p>',
    )
    assert out == ["See part 3 and 2."]


def test_content_superscripts_kept(tmp_path):
    out = _texts(
        tmp_path,
        "<p>An area of 5 m<sup>2</sup>, where x<sup>n</sup> and the 1<sup>st</sup> case hold.</p>",
    )
    assert out == ["An area of 5 m², where xn and the 1st case hold."]


def test_unlinked_numeric_sup_kept(tmp_path):
    out = _texts(tmp_path, "<p>Value 10<sup>3</sup> units.</p>")
    assert out == ["Value 10³ units."]


def test_raised_numbers_and_fractions_are_not_glued_to_the_number_before(tmp_path):
    out = _texts(
        tmp_path,
        "<p>Add 2<sup>1</sup>/<sub>2</sub> cups, <sup>3</sup>\u2044<sub>4</sub> spoon, 1½ eggs and 10<sup>\u22126</sup> g.</p>",
    )
    assert out == ["Add 2 1/2 cups, 3⁄4 spoon, 1½ eggs and 10⁻⁶ g."]


def test_marker_removal_whitespace_clean(tmp_path):
    out = _texts(
        tmp_path,
        '<p>It ended <a epub:type="noteref" href="#n1">1</a>. Then <a epub:type="noteref" href="#n2">*</a> it began.</p>',
    )
    assert out == ["It ended. Then it began."]


# --------------------------------------------------------------------------
# Chinese and Japanese
# --------------------------------------------------------------------------


def _kinds_and_texts(raw) -> list[tuple[str, str]]:
    return [(b.boxclass, b.raw_text) for p in raw.pages for b in p.boxes]


def test_readings_above_characters_are_not_text(tmp_path):
    body = (
        "<h2><ruby>吾輩<rt>わがはい</rt></ruby>は<ruby>猫<rp>（</rp><rt>ねこ</rt><rp>）</rp></ruby></h2>"
        "<p><ruby><rb>名前</rb><rt>なまえ</rt></ruby>はまだ<i><ruby>無<rt>な</rt></ruby>い</i>。</p>"
    )
    raw = extract_epub(_write_epub(tmp_path, [_html_doc("d", "d.xhtml", body)]))
    assert _kinds_and_texts(raw) == [("section-header", "吾輩は猫"), ("text", "名前はまだ無い。")]
    assert raw.pages[0].boxes[1].emphasis == [(5, 7, "italic")]


def test_line_ends_are_no_spaces_in_chinese(tmp_path):
    body = "<p>寶玉卻明\n白，忙低了頭：\n“快請出甄\n爺來！”</p><p>one\ntwo 漢字\nthree</p><p>한국어\n문장</p>"
    raw = extract_epub(_write_epub(tmp_path, [_html_doc("d", "d.xhtml", body)]))
    assert [t for _, t in _kinds_and_texts(raw)] == ["寶玉卻明白，忙低了頭：“快請出甄爺來！”", "one two 漢字 three", "한국어 문장"]


def test_chinese_chapters_written_as_paragraphs(tmp_path):
    body = (
        "<p>第一回　靈根育孕源流出</p><p>　　詩曰。\n　　又一段\n落。\n第二回　悟徹菩提\n話說。</p><p>第三回\n————————————-\n　　且說。</p><p>--------------------</p>"
        "<p>第三回了．你怎么嘗不出來？</p>"
    )
    docs = [_html_doc("d", "d.xhtml", body), _html_doc("e", "e.xhtml", "<h2>License</h2><p>x</p>")]
    path = _write_epub(tmp_path, docs, toc=[Toc("License", "e.xhtml")])
    doc, _ = pipeline.run(path, PipelineOptions())
    assert [c.title for c in doc.chapters] == ["第一回 靈根育孕源流出", "第二回 悟徹菩提", "第三回", "License"]
    assert [b.text for b in doc.blocks if b.kind == "text"][:5] == ["詩曰。", "又一段落。", "話說。", "且說。", "第三回了.你怎么嘗不出來？"]


# --------------------------------------------------------------------------
# Markup around and inside paragraphs
# --------------------------------------------------------------------------


@pytest.mark.parametrize("tag", ["article", "main", "center", "span", "unknown-tag"])
def test_paragraphs_in_any_wrapper_stay_apart(tmp_path, tag):
    body = f"<{tag}><h1>One</h1><p>First.</p><p>Second.</p></{tag}>"
    raw = extract_epub(_write_epub(tmp_path, [_html_doc("d", "d.xhtml", body)]))
    assert _kinds_and_texts(raw) == [("title", "One"), ("text", "First."), ("text", "Second.")]


def test_paragraphs_in_one_box_are_not_glued(tmp_path):
    body = "<ul><li><p>One.</p><p>Two.</p></li></ul>"
    raw = extract_epub(_write_epub(tmp_path, [_html_doc("d", "d.xhtml", body)]))
    assert _kinds_and_texts(raw) == [("list-item", "One. Two.")]


def test_glossary_term_and_meaning_are_apart(tmp_path):
    assert _texts(tmp_path, "<dl><dt>Term</dt><dd>Its meaning.</dd></dl>") == ["Term", "Its meaning."]


def test_page_numbers_of_the_printed_book_are_left_out(tmp_path):
    body = (
        '<p>The sen<span epub:type="pagebreak" title="12">12</span>tence goes on '
        '<a class="pagenum" id="p13">[Pg 13]</a>here, <span class="x-page-number">xiv</span>.</p>'
        '<div role="doc-pagebreak">15</div>'
        '<p>He counted <span class="pagenum">twelve pages</span> and 12 <span class="num">13</span>.</p>'
    )
    assert _texts(tmp_path, body) == ["The sentence goes on here,.", "He counted twelve pages and 12 13."]


def test_hidden_text_is_left_out(tmp_path):
    body = (
        '<p>Seen <span hidden="hidden">not </span>this.</p><p style="color:red; display: none">No.</p>'
        '<div hidden="hidden"><p>No.</p></div><h2 hidden="hidden">Two</h2><p style="display:block">Yes.</p>'
    )
    raw = extract_epub(_write_epub(tmp_path, [_html_doc("d", "d.xhtml", body)]))
    assert [text for _, text in _kinds_and_texts(raw)] == ["Seen this.", "Two", "Yes."]


def test_text_hidden_by_a_class_is_left_out(tmp_path):
    css = (
        ".hid, span.off { color: red; display: none !important } .veil { visibility: hidden }"
        ".gone { display: none } .gone:target, div.x > .gone { display: block } .hid::before { display: block }"
        "@media print { p { display: none } } .later { display: none } p.later { display: block }"
    )
    body = (
        f'<style>{css}</style><p class="a hid">No.</p><p>vis<span class="off">no</span>ible</p><p class="off">Yes.</p>'
        '<div class="veil"><p>No.</p></div><p class="gone">Shown when asked.</p><p class="later">Later.</p>'
        '<p class="hid" style="display: block">Own style.</p><h2 class="hid">Two</h2>'
        '<table><tr><td>Cell<span class="off">no</span></td></tr></table>'
    )
    raw = extract_epub(_write_epub(tmp_path, [_html_doc("d", "d.xhtml", body)]))
    shown = ["visible", "Yes.", "Shown when asked.", "Later.", "Own style.", "Two", "Cell"]
    assert [text for _, text in _kinds_and_texts(raw)] == shown


@pytest.mark.parametrize("m", ["", "m:"])
def test_the_source_of_a_formula_and_templates_are_no_text(tmp_path, m):
    body = (
        f"<p>The area <{m}math><{m}semantics><{m}mi>A</{m}mi>"
        f'<{m}annotation encoding="application/x-tex">\\pi r^2</{m}annotation></{m}semantics></{m}math> of it.</p>'
        "<template><p>No.</p></template>"
    )
    assert _texts(tmp_path, body) == ["The area A of it."]


def test_comments_scripts_and_styles_are_no_text(tmp_path):
    body = (
        "<h2>One<!-- H2 anchor --></h2><p><a id='x'><!--  H2 anchor --></a></p>"
        "<p>Real <!-- secret -->text<?page 12?> here.<script>var x = 1;</script> More.</p>"
        "<ul><li>Item<!-- no --></li></ul><table><tr><td>Cell<!-- no --><style>p { color: red }</style></td></tr></table>"
        "<pre>Code<!-- no --></pre>"
    )
    raw = extract_epub(_write_epub(tmp_path, [_html_doc("d", "d.xhtml", body)]))
    assert [text for _, text in _kinds_and_texts(raw)] == ["One", "Real text here. More.", "Item", "Cell", "Code"]


def test_a_style_in_the_body_still_styles_the_text(tmp_path):
    body = "<style>.i { font-style: italic }</style><p>So <span class='i'>very</span> good.</p>"
    raw = extract_epub(_write_epub(tmp_path, [_html_doc("d", "d.xhtml", body)]))
    assert [(b.raw_text, b.emphasis) for b in raw.pages[0].boxes] == [("So very good.", [(3, 7, "italic")])]


def test_a_book_in_one_long_paragraph_is_flattened_quickly():
    import time

    from lxml import html

    from textpipe.epub import _flatten_paragraphs

    el = html.fromstring("<p>" + "word " * 100_000 + "</p>")
    started = time.monotonic()
    assert len(_flatten_paragraphs(el, None)) == 1
    assert time.monotonic() - started < 5  # it took a minute and a half
