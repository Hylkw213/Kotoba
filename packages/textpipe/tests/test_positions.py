"""Where sentences stand on the page (positions.py). Mostly checked by
reading back, with pdfium, the text under a sentence's rectangles.

To look at the rectangles, set POSITIONS_DEBUG_DIR: every page checked here
is then rendered into it with its rectangles drawn on top."""

from __future__ import annotations

import json
import os
import re
import unicodedata
from pathlib import Path

import pytest

pdfium = pytest.importorskip("pypdfium2")
pytest.importorskip("reportlab")

from textpipe import clean, pipeline, positions  # noqa: E402
from textpipe.extract import Box, Line, Page, RawDocument  # noqa: E402
from textpipe.types import Block, PipelineOptions, Sentence  # noqa: E402

from .conftest import SAMPLES_DIR  # noqa: E402
from .test_pdf_heuristic import _TATE, _block_font, _inkless_run, _pdf, _raw_pdf  # noqa: E402


def _run(pdf, tmp_path, **opts):
    out = tmp_path / "positions.json"
    doc, _ = pipeline.run(pdf, PipelineOptions(**opts), positions_path=out)
    found = json.loads(out.read_text())
    _debug_render(pdf, found)
    return doc, found


def _debug_render(pdf, found) -> None:
    outdir = os.environ.get("POSITIONS_DEBUG_DIR")
    if not outdir:
        return
    from PIL import ImageDraw

    Path(outdir).mkdir(parents=True, exist_ok=True)
    test = re.sub(r"\W+", "-", os.environ["PYTEST_CURRENT_TEST"].split("::")[-1])
    doc = pdfium.PdfDocument(str(pdf))
    for n in range(len(doc)):
        img = doc[n].render(scale=2).to_pil().convert("RGB")
        draw = ImageDraw.Draw(img)
        for i, rects in enumerate(found["sentences"].values()):
            for page, *box in rects:
                if page == n:
                    draw.rectangle([v * 2 for v in box], outline=("red", "blue", "green")[i % 3], width=2)
        img.save(Path(outdir) / f"{test}-{n}.png")


def _letters(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", text).lower() if ch.isalnum())


def _text_under(pdf, rects) -> str:
    """Letters whose middle is inside the rectangles (unrotated pages)."""
    doc = pdfium.PdfDocument(str(pdf))
    out = []
    for n, x0, y0, x1, y1 in rects:
        page = doc[n]
        height = page.get_height()
        tp = page.get_textpage()
        for i in range(tp.count_chars()):
            l, b, r, t = tp.get_charbox(i)
            if x0 <= (l + r) / 2 <= x1 and y0 <= height - (b + t) / 2 <= y1:
                out.append(tp.get_text_range(i, 1))
    return _letters("".join(out))


def _sentences(doc):
    return [(s, b.text[s.char_start - b.char_start : s.char_end - b.char_start]) for b in doc.blocks for s in b.sentences]


def test_ten_sentences_of_a_two_column_paper_are_where_the_page_has_them(tmp_path):
    pdf = SAMPLES_DIR / "paper.pdf"
    doc, found = _run(pdf, tmp_path)
    everything = _sentences(doc)
    assert {s.id for s, _ in everything} == set(found["sentences"])
    # left out of the text, so more stands on the page than is read
    plain = [(s, t) for s, t in everything if len(t) > 60]
    sampled = plain[:: len(plain) // 10][:10]
    assert len(sampled) == 10
    for s, text in sampled:
        under = re.sub(r"\d", "", _text_under(pdf, found["sentences"][s.id]))
        assert under == re.sub(r"\d", "", _letters(text)), text


def _column(c, x, y, lines):
    c.setFont("Helvetica", 10)
    for k, line in enumerate(lines):
        c.drawString(x, y - 12 * k, line)


_LEFT = [
    "The first sentence of this column ends here.",
    "The second one is long enough to run over the",
    "end of the column and it goes on quite natu-",
]
_RIGHT = [
    "rally at the top of the next, where it ends. The",
    "third sentence stands in this column only, and",
    "has nothing to do with the other one at all.",
]


def test_a_sentence_over_a_page_break_has_rectangles_on_both_pages(tmp_path):
    def draw(c, i):
        _column(c, 72, 400, (_LEFT, _RIGHT)[i])

    pdf = _pdf(tmp_path, draw, pages=2)
    doc, found = _run(pdf, tmp_path, ocr="off")
    crossing = next(s for s, t in _sentences(doc) if "naturally" in t)
    rects = found["sentences"][crossing.id]
    assert [r[0] for r in rects] == [0, 0, 1]
    # the hyphen at the break isn't in the text, the rest is
    assert _text_under(pdf, rects).startswith("thesecondoneislongenough")
    assert _text_under(pdf, rects).endswith("naturallyatthetopofthenextwhereitends")


def test_lines_in_two_columns_get_separate_rectangles():
    """The same block over two columns (the pipeline may or may not join
    them): one rectangle per line, none across the gutter."""
    lines = [Line(t, (x, y, x + 200, y + 10)) for t, x, y in
             [("It starts on", 50, 700), ("the left and", 50, 712), ("ends on the right.", 320, 60)]]
    raw = RawDocument(1, [Page(0, 612, 792, [Box(0, "text", (50, 60, 520, 722), 10, 0, lines)])], [], {})
    text = "It starts on the left and ends on the right."
    block = Block(id="b0", chapter_id="c", kind="text", page=0, text=text, char_start=0, char_end=len(text),
                  sentences=[Sentence(id="b0:s0", block_id="b0", char_start=0, char_end=len(text))])
    found = positions.locate(raw, [block], [[(0, 0)]])
    assert found["sentences"]["b0:s0"] == [[0, 50, 700, 250, 710], [0, 50, 712, 250, 722], [0, 320, 60, 520, 70]]


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_rotated_pages_are_given_as_shown(tmp_path, rotate):
    """The page is read turned; its rectangles are for the page as shown.
    Checked against the ink of the rendered page."""

    def draw(c, i):
        c.setPageRotation(rotate)
        _column(c, 72, 500, [f"Line number {k} of a paragraph that keeps on going for quite a while" for k in range(6)])

    pdf = _pdf(tmp_path, draw)
    _, found = _run(pdf, tmp_path, ocr="off")
    page = pdfium.PdfDocument(pdf)[0]
    assert found["pages"] == [[pytest.approx(v, abs=0.02) for v in page.get_size()]]
    rects = [r for rs in found["sentences"].values() for r in rs]
    _assert_covers_ink(page, rects)


def test_vertical_japanese_has_tall_rectangles(tmp_path):
    fonts, codes = _block_font("".join(sorted(set(_TATE))))
    n = 18
    ops = [_inkless_run(codes, 12, f"0 -1 1 0 {500 - 22 * k} 760", _TATE[k * n : (k + 1) * n]) for k in range(-(-len(_TATE) // n))]
    pdf = _raw_pdf(tmp_path, b"\n".join(ops), fonts)
    _, found = _run(pdf, tmp_path, ocr="off")
    rects = [r for rs in found["sentences"].values() for r in rs]
    full = [r for r in rects if r[4] - r[2] > 150]
    assert full and all(r[3] - r[1] < 20 for r in full)
    _assert_covers_ink(pdfium.PdfDocument(pdf)[0], rects)


def _assert_covers_ink(page, rects) -> None:
    """All ink is inside the rectangles, and each has some."""
    from PIL import ImageDraw

    img = page.render(scale=2, grayscale=True).to_pil().convert("L").point(lambda v: 255 if v < 128 else 0)
    for r in rects:
        assert img.crop(tuple(int(v * 2) for v in r[1:])).getbbox(), r
    draw = ImageDraw.Draw(img)
    for r in rects:
        draw.rectangle([r[1] * 2 - 3, r[2] * 2 - 3, r[3] * 2 + 3, r[4] * 2 + 3], fill=0)
    assert img.getbbox() is None


def test_scanned_page_has_positions(tmp_path):
    pdf = SAMPLES_DIR / "scanned.pdf"
    doc, found = _run(pdf, tmp_path)
    assert {s.id for s, _ in _sentences(doc)} == set(found["sentences"])
    page = pdfium.PdfDocument(str(pdf))[0]
    w, h = page.get_size()
    for rects in found["sentences"].values():
        for _, x0, y0, x1, y1 in rects:
            assert 0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h and y1 - y0 < 30


def test_a_page_whose_text_has_no_place_has_no_positions():
    """`ocr.py`'s second pass knows only the text of a page."""
    raw = RawDocument(1, [Page(0, 612, 792, [Box(0, "text", (0, 0, 612, 792), None, 0, [Line("Some text.", (0, 0, 612, 792))])])], [], {})
    block = Block(id="b0", chapter_id="c", kind="text", page=0, text="Some text.", char_start=0, char_end=10,
                  sentences=[Sentence(id="b0:s0", block_id="b0", char_start=0, char_end=10)])
    assert positions.locate(raw, [block], [[(0, 0)]])["sentences"] == {}


@pytest.mark.parametrize("lines", [
    ["A soft\u00adhyphen, a \ufb01gure and e\u0301tude", "  that wrap- ", "ped twice."],
    ["As shown [12], [3-5]  and (Smith et al., 2020) see", "https://example.org/a-b. The end\ue00012\ue001."],
    ["self-", "aware and well-", "known pre-", "dicts", "", "  "],
    ["\u1112\u1161\u11ab text", "[1]", "\ue0003\ue001"],
])
def test_tracked_cleaning_is_the_same_as_cleaning(lines):
    box = Box(0, "text", (0, 0, 1, 1), None, 0, [Line(t, (0, 0, 1, 1)) for t in lines])
    text, origins = positions._clean_box(box, 0, None)
    assert text == clean.clean_box_text(lines)
    assert len(origins) == len(text)
    assert origins == sorted(origins)


def test_nothing_is_written_for_an_epub(tmp_path):
    out = tmp_path / "positions.json"
    pipeline.run(SAMPLES_DIR / "outline.epub", positions_path=out)
    assert not out.exists()
