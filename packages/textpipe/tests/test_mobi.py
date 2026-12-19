"""MOBI reading: containers built by ``mobi_builder`` through
``mobi_reader`` and the stages that share code with EPUB."""

from __future__ import annotations

import random
import struct

import pytest

from textpipe.body_start import find_body_start
from textpipe.covers import extract_epub_cover
from textpipe.epub import extract_epub
from textpipe.metadata import read_metadata
from textpipe.mobi_reader import MobiBook, MobiError, _palmdoc_decompress
from textpipe.pipeline import run

from .mobi_builder import Book, build, build_both, index, jpeg, kf8, literal_huffcdic, string_offsets

BREAK = "<mbp:pagebreak/>"


def mobi6_html(head: str = "", toc_page: bool = False) -> bytes:
    """A two-chapter MOBI 6 text; FILEPOS markers are filled in."""
    html = (
        f"<html><head>{head}</head><body><p>Title page</p>{BREAK}"
        "<p><a></a><b>Chapter One</b></p><p>It began here.<a filepos=@NOTE@>[1]</a> Then went on.</p>"
        '<p><img recindex="00001"/></p>'
        f"{BREAK}<font size=3><p>Chapter Two</p><p>It ended.</p></font>"
        f"{BREAK}<p>[1] A note.</p>"
    )
    if toc_page:
        html += f"{BREAK}<h2>Contents</h2><ul><li><a filepos=@ONE@>Chapter One</a></li><li><a filepos=@TWO@>Chapter Two</a></li></ul>"
    html += "</body></html>"
    marks = {
        "@ONE@": "<a></a><b>Chapter One", "@TWO@": "<p>Chapter Two", "@NOTE@": "<p>[1] A note",
        "@TOC@": "<h2>Contents",
    }
    # Every marker becomes 10 digits, so first pad, then look up positions.
    for mark in marks:
        html = html.replace(mark, mark.ljust(10, "@"))
    for mark, target in marks.items():
        if mark in html:
            html = html.replace(mark.ljust(10, "@"), f"{html.encode().index(target.encode()):010d}")
    return html.encode()


def write(tmp_path, data: bytes):
    path = tmp_path / "book.mobi"
    path.write_bytes(data)
    return path


def texts(raw) -> list[list[str]]:
    return [[b.raw_text for b in page.boxes if b.boxclass != "image"] for page in raw.pages]


# ---- MOBI 6 ----------------------------------------------------------------


def test_mobi6_with_index(tmp_path):
    html = mobi6_html()
    labels = ["Chapter One", "Chapter Two"]
    at = string_offsets(labels)
    ncx = index(
        [(b"0", {1: [html.index(b"<a></a><b>")], 3: [at[0]], 4: [0]}), (b"1", {1: [html.index(b"<p>Chapter Two")], 3: [at[1]], 4: [0]})],
        {1: 1, 3: 1, 4: 1}, labels,
    )
    raw = extract_epub(write(tmp_path, build(Book(text=[html[:100], html[100:]], ncx=ncx, images=[jpeg()]))))
    assert texts(raw) == [
        ["Title page"],
        ["Chapter One", "It began here. Then went on."],  # note marker dropped
        ["Chapter Two", "It ended."],  # two paragraphs, though one <font> holds both
        ["[1] A note."],
    ]
    assert raw.toc == [(1, "Chapter One", 2), (1, "Chapter Two", 3)]
    # A contents entry in the middle of a paragraph cuts before it, and the
    # paragraph it names is a heading again.
    assert raw.pages[1].boxes[0].boxclass == "section-header"
    assert [b.boxclass for b in raw.pages[1].boxes].count("image") == 1


def test_mobi6_contents_page_replaces_a_missing_index_and_is_not_read(tmp_path):
    html = mobi6_html('<guide><reference type="toc" title="Contents" filepos=@TOC@ /></guide>', toc_page=True)
    raw = extract_epub(write(tmp_path, build(Book(text=[html], images=[jpeg()]))))
    assert raw.toc == [(1, "Chapter One", 2), (1, "Chapter Two", 3)]
    assert raw.page_count == 4
    assert not any("Contents" in t for page in texts(raw) for t in page)


def test_mobi6_cp1252(tmp_path):
    html = "<html><body><p>Caf\u00e9 \u201cbleu\u201d</p></body></html>".encode("cp1252")
    raw = extract_epub(write(tmp_path, build(Book(text=[html], codepage=1252, title="\u00c9t\u00e9"))))
    assert texts(raw) == [["Caf\u00e9 \u201cbleu\u201d"]]
    assert raw.metadata["title"] == "\u00c9t\u00e9"


def test_mobi6_control_characters(tmp_path):
    html = b"<html><body><b>\x01one&#2;<p>two\x0c</p></b>three</body></html>"
    assert texts(extract_epub(write(tmp_path, build(Book(text=[html])))))[0][-2:] == ["two", "three"]


def test_trailing_data_is_removed(tmp_path):
    # One sized entry (5 bytes with its size) and one multibyte byte.
    records = [b"<html><body><p>one " + b"\x00" + b"junk\x85", b"two</p></body></html>" + b"\x00" + b"junk\x85"]
    raw = extract_epub(write(tmp_path, build(Book(text=records, trailing_flags=0b11))))
    assert texts(raw) == [["one two"]]


# ---- compression -------------------------------------------------------------


def test_palmdoc_decompress():
    # literal, "space + char", copy of earlier output that overlaps itself, raw run
    assert _palmdoc_decompress(b"ab" + bytes([0xE3]) + struct.pack(">H", 0x8000 | 1 << 3 | 2) + b"\x02\xc3\xa9") == (
        "ab cccccc\u00e9".encode()
    )
    with pytest.raises(MobiError):
        _palmdoc_decompress(struct.pack(">H", 0x8000 | 9 << 3))  # before the start


def test_huffcdic(tmp_path):
    phrases = [(b"<html><body><p>", True), (b"again ", True), (bytes([254, 254]), False), (b"</p></body></html>", True)]
    text = bytes([255, 253, 254, 253, 252])  # phrase 2 is itself "again again "
    book = Book(text=[text], compression=17480, huff=literal_huffcdic(phrases))
    assert texts(extract_epub(write(tmp_path, build(book)))) == [["again again again again again"]]


def test_huffcdic_phrase_containing_itself_ends(tmp_path):
    book = Book(text=[b"\xff"], compression=17480, huff=literal_huffcdic([(b"\xff\xff", False)]))
    assert extract_epub(write(tmp_path, build(book))).page_count == 1


# ---- KF8 ---------------------------------------------------------------------


def check_kf8(raw):
    assert texts(raw) == [["Chapter One", "The first file."], ["Chapter Two", "Caf\u00e9 at the end."]]
    assert raw.toc == [(1, "Chapter One", 1), (1, "Chapter Two", 2), (2, "A note", 2)]
    image = next(b for b in raw.pages[0].boxes if b.boxclass == "image")
    assert (image.alt, image.img_width, image.img_height) == ("A picture", 200, 300)


def test_kf8(tmp_path):
    path = write(tmp_path, build(kf8()))
    check_kf8(extract_epub(path))
    with MobiBook(path) as book:
        assert book.guide == {"text": "part0001.xhtml#two"}
        assert b'href="part0001.xhtml#fn1"' in book.read(book.items[0])


def test_kf8_is_preferred_when_both_are_there(tmp_path):
    old = Book(text=[b"<html><body><p>Old</p></body></html>"], images=[jpeg()])
    check_kf8(extract_epub(write(tmp_path, build_both(old, kf8(images=[])))))  # images: only in the old part


def test_unreadable_kf8_falls_back_to_mobi6(tmp_path):
    old = Book(text=[b"<html><body><p>Old</p></body></html>"])
    path = write(tmp_path, build_both(old, kf8(skeletons=[b"not an index"])))
    assert texts(extract_epub(path)) == [["Old"]]


# ---- metadata, cover, whole pipeline -------------------------------------------


def test_metadata_and_cover(tmp_path):
    exth = [(100, b"Ann Author"), (100, b"Bob &amp; Co"), (503, b"Real Title"), (524, b"nl"), (201, struct.pack(">L", 1))]
    path = write(tmp_path, build(kf8(exth=exth, images=[jpeg(), jpeg(400, 800)])))
    assert read_metadata(path) == {
        "title": "Real Title", "authors": ["Ann Author", "Bob & Co"], "author": "Ann Author, Bob & Co", "series": None, "series_index": None,
    }
    metadata = extract_epub(path).metadata
    assert (metadata["title"], metadata["language"]) == ("Real Title", "nl")
    from textpipe.images import downscale_if_needed

    data, ext = extract_epub_cover(path)
    assert ext == "jpg"
    assert downscale_if_needed(data, ext)[2:] == (240, 480)  # the second image, scaled down


def test_pipeline_run(tmp_path):
    path = write(tmp_path, build(kf8()))
    document, chunks = run(path)
    assert document.title == "Full Name"
    assert [c.title for c in document.chapters][:2] == ["Chapter One", "Chapter Two"]
    assert "The first file." in " ".join(c.text for c in chunks)
    find_body_start(document, path)  # reads the file again; must accept a MOBI


# ---- files that can't be read ----------------------------------------------------


@pytest.mark.parametrize("make", [lambda: build(Book(text=[b"x"], encryption=2)), lambda: build(kf8(encryption=1))])
def test_drm_is_refused(tmp_path, make):
    with pytest.raises(MobiError, match="DRM-protected"):
        extract_epub(write(tmp_path, make()))


@pytest.mark.parametrize("data", [b"", b"PK\x03\x04", bytes(60) + b"TEXtREAd" + bytes(100), bytes(60) + b"BOOKMOBI"])
def test_not_a_mobi(tmp_path, data):
    with pytest.raises(MobiError, match="not a valid MOBI"):
        extract_epub(write(tmp_path, data))


def test_damaged_files_only_raise_mobi_error(tmp_path):
    old = Book(text=[mobi6_html()], images=[jpeg()])
    good = build_both(old, kf8())
    rng = random.Random(1)
    for n in range(300):
        data = bytearray(good)
        if n % 4 == 0:
            del data[rng.randrange(len(data)) :]
        else:
            for _ in range(rng.choice([1, 4, 30])):
                data[rng.randrange(len(data))] = rng.choice([0, 255, rng.randrange(256)])
        try:
            extract_epub(write(tmp_path, bytes(data)))
        except MobiError:
            pass
