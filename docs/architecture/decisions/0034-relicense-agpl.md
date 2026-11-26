# 34. Relicense to AGPL-3.0-or-later

Date: 2026-11-27

## Status

Accepted. Supersedes the license half of ADR 26 (PolyForm Noncommercial);
the "drop PyMuPDF" half of ADR 26 stands.

## Context

Kotoba is going public. The owner wants real open source (an OSI-approved
license, which PolyForm Noncommercial is not) while stopping anyone from
shipping a closed, paid fork. Copyleft does that: anyone who redistributes
Kotoba, or runs a modified version as a network service, must publish their
source under the same terms. Selling copies stays allowed, but the buyer
gets the source and the same freedoms, so a closed commercial fork is not
possible.

## Decision

- **Kotoba is licensed under AGPL-3.0-or-later** (SPDX
  `AGPL-3.0-or-later`). `LICENSE` is the verbatim GNU AGPL v3 text, with no
  copyright header inside; the copyright notice ("Copyright (C) 2026 gurb
  and contributors") is in the README. Contributions are accepted under the
  same license (`CONTRIBUTING.md`).
- **ADR 26's license choice is superseded.** Its other decision stands:
  pypdfium2 + `epub_reader.py` stay; there is no reason to switch back.
  PyMuPDF and EbookLib (both AGPL) would now be license-compatible, but
  `pymupdf-layout` is proprietary, and the replacements are faster and
  lighter. `scripts/check-publishable.sh` keeps blocking all of them, with
  messages reworded to match: pymupdf-layout is proprietary, the rest are
  kept out so dependencies don't churn back.
- **Dependency compatibility** (checked against `THIRD_PARTY_NOTICES.md`):
  MIT, BSD-2/3-Clause, Apache-2.0 (compatible with GPLv3/AGPLv3, though not
  with GPLv2), PSF-2.0, MPL-2.0, LGPL-2.1(-or-later), Unicode-3.0, zlib,
  libpng, IJG, FreeType License, MIT-CMU and the GPL-3.0-or-later eSpeak NG
  and GPL-2.0-or-later/LGPL FFmpeg (both run as separate programs) are all
  compatible with AGPLv3. Nothing in the table is incompatible. Two items
  to note, neither a blocker: the NLTK `punkt_tab` data has no stated
  license (downloaded at run time, not redistributed by Kotoba), and
  pypdfium2's CC-BY-4.0 docs/data are not code Kotoba links against.

## Consequences

- Kotoba can be called open source. Third-party code in the tree may stay
  under any license in the compatibility list above; new dependencies must
  be AGPLv3-compatible (no GPL-2.0-only, no proprietary).
- Forks that distribute Kotoba or host it as a service must offer their
  source under the AGPL. Someone who only runs the unmodified desktop app
  on their own machine owes nothing.
- Package metadata (`package.json`, PKGBUILD) says `AGPL-3.0-or-later`.
- Because the contributors keep their copyright, a later relicense needs
  their agreement.

## Source

Owner's decision, 2026-11-27, ahead of the public release (ADR 27).
