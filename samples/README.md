# Sample PDFs (textpipe test fixtures)

Four small, redistributable PDFs used by `packages/textpipe`'s golden tests
and manual verification. All are public-domain or permissively licensed;
none require attribution beyond what's noted here.

## `book.pdf`
Generated from the public-domain Project Gutenberg plain-text edition of
*The Strange Case of Dr. Jekyll and Mr. Hyde* by Robert Louis Stevenson
(Gutenberg eBook #43, https://www.gutenberg.org/ebooks/43 — public domain in
the United States; Project Gutenberg license terms apply to redistribution
of the original eBook file, but the underlying text is public domain).
Re-typeset as a single-column, 50-page PDF with `reportlab`, including a
running header (`THE STRANGE CASE OF DR. JEKYLL AND MR. HYDE`) and a page
number footer on every page, so header/footer stripping is exercised on a
real, non-trivial page count. Generation script kept for reference is not
committed; regenerate via `packages/textpipe`'s dev environment
(`reportlab`) by re-downloading `pg43.txt` from the URL above and re-running
the chapter-splitting + `SimpleDocTemplate` build described in this file's
git history / the M1 implementation notes.

## `paper.pdf`
*Attention Is All You Need* (Vaswani et al., 2017), fetched directly from
https://arxiv.org/pdf/1706.03762. arXiv grants a perpetual, non-exclusive
license to distribute this PDF; the paper itself also carries a Google
grant "to reproduce the tables and figures... for journalistic or
scholarly works." Used here as a real two-column, citation-heavy PDF (in
brackets `[12]`-style and author-year style) fixture. ~2.1 MB, 15 pages.

## `scanned.pdf`
Derived from `book.pdf`: page 4 rasterized at 300 DPI, re-encoded as a
grayscale JPEG, and wrapped in a single-page, image-only PDF (no text
layer) via PyMuPDF. Exercises the OCR path end-to-end. Same license basis
as `book.pdf` (public-domain source text).

## `outline.pdf`
Synthetic, generated directly with PyMuPDF for this project (no external
source text) — public domain / CC0, no license restrictions. Three short
fictional chapters ("The Annex Diaries") over 6 pages, with a real PDF
outline (`doc.set_toc`) matching the chapter breaks. Deliberately includes,
per chapter: several numbers/years/currency/percentages for
`normalize.py` (`1999`, `$12,345.67`, `15%`, `3rd`, ...), abbreviations
(`Dr.`, `Mr.`, `Mrs.`, `Prof.`, `St.`, `e.g.`, `i.e.`), a line-wrap
hyphenation (`para-\ngraph`, to be de-hyphenated) and a real compound
hyphen (`self-\naware`, to keep its hyphen), and a small-font
footnote-like line near the bottom of a page.

## Size budget
All four files are committed to the repo; combined they're well under the
"~5 MB per sample, prefer ~2 MB" budget except `paper.pdf` at ~2.1 MB
(kept as-is since it's the real published PDF and re-encoding it would
change the exact citation/column layout the fixture is meant to exercise).
