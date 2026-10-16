# 26. PolyForm Noncommercial license; drop PyMuPDF (AGPL)

Date: 2026-10-16

## Status

Proposed. The license choice and the "nothing published until PyMuPDF
is gone" rule were decided by the owner in a design interview on
2026-10-16; which library replaces PyMuPDF is still open, pending the
spike below. Accept once the spike's outcome is recorded here.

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

**Outcome of the spike**: TBD.

## Consequences

- Commercial users need a separate license from the owner; that's the
  intent, not a side effect. Distro repositories that only take
  open-source software (Debian main, Arch's official repos) won't carry
  Kotoba; the AUR does (ADR 27).
- Every future dependency has to be checked for license compatibility:
  AGPL and GPL libraries that end up in the same process as Kotoba's own
  code raise the same question as PyMuPDF. When writing
  `THIRD_PARTY_NOTICES.md` (2026-10-16) two more turned up that this ADR
  doesn't resolve:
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
`packages/textpipe/pyproject.toml`
