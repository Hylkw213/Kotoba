"""OCR language detection (ocr_language.py, #58) and OCR failures that must
not stay silent (#60). Tesseract itself is faked, except in the last test."""

from __future__ import annotations

import io
import logging
import shutil

import pytest

pdfium = pytest.importorskip("pypdfium2")
pytest.importorskip("reportlab")

from PIL import Image  # noqa: E402
from reportlab.lib.utils import ImageReader  # noqa: E402
from reportlab.pdfgen import canvas  # noqa: E402

from textpipe import extract, ocr, ocr_language, pipeline, tesseract  # noqa: E402
from textpipe.types import PipelineOptions  # noqa: E402

GERMAN = (
    "Die Straße führte über die Brücke, und die Mädchen grüßten höflich. Später fuhr der König mit großen "
    "Füßen müde durch das schöne Tal, und für die Bücher zahlte er fünf Münzen."
)
# What the English model makes of it
GERMAN_AS_ENGLISH = GERMAN.translate(str.maketrans({"ß": "fs", "ü": "ii", "ä": "a", "ö": "o"}))
SPANISH = (
    "El señor también tenía un corazón de niño, pero cuando la mañana está fría no hay quien lo saque de "
    "la casa, porque dice que el año ha sido muy largo y que más vale dormir hasta la primavera."
)
RUSSIAN = "Всё смешалось в доме, и жена узнала, что муж был в связи с бывшею гувернанткой, и не хотела его видеть, потому что он был не прав, как и все."
ENGLISH = "It was the best of times, it was the worst of times, and the people of the town had nothing before them but the winter that was coming."


def _scan(tmp_path, pages: int = 1, stamp: str = "", text: str = "scan"):
    """A PDF whose pages are one full-page picture each."""
    src = io.BytesIO()
    c = canvas.Canvas(src, pagesize=(420, 595))
    c.setFont("Times-Roman", 12)
    words, y = text.split(), 540
    while words:
        c.drawString(40, y, " ".join(words[:9]))
        words, y = words[9:], y - 18
    c.save()
    img = pdfium.PdfDocument(src.getvalue())[0].render(scale=300 / 72).to_pil()
    path = tmp_path / "scan.pdf"
    c = canvas.Canvas(str(path), pagesize=(420, 595))
    for _ in range(pages):
        c.drawImage(ImageReader(img), 0, 0, 420, 595)
        if stamp:
            c.setFont("Times-Roman", 8)
            c.drawString(20, 20, stamp)
        c.showPage()
    c.save()
    return path


def _fake(monkeypatch, installed, read, script=None):
    """`read`: {model: text}; a combined model reads as its first known one."""
    monkeypatch.setattr(tesseract, "languages", lambda: set(installed))
    monkeypatch.setattr(tesseract, "script", lambda img: script)
    monkeypatch.setattr(
        tesseract, "image_to_string", lambda img, lang: next((read[m] for m in lang.split("+") if m in read), "~ ~")
    )


def _detect(path) -> str:
    pdf = pdfium.PdfDocument(str(path))
    try:
        return ocr_language.detect(pdf)
    finally:
        pdf.close()


def test_german_scan_gets_the_german_model(tmp_path, monkeypatch):
    _fake(monkeypatch, {"eng", "deu", "osd"}, {"eng": GERMAN_AS_ENGLISH})
    assert _detect(_scan(tmp_path, pages=3)) == "deu"


def test_english_scan_keeps_english(tmp_path, monkeypatch):
    _fake(monkeypatch, {"eng", "deu", "rus", "osd"}, {"eng": ENGLISH})
    assert _detect(_scan(tmp_path)) == "eng"


def test_missing_language_data_falls_back_to_english_and_says_so(tmp_path, monkeypatch, caplog):
    _fake(monkeypatch, {"eng", "fra"}, {"eng": GERMAN_AS_ENGLISH})
    with caplog.at_level(logging.WARNING):
        assert _detect(_scan(tmp_path)) == "eng"
    assert "'deu'" in caplog.text


def test_close_relatives_are_read_again_with_their_own_models(tmp_path, monkeypatch):
    """Without its accents Spanish looks like Catalan to the detector."""
    monkeypatch.setattr(ocr_language, "detect_language", lambda t: "es" if "ñ" in t else "ca")
    _fake(monkeypatch, {"eng", "spa", "por"}, {"eng": "sin acentos", "spa": SPANISH})
    assert _detect(_scan(tmp_path)) == "spa"


def test_other_scripts_go_by_tesseracts_script_detection(tmp_path, monkeypatch):
    # English noise that happens to look like English must not win.
    _fake(monkeypatch, {"eng", "rus", "osd"}, {"eng": ENGLISH, "rus": RUSSIAN}, script="Cyrillic")
    assert _detect(_scan(tmp_path)) == "rus"


def test_a_wrong_script_guess_does_not_switch_an_english_book(tmp_path, monkeypatch):
    _fake(monkeypatch, {"eng", "jpn", "osd"}, {"eng": ENGLISH, "jpn": ENGLISH}, script="Japanese")
    assert _detect(_scan(tmp_path)) == "eng"


def test_detection_never_raises(tmp_path, monkeypatch):
    def broken():
        raise RuntimeError("tesseract is not installed")

    monkeypatch.setattr(tesseract, "languages", broken)
    assert _detect(_scan(tmp_path)) == "eng"


STAMP = "Digitised by the Example Library for personal and research use only, 2014."


def _break_ocr(monkeypatch):
    def fail(*args, **kw):
        raise RuntimeError("tesseract exited 1: Failed loading language 'eng'")

    monkeypatch.setattr(tesseract, "image_to_data", fail)
    monkeypatch.setattr(ocr_language, "detect", lambda pdf: "eng")
    # The real one OCRs in other processes, which don't see the fake.
    monkeypatch.setattr(ocr, "ocr_pages", lambda *a, **kw: fail())


def test_failed_ocr_of_a_scan_with_a_stamp_is_an_error(tmp_path, monkeypatch):
    """The stamp made the page look as if it had its text, so the import
    "succeeded" with nothing but the stamp."""
    _break_ocr(monkeypatch)
    path = _scan(tmp_path, stamp=STAMP)
    with pytest.raises(RuntimeError, match="Failed loading language"):
        pipeline.run(path, PipelineOptions())


def test_failed_ocr_keeps_a_real_text_layer_and_is_logged(tmp_path, monkeypatch):
    _break_ocr(monkeypatch)
    path = _scan(tmp_path, stamp=STAMP)
    raw = extract.extract_document(path)
    raw.pages[0].boxes[0].lines[0].text = "A page with its own text layer. " * 20
    assert ocr.run_ocr_if_needed(path, raw, PipelineOptions()) == [0]  # no error

    log = tmp_path / "extract.log"
    pipeline._write_extract_log(raw, log, [0])
    assert "OCR failed: tesseract exited 1" in log.read_text()


def test_real_german_scan(tmp_path):
    if not shutil.which("tesseract") or "deu" not in tesseract.languages():
        pytest.skip("tesseract or its German data is not installed")
    doc, _ = pipeline.run(_scan(tmp_path, text=GERMAN), PipelineOptions())
    assert " ".join(b.text for b in doc.blocks) == GERMAN
    assert doc.language == "de"


def test_ocr_puts_no_spaces_inside_japanese(tmp_path, monkeypatch):
    """Tesseract returns Japanese as "words"; Latin ones keep their spaces."""
    words = ["一九", "二五", "年に", "Tokyo", "Station", "で"]
    n = len(words)
    data = {
        "text": words, "conf": ["90"] * n, "block_num": [1] * n, "par_num": [1] * n, "line_num": [1] * n,
        "left": [100 * i for i in range(n)], "top": [100] * n, "width": [90] * n, "height": [40] * n,
    }
    monkeypatch.setattr(tesseract, "image_to_data", lambda img, lang: data)
    raw = extract.extract_document(_scan(tmp_path), ocr_language="jpn")
    assert raw.pages[0].boxes[0].raw_text == "一九二五年に Tokyo Station で"


def test_a_language_the_user_set_picks_its_model_when_installed(monkeypatch):
    monkeypatch.setattr(ocr_language.tesseract, "languages", lambda: {"eng", "nld"})
    assert ocr_language.installed_model("nl-BE") == "nld"
    assert ocr_language.installed_model("fr") is None  # no data: detect instead
    assert ocr_language.installed_model(None) is None


def test_slides_are_read_from_their_own_text(tmp_path, monkeypatch):
    """A page with little text isn't a scan when that text is all there is:
    OCR made "e Hire Zoé" of a bullet and "Hire Zoë"."""
    _break_ocr(monkeypatch)
    path = tmp_path / "slides.pdf"
    c = canvas.Canvas(str(path), pagesize=(420, 595))
    for title, *points in (("Our plan", "Grow 5%", "Hire Zoë"), ("Risks", "€ 3m loss", "Slow sales")):
        c.rect(0, 0, 420, 595, fill=0)  # a frame, a rule and a logo
        c.line(40, 490, 380, 490)
        c.drawImage(ImageReader(Image.new("RGB", (30, 30), "red")), 380, 560, 30, 30)
        c.setFont("Helvetica-Bold", 24)
        c.drawString(40, 500, title)
        c.setFont("Helvetica", 12)
        for i, point in enumerate(points):
            c.circle(44, 464 - 40 * i, 2, fill=1)
            c.drawString(52, 460 - 40 * i, point)
        c.showPage()
    c.save()
    doc, _ = pipeline.run(path, PipelineOptions())
    assert [b.text for b in doc.blocks if b.kind != "image"] == [
        "Our plan", "Grow 5%", "Hire Zoë", "Risks", "€ 3m loss", "Slow sales"
    ]
    assert [ch.title for ch in doc.chapters] == ["Our plan", "Risks"]


@pytest.mark.parametrize("what", ["picture", "outlines", "nothing"])
def test_a_page_that_has_more_than_its_few_characters_is_still_ocred(tmp_path, what):
    path = tmp_path / "page.pdf"
    c = canvas.Canvas(str(path), pagesize=(420, 595))
    if what == "picture":
        c.drawImage(ImageReader(Image.new("RGB", (30, 30), "red")), 60, 200, 300, 200)
    elif what == "outlines":
        for n in range(40):  # the letters of a line, each a path of its own
            p = c.beginPath()
            p.moveTo(40 + 8 * n, 300)
            for k in range(10):
                p.lineTo(40 + 8 * n + k % 2 * 5, 300 + k)
            c.drawPath(p, fill=1)
    if what != "nothing":
        c.drawString(200, 20, "page 12")
    c.showPage()
    c.save()
    assert ocr.detect_scanned_pages_pdf(path) == [0]
