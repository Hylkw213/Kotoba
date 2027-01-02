"""Classify layout boxes and strip running headers/footers & page numbers.

Per the plan:
- drop: page-header, page-footer, picture, formula
- skippable (user-toggleable, not dropped): caption, footnote, table
- speak: title, section-header, text, list-item

On top of the layout model's own classification we run a repeated
first/last-line hashing heuristic across pages (digits and roman numerals
stripped before hashing) to catch running headers/footers that the layout
model mis-classified as plain "text", and drop lines that are only page
numbers (``12``, ``Page 12``, ``12 of 340``, roman numerals).
"""

from __future__ import annotations

import re
from collections import Counter

from .extract import Box, Page, RawDocument, modal_font_size
from .structure import _names_a_chapter, _title_matches_box
from .text_reader import _numbered_heading

DROP_CLASSES = {"page-header", "page-footer", "picture", "formula"}
# "metadata" is the EPUB-only front-matter kind (copyright-page,
# dedication, ... -- see epub.py's _METADATA_EPUB_TYPES) plus the PDF
# path's own page-0 author/affiliation/copyright reclassification (see
# mark_page0_front_matter, which currently sets role explicitly rather
# than relying on this set -- included here mainly so EPUB metadata boxes,
# which get no such follow-up pass, land skippable via base_role alone).
SKIPPABLE_CLASSES = {"caption", "footnote", "table", "metadata", "reference"}
# "image" boxes (set at extraction time by epub.py/pdf_heuristic.py -- see
# pdf_heuristic.py's `_attach_image`/epub.py's `_walk_element` -- only
# when real image bytes were actually resolved) are always skippable
# (role="skippable" via base_role below), but pipeline._should_skip_chunks
# additionally excludes them from chunk-building UNCONDITIONALLY -- unlike
# every kind in SKIPPABLE_CLASSES above, they're never gated by a
# skip_* toggle. Kept as a separate set (rather than folded into
# SKIPPABLE_CLASSES) so that distinction is visible at a glance here too.
IMAGE_CLASSES = {"image"}
# A code listing (Markdown): shown, but like an image never spoken.
CODE_CLASSES = {"code"}
# "credit" (photo credit lines, epub.py's mark_credit_boxes): skippable and
# chunked like a caption, but gated by the global skip_credits app setting
# (api/web, not a per-document toggle) rather than a PipelineOptions field.
CREDIT_CLASSES = {"credit"}
HEADING_CLASSES = {"title", "section-header"}
SPEAK_CLASSES = {"title", "section-header", "text", "list-item"}

_ROMAN_RE = re.compile(r"^[ivxlcdm]+$", re.IGNORECASE)
_DIGITS_RE = re.compile(r"\d+")
# "Chapter 3   41", "41  Chapter 3"
_NUMBER_AND_PAGE_RE = re.compile(r"\d.*\s\d+$|^\d+\s.*\d")
_BARE_NUMBER_RE = re.compile(r"^\d{1,4}$")
_DAY_RE = re.compile(r"^(?:day|week|unit)\s+\d{1,3}\b", re.IGNORECASE)

_PAGE_NUM_RES = [
    re.compile(r"^\d+$"),
    re.compile(r"^[ivxlcdm]+$", re.IGNORECASE),
    re.compile(r"^page\s+\d+$", re.IGNORECASE),
    re.compile(r"^(?:page\s+)?\d+\s*(?:of|/)\s*\d+$", re.IGNORECASE),
    re.compile(r"^-\s*\d+\s*-$"),
]

# Page-0 front-matter heuristics (see mark_page0_front_matter below): an
# academic-paper title page typically carries an author/affiliation/email
# block and sometimes a copyright/permission boilerplate footnote, both of
# which the PDF backend classifies as plain "text" boxes (not "footnote") --
# see packages/textpipe's PROGRESS notes / CLAUDE.md front-matter
# investigation. Scoped tightly to page 0, before an actual "Abstract"
# heading, so it can't misfire on documents that don't have one (novels,
# outlines -- see test_layout.py).
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[A-Za-z]{2,}")
_URL_RE = re.compile(r"https?://\S+|www\.\S+")
_ABSTRACT_HEADING_RE = re.compile(r"^abstract:?$", re.IGNORECASE)
_COPYRIGHT_BOILERPLATE_RES = [
    re.compile(r"hereby grants permission", re.IGNORECASE),
    re.compile(r"all rights reserved", re.IGNORECASE),
]

# Boxes considered for the header/footer band heuristic (fraction of page height)
_BAND_FRACTION = 0.15
_REPEAT_THRESHOLD = 0.30


def base_role(boxclass: str) -> str:
    if boxclass in DROP_CLASSES:
        return "drop"
    if boxclass in SKIPPABLE_CLASSES | IMAGE_CLASSES | CODE_CLASSES | CREDIT_CLASSES:
        return "skippable"
    return "speak"


def is_page_number_line(text: str) -> bool:
    t = text.strip()
    if not t:
        return False
    return any(rx.match(t) for rx in _PAGE_NUM_RES)


def is_chapter_heading(
    text: str, size: float | None, body: float, times: int, page_number: bool = False
) -> bool:
    """Is this line a chapter's heading, though it looks like a running head
    or a page number? "Chapter 1" and "Chapter 2" differ only in their number,
    as running heads do, but each is there once in this size (``times``) and
    in bigger type. ``page_number``: its number goes up with the pages."""
    text = text.strip()
    if times > 1 or not size or not body:
        return False
    if page_number and _NUMBER_AND_PAGE_RE.search(text):
        return False
    if is_page_number_line(text):
        # "III" in big capitals and a big "3" are chapters, "iii" is the page's
        chapter = (text.isupper() and _ROMAN_RE.match(text)) or (_BARE_NUMBER_RE.match(text) and not page_number)
        return size >= 1.5 * body and bool(chapter)
    if size >= 1.5 * body:
        return True
    return size >= 1.15 * body and (
        _names_a_chapter(text)
        or _numbered_heading(text) is not None
        or bool(_DAY_RE.match(text))
        # a diary's "Monday 7 March"
        or (bool(_DIGITS_RE.search(text)) and not page_number)
    )


def _normalize_for_hash(text: str) -> str:
    t = _DIGITS_RE.sub("#", text.strip().lower())
    tokens = [
        "#" if _ROMAN_RE.match(tok.strip(".,")) else tok for tok in t.split()
    ]
    return " ".join(tokens)


def _band_candidates(page: Page) -> tuple[Box | None, Box | None]:
    """Return (top_candidate, bottom_candidate): short, single/few-line boxes
    sitting in the top/bottom band of the page, among boxes not already
    dropped and not tables/pictures."""
    band_top = page.height * _BAND_FRACTION
    band_bottom = page.height * (1 - _BAND_FRACTION)
    top_candidate = None
    bottom_candidate = None
    for box in page.boxes:
        if box.role == "drop":
            continue
        text = box.raw_text.strip()
        if not text or len(text) > 80 or len(box.lines) > 2:
            continue
        y0, y1 = box.bbox[1], box.bbox[3]
        if y0 <= band_top:
            if top_candidate is None or y0 < top_candidate.bbox[1]:
                top_candidate = box
        if y1 >= band_bottom:
            if bottom_candidate is None or y1 > bottom_candidate.bbox[3]:
                bottom_candidate = box
    return top_candidate, bottom_candidate


def _text_and_size(box: Box) -> tuple[str, int]:
    """A small "Chapter 1" over the chapter's other pages isn't its heading."""
    return box.raw_text, round(box.max_fontsize or 0)


def strip_running_headers_footers(raw: RawDocument) -> None:
    """Mutates raw in place: marks repeated header/footer band boxes as dropped."""
    n_pages = len(raw.pages)
    if n_pages < 3:
        return
    body = modal_font_size(raw)
    top_texts: Counter[tuple] = Counter()
    top_hashes: Counter[str] = Counter()
    bottom_hashes: Counter[str] = Counter()
    per_page: list[tuple[Box | None, Box | None]] = []
    for page in raw.pages:
        top, bottom = _band_candidates(page)
        per_page.append((top, bottom))
        if top is not None:
            top_texts[_text_and_size(top)] += 1
            top_hashes[_normalize_for_hash(top.raw_text)] += 1
        if bottom is not None:
            bottom_hashes[_normalize_for_hash(bottom.raw_text)] += 1

    top_repeated = {
        h for h, c in top_hashes.items() if h and c > 1 and c / n_pages > _REPEAT_THRESHOLD
    }
    bottom_repeated = {
        h for h, c in bottom_hashes.items() if h and c > 1 and c / n_pages > _REPEAT_THRESHOLD
    }

    for page, (top, bottom) in zip(raw.pages, per_page):
        if (
            top is not None
            and _normalize_for_hash(top.raw_text) in top_repeated
            and not (
                top.boxclass in HEADING_CLASSES
                and not page.full_ocred  # its type size is a guess
                and is_chapter_heading(top.raw_text, top.max_fontsize, body, top_texts[_text_and_size(top)])
            )
        ):
            top.role = "drop"
            top.drop_reason = "running-header"
        if bottom is not None and _normalize_for_hash(bottom.raw_text) in bottom_repeated:
            bottom.role = "drop"
            bottom.drop_reason = "running-footer"


def _has_neighbour(box: Box, page: Page) -> bool:
    """Is there something beside this box? Then a big number is a step or a
    figure in a diagram, not a chapter."""
    middle = (box.bbox[1] + box.bbox[3]) / 2
    return any(
        other is not box and other.role != "drop" and other.bbox[1] <= middle <= other.bbox[3] for other in page.boxes
    )


def _demote_lone_numbers(raw: RawDocument) -> None:
    """A big "42" over "countries took part" is text. A chapter's number stands
    at the top of a page, or is one of a row."""
    found = [
        (int(text), box, page)
        for page in raw.pages
        if not page.full_ocred
        for box in page.boxes
        if box.role != "drop" and box.boxclass in HEADING_CLASSES and _BARE_NUMBER_RE.match(text := box.raw_text.strip())
    ]
    numbers = {n for n, _, _ in found}
    for n, box, page in found:
        if box.bbox[1] > page.height * 0.2 and not numbers & {n - 1, n + 1}:
            box.boxclass = "text"


def strip_page_number_lines(box: Box) -> None:
    """Remove lines that are only page numbers from a box's lines, in place."""
    box.lines = [l for l in box.lines if not is_page_number_line(l.text)]


def _is_copyright_boilerplate(text: str) -> bool:
    return any(rx.search(text) for rx in _COPYRIGHT_BOILERPLATE_RES)


def _is_author_affiliation_block(text: str) -> bool:
    """True for a "text"-classed box that reads like an author/affiliation
    list rather than body prose: it contains at least one email address or
    bare URL. (A percentage-of-tokens threshold was considered but doesn't
    actually clear a 30% bar for boxes that mix several authors' names with
    just one email each -- e.g. samples/paper.pdf's four-author byline box
    is ~20% email tokens -- so "contains at least one" is used instead,
    scoped tightly to page 0 before the Abstract heading where this box
    class of content can appear.)"""
    return bool(_EMAIL_RE.search(text) or _URL_RE.search(text))


def mark_page0_front_matter(raw: RawDocument) -> None:
    """Mutates raw in place: on page 0 only, and only up to (not including)
    a heading box whose text is exactly "Abstract" -- if no such heading
    exists on page 0 (nearly every document that isn't an academic paper),
    this is a no-op. Within that window:

    - a "text" box that reads like a copyright/permission boilerplate
      notice, and a "text" box that reads like an author/affiliation/email
      byline, are both reclassified as ``boxclass="metadata"`` and marked
      skippable. Neither is a footnote (the copyright box used to be
      misclassified as one); "metadata" is its own kind, folded under the
      same skip_footnotes toggle as footnotes on the API side (see
      `apps/api/app/services/scheduler.py::_is_skipped`) since it's the
      same "front-matter cruft a listener doesn't need read aloud" bucket.

    Must run after ``classify()`` (needs ``box.role`` to skip already-
    dropped boxes) and before draft-block assembly.
    """
    if not raw.pages:
        return
    page = raw.pages[0]
    abstract_index: int | None = None
    for bi, box in enumerate(page.boxes):
        if box.role == "drop":
            continue
        if box.boxclass in ("title", "section-header") and _ABSTRACT_HEADING_RE.match(
            box.raw_text.strip()
        ):
            abstract_index = bi
            break
    if abstract_index is None:
        return

    for bi, box in enumerate(page.boxes[:abstract_index]):
        if box.role != "speak" or box.boxclass != "text":
            continue
        text = box.raw_text.strip()
        if not text:
            continue
        if _is_copyright_boilerplate(text) or _is_author_affiliation_block(text):
            box.boxclass = "metadata"
            box.role = "skippable"



# --------------------------------------------------------------------------
# EPUB front-matter heuristic classification
# --------------------------------------------------------------------------
#
# epub.py's epub:type path (_METADATA_EPUB_TYPES) only catches front matter
# on EPUBs that actually mark it up semantically. Plenty of real-world
# commercial EPUBs (observed live: a 40-spine-doc "Harry Potter and the
# Goblet of Fire" export with no epub:type anywhere) put front matter
# (title page, byline, dedication, copyright/legal boilerplate) in plain
# <p> tags in a spine doc before the first real chapter, which without this
# pass is read aloud as ordinary body text. This is a content-based
# heuristic scoped to a strict positional window (see
# _epub_front_matter_window) so it can never misfire on real chapter prose:
# a copyright-flavored sentence appearing *inside* chapter 1 is left alone.
_EPUB_FRONTMATTER_RE = re.compile(
    r"©|copyright|all rights reserved|isbn|library of congress|cataloging|"
    r"printed in|first (american |uk )?edition|published by|publisher|"
    r"imprint|trademark|reproduced|retrieval system|"
    r"without (the )?(prior )?written permission|catalog card number|"
    r"edition,? \d{4}|www\.|\.com",
    re.IGNORECASE,
)
_EPUB_FRONTMATTER_PREFIX_RE = re.compile(
    r"^(sequel to:|summary:|cover|jacket (design|illustration)|"
    r"illustrations? by|translated by|edited by|design(ed)? by)",
    re.IGNORECASE,
)
# A printing-number/impression line ("40 39 38 37 ... 08 09 10 11 12"):
# nothing but digits, whitespace and light punctuation, at least one digit.
_PRINTING_NUMBER_RE = re.compile(r"^[\d\s.,/-]+$")

# Max chars for the short byline/dedication rule ("by", "J. K. Rowling",
# "To Peter Rowling,") and the max window size (total boxes strictly before
# the front-matter/chapter-1 boundary) it's gated behind, so a real, longer
# preface's many short-ish paragraphs don't all get swept up by accident.
_SHORT_LINE_MAX_CHARS = 60
_WINDOW_MAX_BLOCKS_FOR_SHORT_LINE = 40
_TERMINAL_SENTENCE_PUNCT = ".!?"

_QUOTE_STRIP_CHARS = "'\"“”‘’"


def _normalize_loose(s: str) -> str:
    s = s.strip().strip(_QUOTE_STRIP_CHARS).strip()
    s = re.sub(r"\s+", " ", s)
    return s.rstrip(".,;: ").lower()


def _matches_doc_title(text: str, meta_title: str) -> bool:
    meta_title = (meta_title or "").strip()
    if not meta_title:
        return False
    return _normalize_loose(text) == _normalize_loose(meta_title)


def _is_short_byline_or_dedication(text: str, window_size: int) -> bool:
    if window_size > _WINDOW_MAX_BLOCKS_FOR_SHORT_LINE:
        return False
    stripped = text.strip()
    if not stripped or len(stripped) > _SHORT_LINE_MAX_CHARS:
        return False
    return stripped[-1] not in _TERMINAL_SENTENCE_PUNCT


def _is_epub_front_matter_metadata(text: str, window_size: int) -> bool:
    """True if a "text"/"list-item" box's text, already known to sit inside
    the front-matter window, reads like skippable front-matter cruft
    (copyright/publishing boilerplate, a printing-number line, or a short
    byline/dedication line) rather than real prose. Long prose (>=200
    chars) that doesn't match the regex/prefix families falls through to
    False here since it can never satisfy the short-line length cap either
    -- a real preface survives as speakable "text"."""
    if _EPUB_FRONTMATTER_RE.search(text):
        return True
    if _EPUB_FRONTMATTER_PREFIX_RE.match(text):
        return True
    if _PRINTING_NUMBER_RE.match(text) and any(c.isdigit() for c in text):
        return True
    return _is_short_byline_or_dedication(text, window_size)


def _epub_toc_level1_start_page(raw: RawDocument) -> int | None:
    """1-based spine-document index of the earliest level-1 TOC entry, or
    None if the EPUB's TOC carries no level-1 entry at all (including no
    TOC whatsoever) -- in which case the caller falls back to the first
    h1/h2 heading box as the front-matter boundary."""
    pages = [page for level, _title, page in raw.toc if level == 1]
    return min(pages) if pages else None


def _epub_front_matter_window(raw: RawDocument) -> list[Box]:
    """Boxes strictly before the front-matter/first-chapter boundary, in
    reading order. With a TOC: searches for a box whose text matches the first
    level-1 TOC entry's title (trying title-matching-box logic, reusing
    structure._title_matches_box). Searches from the start of the document
    through the TOC page + 1 (so a heading in the next file after the TOC
    anchor is found). If no matching box is found, falls back to the current
    page rule: every box on every spine doc before the one the first level-1
    TOC entry starts on. Without a TOC: every box before the first h1/h2
    heading box in the whole document, including earlier boxes on that same
    heading's own page. Returns [] if there's no TOC and no heading anywhere
    -- no safe boundary to bound the window by, so nothing is reclassified."""
    toc_page = _epub_toc_level1_start_page(raw)

    if toc_page is not None:
        # Try to find a box matching the first level-1 TOC entry's title
        first_level1_title = None
        for level, title, _ in raw.toc:
            if level == 1:
                first_level1_title = title
                break

        if first_level1_title:
            # Search from start through the TOC page + 1
            boundary_page_number = min(toc_page, len(raw.pages) - 1)  # 0-based
            search_end_page = boundary_page_number + 1
            window: list[Box] = []

            for page in raw.pages:
                if page.page_number > search_end_page:
                    break
                for box in page.boxes:
                    # Check if this box matches the title
                    if _title_matches_box(box.raw_text, first_level1_title):
                        # Found the boundary; return window as all boxes before this one
                        return window
                    window.append(box)
            # No matching box found; fall back to page rule
            window = []
            for page in raw.pages:
                if page.page_number >= toc_page - 1:  # 0-based; excluded
                    break
                window.extend(page.boxes)
            return window

        # No first-level title found in TOC; use page rule
        boundary_page_number = toc_page - 1  # 0-based; excluded
        window = []
        for page in raw.pages:
            if page.page_number >= boundary_page_number:
                break
            window.extend(page.boxes)
        return window

    window = []
    for page in raw.pages:
        boundary_found = False
        for box in page.boxes:
            if box.boxclass in ("title", "section-header") and box.header_level in (1, 2):
                boundary_found = True
                break
            window.append(box)
        if boundary_found:
            return window
    return []  # no heading anywhere -- no safe boundary


def mark_epub_front_matter(raw: RawDocument) -> None:
    """Mutates raw in place: reclassify plain "text"/"list-item" boxes in
    the front-matter window (see _epub_front_matter_window) as
    boxclass="metadata"/role="skippable" when they read like front-matter
    cruft (_is_epub_front_matter_metadata), except the very first box in
    the window, which is promoted to boxclass="title"/role="speak" (spoken
    once, not skipped) instead when its text matches the OPF title
    (_matches_doc_title) -- otherwise it's evaluated by the normal rule
    like any other box. Boxes after the window (including everything in
    chapter 1 itself) are never touched, so a matching line that happens to
    appear in real chapter prose is left alone. epub:type-tagged sections
    (epub.py's own _METADATA_EPUB_TYPES path) are untouched by this pass
    -- they're already "metadata" before this runs, and this function only
    ever looks at "text"/"list-item" boxes.
    """
    window = _epub_front_matter_window(raw)
    if not window:
        return

    window_size = len(window)
    first_box = window[0]
    meta_title = (raw.metadata or {}).get("title", "")

    for box in window:
        if box.boxclass not in ("text", "list-item"):
            continue
        text = box.raw_text.strip()
        if not text:
            continue

        if box is first_box and box.boxclass == "text" and _matches_doc_title(text, meta_title):
            box.boxclass = "title"
            box.role = "speak"
            continue

        if _is_epub_front_matter_metadata(text, window_size):
            box.boxclass = "metadata"
            box.role = "skippable"


# --------------------------------------------------------------------------
# Reference lists
# --------------------------------------------------------------------------

_REFERENCE_TITLES = frozenset(
    title
    for titles in (
        "references|reference list|list of references|references cited|references and notes|"
        "bibliography|select bibliography|selected bibliography|works cited|literature|literature cited",
        "referenties|literatuur|literatuurlijst|bibliografie|bronvermelding|geraadpleegde literatuur",  # nl
        "literatur|literaturverzeichnis|quellenverzeichnis|bibliographie|bibliografie|referenzen",  # de
        "références|références bibliographiques|bibliographie|ouvrages cités",  # fr
        "referencias|referencias bibliográficas|bibliografía|obras citadas",  # es
        "referências|referências bibliográficas|bibliografia|obras citadas",  # pt
        "riferimenti|riferimenti bibliografici|bibliografia|opere citate",  # it
        "referenser|källförteckning|litteraturförteckning|litteratur|litteraturliste|referencer|referanser",  # sv, da, no
        "literatura|literatura cytowana|seznam literatury",  # pl, cs
        "литература|список литературы|библиография",  # ru
        "参考文献|引用文献|参考資料|參考文獻",  # ja, zh
    )
    for title in titles.split("|")
)
# "7. References", "VII. REFERENCES", "A) Bibliography"
_HEADING_NUMBER_RE = re.compile(r"^(?:\d+(?:\.\d+)*|[ivxlc]+|[a-z])[.):]?\s+", re.IGNORECASE)
_HEADING_CLASSES = {"title", "section-header"}

# What a reference has and running text seldom does: a label at the start,
# a year, or where it was published.
_REFERENCE_LABEL_RE = re.compile(r"^\s*(?:\[[\w+.,\- ]{1,20}\]|\(\d{1,3}\)|\d{1,3}[.)]\s)")
_REFERENCE_DETAIL_RE = re.compile(
    r"(?<!\d)(?:1[5-9]|20)\d\d(?!\d)|\bet al\b|\bpp?\.\s*\d|\bvol\.|\bno\.\s*\d|\bdoi\b|arxiv|https?://|"
    r"\b(?:eds?|ed|hrsg|trans)\.|\b(?:university )?press\b|\bproceedings\b|\bjournal\b|\bn\.d\.",
    re.IGNORECASE,
)
# A block longer than this with no label is a paragraph that mentions a year.
_MAX_UNLABELLED_REFERENCE_CHARS = 600
# So many blocks in a row that aren't references end the list, even when the
# heading of what follows wasn't recognized as one.
_MAX_REFERENCE_GAP = 2


def _is_reference_heading(box: Box) -> bool:
    """By its words alone: at the top of a page the heading can come out as
    a running header, and in a paper as plain text."""
    text = re.sub(r"\s+", " ", box.raw_text).strip()
    if not text or len(text) > 60:
        return False
    text = text.rstrip(".:").lower()
    return text in _REFERENCE_TITLES or _HEADING_NUMBER_RE.sub("", text) in _REFERENCE_TITLES


def _looks_like_reference(box: Box) -> bool:
    text = box.raw_text.strip()
    if _REFERENCE_LABEL_RE.match(text):
        return True
    return len(text) <= _MAX_UNLABELLED_REFERENCE_CHARS and bool(_REFERENCE_DETAIL_RE.search(text))


def _mark_reference_section(boxes: list[Box], is_epub: bool, level: int) -> None:
    """`boxes` is everything after the heading, to the end of the document."""
    section: list[Box] = []
    last = gap = entries = 0  # `last`: how much of `section` is the list
    for box in boxes:
        if box.role == "drop":
            continue
        if box.boxclass in _HEADING_CLASSES:
            # A book's bibliography can have parts ("Primary sources") under
            # it. A PDF's heading levels are guesses, so there any heading
            # ends the list: better to read too much than to lose an appendix.
            if is_epub and level and box.header_level > level:
                continue
            break
        if box.role != "speak":
            continue
        section.append(box)
        if _looks_like_reference(box):
            entries += 1
            last, gap = len(section), 0
        else:
            gap += 1
            if gap > _MAX_REFERENCE_GAP:
                break
    labelled = [i for i, box in enumerate(section) if _REFERENCE_LABEL_RE.match(box.raw_text)]
    if len(labelled) > 1 and labelled[0] <= 1 and len(labelled) * 2 > labelled[-1] + 1:
        # A numbered list ends at its last number: what follows may mention
        # years and journals too ("About the authors").
        last = labelled[-1] + 1
        entries = len(labelled)
    # Mostly references, or it is a chapter that happens to be called
    # "Literature".
    if entries * 2 <= last:
        return
    for box in section[:last]:
        box.boxclass = "reference"
        box.role = "skippable"


def mark_references(raw: RawDocument, is_epub: bool) -> None:
    """Mutates raw in place: the entries of every reference list become
    boxclass="reference", role="skippable". The heading above them stays."""
    boxes = [box for page in raw.pages for box in page.boxes]
    for i, box in enumerate(boxes):
        if box.boxclass in ("image", "table", "reference") or not _is_reference_heading(box):
            continue
        _mark_reference_section(boxes[i + 1 :], is_epub, box.header_level)


def classify(raw: RawDocument) -> None:
    """Full layout classification pass, mutating raw.pages[*].boxes[*].role.

    1. base classification from boxclass
    2. running header/footer band heuristic
    3. drop lines that are pure page numbers from remaining boxes; if that
       empties a box, drop the whole box.
    4. page-0 front-matter heuristic (author/affiliation/email byline,
       copyright/permission footnote) -- see mark_page0_front_matter.
    5. reference lists -- see mark_references (EPUB too).

    Steps 2-4 are all position/page-geometry heuristics that exist to
    correct for things a real PDF layout model gets wrong (running
    headers repeating in a page-edge band, bare page numbers, an academic
    title page's byline/copyright block misclassified as body text).
    ``epub.py`` already classifies every box correctly from HTML semantics
    (dummy bbox geometry, one flattened line per box, no page numbers to
    strip), so for ``format == "epub"`` documents step 1 (kind-based
    base_role, e.g. flagging "footnote"/"metadata" boxes skippable) runs,
    followed by ``mark_epub_front_matter`` -- a content heuristic (not a
    geometry one, EPUB has no real page geometry) that catches front
    matter with no ``epub:type`` semantics at all -- instead of steps 2-4,
    which are meaningless for EPUB's synthetic per-spine-doc pages.
    """
    for page in raw.pages:
        for box in page.boxes:
            box.role = base_role(box.boxclass)

    if (raw.metadata or {}).get("format") == "epub":
        mark_epub_front_matter(raw)
        mark_references(raw, is_epub=True)
        return

    strip_running_headers_footers(raw)

    _demote_lone_numbers(raw)

    body = modal_font_size(raw)
    for page in raw.pages:
        for box in page.boxes:
            if box.role == "drop":
                continue
            # An image box legitimately has no text of its own -- it must
            # not be dropped as "empty". (The old PyMuPDF backend, with
            # tesseract installed, OCR'd the figure region and left text
            # lines in the box, which used to hide this; without tesseract
            # every figure silently vanished from the document.)
            if box.boxclass in IMAGE_CLASSES:
                continue
            if not (  # a chapter that is only called "III" or "3"
                box.boxclass in (*HEADING_CLASSES, "text")
                and not page.full_ocred
                and not (_BARE_NUMBER_RE.match(box.raw_text.strip()) and _has_neighbour(box, page))
                and is_chapter_heading(box.raw_text, box.max_fontsize, body, 1)
            ):
                strip_page_number_lines(box)
            if not box.raw_text.strip():
                box.role = "drop"
                box.drop_reason = box.drop_reason or "empty-after-page-number-strip"

    mark_page0_front_matter(raw)
    mark_references(raw, is_epub=False)
