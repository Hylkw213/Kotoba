"""A small, read-only EPUB container reader (EPUB 2 and EPUB 3).

Replaces EbookLib (AGPL-3.0+; Kotoba was PolyForm Noncommercial when this
was written, and is AGPL-3.0-or-later now, ADR 34). Only what ``epub.py``/``covers.py`` and the API's
KOReader sidecar actually use is implemented:

- ``META-INF/container.xml`` -> the OPF package document,
- the OPF manifest (id, href, media-type, properties), spine order and the
  ``<dc:title>``/``<dc:creator>``/``<dc:language>`` metadata plus the
  EPUB2 ``<meta name="cover" content="<item id>">`` cover declaration and
  the EPUB2 ``<guide><reference type="..." href="...">`` entries,
- the table of contents: the EPUB3 nav document's ``<nav epub:type="toc">``
  if the book has one, else the EPUB2 NCX ``navMap`` -- the same
  precedence EbookLib used (nav wins whenever a nav document has a toc
  ``<nav>``, even an empty one: ``samples/outline-notoc.epub`` relies on
  exactly that),
- reading a manifest item's bytes, lazily.

Everything is addressed by **zip path** (the full archive member name,
e.g. ``"OEBPS/Text/ch1.xhtml"``): every href -- manifest (relative to the
OPF), TOC (relative to the nav/NCX document), ``<img src>`` (relative to
the content document) -- is percent-decoded, fragment-split and resolved
against its own base with ``posixpath`` before lookup.

Safety: nothing is ever extracted to disk; hrefs that are absolute, carry
a URL scheme (``http:``, ``data:``, ...) or climb out of the archive root
(``../../etc/passwd``) resolve to ``None`` rather than to a member name;
every member read is capped (``MAX_ENTRY_BYTES``, plus a smaller
``MAX_XML_BYTES`` for container/OPF/NCX/nav documents, plus a cumulative
``MAX_TOTAL_BYTES`` per book): the declared size is checked before
decompressing anything, and the decompressed stream is read with a hard
cap as well (``zipfile`` already refuses to yield more than the declared
size, so this is belt and braces), so a zip bomb fails fast with
``EpubError`` instead of exhausting memory. XML is parsed with lxml
with entity resolution and network access disabled (no XXE, no
billion-laughs expansion) but in ``recover`` mode, matching the
tolerance real-world OPFs need.

Corrupt-member tolerance (carried over from the old ``_TolerantEpubReader``
wrapper around EbookLib): a member whose data fails its CRC check (some
real EPUBs ship one truncated image) reads as ``b""`` with a warning
instead of failing the whole book; a manifest item whose file is missing
likewise reads as ``b""``. A file that isn't a zip at all, or has no
locatable OPF, raises ``EpubError`` (a ``ValueError``) with a message fit
for the UI.
"""

from __future__ import annotations

import logging
import posixpath
import re
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from lxml import etree  # pyright: ignore[reportAttributeAccessIssue] -- compiled, ships no types
from lxml import html as lxml_html

_log = logging.getLogger(__name__)

# Caps on decompressed sizes. A real EPUB's biggest member is a full-page
# image or an audio/video file (never read by us); 64 MiB is far above any
# legitimate content document or image we embed.
MAX_ENTRY_BYTES = 64 * 1024 * 1024
MAX_XML_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 1024 * 1024 * 1024
MAX_ENTRIES = 100_000

_NS_CONTAINER = "urn:oasis:names:tc:opendocument:xmlns:container"
_NS_DC = "http://purl.org/dc/elements/1.1/"
_NS_NCX = "http://www.daisy.org/z3986/2005/ncx/"

_OPF_MEDIA_TYPE = "application/oebps-package+xml"
_NCX_MEDIA_TYPE = "application/x-dtbncx+xml"
_XHTML_MEDIA_TYPE = "application/xhtml+xml"

_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
_XML_DECL_ENCODING_RE = re.compile(rb"""^\s*<\?xml[^>]*?encoding\s*=\s*["']([A-Za-z0-9._\-]+)["']""")


class EpubError(ValueError):
    """The file can't be read as an EPUB at all (not a zip, no OPF,
    unparseable package document, over the size caps)."""


@dataclass(frozen=True)
class ManifestItem:
    id: str
    path: str  # full zip member name, decoded and normalized
    media_type: str  # lower-cased; "image/jpg" normalized to "image/jpeg"
    properties: frozenset[str]

    @property
    def is_nav(self) -> bool:
        return self.media_type == _XHTML_MEDIA_TYPE and "nav" in self.properties

    @property
    def is_cover_image(self) -> bool:
        return "cover-image" in self.properties


@dataclass
class TocEntry:
    """One TOC node. ``href`` is ``"<zip path>"`` or ``"<zip path>#<frag>"``
    (``""`` for a heading-only node, e.g. an EPUB3 ``<li><span>`` group),
    ``title`` exactly as the source spelled it (not stripped)."""

    title: str
    href: str
    children: list["TocEntry"] = field(default_factory=list)


def _xml_parser() -> etree.XMLParser:
    return etree.XMLParser(
        recover=True,
        resolve_entities=False,
        no_network=True,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
    )


def _parse_xml(data: bytes, what: str) -> etree._Element:
    try:
        root = etree.fromstring(data, _xml_parser())
    except etree.XMLSyntaxError as exc:
        raise EpubError(f"This EPUB's {what} is not valid XML ({exc})") from None
    if root is None:
        raise EpubError(f"This EPUB's {what} is empty or not valid XML")
    return root


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _html_encoding(data: bytes) -> str:
    """Encoding for an (X)HTML content document: BOM, then the XML
    declaration, else UTF-8 (the EPUB spec requires UTF-8 or UTF-16, so
    UTF-8 is the right default -- libxml2's HTML parser would otherwise
    guess ISO-8859-1 for a declaration-less document)."""
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    m = _XML_DECL_ENCODING_RE.match(data[:200])
    if m:
        enc = m.group(1).decode("ascii").lower()
        try:
            "".encode(enc)
            return enc
        except LookupError:
            pass
    return "utf-8"


def parse_html_document(data: bytes):
    """Parse an (X)HTML content document with ``lxml.html`` (so the XHTML
    default namespace is resolved away and ``epub:type`` reads as a plain
    attribute key -- see ``epub.py``'s module docstring), decoding it per
    ``_html_encoding``. Returns the root ``<html>`` element."""
    parser = lxml_html.HTMLParser(encoding=_html_encoding(data))
    return lxml_html.fromstring(data, parser=parser)


def resolve_href(base_path: str, href: str) -> tuple[str, str | None] | None:
    """Resolves ``href`` (as written inside the archive member
    ``base_path``) to ``(zip path, fragment or None)``. ``None`` for an
    empty/fragment-only href, an external or ``data:`` URL, an absolute
    path, or one that would climb out of the archive root."""
    if not href:
        return None
    href = href.strip()
    path_part, _, fragment = href.partition("#")
    if not path_part or _SCHEME_RE.match(path_part) or path_part.startswith("/"):
        return None
    path_part = path_part.split("?", 1)[0]
    decoded = unquote(path_part)
    if "\x00" in decoded or "\\" in decoded:
        return None
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(base_path), decoded))
    if joined in (".", "..") or joined.startswith(("../", "/")):
        return None
    return joined, (unquote(fragment) if fragment else None)


class EpubBook:
    """An open EPUB. Use as a context manager (or call ``close()``): item
    bytes are read lazily from the still-open archive."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        try:
            self._zf = zipfile.ZipFile(self.path, "r")
        except zipfile.BadZipFile:
            raise EpubError("This file is not a valid EPUB (it isn't a zip archive, or it is truncated)") from None
        except zipfile.LargeZipFile:
            raise EpubError("This EPUB is too large to read") from None
        try:
            self._load()
        except BaseException:
            self._zf.close()
            raise

    # -- context manager ---------------------------------------------------

    def close(self) -> None:
        self._zf.close()

    def __enter__(self) -> "EpubBook":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- raw member access -------------------------------------------------

    def has_member(self, name: str) -> bool:
        return name in self._members

    def read_member(self, name: str, *, limit: int | None = None, strict: bool = False) -> bytes | None:
        """Decompressed bytes of archive member ``name``, or ``None`` if
        there is no such member. A member over ``limit`` (measured while
        streaming, not from the header) raises ``EpubError``. A CRC/
        decompression failure raises ``EpubError`` when ``strict`` (the
        package documents we can't do without), else logs and returns
        ``b""``."""
        if limit is None:
            limit = MAX_ENTRY_BYTES
        info = self._members.get(name)
        if info is None:
            return None
        if info.file_size > limit:
            raise EpubError(f"EPUB member {name!r} is too large ({info.file_size} bytes)")
        budget = min(limit, MAX_TOTAL_BYTES - self._bytes_read)
        if info.file_size > budget:
            raise EpubError(f"This EPUB decompresses to more than {MAX_TOTAL_BYTES} bytes in total")
        try:
            with self._zf.open(info) as fh:
                data = fh.read(budget + 1)
        except (
            zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError, NotImplementedError, RuntimeError, zlib.error,
        ) as exc:
            # RuntimeError: encrypted member (zip-level password). zlib.error:
            # a damaged deflate stream ("invalid distance too far back").
            if strict:
                raise EpubError(f"This EPUB is damaged: can't read {name!r} ({exc})") from None
            _log.warning("corrupt zip entry %r in %s -- treating as empty (%s)", name, self.path, exc)
            return b""
        if len(data) > budget:
            raise EpubError(f"EPUB member {name!r} decompresses to more than {budget} bytes")
        self._bytes_read += len(data)
        return data

    def read(self, item: ManifestItem) -> bytes:
        """An item's bytes; ``b""`` if its file is missing or corrupt."""
        data = self.read_member(item.path)
        if data is None:
            _log.warning("manifest item %r (%s) missing from %s", item.id, item.path, self.path)
            return b""
        return data

    # -- lookups -------------------------------------------------------------

    def get_item_with_id(self, item_id: str) -> ManifestItem | None:
        return self._by_id.get(item_id)

    def get_item_with_path(self, path: str) -> ManifestItem | None:
        return self._by_path.get(path)

    # -- loading -------------------------------------------------------------

    def _load(self) -> None:
        infos = self._zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise EpubError(f"This EPUB has too many files ({len(infos)})")
        self._members: dict[str, zipfile.ZipInfo] = {}
        for info in infos:
            if not info.is_dir():
                self._members.setdefault(info.filename, info)
        self._bytes_read = 0

        self.opf_path = self._find_opf_path()
        opf_data = self.read_member(self.opf_path, limit=MAX_XML_BYTES, strict=True)
        assert opf_data is not None  # `strict` raises instead
        opf = _parse_xml(opf_data, "package document (OPF)")
        if _local(opf.tag) != "package":
            raise EpubError("This EPUB's package document (OPF) has no <package> element")

        self.items: list[ManifestItem] = []
        self._by_id: dict[str, ManifestItem] = {}
        self._by_path: dict[str, ManifestItem] = {}
        self._load_manifest(opf)
        self.spine: list[tuple[ManifestItem, bool]] = []
        ncx_id = self._load_spine(opf)
        self._load_metadata(opf)
        self.guide: dict[str, str] = self._load_guide(opf)
        self.toc: list[TocEntry] = self._load_toc(ncx_id)

    def _find_opf_path(self) -> str:
        container = self.read_member("META-INF/container.xml", limit=MAX_XML_BYTES, strict=True)
        if container is not None:
            root = _parse_xml(container, "META-INF/container.xml")
            candidates = [
                el for el in root.iter() if _local(el.tag) == "rootfile" and el.get("full-path")
            ]
            # Prefer the declared OPF media type, but accept any rootfile.
            candidates.sort(key=lambda el: el.get("media-type") != _OPF_MEDIA_TYPE)
            for el in candidates:
                full_path = el.get("full-path", "").strip().lstrip("/")
                resolved = resolve_href("", full_path)
                if resolved and resolved[0] in self._members:
                    return resolved[0]
        # No (usable) container.xml: fall back to the archive's only .opf.
        opfs = [n for n in self._members if n.lower().endswith(".opf")]
        if len(opfs) == 1:
            _log.warning("%s: no usable META-INF/container.xml, using %s", self.path, opfs[0])
            return opfs[0]
        if container is None:
            raise EpubError("This EPUB is missing META-INF/container.xml and its package document (OPF)")
        raise EpubError("This EPUB's container.xml doesn't point at a package document (OPF) inside the file")

    def _load_manifest(self, opf) -> None:
        manifest = next((el for el in opf if _local(el.tag) == "manifest"), None)
        if manifest is None:
            raise EpubError("This EPUB's package document (OPF) has no <manifest>")
        for el in manifest:
            if _local(el.tag) != "item":
                continue
            item_id = el.get("id") or ""
            resolved = resolve_href(self.opf_path, el.get("href") or "")
            if not item_id or resolved is None:
                continue
            media_type = (el.get("media-type") or "").strip().lower()
            if media_type == "image/jpg":
                media_type = "image/jpeg"
            item = ManifestItem(
                id=item_id,
                path=resolved[0],
                media_type=media_type,
                properties=frozenset((el.get("properties") or "").split()),
            )
            self.items.append(item)
            self._by_id.setdefault(item_id, item)
            self._by_path.setdefault(item.path, item)

    def _load_spine(self, opf) -> str:
        spine = next((el for el in opf if _local(el.tag) == "spine"), None)
        if spine is None:
            return ""
        for el in spine:
            if _local(el.tag) != "itemref":
                continue
            item = self._by_id.get(el.get("idref") or "")
            if item is not None:
                self.spine.append((item, (el.get("linear") or "yes").strip().lower() != "no"))
        return spine.get("toc") or ""

    def _load_metadata(self, opf) -> None:
        self.dc: dict[str, list[str]] = {}
        self.cover_meta_ids: list[str] = []
        # Every OPF <meta> as (attributes, text), for series info
        # (calibre:series, EPUB3 belongs-to-collection) -- see metadata.py.
        self.meta_elements: list[tuple[dict[str, str], str]] = []
        metadata = next((el for el in opf if _local(el.tag) == "metadata"), None)
        if metadata is None:
            return
        # .iter() rather than direct children: tolerates the OPF 1.x
        # <dc-metadata>/<x-metadata> wrappers some old EPUB2 files carry.
        for el in metadata.iter():
            if not isinstance(el.tag, str):
                continue
            if el.tag.startswith("{" + _NS_DC + "}"):
                self.dc.setdefault(_local(el.tag), []).append(el.text or "")
            elif _local(el.tag) == "meta":
                self.meta_elements.append((dict(el.attrib), (el.text or "").strip()))
                if el.get("name") == "cover" and el.get("content"):
                    self.cover_meta_ids.append(el.get("content"))

    def metadata_values(self, name: str) -> list[str]:
        """Raw text of every ``<dc:{name}>`` element, in document order."""
        return list(self.dc.get(name, []))

    def _load_guide(self, opf) -> dict[str, str]:
        """The EPUB2 OPF ``<guide>``: ``<reference type="..." href="..."/>``
        entries, as a map from reference type (lower-cased) to its raw
        ``href`` -- unresolved, exactly as written, the same convention
        ``<item href>`` is stored before ``resolve_href`` is applied to it
        against ``opf_path``. The first reference of a given type wins
        (mirrors ``_load_metadata``'s ``cover_meta_ids`` precedence);
        there is at most one ``type="cover"`` in a well-formed guide
        anyway."""
        guide: dict[str, str] = {}
        el = next((el for el in opf if _local(el.tag) == "guide"), None)
        if el is None:
            return guide
        for ref in el:
            if _local(ref.tag) != "reference":
                continue
            ref_type = (ref.get("type") or "").strip().lower()
            href = ref.get("href") or ""
            if ref_type and href:
                guide.setdefault(ref_type, href)
        return guide

    # -- table of contents ---------------------------------------------------

    def _load_toc(self, ncx_id: str) -> list[TocEntry]:
        nav_item = next((it for it in self.items if it.is_nav), None)
        if nav_item is not None:
            toc = self._parse_nav(nav_item)
            if toc is not None:
                return toc
        ncx_item = self._by_id.get(ncx_id) if ncx_id else None
        if ncx_item is None:
            ncx_item = next((it for it in self.items if it.media_type == _NCX_MEDIA_TYPE), None)
        if ncx_item is not None:
            return self._parse_ncx(ncx_item)
        return []

    def _parse_nav(self, nav_item: ManifestItem) -> list[TocEntry] | None:
        """The nav document's toc ``<nav>`` as entries, or ``None`` if the
        document has no toc ``<nav>`` at all (caller then tries the NCX)."""
        data = self.read_member(nav_item.path, limit=MAX_XML_BYTES)
        if not data:
            return None
        try:
            root = parse_html_document(data)
        except (etree.ParserError, ValueError):
            return None
        navs = list(root.iter("nav"))
        # Prefer the spec's epub:type="toc"; fall back to any attribute
        # whose value is exactly "toc" (EbookLib's `//nav[@*='toc']`, which
        # sloppy nav documents with only `id="toc"` rely on).
        nav = next((el for el in navs if "toc" in (el.get("epub:type") or "").split()), None)
        if nav is None:
            nav = next((el for el in navs if "toc" in el.attrib.values()), None)
        if nav is None:
            return None
        ol = nav.find("ol")
        return self._parse_nav_list(ol, nav_item.path) if ol is not None else []

    def _parse_nav_list(self, ol, base: str, depth: int = 0) -> list[TocEntry]:
        out: list[TocEntry] = []
        if depth > 64:
            return out
        for li in ol.findall("li"):
            sub = li.find("ol")
            link = li.find("a")
            href = self._toc_href(base, link.get("href") if link is not None else "")
            if sub is not None:
                heading = next((c for c in li if isinstance(c.tag, str)), None)
                title = heading.text_content() if heading is not None else ""
                out.append(TocEntry(title, href, self._parse_nav_list(sub, base, depth + 1)))
            elif link is not None and link.get("href"):
                out.append(TocEntry(link.text_content(), href))
        return out

    def _parse_ncx(self, ncx_item: ManifestItem) -> list[TocEntry]:
        data = self.read_member(ncx_item.path, limit=MAX_XML_BYTES)
        if not data:
            return []
        try:
            root = etree.fromstring(data, _xml_parser())
        except etree.XMLSyntaxError:
            return []
        if root is None:
            return []
        nav_map = next((el for el in root if _local(el.tag) == "navMap"), None)
        if nav_map is None:
            return []
        return self._parse_nav_points(nav_map, ncx_item.path)

    def _parse_nav_points(self, parent, base: str, depth: int = 0) -> list[TocEntry]:
        out: list[TocEntry] = []
        if depth > 64:
            return out
        for point in parent:
            if _local(point.tag) != "navPoint":
                continue
            title, src = "", ""
            for child in point:
                name = _local(child.tag)
                if name == "navLabel":
                    text_el = next((c for c in child if _local(c.tag) == "text"), None)
                    if text_el is None:
                        text_el = next((c for c in child if isinstance(c.tag, str)), None)
                    title = (text_el.text or "") if text_el is not None else ""
                elif name == "content":
                    src = child.get("src") or ""
            out.append(TocEntry(title, self._toc_href(base, src), self._parse_nav_points(point, base, depth + 1)))
        return out

    @staticmethod
    def _toc_href(base: str, href: str | None) -> str:
        resolved = resolve_href(base, href or "")
        if resolved is None:
            return ""
        path, fragment = resolved
        return f"{path}#{fragment}" if fragment else path


def open_epub(path: str | Path) -> EpubBook:
    """Open and parse the package structure of the EPUB at ``path``.
    Raises ``EpubError`` if it isn't a readable EPUB; ``OSError`` if the
    file itself can't be opened."""
    return EpubBook(path)
