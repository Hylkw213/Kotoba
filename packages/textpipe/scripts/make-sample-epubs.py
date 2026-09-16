#!/usr/bin/env python3
"""Generate the EPUB test fixtures under samples/.

Deterministic (fixed identifier/dates, no random UUIDs) and dependency-light
-- ``ebooklib`` (same package textpipe depends on for parsing) and
``Pillow`` (textpipe's own image-downscaling dependency, see images.py --
used here to draw ``outline-images.epub``'s two generated PNGs). Run via::

    uv run --python 3.12 python3 \\
        packages/textpipe/scripts/make-sample-epubs.py

Produces:

- ``samples/outline.epub`` -- same story text as ``samples/outline.pdf``
  (see that PDF's golden fixture, packages/textpipe/tests/golden/
  outline.pdf/text.json, which this script's chapter paragraphs are
  copied from verbatim so both samples exercise textpipe's
  normalize.py/clean.py on identical prose), plus EPUB-only structural
  content the PDF sample doesn't have: a copyright-page front-matter
  section, a figure/figcaption, a footnote aside, and a small table. Has
  a nav TOC (tier-1 chapter detection).
- ``samples/outline-notoc.epub`` -- byte-identical content, but with an
  empty nav TOC, to exercise structure.py's tier-2 heading-box chapter
  detection fallback on EPUB input.
- ``samples/outline-plain.epub`` -- regression fixture for a real-world
  problem observed live (a commercial "Harry Potter and the Goblet of
  Fire" EPUB export with 40 spine docs and no ``epub:type`` semantics
  anywhere): front matter as plain ``<p>`` lines only (title/byline/
  illustrator/imprint/dedication/copyright-and-legal-boilerplate/ISBN/
  "Sequel to:"/"Summary:"/a printing-number line/edition line, plus one
  genuine long preface paragraph that must survive as speakable text),
  followed by the same three chapters as ``outline.epub``. Has a nav TOC
  (so ``layout.mark_epub_front_matter``'s TOC-page-boundary branch is the
  one exercised, not its no-TOC/heading-boundary fallback -- that fallback
  is covered by an in-memory fixture in tests/test_epub.py instead).
- ``samples/outline-images.epub`` -- same three chapters as
  ``outline.epub``, but with two REAL, manifest-registered images (unlike
  ``outline.epub``'s own `<figure>`, whose `<img src="cover-placeholder.
  png">` is never added as a manifest item and so never resolves -- a
  deliberate "dangling reference" regression case, left as-is): chapter 1
  gets a `<figure><img>+<figcaption>`, chapter 2 gets a second, distinct
  image (different bytes, to prove no accidental dedup) directly followed
  by a plain `<p class="caption">`. Exercises epub.py's manifest-backed
  image extraction end to end (`textpipe.pipeline._finalize_images`
  hashing/writing).

Note on "deterministic": the zip container's per-entry mtimes are stamped
by ebooklib's ``EpubWriter`` at write time (not something this script
controls), so re-running this script will not necessarily reproduce the
exact same bytes -- but every identifier, title, and piece of text content
is fixed, so the *extracted* text is 100% stable across regenerations
(which is what the golden tests actually pin).
"""

from __future__ import annotations

import io
from pathlib import Path

from ebooklib import epub
from PIL import Image, ImageDraw

SAMPLES_DIR = Path(__file__).resolve().parents[3] / "samples"

# Copied verbatim from packages/textpipe/tests/golden/outline.pdf/text.json
# so outline.epub exercises the same normalize.py/clean.py inputs
# (numbers, currency, percentages, abbreviations) as outline.pdf.
CHAPTER1_P1 = (
    "In the year 1999, Dr. Alvarez began cataloguing the old manuscripts left "
    "behind in the library's northern annex. It was, e.g., a task nobody else "
    "wanted, given that the budget for the whole project was only $12,345.67 "
    "and roughly 15% of the documents were already falling apart. She "
    "resolved to be self-aware about her own limits before starting the "
    "paragraph by paragraph review of every single folder."
)
CHAPTER1_P2 = (
    "By the third week, Dr. Alvarez had read 3rd shelf twice over. Mr. "
    "Grant, her assistant, kept insisting that St. Aldric's diary was the "
    "most important find, but she was not so sure."
)
CHAPTER2_P1 = (
    "The letter, dated to around 2005, described a journey across the "
    "mountains that took nearly 20% longer than expected. It cost the "
    "travelers $1,234.50 in supplies alone, a considerable sum in that "
    "period. Mrs. Hale, who had translated the letter, said it read like a "
    "well-known folk tale rather than a real account."
)
CHAPTER2_P2 = (
    "Later that spring, in 2006, a second letter arrived, apparently "
    "written by the same hand. It repeated several of the same claims, "
    "down to the exact $1,234.50 figure, which struck Mrs. Hale as "
    "suspicious rather than confirming."
)
CHAPTER3_P1 = (
    "When they finally returned in 2012, the whole town gathered to hear "
    "the story. Prof. Whitfield, ever the skeptic, asked for evidence, i.e. "
    "anything beyond hearsay. Dr. Alvarez smiled and produced the "
    "re-assembled pages of the diary, now numbering 42 in total."
)
CHAPTER3_P2 = (
    "It was, all things considered, a fitting end to a search that had "
    "cost the university nearly $9,999 and 10 years of careful, "
    "cross-referenced study."
)

FOOTNOTE_TEXT = (
    "Note: the annex's cataloguing ledger lists this letter as item 42-B; "
    "the original has since been lost, so only Mrs. Hale's translation "
    "survives."
)
FIGCAPTION_TEXT = "Fig. 1. The annex reading room, photographed before the 1999 cataloguing project began."
COPYRIGHT_TEXT = (
    "Copyright © 2024 Aldea Samples. All rights reserved. This work is "
    "entirely fictional and is distributed with this project solely as a "
    "license-free test fixture."
)

TITLE = "The Annex Diaries (sample outline EPUB)"

# --------------------------------------------------------------------------
# outline-plain.epub: plain-<p> front matter, no epub:type anywhere
# --------------------------------------------------------------------------

PLAIN_TITLE = "The Annex Diaries"

PLAIN_PREFACE = (
    "This edition begins with a short note from the archivists describing how "
    "these pages were found, sorted, and prepared for readers, offering context "
    "that later chapters build upon without repeating any of it here so that "
    "newcomers can follow along without difficulty."
)
PLAIN_SUMMARY = (
    "Summary: Fourteen-year-old wizard Elyra Voss returns to school for her "
    "fourth year only to find it hosting a dangerous inter-academy tournament, "
    "drawing rivals, old enemies, and a shadow from the past back into the "
    "open once more."
)

# Every line here mimics one category from the real-world EPUB this fixture
# regression-tests (see module docstring); every line except the first
# (title, promoted rather than dropped) and the preface (long prose that
# doesn't match any front-matter pattern, must stay speakable "text") is
# expected to land as boxclass="metadata"/skippable -- see
# tests/golden/outline-plain.epub/.
PLAIN_FRONT_MATTER_LINES = [
    f"'{PLAIN_TITLE}'",  # equal-ish to the OPF title -> promoted to "title"
    "by",  # short byline
    "Aldea Samples",  # short byline (author name)
    "Illustrations by Test Illustrator",  # "Illustrations? by" prefix
    "Aldea Press",  # short byline
    "An Imprint Of Aldea Press.",  # "imprint" regex
    "To the Archivists,",  # short dedication (trailing comma allowed)
    "In Memory of Old Libraries",  # short dedication
    "And to Future Readers,",  # short dedication
    "Who found these pages",  # short dedication
    PLAIN_PREFACE,  # long prose, no pattern match -> stays "text"
    "Text copyright © 2024 by Aldea Samples",  # "copyright"/"©"
    "All rights reserved. Published by Aldea Press.",  # "all rights reserved"/"published by"
    "ALDEA, ALDEA PRESS, and the ARCHIVE LOGO",  # short byline (no pattern match, but short+window-gated)
    "are trademarks and/or registered trademarks of Aldea Samples.",  # "trademark"
    (
        "No part of this publication may be reproduced, stored in a "
        "retrieval system, or transmitted without the prior written "
        "permission of the publisher."
    ),  # "reproduced"/"retrieval system"/"written permission"/"publisher"
    "Library of Congress Cataloging-in-Publication Data Available",  # "library of congress"/"cataloging"
    "Library of Congress catalog card number: 24-000000",  # "catalog card number"
    "ISBN 0-000-00000-0",  # "isbn"
    "Sequel to: The First Annex",  # "Sequel to:" prefix
    PLAIN_SUMMARY,  # "Summary:" prefix
    "40 39 38 37 36 35 34 33 05 06 07 08 09 10 11 12",  # printing-number line
    "Printed in the U.S.A. 55",  # "printed in"
    "First American edition, July 2024",  # "first (american |uk )?edition"
]


def _make_png(color: tuple[int, int, int], size: tuple[int, int] = (300, 200)) -> bytes:
    """A small, deterministic solid-color PNG with a centered rectangle (so
    it's visibly not just a blank swatch when screenshotted) -- good enough
    to exercise real image bytes through the manifest-resolution/hashing/
    downscaling path without shipping a binary fixture in the repo."""
    im = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(im)
    inset = (size[0] // 6, size[1] // 6)
    draw.rectangle(
        [inset[0], inset[1], size[0] - inset[0], size[1] - inset[1]],
        outline=(255, 255, 255),
        width=4,
    )
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


IMAGE1_ALT = "A dusty reading room"
IMAGE2_ALT = "A hand-drawn map of the mountain crossing"
IMAGE1_FIGCAPTION = "Fig. 1. The annex reading room, photographed before the 1999 cataloguing project began."
IMAGE2_CAPTION = "Fig. 2. Route of the 2005 mountain crossing, redrawn from the original letter."


def _css() -> epub.EpubItem:
    return epub.EpubItem(
        uid="style",
        file_name="style/main.css",
        media_type="text/css",
        content=b"body { font-family: serif; }",
    )


def _build_book(include_toc: bool) -> epub.EpubBook:
    book = epub.EpubBook()
    book.set_identifier("aldea-sample-outline-notoc" if not include_toc else "aldea-sample-outline")
    book.set_title(TITLE)
    book.set_language("en")
    book.add_author("Aldea Samples")
    book.add_metadata("DC", "date", "2024-01-01")

    style = _css()
    book.add_item(style)

    copyright_doc = epub.EpubHtml(
        uid="copyright", title="Copyright", file_name="copyright.xhtml", lang="en"
    )
    copyright_doc.content = (
        f'<section epub:type="copyright-page"><p>{COPYRIGHT_TEXT}</p></section>'
    )
    copyright_doc.add_item(style)

    chapter1 = epub.EpubHtml(
        uid="chapter1",
        title="Chapter One: The Discovery",
        file_name="chapter1.xhtml",
        lang="en",
    )
    chapter1.content = (
        "<h1>Chapter One: The Discovery</h1>\n"
        f"<p>{CHAPTER1_P1}</p>\n"
        f"<p>{CHAPTER1_P2}</p>\n"
        "<figure>"
        '<img src="cover-placeholder.png" alt="A dusty reading room"/>'
        f"<figcaption>{FIGCAPTION_TEXT}</figcaption>"
        "</figure>\n"
    )
    chapter1.add_item(style)

    chapter2 = epub.EpubHtml(
        uid="chapter2",
        title="Chapter Two: The Letter",
        file_name="chapter2.xhtml",
        lang="en",
    )
    chapter2.content = (
        "<h1>Chapter Two: The Letter</h1>\n"
        f"<p>{CHAPTER2_P1}</p>\n"
        f'<aside epub:type="footnote"><p>{FOOTNOTE_TEXT}</p></aside>\n'
        f"<p>{CHAPTER2_P2}</p>\n"
    )
    chapter2.add_item(style)

    chapter3 = epub.EpubHtml(
        uid="chapter3",
        title="Chapter Three: The Return",
        file_name="chapter3.xhtml",
        lang="en",
    )
    chapter3.content = (
        "<h1>Chapter Three: The Return</h1>\n"
        f"<p>{CHAPTER3_P1}</p>\n"
        f"<p>{CHAPTER3_P2}</p>\n"
        "<table>\n"
        "<tr><th>Year</th><th>Event</th></tr>\n"
        "<tr><td>1999</td><td>Cataloguing begins</td></tr>\n"
        "<tr><td>2012</td><td>Diary reassembled and returned</td></tr>\n"
        "</table>\n"
    )
    chapter3.add_item(style)

    for doc in (copyright_doc, chapter1, chapter2, chapter3):
        book.add_item(doc)

    if include_toc:
        book.toc = (
            epub.Link("chapter1.xhtml", "Chapter One: The Discovery", "chapter1"),
            epub.Link("chapter2.xhtml", "Chapter Two: The Letter", "chapter2"),
            epub.Link("chapter3.xhtml", "Chapter Three: The Return", "chapter3"),
        )
    else:
        book.toc = ()

    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    book.spine = ["nav", copyright_doc, chapter1, chapter2, chapter3]

    return book


def _build_plain_book() -> epub.EpubBook:
    """Same three chapters as outline.epub, but front matter is a single
    spine doc of plain ``<p>`` lines with no ``epub:type`` markup at all
    (PLAIN_FRONT_MATTER_LINES) -- exercises
    ``layout.mark_epub_front_matter``'s content heuristic rather than
    epub.py's ``_METADATA_EPUB_TYPES`` semantic path."""
    book = epub.EpubBook()
    book.set_identifier("aldea-sample-outline-plain")
    book.set_title(PLAIN_TITLE)
    book.set_language("en")
    book.add_author("Aldea Samples")
    book.add_metadata("DC", "date", "2024-01-01")

    style = _css()
    book.add_item(style)

    front_matter_doc = epub.EpubHtml(
        uid="frontmatter", title="Front Matter", file_name="frontmatter.xhtml", lang="en"
    )
    front_matter_doc.content = "\n".join(
        f"<p>{line}</p>" for line in PLAIN_FRONT_MATTER_LINES
    )
    front_matter_doc.add_item(style)

    chapter1 = epub.EpubHtml(
        uid="chapter1", title="Chapter One: The Discovery", file_name="chapter1.xhtml", lang="en"
    )
    chapter1.content = (
        "<h1>Chapter One: The Discovery</h1>\n"
        f"<p>{CHAPTER1_P1}</p>\n"
        f"<p>{CHAPTER1_P2}</p>\n"
    )
    chapter1.add_item(style)

    chapter2 = epub.EpubHtml(
        uid="chapter2", title="Chapter Two: The Letter", file_name="chapter2.xhtml", lang="en"
    )
    chapter2.content = (
        "<h1>Chapter Two: The Letter</h1>\n"
        f"<p>{CHAPTER2_P1}</p>\n"
        f"<p>{CHAPTER2_P2}</p>\n"
    )
    chapter2.add_item(style)

    chapter3 = epub.EpubHtml(
        uid="chapter3", title="Chapter Three: The Return", file_name="chapter3.xhtml", lang="en"
    )
    chapter3.content = (
        "<h1>Chapter Three: The Return</h1>\n"
        f"<p>{CHAPTER3_P1}</p>\n"
        f"<p>{CHAPTER3_P2}</p>\n"
    )
    chapter3.add_item(style)

    for doc in (front_matter_doc, chapter1, chapter2, chapter3):
        book.add_item(doc)

    book.toc = (
        epub.Link("chapter1.xhtml", "Chapter One: The Discovery", "chapter1"),
        epub.Link("chapter2.xhtml", "Chapter Two: The Letter", "chapter2"),
        epub.Link("chapter3.xhtml", "Chapter Three: The Return", "chapter3"),
    )

    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    book.spine = ["nav", front_matter_doc, chapter1, chapter2, chapter3]

    return book


def _build_calibre_book() -> epub.EpubBook:
    """Calibre-style EPUB: front matter and an empty anchor at the END of the
    first content file; the chapter heading + text start the second file. The
    nav TOC's first href is ``part0.xhtml#chapter_1`` (anchor at end of
    front-matter file). This tests the boundary-by-title-match path in
    layout._epub_front_matter_window."""
    book = epub.EpubBook()
    book.set_identifier("aldea-sample-outline-calibre")
    book.set_title(PLAIN_TITLE)  # Match the text in the first box for promotion
    book.set_language("en")
    book.add_author("Aldea Samples")
    book.add_metadata("DC", "date", "2024-01-01")

    style = _css()
    book.add_item(style)

    # Front-matter file with anchor at the end
    front_matter_doc = epub.EpubHtml(
        uid="frontmatter", title="Front Matter", file_name="part0.xhtml", lang="en"
    )
    front_matter_lines = [
        f"<p>{line}</p>" for line in [
            f"'{PLAIN_TITLE}'",  # title
            "by Aldea Samples",
            "Illustrations by Test Illustrator",
            "Text copyright © 2024 by Aldea Samples",
            "All rights reserved.",
        ]
    ]
    front_matter_doc.content = "\n".join(front_matter_lines) + '\n<div id="chapter_1"></div>'
    front_matter_doc.add_item(style)

    # Chapter 1 file (starts with heading)
    chapter1 = epub.EpubHtml(
        uid="chapter1",
        title="Chapter One: The Discovery",
        file_name="part1.xhtml",
        lang="en",
    )
    chapter1.content = (
        "<h1>Chapter One: The Discovery</h1>\n"
        f"<p>{CHAPTER1_P1}</p>\n"
        f"<p>{CHAPTER1_P2}</p>\n"
    )
    chapter1.add_item(style)

    # Chapter 2
    chapter2 = epub.EpubHtml(
        uid="chapter2", title="Chapter Two: The Letter", file_name="part2.xhtml", lang="en"
    )
    chapter2.content = (
        "<h1>Chapter Two: The Letter</h1>\n"
        f"<p>{CHAPTER2_P1}</p>\n"
        f"<p>{CHAPTER2_P2}</p>\n"
    )
    chapter2.add_item(style)

    # Chapter 3
    chapter3 = epub.EpubHtml(
        uid="chapter3", title="Chapter Three: The Return", file_name="part3.xhtml", lang="en"
    )
    chapter3.content = (
        "<h1>Chapter Three: The Return</h1>\n"
        f"<p>{CHAPTER3_P1}</p>\n"
        f"<p>{CHAPTER3_P2}</p>\n"
    )
    chapter3.add_item(style)

    for doc in (front_matter_doc, chapter1, chapter2, chapter3):
        book.add_item(doc)

    # TOC with anchor href
    book.toc = (
        epub.Link("part1.xhtml#chapter_1", "Chapter One: The Discovery", "chapter1"),
        epub.Link("part2.xhtml", "Chapter Two: The Letter", "chapter2"),
        epub.Link("part3.xhtml", "Chapter Three: The Return", "chapter3"),
    )

    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    book.spine = ["nav", front_matter_doc, chapter1, chapter2, chapter3]

    return book


def _build_images_book() -> epub.EpubBook:
    """Same three chapters as ``outline.epub``, but with two real,
    manifest-registered images -- see the module docstring's
    ``outline-images.epub`` bullet."""
    book = epub.EpubBook()
    book.set_identifier("aldea-sample-outline-images")
    book.set_title(TITLE)
    book.set_language("en")
    book.add_author("Aldea Samples")
    book.add_metadata("DC", "date", "2024-01-01")

    style = _css()
    book.add_item(style)

    img1 = epub.EpubItem(
        uid="img1",
        file_name="images/reading-room.png",
        media_type="image/png",
        content=_make_png((120, 90, 70)),
    )
    img2 = epub.EpubItem(
        uid="img2",
        file_name="images/mountain-map.png",
        media_type="image/png",
        content=_make_png((70, 100, 130), size=(240, 320)),
    )
    book.add_item(img1)
    book.add_item(img2)

    copyright_doc = epub.EpubHtml(
        uid="copyright", title="Copyright", file_name="copyright.xhtml", lang="en"
    )
    copyright_doc.content = (
        f'<section epub:type="copyright-page"><p>{COPYRIGHT_TEXT}</p></section>'
    )
    copyright_doc.add_item(style)

    chapter1 = epub.EpubHtml(
        uid="chapter1", title="Chapter One: The Discovery", file_name="chapter1.xhtml", lang="en"
    )
    chapter1.content = (
        "<h1>Chapter One: The Discovery</h1>\n"
        f"<p>{CHAPTER1_P1}</p>\n"
        f"<p>{CHAPTER1_P2}</p>\n"
        "<figure>"
        f'<img src="images/reading-room.png" alt="{IMAGE1_ALT}"/>'
        f"<figcaption>{IMAGE1_FIGCAPTION}</figcaption>"
        "</figure>\n"
    )
    chapter1.add_item(style)
    chapter1.add_item(img1)

    chapter2 = epub.EpubHtml(
        uid="chapter2", title="Chapter Two: The Letter", file_name="chapter2.xhtml", lang="en"
    )
    chapter2.content = (
        "<h1>Chapter Two: The Letter</h1>\n"
        f"<p>{CHAPTER2_P1}</p>\n"
        f'<img src="images/mountain-map.png" alt="{IMAGE2_ALT}"/>\n'
        f'<p class="caption">{IMAGE2_CAPTION}</p>\n'
        f"<p>{CHAPTER2_P2}</p>\n"
    )
    chapter2.add_item(style)
    chapter2.add_item(img2)

    chapter3 = epub.EpubHtml(
        uid="chapter3", title="Chapter Three: The Return", file_name="chapter3.xhtml", lang="en"
    )
    chapter3.content = (
        "<h1>Chapter Three: The Return</h1>\n"
        f"<p>{CHAPTER3_P1}</p>\n"
        f"<p>{CHAPTER3_P2}</p>\n"
    )
    chapter3.add_item(style)

    for doc in (copyright_doc, chapter1, chapter2, chapter3):
        book.add_item(doc)

    book.toc = (
        epub.Link("chapter1.xhtml", "Chapter One: The Discovery", "chapter1"),
        epub.Link("chapter2.xhtml", "Chapter Two: The Letter", "chapter2"),
        epub.Link("chapter3.xhtml", "Chapter Three: The Return", "chapter3"),
    )

    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    book.spine = ["nav", copyright_doc, chapter1, chapter2, chapter3]

    return book


def main() -> None:
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)

    with_toc = _build_book(include_toc=True)
    epub.write_epub(str(SAMPLES_DIR / "outline.epub"), with_toc)
    print(f"wrote {SAMPLES_DIR / 'outline.epub'}")

    without_toc = _build_book(include_toc=False)
    epub.write_epub(str(SAMPLES_DIR / "outline-notoc.epub"), without_toc)
    print(f"wrote {SAMPLES_DIR / 'outline-notoc.epub'}")

    plain = _build_plain_book()
    epub.write_epub(str(SAMPLES_DIR / "outline-plain.epub"), plain)
    print(f"wrote {SAMPLES_DIR / 'outline-plain.epub'}")

    calibre = _build_calibre_book()
    epub.write_epub(str(SAMPLES_DIR / "outline-calibre.epub"), calibre)
    print(f"wrote {SAMPLES_DIR / 'outline-calibre.epub'}")

    images_book = _build_images_book()
    epub.write_epub(str(SAMPLES_DIR / "outline-images.epub"), images_book)
    print(f"wrote {SAMPLES_DIR / 'outline-images.epub'}")


if __name__ == "__main__":
    main()
