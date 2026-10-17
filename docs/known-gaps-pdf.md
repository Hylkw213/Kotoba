# Known gaps: PDF extraction (pypdfium2 backend)

Follow-ups from replacing PyMuPDF/pymupdf4llm with `pdf_heuristic.py`
(ADR 0026, `docs/architecture/decisions/0026-polyform-noncommercial-drop-pymupdf.md`).
Evidence and examples for each: the "Open issues" and "Corpus regression
run" sections of `packages/textpipe/SPIKE-pdfium-heuristic.md`.

Before the first public release:

- [ ] Run a second, larger regression corpus (~50 PDFs, producers not in
      the first run) against the backend and fix what it finds.

Follow-ups:

- [ ] Scanned books without an outline: OCR-heading noise (junk chapters
      from ads, drop caps, OCR-measured type size) and running heads still
      read aloud on OCR'd pages.
- [ ] Existing OCR text layers (IA / Google / HathiTrust scans) are thrown
      away and the page is re-OCR'd (~1 s/page). Decide whether and when to
      trust the publisher's layer.
- [ ] Pseudo-code / algorithm boxes ruled like booktabs tables are silenced
      as tables (the old backend read them; regression).
- [ ] Inline math is poor TTS input (stacked fractions flattened, `√1dk`),
      as it was with the old backend.
- [ ] Title-page stacks and contents-page labels ("Figures", "Appendixes")
      become chapters.
- [ ] RTL: mirrored bracket glyphs (`]6[`) and Hebrew niqqud in the wrong
      order.
- [ ] Untested: CJK and vertical writing; a native PDF with a scrambled
      content stream (needs a geometric XY-cut reading-order fallback);
      unruled tables.
- [ ] Page-at-a-time OCR is slower than the old 4-process pool on long
      scans (49 s vs 31 s on a 60-page scan).
- [ ] Embedded images are always re-rendered at 110 dpi; extracting an
      unambiguous single image's original bytes (`PdfImage.extract()`) is
      not ported yet.
