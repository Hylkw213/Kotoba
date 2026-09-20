"""EPUB front end: produce the same ``RawDocument`` tree ``extract.py``
builds from a PDF, so every downstream stage (``layout.classify``,
``structure.detect_chapters``, ``pipeline._build_draft_blocks``, cleaning,
normalization, sentence split, chunking) runs unchanged.

Parsing is via ``ebooklib`` (``read_epub``) for the container/OPF/spine/
manifest/TOC and ``lxml.html`` for each content document's markup (chosen
over ``lxml.etree`` because ``lxml.html.fromstring`` resolves the XHTML
default namespace away, so tags come back as plain ``"h1"``/``"p"``/...
and ``epub:type`` comes back as the literal attribute key ``"epub:type"``
-- no namespace-URI bookkeeping needed for what is otherwise a very
straightforward tree walk). ``ebooklib`` pulls in only ``lxml`` and
``six``, so no other heavy dependency is added.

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
import posixpath
import re
import zipfile
from pathlib import Path

import ebooklib
from ebooklib import epub
from lxml import etree
from lxml import html as lxml_html

from . import images as _images
from .extract import Box, Line, Page, RawDocument, Span

_log = logging.getLogger(__name__)

# ebooklib media_type -> file extension for a manifest ITEM_IMAGE item.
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
}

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


def _resolve_manifest_item(book: "epub.EpubBook", base_href: str, href: str):
    """Resolves `href` (as it appears in an `<img src>`/SVG `<image
    xlink:href>` inside the spine document at `base_href`) against the EPUB
    manifest, returning the matching `ebooklib` item, or `None` if it can't
    be resolved to a real `ITEM_IMAGE` manifest entry (a dangling
    reference, an absolute/external URL, or a non-image item)."""
    if not href or href.startswith(("http://", "https://", "data:")):
        return None
    href = href.split("#", 1)[0]
    if not href:
        return None
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(base_href), href))
    item = book.get_item_with_href(resolved)
    if item is None:
        # Fall back to a basename match, mirroring `_resolve_href_page`
        # below -- some EPUBs use hrefs that don't normalize cleanly
        # against the manifest's own stored paths.
        base = resolved.rsplit("/", 1)[-1]
        for candidate in book.get_items():
            if candidate.file_name.rsplit("/", 1)[-1] == base:
                item = candidate
                break
    if item is None or item.get_type() != ebooklib.ITEM_IMAGE:
        return None
    return item


def _epub_types(el) -> set[str]:
    val = el.get("epub:type", "") or ""
    return set(val.split())


def _class_tokens(el) -> set[str]:
    val = el.get("class", "") or ""
    return set(val.split())


def _flatten_text(el) -> str:
    """Flatten an element's full descendant text content into one string,
    turning ``<br>`` into a space (per spec) and ignoring ``<img alt>``
    (attributes are never read here, only ``.text``/``.tail``)."""
    parts: list[str] = []

    def walk(node) -> None:
        if node.text:
            parts.append(node.text)
        for child in node:
            tag = _tagname(child)
            if tag == "br":
                parts.append(" ")
            else:
                walk(child)
            if child.tail:
                parts.append(child.tail)

    walk(el)
    return _WS_RE.sub(" ", "".join(parts)).strip()


def _is_footnote_type(types: set[str]) -> bool:
    return any(("footnote" in t) or ("endnote" in t) or (t == "note") for t in types)


class _WalkState:
    def __init__(self) -> None:
        self.seen_h1 = False
        self.box_index = 0
        self.y = 0.0

    def next_box(self, kind: str, text: str, *, header_level: int = 0, fontsize: float = 12.0, bold: bool = False, has_table: bool = False) -> Box:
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
    resolves the href against the EPUB manifest (`ebooklib.ITEM_IMAGE`
    items only), downscales oversized bytes, and returns a ready "image"
    Box, or `None` if the image can't/shouldn't be embedded (dangling
    manifest reference, unresolvable/external href, decode failure, or a
    decoration smaller than `_MIN_IMAGE_DIM` either side). Never raises --
    a malformed image in one EPUB must not fail the whole extraction."""
    href = _get_href(el, tag)
    item = _resolve_manifest_item(book, base_href, href)
    if item is None:
        return None
    media_type = getattr(item, "media_type", "") or ""
    ext = IMAGE_EXT_BY_MEDIA_TYPE.get(media_type.lower())
    if ext is None:
        return None  # unresolvable extension (includes SVG -- see module docstring)
    try:
        data = item.get_content()
    except Exception:
        return None
    if not data:
        return None
    data, ext, width, height = _images.downscale_if_needed(bytes(data), ext)
    if width and height and (width < _MIN_IMAGE_DIM or height < _MIN_IMAGE_DIM):
        return None
    alt = el.get("alt") if tag == "img" else None
    return state.next_image_box(image_data=data, image_ext=ext, alt=alt, width=width, height=height)


def _flush_inline_buffer(buffer: list[str], boxes: list[Box], state: _WalkState) -> None:
    if not buffer:
        return
    text = _WS_RE.sub(" ", "".join(buffer)).strip()
    buffer.clear()
    if text:
        boxes.append(state.next_box("text", text))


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
    buffer: list[str] = []
    if el.text:
        buffer.append(el.text)
    for child in el:
        if _is_recognized_container_child(child):
            _flush_inline_buffer(buffer, boxes, state)
            _walk_element(child, boxes, state, book, base_href)
        else:
            tag = _tagname(child)
            if tag == "br":
                buffer.append(" ")
            elif tag:
                inline_text = _flatten_text(child)
                if inline_text:
                    buffer.append(inline_text)
        if child.tail:
            buffer.append(child.tail)
    _flush_inline_buffer(buffer, boxes, state)


def _walk_element(el, boxes: list[Box], state: _WalkState, book=None, base_href: str = "") -> None:
    tag = _tagname(el)
    if not tag or tag in ("script", "style", "head"):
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
        text = _flatten_text(el)
        if text:
            boxes.append(state.next_box("footnote", text))
        return

    if tag == "section" and (types & _METADATA_EPUB_TYPES):
        text = _flatten_text(el)
        if text:
            boxes.append(state.next_box("metadata", text))
        return

    if tag in _HEADING_TAGS:
        text = _flatten_text(el)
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
        boxes.append(state.next_box(kind, text, header_level=header_level, fontsize=fontsize, bold=bold))
        return

    if tag == "figcaption":
        text = _flatten_text(el)
        if text:
            boxes.append(state.next_box("caption", text))
        return

    if tag == "p":
        text = _flatten_text(el)
        if not text:
            return
        kind = "caption" if "caption" in _class_tokens(el) else "text"
        boxes.append(state.next_box(kind, text))
        return

    if tag == "li":
        text = _flatten_text(el)
        if text:
            boxes.append(state.next_box("list-item", text))
        return

    if tag == "table":
        text = _walk_table(el)
        if text:
            boxes.append(state.next_box("table", text, has_table=True))
        return

    if tag in ("pre", "code"):
        text = _flatten_text(el)
        if text:
            boxes.append(state.next_box("text", text))
        return

    if tag == "div":
        if any(_tagname(d) in _BLOCK_TAGS for d in el.iter() if d is not el):
            _walk_mixed_content(el, boxes, state, book, base_href)
        else:
            text = _flatten_text(el)
            if text:
                boxes.append(state.next_box("text", text))
        return

    if tag in ("section", "aside", "ul", "ol", "figure", "body", "html", "blockquote", "svg"):
        _walk_mixed_content(el, boxes, state, book, base_href)
        return

    # Unrecognized block-level tag (or an inline tag that somehow appears
    # as a direct block child in malformed markup): ignore rather than
    # guess -- its text would otherwise double up with an ancestor's
    # flattened text if one gets picked up higher in the tree.
    return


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


def _flatten_toc(nodes, file_to_page: dict[str, int], level: int = 1, toc_anchors: dict | None = None) -> list[tuple[int, str, int]]:
    """Flatten ebooklib's ``book.toc`` (a mixed list of ``epub.Link`` leaves
    and ``(epub.Section, children)`` tuples -- the same shape regardless of
    whether it was sourced from the EPUB3 nav document or an EPUB2 NCX, see
    ebooklib's own ``_parse_nav``/``_parse_ncx``) into ``(level, title,
    1-based page)`` triples, matching the PDF-outline tuple shape
    ``extract.get_toc`` already produces. Also records anchors in toc_anchors
    dict as {title: (page_1based, fragment)} when hrefs contain fragments."""
    if toc_anchors is None:
        toc_anchors = {}
    out: list[tuple[int, str, int]] = []
    for node in nodes or []:
        if isinstance(node, tuple):
            section, children = node
            href = getattr(section, "href", "") or ""
            if href:
                result = _resolve_href_page(href, file_to_page)
                if result is not None:
                    page, fragment = result
                    out.append((level, section.title, page))
                    if fragment:
                        toc_anchors[section.title] = (page, fragment)
            out.extend(_flatten_toc(children, file_to_page, level + 1, toc_anchors))
        else:
            result = _resolve_href_page(node.href, file_to_page)
            if result is not None:
                page, fragment = result
                out.append((level, node.title, page))
                if fragment:
                    toc_anchors[node.title] = (page, fragment)
    return out


class _TolerantEpubReader(epub.EpubReader):
    """``ebooklib.epub.EpubReader`` with one behavior change: a corrupt
    zip entry (``zipfile.BadZipFile``, e.g. ``Bad CRC-32 for file
    'images/00074.gif'`` -- some real-world EPUBs ship one truncated/
    corrupted image without the rest of the file being invalid) becomes an
    empty-bytes manifest item instead of aborting the whole book.
    ``EpubReader._load_manifest`` eagerly calls ``self.read_file(name)``
    for *every* manifest item while loading, so without this override one
    bad image would take down text extraction for the entire book.
    Everything else (options, defaults, control flow) is exactly
    ``epub.EpubReader`` -- only ``read_file`` is overridden."""

    def read_file(self, name):
        try:
            return super().read_file(name)
        except zipfile.BadZipFile:
            _log.warning("corrupt zip entry %r in %s -- treating as empty", name, self.file_name)
            return b""


def read_epub_tolerant(path: str | Path) -> "epub.EpubBook":
    """Drop-in replacement for ``ebooklib.epub.read_epub`` that survives a
    corrupt image entry (see ``_TolerantEpubReader``) instead of raising
    ``zipfile.BadZipFile`` and losing the whole book. Mirrors
    ``epub.read_epub``'s own body exactly (construct the reader, ``load()``,
    ``process()``) so behaviour is otherwise identical."""
    reader = _TolerantEpubReader(str(path))
    book = reader.load()
    reader.process()
    return book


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


def _check_not_drm(path: str | Path) -> None:
    """Raises ``ValueError`` if ``path`` (a zip/EPUB) has a
    ``META-INF/encryption.xml`` declaring real content-document DRM
    (Adobe ADEPT or any other whole-book encryption scheme) rather than
    just font obfuscation. Font obfuscation (IDPF/Adobe's algorithms,
    always applied only to embedded ``.ttf``/``.otf``/``.woff`` files) is
    completely legitimate and must not raise -- only an
    ``<EncryptedData>`` entry whose ``CipherReference URI`` names a
    non-font resource (a spine/content document, most commonly) means the
    book itself can't be read without removing DRM first."""
    try:
        with zipfile.ZipFile(str(path)) as zf:
            if "META-INF/encryption.xml" not in zf.namelist():
                return
            raw = zf.read("META-INF/encryption.xml")
    except (zipfile.BadZipFile, KeyError, OSError):
        return

    try:
        root = etree.fromstring(raw)
    except etree.XMLSyntaxError:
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
# `application/xml`/`text/xml`). ebooklib's own `_load_manifest` only
# builds an `EpubHtml` instance for `media-type="application/xhtml+xml"`
# -- anything else lands as a bare `EpubItem` (see
# `ebooklib/epub.py::EpubReader._load_manifest`'s final `else` branch), so
# a spine filter that only accepts `EpubHtml` silently drops the entire
# spine for such a book. Accept any spine item that's plausibly an HTML/
# XML content document by type or by extension.
_CONTENT_MEDIA_TYPES = {"application/xhtml+xml", "text/html", "application/xml", "text/xml"}
_CONTENT_EXTENSIONS = (".xhtml", ".html", ".htm", ".xml")


def _is_spine_content_item(item) -> bool:
    if isinstance(item, epub.EpubHtml):
        return True
    media_type = (getattr(item, "media_type", "") or "").lower()
    if media_type in _CONTENT_MEDIA_TYPES:
        return True
    file_name = (getattr(item, "file_name", "") or "").lower()
    return file_name.endswith(_CONTENT_EXTENSIONS)


def _first_metadata(book: epub.EpubBook, name: str) -> str:
    values = book.get_metadata("DC", name)
    return (values[0][0] or "").strip() if values else ""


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
    """
    path = str(path)
    _check_not_drm(path)
    book = read_epub_tolerant(path)

    spine_items = []
    for idref, _linear in book.spine:
        item = book.get_item_with_id(idref)
        if item is None or isinstance(item, epub.EpubNav):
            continue
        if not _is_spine_content_item(item):
            continue
        spine_items.append(item)

    file_to_page = {item.file_name: i + 1 for i, item in enumerate(spine_items)}

    state = _WalkState()
    pages: list[Page] = []
    for i, item in enumerate(spine_items):
        content = item.get_content()
        root = lxml_html.fromstring(content)
        body = root.find("body")
        boxes: list[Box] = []
        state.box_index = 0
        state.y = 0.0
        if body is not None:
            _walk_element(body, boxes, state, book, item.file_name)
        pages.append(Page(page_number=i, width=1000.0, height=1000.0, boxes=boxes))

    toc_anchors: dict = {}
    toc = _flatten_toc(book.toc, file_to_page, toc_anchors=toc_anchors)

    authors = [v[0].strip() for v in book.get_metadata("DC", "creator") if v[0]]
    metadata = {
        "format": "epub",
        "title": _first_metadata(book, "title"),
        "authors": authors,
        "language": _first_metadata(book, "language"),
    }
    if toc_anchors:
        metadata["toc_anchors"] = toc_anchors

    return RawDocument(
        page_count=len(pages),
        pages=pages,
        toc=toc,
        metadata=metadata,
    )
