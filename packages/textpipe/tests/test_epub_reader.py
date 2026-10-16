"""Unit tests for `textpipe.epub_reader` -- the in-house EPUB container
reader that replaced EbookLib: TOC sources (EPUB2 NCX, EPUB3 nav, their
precedence, none at all), href resolution, corrupt/odd archives, and the
path-traversal and size guards."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from textpipe import epub_reader
from textpipe.epub import extract_epub
from textpipe.epub_reader import EpubError, open_epub, resolve_href

from .epub_builder import CONTAINER_XML, Doc, Res, Toc, nav_xhtml, write_epub


def _png(size=(300, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (20, 120, 220)).save(buf, format="PNG")
    return buf.getvalue()


def _toc_shape(entries, depth=1):
    out = []
    for e in entries:
        out.append((depth, e.title, e.href))
        out.extend(_toc_shape(e.children, depth + 1))
    return out


THREE_DOCS = [
    Doc("c1", "Text/chap 1.xhtml", '<h1>One</h1><p>First.</p><h2 id="a">A</h2><p>More.</p>'),
    Doc("c2", "Text/chap2.xhtml", "<h1>Two</h1><p>Second.</p>"),
    Doc("c3", "Text/chap3.xhtml", "<h1>Three</h1><p>Third.</p>"),
]
NESTED_TOC = [
    Toc("Text/chap%201.xhtml", "Part One", [Toc("Text/chap%201.xhtml#a", "Section A")]),
    Toc("Text/chap2.xhtml", "Chapter Two"),
    Toc("", "Appendices", [Toc("Text/chap3.xhtml", "Chapter Three")]),
]


# --------------------------------------------------------------------------
# TOC sources
# --------------------------------------------------------------------------


def test_epub2_ncx_only_nested_toc(tmp_path):
    """EPUB2 shape: no nav document, NCX navMap with nested navPoints and
    percent-encoded srcs relative to the NCX (which lives in OEBPS/)."""
    path = write_epub(tmp_path / "e2.epub", THREE_DOCS, toc=NESTED_TOC, nav=False, opf_dir="OEBPS")
    with open_epub(path) as book:
        assert not any(i.is_nav for i in book.items)
        assert _toc_shape(book.toc) == [
            (1, "Part One", "OEBPS/Text/chap 1.xhtml"),
            (2, "Section A", "OEBPS/Text/chap 1.xhtml#a"),
            (1, "Chapter Two", "OEBPS/Text/chap2.xhtml"),
            (1, "Appendices", ""),
            (2, "Chapter Three", "OEBPS/Text/chap3.xhtml"),
        ]
    raw = extract_epub(path)
    assert raw.toc == [
        (1, "Part One", 1),
        (2, "Section A", 1),
        (1, "Chapter Two", 2),
        (2, "Chapter Three", 3),
    ]
    assert raw.metadata["toc_anchors"] == {"Section A": (1, "a")}


def test_epub3_nav_nested_toc_with_heading_only_group(tmp_path):
    path = write_epub(tmp_path / "e3.epub", THREE_DOCS, toc=NESTED_TOC, ncx=False)
    with open_epub(path) as book:
        assert _toc_shape(book.toc) == [
            (1, "Part One", "EPUB/Text/chap 1.xhtml"),
            (2, "Section A", "EPUB/Text/chap 1.xhtml#a"),
            (1, "Chapter Two", "EPUB/Text/chap2.xhtml"),
            (1, "Appendices", ""),
            (2, "Chapter Three", "EPUB/Text/chap3.xhtml"),
        ]
    # The nav document itself is never a page.
    raw = extract_epub(path)
    assert raw.page_count == 3
    assert raw.toc[-1] == (2, "Chapter Three", 3)


def test_nav_toc_wins_over_ncx_even_when_empty(tmp_path):
    """Same precedence EbookLib had (and samples/outline-notoc.epub relies
    on): a nav document with a toc <nav> is authoritative, even with an
    empty list, regardless of what the NCX says."""
    path = write_epub(tmp_path / "b.epub", THREE_DOCS, toc=[], ncx_toc=NESTED_TOC)
    with open_epub(path) as book:
        assert book.toc == []
    assert extract_epub(path).toc == []


def test_nav_document_without_toc_nav_falls_back_to_ncx(tmp_path):
    landmarks_only = nav_xhtml([]).replace('epub:type="toc" id="toc"', 'epub:type="landmarks" id="landmarks"')
    path = write_epub(
        tmp_path / "b.epub",
        THREE_DOCS,
        toc=NESTED_TOC,
        extra_files={"EPUB/nav.xhtml": landmarks_only},
    )
    with open_epub(path) as book:
        assert [e.title for e in book.toc] == ["Part One", "Chapter Two", "Appendices"]


def test_no_toc_at_all(tmp_path):
    path = write_epub(tmp_path / "b.epub", THREE_DOCS, nav=False, ncx=False)
    with open_epub(path) as book:
        assert book.toc == []
        assert [i.id for i, _ in book.spine] == ["c1", "c2", "c3"]
    raw = extract_epub(path)
    assert raw.toc == []
    assert raw.page_count == 3


def test_metadata_and_cover_meta(tmp_path):
    path = write_epub(
        tmp_path / "m.epub",
        THREE_DOCS,
        title="  Spaced Title ",
        language="nl",
        authors=("A. Writer", "B. Writer"),
        resources=[Res("cov", "img/c.jpg", "image/jpg", b"x")],
        cover_meta_id="cov",
    )
    with open_epub(path) as book:
        assert book.metadata_values("title") == ["  Spaced Title "]
        assert book.metadata_values("creator") == ["A. Writer", "B. Writer"]
        assert book.cover_meta_ids == ["cov"]
        assert book.get_item_with_id("cov").media_type == "image/jpeg"  # image/jpg normalized
    meta = extract_epub(path).metadata
    assert (meta["title"], meta["language"], meta["authors"]) == ("Spaced Title", "nl", ["A. Writer", "B. Writer"])


def test_percent_encoded_img_src_resolves_against_manifest(tmp_path):
    docs = [Doc("c1", "Text/c1.xhtml", '<p>x</p><img src="../Images/a%20pic.png" alt="pic"/>')]
    path = write_epub(tmp_path / "i.epub", docs, resources=[Res("p", "Images/a pic.png", "image/png", _png())])
    boxes = extract_epub(path).pages[0].boxes
    assert [b.boxclass for b in boxes] == ["text", "image"]
    assert boxes[1].alt == "pic"


def test_declarationless_utf8_document_is_decoded_as_utf8(tmp_path):
    raw_html = "<html><body><p>Café au lait — naïve</p></body></html>".encode("utf-8")
    path = write_epub(tmp_path / "u.epub", [Doc("c1", "c1.xhtml", raw=raw_html)])
    assert extract_epub(path).pages[0].boxes[0].raw_text == "Café au lait — naïve"


# --------------------------------------------------------------------------
# Corrupt / odd archives
# --------------------------------------------------------------------------


def test_not_a_zip_raises_clear_error(tmp_path):
    bad = tmp_path / "bad.epub"
    bad.write_bytes(b"definitely not a zip archive")
    with pytest.raises(EpubError, match="not a valid EPUB"):
        open_epub(bad)
    with pytest.raises(ValueError, match="not a valid EPUB"):
        extract_epub(bad)


def test_truncated_zip_raises_clear_error(tmp_path):
    good = write_epub(tmp_path / "good.epub", THREE_DOCS)
    bad = tmp_path / "trunc.epub"
    bad.write_bytes(good.read_bytes()[: len(good.read_bytes()) // 2])
    with pytest.raises(EpubError):
        open_epub(bad)


def test_missing_opf_raises_clear_error(tmp_path):
    bad = tmp_path / "noopf.epub"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", CONTAINER_XML.format(opf_path="OEBPS/content.opf"))
        zf.writestr("OEBPS/c1.xhtml", "<html><body><p>x</p></body></html>")
    with pytest.raises(EpubError, match="package document"):
        open_epub(bad)


def test_missing_container_xml_raises_clear_error(tmp_path):
    bad = tmp_path / "nocontainer.epub"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("c1.xhtml", "<html><body><p>x</p></body></html>")
    with pytest.raises(EpubError, match="container.xml"):
        open_epub(bad)


def test_missing_container_xml_with_single_opf_is_tolerated(tmp_path):
    good = write_epub(tmp_path / "good.epub", THREE_DOCS)
    patched = tmp_path / "patched.epub"
    with zipfile.ZipFile(good) as src, zipfile.ZipFile(patched, "w") as dst:
        for info in src.infolist():
            if info.filename != "META-INF/container.xml":
                dst.writestr(info, src.read(info))
    assert extract_epub(patched).page_count == 3


def test_missing_manifest_file_reads_empty_instead_of_failing(tmp_path):
    """EbookLib eagerly read every manifest item and failed the whole book
    on one missing file; the reader reads lazily and treats it as empty."""
    path = write_epub(tmp_path / "m.epub", THREE_DOCS, resources=[Res("gone", "img/gone.png", "image/png", b"")])
    patched = tmp_path / "patched.epub"
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(patched, "w") as dst:
        for info in src.infolist():
            if info.filename not in ("EPUB/img/gone.png", "EPUB/Text/chap2.xhtml"):
                dst.writestr(info, src.read(info))
    raw = extract_epub(patched)
    assert raw.page_count == 3
    assert raw.pages[1].boxes == []
    assert raw.pages[2].boxes[0].raw_text == "Three"


# --------------------------------------------------------------------------
# Path traversal / external hrefs / size caps
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("base", "href", "expected"),
    [
        ("OEBPS/Text/c1.xhtml", "../Images/a%20b.png", ("OEBPS/Images/a b.png", None)),
        ("OEBPS/Text/c1.xhtml", "c2.xhtml#sec%201", ("OEBPS/Text/c2.xhtml", "sec 1")),
        ("OEBPS/Text/c1.xhtml", "./c2.xhtml", ("OEBPS/Text/c2.xhtml", None)),
        ("OEBPS/Text/c1.xhtml", "../../../etc/passwd", None),
        ("c1.xhtml", "../secret.png", None),
        ("OEBPS/c1.xhtml", "/etc/passwd", None),
        ("OEBPS/c1.xhtml", "http://example.com/x.png", None),
        ("OEBPS/c1.xhtml", "data:image/png;base64,AAAA", None),
        ("OEBPS/c1.xhtml", "file:///etc/passwd", None),
        ("OEBPS/c1.xhtml", "#only-a-fragment", None),
        ("OEBPS/c1.xhtml", "", None),
    ],
)
def test_resolve_href(base, href, expected):
    assert resolve_href(base, href) == expected


def test_path_traversal_hrefs_never_escape_the_archive(tmp_path):
    """A manifest item and an <img src> that climb out of the archive root
    are dropped, not resolved -- and nothing is ever written to disk."""
    docs = [Doc("c1", "c1.xhtml", '<p>Text.</p><img src="../../../../etc/passwd"/><img src="../../evil.png"/>')]
    path = write_epub(
        tmp_path / "t.epub",
        docs,
        resources=[Res("evil", "../../evil.png", "image/png", b"")],
        extra_files={"evil.png": _png()},  # exists at the archive root, outside EPUB/
    )
    before = sorted(p.name for p in tmp_path.iterdir())
    with open_epub(path) as book:
        assert book.get_item_with_id("evil") is None
        assert all(not i.path.startswith("..") for i in book.items)
    raw = extract_epub(path)
    assert [b.boxclass for b in raw.pages[0].boxes] == ["text"]
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_oversized_member_is_refused(tmp_path, monkeypatch):
    path = write_epub(tmp_path / "big.epub", THREE_DOCS, resources=[Res("p", "img/p.png", "image/png", _png())])
    monkeypatch.setattr(epub_reader, "MAX_ENTRY_BYTES", 100)
    with open_epub(path) as book:
        with pytest.raises(EpubError, match="too large"):
            book.read(book.get_item_with_id("p"))


def test_highly_compressible_member_is_refused_before_decompressing(tmp_path):
    """A zip-bomb-shaped member (tiny compressed, huge declared size) is
    refused from its header, before any of it is inflated."""
    path = tmp_path / "bomb.epub"
    write_epub(path, THREE_DOCS, extra_files={"EPUB/bomb.bin": bytes(4 * 1024 * 1024)})
    with zipfile.ZipFile(path) as zf:
        assert zf.getinfo("EPUB/bomb.bin").compress_size < 64 * 1024
    with open_epub(path) as book:
        with pytest.raises(EpubError, match="too large"):
            book.read_member("EPUB/bomb.bin", limit=1024 * 1024)


def test_cumulative_read_budget(tmp_path, monkeypatch):
    path = write_epub(tmp_path / "b.epub", THREE_DOCS, extra_files={"EPUB/blob.bin": b"x" * 5000})
    with open_epub(path) as book:
        monkeypatch.setattr(epub_reader, "MAX_TOTAL_BYTES", book._bytes_read + 6000)
        assert len(book.read_member("EPUB/blob.bin")) == 5000
        with pytest.raises(EpubError, match="more than"):
            book.read_member("EPUB/blob.bin")


def test_oversized_image_is_skipped_not_fatal(tmp_path, monkeypatch):
    docs = [Doc("c1", "c1.xhtml", '<p>Text.</p><img src="img/p.png"/>')]
    path = write_epub(tmp_path / "i.epub", docs, resources=[Res("p", "img/p.png", "image/png", _png())])
    assert [b.boxclass for b in extract_epub(path).pages[0].boxes] == ["text", "image"]
    monkeypatch.setattr(epub_reader, "MAX_ENTRY_BYTES", 400)  # > the xhtml, < the png
    assert [b.boxclass for b in extract_epub(path).pages[0].boxes] == ["text"]
