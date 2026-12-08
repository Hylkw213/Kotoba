# 26. PolyForm Noncommercial license; drop PyMuPDF (AGPL)

Date: 2026-10-16

## Status

Accepted (2026-10-18); license part superseded by ADR 34. The license choice and the "nothing published
until PyMuPDF is gone" rule were decided by the owner in a design
interview on 2026-10-16; the spike's outcome (2026-10-17) and the second
corpus run (2026-10-18) are recorded below, and the owner accepted the
release go on 2026-10-18.

## Context

Kotoba has never had a license (`"license": "UNLICENSED"`), and nothing
has been published: no public GitHub release, no public GHCR images. Going
public (ADR 27) needs a license first. The owner wants people to be able
to use, study, change and share Kotoba freely, but not sell it or build a
commercial product on it.

The PDF extraction in `packages/textpipe` is built on PyMuPDF and
pymupdf4llm (plus pymupdf_layout, which they pull in). Those are
**AGPL-3.0** (or a paid Artifex commercial license; pymupdf_layout is
proprietary outright). The published `kotoba-api` image bundles them.
The AGPL's section 10 forbids imposing "any further restrictions on the
exercise of the rights granted", and a noncommercial clause is exactly
such a restriction: a noncommercial-licensed Kotoba can't lawfully be
distributed together with an AGPL dependency. The two options are an
AGPL-compatible (i.e. copyleft, commercial use allowed) license for
Kotoba, or no PyMuPDF.

## Decision

- **Kotoba is licensed under the PolyForm Noncommercial License 1.0.0**
  (`LICENSE`, SPDX `PolyForm-Noncommercial-1.0.0`): a short, plain-language
  license written for exactly this case, with a "Required Notice:
  Copyright (C) 2026 gurb" line. It is not an open-source license in the
  OSI sense, and the docs don't call it one. Third-party components keep
  their own licenses (`THIRD_PARTY_NOTICES.md`), shipped in the images
  (`/licenses/`) and next to the desktop app.
- **PyMuPDF goes.** A spike in `packages/textpipe` compares two
  replacements: **Docling** (MIT) and **pypdfium2 + pdfplumber +
  pytesseract with Kotoba's own heuristics** (Apache-2.0/BSD-3-Clause,
  MIT, Apache-2.0). A candidate passes when, on the sample corpus:
  - chapter structure and the spoken text match the current goldens;
  - whitespace and footnote differences are reviewed by eye and, if
    acceptable, the goldens are regenerated from the new output;
  - extraction is at most about 2x slower than today.
- **If neither candidate passes, revisit the license** (e.g. AGPL for
  Kotoba itself) rather than ship a worse extractor.
- **Nothing is published until the swap lands.** `scripts/check-publishable.sh`
  enforces it: `scripts/release-images.sh` (push mode) and
  `scripts/release-aur.sh` refuse to run while PyMuPDF is in
  `packages/textpipe/pyproject.toml` or either `uv.lock`. Local builds
  (`release-images.sh --no-push`, `install-app.sh`) are unaffected. The
  0.1.0 artifacts that exist contain PyMuPDF and must never be published;
  the first public version is 0.2.0.

## Outcome (2026-10-17)

**Spike B, pypdfium2 + Kotoba's own heuristics + pytesseract, was chosen**
and is now the only PDF backend (`packages/textpipe/textpipe/pdf_heuristic.py`
behind `extract.extract_document`). pdfplumber turned out not to be
needed. PyMuPDF, pymupdf4llm and pymupdf-layout are gone from
`pyproject.toml` and both `uv.lock` files; the publish guard still blocks
them so they can't come back. Details, per-sample diffs and the corpus
run: `packages/textpipe/SPIKE-pdfium-heuristic.md`.

- On the four samples, chapter structure is identical. outline.pdf is
  byte-identical; book.pdf is word- and chunk-identical (three block
  kinds change); scanned.pdf differs in five OCR words, most of them
  corrections; paper.pdf differs in inline math, whitespace inside math,
  and some front-matter/footnote/caption reclassifications. The owner
  reviewed those diffs and the goldens were regenerated from the new
  output.
- Extraction is 3-13x faster than pymupdf4llm at about a quarter of the
  memory, and the image loses ~115 MB of site-packages.

**Docling (Spike A) was rejected.** Its licenses were clean (MIT /
Apache-2.0 / BSD / CDLA-Permissive, nothing AGPL) and its chapters
matched, but:

- it was 1.4-3.9x slower over the full pipeline and 4-7.5x slower per
  page in layout inference, failing the "at most ~2x slower" bar;
- it added ~1 GB to the install (CPU torch) and 0.8-1.5 GB of peak RAM;
- it needed about six layers of Kotoba glue around it (pdfium for fonts,
  TOC and images; our own Tesseract pass; text re-joining) to reach parity;
- it read tables aloud, and swallowed a heading on one sample.

**The corpus regression run.** Before going further, both backends ran
over 20 real-world PDFs (LaTeX books and papers, Word/Acrobat reports,
Chromium prints, scanned books with and without OCR layers, French,
German, Hebrew RTL, rotated and cropped pages). The spike's
sample-tuned thresholds didn't generalize: 8 of the 14 native-text PDFs
regressed against the old backend, 3 of them severely (one paper lost
72% of its spoken words, a NIST report 36%, a book read 10 pages of
contents leader dots). All were page-object heuristics (form XObjects,
invisible paths, rules), and all were fixed with general rules, each
with a reportlab-built test. After the fixes the new backend matches or
beats the old one on every corpus document except the items in "Known
gaps" below. It is 3-13x faster at ~1/4 of the memory. Because every
fresh PDF producer turned up at least one new page-object pattern, **a
second, larger corpus run (~50 PDFs) is required before the first public
release.**

**The second corpus run (2026-10-18)** covered 51 new PDFs from about 30
producer families (pdfTeX/XeLaTeX/LuaTeX, Ghostscript, Distiller,
InDesign, Word, LibreOffice, Google Docs, Chromium, Prince, Scribus,
Publisher, Quartz, Paper Capture, scans) in nine languages including
Chinese and Japanese. Before fixes, 16 of the 44 native-text PDFs read
worse than the old backend (6 severely) and one crashed (the old backend
crashes on it too); all were fixed with general, tested rules (27
commits), and the four PDF goldens stayed unchanged. After the fixes no
native-text document in either corpus speaks less than the old backend
except the judgement calls in `docs/known-gaps-pdf.md`; extraction is
3-25x faster at a quarter to half the memory. The owner accepted this as
the release go. New producers will still surface new patterns, so
user-reported PDFs should keep feeding a regression set; that is not a
release blocker.

### The other two in-process license problems

Writing `THIRD_PARTY_NOTICES.md` turned up two more (see Consequences);
both are resolved:

- **EbookLib (AGPL-3.0)** is replaced by textpipe's own EPUB container
  reader, `textpipe/epub_reader.py` (stdlib `zipfile` + lxml, BSD). It
  produced identical output to the EbookLib path on 60 real EPUBs.
- **espeak-ng (GPL-3.0) in the Kokoro engine process** via
  `phonemizer-fork` and the `espeakng-loader` wheel: the engine image now
  installs `misaki` without its `[en]` extra, so neither GPL package is
  present (a build-time check fails the image if they are), and
  `engines/kokoro/espeak_cli.py` runs the Debian `espeak-ng` program as a
  separate process, exchanging text and phonemes over arguments and
  stdout. Nothing GPL is linked into or loaded by a Kotoba process.

- **lxml's binary wheel statically links GNU libiconv (LGPL-2.1).** The
  api image therefore builds lxml from source (`pip install --no-binary
  lxml`) against Debian's shared libxml2/libxslt (MIT), so it uses
  glibc's dynamically linked iconv; the build fails if a libiconv symbol
  shows up in lxml again. Debian's libxml2 is older (2.9.14 vs the
  wheel's 2.14.6); extraction of all 60 EPUBs in the owner's library and
  the 5 sample EPUBs was byte-identical between the two builds. Local
  `uv` environments (tests only, never distributed) still use the wheel.

What remains in-process under a weak copyleft license is LGPL-2.1
`num2words` (an unmodified, replaceable Python package) and glibc
(dynamically linked, as for every Linux program); MPL-2.0
`certifi`/`tqdm` are unmodified. All are listed in
`THIRD_PARTY_NOTICES.md`.

### Known gaps (follow-up)

Tracked as a checklist in `docs/known-gaps-pdf.md`:

- Scanned books without an outline: OCR'd text yields noisy headings
  (junk chapters on ad-heavy or drop-capped pages), and running heads on
  OCR'd pages are still often read aloud.
- Existing OCR text layers (Internet Archive, Google, HathiTrust scans)
  are discarded and the page is re-OCR'd, ~1 s/page; whether to trust
  the publisher's layer is a design decision still pending.
- Pseudo-code / algorithm boxes ruled like booktabs tables are silenced
  as tables; the old backend read them (a regression).
- Inline math is poor TTS input in both the old and new backends.
- Title-page stacks and contents-page labels ("Figures", "Appendixes")
  can become chapters.
- RTL: bracket glyphs come out mirrored, and Hebrew niqqud (combining
  marks) are out of order.
- Untested: CJK and vertical writing, a native PDF with a scrambled
  content stream (no geometric reading-order fallback yet), unruled
  tables.
- Page-at-a-time OCR is slower on long scans than the old 4-process pool
  (49 s vs 31 s on a 60-page scan).

## Consequences

- Commercial users need a separate license from the owner; that's the
  intent, not a side effect. Distro repositories that only take
  open-source software (Debian main, Arch's official repos) won't carry
  Kotoba; the AUR does (ADR 27).
- Every future dependency has to be checked for license compatibility:
  AGPL and GPL libraries that end up in the same process as Kotoba's own
  code raise the same question as PyMuPDF. When writing
  `THIRD_PARTY_NOTICES.md` (2026-10-16) two more turned up (both since
  resolved, see "The other two in-process license problems" above):
  - **EbookLib** (EPUB import, in `kotoba-api`) is **AGPL-3.0** too, so
    it has exactly PyMuPDF's problem. The publish guard blocks it as well,
    which means the PyMuPDF swap alone doesn't unblock a release.
  - The Kokoro engine image runs **espeak-ng (GPL-3.0)** in-process: misaki
    loads `libespeak-ng.so` (bundled in the `espeakng-loader` wheel)
    through `phonemizer-fork` (GPL-3.0) for out-of-vocabulary words, and
    `engines/kokoro` imports misaki. Whether that makes Kotoba's engine
    code a combined work with GPL code, which GPL-3.0's own "no further
    restrictions" clause would also forbid, needs a decision before
    publishing (options: run espeak-ng as a separate process, drop the
    fallback, or treat `engines/` differently).
- The escape hatch: relicensing is easy while the owner is the only
  copyright holder. Moving to AGPL-3.0 later would let PyMuPDF (and
  EbookLib) back in; moving to something more permissive is always
  possible. Once outside contributions arrive, relicensing needs their
  agreement, so decide before accepting any.

## Source

`LICENSE`, `THIRD_PARTY_NOTICES.md`, `scripts/check-publishable.sh`,
`packages/textpipe/pyproject.toml`, `packages/textpipe/SPIKE-pdfium-heuristic.md`,
`packages/textpipe/textpipe/pdf_heuristic.py`, `packages/textpipe/textpipe/epub_reader.py`,
`engines/kokoro/espeak_cli.py`, `docs/known-gaps-pdf.md`

- **2026-12-08**: the first public release is **0.1.0** after all. The
  repository was recreated with a scrubbed history before going public,
  the old 0.2.0 tag and release were dropped, and versions restart at
  0.1.0. The PyMuPDF-era 0.1.0 builds mentioned above were never
  published and are not this 0.1.0: those were built from pre-ADR-26
  source; this one is built from the AGPL tree (ADR 34) with no PyMuPDF.
