"""Tiny stdlib-only MOBI writer for test fixtures: just enough of the format
(MOBI 6, KF8, and both in one file) for ``textpipe.mobi_reader``, with a
field for each thing a test needs to vary."""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass, field

from PIL import Image

NONE = 0xFFFFFFFF
HEADER_LENGTH = 264  # MOBI header, from its magic on (KF8's length)


def jpeg(width: int = 200, height: int = 300) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), (200, 30, 30)).save(out, "JPEG")
    return out.getvalue()


def varint(value: int) -> bytes:
    out = [value & 0x7F | 0x80]
    while value := value >> 7:
        out.append(value & 0x7F)
    return bytes(reversed(out))


def pdb(records: list[bytes]) -> bytes:
    offset = 78 + 8 * len(records) + 2
    table = b""
    for i, r in enumerate(records):
        table += struct.pack(">LL", offset, i)
        offset += len(r)
    head = b"test book".ljust(32, b"\0") + bytes(28) + b"BOOKMOBI" + bytes(8) + struct.pack(">H", len(records))
    assert len(head) == 78
    return head + table + b"\0\0" + b"".join(records)


def index(entries: list[tuple[bytes, dict[int, list[int]]]], tags: dict[int, int], strings: list[str] = ()) -> list[bytes]:
    """An INDX table's records. ``tags``: tag -> values per entry (at most 8,
    one control bit each)."""
    pool = b"".join(varint(len(s.encode())) + s.encode() for s in strings)
    tagx = b"".join(bytes([t, n, 1 << i, 0]) for i, (t, n) in enumerate(tags.items())) + b"\0\0\0\1"
    main = bytearray(192)
    main[:4] = b"INDX"
    struct.pack_into(">L", main, 4, 192)
    struct.pack_into(">L", main, 24, 1)
    struct.pack_into(">L", main, 52, 1 if pool else 0)
    main += b"TAGX" + struct.pack(">LL", 12 + len(tagx), 1) + tagx

    body, starts = b"", []
    for name, values in entries:
        starts.append(192 + len(body))
        control = sum(1 << i for i, t in enumerate(tags) if t in values)
        body += bytes([len(name)]) + name + bytes([control])
        body += b"".join(varint(v) for t in tags if t in values for v in values[t])
    data = bytearray(192)
    data[:4] = b"INDX"
    struct.pack_into(">LL", data, 20, 192 + len(body), len(entries))
    data += body + b"IDXT" + b"".join(struct.pack(">H", s) for s in starts)
    return [bytes(main), bytes(data)] + ([pool] if pool else [])


def string_offsets(strings: list[str]) -> list[int]:
    out, pos = [], 0
    for s in strings:
        out.append(pos)
        pos += len(varint(len(s.encode()))) + len(s.encode())
    return out


def literal_huffcdic(phrases: list[tuple[bytes, bool]]) -> list[bytes]:
    """HUFF + CDIC records for a code where byte ``255 - i`` is phrase
    ``i`` (every code is 8 bits)."""
    huff = b"HUFF" + struct.pack(">LLL", 24, 24, 24 + 1024) + bytes(8)
    huff += struct.pack(">256L", *[(255 << 8) | 0x80 | 8] * 256) + bytes(256)
    offsets, body = [], b""
    for data, plain in phrases:
        offsets.append(2 * len(phrases) + len(body))
        body += struct.pack(">H", len(data) | (0x8000 if plain else 0)) + data
    cdic = b"CDIC" + struct.pack(">LLL", 16, len(phrases), 8)
    return [huff, cdic + struct.pack(f">{len(offsets)}H", *offsets) + body]


@dataclass
class Book:
    text: list[bytes]  # text records, already compressed
    version: int = 6
    compression: int = 1
    codepage: int = 65001
    encryption: int = 0
    trailing_flags: int = 0
    exth: list[tuple[int, bytes]] = field(default_factory=list)
    title: str = "Full Name"
    ncx: list[bytes] = field(default_factory=list)
    skeletons: list[bytes] = field(default_factory=list)
    fragments: list[bytes] = field(default_factory=list)
    guide: list[bytes] = field(default_factory=list)
    huff: list[bytes] = field(default_factory=list)
    images: list[bytes] = field(default_factory=list)

    def records(self) -> list[bytes]:
        tail: list[bytes] = []

        def add(records: list[bytes]) -> int:
            if not records:
                return NONE
            at = 1 + len(self.text) + len(tail)
            tail.extend(records)
            return at

        fields = {
            244: add(self.ncx), 248: add(self.fragments), 252: add(self.skeletons),
            260: add(self.guide), 112: add(self.huff), 108: add(self.images),
        }
        head = bytearray(16 + HEADER_LENGTH)
        for offset in range(40, len(head), 4):
            struct.pack_into(">L", head, offset, NONE)
        struct.pack_into(">HHLHHH", head, 0, self.compression, 0, 0, len(self.text), 4096, self.encryption)
        struct.pack_into(">4sLLLLL", head, 16, b"MOBI", HEADER_LENGTH, 2, self.codepage, 1, self.version)
        for offset, value in fields.items():
            struct.pack_into(">L", head, offset, value)
        struct.pack_into(">L", head, 116, len(self.huff))
        struct.pack_into(">L", head, 128, 0x40 if self.exth else 0)
        struct.pack_into(">L", head, 240, self.trailing_flags)
        exth = b"".join(struct.pack(">LL", kind, 8 + len(v)) + v for kind, v in self.exth)
        if self.exth:
            exth = b"EXTH" + struct.pack(">LL", 12 + len(exth), len(self.exth)) + exth
        name = self.title.encode("utf-8" if self.codepage == 65001 else "cp1252")
        struct.pack_into(">LL", head, 84, len(head) + len(exth), len(name))
        return [bytes(head) + exth + name, *self.text, *tail]


def build(book: Book) -> bytes:
    return pdb(book.records())


def build_both(old: Book, new: Book) -> bytes:
    """One file with a MOBI 6 and a KF8 version, as kindlegen makes them."""
    old.exth.append((121, struct.pack(">L", NONE)))
    boundary = len(old.records()) + 1
    old.exth[-1] = (121, struct.pack(">L", boundary))
    return pdb([*old.records(), b"BOUNDARY", *new.records()])


def kf8(**kwargs) -> Book:
    """Two files; the first is a skeleton with two fragments, the second of
    which goes inside the first one's text."""
    skeleton1 = b"<html><head><title>x</title></head><body></body></html>"
    frag1 = b'<h1 id="one">Chapter One</h1><div></div>'
    frag2 = (
        b'<p>The first file.<a href="kindle:pos:fid:0002:off:00000000XX">1</a></p>'
        b'<p><img src="kindle:embed:0001?mime=image/jpg" alt="A picture"/></p>'
    )
    skeleton2 = b"<html><body></body></html>"
    frag3 = b'<h1 id="two">Chapter Two</h1>\n<p id="fn1">Caf\xc3\xa9 at the end.</p>'
    text = skeleton1 + frag1 + frag2 + skeleton2 + frag3
    start2 = len(skeleton1 + frag1 + frag2)
    in_body1 = skeleton1.index(b"</body>")
    in_div = in_body1 + frag1.index(b"</div>")
    in_body2 = start2 + skeleton2.index(b"</body>")
    # Point the note link at frag3's <p id="fn1">.
    offset = frag3.index(b"<p id")
    digits = "0123456789ABCDEFGHIJKLMNOPQRSTUV"
    text = text.replace(b"00000000XX", f"00000000{digits[offset // 32]}{digits[offset % 32]}".encode())

    labels = ["Chapter One", "Chapter Two", "A note"]
    at = string_offsets(labels)
    defaults = dict(
        text=[text], version=8,
        skeletons=index(
            [(b"SKEL0", {1: [2], 6: [0, len(skeleton1)]}), (b"SKEL1", {1: [1], 6: [start2, len(skeleton2)]})],
            {1: 1, 6: 2},
        ),
        fragments=index(
            [
                (b"%010d" % in_body1, {6: [0, len(frag1)]}),
                (b"%010d" % in_div, {6: [0, len(frag2)]}),
                (b"%010d" % in_body2, {6: [0, len(frag3)]}),
            ],
            {6: 2},
        ),
        ncx=index(
            [
                (b"0", {3: [at[0]], 6: [0, 0]}),
                (b"1", {3: [at[1]], 6: [2, 0]}),
                (b"2", {3: [at[2]], 6: [2, offset], 21: [1]}),
            ],
            {3: 1, 6: 2, 21: 1}, labels,
        ),
        guide=index([(b"text", {6: [2, 0]})], {6: 2}),
        images=[jpeg()],
    )
    return Book(**(defaults | kwargs))
