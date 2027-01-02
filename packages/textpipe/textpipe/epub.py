"""EPUB front end: produce the same ``RawDocument`` tree ``extract.py``
builds from a PDF, so every downstream stage (``layout.classify``,
``structure.detect_chapters``, ``pipeline._build_draft_blocks``, cleaning,
normalization, sentence split, chunking) runs unchanged.

Parsing is via our own ``epub_reader`` (stdlib ``zipfile`` + lxml; it
replaced EbookLib, whose AGPL license is incompatible with Kotoba's) for
the container/OPF/spine/manifest/TOC and ``lxml.html`` for each content
document's markup (chosen
over ``lxml.etree`` because ``lxml.html.fromstring`` resolves the XHTML
default namespace away, so tags come back as plain ``"h1"``/``"p"``/...
and ``epub:type`` comes back as the literal attribute key ``"epub:type"``
-- no namespace-URI bookkeeping needed for what is otherwise a very
straightforward tree walk).

Coordinate-space fiction: EPUB has no page geometry at all, but every
downstream module (``layout.py``'s band heuristics, ``structure.py``'s
font-size clustering, ``modal_font_size``) expects ``Box.bbox``/
``max_fontsize`` to exist and behave sanely. Per spine document we emit
one dummy 1000x1000 ``Page`` and lay its boxes out as sequential,
non-overlapping, monotonically-increasing-``y`` dummy rectangles so
nothing downstream divides by zero or misbehaves on a zero-area box.
Every box gets exactly one ``Line`` with exactly one ``Span``
(``size=12.0``); heading boxes additionally set ``Box.max_fontsize`` to
24/20/16 (h1/h2/h3; h4-h6 fall back to the body default, 12.0) purely so
``structure.py``'s tier-3 font-size-clustering fallback has *something*
size-like to compare against if it's ever reached for an EPUB with no TOC
and no recognizable heading boxes -- in the tier-2 heading-box path
(the one actually exercised, since our heading boxes carry
``boxclass in ("title", "section-header")``) it's ``structure.py``'s own
``_indistinguishable_from_body`` bold-or-big-enough check that matters:
h1/h2/h3 already clear the 1.3x-modal-size bar on font size alone, but we
*also* mark them bold-equivalent by giving their span a ``font`` value
containing "bold" (``structure._is_bold`` checks the span's font *name*
string for "bold" -- there is no separate bold bit read anywhere in this
codebase; ``Span.flags`` is only ever tested for its bit-0 superscript
meaning, see ``extract.py``), so the heading-detection tier is robust even
on a document where the modal body size happens to be unusually large.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from lxml import etree  # pyright: ignore[reportAttributeAccessIssue] -- compiled, ships no types

from . import images as _images
from .ebook import AnyBook, open_book
from .emphasis import BOLD, Stylesheet, ranges, respace
from .epub_reader import (
    MAX_XML_BYTES,
    ManifestItem,
    TocEntry,
    parse_html_document,
    resolve_href,
)
from .generated_book import CODE_CLASS
from .extract import Box, Line, Page, RawDocument, Span
from .language import cjk_chapter, join_lines, one_line
from .metadata import epub_series

_log = logging.getLogger(__name__)

# Manifest media-type -> file extension for an embeddable raster image.
# "image/svg+xml" is deliberately absent -- SVG is detected separately
# (_is_svg_tag/_is_svg_media_type below) and always skipped: converting it
# would need `cairosvg`, which isn't a dependency here (see module
# docstring's provenance note and CLAUDE.md).
#
# Public (not underscore-prefixed) because `covers.py::extract_epub_cover`
# reuses it too, rather than duplicating this table.
IMAGE_EXT_BY_MEDIA_TYPE = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
}

# "picture" boxes/embedded images smaller than this (px, post-decode) in
# either dimension are decorations (rules, bullets, tiny icons), never
# embedded -- same cutoff as extract.py's PDF path.
_MIN_IMAGE_DIM = 60

_XLINK_HREF_ATTRS = ("{http://www.w3.org/1999/xlink}href", "xlink:href", "href")

# Sections/asides whose flattened text should never be spoken as regular
# body prose (front-matter cruft, folded under the same skip_footnotes
# toggle as footnotes on the API side -- see pipeline._should_skip_chunks
# and CLAUDE.md).
_METADATA_EPUB_TYPES = {
    "titlepage",
    "copyright-page",
    "dedication",
    "colophon",
    "imprint",
    "acknowledgments",
}
# Structural/index sections that carry no speakable content of their own
# and are dropped entirely (not even emitted as a "metadata" box).
_DROP_EPUB_TYPES = {"toc", "landmarks"}

_HEADING_FONTSIZE = {"h1": 24.0, "h2": 20.0, "h3": 16.0}
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}

# Tags that, when found as a *direct or nested* child of a <div>, mean the
# <div> is a generic layout container (recurse into its children) rather
# than a leaf paragraph-equivalent (flatten its own text into one box).
_BLOCK_TAGS = {
    "p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li",
    "table", "figure", "section", "aside", "nav", "blockquote",
    "article", "main", "header", "footer", "address", "center", "details", "summary", "dl", "dt", "dd",
}

# Walked like a <div>: a container, or a paragraph when it holds only text.
_DIV_TAGS = {"div", "article", "main", "header", "footer", "address", "center", "details", "summary", "dl", "dt", "dd"}

# Text on either side of one of these is not one word, when all of it goes
# into one box ("<li><p>One.</p><p>Two.</p></li>").
_SPACED_TAGS = _BLOCK_TAGS | {"figcaption", "pre", "tr", "td", "th", "hr"}

# Tags `_walk_element` has a dedicated branch for (produces its own box(es)
# via recursion, or is deliberately dropped, e.g. nav/script/style/head) --
# used by `_walk_mixed_content` to decide whether a container's child is a
# recognized block (flush the pending inline buffer, then recurse) or
# should instead be flattened into that buffer as inline content (any
# other/unknown tag -- span, i, b, a, ... -- per `_walk_mixed_content`'s
# own docstring).
_RECOGNIZED_CONTAINER_CHILD_TAGS = _BLOCK_TAGS | {
    "figcaption", "pre", "code", "script", "style", "head", "html", "svg",
}

_WS_RE = re.compile(r"\s+")


def _tagname(el) -> str:
    t = el.tag
    return t if isinstance(t, str) else ""


def _local_tagname(el) -> str:
    """`_tagname`, stripped of any `{namespace-uri}` prefix -- an inline
    SVG's own elements (e.g. `<svg><image xlink:href="..."/></svg>`) keep
    their SVG-namespace URI through `lxml.html.fromstring` (only the
    default XHTML namespace is resolved away, see module docstring), so a
    plain `.tag == "image"` check would never match them without this."""
    t = _tagname(el)
    return t.rsplit("}", 1)[-1] if "}" in t else t


def _get_href(el, tag: str) -> str:
    if tag == "img":
        return el.get("src") or ""
    for attr in _XLINK_HREF_ATTRS:
        val = el.get(attr)
        if val:
            return val
    return ""


def _is_embeddable_image(item: ManifestItem) -> bool:
    """A raster image we know how to embed. The EPUB3 ``cover-image`` item
    is deliberately excluded: it is the library-grid thumbnail (see
    ``covers.py``), and EbookLib -- which this reader replaced -- never
    typed it as a plain image either, so excluding it keeps extraction
    output unchanged for books whose cover page is an ``<img>`` of it."""
    return item.media_type in IMAGE_EXT_BY_MEDIA_TYPE and not item.is_cover_image


def _resolve_manifest_item(book: AnyBook, base_href: str, href: str) -> ManifestItem | None:
    """Resolves `href` (as it appears in an `<img src>`/SVG `<image
    xlink:href>` inside the spine document at zip path `base_href`)
    against the EPUB manifest, returning the matching item, or `None` if
    it can't be resolved to a real raster-image manifest entry (a dangling
    reference, an absolute/external/`data:` URL, a path escaping the
    archive, or a non-image item)."""
    resolved = resolve_href(base_href, href)
    if resolved is None:
        return None
    path = resolved[0]
    item = book.get_item_with_path(path)
    if item is None:
        # Fall back to a basename match, mirroring `_resolve_href_page`
        # below -- some EPUBs use hrefs that don't normalize cleanly
        # against the manifest's own stored paths.
        base = path.rsplit("/", 1)[-1]
        for candidate in book.items:
            if candidate.path.rsplit("/", 1)[-1] == base:
                item = candidate
                break
    if item is None or not _is_embeddable_image(item):
        return None
    return item


def _epub_types(el) -> set[str]:
    val = el.get("epub:type", "") or ""
    return set(val.split())


def _class_tokens(el) -> set[str]:
    val = el.get("class", "") or ""
    return set(val.split())


_NOTE_MARKER_RE = re.compile(
    r"^[\[(]?\s*(?:\d{1,3}|[*\u2020\u2021\u00a7]+|[a-z]|[ivxlc]{1,4})\s*[\])]?$", re.IGNORECASE
)
_NOTE_HREF_HINT_RE = re.compile(r"note|fn|ref|cite|endn|footn", re.IGNORECASE)
# A class that styles a marker as a note reference or a superscript (e.g.
# HarperCollins' ``<a href="notes.xhtml#x1_41."><span class="ref">41</span>``,
# where only the stylesheet raises it): "ref" / "note" / "fn" / "sup" as a
# whole word or word part, so "noteref", "fn-ref" and "sup" match.
_NOTE_CLASS_RE = re.compile(r"(?:^|[\s_-])(?:note\w*|\w*ref|fn\w*|sup\w*)(?:$|[\s_-])", re.IGNORECASE)


def _el_text(el) -> str:
    return "".join(el.itertext()).strip()


def _is_note_marker_text(text: str) -> bool:
    return bool(_NOTE_MARKER_RE.match(text.strip()))


def _has_note_href(el) -> bool:
    href = el.get("href", "") or ""
    return "#" in href


def _is_noteref(el) -> bool:
    """True for inline footnote/endnote reference markers (not content
    superscripts). Conservative: explicit noteref semantics, or a short
    marker that is a link to a fragment (``href="...#..."``)."""
    tag = _tagname(el)
    if tag not in ("a", "sup", "span"):
        return False
    types = _epub_types(el)
    if any("noteref" in t for t in types):
        return True
    if (el.get("role", "") or "") == "doc-noteref":
        return True
    if tag == "span":
        return False
    text = _el_text(el)
    if not text or not _is_note_marker_text(text):
        return False
    if tag == "a":
        if not _has_note_href(el):
            return False
        inner_sup = any(_tagname(d) == "sup" for d in el.iter() if d is not el)
        href = el.get("href", "") or ""
        symbolic = not any(c.isalnum() for c in text)
        note_class = any(_NOTE_CLASS_RE.search(d.get("class", "") or "") for d in el.iter())
        return (
            inner_sup
            or symbolic
            or note_class
            or bool(_NOTE_HREF_HINT_RE.search(href.split("#", 1)[-1]))
        )
    # <sup>: needs a link, either inside it or around it
    if any(_tagname(d) == "a" and _has_note_href(d) for d in el.iter() if d is not el):
        return True
    parent = el.getparent()
    while parent is not None:
        if _tagname(parent) == "a":
            return _has_note_href(parent)
        parent = parent.getparent()
    return False


def _is_back_link(el) -> bool:
    """Project Gutenberg gives each enlarged illustration its own page,
    ending in a link back to the text: ``<a href="...#fig1"
    title="back">back</a>``. Only a link that is all the text its parent
    has, so the word in a sentence stays."""
    if _tagname(el) != "a" or not _has_note_href(el):
        return False
    if (el.get("title", "") or "").strip().lower() != "back" or _el_text(el).lower() != "back":
        return False
    parent = el.getparent()
    return parent is None or _el_text(parent).lower() == "back"


_PAGE_NUMBER_RE = re.compile(r"[\[({]?\s*(?:(?:pages?|pgs?|p)\b\.?\s*)?(?:\d{1,4}|[ivxlc]{1,8})\s*[\])}]?", re.IGNORECASE)
_PAGE_NUMBER_CLASS_RE = re.compile(r"(?:^|[\s_-])page[_-]?(?:num(?:ber)?|no|break)s?(?:$|[\s_-])", re.IGNORECASE)


def _is_page_number(el) -> bool:
    """The number of a page of the printed book, in the middle of the text:
    marked as one, and nothing but a number."""
    marked = (
        "pagebreak" in _epub_types(el)
        or el.get("role") == "doc-pagebreak"
        or _PAGE_NUMBER_CLASS_RE.search(el.get("class") or "") is not None
    )
    return marked and _PAGE_NUMBER_RE.fullmatch(_el_text(el)) is not None


_HIDDEN_STYLE_RE = re.compile(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.IGNORECASE)


def _is_hidden(el) -> bool:
    """Not shown by a reading app. A heading stays, as a book may hide the
    title of a chapter that has it as a picture; so does a note."""
    if _tagname(el) in _HEADING_TAGS or _is_footnote_type(_epub_types(el)):
        return False
    if el.get("hidden") is None and not _HIDDEN_STYLE_RE.search(el.get("style") or ""):
        return False
    return not any(_tagname(d) in _HEADING_TAGS for d in el.iter())


def _is_left_out(el) -> bool:
    return _is_noteref(el) or _is_back_link(el) or _is_page_number(el) or _is_hidden(el)


_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([.,;:!?)\]\u201d\u2019])")


def _flatten_text(el) -> str:
    """Flatten an element's full descendant text content into one string,
    turning ``<br>`` into a space (per spec) and ignoring ``<img alt>``
    (attributes are never read here, only ``.text``/``.tail``). Inline
    footnote reference markers (see ``_is_noteref``) and illustration
    pages' "back" links (see ``_is_back_link``) are dropped."""
    return _flatten_styled(el, None)[0]


def _flatten_styled(el, sheet: Stylesheet | None) -> tuple[str, bytes | None]:
    """``_flatten_text``, and the italic/bold style of each character (see
    ``emphasis.py``; ``None``: no emphasis, or no ``sheet`` given)."""
    return _tidy(*_raw_styled(el, sheet))


_RAISED_RE = re.compile(r"[-\u2212]?\d{1,3}")
_TO_RAISED = str.maketrans("0123456789-\u2212", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁻")


def _raised_number(el) -> str | None:
    """A ``<sup>`` number that is part of the text, as the characters that say
    it is raised ("10⁶"; without them it is 106). As it is when it is the top of a
    fraction (``2<sup>1</sup>/<sub>2</sub>``), with a space before."""
    if _tagname(el) != "sup" or not _RAISED_RE.fullmatch(text := _el_text(el)):
        return None
    below = el.getnext()
    if (el.tail or "").strip() in ("/", "\u2044") and below is not None and _tagname(below) in ("sub", "small"):
        return " " + text
    return text.translate(_TO_RAISED)


def _raw_styled(el, sheet: Stylesheet | None) -> tuple[str, bytes | None, bool]:
    """The text as it is in the file, its styles, and whether something was
    left out of it."""
    if _is_back_link(el):
        return "", None, False
    parts: list[str] = []
    styles: list[int] = []  # one per part
    dropped = False

    def add(text: str, style: int) -> None:
        parts.append(text)
        styles.append(style)

    def walk(node, inherited: int) -> None:
        nonlocal dropped
        style = sheet.style_of(node, inherited) if sheet else 0
        if node.text:
            add(node.text, style)
        for child in node:
            tag = _tagname(child)
            if tag == "br":
                add(" ", style)
            elif tag in ("rt", "rp", "rtc"):
                pass  # how the characters before it are read: not text
            elif _is_left_out(child):
                dropped = True
            elif (raised := _raised_number(child)) is not None:
                add(raised, style)
            elif tag in _SPACED_TAGS:
                add(" ", style)
                walk(child, style)
                add(" ", style)
            else:
                walk(child, style)
            if child.tail:
                add(child.tail, style)

    walk(el, sheet.inherited_by(el) if sheet else 0)
    raw = "".join(parts)
    all_styles = b"".join(bytes([s]) * len(p) for p, s in zip(parts, styles)) if any(styles) else None
    return raw, all_styles, dropped


def _tidy(raw: str, styles: bytes | None, dropped: bool = False) -> tuple[str, bytes | None]:
    """The text of an element with its white space as a browser shows it,
    and without the line ends inside Chinese and Japanese."""
    out = join_lines(raw.strip())
    if dropped:
        out = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", _WS_RE.sub(" ", out))
    out = _WS_RE.sub(" ", out).strip()
    return out, respace(raw, styles, out) if styles is not None else None


# A new line that starts with a full-width space: a paragraph of a Chinese
# book whose file has a whole chapter in one <p>.
_CJK_PARAGRAPH_RE = re.compile(r"\n[ \t\r\n]*(?=\u3000)")
# From the start of a line only: tried at every character, a book in one long
# paragraph took minutes.
_CJK_CHAPTER_LINE_RE = re.compile(r"^[^\n]*\u7b2c[^\n]*", re.M)
_DRAWN_LINE_RE = re.compile(r"^[ \t]*[\u2014\u2015\u2500_-]{10,}[ \t\r]*$", re.M)


def _flatten_paragraphs(el, sheet: Stylesheet | None) -> list[tuple[str, bytes | None]]:
    """``_flatten_styled``, in paragraphs."""
    raw, styles, dropped = _raw_styled(el, sheet)
    ends = {m.start() for m in _CJK_PARAGRAPH_RE.finditer(raw)}
    # So is a line that is the title of a chapter.
    for m in _CJK_CHAPTER_LINE_RE.finditer(raw):
        if "\n" in raw and cjk_chapter(m[0]):
            ends |= {m.start(), m.end()}
    # A line drawn with dashes under it is no text.
    for m in _DRAWN_LINE_RE.finditer(raw):
        ends |= {m.start(), m.end()}
    ends = sorted(ends - {0, len(raw)})
    parts = [
        _tidy(raw[a:b], styles[a:b] if styles is not None else None, dropped)
        for a, b in zip([0, *ends], [*ends, len(raw)])
    ]
    return [p for p in parts if p[0] and not _DRAWN_LINE_RE.fullmatch(p[0])]


def _is_footnote_type(types: set[str]) -> bool:
    return any(("footnote" in t) or ("endnote" in t) or (t == "note") for t in types)


class _WalkState:
    def __init__(self) -> None:
        self.seen_h1 = False
        self.box_index = 0
        self.y = 0.0
        self.sheet = Stylesheet()  # of the current spine document

    def next_box(self, kind: str, text: str, *, header_level: int = 0, fontsize: float = 12.0, bold: bool = False, has_table: bool = False, styles: bytes | None = None) -> Box:
        index = self.box_index
        self.box_index += 1
        y0 = self.y
        self.y += 20.0
        bbox = (0.0, y0, 1000.0, y0 + 18.0)
        font = "epub-bold" if bold else "epub"
        span = Span(text=text, size=12.0, font=font, flags=0, bbox=bbox)
        line = Line(text=text, bbox=bbox, spans=[span], max_size=12.0)
        return Box(
            index=index,
            boxclass=kind,
            bbox=bbox,
            max_fontsize=fontsize,
            header_level=header_level,
            lines=[line],
            has_table=has_table,
            emphasis=ranges(styles),
        )

    def next_image_box(
        self, *, image_data: bytes, image_ext: str, alt: str | None, width: int, height: int
    ) -> Box:
        """An "image" box: no text lines (never chunked/spoken -- see
        types.BoxKind's "image" docstring), just the extracted bytes plus
        whatever dimensions Pillow could determine."""
        index = self.box_index
        self.box_index += 1
        y0 = self.y
        self.y += 20.0
        bbox = (0.0, y0, 1000.0, y0 + 18.0)
        return Box(
            index=index,
            boxclass="image",
            bbox=bbox,
            max_fontsize=12.0,
            header_level=0,
            lines=[],
            image_data=image_data,
            image_ext=image_ext,
            alt=alt,
            img_width=width or None,
            img_height=height or None,
        )


def _walk_table(el) -> str:
    rows: list[str] = []
    for tr in el.iter("tr"):
        cells = [c for c in tr if _tagname(c) in ("td", "th")]
        cell_texts = [t for t in (_flatten_text(c) for c in cells) if t]
        if cell_texts:
            rows.append(" · ".join(cell_texts))
    return " · ".join(rows)


def _try_make_image_box(el, tag: str, state: _WalkState, book, base_href: str) -> Box | None:
    """Handles `<img src>` and an inline SVG's `<image xlink:href>` --
    resolves the href against the EPUB manifest (raster image items only,
    see `_is_embeddable_image`), downscales oversized bytes, and returns a ready "image"
    Box, or `None` if the image can't/shouldn't be embedded (dangling
    manifest reference, unresolvable/external href, decode failure, or a
    decoration smaller than `_MIN_IMAGE_DIM` either side). Never raises --
    a malformed image in one EPUB must not fail the whole extraction."""
    href = _get_href(el, tag)
    item = _resolve_manifest_item(book, base_href, href)
    if item is None:
        return None
    ext = IMAGE_EXT_BY_MEDIA_TYPE.get(item.media_type)
    if ext is None:
        return None  # unresolvable extension (includes SVG -- see module docstring)
    try:
        data = book.read(item)
    except Exception:
        return None
    if not data:
        return None
    data, ext, width, height = _images.downscale_if_needed(bytes(data), ext)
    if width and height and (width < _MIN_IMAGE_DIM or height < _MIN_IMAGE_DIM):
        return None
    alt = el.get("alt") if tag == "img" else None
    return state.next_image_box(image_data=data, image_ext=ext, alt=alt, width=width, height=height)


def _append_descendant_images(el, boxes: list[Box], state: _WalkState, book, base_href: str) -> None:
    """Emits an "image" box for every `<img>`/SVG `<image>` nested inside a
    leaf element whose text `_walk_element` flattens into a single box
    (`<p>`, `<li>`, a `<div>` with no block descendants) -- e.g. Calibre's
    ``<p class="image"><img .../></p>`` figure wrapper, which would
    otherwise lose its image entirely since `_flatten_text` reads only
    text. Images go before the element's own text box, matching the
    figure-above-caption order `<figure>` produces."""
    if book is None:
        return
    for d in el.iter():
        local_tag = _local_tagname(d) if d is not el else ""
        if local_tag in ("img", "image"):
            box = _try_make_image_box(d, local_tag, state, book, base_href)
            if box is not None:
                boxes.append(box)


def _flush_inline_buffer(
    buffer: list[tuple[str, bytes | None]], boxes: list[Box], state: _WalkState
) -> None:
    if not buffer:
        return
    raw = "".join(part for part, _ in buffer)
    styled = b"".join(s or bytes(len(part)) for part, s in buffer) if any(s for _, s in buffer) else None
    text, styles = _tidy(raw, styled)
    buffer.clear()
    if text:
        boxes.append(state.next_box("text", text, styles=styles))


def _is_recognized_container_child(child) -> bool:
    """True if `_walk_element` has a dedicated branch for `child` (so it
    produces its own box(es), or is deliberately dropped, via recursion).
    Anything else -- `span`, `i`, `b`, `a`, or any other inline/unknown
    tag -- is treated as inline content by `_walk_mixed_content`."""
    tag = _tagname(child)
    if not tag:
        return False  # comment/PI node, never a recognized block
    if _local_tagname(child) in ("img", "image"):
        return True
    return tag in _RECOGNIZED_CONTAINER_CHILD_TAGS


def _holds_blocks(el) -> bool:
    """Whether paragraphs and such are inside `el` (`<span><p>...`)."""
    return bool(_tagname(el)) and any(_tagname(d) in _BLOCK_TAGS for d in el.iter() if d is not el)


def _walk_mixed_content(el, boxes: list[Box], state: _WalkState, book, base_href: str) -> None:
    """Walks a container element (`body`, a `<div>` with some block
    descendant, `section`/`aside`/`blockquote`/`figure`/`html`/`ul`/`ol`/
    `svg`) whose children can be a mix of recognized block-level tags and
    bare/inline content -- e.g. Calibre-generated markup with prose
    directly under `<body>` as bare text nodes, or a heading written as
    ``<div class="bs1"><span>Chapter III</span><p class="calibre2"/></div>``
    (the `<span>` has no dedicated tag branch, so without this it would
    silently vanish instead of becoming the heading's actual text).

    Accumulates `el.text`, flattened inline/unknown children, and tails
    into a pending buffer; flushes it as one whitespace-collapsed "text"
    box immediately before recursing into each recognized block child --
    so that child's own text is only ever emitted by its own recursion,
    never duplicated into the buffer -- and once more after the last
    child."""
    buffer: list[tuple[str, bytes | None]] = []
    style = state.sheet.style_of(el, state.sheet.inherited_by(el))

    def add(text: str) -> None:
        buffer.append((text, bytes([style]) * len(text) if style else None))

    if el.text:
        add(el.text)
    for child in el:
        if _is_recognized_container_child(child) or _holds_blocks(child):
            _flush_inline_buffer(buffer, boxes, state)
            _walk_element(child, boxes, state, book, base_href)
        else:
            tag = _tagname(child)
            if tag == "br":
                add(" ")
            elif tag and not _is_left_out(child):
                inline = _flatten_styled(child, state.sheet)
                if inline[0]:
                    buffer.append(inline)
        if child.tail:
            add(child.tail)
    _flush_inline_buffer(buffer, boxes, state)


def _walk_element(el, boxes: list[Box], state: _WalkState, book=None, base_href: str = "") -> None:
    tag = _tagname(el)
    if not tag or tag in ("script", "style", "head"):
        return

    if _is_page_number(el) or _is_hidden(el):
        return

    if tag == "nav":
        return  # structural, never speakable -- drop entirely, no recursion

    local_tag = _local_tagname(el)

    # `local_tag == "image"` here only ever means an SVG `<image
    # xlink:href>` (there is no bare "image" tag in XHTML), typically an
    # SVG wrapper around a full-page raster image -- resolved exactly like
    # `<img src>` below, including succeeding when the href points at a
    # real raster manifest item rather than an actual .svg file.
    if local_tag in ("img", "image") and book is not None:
        box = _try_make_image_box(el, local_tag, state, book, base_href)
        if box is not None:
            boxes.append(box)
        elif local_tag == "image":
            _log.info("skipping inline SVG image in %s (no cairosvg dependency, or unresolvable href)", base_href)
        return

    types = _epub_types(el)

    if tag == "section" and (types & _DROP_EPUB_TYPES):
        return  # e.g. a landmarks/toc section embedded in a content doc

    if tag in ("aside", "section") and _is_footnote_type(types):
        text, styles = _flatten_styled(el, state.sheet)
        if text:
            boxes.append(state.next_box("footnote", text, styles=styles))
        return

    if tag == "section" and (types & _METADATA_EPUB_TYPES):
        text, styles = _flatten_styled(el, state.sheet)
        if text:
            boxes.append(state.next_box("metadata", text, styles=styles))
        return

    if tag in _HEADING_TAGS:
        text, styles = _flatten_styled(el, state.sheet)
        if not text:
            return
        level_num = int(tag[1])
        header_level = min(level_num, 3)
        if tag == "h1" and not state.seen_h1:
            state.seen_h1 = True
            kind = "title"
        else:
            kind = "section-header"
        fontsize = _HEADING_FONTSIZE.get(tag, 12.0)
        bold = tag in ("h1", "h2", "h3")
        # Headings are shown bold anyway.
        if styles:
            styles = bytes(s & ~BOLD for s in styles)
        boxes.append(
            state.next_box(kind, text, header_level=header_level, fontsize=fontsize, bold=bold, styles=styles)
        )
        return

    if tag == "figcaption":
        text, styles = _flatten_styled(el, state.sheet)
        if text:
            kind = "credit" if _has_credit_marker(_class_tokens(el), types) else "caption"
            boxes.append(state.next_box(kind, text, styles=styles))
        return

    if tag == "p":
        _append_descendant_images(el, boxes, state, book, base_href)
        paragraphs = _flatten_paragraphs(el, state.sheet)
        if not paragraphs:
            return
        tokens = _class_tokens(el)
        if _has_credit_marker(tokens, types):
            kind = "credit"
        elif "caption" in tokens:
            kind = "caption"
        else:
            kind = "text"
        for text, styles in paragraphs:
            boxes.append(state.next_box(kind, text, styles=styles))
        return

    if tag == "li":
        _append_descendant_images(el, boxes, state, book, base_href)
        text, styles = _flatten_styled(el, state.sheet)
        if text:
            boxes.append(state.next_box("list-item", text, styles=styles))
        return

    if tag == "table":
        text = _walk_table(el)
        if text:
            boxes.append(state.next_box("table", text, has_table=True))
        return

    if tag == "pre" and CODE_CLASS in _class_tokens(el):
        text = el.text_content().strip("\n").rstrip()
        if text.strip():
            boxes.append(state.next_box("code", text))
        return

    if tag in ("pre", "code"):
        text, styles = _flatten_styled(el, state.sheet)
        if text:
            boxes.append(state.next_box("text", text, styles=styles))
        return

    if tag in _DIV_TAGS:
        if _holds_blocks(el):
            _walk_mixed_content(el, boxes, state, book, base_href)
        else:
            _append_descendant_images(el, boxes, state, book, base_href)
            text, styles = _flatten_styled(el, state.sheet)
            if text:
                boxes.append(state.next_box("text", text, styles=styles))
        return

    if tag in ("section", "aside", "ul", "ol", "figure", "body", "html", "blockquote", "svg"):
        _walk_mixed_content(el, boxes, state, book, base_href)
        return

    # An inline or unknown tag around paragraphs. Without any, its text is
    # its container's (`_walk_mixed_content`).
    if _holds_blocks(el):
        _walk_mixed_content(el, boxes, state, book, base_href)


# --- photo credit lines -----------------------------------------------------
# A credit ("Robyn Beck/AFP via Getty Images", "(c) The Trustees of the British
# Museum") is a plain <p> sitting next to an image. It is shown in the reader
# but is rarely wanted aloud, so it gets its own "credit" kind: skippable and
# chunked like a caption, gated by the global skip_credits app setting. Two independent detectors, both deliberately conservative:
#   (a) markup: a credit-ish class token / epub:type / role;
#   (b) structure: a short, non-prose paragraph directly adjacent to an image
#       (see mark_credit_boxes).

_CREDIT_CLASS_RE = re.compile(
    r"^(?:credits?|(?:photo|fig|figure|image|img|picture|pic|illustration|art|cover)[-_]?"
    r"(?:credits?|source|attribution)|credit[-_]?line|attribution|photographer|"
    r"photo[-_]?by|image[-_]?source)$",
    re.IGNORECASE,
)
_CREDIT_TYPES = {"credit", "credits"}
_MAX_CREDIT_WORDS = 20

# Words that mark an attribution (case-insensitive, whole words, or the
# copyright sign / "(c)").
_CREDIT_CUE_RE = re.compile(
    r"(?:\u00a9|\(c\)|\b(?:photo|photos|photograph|photographs|photography|photographer|"
    r"courtesy|credit|credits|via|getty|afp|reuters|alamy|shutterstock|wikimedia|"
    r"commons|istock|bridgeman|corbis|smithsonian|library of congress|"
    r"collection|collections|archive|archives|museum|trustees|"
    r"illustration|illustrations|image|images|reproduced|permission|licensed|"
    r"ap photo|nasa|usgs|noaa)\b)",
    re.IGNORECASE,
)
# Words that essentially never appear in an attribution but are everywhere in
# narrative prose: finite be/have/do verbs, modals, pronouns, conjunctions.
_PROSE_WORDS = frozenset(
    """is was were are am be been being had has have did does do said would could should
    will can cannot not he she they it we i you his her their its our my your him them
    this that these those there here when while because but if then than""".split()
)
_WORD_RE = re.compile(r"[\w'\u2019\u00a9]+", re.UNICODE)
_TERMINAL_RE = re.compile(r"[.!?\u2026][\"'\u201d\u2019)\]]*$")
_SMALL_WORDS = {"of", "the", "and", "de", "von", "van", "for", "in", "at", "on", "via", "by", "a"}


def _has_credit_marker(tokens: set[str], types: set[str]) -> bool:
    if types & _CREDIT_TYPES:
        return True
    return any(_CREDIT_CLASS_RE.match(t) for t in tokens)


def looks_like_credit(text: str, *, sandwiched: bool) -> bool:
    """True if ``text`` reads like a photo/illustration credit rather than
    body prose. ``sandwiched`` = it sits between an image and its caption,
    which is strong positional evidence, so a cue word is not required there
    (``Cahokia Mounds State Historic Site``). Otherwise a cue word is
    needed (or, failing that, a very short unpunctuated run of capitalised
    words, i.e. a bare agency / institution name)."""
    text = text.strip()
    words = _WORD_RE.findall(text)
    if not words or len(words) > _MAX_CREDIT_WORDS:
        return False
    if any(w.lower() in _PROSE_WORDS for w in words):
        return False
    if _CREDIT_CUE_RE.search(text):
        return True
    if _TERMINAL_RE.search(text):
        return False
    if sandwiched:
        return len(words) <= 15
    cap = [w for w in words if w[0].isupper() or w[0].isdigit() or w.lower() in _SMALL_WORDS]
    return len(words) <= 8 and len(cap) == len(words)


def _box_text(box: Box) -> str:
    return " ".join(l.text for l in box.lines).strip()


# A strong attribution cue: the line starts with a copyright sign / "Photo:" /
# "Photo by" / "Illustration ©" / "Image:", or ends with "© <Name>." -- enough
# on its own (no caption needed) when the line sits a few boxes after an image.
_STRONG_CREDIT_START_RE = re.compile(
    r"^\s*(?:\u00a9|\(c\)|(?:photo|photograph|image|picture)\s*(?::|by\b)|"
    r"(?:photo|photograph|illustration|image)s?\s*(?:\u00a9|\(c\)))",
    re.IGNORECASE,
)
_STRONG_CREDIT_END_RE = re.compile(r"(?:\u00a9|\(c\))\s*[^\s\u00a9].{0,60}$")
# "7. ", "42. ", "Map 2. ", "Figure 3:" -- a numbered figure caption that the
# extractor left as plain text.
_FIGURE_NUMBER_RE = re.compile(
    r"^\s*(?:(?:map|fig(?:ure)?\.?|plate|illustration)\s+)?\d{1,3}[.:)]\s+\S",
    re.IGNORECASE,
)
_CREDIT_LOOKBACK = 4  # boxes after an image in which a strong-cue credit counts
_HEADING_CLASSES = {"title", "section-header"}


def _strong_credit(text: str) -> bool:
    """A short, non-prose line with a strong attribution cue (see above)."""
    text = text.strip()
    words = _WORD_RE.findall(text)
    if not words or len(words) > _MAX_CREDIT_WORDS:
        return False
    if any(w.lower() in _PROSE_WORDS for w in words):
        return False
    return bool(_STRONG_CREDIT_START_RE.search(text) or _STRONG_CREDIT_END_RE.search(text))


def _image_within(boxes: list[Box], i: int) -> bool:
    """True if an image box precedes ``boxes[i]`` within ``_CREDIT_LOOKBACK``
    boxes without a heading in between."""
    for j in range(i - 1, max(i - 1 - _CREDIT_LOOKBACK, -1), -1):
        if boxes[j].boxclass == "image":
            return True
        if boxes[j].boxclass in _HEADING_CLASSES:
            return False
    return False


def mark_credit_boxes(boxes: list[Box]) -> None:
    """Re-kinds "text" boxes that are photo credits to ``credit`` (in place),
    using position relative to "image" boxes within one spine document:

    - ``image, X, caption``    X is the credit (sandwiched);
    - ``image, X, ...``        X directly after an image, no caption next;
    - ``image, caption, X``    X directly after a caption that follows an image
                               (a numbered "7. ..." paragraph directly after
                               the image counts as the caption);
    - ``image, ..., X``        X has a strong cue ("(c)", "Photo:", ends with
                               "(c) Name.") and sits within a few boxes of an
                               image, no heading in between.

    The middle two need a cue word (see ``looks_like_credit``). A long
    paragraph, or one with finite verbs/pronouns, is never touched."""
    n = len(boxes)
    for i, box in enumerate(boxes):
        if box.boxclass != "text":
            continue
        text = _box_text(box)
        if _strong_credit(text) and _image_within(boxes, i):
            box.boxclass = "credit"
            box.role = "skippable"
            continue
        prev = boxes[i - 1] if i > 0 else None
        prev2 = boxes[i - 2] if i > 1 else None
        nxt = boxes[i + 1] if i + 1 < n else None
        after_image = prev is not None and prev.boxclass == "image"
        after_caption = (
            prev is not None
            and prev2 is not None
            and prev2.boxclass == "image"
            and (
                prev.boxclass == "caption"
                or (prev.boxclass == "text" and _FIGURE_NUMBER_RE.match(_box_text(prev)))
            )
        )
        if not (after_image or after_caption):
            continue
        sandwiched = after_image and nxt is not None and nxt.boxclass == "caption"
        if looks_like_credit(text, sandwiched=sandwiched):
            box.boxclass = "credit"
            box.role = "skippable"


def _resolve_href_page(href: str, file_to_page: dict[str, int]) -> tuple[int, str | None] | None:
    """Resolve an href to (1-based page, fragment or None). Fragment is the
    part after #, or None if no fragment."""
    parts = href.split("#", 1)
    filename = parts[0]
    fragment = parts[1] if len(parts) > 1 else None
    if not filename:
        return None
    if filename in file_to_page:
        return (file_to_page[filename], fragment)
    base = filename.rsplit("/", 1)[-1]
    for fn, page in file_to_page.items():
        if fn.rsplit("/", 1)[-1] == base:
            return (page, fragment)
    return None


def _flatten_toc(nodes: list[TocEntry], file_to_page: dict[str, int], level: int = 1, toc_anchors: dict | None = None) -> list[tuple[int, str, int]]:
    """Flatten the reader's ``book.toc`` (nested ``TocEntry`` nodes -- the
    same shape whether it was sourced from the EPUB3 nav document or an
    EPUB2 NCX, see ``epub_reader``) into ``(level, title, 1-based page)``
    triples, matching the PDF-outline tuple shape ``extract.get_toc``
    already produces. A node whose href doesn't resolve to a spine page
    (or a heading-only node with no href) is skipped, but its children
    are still emitted one level deeper. Also records anchors in
    toc_anchors dict as {title: (page_1based, fragment)} when hrefs
    contain fragments."""
    if toc_anchors is None:
        toc_anchors = {}
    out: list[tuple[int, str, int]] = []
    for node in nodes or []:
        if node.href:
            result = _resolve_href_page(node.href, file_to_page)
            if result is not None:
                page, fragment = result
                out.append((level, node.title, page))
                if fragment:
                    toc_anchors[node.title] = (page, fragment)
        if node.children:
            out.extend(_flatten_toc(node.children, file_to_page, level + 1, toc_anchors))
    return out


# Adobe ADEPT's own KeyInfo resource identifier for DRM'd content (as
# opposed to the IDPF/Adobe font-obfuscation algorithms below, which are
# not real DRM and must never trigger the check in `_check_not_drm`).
_ADEPT_NAMESPACE = "http://ns.adobe.com/adept"
# Legitimate font-obfuscation algorithms (IDPF's own, and Adobe's variant)
# -- these show up in encryption.xml for embedded fonts on totally
# ordinary, unencrypted EPUBs and must be ignored.
_FONT_OBFUSCATION_ALGORITHMS = {
    "http://www.idpf.org/2008/embedding",
    "http://ns.adobe.com/pdf/enc#RC",
}


def _check_not_drm(book: AnyBook) -> None:
    """Raises ``ValueError`` if ``book`` has a
    ``META-INF/encryption.xml`` declaring real content-document DRM
    (Adobe ADEPT or any other whole-book encryption scheme) rather than
    just font obfuscation. Font obfuscation (IDPF/Adobe's algorithms,
    always applied only to embedded ``.ttf``/``.otf``/``.woff`` files) is
    completely legitimate and must not raise -- only an
    ``<EncryptedData>`` entry whose ``CipherReference URI`` names a
    non-font resource (a spine/content document, most commonly) means the
    book itself can't be read without removing DRM first."""
    try:
        raw = book.read_member("META-INF/encryption.xml", limit=MAX_XML_BYTES)
    except ValueError:
        return
    if not raw:
        return

    try:
        root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError:
        return
    if root is None:
        return

    ns = {
        "enc": "http://www.w3.org/2001/04/xmlenc#",
        "ds": "http://www.w3.org/2000/09/xmldsig#",
    }
    is_adept = False
    drm_hits: list[str] = []
    for ed in root.findall(".//enc:EncryptedData", ns):
        algo_el = ed.find("enc:EncryptionMethod", ns)
        algorithm = algo_el.get("Algorithm", "") if algo_el is not None else ""
        uri_el = ed.find("enc:CipherData/enc:CipherReference", ns)
        uri = uri_el.get("URI", "") if uri_el is not None else ""

        if algorithm in _FONT_OBFUSCATION_ALGORITHMS or uri.lower().endswith(
            (".ttf", ".otf", ".woff", ".woff2")
        ):
            continue  # legitimate font obfuscation, not DRM

        drm_hits.append(uri)
        # Adobe ADEPT identifies itself via a KeyInfo/resource reference
        # under the adept namespace somewhere in this EncryptedData entry.
        if _ADEPT_NAMESPACE in etree.tostring(ed, encoding="unicode"):
            is_adept = True

    if drm_hits:
        if is_adept:
            raise ValueError(
                "This EPUB is DRM-protected (Adobe ADEPT) and cannot be read "
                "— remove the DRM or use a different copy"
            )
        raise ValueError(
            "This EPUB is DRM-protected and cannot be read — remove the DRM "
            "or use a different copy"
        )


# Some real-world EPUBs (e.g. produced by tools that don't bother with
# EPUB3's `application/xhtml+xml` convention) declare every content
# document's manifest `media-type` as plain `text/html` (or even
# `application/xml`/`text/xml`). Accept any spine item that's plausibly an
# HTML/XML content document by type or by extension -- a filter on
# `application/xhtml+xml` alone would silently drop the entire spine for
# such a book.
_CONTENT_MEDIA_TYPES = {"application/xhtml+xml", "text/html", "application/xml", "text/xml"}
_CONTENT_EXTENSIONS = (".xhtml", ".html", ".htm", ".xml")


def _is_spine_content_item(item: ManifestItem) -> bool:
    if item.media_type in _CONTENT_MEDIA_TYPES:
        return True
    return item.path.lower().endswith(_CONTENT_EXTENSIONS)


def spine_content_items(book: AnyBook, *, include_nav: bool = False) -> list[ManifestItem]:
    """The spine's content documents in reading order (linear or not),
    without the EPUB3 nav document unless ``include_nav`` -- the list
    ``extract_epub`` numbers its pages by."""
    return [
        item
        for item, _linear in book.spine
        if _is_spine_content_item(item) and (include_nav or not item.is_nav)
    ]


class _Stylesheets:
    """Loads the stylesheets a book's content documents use. They nearly
    always all use the same ones, so each set is parsed once."""

    def __init__(self, book: AnyBook) -> None:
        self._book = book
        self._css: dict[str, str] = {}
        self._sheets: dict[tuple[str, ...], Stylesheet] = {}

    def _read(self, path: str) -> str:
        if path not in self._css:
            item = self._book.get_item_with_path(path)
            try:
                data = self._book.read(item) if item is not None else b""
            except ValueError:  # too large: the book is fine without it
                data = b""
            self._css[path] = data.decode("utf-8", "replace")
        return self._css[path]

    def for_document(self, root, base_href: str) -> Stylesheet:
        sources: list[str] = []
        for el in root.iter("link", "style"):
            if el.tag == "style":
                sources.append(el.text or "")
            elif "stylesheet" in (el.get("rel") or "").lower().split():
                resolved = resolve_href(base_href, el.get("href") or "")
                if resolved is not None:
                    sources.append(self._read(resolved[0]))
        key = tuple(sources)
        if key not in self._sheets:
            self._sheets[key] = Stylesheet(sources)
        return self._sheets[key]


_UNSHOWN_TAGS = (
    "script", "style", "template",
    *(f"{prefix}{tag}" for prefix in ("", "m:", "mml:") for tag in ("annotation", "annotation-xml")),
)


def _drop_unshown(body) -> None:
    """Take out what is in the file but not in the book: comments, processing
    instructions, scripts, styles, templates, and the source of a formula
    (its LaTeX, which pandoc puts beside the formula itself). Only here, as KOReader's positions
    (``koreader_sidecar.py``) count the text nodes on both sides of a comment."""
    for el in list(body.iter(*_UNSHOWN_TAGS, etree.Comment, etree.ProcessingInstruction)):
        # The HTML parser also makes a comment of a CDATA section, which is text.
        if el.getparent() is not None and not (el.text or "").startswith("[CDATA["):
            el.drop_tree()


def _mark_hidden(body, sheet: Stylesheet) -> None:
    """Give what the book's stylesheets hide the ``hidden`` attribute, which
    `_is_hidden` looks at."""
    for el in body.iterdescendants():
        if sheet.hides(el):
            el.set("hidden", "")


def _first_metadata(book: AnyBook, name: str) -> str:
    values = book.metadata_values(name)
    return one_line(values[0] or "") if values else ""


def _promote_cjk_chapters(pages: list[Page], toc: list[tuple[int, str, int]]) -> list[tuple[int, str, int]]:
    """Chinese books often have their chapter titles ("\u7b2c\u4e8c\u56de \u2026") as ordinary
    paragraphs, and no table of contents that names them. When a book has a
    few of those and no such heading, they are its headings. Returns the table
    of contents with them in it."""
    found: list[tuple[int, Box]] = []
    for page in pages:
        for box in page.boxes:
            if box.boxclass in ("text", "section-header", "title") and cjk_chapter(box.raw_text):
                if box.boxclass != "text":
                    return toc
                found.append((page.page_number + 1, box))
    if len(found) < 3 or any(cjk_chapter(title) for _, title, _ in toc):
        return toc
    for _, box in found:
        box.boxclass = "section-header"
        box.header_level = 2
        box.max_fontsize = _HEADING_FONTSIZE["h2"]
    return sorted([*toc, *((1, box.raw_text, page) for page, box in found)], key=lambda e: e[2]) if toc else toc


def extract_epub(path: str | Path) -> RawDocument:
    """Parse an EPUB into a ``RawDocument`` matching ``extract_document``'s
    shape: one synthetic ``Page`` per spine content document (0-based
    ``page_number``, in reading order, the EPUB nav document itself
    excluded), boxes classified from HTML semantics (see module docstring
    and the per-tag branches in ``_walk_element``), ``toc`` from the EPUB
    nav/NCX mapped to ``(level, title, 1-based spine-document index)`` --
    an anchor within a document maps to that whole document's page, which
    is good enough for locating chapter starts but not finer than that --
    and ``metadata`` carrying ``format="epub"`` plus ``title``/``authors``/
    ``language`` pulled from the OPF ``<dc:*>`` elements.

    Also reads the other formats of ``ebook.open_book`` (MOBI, text,
    Markdown, Word): their readers present the book as if it were an EPUB, and ``format`` stays ``"epub"`` as it describes this
    tree's shape, not the file.

    Raises ``ValueError`` (``epub_reader.EpubError``,
    ``mobi_reader.MobiError``) for a file that isn't a readable book, or one
    that is DRM-protected.
    """
    with open_book(path) as book:
        _check_not_drm(book)

        spine_items = spine_content_items(book)
        file_to_page = {item.path: i + 1 for i, item in enumerate(spine_items)}

        state = _WalkState()
        sheets = _Stylesheets(book)
        pages: list[Page] = []
        for i, item in enumerate(spine_items):
            content = book.read(item)
            boxes: list[Box] = []
            root = body = None
            if content.strip():
                try:
                    root = parse_html_document(content)
                    body = root.find("body")
                except (etree.ParserError, ValueError):
                    _log.warning("unparseable content document %s in %s", item.path, path)
            state.box_index = 0
            state.y = 0.0
            if body is not None:
                state.sheet = sheets.for_document(root, item.path)
                _drop_unshown(body)
                _mark_hidden(body, state.sheet)
                _walk_element(body, boxes, state, book, item.path)
                mark_credit_boxes(boxes)
            pages.append(Page(page_number=i, width=1000.0, height=1000.0, boxes=boxes))

        toc_anchors: dict = {}
        toc = _promote_cjk_chapters(pages, _flatten_toc(book.toc, file_to_page, toc_anchors=toc_anchors))

        authors = [one_line(v) for v in book.metadata_values("creator") if v]
        metadata = {
            "format": "epub",
            "title": _first_metadata(book, "title"),
            "authors": authors,
            "language": _first_metadata(book, "language"),
        }
        metadata["series"], metadata["series_index"] = epub_series(book)
        if not getattr(book, "title_from_headings", True):
            metadata["title_from_headings"] = False
    if toc_anchors:
        metadata["toc_anchors"] = toc_anchors

    return RawDocument(
        page_count=len(pages),
        pages=pages,
        toc=toc,
        metadata=metadata,
    )
