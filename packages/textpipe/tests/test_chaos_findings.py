"""Bugs the chaos tests (tests/chaos/, docs/chaos-testing-plan.md) found,
kept as small deterministic regression tests. All are fixed. Pin a new
finding here with `xfail(strict=True)` until its fix lands."""

from __future__ import annotations

from pathlib import Path

from textpipe import pipeline

SAMPLE = Path(__file__).resolve().parents[3] / "samples" / "outline.epub"

_PROSE = " ".join(["The river ran quietly past the old mill, and nobody in the village remembered why."] * 6)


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


def test_the_word_back_in_a_sentence_is_kept():
    from lxml import html

    from textpipe.epub import _flatten_text

    p = html.fromstring('<p>They went <a href="#x" title="back">back</a> home.</p>')
    assert _flatten_text(p) == "They went back home."


def test_pdf_pages_are_closed_as_they_are_read(monkeypatch):
    """pdfium keeps an open page's decoded images, so reading a scanned book
    with every page open took 4.5 to 6.8 GB."""
    import pypdfium2 as pdfium

    from textpipe.extract import extract_document
    from textpipe.ocr import detect_scanned_pages_pdf

    pages = []
    most_open = 0
    get_page = pdfium.PdfDocument.get_page

    def counting(self, index):
        nonlocal most_open
        page = get_page(self, index)
        pages.append(page)
        most_open = max(most_open, sum(1 for p in pages if p.raw))
        return page

    monkeypatch.setattr(pdfium.PdfDocument, "get_page", counting)
    pdf = SAMPLE.parent / "paper.pdf"
    extract_document(pdf, use_ocr=False)
    detect_scanned_pages_pdf(pdf)
    assert len(pages) > 10
    assert most_open == 1


def test_text_of_only_function_words_is_cut_evenly():
    """The word cut steps back over function words ("of", "the"); with
    nothing else in the text it stepped back to one-word pieces."""
    from textpipe.chunk import split_long_text

    text = "of the and a to in " * 200
    ranges = split_long_text(text, 350)
    assert [s for s, _ in ranges[1:]] == [e for _, e in ranges[:-1]]
    assert ranges[-1][1] == len(text)
    assert len(ranges) <= 2 * len(text) / 350, len(ranges)
    assert max(e - s for s, e in ranges) <= 350
