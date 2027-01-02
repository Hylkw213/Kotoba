from pathlib import Path

from textpipe.epub import extract_epub
from textpipe.metadata import read_metadata

from .epub_builder import Doc, write_epub


def _book(tmp_path: Path, meta_xml: str, **kw) -> Path:
    out = tmp_path / "b.epub"
    write_epub(out, [Doc("c1", "c1.xhtml", "<p>Hello there. This is text.</p>")], **kw)
    if meta_xml:
        import zipfile

        src = zipfile.ZipFile(out)
        files = {n: src.read(n) for n in src.namelist()}
        src.close()
        files["EPUB/content.opf"] = files["EPUB/content.opf"].replace(
            b"</metadata>", meta_xml.encode() + b"</metadata>"
        )
        with zipfile.ZipFile(out, "w") as zf:
            zf.writestr("mimetype", files.pop("mimetype"), compress_type=zipfile.ZIP_STORED)
            for n, d in files.items():
                zf.writestr(n, d)
    return out


def test_calibre_series(tmp_path):
    p = _book(
        tmp_path,
        '<meta name="calibre:series" content="Foundation"/><meta name="calibre:series_index" content="2.0"/>',
        authors=["Isaac Asimov"],
    )
    m = read_metadata(p)
    assert m["author"] == "Isaac Asimov"
    assert m["series"] == "Foundation"
    assert m["series_index"] == 2.0


def test_epub3_collection(tmp_path):
    p = _book(
        tmp_path,
        '<meta property="belongs-to-collection" id="c01">Dune Chronicles</meta>'
        '<meta refines="#c01" property="collection-type">series</meta>'
        '<meta refines="#c01" property="group-position">3</meta>',
        authors=["A", "B"],
    )
    m = read_metadata(p)
    assert m["author"] == "A, B"
    assert (m["series"], m["series_index"]) == ("Dune Chronicles", 3.0)


def test_epub_without_series(tmp_path):
    m = read_metadata(_book(tmp_path, "", authors=[]))
    assert m.pop("title")
    assert m == {"authors": [], "author": None, "series": None, "series_index": None}


def test_garbage_file(tmp_path):
    p = tmp_path / "x.pdf"
    p.write_bytes(b"nope")
    assert read_metadata(p)["author"] is None


def test_pdf_author(tmp_path):
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument.new()
    pdf.new_page(100, 100)
    p = tmp_path / "a.pdf"
    pdf.save(str(p))
    assert read_metadata(p)["author"] is None


def test_raw_document_carries_series(tmp_path):
    p = _book(tmp_path, '<meta name="calibre:series" content="S"/>')
    assert extract_epub(p).metadata["series"] == "S"


def test_wrapped_title_author_and_series_are_on_one_line(tmp_path):
    p = _book(
        tmp_path,
        '<meta property="belongs-to-collection">The Long\n    Series</meta>',
        title="A Title\n      Wrapped",
        authors=["Jane\n   Doe"],
    )
    m = read_metadata(p)
    assert (m["title"], m["author"], m["series"]) == ("A Title Wrapped", "Jane Doe", "The Long Series")
    raw = extract_epub(p).metadata
    assert (raw["title"], raw["authors"], raw["series"]) == ("A Title Wrapped", ["Jane Doe"], "The Long Series")
