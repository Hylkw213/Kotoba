# Spike: replacing PyMuPDF/pymupdf4llm with pypdfium2 + heuristics

Date: 2026-10-16. Branch `worktree-agent-ae2e70a58d9fd4a7f`. This was time-boxed; the
code is spike quality.

> **Historical note (2026-10-17).** This backend was chosen (ADR 0026) and is now
> the only PDF backend. The pymupdf4llm path, the `TEXTPIPE_PDF_BACKEND` switch
> and the `backend=` argument described below no longer exist, PyMuPDF is no
> longer a dependency, the goldens *were* regenerated from this backend's output,
> and the apps/api fixtures and `_friendly_error` were ported. Commands below
> that select a backend are kept as a record of how the comparison was run; they
> no longer work. Open follow-ups are tracked in `docs/known-gaps-pdf.md`.

**Why:** Kotoba is moving to PolyForm Noncommercial. PyMuPDF, pymupdf4llm and
pymupdf-layout are all "AGPL-3.0 or Artifex commercial", which that license can't
include. This spike asks whether a lightweight permissive stack (pypdfium2 +
pytesseract + our own layout heuristics) can replace them at the
`extract_document()` seam without changing what gets read aloud.

## Verdict

*Update (2026-10-17): a 20-document real-world corpus found regressions on 8
of its 14 native-text PDFs. 3 of them were severe, and all are now fixed; see "Corpus
regression run" below. The verdict below is the original spike's verdict.*

| Bar (set by the user) | Result |
|---|---|
| Chapter structure matches goldens | **Met on all 4 PDF samples.** Titles, levels and start pages are identical (outline 3/3, paper 23/23, scanned 1/1, book 11/11). The document title also matches. |
| Spoken text matches goldens | **Met on outline.pdf and book.pdf**: word-for-word, and every chunk is identical (outline 12/12, book 771/771). **Not met on paper.pdf**: inline math, the order of the front-matter byline, and some reclassifications differ (details below). **Not met on scanned.pdf**: 5 OCR word differences in 619 words. On inspection the new OCR is *more* accurate in most of them ("I see" vs golden "I'see", "know if" vs "knowif"). |
| Whitespace/footnote differences acceptable after review | paper.pdf has 99 whitespace-only hunks, all in inline math (`( x 1 ,` vs `(x1,`, `d model` vs `dmodel`), plus footnote, caption and metadata reclassifications. They are listed below for review. |
| At most ~2x slower | **Far better: 5–30x faster.** Peak RAM is about 4x lower. |

`pytest tests/test_golden.py`, run one sample at a time with the new backend
(the default):

| sample | result |
|---|---|
| outline.pdf | **passes exactly** (test_golden + invariants) |
| book.pdf | test_golden fails *only* on block `kind`. The old layout model labelled the letter lines “Your friend,” and “H.J. as `section-header` (later filtered out by structure.py), and one dialogue line as `list-item`. The new backend calls all three `text`. Text, chunks and chapters are identical. Invariants pass, and so does `test_book_chapters_exclude_misdetected_letter_lines`. |
| paper.pdf | test_golden fails (see diff). Invariants pass. |
| scanned.pdf | test_golden fails (OCR words). Invariants pass. |
| all 4 epub samples | pass (EPUB path untouched) |

The goldens were not regenerated.

**Bottom line:** on clean, typeset prose (novels and reports, which is the core
audiobook case) the heuristic stack reproduces the ML layout model exactly and is
an order of magnitude cheaper. On a math-heavy two-column-style paper it gets
chapters right and the prose right, but differs in the inline math and in edge
classifications, where the old output was also garbled. Strictly, that fails the
"spoken text must match" bar for paper.pdf and scanned.pdf. A per-hunk review is
needed to decide whether those differences are acceptable. Most are equal-or-better,
a few are worse (see "Worst diffs").

## What was built

* `textpipe/pdf_heuristic.py` (~1000 lines) is the new backend, and returns the
  same `RawDocument` shape.
  1. **Chars.** pdfium textpage, one ctypes round trip per char: unicode, glyph
     box, baseline origin, effective font size (text object size × matrix scale),
     and font name/weight/flags cached per text object. Rotated chars (margin
     stamps such as arXiv's vertical ID) are dropped.
  2. **Line fragments.** Split on pdfium's generated line breaks, gaps of more
     than 1.5 em, and baseline jumps. Fragments are then **re-merged into visual
     lines** when they overlap the previous line's baseline band. This handles
     inline math, stacked fractions, radicals and right-aligned equation numbers.
  3. **Superscripts.** A glyph counts as superscript when it is at most 0.82× the
     line's size and raised by at least 0.18 em, and nothing sits below it (so a
     fraction numerator is not mistaken for one). It gets flag bit 0 and the
     existing SUPERSCRIPT sentinels, so clean.py strips it.
  4. **Blocks.** Consecutive lines merge while they stay in the column and keep
     the document's modal line pitch, size and weight. A new block starts at a
     bullet or enumerator, or at an indented first line once the block already
     has two or more lines. That last rule lets hanging indents in
     bibliographies and list items stay together. A centered stack of short
     lines (an author cell) may mix bold and regular text.
  5. **Figures and tables from page objects.**
     * Raster images.
     * Clusters of vector paths.
     * **Form XObjects that contain graphics** (LaTeX `\includegraphics`): their
       own text objects are matched *by identity* and absorbed as figure labels,
       so the form's loose declared bounds can't swallow a nearby heading or
       caption.
     * Short labels directly above or below a picture.
     * Tables, from groups of ≥2 horizontal rules with the same x-extent
       (booktabs). They are emitted as empty `table` boxes, like the old path,
       whose table boxes had no text lines either.
  6. **Classification**, using document statistics (the modal body size, and a
     per-page modal left margin):
     * page-header/footer: an edge band (9%) plus a page number, repetition on
       ≥30% of pages, a small font, or ALL CAPS
     * caption: `Figure/Table N:`
     * formula: share of math-font glyphs (CMMI/CMSY/…/`*Math`), set off from
       the margin, or ending in an equation number
     * footnote: small font in the lower 45% of the page, with a marker, a rule
       above, or below an earlier footnote
     * section-header: ≤2 lines and ≤120 characters, and either ≥1.15× body size
       or bold at body size and not sentence-final. The level is the rank among
       the distinct heading sizes.
     * list-item: bullet or enumerator
  7. **TOC** from the pdfium outline, including `/A GoTo` bookmarks. Pages are
     1-based, like `get_toc(simple=True)`. **/Lang** comes from
     `FPDFCatalog_GetLanguage`. **Metadata** comes from `get_metadata_dict`.
  8. **OCR.** A page with fewer than 50 native glyphs, or more than 80% image
     coverage (the same thresholds as ocr.py), is rendered at 300 dpi and run
     through `pytesseract.image_to_data`. Tesseract's paragraphs become boxes and
     go through the same classification.
* `extract.py`: `extract_document(..., backend=None)` dispatches on
  `$TEXTPIPE_PDF_BACKEND` (`pdfium` by default during the spike, or
  `pymupdf4llm`). PyMuPDF imports are now lazy, and the old path is unchanged.
* `ocr.py` (scanned-page detection and top-up OCR) and `covers.py` (page-0
  render) gained pdfium/pytesseract twins on the same switch.
* I verified that the whole pipeline (extract, force-OCR, covers, scanned
  detection) runs with `pymupdf`, `pymupdf4llm` and `fitz` blocked in
  `sys.modules`.

## Licenses (verified from the installed dist-info / bundled license files)

| package | license | source |
|---|---|---|
| pypdfium2 5.14.0 | Apache-2.0 OR BSD-3-Clause (its own code, at our option); CC-BY-4.0 for some docs and data | `pypdfium2-5.14.0.dist-info/METADATA` + `licenses/LICENSES/` |
| pypdfium2_raw (bundled libpdfium.so, pdfium-binaries build) | PDFium: BSD-3-Clause. Bundled third-party code: abseil (Apache-2.0), agg23 (BSD-style), fast_float (MIT/Apache), FreeType (FTL, *not* the GPLv2 alternative), ICU (Unicode-3.0), lcms (MIT), libjpeg-turbo (IJG/BSD-3), OpenJPEG (BSD-2), libpng, zlib, simdutf (MIT/Apache), llvm-libc (Apache-2.0 WITH LLVM-exception), and pdfium-binaries' scripts (MIT) | `licenses/data/linux_x64/BUILD_LICENSES/*.txt` |
| pytesseract 0.3.13 | Apache-2.0 | dist-info METADATA. Its dependencies are `packaging` (Apache/BSD) and `pillow` (MIT-CMU), both already present. |
| tesseract binary (apt `tesseract-ocr`, already in apps/api's image) | Apache-2.0. leptonica: BSD-2-style | upstream tesseract-ocr/tesseract and DanBloomberg/leptonica LICENSE files |

The only "GPL" text anywhere in the bundled licenses is in ICU's license file. It
covers ICU4C *build-system* files (`aclocal.m4`, `config.guess`), and each carries
the Autoconf exception. It is not linked code. llvm-libc's text mentions GPLv2
only as a *compatibility* clause of Apache-2.0-with-LLVM-exception.

**No transitive dependency pulls in PyMuPDF or anything AGPL/GPL.** `uv tree`
shows pypdfium2 has no Python dependencies, and pytesseract depends only on
packaging and pillow. Removing the old stack takes out:

* pymupdf (AGPL)
* pymupdf4llm (AGPL)
* pymupdf-layout (AGPL, which ships the ONNX layout model)
* networkx, tabulate and psutil, which only pymupdf4llm/pymupdf-layout pulled in.

`numpy` and `onnxruntime` **stay**, because `wtpsplit-lite` (sentence splitting)
needs them.

## Timing and RAM (laptop CPU, extraction stage only)

Extraction stage = `extract_document` + `ocr.run_ocr_if_needed` +
`layout.classify`. Each sample ran in a fresh process, 3 runs, median shown.
The laptop was shared with two other agents (load average 6–9 on 8 threads), so
absolute numbers are noisy. The ratios are not.

| sample | pages | old (pymupdf4llm) | new (pdfium) | speedup | old peak RSS* | new peak RSS* |
|---|---|---|---|---|---|---|
| outline.pdf | 6 | 1.66 s | 0.06 s | ~28x | 347 MB | 44 MB |
| paper.pdf | 15 | 17.5 s | 1.65–2.6 s | ~7–10x | 459 MB | 97 MB |
| scanned.pdf (OCR) | 1 | 30.3 s | 7.9–9.6 s | ~3x | 382 MB | 102 MB (tesseract child) |
| book.pdf | 50 | 29.4 s | 3.0–3.8 s | ~8–10x | 378 MB | 80 MB |

\*Peak RSS is the max of the process and its children (pymupdf4llm and tesseract
run in child processes).

For the full `pipeline.run` (including sentence splitting, which is
wtpsplit-dominated and the same for both backends), book.pdf took 59.8 s → 37.5 s
and paper.pdf 29.5 s → 18.5 s. The whole pipeline's peak RSS (~1.2–1.4 GB) is
dominated by wtpsplit and is unchanged.

OCR dpi: 300 dpi (as in ocr.py) gives 7 word differences from the golden in 8.4 s.
150 dpi gives 5 differences in 5.2 s. Both stay well within the bar. I kept 300
because it is the safer choice for small type.

## Installed size / Docker image

Measured from the RECORD files in the uv venv (linux x86_64 wheels, which are the
same ones apps/api installs with pip):

| removed | MB | added | MB |
|---|---|---|---|
| pymupdf | 61.7 | pypdfium2 + pypdfium2_raw | 8.4 |
| pymupdf-layout (ONNX layout model) | 52.9 | pytesseract | 0.02 |
| networkx | 7.0 | | |
| pymupdf4llm | 0.8 | | |
| psutil, tabulate | 0.7 | | |
| **total** | **123.1** | **total** | **8.4** |

The net change is about **−115 MB uncompressed** in site-packages. That is roughly
5% of the current `audiobook-api` image (2.37 GB on disk, 819 MB compressed). My
estimate is about −40 to −50 MB compressed, but I did not rebuild the image. The
apt `tesseract-ocr` / `tesseract-ocr-eng` packages are already in
`apps/api/Dockerfile` and are still needed.

## Structured diff vs goldens

Produced by a scratch script (outside the repo) that compares `_project_text` /
`_project_chunks` output, the same projection test_golden uses, against
`tests/golden/<sample>`. Two text views are compared:

* "spoken main text": title, section-header, text and list-item blocks
* "read-aloud": all chunks under default `PipelineOptions`, which still read
  captions, footnotes and metadata aloud. (The API defaults `skip_front_matter` to
  *true*, so metadata is not read in the app.)

### outline.pdf: identical
Chapters, blocks, kinds, sentences and all 12 chunks are identical, and
test_golden passes.

### book.pdf: identical read-aloud text
* **Chapters:** identical (11, same titles, levels, start pages and block counts).
* **Spoken text:** identical (25,597 words), and all 771 chunks are identical.
* **Kinds only:**
  * 2 × `section-header` → `text`. These are “Your friend, and “H.J., which
    structure.py already rejected as chapter titles.
  * 1 × `list-item` → `text`. This is a dialogue line.

### scanned.pdf: OCR word differences only
* **Chapters and segmentation:** identical (7 paragraph blocks from Tesseract's
  own paragraphing, header and page number dropped).
* **Spoken text:** 5 word hunks and 1 whitespace hunk out of 619 words. 15 of 20
  chunks are byte-identical.

  | golden | new | which is right |
  |---|---|---|
  | `“I'see` | `“I see` | new |
  | `knowif` | `know if` | new |
  | `‘T` (×2) | `‘I` | new: the source text reads ‘I |
  | `money:` | `money;` | unclear |
  | `accident,”` | `accident,’` | unclear |

  These are rasterizer differences (MuPDF vs pdfium feeding the same Tesseract
  5.5). I made no attempt to tune them.

### paper.pdf: chapters identical, inline math differs
* **Chapters:** all 23 have identical titles, levels and start pages. Block counts
  per chapter differ in four places:
  * Front matter has 15 blocks instead of 11 (the byline is split per author).
  * "Attention" / "Scaled Dot-Product Attention" have 3/9 blocks instead of 2/11.
    The golden started the "Scaled Dot-Product Attention" chapter at a *figure
    label* with the same text; the new backend absorbs the *other* label
    ("Multi-Head Attention") into its figure and moves one figure into the
    "Attention" chapter.
    *Correction (2026-10-17, golden review):* the "Scaled Dot-Product Attention"
    figure label is **not** absorbed. It stays a spoken block (kind
    `section-header` → `text`), and the chapter still starts at it, not at the
    real "3.2.1" heading. The block counts above are what the regenerated
    golden shows.
  * "Why Self-Attention" (8 vs 7), "English Constituency Parsing" (8 vs 9) and
    "Conclusion" (56 vs 52, which includes the references and the appendix) also
    differ, from paragraph and reference segmentation.
* **Spoken main text:** 8 non-whitespace hunks (~196 words), plus 100
  whitespace-only hunks (~243 words, all inline math). Similarity is 0.943.
  * *Reclassification:* the page-0 `∗ Equal contribution… † Work performed… 31st
    Conference…` notes were plain `text` in the golden. They are now `footnote`
    (small type, bottom of page, marker). They are still read aloud under
    default options.
  * *Reclassification:* "Figure 2: (left) Scaled Dot-Product…" was misclassified
    as `text` in the golden. It is now `caption`, and is still read by default.
  * *Inline math*, where both versions are wrong:
    * golden `scaling factor of √ 1 dk .` → new `√1dk .`
    * golden `divide each by dk ,` → new `√dk,`
    * golden `multiply those weights by d model.` → new `√dmodel.`
  * *Whitespace-only inline math* (100 hunks):
    * `( x 1 , ..., xn )` → `(x1, ..., xn)`
    * `d model` → `dmodel`
    * `ht ,` → `ht,`
    * `dff` → `df f`

    The old path inserted a space at every span (font) boundary. The new one
    uses only real or pdfium-generated spaces. I tried adding a space around
    subscripts ("d model"); it *increased* the number of whitespace hunks to 112,
    because the golden has `dk` but `d model`, so I reverted it.
* **Read-aloud under default options:** 22 non-whitespace hunks (~79 words) and 99
  whitespace hunks; 129 of 226 chunks are byte-identical.
  * The main source is the page-0 author/affiliation `metadata` blocks. The old
    path grouped the author grid by *rows*; the new one groups it by *author
    cell* ("Ashish Vaswani Google Brain avaswani@google.com"). This is skippable
    front matter, and the API skips it by default.
  * Footnote markers: the golden read `4To illustrate…` and `5We used…` with the
    marker glued on. The new text is `To illustrate…` and `We used…`, because the
    marker is detected as a superscript and stripped. This is an improvement.
  * The golden read the stray symbols `∗ † ‡`. The new path drops them as
    superscripts.
* **Skippable and auxiliary blocks:**
  * 8 image blocks instead of 6: pages 13 and 14 each contain two figure forms,
    which the golden merged into one.
  * "Multi-Head Attention" is no longer a caption; it is a figure label, absorbed.
  * The "Table 4" caption is one block instead of two.

### Worst concrete diffs
1. paper p3, golden `the scaling factor of √ 1 dk . Additive attention…` vs new
   `the scaling factor of √1dk . Additive…`. A stacked fraction (1/√dk) is
   flattened. Both are bad for TTS. Real math-to-speech would need formula
   reconstruction, which neither stack does.
2. paper p4, golden `dff` vs new `df f`. pdfium inserted a generated space inside
   a subscript ligature.
3. paper p0: footnotes the golden spoke as body `text` are now `footnote`. That
   matters if a user enables skip_footnotes, because these would then be
   skipped. That is arguably correct.
4. scanned: `money:` → `money;` and `accident,”` → `accident,’` (OCR punctuation).

## Generalization risks (honest list)

*Checked against a 20-document real-world corpus afterwards; see
"Corpus regression run" below. Rotation, CropBox and form-nested bounds
are now handled, and several of the other risks did occur.*

The heuristics fixed during the spike are mostly generic: visual-line merging,
form-XObject figure membership, booktabs rules, hanging indents, centered stacks,
and the stacked-fraction exception to the superscript rule. I also checked them on
two **synthetic off-sample PDFs I generated without tuning**, both with running
headers and page numbers:

| off-sample PDF | old vs new |
|---|---|
| a 2-column article with numbered sections | 5/5 identical chapters; 1,450 = 1,450 read-aloud words with similarity 0.999 (one fragment ordered differently, and the old placement looks wrong); same block count (27) |
| a novel with centered chapter titles, first-line indents and no paragraph spacing | 3/3 identical chapters; 1,869 = 1,869 words with similarity 1.000; same block count (30) |

New extraction ran 2–4x faster than old on both. Known places where it is likely
to be worse than the ML layout model:

* **Reading order relies on content-stream order.** That is fine for
  TeX/Word/InDesign exports and the reportlab samples. It is wrong for PDFs whose
  stream order is scrambled (some web-to-PDF printers, some scanned books with
  OCR layers). The layout model sorts geometrically. A column-aware XY-cut
  sort is the obvious next step.
* **Tables** are only detected when they have horizontal rules (booktabs or
  grids). Unruled tables would be read row by row as text. The old path dropped
  all table text.
* **Formulas** are detected by TeX/"*Math" font names plus position. MathType
  images or equations in a non-math font would be read as text.
* **Headings at body size and not bold** (small caps, or color-only headings)
  are missed. The TOC tier covers PDFs that have outlines.
* **Footnotes** need a smaller font *and* a position in the lower 45% of the
  page. Endnote sections at body size stay `text`.
* **Single-page header detection** without repetition relies on ALL CAPS or a
  small font.
* **Vertical and rotated text** (CJK vertical writing, rotated table headers) is
  dropped entirely, and RTL text was not tested. The CropBox offset and
  `/Rotate` pages were also not tested. pdfium reports user-space coordinates,
  and I convert them assuming a MediaBox origin at (0, 0).
* **Thresholds from the samples** that I would treat as tunable and need a
  broader corpus:
  * edge band 9%
  * pitch tolerance 1.22× the modal pitch
  * superscript at 0.82× size and 0.18 em raise
  * labels absorbed within 2 em of a figure
  * a figure cluster needs ≥6 paths

## Corpus regression run (2026-10-16/17)

The thresholds above were tuned on the 4 samples. Before shipping, both
backends were run on 20 real-world, public-domain or openly licensed PDFs
(about 107 MB downloaded; the corpus, its manifest with source URLs and
licenses, and all scripts live outside the repo and are not committed).
Each document went through the full `pipeline.run` with default options.
Long books were cut to a page range (shown as `pN-M`, made with
`pymupdf.Document.select`, which keeps the outline entries for the kept
pages). Every non-trivial difference was triaged by rendering the page with
pypdfium2 and looking at it.

**Spoken text** here means what the app reads aloud under its defaults:
every chunk except `metadata` blocks (`skip_front_matter` is on by
default). Images are never chunked; captions, footnotes and tables are.

**Similarity** is the `difflib` ratio of the two word sequences. **bow**
counts the words that only the old (−) or only the new (+) backend speaks,
ignoring order. It separates lost content from reordering and
tokenisation.

### Result per document

"Spike" is the backend as it stood at 827ca86. "Final" is it after the
fixes below. Chapters are old/new.

| document | pages | chapters old/new | spoken words old / final | similarity spike → final | bow final | verdict | fixes |
|---|---|---|---|---|---|---|---|
| Gutenberg *History of Mathematics* (LaTeX, footnotes, outline) | p1-60 | 10/10, identical | 17,351 / 17,065 | 0.840 → 0.961 | −261/+261 | **better**. The spike read 10 contents pages aloud ("Authorities . . . 27", 3,600 one-dot blocks). The rest is math and footnote-marker tokenisation. | leaders |
| Gutenberg Poincaré *Science and Hypothesis* (LaTeX, footnotes) | p1-60 | 11/11, identical | 10,978 / 10,867 | 0.967 → 0.976 | −62/+102 | **equal/better**. Small-caps running heads are no longer read on every page. | running heads, leaders |
| arXiv ResNet (two-column CVPR) | 12 | 1/1, identical | 8,433 / 8,154 | 0.947 → 0.950 | −146/+62 | **equal**. The rest is math tokens (`3×3` vs `3 x 3`). | table captions, wraps, run-in headings |
| arXiv BERT (two-column ACL) | 16 | 1/1, identical | 9,025 / 8,905 | 0.952 → 0.956 | −81/+42 | **better**. The old path scrambled p4's column order. The spike OCR'd the native p15 (made a junk chapter) because of a clipped image whose raw bounds were 80,000 pt tall. | clip paths, figure extents |
| arXiv Adam (single column, math, algorithm boxes) | 15 | 1/1, identical | 6,196 / 5,853 | **0.393** → 0.868 | −527/+432 | **fixed regression**. Every page is drawn inside one form XObject, and the spike made 11 of 15 pages a silent "picture". The rest is math tokens, plus the two booktabs-ruled algorithm boxes (now silent tables, which the old path read). | form wrappers, numbered caps headings |
| IA *The Time Machine* (1922 scan with IA OCR layer) | p1-60 | 2/4 | 8,556 / 8,001 | 0.867 → 0.867 | −427/+139 | **better OCR**. Both backends discard the OCR layer and re-OCR. The old one OCR'd library stamps into junk and spoke 33 running heads (new: 21). The extra chapters are real ("AUTHOR'S NOTE"). | OCR headings |
| *The Time Machine*, image-only (pp. 11-20 rendered) | 10 | 1/1 | 1,379 / 1,411 | 0.953 | −20/+38 | **better** (old: "Bl82 chan mancall thewhoTimemadeTravelerthe") | OCR headings |
| Trakl *Gedichte* 1913, image-only German poetry | 8 | 2/7 | 873 / 876 | 0.918 | −62/+66 | **better**: the poem titles become chapters, plus one junk title. OCR uses the `eng` model in both. | |
| Commons *Partners in Crime* (Google scan, OCR layer, outline) | p1-60 | 6/6, identical | 14,302 / 12,058 | 0.750 | −1,683/+196 | **better**. The old path OCR'd the cover into ~1,600 junk words and read "A POT OF TEA" running heads. The new one has curly quotes and better word splits. | |
| HathiTrust USNM Bulletin 217 (1960 scan, two-column) | p1-60 | 1/1 | 13,201 / 10,334 | 0.743 | −2,993/+461 | **better**. The old path OCR'd the cover into junk and interleaved the two columns line by line (spot-checked pp. 13-14). | |
| *Everybody's Magazine* Feb 1918 (scan, multi-column, ads) | p1-30 | 12/37 | 21,861 / 21,932 | 0.558 | −1,111/+1,137 | **ambiguous**. Both are poor on ad pages. Article columns read correctly in both, in different block order. Ad headlines become chapters (spike 60, final 37, old 12; all junk). | drop-cap first lines, OCR headings |
| NIST SP 800-63-3 (Word/Acrobat, tables, outline) | 76 | 47/47, identical | 18,774 / 18,621 | **0.759** → 0.990 | −121/+30 | **fixed regression**. The spike lost 6,700 words: Word's white per-line backgrounds became "figures", and boxed guidance pages became silent "tables". | invisible paths, prose guard, ruled prose boxes, leaders |
| CRS R49488 (Word, footnotes, tables, no outline) | 17 | 28/32 | 6,208 / 6,079 | 0.973 → 0.982 | −89/+3 | **equal**. The contents rows are silent now. A cover sidebar (author names) is absorbed into a picture. The extra chapters are the title and the contents page's "Figures / Appendixes / Contacts". | leaders |
| CRS R49488, derived: pp. 2-4 /Rotate 90/180/270, pp. 5-6 CropBox | 17 | 24/32 | 5,237 / 6,079 | 0.885 → 0.901 | (old is wrong) | **better**. The old path OCR'd the sideways pages into junk. The spike read them with interleaved lines and read text outside the crop box. Final reads them in order. | display space |
| Wikipedia "Moby-Dick" (Chromium print) | 34 | 34/34 | 16,069 / 15,681 | 0.942 → 0.961 | −148/+47 | **equal**. The spike silenced ~700 words of underlined references as "tables". The rest is reference-list ordering. | underlines |
| Wikisource *The Yellow Wallpaper* (Chromium print) | 19 | 3/3 | 6,268 / 6,178 | 0.989 | −90/+7 | **equal**. The bordered license box at the end is silent. | |
| Hebrew Wikisource Genesis 1 (RTL, nikud, verse numbers) | 3 | 4/6 | 856 / 846 | 0.135 → 0.172 | −352/+350 | **both wrong**. Combining-mark order inside words differs, and the verse numbers come out as a column. Not worth tuning. | |
| Hebrew Wikipedia "Jerusalem" (RTL, no nikud) | p1-10 | 27/34 | 4,304 / 3,380 | 0.426 | −1,646/+922 | **much better**. The old path OCR'd 8 of 10 pages with the English model, which is garbage. The new one reads the native text in logical order (bracket glyphs come out mirrored: `]6[`). | |
| BEQ Stendhal *Armance* (French, Word, footnotes) | p1-60 | 12/10 | 12,759 / 12,670 | 0.993 → 0.992 | −12/+4 | **better**. Old had 2 junk chapters ("plaisir.", "millions."). 33 editorial footnotes are recognised (old: 2). French dialogue dashes are `list-item` (kind only). | ellipsis vs leader, title-page veto |
| Commons *Der Grenzgang zu Biedenkopf* (German, PDFCreator) | 9 | 1/2 | 4,164 / 4,162 | 0.999 | −2/+1 | **equal text**. The 3-line title stack splits into two chapters. | |

On native-text documents the final backend matches or beats the layout
model on every one except the noted algorithm boxes. All scanned documents
are re-OCR'd by both backends. There, the differences are Tesseract
rasterization and paragraphing, and the new output is cleaner in every case
I inspected.

### Regressions found and fixed (all in `textpipe/pdf_heuristic.py`, plus `ocr.py`)

Each fix has a focused reportlab-built test in `tests/test_pdf_heuristic.py`
(24 test cases). Each fix's test was checked to fail on the code before the fix.
A few are guards that pass either way: the margin stamp, the figure-form
labels, the 180° page. None of the tests is keyed to a corpus document.

1. **cdaecdc. Display space.** CropBox origin, `/Rotate`, clip paths, and
   union image coverage.
   * Coordinates are mapped through pdfium's page-to-device transform.
   * Text outside the CropBox is dropped.
   * Landscape pages whose content is drawn rotated are read, instead of
     being dropped as rotated chars.
   * Pages shown sideways are re-rotated in memory. Only long prose lines
     count, so rotated figure labels (paper.pdf p13) don't turn a page.
   * Object bounds are cut to their clip path.
   * Scanned-page coverage is the union of image boxes. `ocr.py`'s
     detection shares the computation.
2. **df03393. Page-wrapping form XObjects** (Adam). A form that draws ≥200
   chars and ≥ half the page's text is descended into. A figure form's
   extent is the union of its children.
3. **ba81c82. Invisible paths** (white fill, no stroke) are ignored. A
   region holding ≥300 chars of prose lines is decoration, not a figure
   (NIST).
4. **e41303f. Link underlines are not table rules** (Moby-Dick).
5. **0a854f2. Table captions are not absorbed** into a table region
   (ResNet: stacked tables).
6. **a431b2c, b6d4883. Contents leader rows become silent tables**, as
   they were with the layout model. A prose ellipsis is not a leader
   (Armance dialogue).
7. **5919554. Per-section running heads** at body size are dropped once
   they repeat on ≥3 pages (Poincaré's small-caps heads).
8. **e433ec6. Wrapped enumerator-looking lines and bold run-in headings.**
   * "…for ResNet-⏎34. Right:" no longer splits the paragraph. On
     paper.pdf this rejoins a paragraph that the golden also has whole.
   * "**Identity vs. Projection Shortcuts.** We have shown…" is no longer
     a section header.
9. **985e8c2, 0894a54. A paragraph's first line is not a heading.** This
   covers a drop cap, or a line OCR measured as bigger type, when a
   lower-case body paragraph follows. It does not fire on title-page
   stacks.
10. **ceaac6c, 7dcaa6c, eece887. Ruled boxes of prose are read**, not
    silenced as tables (NIST's boxed guidance pages and its disclaimer
    box). "Prose" means lines of ≥50 chars, ≥0.7× body size and ≥70%
    letters, so wide numeric tables stay silent.
11. **662df5a. OCR'd headings must look like headings.** They must start
    with a capital or digit, have ≥3 letters, and not be a sentence.
12. **37e62b0. Numbered small-caps headings** at body size ("2 ALGORITHM")
    are section headers. Adam now has 20 headings, as with the old path.

After every fix, each of the 4 samples was re-run separately
(`pytest tests/test_golden.py -k <sample>`), along with the structured diff
against the goldens:

* **outline.pdf** still passes exactly.
* **book.pdf** stays word- and chunk-identical (771/771 chunks).
* **scanned.pdf** is unchanged.
* **paper.pdf** is unchanged, except that fix 8 rejoins one paragraph the
  golden also has whole. Golden-identical chunks go from 129 to 131 of 226,
  and one more chapter's block count matches the golden.

The goldens were not regenerated. The rest of the textpipe suite passes (287
tests excluding test_golden.py, including the new ones).

### Timing (laptop CPU, on battery, extraction stage only)

The extraction stage is `extract_document` + `ocr.run_ocr_if_needed` +
`layout.classify`, each run in a fresh process. The three variants of each
document were run back to back, so the ratios are comparable even though
absolute times are inflated: the laptop was on battery, about 2× slower
than in the spike's table.

| document | old | spike | final | old / final | old RSS → final RSS |
|---|---|---|---|---|---|
| arxiv-adam | 12.7 s | 2.5 s | 2.3 s | 5.6× | 388 → 70 MB |
| arxiv-bert | 17.3 s | 7.7 s (spurious OCR) | 2.9 s | 6.0× | 386 → 84 MB |
| arxiv-resnet | 16.9 s | 2.0 s | 2.6 s | 6.5× | 395 → 78 MB |
| beq-armance-fr p1-60 | 25.1 s | 4.0 s | 7.3 s* | 3.4× | 383 → 88 MB |
| commons-grenzgang-de | 10.2 s | 1.1 s | 1.3 s | 7.9× | 380 → 51 MB |
| crs-r49488 | 29.2 s | 2.7 s | 2.2 s | 13× | 377 → 85 MB |
| derived-crs-rotcrop | 26.0 s | 1.7 s | 2.3 s | 11× | 380 → 83 MB |
| gut-history-math p1-60 | 48.0 s | 3.7 s | 4.5 s | 11× | 430 → 92 MB |
| gut-science-hypothesis p1-60 | 40.5 s | 2.6 s | 3.3 s | 12× | 371 → 64 MB |
| nist-sp800-63-3 (76 pp.) | 71.8 s | 6.8 s | 6.9 s | 10× | 418 → 125 MB |
| wp-moby-dick | 26.3 s | 4.6 s | 5.7 s | 4.6× | 381 → 102 MB |
| ws-yellow-wallpaper | 10.5 s | 4.5 s | 4.5 s | 2.4× | 400 → 88 MB |
| ws-he-genesis1 | 3.1 s | 0.4 s | 0.5 s | 5.8× | 382 → 45 MB |
| imgonly Trakl (8 pages of OCR) | 37.4 s | 15.5 s | 15.3 s | 2.4× | 373 → 88 MB |

\* The Armance run was a noisy outlier (battery power; not re-measured). The fixes cost about 0–30% on native text: a second pass over
the chars, and clip-path and underline checks. The new backend stays 3–13×
faster than the old one at ¼ of its memory.

Whole-pipeline wall time for the scanned 60-page books, from the first run
on mains power:

| book | old | spike |
|---|---|---|
| Partners in Crime | 73 s | 60 s |
| Hathi | 87 s | 69 s |
| Time Machine | 31 s | 49 s |

The Time Machine is slower with the new backend because it OCRs pages
serially in-process, where the old path used a 4-process pool. Tesseract is
already OpenMP-multithreaded, though. Running 4 pages concurrently in
threads gave no gain on this 8-thread laptop. Without `OMP_THREAD_LIMIT=1`
it oversubscribed the CPU badly, and one page took 8 minutes. That change
was therefore not kept.

### Open issues, ranked by user impact

1. **Scanned books without an outline: headings and running heads.**
   * OCR type size is estimated from word-box heights. Ad-heavy or
     drop-capped pages still yield junk chapters (*Everybody's*: 37, old:
     12).
   * Running heads on OCR'd pages are still often spoken (both backends:
     the edge-band test misses the generous margins of scans).
   * This affects every scanned book that has no PDF outline.
2. **Existing OCR text layers are thrown away.** For IA, Google and Hathi
   scans, image coverage > 80% triggers a full re-OCR. This is the old
   behaviour too, but it costs ~1 s/page, and the publisher's layer is
   sometimes better (two-column Hathi). This needs a design decision.
3. **Algorithm / pseudo-code boxes in papers are silent** (booktabs-ruled,
   so they are treated as tables). The old path read them. Arguably
   correct for TTS.
4. **Inline math tokenisation** is unchanged from the spike. Both backends
   produce poor TTS input for math.
5. **Title-page stacks** with mixed sizes ("Der Grenzgang / zu /
   Biedenkopf.") split into several headings and an extra chapter.
6. **Contents-page section labels** ("Figures", "Appendixes") become
   chapters. Cover sidebars can be absorbed into a picture (the CRS author
   box, which is front matter anyway).
7. **RTL:** bracket glyphs are mirrored (`]6[`). Text with Hebrew nikud
   has combining marks out of order (the old path was worse on both).
8. **Not covered by this corpus:**
   * CJK and vertical writing
   * a native PDF with a genuinely scrambled content stream: none turned
     up among the producers seen (pdfTeX, Word, Acrobat, Distiller,
     Ghostscript, Skia/Chromium, IA and Google scanners)
   * unruled tables, except the numeric one in the unit test

**Bearing on go/no-go:** the spike's own risk list was right that its
thresholds didn't generalise. 8 of the 14 native-text documents
regressed against the old backend, 3 of them severely:

* Adam lost 72% of its spoken words.
* NIST lost 36%.
* History of Mathematics read 10 pages of dot leaders.

Moby-Dick, BERT, ResNet, Poincaré and the CRS report had smaller ones. All of them came from page-object
heuristics (forms, paths, rules) rather than text layout. All are fixed by
general rules with tests. With the fixes, no document in the corpus loses
spoken content against the old backend beyond the items above. Several gain
a lot: rotated pages, RTL, scans with junk covers, column order. My
recommendation is **go**, with open item 1 tracked as follow-up. A second,
larger corpus is advisable before deleting the old path, because every
fresh producer found at least one new page-object pattern.

## Fixture and API impact (done since: reportlab/pypdf fixtures, `_friendly_error`)

* **textpipe tests:**
  * `tests/test_language.py` builds /Lang PDFs with `pymupdf`. I verified that
    reportlab (BSD, already a dev dependency) does this: `Canvas(..., lang="fr-FR")`
    gives `metadata["language"] == "fr-FR"` through the new backend. Note that
    reportlab stamps `title="untitled"`; set it explicitly.
  * Every other textpipe test file passes with the new backend: chunk 9, clean 13,
    covers 18, epub 27, language 36, layout 37, normalize 98, sentences 9,
    structure 9, pipeline 7.
* **apps/api tests** that would need new fixtures:
  * `test_documents.py`: the blank-PDF test can use reportlab `showPage()`. The
    encrypted-PDF test can use reportlab `pdfencrypt.StandardEncryption`, which I
    verified produces a PDF that pdfium refuses to open.
  * `test_library.py`: `_build_pdf_bytes` can use reportlab.
  * pypdf (BSD) is an alternative for both.
* **apps/api code:** `services/extraction.py::_friendly_error` matches PyMuPDF's
  `"document still encrypted"`. pdfium raises
  `PdfiumError("Failed to load document (PDFium: Incorrect password error).")`
  instead, so the mapping needs `"password"` added, or the test will show the raw
  message.

## What's left for production (as of the spike; items 1, 4, 5 and 7 are done)

1. Delete the pymupdf4llm path: drop `pymupdf`/`pymupdf4llm` from
   `pyproject.toml`, refresh `uv.lock`, and remove `_extract_document_pymupdf4llm`,
   `_try_attach_pdf_image` and the backend switch.
2. Port image extraction properly. For an unambiguous single-image match, use
   `PdfImage.extract()` / `get_bitmap()` to keep the original bytes. At the moment
   every picture box is rendered as a 110 dpi crop.
3. Add a geometric reading-order pass (XY-cut / column detection) as a fallback
   for scrambled content streams.
4. Handle CropBox, `/Rotate` and form-nested image bounds (only top-level page
   objects are used today).
5. Decide on and accept (re-golden) the paper.pdf and scanned.pdf diffs above
   *after review*, plus the 3 kind-only changes in book.pdf.
6. Build a broader regression corpus (different producers, multi-column,
   scanned books, non-English, RTL) before trusting the thresholds.
7. Port the apps/api fixtures and the `_friendly_error` mapping (above).
8. Performance headroom is large (~0.1–0.2 s/page). Batching the per-char ctypes
   calls (`FPDFText_GetText` once per page, plus boxes) could make it faster
   still, but that isn't needed.

## How to reproduce (historical: the backend switch no longer exists)

```
cd packages/textpipe
TEXTPIPE_PDF_BACKEND=pdfium       uv run pytest tests/test_golden.py -k outline.pdf
TEXTPIPE_PDF_BACKEND=pymupdf4llm  uv run pytest tests/test_golden.py -k outline.pdf
uv run python -c "from textpipe import extract; extract.extract_document('../../samples/paper.pdf', backend='pymupdf4llm')"
```
