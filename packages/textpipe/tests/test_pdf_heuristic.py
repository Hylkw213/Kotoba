"""Focused tests for the pypdfium2 heuristic PDF backend (pdf_heuristic.py),
each on a tiny synthetic PDF built with reportlab. They pin down layouts
found in the real-world regression corpus (see SPIKE-pdfium-heuristic.md,
"Corpus regression run") without committing any corpus file."""

from __future__ import annotations

import io

import pytest

pytest.importorskip("pypdfium2")
reportlab = pytest.importorskip("reportlab")

from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.pdfgen import canvas as rl_canvas  # noqa: E402

from textpipe import ocr, pdf_heuristic  # noqa: E402
from textpipe.layout import classify  # noqa: E402
from textpipe.structure import detect_chapters  # noqa: E402

W, H = A4
BODY = (
    "The quick brown fox jumps over the lazy dog while the patient reader "
    "listens to every word of this perfectly ordinary paragraph of prose."
)


def _paragraph(c, x: float, y: float, n: int = 6, size: float = 10, width: int = 80) -> float:
    """Draw ``n`` lines of body text from (x, y) downwards; return next y."""
    words = (BODY + " ") * 8
    c.setFont("Helvetica", size)
    for i in range(n):
        start = (i * width) % (len(words) - width)
        c.drawString(x, y, words[start : start + width].strip())
        y -= size * 1.2
    return y


def _pdf(tmp_path, draw, name: str = "t.pdf", pages: int = 1, **kw) -> str:
    path = tmp_path / name
    c = rl_canvas.Canvas(str(path), pagesize=kw.get("pagesize", A4))
    for i in range(pages):
        draw(c, i)
        c.showPage()
    c.save()
    return str(path)


def _kinds(raw, page: int = 0) -> list[tuple[str, str]]:
    return [(b.boxclass, " ".join(l.text for l in b.lines)) for b in raw.pages[page].boxes]


def _spoken(raw, page: int = 0) -> str:
    return " ".join(t for k, t in _kinds(raw, page) if k in ("text", "section-header", "list-item", "title"))


# --- page geometry: /Rotate, CropBox ---------------------------------------


def _numbered_lines(c, x: float, y: float, n: int = 8, size: float = 11) -> None:
    c.setFont("Helvetica", size)
    for i in range(n):
        c.drawString(x, y - i * size * 1.2, f"Line number {i} of a paragraph that keeps going and going for a while.")


def _assert_numbered_in_order(text: str, n: int = 8) -> None:
    pos = [text.find(f"Line number {i} ") for i in range(n)]
    assert all(p >= 0 for p in pos), text
    assert pos == sorted(pos), text


@pytest.mark.parametrize("rotate", [90, 180, 270])
def test_sideways_page_reads_in_line_order(tmp_path, rotate):
    """/Rotate on a page whose text is horizontal in user space: the page
    is *shown* sideways or upside down. pdfium orders a text page's chars by
    display lines, which interleaved the lines; the page is re-rotated in
    memory so its text reads left-to-right again."""

    def draw(c, i):
        c.setPageRotation(rotate)  # reportlab swaps the MediaBox for 90/270
        top = W if rotate in (90, 270) else H
        _numbered_lines(c, 40, top - 60)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    _assert_numbered_in_order(_spoken(raw))


def test_landscape_page_with_rotated_text_is_read(tmp_path):
    """The common landscape case: content drawn rotated in user space and
    /Rotate 90 so it shows upright. Its chars used to be dropped as
    'rotated text'."""

    def draw(c, i):
        # MediaBox is H x W (landscape user space); /Rotate 90 shows it
        # portrait. Text running up user space (+y) reads left-to-right
        # on screen; successive lines step towards +x (down the screen).
        c.setPageRotation(90)
        c.saveState()
        c.translate(60, 40)
        c.rotate(90)
        _numbered_lines(c, 0, 0)
        c.restoreState()

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    _assert_numbered_in_order(_spoken(raw))


def test_margin_stamp_still_dropped(tmp_path):
    """A vertical arXiv-style stamp in the margin isn't the page's text
    direction: still set aside."""

    def draw(c, i):
        _numbered_lines(c, 72, H - 100)
        c.saveState()
        c.translate(30, 200)
        c.rotate(90)
        c.setFont("Helvetica", 14)
        c.drawString(0, 0, "arXiv:0000.00000v1 [cs.XX] 1 Jan 2026")
        c.restoreState()

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    assert "arXiv" not in _spoken(raw)
    _assert_numbered_in_order(_spoken(raw))


def test_cropbox_hides_text_outside_it_and_sets_the_frame(tmp_path):
    def draw(c, i):
        c.setCropBox((40, 80, W - 40, H - 30))
        c.setFont("Helvetica", 10)
        c.drawString(72, 50, "PRINTER MARK outside the crop box")
        _numbered_lines(c, 72, H - 100)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    page = raw.pages[0]
    assert (round(page.width), round(page.height)) == (round(W - 80), round(H - 110))
    assert "PRINTER MARK" not in " ".join(t for _, t in _kinds(raw))
    first = next(b for b in page.boxes if b.lines)
    # y measured from the crop box's top edge (30 pt below the media box's)
    assert first.bbox[1] == pytest.approx(100 - 30 - 11 * 0.8, abs=4)


# --- images and form XObjects ---------------------------------------------


def _png(w: int = 40, h: int = 40):
    from PIL import Image
    from reportlab.lib.utils import ImageReader

    buf = io.BytesIO()
    Image.new("RGB", (w, h), (120, 30, 30)).save(buf, format="PNG")
    buf.seek(0)
    return ImageReader(buf)


def test_clipped_oversized_image_does_not_make_a_text_page_scanned(tmp_path):
    """An image placed far larger than the page but clipped to a small
    window: its raw bounds (tens of thousands of points) must not count as
    page coverage -- that sent a native-text page to OCR."""

    def draw(c, i):
        _numbered_lines(c, 72, H - 400)
        c.saveState()
        p = c.beginPath()
        p.rect(150, H - 300, 250, 150)
        c.clipPath(p, stroke=0)
        c.drawImage(_png(), 150, -20000, 250, 40000)
        c.restoreState()

    path = _pdf(tmp_path, draw)
    raw = pdf_heuristic.extract_document(path, use_ocr=True)
    assert not raw.pages[0].full_ocred
    _assert_numbered_in_order(_spoken(raw))

    from textpipe import ocr

    assert ocr.detect_scanned_pages_pdf(path) == []


def test_page_wrapped_in_a_form_xobject_is_text_not_a_figure(tmp_path):
    """Some producers (re-stamped arXiv PDFs, pdfpages) draw a whole page
    as one form XObject. With a few rules inside it looked like an embedded
    graphic, and every line on the page was absorbed into a 'picture'."""

    def draw(c, i):
        c.beginForm("wrapped")
        _numbered_lines(c, 72, H - 100, n=20)
        for k in range(8):  # a small diagram's worth of vector paths
            c.line(100 + 10 * k, 200, 110 + 10 * k, 260)
        c.endForm()
        c.doForm("wrapped")

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    assert not any(k in ("picture", "image") and "Line number" in t for k, t in _kinds(raw))
    _assert_numbered_in_order(_spoken(raw), 20)


def test_figure_form_still_absorbs_its_labels(tmp_path):
    def draw(c, i):
        _numbered_lines(c, 72, H - 100, n=12)
        c.beginForm("fig")
        c.setFont("Helvetica", 8)
        c.drawString(160, 250, "axis label")
        for k in range(10):
            c.line(150 + 20 * k, 260, 160 + 20 * k, 400)
        c.endForm()
        c.doForm("fig")

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    assert "axis label" not in _spoken(raw)
    assert any(k in ("picture", "image") for k, _ in _kinds(raw))


def test_white_line_backgrounds_are_not_a_figure(tmp_path):
    """Word draws a white filled rectangle behind every line of a shaded
    paragraph; clustered, they looked like a vector figure that swallowed
    the paragraph."""

    def draw(c, i):
        c.setFillColorRGB(1, 1, 1)
        for k in range(8):
            c.rect(70, H - 104 - k * 13.2, 460, 13.2, stroke=0, fill=1)
        c.setFillColorRGB(0, 0, 0)
        _numbered_lines(c, 72, H - 100)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    _assert_numbered_in_order(_spoken(raw))


def test_prose_inside_a_vector_cluster_stays_text(tmp_path):
    """A visible box/frame drawn around body paragraphs is decoration: a
    figure's labels are short, never several lines of body-size prose."""

    def draw(c, i):
        c.setStrokeColorRGB(0.6, 0.6, 0.6)
        for k in range(8):
            c.line(66, H - 90 - k * 13.2, 70, H - 90 - k * 13.2)
        c.rect(66, H - 210, 470, 125, stroke=1, fill=0)
        _numbered_lines(c, 72, H - 100)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    _assert_numbered_in_order(_spoken(raw))


# --- tables, captions, contents pages -----------------------------------------


def test_link_underlines_do_not_make_a_table(tmp_path):
    """Underlined hyperlinks on consecutive lines have the same x extent --
    they used to be grouped like booktabs rules and the lines between them
    became a silent table."""

    def draw(c, i):
        c.setFont("Helvetica", 10)
        y = H - 100
        for k in range(6):
            s = f"Reference {k}: https://example.org/a/very/long/link/number/{k}"
            c.drawString(72, y, s)
            c.line(72, y - 1.5, 72 + c.stringWidth(s, "Helvetica", 10) - 50, y - 1.5)
            y -= 14
        _numbered_lines(c, 72, y - 20)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    assert not any(k == "table" for k, _ in _kinds(raw))
    assert all(f"Reference {k}:" in _spoken(raw) for k in range(6))


def _booktabs(c, y_top: float, rows: int = 3) -> float:
    c.setLineWidth(0.8)
    c.line(150, y_top, 450, y_top)
    c.setFont("Helvetica", 9)
    c.drawString(160, y_top - 11, "model")
    c.drawString(380, y_top - 11, "error")
    c.line(150, y_top - 15, 450, y_top - 15)
    y = y_top - 27
    for r in range(rows):
        c.drawString(160, y, f"net-{r}")
        c.drawString(380, y, f"{20 + r}.5")
        y -= 12
    c.line(150, y + 7, 450, y + 7)
    return y


def test_caption_between_two_stacked_tables_is_spoken(tmp_path):
    def draw(c, i):
        _numbered_lines(c, 72, H - 80, n=4)
        y = _booktabs(c, H - 150)
        c.setFont("Helvetica", 9)
        c.drawString(150, y - 6, "Table 4. Error rates of single models on the validation set.")
        y = _booktabs(c, y - 24)
        c.drawString(150, y - 6, "Table 5. Error rates of ensembles.")

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    caps = [t for k, t in _kinds(raw) if k == "caption"]
    assert any(t.startswith("Table 4.") for t in caps), _kinds(raw)
    assert any(t.startswith("Table 5.") for t in caps), _kinds(raw)
    assert not any("net-1" in t for k, t in _kinds(raw) if k != "table")


def test_contents_page_leader_rows_are_silent(tmp_path):
    def draw(c, i):
        c.setFont("Helvetica-Bold", 14)
        c.drawString(72, H - 80, "Contents")
        c.setFont("Helvetica", 10)
        y = H - 110
        for k, title in enumerate(["Preface", "The Ionian School", "The Pythagoreans"]):
            c.drawString(72, y, title)
            c.drawString(250, y, ". " * 40)  # one run of leader dots
            c.drawRightString(520, y, str(3 + 7 * k))
            y -= 14
        for k, title in enumerate(["Euclid", "Archimedes"]):
            c.drawString(72, y, title)
            for x in range(300, 500, 30):  # widely spaced single dots
                c.drawString(x, y, ".")
            c.drawRightString(520, y, str(40 + k))
            y -= 14
        _numbered_lines(c, 72, y - 30)
        c.setFont("Helvetica", 10)
        c.drawString(72, y - 160, "- Je n'aime que toi au monde...")
        c.drawString(72, y - 174, "He turned to the window. . .")

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    spoken = _spoken(raw)
    assert ". . . ." not in spoken and "Preface" not in spoken and "Archimedes" not in spoken, spoken
    # a prose ellipsis is not a leader
    assert "que toi au monde" in spoken and "turned to the window" in spoken, spoken
    assert any(k == "table" for k, _ in _kinds(raw))
    _assert_numbered_in_order(spoken)


# --- headers, headings, paragraphs ------------------------------------------


def test_section_running_head_at_body_size_is_a_page_header(tmp_path):
    """A running head that names the current section (here in lower case,
    as small-caps fonts encode it) repeats on a handful of pages only --
    fewer than the 30%-of-pages rule needs in a long book."""

    def draw(c, i):
        c.setFont("Helvetica", 10)
        if i < 4:
            c.drawCentredString(W / 2, H - 30, "introduction.")
        c.drawRightString(W - 40, H - 30, str(i + 1))
        _numbered_lines(c, 72, H - 100, size=10)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw, pages=14), use_ocr=False)
    for p in range(4):
        assert ("page-header", "introduction.") in _kinds(raw, p)


def test_wrapped_line_starting_with_a_number_continues_the_paragraph(tmp_path):
    def draw(c, i):
        c.setFont("Helvetica", 10)
        lines = [
            "Figure 5. A deeper residual function for ImageNet. Left: a building block as in Fig. 3 for ResNet-",
            "34. Right: a bottleneck building block for ResNet-50/101/152, which we use for all deep models",
            "in the rest of this paper.",
        ]
        for k, s in enumerate(lines):
            c.drawString(60, H - 100 - 12 * k, s)
        c.drawString(60, H - 160, "1. Apples")
        c.drawString(60, H - 172, "2. Oranges")

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    kinds = _kinds(raw)
    assert any("Left: a building block" in t and "34. Right" in t for _, t in kinds), kinds
    assert ("list-item", "1. Apples") in kinds and ("list-item", "2. Oranges") in kinds


def test_bold_run_in_heading_is_a_paragraph_not_a_section_header(tmp_path):
    def draw(c, i):
        _numbered_lines(c, 72, H - 80, n=6, size=10)
        t = c.beginText(72, H - 170)
        t.setFont("Helvetica-Bold", 10)
        t.textOut("Identity vs. Projection Shortcuts. ")
        t.setFont("Helvetica", 10)
        t.textOut("We have shown that")
        c.drawText(t)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(72, H - 200, "Deeper Bottleneck Architectures")
        _numbered_lines(c, 72, H - 220, n=4, size=10)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    kinds = _kinds(raw)
    assert not any(k == "section-header" and t.startswith("Identity") for k, t in kinds), kinds
    assert ("section-header", "Deeper Bottleneck Architectures") in kinds


def test_paragraph_first_line_in_bigger_type_is_not_a_heading(tmp_path):
    """A drop-capped (or OCR-mismeasured) first line, with the paragraph
    continuing in lower case right below it, isn't a section header."""

    def draw(c, i):
        _numbered_lines(c, 72, H - 80, n=6, size=10)
        c.setFont("Helvetica", 13)
        c.drawString(72, H - 170, "THROUGH these great doors in other days carriages rolled")
        c.setFont("Helvetica", 10)
        c.drawString(72, H - 184, "as motor-cars roll in ours, or as they did roll until the Germans came,")
        c.drawString(72, H - 196, "and at the other end of the porte-cochere the garden opened.")

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    assert not any(k == "section-header" and t.startswith("THROUGH") for k, t in _kinds(raw)), _kinds(raw)


def test_title_page_stack_keeps_its_heading(tmp_path):
    def draw(c, i):
        c.setFont("Helvetica", 24)
        c.drawCentredString(W / 2, H - 200, "Armance")
        c.setFont("Helvetica", 9)
        c.drawCentredString(W / 2, H - 222, "ou")
        c.setFont("Helvetica", 14)
        c.drawCentredString(W / 2, H - 246, "Quelques scenes d'un salon de Paris")
        _numbered_lines(c, 72, H - 400, n=10, size=10)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    assert ("section-header", "Armance") in _kinds(raw), _kinds(raw)


def test_ruled_box_around_paragraphs_is_read_not_a_table(tmp_path):
    """NIST SP 800-63-3 lays out a whole page of guidance as a one-column
    Word table: rules between boxed paragraphs. That's prose, not a
    table (whose cells are short)."""

    def draw(c, i):
        y = H - 90
        for box in range(3):
            c.line(70, y, 530, y)
            _numbered_lines(c, 72, y - 16, n=5, size=10)
            y -= 16 + 5 * 12 + 10
        c.line(70, y, 530, y)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    assert not any(k == "table" for k, _ in _kinds(raw)), _kinds(raw)
    assert _spoken(raw).count("Line number 4 ") == 3


def test_ocr_headings_must_look_like_headings(tmp_path):
    """OCR type size is estimated from word boxes; a short sentence in
    slightly bigger-looking type ("Filby became pensive.") became a heading
    -- and a chapter -- while real headings ("CHAPTER II.") must survive."""
    pytest.importorskip("pytesseract")
    import shutil

    if not shutil.which("tesseract"):
        pytest.skip("tesseract not installed")
    import pypdfium2 as pdfium

    def draw(c, i):
        c.setFont("Times-Roman", 22)
        c.drawCentredString(W / 2, H - 100, "CHAPTER II.")
        y = H - 150
        c.setFont("Times-Roman", 12)
        for k in range(6):
            c.drawString(72, y, "The Time Traveller paused, and the fire flickered in the grate behind him.")
            y -= 15
        c.setFont("Times-Roman", 17)
        c.drawString(72, y - 10, "Filby became pensive.")
        c.setFont("Times-Roman", 12)
        y -= 45
        for k in range(6):
            c.drawString(72, y, "Then the Psychologist looked at the clock and we all looked at the lamp.")
            y -= 15

    text_pdf = _pdf(tmp_path, draw, name="text.pdf")
    doc = pdfium.PdfDocument(text_pdf)
    img = doc[0].render(scale=200 / 72, grayscale=True).to_pil()
    doc.close()
    scan = tmp_path / "scan.pdf"
    img.save(scan, resolution=200.0)

    raw = pdf_heuristic.extract_document(str(scan), use_ocr=True)
    assert raw.pages[0].full_ocred
    kinds = _kinds(raw)
    assert ("section-header", "CHAPTER II.") in kinds, kinds
    assert not any(k == "section-header" and "pensive" in t for k, t in kinds), kinds


def test_numbered_small_caps_heading_at_body_size(tmp_path):
    """ICLR-style headings: regular weight, capitals, no bigger than body
    text ("2 ALGORITHM", "2.1 ADAM'S UPDATE RULE")."""

    def draw(c, i):
        _numbered_lines(c, 72, H - 80, n=5, size=10)
        c.setFont("Times-Roman", 9.6)
        c.drawString(72, H - 160, "2 ALGORITHM")
        _numbered_lines(c, 72, H - 180, n=5, size=10)
        c.setFont("Times-Roman", 8)
        c.drawString(72, H - 260, "2.1 ADAM'S UPDATE RULE")
        _numbered_lines(c, 72, H - 280, n=5, size=10)
        c.setFont("Times-Roman", 10)
        c.drawString(72, H - 360, "3 In this short line the 3 is a number")

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    kinds = _kinds(raw)
    assert ("section-header", "2 ALGORITHM") in kinds, kinds
    assert ("section-header", "2.1 ADAM'S UPDATE RULE") in kinds, kinds
    assert not any(k == "section-header" and t.startswith("3 In") for k, t in kinds), kinds


def test_boxed_note_in_smaller_type_is_read(tmp_path):
    """A disclaimer box: a frame of path segments and rules around
    paragraphs set smaller than the body (NIST SP 800-63-3 p. iii)."""

    def draw(c, i):
        _numbered_lines(c, 72, H - 80, n=20, size=12)
        for k in range(4):  # a frame drawn as separate segments
            c.line(62, H - 350 - 42.5 * k, 62, H - 392.5 - 42.5 * k)
            c.line(542, H - 350 - 42.5 * k, 542, H - 392.5 - 42.5 * k)
        c.line(62, H - 350, 542, H - 350)
        c.line(62, H - 520, 542, H - 520)
        c.setFont("Helvetica", 10)
        for k in range(8):
            c.drawString(72, H - 370 - 14 * k, f"Note {k}: certain commercial entities may be identified in this document.")

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    spoken = _spoken(raw)
    assert all(f"Note {k}:" in spoken for k in range(8)), _kinds(raw)


def test_wide_numeric_table_stays_silent(tmp_path):
    """Rows of a wide results table are long lines too, but numbers, not
    prose: the region is still a silent table."""

    def draw(c, i):
        _numbered_lines(c, 72, H - 80, n=10, size=10)
        y = H - 250
        c.setFont("Helvetica", 8)
        c.line(60, y + 10, 540, y + 10)
        c.drawString(62, y, "system net data mAP aero bike bird boat bottle bus car cat chair cow")
        c.line(60, y - 4, 540, y - 4)
        for r in range(8):
            y -= 11
            c.drawString(62, y, f"baseline VGG-{r} 07+12 73.2 76.5 79.0 70.9 65.5 52.1 83.1 84.7 86.4 52.0 81.9 65.7 84.8")
        c.line(60, y - 5, 540, y - 5)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    assert any(k == "table" for k, _ in _kinds(raw)), _kinds(raw)
    assert "73.2" not in _spoken(raw)


# --- second corpus run -------------------------------------------------------


def _raw_pdf(tmp_path, content: bytes, fonts: dict[bytes, bytes], name: str = "raw.pdf") -> str:
    """A one-page PDF written by hand, for font setups reportlab can't make
    (e.g. a CID font without a ToUnicode map). ``fonts`` maps resource
    names to font dictionaries; extra objects can be referenced from
    them as ``7 0 R`` onwards, passed in order after the fonts."""
    names = list(fonts)
    font_refs = b" ".join(b"/%s %d 0 R" % (n, 5 + i) for i, n in enumerate(names))
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << " + font_refs + b" >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
    ] + [fonts[n] for n in names]
    out = b"%PDF-1.4\n"
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    path = tmp_path / name
    path.write_bytes(out)
    return str(path)


def test_unmapped_glyphs_are_not_text(tmp_path):
    """Glyphs with no Unicode mapping (a CID font without ToUnicode) come
    out of pdfium as control characters or U+FFFD. They can't be spoken,
    and a block made only of them used to crash the sentence splitter."""
    content = (
        b"BT /F1 11 Tf 72 700 Td (A short line of ordinary prose.) Tj ET\n"
        b"BT /F2 11 Tf 72 600 Td <000100030004> Tj ET"
    )
    fonts = {
        b"F1": b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"F2": b"<< /Type /Font /Subtype /Type0 /BaseFont /Foo /Encoding /Identity-H /DescendantFonts [7 0 R] >>",
        b"X1": b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /Foo /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> /FontDescriptor 8 0 R /CIDToGIDMap /Identity >>",
        b"X2": b"<< /Type /FontDescriptor /FontName /Foo /Flags 4 /FontBBox [0 0 1000 1000] /ItalicAngle 0 /Ascent 800 /Descent -200 /CapHeight 700 /StemV 80 >>",
    }
    raw = pdf_heuristic.extract_document(_raw_pdf(tmp_path, content, fonts), use_ocr=False)
    texts = [t for _, t in _kinds(raw)]
    assert texts == ["A short line of ordinary prose."], texts


def test_a_short_page_in_an_unmapped_font_is_still_ocred(tmp_path):
    """The numbers of the glyphs can look like letters: "Summa" was "6XPPD"."""
    fonts = {
        b"F1": b"<< /Type /Font /Subtype /Type0 /BaseFont /Foo /Encoding /Identity-H /DescendantFonts [6 0 R] >>",
        b"X1": b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /Foo /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> /FontDescriptor 7 0 R /CIDToGIDMap /Identity >>",
        b"X2": b"<< /Type /FontDescriptor /FontName /Foo /Flags 4 /FontBBox [0 0 1000 1000] /ItalicAngle 0 /Ascent 800 /Descent -200 /CapHeight 700 /StemV 80 >>",
    }
    for text, scanned in ((b"/F1 11 Tf 72 700 Td <00360058005000500044> Tj", [0]), (b"/F2 11 Tf 72 700 Td (Summa) Tj", [])):
        path = _raw_pdf(
            tmp_path, b"BT " + text + b" ET",
            fonts | {b"F2": b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"},
        )
        assert ocr.detect_scanned_pages_pdf(path) == scanned


def test_bold_weight_on_every_body_font_is_not_a_heading_signal(tmp_path):
    """Ghostscript-converted TeX fonts (old arXiv PS->PDF) declare a StemV
    so large that pdfium reports every font, body included, as bold. Bold
    then says nothing: a short line between paragraphs, or an equation
    number on its own line, is not a section header."""
    ops = []
    y = 760

    def para(n):
        nonlocal y
        for _ in range(n):
            ops.append(b"BT /F1 11 Tf 72 %d Td (The quick brown fox jumps over the lazy dog while the reader listens on.) Tj ET" % y)
            y -= 13.5
        y -= 6

    para(5)
    ops.append(b"BT /F1 11 Tf 72 %d Td (where f is an arbitrary function. Now consider the transformations) Tj ET" % y)
    y -= 19.5
    ops.append(b"BT /F1 11 Tf 500 %d Td (\\(2.8\\)) Tj ET" % y)
    y -= 19.5
    para(4)
    ops.append(b"BT /F1 16 Tf 72 %d Td (A Real Heading) Tj ET" % (y - 10))
    y -= 40
    para(4)
    # a TeX bold font (CMBX) at body size is still a bold heading
    ops.append(b"BT /F2 11 Tf 72 %d Td (2. General idea) Tj ET" % (y - 6))
    y -= 26
    para(4)
    fonts = {
        b"F1": b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman /FontDescriptor 7 0 R >>",
        b"F2": b"<< /Type /Font /Subtype /Type1 /BaseFont /CMBX10 /FontDescriptor 7 0 R >>",
        b"FD": b"<< /Type /FontDescriptor /FontName /Times-Roman /Flags 34 /FontBBox [0 -250 1000 750] /ItalicAngle 0 /Ascent 750 /Descent -250 /CapHeight 683 /StemV 190 >>",
    }
    raw = pdf_heuristic.extract_document(_raw_pdf(tmp_path, b"\n".join(ops), fonts), use_ocr=False)
    heads = [t for k, t in _kinds(raw) if k == "section-header"]
    assert heads == ["A Real Heading", "2. General idea"], _kinds(raw)


def test_indented_list_item_with_inline_math_is_read(tmp_path):
    """An enumerated item (indented off the text margin) that contains an
    equation in a math font is still a sentence of prose, not a display
    formula -- the formula rule silenced whole numbered steps."""
    ops = []
    y = 760
    for _ in range(6):
        ops.append(b"BT /F1 10 Tf 72 %d Td (The quick brown fox jumps over the lazy dog while the reader listens to it.) Tj ET" % y)
        y -= 12
    y -= 8
    ops.append(
        b"BT /F1 10 Tf 90 %d Td (1. Sample values from the posterior using gradient-based sampling, using ) Tj "
        b"/F2 10 Tf (p\\(z|x\\) = p\\(z\\) + p\\(x|z\\)) Tj /F1 10 Tf (.) Tj ET" % y
    )
    y -= 12
    ops.append(b"BT /F1 10 Tf 90 %d Td (2. Fit a density estimator to these samples.) Tj ET" % y)
    y -= 20
    ops.append(b"BT /F2 10 Tf 200 %d Td (q\\(z\\) = p\\(z|x\\) + r) Tj ET" % y)
    y -= 20
    for _ in range(4):
        ops.append(b"BT /F1 10 Tf 72 %d Td (The quick brown fox jumps over the lazy dog while the reader listens to it.) Tj ET" % y)
        y -= 12
    fonts = {
        b"F1": b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"F2": b"<< /Type /Font /Subtype /Type1 /BaseFont /CMMI10 >>",
    }
    raw = pdf_heuristic.extract_document(_raw_pdf(tmp_path, b"\n".join(ops), fonts), use_ocr=False)
    kinds = _kinds(raw)
    assert any(k == "list-item" and t.startswith("1. Sample values") for k, t in kinds), kinds
    # a real display formula is still a formula
    assert any(k == "formula" and t.startswith("q(z)") for k, t in kinds), kinds


def test_fragments_of_a_tall_equation_are_silent(tmp_path):
    """A loss function with sums, limits and indicator functions, laid out
    like equation 3 of arXiv:1506.02640: it falls apart into small blocks,
    and the limits and "1obj ij" were read aloud. The prose around it,
    inline math and a short bullet right above a formula stay."""
    prose = b"The quick brown fox jumps over the lazy dog while the reader listens to it."
    ops = []

    def put(font: bytes, size: int, x: int, y: int, text: bytes) -> None:
        ops.append(b"BT /%s %d Tf %d %d Td (%s) Tj ET" % (font, size, x, y, text))

    for i in range(5):
        put(b"F1", 10, 72, 760 - 12 * i, prose)
    put(b"F1", 10, 72, 700, b"training we optimize the following")
    put(b"F1", 10, 72, 688, b"loss function:")
    for y in (650, 610):  # two rows: sum, sum, indicator, squared difference
        put(b"F2", 10, 120, y, b"+ X")
        put(b"F1", 7, 137, y + 9, b"S2")
        put(b"F1", 7, 130, y - 12, b"i=0")
        put(b"F2", 10, 150, y, b"X")
        put(b"F1", 7, 150, y - 12, b"j=0")
        put(b"F1", 7, 164, y + 1, b"1obj")
        put(b"F1", 7, 166, y - 7, b"ij")
        put(b"F2", 10, 184, y, b"x - y + z")
        put(b"F1", 7, 232, y + 6, b"2")
    put(b"F1", 10, 250, 610, b"(3)")
    ops.append(b"BT /F1 10 Tf 72 570 Td (where each cell predicts ) Tj /F2 10 Tf (B) Tj /F1 10 Tf ( bounding boxes and confidence scores for those boxes.) Tj ET")
    for i in range(4):
        put(b"F1", 10, 72, 558 - 12 * i, prose)
    put(b"F1", 10, 90, 490, b"\\225 Then compute")
    put(b"F2", 10, 180, 490, b"x + y - z")
    fonts = {
        b"F1": b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"F2": b"<< /Type /Font /Subtype /Type1 /BaseFont /CMMI10 >>",
    }
    raw = pdf_heuristic.extract_document(_raw_pdf(tmp_path, b"\n".join(ops), fonts), use_ocr=False)
    spoken = _spoken(raw)
    for piece in ("obj", "ij", "i=0", "j=0", "S2", "(3)"):
        assert piece not in spoken, _kinds(raw)
    assert "loss function:" in spoken
    assert "each cell predicts B bounding boxes" in spoken
    assert "Then compute" in spoken


def test_unruled_statistical_table_is_silent(tmp_path):
    """A statistical table without rules: a row label with leader dots,
    then columns of figures (census-style), and a plain grid of numbers.
    Read aloud it is minutes of "330,100 37,920 11.5 ..."; the layout model
    silenced it as a table. Prose with numbers in it stays."""

    def draw(c, i):
        _numbered_lines(c, 72, H - 60, n=4, size=10)
        c.setFont("Helvetica-Bold", 8)
        c.drawString(60, H - 130, "ALL RACES")
        c.setFont("Helvetica", 8)
        y = H - 142
        for k in range(8):
            c.drawString(60, y, f"{2022 - k}. . . . . . . . . . 330,{100 + k} 37,920")
            for x, v in ((220, "11.5 71,950 10,780"), (330, "15.0 200,200 21,240"), (440, "10.6 57,880"), (520, "5,897")):
                c.drawString(x, y, v)
            y -= 10
        for k, label in enumerate(["Refundable Child Tax Credit for families", "SNAP and school lunch programs"]):
            c.drawString(60, y, label + " . . . . . .")  # short leader, figures in their own cells
            for j, x in enumerate(range(240, 540, 40)):
                c.drawString(x, y, f"\u2013{1 + k + j / 10:.2f}")
            y -= 10
        y -= 20
        for k in range(6):  # no leaders, no rules: just a grid of figures
            for j, x in enumerate(range(100, 500, 60)):
                c.drawRightString(x, y, f"{(k + 1) * (j + 3) * 1.7:.1f}")
            y -= 10
        c.setFont("Helvetica", 10)
        c.drawString(72, y - 20, "In 2022 the official poverty rate was 11.5 percent, up 3.7 percentage points.")
        _numbered_lines(c, 72, y - 40, n=4, size=10)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    spoken = _spoken(raw)
    assert "37,920" not in spoken and "71,950" not in spoken and "10.2" not in spoken, spoken
    assert "school lunch" not in spoken and "1.30" not in spoken, spoken
    assert "poverty rate was 11.5 percent" in spoken, spoken
    _assert_numbered_in_order(spoken, 4)


def _results_table(c, x: float, y: float) -> None:
    """Labels, then three columns of figures, no rules; one row is bold
    (the best result), which used to turn its figures into headings."""
    c.setFont("Helvetica", 9)
    for dx, head in ((110, "mAP"), (150, "Combined"), (205, "Gain")):
        c.drawString(x + dx, y, head)
    rows = [("Fast model (2007 data)", "66.9", "72.4", ".6"), ("Fast model (small)", "59.2", "72.4", ".6"),
            ("Another network", "57.1", "72.1", ".3"), ("Ours", "63.4", "75.0", "3.2")]
    for k, (label, *figures) in enumerate(rows):
        c.setFont("Helvetica-Bold" if k == 3 else "Helvetica", 9)
        c.drawString(x, y - 14 - 12 * k, label)
        for dx, v in zip((130, 180, 225), figures):
            c.drawRightString(x + dx, y - 14 - 12 * k, v)


def test_table_without_borders_is_one_table_in_row_order(tmp_path):
    """Tables 1 and 2 of arXiv:1506.02640: each cell was a paragraph (or a
    heading), so "Skip tables" couldn't help. Prose above and below, the
    caption, and the other text column on the same lines stay."""

    def draw(c, i):
        _numbered_lines(c, 320, H - 60, n=4, size=9)
        _results_table(c, 320, H - 130)
        c.setFont("Helvetica", 9)
        c.drawString(320, H - 205, "Table 2: Model combination experiments on a data set.")
        _paragraph(c, 50, H - 60, n=24, size=9, width=50)  # the left column

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    tables = [t for k, t in _kinds(raw) if k == "table"]
    assert tables == [
        "mAP · Combined · Gain · Fast model (2007 data) · 66.9 · 72.4 · .6 · Fast model (small) · 59.2 · 72.4 · .6 · "
        "Another network · 57.1 · 72.1 · .3 · Ours · 63.4 · 75.0 · 3.2"
    ]
    others = " ".join(t for k, t in _kinds(raw) if k != "table")
    assert not any(v in others for v in ("66.9", "75.0", "3.2", "Ours", "Combined")), others
    assert "Table 2: Model combination" in others
    assert others.count("quick brown fox") >= 5  # the left column is whole
    assert not any(k == "section-header" for k, _ in _kinds(raw)), _kinds(raw)


def test_header_of_a_grid_of_figures_goes_with_it(tmp_path):
    """Table 3 of the same paper: short words above rows of figures."""

    def draw(c, i):
        _numbered_lines(c, 72, H - 60, n=4, size=10)
        c.setFont("Helvetica", 7)
        for x, t in ((72, "VOC 2012 test"), (160, "mAP aero bike bird"), (300, "boat bottle bus")):
            c.drawString(x, H - 130, t)
        for k in range(5):
            c.drawString(72, H - 140 - 9 * k, f"Model {k}")
            c.drawString(160, H - 140 - 9 * k, f"7{k}.7 85.0 7{k}.6 71.1")
            c.drawString(300, H - 140 - 9 * k, f"5{k}.3 4{k}.8 81.6")

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    spoken = _spoken(raw)
    assert "bottle" not in spoken and "VOC" not in spoken and "85.0" not in spoken, _kinds(raw)
    _assert_numbered_in_order(spoken, 4)


@pytest.mark.parametrize("margin", ["right", "left"])
@pytest.mark.parametrize("n", [14, 24])
def test_numbered_verse_is_read_without_its_line_numbers(tmp_path, margin, n):
    """Every fifth line numbered: four numbers on a page made their lines
    look like contents entries, and those lines were skipped."""

    def draw(c, i):
        c.setFont("Helvetica", 10)
        y = H - 80
        for k in range(1, n + 1):
            c.drawString(110, y, f"Here is verse line {k + 100} of the poem")
            if k % 5 == 0:
                if margin == "right":
                    c.drawRightString(420, y, str(k + 100))
                else:
                    c.drawString(72, y, str(k + 100))
            y -= 14 if k % 4 else 26  # stanzas

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    assert _spoken(raw).split() == " ".join(f"Here is verse line {k + 100} of the poem" for k in range(1, n + 1)).split()


def test_heading_right_above_a_table_is_not_its_header(tmp_path):
    """An appendix that starts with its table: the gap after the section's
    letter doesn't make the heading a row of cells."""

    def draw(c, i):
        _numbered_lines(c, 72, H - 60, n=6, size=10)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(72, H - 160, "H")
        c.drawString(92, H - 160, "Results on All Tasks")
        _results_table(c, 72, H - 178)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    assert "Results on All Tasks" in _spoken(raw), _kinds(raw)
    assert [t[:14] for k, t in _kinds(raw) if k == "table"] == ["mAP · Combined"]


def test_numbered_lists_and_verse_are_not_tables(tmp_path):
    """One column of numbers is a numbered list, or verse with line
    numbers: no table, and all of it is read."""

    def draw(c, i):
        c.setFont("Helvetica", 10)
        for k in range(6):
            c.drawString(72, H - 80 - 14 * k, f"{k + 1}.")
            c.drawString(110, H - 80 - 14 * k, f"Item {k} of the list")
        for k in range(15):
            c.drawString(72, H - 220 - 14 * k, f"A line of verse, the number {k} one")
            if k % 5 == 0:
                c.drawRightString(400, H - 220 - 14 * k, str(100 + k))

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    assert "Item 3 of the list" in _spoken(raw) and "the number 5 one" in _spoken(raw), _kinds(raw)


def test_contents_page_without_leaders_is_silent(tmp_path):
    """A thesis-style contents page: entries, no leader dots, page numbers
    right-aligned in one column."""

    def draw(c, i):
        c.setFont("Helvetica-Bold", 14)
        c.drawString(250, H - 80, "Contents")
        c.setFont("Helvetica", 10)
        y = H - 120
        entries = ["Declaration", "Acknowledgments", "Summary", "Chapter 1. Introduction", "1.1. Background", "1.2. Earlier results", "Chapter 2. Methods"]
        for k, title in enumerate(entries):
            c.drawString(90 if title[0].isdigit() else 72, y, title)
            c.drawRightString(520, y, str(3 + 4 * k))
            y -= 14
        _numbered_lines(c, 72, y - 40, n=4, size=10)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    spoken = _spoken(raw)
    assert "Acknowledgments" not in spoken and "Earlier results" not in spoken, spoken
    _assert_numbered_in_order(spoken, 4)


def test_rules_of_separate_boxes_do_not_make_one_table_over_the_prose_between(tmp_path):
    """Two ruled example boxes with the same width, one above the other,
    with a full-width paragraph between them: the paragraph is wider than
    the "table", so the rules belong to two tables, and the prose is read."""

    def box(c, y):
        c.line(72, y, 300, y)
        c.setFont("Courier", 9)
        for k in range(3):
            c.drawString(78, y - 14 - 11 * k, f"\\\\item example {k}")
        c.line(72, y - 50, 300, y - 50)

    def draw(c, i):
        box(c, H - 80)
        _numbered_lines(c, 72, H - 160, n=4, size=10)
        box(c, H - 230)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    _assert_numbered_in_order(_spoken(raw), 4)


def test_ruled_box_of_cjk_prose_is_read(tmp_path):
    """The prose test behind "a ruled box of paragraphs is read, not a
    table" counted characters; a full line of Chinese is ~35 characters, so
    CJK prose never counted. Wide (CJK) characters count double."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    sentence = "表格中每行的单元格数目不能多于列格式里的总数，否则出错。格式可在单元格前后插入任意的文本。"

    def draw(c, i):
        _numbered_lines(c, 72, H - 60, n=4, size=10)
        c.line(70, H - 130, 530, H - 130)
        c.setFont("STSong-Light", 10)
        for k in range(8):
            c.drawString(74, H - 146 - 13 * k, sentence[k % 5 :] [:40])
        c.line(70, H - 260, 530, H - 260)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    spoken = _spoken(raw)
    assert "单元格" in spoken, _kinds(raw)


def test_narrow_magazine_column_inside_a_vector_cluster_is_read(tmp_path):
    """A magazine column framed by a dotted column rule (dozens of tiny
    paths) clusters into a column-sized "figure". Its lines are short
    (~35 characters), so the >= 50-character prose test never fired and
    the whole column was silenced."""
    col = [
        "So, here is what the data looks like.",
        "I will only show a couple of the user",
        "dictionary data sets instead of the",
        "thirty that we created for this month.",
        "You can find the distribution home",
        "page on the web and the very nice",
        "documentation that comes along with it.",
        "That is it for this month. I hope your",
        "December has been nice and happy and",
        "your New Year will bring happiness.",
        "Until next time, as always, stay safe,",
        "healthy, positive and creative today.",
    ]

    def draw(c, i):
        c.setFont("Helvetica", 9)
        for k, t in enumerate(col):
            c.drawString(80, H - 100 - 11 * k, t)
        for x in (72, 250):  # dotted column rules either side
            for y in range(int(H - 90), int(H - 260), -4):
                c.circle(x, y, 0.6, stroke=0, fill=1)
        c.rect(70, H - 88, 182, 3, stroke=0, fill=1)  # header bar

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    spoken = _spoken(raw)
    assert "dictionary data sets" in spoken and "stay safe" in spoken, _kinds(raw)


def test_single_column_ruled_box_of_short_lines_is_read(tmp_path):
    """A Word layout table used as a frame -- one cell per row, holding a
    course outline of short list lines -- is a box of text, not a data
    table: no row has a second cell beside the first."""
    items = [
        "UNIDAD DE COMPETENCIA 3",
        "Ciudadania digital",
        "1.- Que es la ciudadania digital?",
        "2.- Legalidad y etica en el mundo digital:",
        "a) Derechos y responsabilidades",
        "b) Etiqueta digital",
        "c) Huella digital",
        "3.- Educacion digital y conexion con otros:",
        "a) Literacidad digital",
        "b) Comunicacion digital",
    ]

    def draw(c, i):
        _numbered_lines(c, 72, H - 60, n=4, size=10)
        c.setFont("Helvetica", 10)
        y = H - 130
        c.line(70, y + 12, 530, y + 12)
        for k, t in enumerate(items):
            c.drawString(80 if t[0].isupper() or t[0].isdigit() else 95, y, t)
            y -= 13
            if k == 1:
                c.line(70, y + 9, 530, y + 9)
        c.line(70, y + 5, 530, y + 5)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    spoken = _spoken(raw)
    assert "Etiqueta digital" in spoken and "Literacidad digital" in spoken, _kinds(raw)


def test_small_caps_run_in_heading_keeps_its_paragraph_together(tmp_path):
    """A legal paragraph opening with a run-in heading in small capitals
    ("(3) TREATMENT OF COMPANION MEASURES.--If, following pas-") measures
    as small type on its first line; it must still continue into the
    next line, or the paragraph splits mid-word ("pas- sage")."""

    def draw(c, i):
        _numbered_lines(c, 72, H - 60, n=4, size=10)
        y = H - 130
        t = c.beginText(90, y)
        t.setFont("Times-Roman", 10)
        t.textOut("(3) ")
        t.setFont("Times-Roman", 7.8)
        t.textOut("TREATMENT OF COMPANION MEASURES AND RELATED MATTERS.")
        t.setFont("Times-Roman", 10)
        t.textOut("—If, following pas-")
        c.drawText(t)
        c.setFont("Times-Roman", 10)
        for k, s in enumerate(["sage of the joint resolution in the Senate, the Senate then receives", "the companion measure from the House of Representatives, the", "companion measure shall not be debatable at all."]):
            c.drawString(72, y - 10.4 * (k + 1), s)
        _numbered_lines(c, 72, y - 80, n=4, size=10)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    texts = [t for _, t in _kinds(raw)]
    assert any("following pas- sage of the joint" in t for t in texts), texts


def test_vertical_cjk_page_is_not_treated_as_a_scan(tmp_path):
    """A tategaki (vertical Japanese) page has a full native text layer,
    but every char runs sideways relative to the page. It used to count
    as "no text", so the page was OCR'd with the Latin model into noise
    that became chapters."""
    pytest.importorskip("pytesseract")
    import shutil

    if not shutil.which("tesseract"):
        pytest.skip("tesseract not installed")
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    # Word-style tategaki: a horizontal font's glyphs set rotated a
    # quarter turn ("@" fonts), short columns broken up by ruby and
    # punctuation, so no single run is long
    pdfmetrics.registerFont(UnicodeCIDFont("HeiseiMin-W3"))
    col = "一九二五年に梅鉢工場という所でこしらえられた機関車は同じ工場で同じころ製作された"

    def draw(c, i):
        c.saveState()
        c.translate(500, H - 80)
        c.rotate(-90)
        c.setFont("HeiseiMin-W3", 12)
        for k in range(15):
            c.drawString(0, -22 * k, col[k % 7 :][:18])
        c.restoreState()

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=True)
    assert not raw.pages[0].full_ocred


def test_page_frame_around_narrow_columns_is_not_a_figure(tmp_path):
    """A newsletter page framed by a border just inside the page edge,
    with three narrow columns of short lines: the frame clusters into a
    page-sized "figure" that swallowed every column."""
    words = "think she joined the military twice for similar reasons such a great asset to the corps".split()

    def draw(c, i):
        c.setLineWidth(2)
        c.rect(40, 40, W - 85, H - 90, stroke=1, fill=0)
        c.rect(44, 44, W - 93, H - 98, stroke=1, fill=0)
        for k in range(6):
            c.line(50 + k * 80, H - 70, 120 + k * 80, H - 70)
        c.setFont("Helvetica", 9)
        for col in range(3):
            for r in range(20):
                t = " ".join(words[(r + col) % 8 : (r + col) % 8 + 4])
                c.drawString(60 + col * 170, H - 100 - 11 * r, t)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    spoken = _spoken(raw)
    assert len(spoken.split()) >= 200, _kinds(raw)


def test_ocr_heading_noise(tmp_path):
    """OCR type size is a word-box estimate that swings +-20% with
    capitals and descenders, so on scans a short dialogue line, a table
    label or a place name a little bigger than the body became a heading
    (a 1967 NASA scan: 44 chapters, the old backend 2), as did OCR
    garbage. Slightly bigger OCR lines need capitals to be headings, and
    any OCR heading must be made of word-like tokens. Clear headings stay."""
    pytest.importorskip("pytesseract")
    import shutil

    if not shutil.which("tesseract"):
        pytest.skip("tesseract not installed")
    import pypdfium2 as pdfium

    def draw(c, i):
        y = H - 90

        def para(n):
            nonlocal y
            c.setFont("Times-Roman", 11)
            for _ in range(n):
                c.drawString(72, y, "The Time Traveller paused, and the fire flickered in the grate behind him.")
                y -= 14
            y -= 14

        def line(t, size, x=72):
            nonlocal y
            c.setFont("Times-Roman", size)
            c.drawString(x, y, t)
            y -= size * 1.6

        line("AUTHOR'S NOTE", 14, 230)
        para(4)
        line("“But why, Tuppence?”", 13.5)
        para(3)
        line("Group 1", 12)
        para(3)
        line("West Virginia", 12)
        para(3)
        line("2N BT N VR A", 20)
        para(3)
        line("CHAPTER II", 20, 240)
        para(3)

    text_pdf = _pdf(tmp_path, draw, name="text.pdf")
    doc = pdfium.PdfDocument(text_pdf)
    img = doc[0].render(scale=200 / 72, grayscale=True).to_pil()
    doc.close()
    scan = tmp_path / "scan.pdf"
    img.save(scan, resolution=200.0)

    raw = pdf_heuristic.extract_document(str(scan), use_ocr=True)
    heads = [t for k, t in _kinds(raw) if k == "section-header"]
    assert len(heads) == 2 and heads[0] == "AUTHOR'S NOTE" and heads[1].startswith("CHAPTER"), _kinds(raw)


def test_running_head_below_the_edge_band_is_a_page_header(tmp_path):
    """A designed running head (a big bold banner title and page number)
    sitting at 11% of the page height -- below the 9% edge band -- that
    repeats in the same place on every page is a page header, not a
    heading and a chapter on every page."""

    def draw(c, i):
        c.setFont("Helvetica-Bold", 18)
        x = (55, 120, 160)[i % 3]  # shifted from page to page
        c.drawString(x, H - 88, "How do users interact on Wikipedia?")
        c.drawRightString(W - 40, H - 88, f"{i + 1:02d}")
        _numbered_lines(c, 55, H - 130, size=10)
        if i == 2:
            c.setFont("Helvetica-Bold", 14)
            c.drawString(55, H - 260, "Sites of Interaction")
            _numbered_lines(c, 55, H - 290, size=10)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw, pages=8), use_ocr=False)
    for p in range(8):
        kinds = _kinds(raw, p)
        assert ("page-header", "How do users interact on Wikipedia?") in kinds, kinds
    assert ("section-header", "Sites of Interaction") in _kinds(raw, 2)


def test_cjk_line_just_below_a_picture_is_not_a_figure_label(tmp_path):
    """Short lines right above/below a picture are absorbed as its labels
    (<= 60 characters). A full line of Chinese is ~40 characters, so the
    first lines of a paragraph starting under a boxed header vanished.
    Wide characters count double here too."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    line = "魯鎭的酒店的格局是和別處不同的都是當街一個曲尺形的大櫃臺櫃裏面豫備着熱水可以"

    def draw(c, i):
        for k in range(8):  # a boxed header: a vector cluster
            c.rect(44 + k * 60, H - 150, 50, 60, stroke=1, fill=0)
        c.setFont("STSong-Light", 12)
        for k in range(6):
            c.drawString(44, H - 166 - 18 * k, line[k % 4 :][:38])

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    spoken = _spoken(raw)
    assert spoken.startswith("魯鎭的酒店"), _kinds(raw)


def test_caseless_script_line_at_the_page_top_is_not_an_all_caps_header(tmp_path):
    """The running-head test treats a short ALL-CAPS block in the top
    band as a header. Text in a script without case (Japanese, Chinese)
    is its own upper case, so a paragraph's first line at the top of a
    page was dropped as a page header on every page."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    pdfmetrics.registerFont(UnicodeCIDFont("HeiseiMin-W3"))
    first = ["自分は我子ながら少し怖くなった。", "こんなものを背負っていては先が案じられる。", "土塀の続いている屋敷町を西へ下った。"]

    def draw(c, i):
        c.setFont("HeiseiMin-W3", 12)
        c.drawString(58, H - 52, first[i])
        c.setFont("HeiseiMin-W3", 6)  # ruby over the next line breaks the block
        c.drawString(106, H - 64, "うっち")
        c.setFont("HeiseiMin-W3", 12)
        for k in range(10):
            c.drawString(45, H - 74 - 18 * k, "どこか打遣る所はなかろうかと向うを見ると闇の中に大きな森が見えた。")

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw, pages=3), use_ocr=False)
    for p in range(3):
        assert first[p] in _spoken(raw, p), _kinds(raw, p)


def test_japanese_ruby_is_not_read(tmp_path):
    """Furigana (ruby): small kana set just above the kanji they gloss.
    They repeat the reading of the line below; read aloud they came out as
    stray syllables between the lines ("to ta n") and split paragraphs."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    pdfmetrics.registerFont(UnicodeCIDFont("HeiseiMin-W3"))
    lines = [
        "自分は我子ながら少し怖くなった。こんなものを背負っていては、",
        "この先どうなるか分らない。と考え出す途端に、背中で声がした。",
        "子供は返事をしなかった。ただ御父さん、重いかいと聞いた。",
    ]

    def draw(c, i):
        y = H - 80
        for k, t in enumerate(lines):
            c.setFont("HeiseiMin-W3", 12)
            c.drawString(50, y, t)
            c.setFont("HeiseiMin-W3", 6)
            c.drawString(50 + 12 * (5 + k), y + 11, "こわ" if k == 0 else "とたん" if k == 1 else "おとっ")
            y -= 18

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    kinds = _kinds(raw)
    texts = [t for k, t in kinds if k == "text"]
    assert len(texts) == 1 and "とたん" not in texts[0] and "こわ" not in texts[0], kinds


def _inkless_font(chars: str, glyph: bytes = b"1000 0 0 0 0 0 d1") -> tuple[dict[bytes, bytes], dict[str, str]]:
    """A Type 3 font (resource /F1) whose glyphs, one per char of
    ``chars``, are a full em wide and draw nothing: every glyph box is
    empty, the way pdfium sees a font that isn't embedded when no
    installed font has its glyphs (reportlab's CID fonts, e.g.
    HeiseiMin-W3, on a machine without CJK fonts -- the slim api image).
    Unlike those, it behaves the same whatever fonts are installed.
    Returns the fonts for ``_raw_pdf`` and a char -> hex code map."""
    codes = {ch: "%02X" % (0x21 + i) for i, ch in enumerate(chars)}
    names = " ".join(f"/g{i}" for i in range(len(chars)))
    procs = " ".join(f"/g{i} 7 0 R" for i in range(len(chars)))
    bfchar = " ".join(f"<{codes[ch]}> <{ord(ch):04X}>" for ch in chars)
    cmap = (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /Inkless def "
        f"1 begincodespacerange <00> <FF> endcodespacerange {len(chars)} beginbfchar {bfchar} endbfchar "
        "endcmap CMapName currentdict /CMap defineresource pop end end"
    ).encode()
    fonts = {
        b"F1": (
            f"<< /Type /Font /Subtype /Type3 /FontBBox [0 0 0 0] /FontMatrix [0.001 0 0 0.001 0 0] "
            f"/CharProcs << {procs} >> /Encoding << /Type /Encoding /Differences [33 {names}] >> "
            f"/FirstChar 33 /LastChar {0x20 + len(chars)} /Widths [{' '.join(['1000'] * len(chars))}] /ToUnicode 6 0 R >>"
        ).encode(),
        b"X1": b"<< /Length %d >>\nstream\n%s\nendstream" % (len(cmap), cmap),
        b"X2": b"<< /Length %d >>\nstream\n%s\nendstream" % (len(glyph), glyph),
    }
    return fonts, codes


def _inkless_run(codes: dict[str, str], size: float, matrix: str, text: str) -> bytes:
    hexs = "".join(codes[ch] for ch in text)
    return f"BT /F1 {size} Tf {matrix} Tm <{hexs}> Tj ET".encode()


def test_ruby_in_a_font_without_glyphs_is_not_read(tmp_path):
    """test_japanese_ruby_is_not_read where no installed font has the
    glyphs: pdfium's char boxes are empty (a hair high, at the baseline),
    so lines had no height, the ruby wasn't "just above" its line, and it
    was read as stray syllables that split the paragraph."""
    lines = ["自分は我子ながら少し怖くなった。", "この先どうなるか分らない。", "子供は返事をしなかった。"]
    ruby = ["こわ", "とたん", "おとっ"]
    fonts, codes = _inkless_font("".join(sorted(set("".join(lines + ruby)))))
    ops, y = [], 760
    for k, t in enumerate(lines):
        ops.append(_inkless_run(codes, 12, f"1 0 0 1 50 {y}", t))
        ops.append(_inkless_run(codes, 6, f"1 0 0 1 {50 + 12 * (5 + k)} {y + 11}", ruby[k]))
        y -= 18
    raw = pdf_heuristic.extract_document(_raw_pdf(tmp_path, b"\n".join(ops), fonts), use_ocr=False)
    kinds = _kinds(raw)
    texts = [t for k, t in kinds if k == "text"]
    assert len(texts) == 1 and not any(r in texts[0] for r in ruby), kinds


def test_vertical_text_in_a_font_without_glyphs_is_not_treated_as_a_scan(tmp_path):
    """test_vertical_cjk_page_is_not_treated_as_a_scan where no installed
    font has the glyphs: pdfium's text page leaves out a text object with
    no width, which every sideways run in such a font is, so the page had
    no text at all and was OCR'd."""
    pytest.importorskip("pytesseract")
    import shutil

    if not shutil.which("tesseract"):
        pytest.skip("tesseract not installed")
    col = "一九二五年に梅鉢工場という所でこしらえられた機関車は同じ工場で同じころ製作された"
    fonts, codes = _inkless_font("".join(sorted(set(col))))
    ops = [_inkless_run(codes, 12, f"0 -1 1 0 {500 - 22 * k} 760", col[k % 7 :][:18]) for k in range(16)]
    raw = pdf_heuristic.extract_document(_raw_pdf(tmp_path, b"\n".join(ops), fonts), use_ocr=True)
    assert not raw.pages[0].full_ocred


def test_a_code_beyond_unicode_is_left_out(tmp_path):
    """Without a table to Unicode, pdfium hands back the code itself: here
    0xE0E0E0, of a font that is written in UTF-8. The import failed on it."""
    cmap = (
        b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /Utf8 def "
        b"2 begincodespacerange <00> <7F> <E08080> <EFBFBF> endcodespacerange "
        b"1 begincidrange <20> <7E> 1 endcidrange endcmap end end"
    )
    fonts = {
        b"F1": b"<< /Type /Font /Subtype /Type0 /BaseFont /Helvetica /Encoding 6 0 R /DescendantFonts [<< "
        b"/Type /Font /Subtype /CIDFontType2 /BaseFont /Helvetica /DW 600 "
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> >>] >>",
        b"X1": b"<< /Type /CMap /CMapName /Utf8 /Length %d >>\nstream\n%s\nendstream" % (len(cmap), cmap),
    }
    text = BODY.encode().hex()
    ops = f"BT /F1 10 Tf 50 700 Td <E0E0E0{text[:120]}E0E0E0> Tj ET".encode()
    raw = pdf_heuristic.extract_document(_raw_pdf(tmp_path, ops, fonts), use_ocr=False)
    assert _spoken(raw) == BODY[:60].strip()


def test_full_width_prose_between_full_width_tables_is_read(tmp_path):
    """Full-text-width tables and boxes above and below a paragraph that
    is exactly as wide as they are: the paragraph is not wider than the
    "table", but a full-width prose line between two rules still means
    two separate tables."""

    def draw(c, i):
        y = _booktabs_wide(c, H - 80)
        c.setFont("Helvetica", 9.5)
        for k in range(4):  # as wide as the tables
            c.drawString(60, y - 30 - 12 * k, f"Line number {k} of a paragraph that keeps going and going for a while, and then it goes on further.")
        _booktabs_wide(c, y - 100)

    def _booktabs_wide(c, y_top):
        c.line(60, y_top, 470, y_top)
        c.setFont("Helvetica", 9)
        c.drawString(64, y_top - 11, "level")
        c.drawString(300, y_top - 11, "name")
        c.line(60, y_top - 15, 470, y_top - 15)
        y = y_top - 27
        for r in range(3):
            c.drawString(64, y, str(r))
            c.drawString(300, y, f"section-{r}")
            y -= 12
        c.line(60, y + 7, 470, y + 7)
        return y

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    _assert_numbered_in_order(_spoken(raw), 4)
    assert sum(k == "table" for k, _ in _kinds(raw)) == 2, _kinds(raw)


def test_blank_page_placeholder_in_a_citation_is_not_a_leader(tmp_path):
    """US reports cite forthcoming volumes with a blank page number:
    "595 U. S. ___ (2022)". Three underscores then a figure looked like a
    leader row ("Chapter ____ 12") and the line was silenced."""

    def draw(c, i):
        c.setFont("Times-Roman", 11)
        c.drawString(72, H - 80, "We granted certiorari to review the Tenth Circuit's dispo-")
        c.drawString(72, H - 93, "sition. 595 U. S. ___ (2022).")
        c.drawString(72, H - 115, "Cite as: 600 U. S. ____ (2023)")
        _numbered_lines(c, 72, H - 140, n=4, size=11)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    spoken = _spoken(raw)
    assert "595 U. S." in spoken and "600 U. S." in spoken, _kinds(raw)


def test_word_table_ruled_per_column_stays_a_table(tmp_path):
    """Word draws cell borders per cell, so a two-column table's rules
    group into one "table" per column, each holding a single column of
    words. Those columns are a table, not boxes of text."""

    def draw(c, i):
        _numbered_lines(c, 72, H - 60, n=4, size=10)
        c.setFont("Helvetica", 10)
        names = ["Jose Armando Rosas", "Luis Alberto Gonzalez", "Julio Cesar Muniz", "Antonia Mascorro", "Juana Garcia Zavala"]
        schools = ["Preparatoria de San Jose", "Preparatoria Numero Ocho", "Escuela Preparatoria Jalisco", "Preparatoria de Zapotlanejo", "Preparatoria de Tonala"]
        y = H - 150
        for k in range(6):
            c.line(85, y + 12, 258, y + 12)
            c.line(262, y + 12, 526, y + 12)
            if k < 5:
                c.drawString(90, y, names[k])
                c.drawString(266, y, schools[k])
            y -= 20

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    spoken = _spoken(raw)
    assert "Mascorro" not in spoken and "Zapotlanejo" not in spoken, _kinds(raw)


def test_ruled_pseudo_code_box_with_inline_math_is_read(tmp_path):
    """An algorithm box (ruled like booktabs) holds one column of steps;
    inline sub/superscripts split some steps into fragments on the same
    row, which aren't table cells -- the steps are read."""

    def draw(c, i):
        _numbered_lines(c, 72, H - 60, n=4, size=10)
        y = H - 150
        c.line(100, y + 14, 490, y + 14)
        c.setFont("Helvetica", 10)
        c.drawString(104, y + 2, "Algorithm 1: Adam, our proposed algorithm for stochastic optimization.")
        c.line(100, y - 3, 490, y - 3)
        steps = ["Require: a stepsize for the update", "Require: exponential decay rates for the moment estimates", "m", "v", "while the parameters have not converged do", "update the biased first moment estimate", "end while"]
        y -= 16
        for k, t in enumerate(steps):
            c.setFont("Helvetica", 10)
            c.drawString(110, y, t)
            if t in ("m", "v"):
                c.setFont("Helvetica", 7)
                c.drawString(117, y - 3, "0")
                c.setFont("Helvetica", 10)
                c.drawString(124, y, "<- 0 (Initialize the moment vector)")
            y -= 13
        c.line(100, y + 6, 490, y + 6)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    spoken = _spoken(raw)
    assert "exponential decay rates" in spoken and "biased first moment" in spoken, _kinds(raw)


def test_single_column_table_of_prose_cells_is_read(tmp_path):
    """A Word table of one column whose cells are short paragraphs
    (NIST's "Federation Assurance Level" table), each cell ruled off: the
    paragraphs are read."""

    def draw(c, i):
        _numbered_lines(c, 72, H - 60, n=4, size=10)
        y = H - 150
        c.setFont("Times-Roman", 11)
        cells = [
            ["FAL1: FAL1 permits the relying party to receive a bearer assertion from an identity provider.", "The provider must sign the assertion."],
            ["FAL2: FAL2 adds the requirement that the assertion be encrypted", "so that the relying party is the only party that can decrypt it."],
            ["FAL3: FAL3 requires the subscriber to present proof of possession of a cryptographic key", "referenced in the assertion."],
        ]
        c.line(72, y + 14, 500, y + 14)
        for cell in cells:
            for t in cell:
                c.drawString(76, y, t)
                y -= 13
            c.line(72, y + 8, 500, y + 8)
            y -= 8

        # a one-line cell under a header cell (IAL1 row)
        c.setFont("Helvetica", 9)
        c.drawString(230, y - 6, "Identity Assurance Level")
        c.line(72, y - 10, 500, y - 10)
        c.setFont("Times-Roman", 11)
        c.drawString(76, y - 24, "IAL1: At IAL1, attributes, if any, are self-asserted or treated as self-asserted.")
        c.line(72, y - 30, 500, y - 30)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    spoken = _spoken(raw)
    assert all(f"FAL{k}:" in spoken for k in (1, 2, 3)), _kinds(raw)
    assert "IAL1: At IAL1" in spoken, _kinds(raw)


# --- vertical Japanese (tategaki) -------------------------------------------

_TATE = (
    "一九二五年に梅鉢工場という所でこしらえられたその機関車は、同じ工場で同じころ製作された三等客車三輛と、"
    "食堂車、二等客車、二等寝台車、各々一輛ずつと、ほかに郵便やら荷物やらの貨車三輛と、都合九つの箱に、"
    "ざっと二百名からの旅客と十万を越える通信とを載せ、午後の二時半になれば、上野から青森へ向けて走った。"
)


def _tate_text(raw) -> str:
    return _spoken(raw).replace(" ", "")


def _block_font(chars: str):
    """``_inkless_font`` with a solid block for every glyph: an embedded
    Japanese font as far as the geometry goes, on any machine."""
    return _inkless_font(chars, b"1000 0 0 0 900 900 d1 0 0 900 900 re f")


_RUBY = "うめばち"


@pytest.mark.parametrize("per_column", [18, 34])
def test_vertical_text_drawn_as_turned_runs_is_read(tmp_path, per_column):
    """Word-style tategaki: runs of a horizontal font turned a quarter. With
    short columns every char was dropped as a margin stamp (#59). Broken up
    at punctuation, with ruby, as real ones are; the ruby is not read."""
    import re

    fonts, codes = _block_font("".join(sorted(set(_TATE + _RUBY))))
    ops = []
    for k in range(0, len(_TATE), per_column):
        x = 500 - 22 * (k // per_column)
        for m in re.finditer("[、。]|[^、。]+", _TATE[k : k + per_column]):
            ops.append(_inkless_run(codes, 12, f"0 -1 1 0 {x} {760 - 12 * m.start()}", m.group()))
        ops.append(_inkless_run(codes, 6, f"0 -1 1 0 {x + 12} {760 - 24}", _RUBY))
    raw = pdf_heuristic.extract_document(_raw_pdf(tmp_path, b"\n".join(ops), fonts), use_ocr=False)
    assert _tate_text(raw) == _TATE


@pytest.mark.parametrize("tiers", [1, 2])
@pytest.mark.parametrize("left_first", [False, True])
def test_vertical_text_drawn_upright_is_read_right_to_left(tmp_path, tiers, left_first):
    """Upright glyphs below each other (as Chromium prints it): every column
    was a paragraph of its own, whatever order they came in."""
    fonts, codes = _block_font("".join(sorted(set(_TATE + _RUBY))))
    n, cols = 16, -(-len(_TATE) // 16)
    per_tier = -(-cols // tiers)
    columns = []
    for k in range(cols):
        tier, col = divmod(k, per_tier)
        x, y = 500 - 22 * col, 760 - 260 * tier
        columns.append([_inkless_run(codes, 12, f"1 0 0 1 {x} {y - 12 * i}", ch) for i, ch in enumerate(_TATE[k * n : (k + 1) * n])])
        if k == 0:
            columns[0] += [_inkless_run(codes, 6, f"1 0 0 1 {x + 12} {y - 18 - 6 * i}", ch) for i, ch in enumerate(_RUBY)]
    if left_first:
        columns.reverse()
    ops = [op for c in columns for op in c]
    raw = pdf_heuristic.extract_document(_raw_pdf(tmp_path, b"\n".join(ops), fonts), use_ocr=False)
    assert _tate_text(raw) == _TATE


def test_vertical_text_in_a_vertical_font_is_read_right_to_left(tmp_path):
    """A font with vertical metrics, as in most printed books. pdfium lists
    such columns left to right. reportlab can't embed one, so this needs an
    installed Japanese font."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    font = UnicodeCIDFont("HeiseiMin-W3", isVertical=True)
    pdfmetrics.registerFont(font)

    def draw(c, i):
        c.setFont(font.fontName, 12)
        for k in range(0, len(_TATE), 16):
            c.drawString(500 - 22 * (k // 16), H - 80, _TATE[k : k + 16])

    path = _pdf(tmp_path, draw)
    tp = pdf_heuristic.pdfium.PdfDocument(path)[0].get_textpage()
    box = tp.get_charbox(0)
    if box[2] - box[0] < 1 or box[3] - box[1] < 1:
        pytest.skip("no Japanese font installed")
    assert _tate_text(pdf_heuristic.extract_document(path, use_ocr=False)) == _TATE


def test_horizontal_japanese_is_not_taken_for_vertical(tmp_path):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    pdfmetrics.registerFont(UnicodeCIDFont("HeiseiMin-W3"))

    def draw(c, i):
        c.setFont("HeiseiMin-W3", 12)
        for k in range(0, len(_TATE), 30):
            c.drawString(60, H - 80 - 20 * (k // 30), _TATE[k : k + 30])

    assert _tate_text(pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)) == _TATE


@pytest.mark.parametrize("top", [H - 50, H - 100])  # at the page's edge, and a little below it
@pytest.mark.parametrize("names", [["Chapter 1", "Chapter 2", "Chapter 3", "Chapter 4"], ["I", "II", "III", "IV"]])
def test_short_chapters_keep_their_numbered_headings(tmp_path, names, top):
    """A heading on top of (nearly) every page that differs only in its
    number was taken for a running head."""

    def draw(c, i):
        c.setFont("Helvetica", 9)
        c.drawString(300, 20, str(i + 1))
        c.setFont("Helvetica-Bold", 20)
        c.drawString(72, top, names[i])
        _paragraph(c, 72, top - 40, n=8)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw, pages=4), use_ocr=False)
    classify(raw)
    assert [s.title for s in detect_chapters(raw)] == names


@pytest.mark.parametrize("heads", [["Chapter 1", "Chapter 2", "Chapter 3", "Chapter 4"], ["I", "II", "III", "IV"]])
def test_a_small_running_head_with_the_chapters_name_leaves_its_heading(tmp_path, heads):
    """Many books print "Chapter 1" small over the chapter's other pages."""

    def draw(c, i):
        opens = i % 3 == 0
        c.setFont("Helvetica-Bold" if opens else "Helvetica-Oblique", 20 if opens else 9)
        c.drawString(72, H - 50, heads[i // 3])
        _paragraph(c, 72, H - 100, n=8)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw, pages=12), use_ocr=False)
    classify(raw)
    assert [s.title for s in detect_chapters(raw)] == heads
    assert sum(b.role == "speak" for page in raw.pages for b in page.boxes) == 4 + 12


@pytest.mark.parametrize("top", [H - 50, H - 250])
def test_chapters_that_are_only_a_number_are_kept(tmp_path, top):
    """A big "1" was taken for the page's number, also halfway down."""

    def draw(c, i):
        c.setFont("Helvetica", 9)
        c.drawString(300, 20, str(i + 1))
        if i % 2 == 0:
            c.setFont("Helvetica-Bold", 24)
            c.drawString(72, top, str(i // 2 + 1))
        _paragraph(c, 72, top - 50, n=8)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw, pages=8), use_ocr=False)
    classify(raw)
    assert [s.title for s in detect_chapters(raw)] == ["1", "2", "3", "4"]


def test_a_chapters_number_below_the_word_is_kept(tmp_path):
    def draw(c, i):
        c.setFont("Helvetica-Bold", 24)
        c.drawString(72, H - 200, "Chapter")
        c.drawString(100, H - 228, str(i + 1))
        _paragraph(c, 72, H - 300, n=8)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw, pages=3), use_ocr=False)
    classify(raw)
    assert [s.title for s in detect_chapters(raw)] == ["Chapter 1", "Chapter 2", "Chapter 3"]


def test_a_big_number_within_the_text_is_not_a_chapter(tmp_path):
    def draw(c, i):
        _paragraph(c, 72, H - 72, n=14)
        if i == 1:
            c.setFont("Helvetica-Bold", 28)
            c.drawCentredString(300, H - 400, "42")
            c.setFont("Helvetica", 11)
            c.drawCentredString(300, H - 440, "countries took part.")
        _paragraph(c, 72, H - 480, n=14)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw, pages=3), use_ocr=False)
    classify(raw)
    assert detect_chapters(raw) == []
    assert "42 countries took part." in _spoken(raw, page=1)


def test_a_big_number_beside_something_is_not_a_chapter(tmp_path):
    def draw(c, i):
        for n in range(3):
            c.setFont("Helvetica-Bold", 24)
            c.drawString(72, H - 200 - 90 * n, str(n + 1))
            _paragraph(c, 200, H - 190 - 90 * n, n=3)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw, pages=3), use_ocr=False)
    classify(raw)
    assert detect_chapters(raw) == []


@pytest.mark.parametrize("head", ["Section {n}", "Day {n}", "Monday {d} March 1915"])
def test_other_numbered_headings_at_the_top_are_kept(tmp_path, head):
    def draw(c, i):
        c.setFont("Helvetica-Bold", 15)
        c.drawString(72, H - 50, head.format(n=i + 1, d=7 * i + 7))
        _paragraph(c, 72, H - 100, n=8, size=11)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw, pages=4), use_ocr=False)
    classify(raw)
    assert [s.title for s in detect_chapters(raw)] == [head.format(n=i + 1, d=7 * i + 7) for i in range(4)]


@pytest.mark.parametrize(("head", "size"), [("The Long Road {n}", 12), ("The Long Road {n}", 14), ("Chapter {c}    {n}", 14), ("Chapter {c}", 12), ("{n}", 20), ("Page {n}", 20)])
def test_running_heads_with_a_number_are_still_left_out(tmp_path, head, size):
    def draw(c, i):
        c.setFont("Helvetica", size)
        c.drawString(72, H - 50, head.format(n=i + 1, c=i // 3 + 1))
        _paragraph(c, 72, H - 100, n=8)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw, pages=6), use_ocr=False)
    classify(raw)
    assert {b.role for page in raw.pages for b in page.boxes[:1]} == {"drop"}


def test_letters_set_apart_are_words_all_the_same(tmp_path):
    """Letter-spaced text (CSS "letter-spacing"): pdfium put a space in some of
    the gaps within a word too ("The qui c k br own")."""
    line = "The quick brown fox jumps over the lazy dog while it sleeps"

    def draw(c, i):
        for n in range(4):
            t = c.beginText()
            t.setFont("Helvetica", 12)
            x = 60.0
            for letter in line:  # as Chrome draws it
                t.setTextOrigin(x, 700 - 16 * n)
                t.textOut(letter)
                x += c.stringWidth(letter, "Helvetica", 12) + 1.5
            c.drawText(t)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    assert _spoken(raw) == " ".join([line] * 4)


def test_an_ordinary_line_of_wide_letters_keeps_its_spaces(tmp_path):
    """In some sans-serif type most letters are as far apart as letters that
    are set apart, and a slanted or round one comes close to the next word."""
    line = "a list of what he wanted if we ask"

    def draw(c, i):
        for n in range(4):
            t = c.beginText()
            t.setFont("Helvetica", 12)
            x = 60.0
            for letter in line:
                t.setTextOrigin(x, 700 - 16 * n)
                t.textOut(letter)
                x += 1.5 if letter == " " else c.stringWidth(letter, "Helvetica", 12) + 0.8
            c.drawText(t)

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    assert _spoken(raw) == " ".join([line] * 4)


def test_a_row_of_single_letters_stays_one(tmp_path):
    def draw(c, i):
        _paragraph(c, 60, 700)
        c.setFont("Helvetica", 12)
        c.drawString(60, 500, "The letters are a b c d e f g h i k l m n o p and q.")

    raw = pdf_heuristic.extract_document(_pdf(tmp_path, draw), use_ocr=False)
    assert "are a b c d e f g h i k l m n o p and q." in _spoken(raw)
