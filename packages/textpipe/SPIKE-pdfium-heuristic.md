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

**Why:** At the time, Kotoba was moving to PolyForm Noncommercial (since replaced by AGPL-3.0-or-later, ADR 34). PyMuPDF, pymupdf4llm and
pymupdf-layout are all "AGPL-3.0 or Artifex commercial", which that license can't
include. This spike asks whether a lightweight permissive stack (pypdfium2 +
pytesseract + our own layout heuristics) can replace them at the
`extract_document()` seam without changing what gets read aloud.

## Verdict

*Update (2026-10-17): a 20-document real-world corpus found regressions on 8
of its 14 native-text PDFs. 3 of them were severe, and all are now fixed; see "Corpus
regression run" below. A second, 51-document corpus with ~30 new producers
found 17 more (6 severe, one an import crash shared with the old backend); all fixed, see "Second corpus
run". The verdict below is the original spike's verdict.*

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

## Second corpus run (2026-10-17)

The first run found a new page-object pattern with every producer, so a
second, larger corpus was run before release: **51 PDFs, none from the
first corpus**, picked for producer diversity (~30 distinct /Producer
and /Creator families) and content. Same method as the first run: both
backends (the old one from a frozen checkout of `main`, still on
pymupdf4llm) through the full `pipeline.run` with default options,
spoken text compared word by word (character by character for Chinese
and Japanese, which have no spaces), every non-trivial difference
triaged by rendering the page. Native books were cut to their first 60
pages, scans to 15. The corpus, its manifest (source URL and license per
file) and the scripts live outside the repo and are not committed.

**Coverage.** Producers: pdfTeX (NIPS, ACM, IEEEtran, acmart, amsart,
a thesis via arXiv's GenPDF), XeLaTeX/xdvipdfmx, LuaTeX, Ghostscript
(1990s arXiv dvips), Acrobat Distiller (from PScript5, FrameMaker,
Arbortext), PDFlib (EU Official Journal), iText (US Federal Register),
Antenna House (IRS), GPO, InDesign (CS and 18), Acrobat Pro, Word 2013 /
2016 / 365, LibreOffice 7, OpenOffice 2, Google Docs, Skia/Chromium
(Wikisource), Prince (Pressbooks), Scribus, Microsoft Publisher, Bullzip,
PStill (text as outlines), Quartz, Adobe Paper Capture, Pdf.Capture, an
Internet Archive scan and an image-only scan. Content: novels and stories,
a play, verse, US/UK/EU legal and government texts with unruled tables,
a three-column Federal Register rule, manuals with callouts, magazines
and a newsletter, an OER textbook, theses, non-fiction with endnotes,
and Spanish, Italian, Dutch, German, Russian, Greek, Chinese and
Japanese, including vertical Japanese (tategaki) with ruby. No
Calibre, Pages or WeasyPrint PDF with clear rights turned up, and no
native PDF with a scrambled content stream.

### Result per document

"Sim" is the similarity of old vs new spoken text, before (backend as of
768730e) → after this run's fixes. Chapters are old/new; "ch" marks
character counts (CJK).

| document | producer | pages | chapters | spoken old / new | sim before → after | verdict |
|---|---|---|---|---|---|---|
| arxiv-gan-nips | pdfTeX (NIPS) | 9 | 1/1 | 4301 / 4224 | 0.897 → 0.913 | equal; math tokens. Algorithm box read again |
| arxiv-ligo-revtex | Distiller (Arbortext, PRL) | 16 | 1/1 | 10795 / 10805 | 0.928 → 0.928 | equal; math tokens, author list order |
| arxiv-lime-acm | pdfTeX (ACM) | 10 | 23/23 | 9243 / 9057 | 0.952 → 0.951 | equal; algorithm box and a small word table read |
| arxiv-maldacena-1997 | Ghostscript (dvips) | 22 | 1/2 | 8192 / 8202 | 0.974 → 0.975 | fixed regression: every font bold, 43 junk headings |
| arxiv-perelman-math | Ghostscript (dvips) | 39 | 16/16 | 14082 / 15130 | 0.901 → 0.901 | better: old garbled inline math |
| arxiv-segnet-ieee | pdfTeX (IEEEtran) | 14 | 17/17 | 12109 / 11989 | 0.977 → 0.982 | equal |
| arxiv-thesis-cqt-2610.16267.p1-60 | arXiv GenPDF (pdfTeX) | 60 | 26/26 | 20605 / 20251 | 0.806 → 0.812 | fixed: leaderless contents read; bullets with math silenced. Rest math |
| arxiv-vae-single | pdfTeX (single col) | 14 | 21/21 | 6713 / 5842 | 0.853 → 0.861 | fixed: numbered steps with math silenced as formulas; display math silent (by design) |
| bills-118hr815.p1-60 | Distiller/iText (GPO) | 60 | 51/28 | 25122 / 24919 | 0.995 → 0.993 | better: running head dropped, small-caps paragraphs rejoined; fewer SEC. chapters |
| bullzip-bou-unit04 | Bullzip (Ghostscript) | 18 | 5/6 | 4727 / 4703 | 0.971 → 0.971 | equal |
| census-p60-280.p1-60 | InDesign 18 | 60 | 2/2 | 15721 / 17539 | 0.658 → 0.878 | fixed regression: ~10k spoken table figures; some header rows still read |
| ctan-ctex-zh.p1-60 | xdvipdfmx (XeLaTeX) | 60 | 64/64 | 69041 / 66333 ch | 0.849 → 0.942 | fixed: prose between full-width tables; code boxes silent (ambiguous) |
| ctan-lshort-zh.p1-60 | xdvipdfmx (XeLaTeX) | 60 | 91/91 | 42650 / 41199 ch | 0.833 → 0.912 | fixed: CJK prose between code boxes; code boxes silent (ambiguous) |
| ctan-luatexja-ja.p1-60 | LuaTeX | 60 | ERR/57 | ERR / 69728 ch | – → – | fixed crash (old crashes too) |
| de-wikipress-dtp-indesign.p1-60 | InDesign CS | 60 | 63/63 | 26152 / 26268 | 0.828 → 0.828 | equal; Unicode block tables read (ambiguous) |
| es-programa-tecnologias-word | Word 2016 (es) | 28 | 31/22 | 6452 / 6391 | 0.980 → 0.990 | fixed: Word frame tables silenced outline |
| es-sainete-pintor-ciego-scan | IA scan (es play) | 12 | 7/5 | 6233 / 3735 | 0.417 → 0.417 | better OCR (old: cover junk); running head chapters |
| eu-gdpr-el.p1-60 | PDFlib (Arbortext, el) | 60 | 1/1 | 42679 / 42587 | 0.997 → 0.997 | equal |
| fedreg-2025-rule | iText (govinfo, 3-col) | 28 | 31/25 | 29408 / 29108 | 0.956 → 0.957 | equal text; 25 vs 31 chapters |
| fullcircle-200.p1-60 | Scribus | 60 | 92/138 | 24172 / 23881 | 0.751 → 0.783 | fixed regression (columns silenced as figures); open: per-glyph page, split headings |
| gut-calculus-easy.p1-60 | pdfTeX | 60 | 17/17 | 8591 / 8782 | 0.861 → 0.864 | equal; math |
| imgonly-ntrs-19670030316.p16-25 | image-only (typescript) | 10 | 1/5 | 3080 / 2732 | 0.671 → 0.671 | equal OCR; junk chapters 24 → 5 (old 1) |
| irs-p17.p1-60 | Antenna House | 60 | 44/44 | 67693 / 67993 | 0.913 → 0.918 | equal; sidebar order differs, IF/THEN tables read |
| it-giardino-giusti-thesis-lo.p1-60 | LibreOffice 7.3 (it) | 60 | 296/296 | 23517 / 24713 | 0.894 → 0.894 | better: running footer dropped; photo lists read |
| ja-dazai-ressha-vertical | (Aozora, vertical ja) | 16 | 1/1 | 3 / 7 | 0.000 → 0.000 | both wrong: nothing read (was OCR noise) |
| lo-writer-guide.p1-60 | LibreOffice 7.6 | 60 | 99/99 | 15943 / 15852 | 0.964 → 0.975 | equal (20x faster) |
| nasa-sls-planners-guide.p1-60 | Word 2013 | 60 | 80/100 | 9979 / 9463 | 0.931 → 0.931 | better: repeated disclaimer dropped; figure labels read |
| nl-gdocs-charter-qa | Google Docs (nl) | 10 | 7/11 | 570 / 569 | 0.982 → 0.982 | equal text; more chapters |
| nl-utrecht-lorie-quartz.p1-15 | Quartz (scan, nl) | 15 | 1/1 | 3345 / 2806 | 0.781 → 0.781 | better: old OCR'd stamps into junk |
| ntrs-19670030316.p1-15 | Pdf.Capture (scan) | 15 | 2/9 | 3838 / 3519 | 0.737 → 0.737 | better OCR; junk chapters 44 → 9 (old 2) |
| obp-0001.p1-60 | Acrobat Pro (InDesign) | 60 | 11/11 | 19087 / 19850 | 0.961 → 0.969 | equal; list of illustrations read |
| oo2-basic-book-design.p1-60 | OpenOffice 2.0 | 60 | 49/55 | 12929 / 12671 | 0.959 → 0.960 | equal |
| papercapture-dem-keynote-1926.p1-15 | Paper Capture (scan) | 15 | 15/15 | 4850 / 4141 | 0.456 → 0.456 | better: old used the junk OCR layer |
| pressbooks-psych.p1-60 | Prince 12.5 | 60 | 20/20 | 16910 / 17561 | 0.948 → 0.962 | equal |
| pstill-loghouse.p1-15 | PStill (outlined text → OCR) | 15 | 15/15 | 3323 / 2455 | 0.785 → 0.785 | better: old OCR'd illustrations to junk |
| publisher-nurse-corps-news | MS Publisher 2013 | 17 | 21/24 | 8186 / 7763 | 0.689 → 0.702 | fixed regression (page frame); old interleaved columns |
| scotus-21-476.p1-60 | Distiller (PScript5) | 60 | 3/3 | 20632 / 20224 | 0.973 → 0.973 | fixed: 'U. S. ___ (2022)' lines silenced |
| uk-act-2023-56.p1-60 | Distiller (FrameMaker) | 60 | 130/130 | 19151 / 19607 | 0.967 → 0.983 | fixed: mirrored running head read on every page |
| un-a-res-79-154-ru | Word 365 (ru) | 18 | 3/5 | 7161 / 7087 | 0.989 → 0.989 | equal |
| un-a-res-79-154-zh | Word 365 (zh) | 13 | 2/2 | 13235 / 13162 ch | 0.995 → 0.995 | equal |
| wm-cscw-conflict-bots | pdfTeX (acmart) | 33 | 44/44 | 19312 / 19216 | 0.992 → 0.993 | equal |
| wm-interpersonal-skia | Skia (Google Docs) | 21 | 24/35 | 8724 / 8603 | 0.904 → 0.911 | fixed: running head as chapter on every page |
| wm-keynote-critical-librarianship | Word 2016 (image text) | 11 | 1/2 | 654 / 742 | 0.663 → 0.663 | equal: both OCR slide images |
| ws-el-cavafy-ithaca | Chromium (el poem) | 2 | 1/1 | 277 / 241 | 0.931 → 0.931 | equal |
| ws-en-earnest-act1 | Chromium (play) | 16 | 3/3 | 7375 / 7330 | 0.992 → 0.992 | equal |
| ws-es-rayo-de-luna | Chromium (es) | 7 | 1/1 | 3558 / 3558 | 0.999 → 0.999 | equal |
| ws-it-rosso-malpelo | Chromium (it) | 11 | 2/3 | 5615 / 5592 | 0.997 → 0.997 | equal |
| ws-ja-yume-juya | Chromium (ja) | 17 | 11/10 | 17979 / 15871 ch | 0.865 → 0.934 | fixed: paragraph first lines dropped; ruby dropped (old spliced it in) |
| ws-nl-havelaar-11 | Chromium (nl) | 9 | 1/1 | 3707 / 3620 | 0.974 → 0.974 | equal |
| ws-ru-onegin-ch1 | Chromium (ru verse) | 23 | 11/60 | 4475 / 4307 | 0.942 → 0.948 | equal text; stanza numbers become chapters |
| ws-zh-kongyiji | Chromium (zh) | 5 | 1/1 | 3339 / 3009 ch | 0.867 → 0.944 | fixed: first paragraph absorbed as figure label |

Summary: of the 44 native-text documents, the backend as it stood
regressed on 16 against the old one (plus the vertical Japanese page,
OCR'd into noise), 6 of them badly (Census tables
read aloud: +10,000 figures; Full Circle and the Navy newsletter: whole
columns silenced; lshort-zh-cn: over a third of its Chinese prose
silenced; Maldacena: 43 junk headings; LuaTeX-ja: the import crashed --
the old backend crashed too). All are fixed. On the 7 OCR'd documents
the new output is equal or cleaner (the old backend OCR'd stamps,
covers and illustrations into junk); OCR-heading noise, which the first
run had flagged, is now much lower.

### Regressions found and fixed

All in `textpipe/pdf_heuristic.py` unless noted; each with a focused,
corpus-independent test in `tests/test_pdf_heuristic.py` (or
`test_sentences.py` / `test_structure.py`) that was checked to fail
before the fix. After every fix the four PDF goldens were re-run one at
a time and stayed passing; no golden needed regenerating.

1. **cb997b5** Unmapped glyphs (control codes / U+FFFD from a CID font
   without ToUnicode) are dropped; `sentences.split_sentences` no longer
   lets wtpsplit's assertion on token-less text fail the whole import
   (LuaTeX-ja manual; pre-existing in the old backend too).
2. **65b1471, 279d438** Bold is no heading signal when the body itself
   reads bold (Ghostscript-converted TeX declares a huge StemV, so pdfium
   reports every font bold); TeX bold font names (CMBX, SFBX) count.
3. **9140457** An indented sentence with an equation is not a display
   formula (numbered steps, bullets with math).
4. **c6d2d6f, 1476c83** Unruled statistical tables (leader rows into
   figures, grids of figures, short leaders) are silent.
5. **97fdff8** A contents page without leader dots is silent.
6. **b2133cf, ff7108f** Rules of separate boxes don't chain into one
   table over the prose between them (prose wider than the rules, or a
   full-width prose line).
7. **a5128c5, 623a5cb** CJK prose counts as prose (wide characters count
   double) in the prose guards and the figure-label rule.
8. **45f6a93, cf29d14** Magazine columns inside dotted column rules, and
   a page frame around columns, are not figures.
9. **cff549f, 261efb0, 9c2130c, 05fe819, f0d3375** A ruled box around one
   column of words (Word frame tables, pseudo-code boxes) or a ruled
   prose cell is read; a column beside another ruled region over the
   same rows stays a table; a table cell needs a gutter. This also
   closes the first run's "algorithm boxes are silent" gap.
10. **16db2ee** A run-in small-caps heading doesn't split its paragraph.
11. **52bf31d** A vertical (tategaki) Japanese page is not OCR'd as a scan.
12. **3bb62f7** OCR headings need capitals or >= 1.5x body size, word-like
    tokens and no opening quote (NASA scan: 44 junk chapters → 9; first
    corpus *Everybody's*: 37 → 24).
13. **5460e69, 2d0eb43** A running head repeating in the same vertical
    place on half the pages is a page header, even below the 9% band or
    mirrored on facing pages.
14. **295d2b2** CJK text is not ALL CAPS (first lines of Japanese pages
    were dropped as headers).
15. **ed4cc16** Japanese ruby (furigana) is dropped.
16. **e12565d** A short underscore blank ("595 U. S. ___ (2022)") is not a
    leader.
17. **aef101b** (`structure.py`) Chapter titles drop superscript markers.

The first corpus was re-run after the fixes (and at the starting
commit, for a clean baseline): no document moved further from the old
backend except NIST SP 800-63-3 (0.990 → 0.989: its "withdrawn"
notice page is now read, two table header cells are silent), and Adam,
GAN and LIME now read their algorithm boxes. *Everybody's* and Trakl
lost junk OCR chapters.

### Timing and RAM (extraction stage, sequential, laptop CPU, mains)

`extract_document` + `ocr.run_ocr_if_needed` + `layout.classify`, one
fresh process each, old and new back to back:

| document | old | new | old / new | peak RSS old → new |
|---|---|---|---|---|
| arxiv-gan-nips (9 pp.) | 2.6 s | 0.5 s | 5.5× | 377 → 63 MB |
| arxiv-ligo-revtex | 6.1 s | 1.1 s | 5.3× | 397 → 86 MB |
| arxiv-perelman-math | 7.6 s | 1.3 s | 6.0× | 388 → 78 MB |
| arxiv thesis p1-60 | 19.8 s | 5.2 s | 3.8× | 607 → 228 MB |
| ctan-ctex-zh p1-60 | 13.2 s | 1.9 s | 6.8× | 400 → 88 MB |
| census p1-60 | 36.9 s | 5.0 s | 7.4× | 593 → 199 MB |
| irs-p17 p1-60 | 34.5 s | 6.1 s | 5.7× | 450 → 216 MB |
| lo-writer-guide p1-60 | 111.1 s | 4.4 s | 25× | 616 → 210 MB |
| fullcircle p1-60 | 57.9 s | 10.8 s | 5.4× | 530 → 305 MB |
| uk-act p1-60 | 8.7 s | 2.5 s | 3.4× | 432 → 126 MB |
| eu-gdpr-el p1-60 | 13.0 s | 4.6 s | 2.8× | 382 → 192 MB |
| pressbooks-psych p1-60 | 11.2 s | 2.8 s | 4.0× | 383 → 127 MB |
| publisher-nurse-corps (17 pp.) | 10.4 s | 1.5 s | 7.1× | 451 → 136 MB |
| ws-en-earnest (16 pp.) | 2.0 s | 0.5 s | 3.7× | 384 → 61 MB |
| un-res-ru (18 pp.) | 3.3 s | 0.8 s | 4.2× | 364 → 69 MB |
| ntrs scan p1-15 (re-OCR) | 16.8 s | 18.5 s | 0.9× | 537 → 113 MB |
| image-only scan (10 pp.) | 59.4 s | 12.8 s | 4.6× | 542 → 179 MB |
| Paper Capture scan p1-15 | 3.9 s | 20.8 s | 0.2× | 386 → 207 MB |

Native text: 3–25× faster at a quarter to a half of the memory. The
fixes cost no measurable time. Scans with an existing OCR layer are
slower when the new backend re-OCRs a page the old one took from the
layer (Paper Capture: the old backend kept a junk layer, the new one
reads it properly). The whole pipeline's peak RSS (~1.2–1.6 GB) is
dominated by wtpsplit for both backends.

### Open issues, ranked by user impact

1. **Vertical Japanese (tategaki) is not read at all** (old: same).
   Needs a column-geometric reading order; pdfium's char order is
   scrambled by ruby and punctuation in vertical text.
2. **Scans without an outline**: leftover OCR-heading noise ("Page",
   "Figure" column labels on contents pages, ad headlines), running
   heads often read, and OCR'd contents pages read as junk leaders
   (both backends). Existing OCR layers are always discarded (design
   decision pending; Paper Capture shows it can cost 5× time).
3. **Tables made of words are read** (IF/THEN tables, photo lists, the
   Unicode block table, lists of illustrations); the old layout model
   silenced them. Code-listing frames are silent (old: read). Both are
   judgement calls for TTS, not clear regressions.
4. **Extra chapters**: bold stanza numbers in verse (Onegin: 60 vs 11),
   pull quotes in a designed report, a magazine's two-line headings whose
   lines report different sizes (Scribus), one-letter chapters on two
   magazine pages where pdfium breaks a line after every glyph.
5. Fewer fine-grained chapters where sections are bold run-in sentences
   ending in a period (US bill "SEC. 3001. SHORT TITLES."), and a few
   table header rows still read (Census).
6. Inline math, title-page stacks and RTL items from the first run are
   unchanged.

### Bearing on go/no-go

Before this run the backend would have shipped a crash on one PDF in 51
(shared with the old backend), and severe regressions on six producers
the first corpus never saw -- every new producer still brought a new
page-object or classification pattern (Scribus column rules, Publisher
frames, InDesign statistical tables, Ghostscript bold weights, CJK
widths). After the fixes no native-text document in either corpus loses
spoken content against the old backend beyond the judgement-call items
above, many gain (running heads dropped, columns in order, junk OCR
gone), and extraction is 3–25× faster at a fraction of the memory. The
recommendation is **go**, with open item 1 documented as unsupported
and item 2 tracked. The pattern of "a new producer, a new rule" will
continue; a third corpus is not a release blocker, but user-reported
PDFs should be added to a regression set as they come in.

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
