import pytest
from reportlab.pdfgen import canvas

from textpipe import pipeline
from textpipe.metadata import read_metadata
from textpipe.pdf_info import pdf_author, pdf_title
from textpipe.types import PipelineOptions


@pytest.mark.parametrize(
    "raw",
    [None, "", "Document", "document1", "Untitled", "Untitled-1", "Microsoft Word - 10000.doc", "Microsoft Word - ",
     "Microsoft PowerPoint - Presentation1", "thesis_final.tex", "book.indd",
     "Présentation PowerPoint", "PowerPoint-Präsentation", "Documento1", "Sin título"],
)
def test_leftover_titles(raw):
    assert pdf_title(raw) == ""


@pytest.mark.parametrize(
    "raw", ["Document Design", "The Untitled Work", "Word by Word", "1984", "Presentation Zen", "Node.js in Action"]
)
def test_real_titles_stay(raw):
    assert pdf_title(raw) == raw


def test_title_after_the_program_name():
    assert pdf_title("Microsoft Word - Annual Report 2009") == "Annual Report 2009"


def test_authors():
    assert pdf_author("Administrator") == pdf_author(" user ") == pdf_author(None) == ""
    assert pdf_author("administrateur") == pdf_author("A Valued Microsoft Customer") == ""
    assert pdf_author("Eugene") == "Eugene"
    assert pdf_author("Usher") == "Usher"


def test_a_pdf_with_leftovers_gets_the_file_name(tmp_path):
    path = tmp_path / "source.pdf"
    c = canvas.Canvas(str(path))
    c.setTitle("Microsoft Word - 10000.doc")
    c.setAuthor("Administrator")
    c.setFont("Helvetica-Bold", 28)
    c.drawString(72, 700, "Some Heading")
    c.setFont("Helvetica", 11)
    for i in range(12):
        c.drawString(72, 640 - 14 * i, "This is an ordinary sentence of the body text of the book.")
    c.save()

    meta = read_metadata(path)
    assert (meta["title"], meta["author"]) == (None, None)
    text = pipeline.run(path, PipelineOptions(fallback_title="Common Stocks"))[0]
    assert text.title == "Common Stocks"
