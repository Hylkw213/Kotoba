# Known gaps: PDF extraction (pypdfium2 backend)

Follow-ups from replacing PyMuPDF/pymupdf4llm with `pdf_heuristic.py`
(ADR 0026, `docs/architecture/decisions/0026-polyform-noncommercial-drop-pymupdf.md`; the license half was later superseded by ADR 34).
Evidence and examples for each: the "Open issues" sections of the
"Corpus regression run" and "Second corpus run" in
`packages/textpipe/SPIKE-pdfium-heuristic.md`.

Before the first public release:

- [x] Run a second, larger regression corpus (~50 PDFs, producers not in
      the first run) against the backend and fix what it finds. (51 PDFs,
      ~30 producers; 27 fixes. See "Second corpus run".)

Fixed by the second corpus run:

- [x] Pseudo-code / algorithm boxes ruled like booktabs tables were
      silenced as tables. They are read again (Adam, GAN, LIME).
- [x] Unruled tables: statistical tables (leader rows and grids of
      figures) are silent, like the old backend's table boxes. Tables of
      words are read; see below.
- [x] CJK: tested (Chinese, Japanese; XeLaTeX, LuaLaTeX, Word, Chromium).
      Prose in boxes, under pictures and at page tops is read; ruby is
      dropped. Vertical writing: see below.
- [x] OCR-heading noise on scans without an outline is much reduced
      (a 1967 NASA scan: 44 junk chapters, now 9; *Everybody's*: 37 → 24).
- [x] Running heads below the 9% edge band, or mirrored on facing pages,
      are page headers.

Follow-ups:

- [x] Vertical (tategaki) Japanese with a text layer is read, column by
      column from the right, without its ruby (#59). Tested on synthetic PDFs
      (turned runs, vertical fonts, two tiers) and Chromium's, not yet on the
      Aozora one from the corpus run.
- [ ] *Scanned* vertical Japanese is not handled: it would need Tesseract's
      `jpn_vert` data.
- [ ] Scanned books without an outline: some OCR-heading noise remains
      (contents-page column labels such as "Page" / "Figure", ad
      headlines), and running heads are still often read on OCR'd pages.
      OCR'd contents pages are read as junk leader dots (both backends).
- [ ] Existing OCR text layers (IA / Google / HathiTrust / Paper Capture
      scans) are thrown away and the page is re-OCR'd (~1 s/page). Decide
      whether and when to trust the publisher's layer.
- [ ] Tables with rules, and rows of nothing but figures, are silent even with
      "Skip tables" off; only tables without borders can be read (#69).
- [ ] Tables made of words (IF/THEN tables, photo lists, Unicode block
      tables, list-of-illustrations pages) are read row by row; the old
      layout model silenced them. Arguably fine for TTS, but noisy.
- [ ] Code listings in framed boxes (LaTeX manuals) are silent as tables;
      the old backend read them. Arguably correct for TTS.
- [ ] Inline math is poor TTS input (stacked fractions flattened, `√1dk`),
      as it was with the old backend.
- [ ] Title-page stacks, contents-page labels ("Figures", "Appendixes"),
      bold stanza numbers (verse) and pull quotes become chapters.
- [ ] Scribus magazines: a few pages where pdfium emits a line break after
      every glyph read as one-letter lines/chapters; two-line headings whose
      lines report different font sizes split into two chapters.
- [ ] RTL: mirrored bracket glyphs (`]6[`) and Hebrew niqqud in the wrong
      order.
- [ ] Untested: a native PDF with a genuinely scrambled content stream
      (none among ~45 producers so far); a geometric XY-cut reading-order
      fallback would also be needed for vertical CJK.
- [ ] Page-at-a-time OCR is slower than the old 4-process pool on long
      scans (49 s vs 31 s on a 60-page scan).
- [ ] Embedded images are always re-rendered at 110 dpi; extracting an
      unambiguous single image's original bytes (`PdfImage.extract()`) is
      not ported yet.
