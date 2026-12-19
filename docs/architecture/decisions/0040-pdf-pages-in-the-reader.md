# 40. A PDF's pages in the reader: sentence positions and PDF.js

Date: 2026-12-19

## Status

Accepted. Uses ADR 12's sentence ids; stays within ADR 30's rule that the
window reaches nothing but the app itself.

## Context

The reader showed only the text Kotoba extracts. For papers and textbooks
that loses the figures, tables, equations and layout. Showing the page, with
the spoken sentence highlighted on it, needs the PDF in the window and the
place of every sentence on its pages (#86, #87, #88).

A sentence's offsets don't say where it is: lines are joined, and line-end
hyphens, citations, footnote numbers and links are taken out.

## Decision

- **Positions are made during extraction** (`textpipe/positions.py`). Each
  block is cleaned a second time, by the same rules, remembering which
  character of which line every character came from. If the result isn't
  exactly the block's text, the block gets no positions: no highlight is
  better than a wrong one.
- **They are a file of their own**, `positions.json` next to `text.json`, so
  opening a book as text stays as fast as it was:

  ```json
  {"version": 1,
   "pages": [[612, 792]],
   "sentences": {"b12:s0": [[0, 72.0, 90.1, 300.5, 101.3]]}}
  ```

  A rectangle is `[page, x0, y0, x1, y1]`, one for every line a sentence
  touches, so a sentence over two columns or pages has several. Pages count
  from 0. Units are PDF points from the top left of the page **as a viewer
  shows it**, with `/Rotate` and the CropBox applied, also when Kotoba turned
  the page to read it. A client needs only the page's size to place them.
- **Installed together with the text.** A re-extraction replaces the file, or
  removes it, in the same step as `text.json`: sentence ids of one extraction
  mean nothing in another. While a long import is still running, the book has
  no positions.
- **`GET /api/docs/{id}/positions`** answers with empty lists when there are
  none (an e-book, or a book imported before this). **`GET
  /api/docs/{id}/source`** serves the stored file, with range requests.
- **PDF.js draws the pages**, loaded on first use. Its worker and data files
  are part of the web build (`/pdfjs/`). Kotoba fetches the file's parts
  itself and hands them over, because PDF.js uses `fetch` for http(s) only and
  the desktop window is on `kotoba://`.
- **Sentences are transparent boxes over the page** with the same
  `data-sentence-id` as in the text, so the bookmark menu and "Back to
  current" work in both.

## Consequences

- Books imported earlier show their pages, without highlighting until their
  text is extracted again. Kotoba doesn't do that by itself: it takes long
  for a big library.
- `positions.py` must follow every change to how `clean.py` cleans a block.
  If it doesn't, positions go missing, and its tests fail.
- A table that is read row by row is highlighted as a whole. Pages where only
  a second OCR pass found text have no positions.
- Having PDFium draw pages in the api was the alternative. It needs no new
  dependency, but every zoom step of every page would be an image made by the
  process that also schedules the audio.
- The app grows by about 5 MB.
