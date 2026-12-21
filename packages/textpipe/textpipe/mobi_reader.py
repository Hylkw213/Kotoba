"""A small, read-only MOBI (Kindle / Mobipocket) reader.

``MobiBook`` offers the same attributes and methods as
``epub_reader.EpubBook`` (``items``, ``spine``, ``toc``, ``guide``,
``read()``, ``metadata_values()``, ...), so ``epub.py``, ``covers.py``,
``metadata.py`` and ``body_start.py`` work on either without knowing which
one they got; ``ebook.open_book`` picks the class.

A ``.mobi`` is a Palm database: numbered records, the first of which
describes the book. Two very different books can be inside, and a file made
by kindlegen often has both:

- **MOBI 6** (and older): one long HTML document. Links are byte offsets
  (``<a filepos=0000012345>``), images are record numbers
  (``<img recindex="00001">``), chapters are only separated by
  ``<mbp:pagebreak/>``. It is cut into one part per page break, and at every
  table-of-contents target, so that each chapter starts its own "page" the
  way an EPUB's spine documents do.
- **KF8** ("version 8"): an EPUB in disguise. The XHTML files are stored as
  *skeletons* plus *fragments* to insert into them, links are
  ``kindle:pos:fid:...`` and images ``kindle:embed:...``. Preferred when
  present, as it keeps the original markup.

Text is stored plain, PalmDOC-compressed (an LZ77 variant) or
HUFF/CDIC-compressed (Huffman codes into a phrase dictionary).

DRM is detected and refused, never removed. The file is untrusted: every
offset is bounds-checked through ``_Pdb.record``/``struct`` (a bad one
raises ``MobiError``), the decompressed text is capped, and nothing is
written to disk.
"""

from __future__ import annotations

import html
import logging
import re
import struct
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path

from lxml import etree  # pyright: ignore[reportAttributeAccessIssue] -- compiled, ships no types
from lxml import html as lxml_html

from .epub_reader import ManifestItem, TocEntry, parse_html_document

_log = logging.getLogger(__name__)

# The longest books are a few MB of markup; this only stops a decompression
# bomb.
MAX_TEXT_BYTES = 256 * 1024 * 1024
MAX_INDEX_ENTRIES = 500_000

MOBI_MAGIC = b"BOOKMOBI"  # PDB type + creator
MOBI_MAGIC_OFFSET = 60

_NONE = 0xFFFFFFFF
_XHTML = "application/xhtml+xml"

_DAMAGED = "This MOBI file is damaged and cannot be read"
_DRM = "This MOBI is DRM-protected and cannot be read — remove the DRM or use a different copy"

# EXTH (metadata) record types
_EXTH_AUTHOR = 100
_EXTH_KF8_BOUNDARY = 121
_EXTH_KF8_COVER_URI = 129
_EXTH_COVER_OFFSET = 201
_EXTH_TITLE = 503
_EXTH_LANGUAGE = 524

_IMAGE_MAGIC = (
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"GIF8", "image/gif", "gif"),
)


class MobiError(ValueError):
    """The file can't be read as a MOBI book (damaged, DRM-protected, or a
    Kindle format without readable text). The message is fit for the UI."""


def is_mobi_header(head: bytes) -> bool:
    """True if ``head`` (a file's first 68 bytes or more) is a MOBI's."""
    return head[MOBI_MAGIC_OFFSET : MOBI_MAGIC_OFFSET + len(MOBI_MAGIC)] == MOBI_MAGIC


# --------------------------------------------------------------------------
# Container and compression
# --------------------------------------------------------------------------


class _Pdb:
    """The Palm database: random access to its numbered records."""

    def __init__(self, path: str | Path):
        self._fh = open(path, "rb")
        try:
            head = self._fh.read(78)
            if not is_mobi_header(head) or len(head) < 78:
                raise MobiError("This file is not a valid MOBI book")
            count = struct.unpack_from(">H", head, 76)[0]
            table = self._fh.read(count * 8)
            if len(table) < count * 8 or count == 0:
                raise MobiError(_DAMAGED)
            size = self._fh.seek(0, 2)
            self._offsets = [struct.unpack_from(">L", table, i * 8)[0] for i in range(count)] + [size]
        except BaseException:
            self._fh.close()
            raise

    def __len__(self) -> int:
        return len(self._offsets) - 1

    def record(self, i: int, limit: int | None = None) -> bytes:
        """Record ``i`` (its first ``limit`` bytes)."""
        if not 0 <= i < len(self):
            raise MobiError(_DAMAGED)
        start, end = self._offsets[i], self._offsets[i + 1]
        if end < start or end > self._offsets[-1]:
            raise MobiError(_DAMAGED)
        self._fh.seek(start)
        return self._fh.read(end - start if limit is None else min(limit, end - start))

    def close(self) -> None:
        self._fh.close()


def _palmdoc_decompress(data: bytes) -> bytes:
    out = bytearray()
    i, n = 0, len(data)
    while i < n:
        c = data[i]
        i += 1
        if 1 <= c <= 8:  # the next c bytes as they are
            out += data[i : i + c]
            i += c
        elif c < 0x80:
            out.append(c)
        elif c >= 0xC0:  # a space and a character
            out.append(0x20)
            out.append(c ^ 0x80)
        else:  # 11-bit distance, 3-bit length: copy from the output
            if i >= n:
                break
            pair = (c << 8) | data[i]
            i += 1
            distance, length = (pair >> 3) & 0x7FF, (pair & 7) + 3
            if not 0 < distance <= len(out):
                raise MobiError(_DAMAGED)
            for _ in range(length):  # may overlap what it is writing
                out.append(out[-distance])
    return bytes(out)


class _HuffCdic:
    """HUFF/CDIC: Huffman codes, each standing for a dictionary phrase,
    which may itself be compressed the same way."""

    _MAX_DEPTH = 32

    def __init__(self, huff: bytes, cdics: list[bytes]):
        if huff[:4] != b"HUFF":
            raise MobiError(_DAMAGED)
        off1, off2 = struct.unpack_from(">LL", huff, 8)
        # By a code's first 8 bits: (length, is it complete, highest code).
        self._fast = []
        for v in struct.unpack_from(">256L", huff, off1):
            length = v & 0x1F
            if length == 0:
                raise MobiError(_DAMAGED)
            self._fast.append((length, bool(v & 0x80), (((v >> 8) + 1) << (32 - length)) - 1))
        # For longer codes, per length 1..32: lowest and highest code.
        limits = struct.unpack_from(">64L", huff, off2)
        self._low = [0] + [limits[i * 2] << (31 - i) for i in range(32)]
        self._high = [0] + [((limits[i * 2 + 1] + 1) << (31 - i)) - 1 for i in range(32)]

        self._phrases: list[tuple[bytes, bool]] = []  # (bytes, is it plain)
        for cdic in cdics:
            if cdic[:4] != b"CDIC":
                raise MobiError(_DAMAGED)
            total, bits = struct.unpack_from(">LL", cdic, 8)
            count = min(1 << min(bits, 31), total - len(self._phrases))
            if count <= 0:
                continue
            for off in struct.unpack_from(f">{count}H", cdic, 16):
                size = struct.unpack_from(">H", cdic, 16 + off)[0]
                start = 18 + off
                self._phrases.append((cdic[start : start + (size & 0x7FFF)], bool(size & 0x8000)))

    def decompress(self, data: bytes, depth: int = 0) -> bytes:
        if depth > self._MAX_DEPTH:
            raise MobiError(_DAMAGED)
        out = bytearray()
        bits_left = len(data) * 8
        stream = int.from_bytes(data + b"\0" * 8, "big") if len(data) < 64 else None
        total_bits = bits_left + 64
        pos = 0
        while True:
            # The next 32 bits.
            if stream is not None:
                code = (stream >> (total_bits - pos - 32)) & 0xFFFFFFFF
            else:
                byte, shift = pos >> 3, pos & 7
                window = int.from_bytes(data[byte : byte + 5].ljust(5, b"\0"), "big")
                code = (window >> (8 - shift)) & 0xFFFFFFFF
            length, complete, high = self._fast[code >> 24]
            if not complete:
                while code < self._low[length]:
                    length += 1
                    if length > 32:
                        raise MobiError(_DAMAGED)
                high = self._high[length]
            pos += length
            bits_left -= length
            if bits_left < 0:
                return bytes(out)
            index = (high - code) >> (32 - length)
            if not 0 <= index < len(self._phrases):
                raise MobiError(_DAMAGED)
            phrase, plain = self._phrases[index]
            if not plain:
                self._phrases[index] = (b"", True)  # a phrase can't contain itself
                phrase = self.decompress(phrase, depth + 1)
                self._phrases[index] = (phrase, True)
            out += phrase
            if len(out) > MAX_TEXT_BYTES:
                raise MobiError(_DAMAGED)


def _strip_trailing(record: bytes, flags: int) -> bytes:
    """Removes the extra data after a text record's compressed text: one
    entry per set bit of ``flags``, each ending in its own size."""
    for bit in range(15, 0, -1):
        if not flags & (1 << bit) or not record:
            continue
        size = 0
        for b in record[-4:]:
            if b & 0x80:
                size = 0
            size = (size << 7) | (b & 0x7F)
        record = record[: max(0, len(record) - size)]
    if flags & 1 and record:  # the rest of a character split between records
        record = record[: max(0, len(record) - (record[-1] & 3) - 1)]
    return record


# --------------------------------------------------------------------------
# Headers and index tables
# --------------------------------------------------------------------------


class _Header:
    """One book's record 0. A file with both formats has two; ``base`` is
    where this one's records start (record numbers inside it are relative)."""

    def __init__(self, pdb: _Pdb, base: int):
        self.pdb, self.base = pdb, base
        data = pdb.record(base)
        if len(data) < 132 or data[16:20] != b"MOBI":
            raise MobiError(_DAMAGED)
        self.compression, _, _, self.text_records, _, self.encryption = struct.unpack_from(">HHLHHH", data)
        header_length, _type, codepage, _uid, self.version = struct.unpack_from(">5L", data, 20)
        self.encoding = "utf-8" if codepage == 65001 else "cp1252"
        end = 16 + header_length

        def field(offset: int) -> int:
            """A header field, or "not set" if this header is too old for it."""
            return struct.unpack_from(">L", data, offset)[0] if offset + 4 <= min(end, len(data)) else _NONE

        self.first_image = field(108)
        self.huff_record, self.huff_count = field(112), field(116)
        # A version-5 header is long enough for this field but doesn't use it.
        flags = field(240)
        self.trailing_flags = flags & 0xFFFF if flags != _NONE and self.version >= 5 else 0
        self.ncx_index = field(244)
        kf8 = self.version == 8
        # With one "flow" there is no table, and the field means something else.
        self.fdst_record = field(192) if kf8 and 1 < field(196) < _NONE else _NONE
        self.fragment_index = field(248) if kf8 else _NONE
        self.skeleton_index = field(252) if kf8 else _NONE
        self.guide_index = field(260) if kf8 else _NONE

        name_offset, name_length = struct.unpack_from(">LL", data, 84)
        self.full_name = self.decode(data[name_offset : name_offset + name_length])
        self.exth: dict[int, list[bytes]] = {}
        if struct.unpack_from(">L", data, 128)[0] & 0x40 and data[end : end + 4] == b"EXTH":
            count = struct.unpack_from(">L", data, end + 8)[0]
            pos = end + 12
            for _ in range(count):
                if pos + 8 > len(data):
                    break
                kind, size = struct.unpack_from(">LL", data, pos)
                if size < 8:
                    break
                self.exth.setdefault(kind, []).append(data[pos + 8 : pos + size])
                pos += size

    def record(self, i: int) -> bytes:
        return self.pdb.record(self.base + i)

    def decode(self, raw: bytes) -> str:
        return raw.decode(self.encoding, "replace").strip("\0")

    def exth_text(self, kind: int) -> list[str]:
        values = (html.unescape(self.decode(v)).strip() for v in self.exth.get(kind, []))
        return [v for v in values if v]

    def exth_int(self, kind: int) -> int | None:
        raw = self.exth.get(kind, [b""])[0]
        value = int.from_bytes(raw, "big") if len(raw) == 4 else _NONE
        return None if value == _NONE else value

    def text(self) -> bytes:
        if self.compression == 1:
            decompress = bytes
        elif self.compression == 2:
            decompress = _palmdoc_decompress
        elif self.compression == 17480:
            if self.huff_count < 2 or self.huff_count > len(self.pdb):
                raise MobiError(_DAMAGED)
            records = [self.record(self.huff_record + i) for i in range(self.huff_count)]
            decompress = _HuffCdic(records[0], records[1:]).decompress
        else:
            raise MobiError("This MOBI uses an unknown kind of compression")
        out = bytearray()
        for i in range(1, self.text_records + 1):
            out += decompress(_strip_trailing(self.record(i), self.trailing_flags))
            if len(out) > MAX_TEXT_BYTES:
                raise MobiError("This MOBI is too large to read")
        return bytes(out)


def _varint(data: bytes, pos: int) -> tuple[int, int]:
    """(value, next position): 7 bits per byte, the last one has its high
    bit set."""
    value = 0
    for _ in range(5):
        b = data[pos]
        pos += 1
        value = (value << 7) | (b & 0x7F)
        if b & 0x80:
            break
    return value, pos


@dataclass
class _IndexEntry:
    name: bytes
    tags: dict[int, list[int]]

    def value(self, tag: int, i: int = 0) -> int | None:
        values = self.tags.get(tag, [])
        return values[i] if i < len(values) else None


class _Index:
    """An INDX table (contents, skeletons, fragments, guide): named entries
    with numbered tags, plus a pool of strings they point into."""

    def __init__(self, header: _Header, record: int):
        self._header = header
        main = header.record(record)
        if main[:4] != b"INDX":
            raise MobiError(_DAMAGED)
        tagx = struct.unpack_from(">L", main, 4)[0]
        data_records = struct.unpack_from(">L", main, 24)[0]
        string_records = struct.unpack_from(">L", main, 52)[0]
        if main[tagx : tagx + 4] != b"TAGX":
            raise MobiError(_DAMAGED)
        tagx_end, self._control_bytes = struct.unpack_from(">LL", main, tagx + 4)
        table = main[tagx + 12 : tagx + tagx_end]
        self._tagx = [tuple(table[i : i + 4]) for i in range(0, len(table) - 3, 4)]

        self.entries: list[_IndexEntry] = []
        for i in range(1, data_records + 1):
            self._read_entries(header.record(record + i))
        self._strings = [header.record(record + data_records + 1 + i) for i in range(string_records)]

    def _read_entries(self, data: bytes) -> None:
        if data[:4] != b"INDX":
            raise MobiError(_DAMAGED)
        idxt, count = struct.unpack_from(">LL", data, 20)
        if len(self.entries) + count > MAX_INDEX_ENTRIES:
            raise MobiError(_DAMAGED)
        starts = [*struct.unpack_from(f">{count}H", data, idxt + 4), idxt]
        for start, end in zip(starts, starts[1:]):
            name_end = start + 1 + data[start]
            self.entries.append(_IndexEntry(data[start + 1 : name_end], self._read_tags(data, name_end, end)))

    def _read_tags(self, data: bytes, pos: int, end: int) -> dict[int, list[int]]:
        control = pos
        pos += self._control_bytes
        found: list[tuple[int, int, int | None, int | None]] = []
        for tag, per_entry, mask, is_end in self._tagx:
            if is_end:
                control += 1
                continue
            bits = data[control] & mask
            if not bits:
                continue
            if bits == mask and mask.bit_count() > 1:  # sized in bytes
                size, pos = _varint(data, pos)
                found.append((tag, per_entry, None, size))
            else:  # sized in values
                found.append((tag, per_entry, bits >> ((mask & -mask).bit_length() - 1), None))
        tags: dict[int, list[int]] = {}
        for tag, per_entry, count, size in found:
            values: list[int] = []
            stop = pos + size if size is not None else end
            while pos < stop and (count is None or len(values) < count * per_entry):
                value, pos = _varint(data, pos)
                values.append(value)
            tags[tag] = values
        return tags

    def string(self, offset: int | None) -> str:
        if offset is None or offset >> 16 >= len(self._strings):
            return ""
        data, pos = self._strings[offset >> 16], offset & 0xFFFF
        if pos >= len(data):
            return ""
        size, pos = _varint(data, pos)
        return html.unescape(self._header.decode(data[pos : pos + size])).strip()


# --------------------------------------------------------------------------
# The two text formats
# --------------------------------------------------------------------------

_MARKUP_TAG_RE = re.compile(rb"</?(?:mbp|idx):[^>]*>", re.IGNORECASE)
_PAGEBREAK_RE = re.compile(rb"(?:</?\s*mbp:pagebreak[^>]*>\s*)+", re.IGNORECASE)
_BLOCK_START_RE = re.compile(rb"<(?:p|div|h[1-6]|center|blockquote|table|ul|ol)\b", re.IGNORECASE)
_INVISIBLE_RE = re.compile(rb"<(?!img\b)[^>]*>|&nbsp;|\s+", re.IGNORECASE)
_BODY_RE = re.compile(rb"<body[^>]*>", re.IGNORECASE)
_HEAD_END_RE = re.compile(rb"</head\s*>", re.IGNORECASE)
_GUIDE_RE = re.compile(rb"<guide\b.*?</guide\s*>", re.IGNORECASE | re.DOTALL)
_KF8_EMBED_RE = re.compile(rb"""(=\s*["'])kindle:embed:([0-9A-Va-v]{4})[^"']*""")
_KF8_POS_RE = re.compile(rb"""(=\s*["'])kindle:pos:fid:([0-9A-Va-v]{4}):off:([0-9A-Va-v]{10})[^"']*""")
_ID_ATTR_RE = re.compile(rb"""\s(?:id|name)\s*=\s*["']([^"'<>]+)["']""", re.IGNORECASE)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")  # not allowed in XML text
_BRACKETED_MARKER_RE = re.compile(r"^\s*\[\s*\w{1,4}\s*\]\s*$")

# Inline tags old MOBI files wrap whole runs of paragraphs in; unwrapped, or
# epub.py would flatten those paragraphs into one.
_WRAPPER_TAGS = ("font", "b", "i", "u", "em", "strong", "small", "big", "span", "a", "tt")
_BLOCK_TAGS = frozenset("p div h1 h2 h3 h4 h5 h6 ul ol li table blockquote".split())


def _squash(text: str) -> str:
    return " ".join(text.split()).casefold()


def _is_contents_page(data: bytes) -> bool:
    """True if a content document is links and little else (a heading)."""
    try:
        root = parse_html_document(data)
    except (etree.ParserError, ValueError):
        return False
    links = [len("".join(a.text_content().split())) for a in root.iter("a")]
    body = root.find("body")
    total = len("".join((body if body is not None else root).text_content().split()))
    return len(links) > 1 and total - sum(links) <= max(40, 0.2 * total)


def _nested(flat: list[tuple[int, str, str]]) -> list[TocEntry]:
    """``(depth, title, href)`` rows in reading order as a tree."""
    root: list[TocEntry] = []
    stack: list[tuple[int, list[TocEntry]]] = [(-1, root)]
    for depth, title, href in flat:
        while len(stack) > 1 and stack[-1][0] >= depth:
            stack.pop()
        entry = TocEntry(title, href)
        stack[-1][1].append(entry)
        stack.append((depth, entry.children))
    return root


class _Mobi6Text:
    """The one HTML document of a MOBI 6 book, cut into parts."""

    def __init__(self, header: _Header, image_path):
        self._encoding = header.encoding
        self._image_path = image_path
        self._raw = raw = header.text()
        body = _BODY_RE.search(raw)
        head_end = _HEAD_END_RE.search(raw)
        self._start = body.end() if body else head_end.end() if head_end else 0

        self._breaks = {m.start(): m.end() for m in _PAGEBREAK_RE.finditer(raw)}
        self._set_cuts(self._breaks.values())
        guide = self._read_guide(raw)
        rows = self._ncx_rows(header) or self._html_toc_rows(guide.get("toc"))
        self._set_cuts([*self._cuts, *(self._block_start(pos) for _, _, pos in rows)])

        self.guide = {kind: self._href(pos) for kind, pos in guide.items()}
        self.toc = _nested([(depth, title, self._href(pos)) for depth, title, pos in rows])
        self.paths = [self._path(i) for i in range(len(self._cuts))]
        self._titles: dict[int, set[str]] = {}
        for _, title, pos in rows:
            self._titles.setdefault(self._part_at(pos), set()).add(_squash(title))

    # -- parts ---------------------------------------------------------------

    def _set_cuts(self, positions) -> None:
        inside = {p for p in positions if self._start < p < len(self._raw)}
        self._cuts = [self._start]
        for pos in sorted(inside):
            if self._visible(self._cuts[-1], pos):  # no empty parts
                self._cuts.append(pos)

    def _visible(self, start: int, end: int) -> bool:
        """Is there any text or image between two positions?"""
        return bool(_INVISIBLE_RE.sub(b"", self._raw[start:end]))

    def _block_start(self, pos: int) -> int:
        """A contents entry can point at an anchor inside its heading; the
        part must start at the heading itself."""
        window = max(0, pos - 2000)
        for match in reversed(list(_BLOCK_START_RE.finditer(self._raw, window, pos))):
            if self._visible(match.start(), pos):
                break
            pos = match.start()
        return pos

    @staticmethod
    def _path(i: int) -> str:
        return f"part{i:04d}.html"

    def _part_at(self, pos: int) -> int:
        # A link to a page break means the part after it.
        return max(0, bisect_right(self._cuts, self._breaks.get(pos, pos)) - 1)

    def _href(self, pos: int) -> str:
        return self._path(self._part_at(pos))

    def _slice(self, i: int) -> bytes:
        end = self._cuts[i + 1] if i + 1 < len(self._cuts) else len(self._raw)
        return self._raw[self._cuts[i] : end]

    def _parse(self, i: int):
        data = _MARKUP_TAG_RE.sub(b"", self._slice(i))
        text = data.decode(self._encoding, "replace")
        text = _CONTROL_RE.sub("", text)
        parser = lxml_html.HTMLParser(encoding="utf-8")
        document = f"<html><body>{text}</body></html>".encode("utf-8", "replace")
        return lxml_html.fromstring(document, parser=parser)

    # -- contents ------------------------------------------------------------

    @staticmethod
    def _filepos(el) -> int | None:
        value = (el.get("filepos") or "").strip()
        return int(value) if value.isascii() and value.isdigit() and len(value) <= 12 else None

    def _read_guide(self, raw: bytes) -> dict[str, int]:
        match = _GUIDE_RE.search(raw)
        out: dict[str, int] = {}
        if match:
            for ref in lxml_html.fromstring(match.group(0)).iter("reference"):
                pos, kind = self._filepos(ref), (ref.get("type") or "").strip().lower()
                if kind and pos is not None:
                    out.setdefault(kind, pos)
        return out

    @staticmethod
    def _ncx_rows(header: _Header) -> list[tuple[int, str, int]]:
        if header.ncx_index == _NONE:
            return []
        try:
            index = _Index(header, header.ncx_index)
        except (MobiError, struct.error, IndexError):
            _log.warning("unreadable table of contents in a MOBI, going without")
            return []
        rows: list[tuple[int, str, int]] = []
        for e in index.entries:
            label, pos = index.string(e.value(3)), e.value(1)
            if label and pos is not None:
                rows.append((e.value(4) or 0, label, pos))
        # Stored level by level; reading order is by position.
        return sorted(rows, key=lambda r: (r[2], r[0]))

    def _html_toc_rows(self, toc_pos: int | None) -> list[tuple[int, str, int]]:
        """Without an index, the links on the book's own contents page."""
        if toc_pos is None:
            return []
        part = self._part_at(toc_pos)
        rows: list[tuple[int, str, int]] = []
        try:
            root = self._parse(part)
        except (etree.ParserError, ValueError):
            return []
        for a in root.iter("a"):
            pos, title = self._filepos(a), " ".join(a.text_content().split())
            if title and pos is not None and self._part_at(pos) != part:
                rows.append((0, title, pos))
        return rows if len(rows) > 1 else []

    # -- content documents ---------------------------------------------------

    def read(self, i: int) -> bytes:
        try:
            root = self._parse(i)
        except (etree.ParserError, ValueError):
            return b""
        for a in root.iter("a"):
            pos = self._filepos(a)
            if pos is not None:
                # "[12]" is a note marker; name the target so that
                # epub._is_noteref sees it (an EPUB's own ids say so).
                kind = "note" if _BRACKETED_MARKER_RE.match(a.text_content()) else "pos"
                a.set("href", f"{self._href(pos)}#{kind}{pos}")
        for img in root.iter("img"):
            number = img.get("recindex") or img.get("hirecindex") or ""
            path = self._image_path(int(number)) if number.isascii() and number.isdigit() else None
            if path:
                img.set("src", path)
        # Some converters turn headings into plain paragraphs; the contents
        # still say which ones they were.
        first = next((p for p in root.iter("p") if p.text_content().strip()), None)
        if first is not None and _squash(first.text_content()) in self._titles.get(i, ()):
            if first.find(".//img") is None:  # a heading box can't hold an image
                first.tag = "h2"
        for el in list(root.iter("center")):
            el.tag = "div"
        for el in list(root.iter(*_WRAPPER_TAGS)):
            if el.getparent() is not None and any(d.tag in _BLOCK_TAGS for d in el.iterdescendants()):
                try:
                    el.drop_tag()
                except ValueError:  # a control character written as "&#1;"
                    pass
        return etree.tostring(root, encoding="utf-8", method="html")


class _Kf8Text:
    """The XHTML files of a KF8 book, put back together."""

    def __init__(self, header: _Header, image_path):
        self._image_path = image_path
        self._encoding = header.encoding
        raw = header.text()
        if header.fdst_record != _NONE:
            fdst = header.record(header.fdst_record)
            if fdst[:4] == b"FDST":  # the first "flow" is the text; the rest is CSS/SVG
                start, end = struct.unpack_from(">LL", fdst, 12)
                raw = raw[start:end]

        self._insert_positions: list[int] = []
        self._files: list[bytes] = []
        self._starts: list[int] = []
        self._assemble(header, raw)
        self.paths = [f"part{i:04d}.xhtml" for i in range(len(self._files))]
        self.toc = self._read_toc(header)
        self.guide = self._read_guide(header)

    def _assemble(self, header: _Header, raw: bytes) -> None:
        if header.skeleton_index == _NONE:
            self._files, self._starts = [raw], [0]
            return
        skeletons = _Index(header, header.skeleton_index).entries
        fragments = []
        if header.fragment_index != _NONE:
            fragments = _Index(header, header.fragment_index).entries
        self._insert_positions = [int(f.name) for f in fragments]
        n = 0
        for skeleton in skeletons:
            start, length = skeleton.value(6, 0), skeleton.value(6, 1)
            if start is None or length is None:
                raise MobiError(_DAMAGED)
            at = start + length  # a skeleton's fragments follow it
            text = raw[start:at]
            pieces: list[bytes] = []  # everything before `done` is final
            done = start
            for i in range(n, n + (skeleton.value(1) or 0)):
                if i >= len(fragments):
                    raise MobiError(_DAMAGED)
                size = fragments[i].value(6, 1) or 0
                cut = self._insert_positions[i] - done
                if 0 <= cut <= len(text):
                    pieces.append(text[:cut])
                    done += cut
                    text = raw[at : at + size] + text[cut:]
                else:  # inserted into an earlier fragment's text
                    whole = b"".join(pieces) + text
                    cut = min(max(0, self._insert_positions[i] - start), len(whole))
                    pieces, done = [whole[:cut]], start + cut
                    text = raw[at : at + size] + whole[cut:]
                at += size
            n += skeleton.value(1) or 0
            self._files.append(b"".join(pieces) + text)
            self._starts.append(start)

    def _href(self, fragment: int, offset: int) -> str:
        """Where fragment ``fragment`` + ``offset`` is: ``file#id``, or just
        the file if that element has no id."""
        if not 0 <= fragment < len(self._insert_positions):
            return ""
        pos = self._insert_positions[fragment] + offset
        i = max(0, bisect_right(self._starts, pos) - 1)
        data, local = self._files[i], pos - self._starts[i]
        path = f"part{i:04d}.xhtml"
        if data[local : local + 1] != b"<":
            tag = data.rfind(b"<", 0, max(0, local))
            local = tag if tag >= 0 and data.find(b">", tag) >= local else local
        if data[local : local + 1] == b"<":
            match = _ID_ATTR_RE.search(data, local, max(local, data.find(b">", local)))
            if match:
                return f"{path}#{match.group(1).decode(self._encoding, 'replace')}"
        return path

    def _read_toc(self, header: _Header) -> list[TocEntry]:
        if header.ncx_index == _NONE:
            return []
        try:
            index = _Index(header, header.ncx_index)
        except (MobiError, struct.error, IndexError):
            _log.warning("unreadable table of contents in a MOBI, going without")
            return []
        # Stored level by level, children pointing at their parent (tag 21).
        nodes = [
            TocEntry(index.string(e.value(3)), self._href(e.value(6, 0) or 0, e.value(6, 1) or 0))
            if e.value(6) is not None else TocEntry(index.string(e.value(3)), "")
            for e in index.entries
        ]
        root: list[TocEntry] = []
        for i, (entry, node) in enumerate(zip(index.entries, nodes)):
            parent = entry.value(21)
            # Parents come first, which also rules out a cycle.
            (nodes[parent].children if parent is not None and parent < i else root).append(node)
        return root

    def _read_guide(self, header: _Header) -> dict[str, str]:
        if header.guide_index == _NONE:
            return {}
        out: dict[str, str] = {}
        try:
            for e in _Index(header, header.guide_index).entries:
                if e.value(6) is not None:
                    href = self._href(e.value(6, 0) or 0, e.value(6, 1) or 0)
                    out.setdefault(e.name.decode("utf-8", "replace").strip().lower(), href)
        except (MobiError, struct.error, IndexError):
            _log.warning("unreadable guide in a MOBI, going without")
        return out

    def read(self, i: int) -> bytes:
        def embed(m: re.Match) -> bytes:
            return m.group(1) + (self._image_path(int(m.group(2), 32)) or "").encode()

        def link(m: re.Match) -> bytes:
            href = self._href(int(m.group(2), 32), int(m.group(3), 32))
            return m.group(1) + html.escape(href).encode("utf-8")

        data = _KF8_EMBED_RE.sub(embed, _MARKUP_TAG_RE.sub(b"", self._files[i]))
        data = _KF8_POS_RE.sub(link, data)
        if self._encoding != "utf-8":
            data = data.decode(self._encoding, "replace").encode("utf-8")
        return data


# --------------------------------------------------------------------------
# The book
# --------------------------------------------------------------------------


class MobiBook:
    """An open MOBI; see the module docstring. Use as a context manager (or
    call ``close()``): images are read lazily from the still-open file."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        self._pdb = _Pdb(path)
        try:
            self._load()
        except (struct.error, IndexError, etree.ParserError) as exc:
            self._pdb.close()
            _log.info("damaged MOBI %s", self.path, exc_info=True)
            raise MobiError(_DAMAGED) from exc
        except BaseException:
            self._pdb.close()
            raise

    def close(self) -> None:
        self._pdb.close()

    def __enter__(self) -> "MobiBook":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- loading -------------------------------------------------------------

    def _load(self) -> None:
        first = _Header(self._pdb, 0)
        if first.encryption:
            raise MobiError(_DRM)
        header = first
        boundary = first.exth_int(_EXTH_KF8_BOUNDARY) if first.version != 8 else None
        if boundary and boundary < len(self._pdb) and self._pdb.record(boundary - 1, 8) == b"BOUNDARY":
            header = _Header(self._pdb, boundary)
            if header.encryption:
                raise MobiError(_DRM)

        self.items: list[ManifestItem] = []
        self._image_records: dict[str, int] = {}
        self._image_paths: dict[int, str] = {}
        # With both formats in the file, the images are stored once, with
        # the first.
        self._load_images(first, boundary if header is not first else None)

        text: _Mobi6Text | _Kf8Text
        if header.version == 8:
            try:
                text = _Kf8Text(header, self._image_paths.get)
            except (ValueError, struct.error, IndexError):
                if header is first:
                    raise MobiError(_DAMAGED) from None
                _log.warning("unreadable KF8 text in %s, using its MOBI 6 text", self.path)
                header = first
                text = _Mobi6Text(first, self._image_paths.get)
        else:
            text = _Mobi6Text(header, self._image_paths.get)
        self._text = text

        self._part_numbers = {path: i for i, path in enumerate(text.paths)}
        # The contents page kindlegen and calibre add is this format's nav
        # document; marked as one, it isn't read aloud.
        contents = text.guide.get("toc", "").partition("#")[0]
        if contents not in self._part_numbers or not _is_contents_page(text.read(self._part_numbers[contents])):
            contents = None
        parts = [
            ManifestItem(f"part{i}", path, _XHTML, frozenset({"nav"} if path == contents else ()))
            for path, i in self._part_numbers.items()
        ]
        self.items = parts + self.items
        self.spine: list[tuple[ManifestItem, bool]] = [(item, True) for item in parts]
        self._by_id = {item.id: item for item in self.items}
        self._by_path = {item.path: item for item in self.items}
        self.toc: list[TocEntry] = text.toc
        self.guide: dict[str, str] = text.guide
        self.opf_path = "book.opf"  # what guide hrefs are relative to
        self.meta_elements: list[tuple[dict[str, str], str]] = []  # MOBI has no series field

        titles = header.exth_text(_EXTH_TITLE) or [header.full_name.strip()]
        self.dc = {
            "title": [t for t in titles if t],
            "creator": header.exth_text(_EXTH_AUTHOR),
            "language": header.exth_text(_EXTH_LANGUAGE),
        }
        self.cover_meta_ids = self._cover_ids(header, first)

    def _load_images(self, header: _Header, end: int | None) -> None:
        if header.first_image == _NONE:
            return
        start = header.base + header.first_image
        for number, record in enumerate(range(start, end or len(self._pdb)), start=1):
            head = self._pdb.record(record, 8)
            for magic, media_type, ext in _IMAGE_MAGIC:
                if head.startswith(magic):
                    path = f"images/{number:05d}.{ext}"
                    self.items.append(ManifestItem(f"image{number}", path, media_type, frozenset()))
                    self._image_records[path] = record
                    self._image_paths[number] = path
                    break

    @staticmethod
    def _cover_ids(*headers: _Header) -> list[str]:
        out: list[str] = []
        for header in headers:
            offset = header.exth_int(_EXTH_COVER_OFFSET)
            if offset is not None:
                out.append(f"image{offset + 1}")
            for uri in header.exth_text(_EXTH_KF8_COVER_URI):
                match = re.match(r"kindle:embed:([0-9A-Va-v]{4})", uri)
                if match:
                    out.append(f"image{int(match.group(1), 32)}")
        return out

    # -- the EpubBook interface ------------------------------------------------

    def has_member(self, name: str) -> bool:
        return name in self._by_path

    def read_member(self, name: str, *, limit: int | None = None, strict: bool = False) -> bytes | None:
        if name in self._part_numbers:
            data = self._text.read(self._part_numbers[name])
        elif name in self._image_records:
            data = self._pdb.record(self._image_records[name])
        else:
            return None
        if limit is not None and len(data) > limit:
            raise MobiError(f"MOBI part {name!r} is too large ({len(data)} bytes)")
        return data

    def read(self, item: ManifestItem) -> bytes:
        return self.read_member(item.path) or b""

    def get_item_with_id(self, item_id: str) -> ManifestItem | None:
        return self._by_id.get(item_id)

    def get_item_with_path(self, path: str) -> ManifestItem | None:
        return self._by_path.get(path)

    def metadata_values(self, name: str) -> list[str]:
        return list(self.dc.get(name, []))
