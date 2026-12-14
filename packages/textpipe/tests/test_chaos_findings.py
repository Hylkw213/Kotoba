"""Bugs the chaos tests (tests/chaos/, docs/chaos-testing-plan.md) found,
pinned as small deterministic tests, `xfail(strict=True)` until fixed."""

from __future__ import annotations

import io
import itertools
import zipfile
import zlib
from pathlib import Path

import pytest

from textpipe import pipeline
from textpipe.epub_reader import EpubError

SAMPLE = Path(__file__).resolve().parents[3] / "samples" / "outline.epub"


def _epub_with_broken_deflate_stream() -> bytes:
    """outline.epub with one content document's compressed bytes damaged so
    that zlib (not the CRC check) is what notices."""
    src = zipfile.ZipFile(SAMPLE)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            dst.writestr(name, src.read(name), zipfile.ZIP_STORED if name == "mimetype" else zipfile.ZIP_DEFLATED)
    data = bytearray(out.getvalue())
    info = zipfile.ZipFile(io.BytesIO(bytes(data))).getinfo("EPUB/chapter1.xhtml")
    start = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    for i in range(start + 2, start + info.compress_size - 2, 3):
        trial = bytearray(data)
        trial[i] ^= 0xFF
        try:
            zipfile.ZipFile(io.BytesIO(bytes(trial))).read("EPUB/chapter1.xhtml")
        except zlib.error:
            return bytes(trial)
        except Exception:  # noqa: BLE001, S112 - CRC or other: try the next byte
            continue
    pytest.skip("couldn't make a zlib-level corruption of the sample")


@pytest.mark.xfail(strict=True, reason="chaos finding: a damaged EPUB shows a raw zlib error")
def test_broken_deflate_stream_is_handled_like_a_bad_crc(tmp_path):
    """The api shows the exception text to the user, so a raw "Error -3 while
    decompressing data" must never escape. Like a bad CRC, a damaged member
    is skipped with a warning (the rest of the book imports) or, where it
    is essential, reported as "This EPUB is damaged" (EpubError)."""
    path = tmp_path / "damaged.epub"
    path.write_bytes(_epub_with_broken_deflate_stream())
    try:
        _doc, chunks = pipeline.run(str(path))
    except EpubError:
        return
    assert chunks, "nothing imported"


@pytest.mark.xfail(strict=True, reason="chaos finding: the sentence splitter can cut inside a word")
def test_a_sentence_never_ends_inside_a_word():
    """Found on a real book (Project Gutenberg #40212): wtpsplit cut
    "tipstaff" into "tips" | "taff". The chunk joins its sentences with a
    space, so the engine said "tips taff", and the reader highlighted a
    sentence ending mid-word. A cut must fall where at least one side
    isn't a letter or digit."""
    from textpipe.sentences import split_sentences

    text = "To Thomas Gibbons, gentleman, my tipstaff, or any other tipstaff of his Majesty's Court of King's Bench,"
    spans = split_sentences(text)
    for (_, end), (start, _) in itertools.pairwise(spans):
        assert not (text[end - 1].isalnum() and text[start].isalnum() and end == start), (text[:end], text[start:])


_PROSE = " ".join(["The river ran quietly past the old mill, and nobody in the village remembered why."] * 6)


@pytest.mark.xfail(strict=True, reason="chaos finding: Gutenberg's 'back' links from enlarged images are read aloud")
def test_an_image_page_back_link_is_not_read_aloud(tmp_path):
    """Found on real books (Project Gutenberg #46274 says "back" 60 times):
    Gutenberg EPUBs give every enlarged illustration its own page, which
    ends in a navigation link back to the text, `<a title="back">back</a>`.
    It was imported as ordinary text and read aloud."""
    from .epub_builder import Doc, Toc, write_epub

    image_page = (
        '<div class="figcenter"><img src="images/i_001.jpg" alt=""/><br/>'
        '<a href="f0.xhtml#fig1" title="back">back</a></div>'
    )
    docs = [
        Doc(id="d0", file_name="f0.xhtml", body=f"<h1>Chapter One</h1><p>{_PROSE}</p>"),
        Doc(id="d1", file_name="f1.xhtml", body=image_page),
        Doc(id="d2", file_name="f2.xhtml", body=f"<h1>Chapter Two</h1><p>{_PROSE}</p>"),
    ]
    epub = write_epub(tmp_path / "b.epub", docs, toc=[Toc(href="f0.xhtml", title="Chapter One"),
                                                      Toc(href="f2.xhtml", title="Chapter Two")])
    _, chunks = pipeline.run(epub)
    spoken = [c.text.strip() for c in chunks]
    assert "back" not in spoken, spoken

