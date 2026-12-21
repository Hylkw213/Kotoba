"""Append silence to an Ogg/Opus file without re-encoding it.

Every chunk is served with a trailing pause (`chunk_pause`). That used to be
an ffmpeg decode + re-encode per chunk, which under load (engines busy
preparing books) took ~0.5 s each and capped phone downloads at a few
hundred KB/s. Silence in Opus is a handful of tiny fixed packets, so this
module keeps the chunk's own Ogg pages byte for byte, clears the
end-of-stream flag on its last page, and appends one page of pre-encoded
silence packets whose granule position ends the stream exactly
`pad_ms` after the original end.

Ogg granule positions count 48 kHz samples from the start of the stream
(pre-skip included); the last page's granule may be smaller than the
samples its packets decode to (end trimming). The original's trimmed tail
(encoder lookahead, effectively silent) is played once more packets
follow it, and the new last granule trims to exactly
`original end + pad`.

The silence packets come from libopus itself (`make_silence_packets`,
once per process): the first is an intra frame, so the decoder starts the
pause cleanly whatever the speech before it left in its state.

Pure Python apart from that one ffmpeg run; raises `ValueError` on input
it doesn't understand, so callers can fall back to ffmpeg.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

_CAPTURE = b"OggS"
_HEADER = struct.Struct("<4sBBqIIIB")  # capture, version, type, granule, serial, seq, crc, nsegs
_FLAG_CONTINUED = 0x01
_FLAG_BOS = 0x02
_FLAG_EOS = 0x04


def _crc_table() -> list[int]:
    table = []
    for i in range(256):
        r = i << 24
        for _ in range(8):
            r = ((r << 1) ^ 0x04C11DB7) if r & 0x80000000 else (r << 1)
        table.append(r & 0xFFFFFFFF)
    return table


_CRC = _crc_table()


def _ogg_crc(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC[((crc >> 24) & 0xFF) ^ b]
    return crc


@dataclass
class _Page:
    flags: int
    granule: int
    serial: int
    seq: int
    lacing: bytes
    body: bytes

    def encode(self) -> bytes:
        head = _HEADER.pack(_CAPTURE, 0, self.flags, self.granule, self.serial, self.seq, 0, len(self.lacing))
        raw = head + self.lacing + self.body
        crc = _ogg_crc(raw)
        return raw[:22] + struct.pack("<I", crc) + raw[26:]


def _pages(data: bytes) -> list[tuple[_Page, bytes]]:
    """(page, its original bytes) for every page in `data`."""
    out = []
    pos = 0
    while pos < len(data):
        if len(data) - pos < _HEADER.size:
            raise ValueError("truncated Ogg page header")
        capture, version, flags, granule, serial, seq, _crc, nsegs = _HEADER.unpack_from(data, pos)
        if capture != _CAPTURE or version != 0:
            raise ValueError("not an Ogg page")
        lstart = pos + _HEADER.size
        lacing = data[lstart:lstart + nsegs]
        size = sum(lacing)
        bstart = lstart + nsegs
        body = data[bstart:bstart + size]
        if len(lacing) != nsegs or len(body) != size:
            raise ValueError("truncated Ogg page")
        end = bstart + size
        out.append((_Page(flags, granule, serial, seq, bytes(lacing), bytes(body)), data[pos:end]))
        pos = end
    return out


def _packets(pages: list[_Page]) -> list[bytes]:
    """Every packet in the (single) logical stream, in order."""
    packets: list[bytes] = []
    cur = bytearray()
    for p in pages:
        off = 0
        for seg in p.lacing:
            cur += p.body[off:off + seg]
            off += seg
            if seg < 255:
                packets.append(bytes(cur))
                cur = bytearray()
    if cur:
        raise ValueError("Ogg stream ends inside a packet")
    return packets


# Frame size in 48 kHz samples for each TOC config (RFC 6716, 3.1).
_FRAME_SAMPLES = (
    [480, 960, 1920, 2880] * 3  # SILK NB/MB/WB: 10/20/40/60 ms
    + [480, 960] * 2  # Hybrid SWB/FB: 10/20 ms
    + [120, 240, 480, 960] * 4  # CELT NB/WB/SWB/FB: 2.5/5/10/20 ms
)


def packet_samples(packet: bytes) -> int:
    """Decoded length of one Opus packet, in 48 kHz samples."""
    if not packet:
        raise ValueError("empty Opus packet")
    toc = packet[0]
    frame = _FRAME_SAMPLES[toc >> 3]
    code = toc & 0x03
    if code == 0:
        count = 1
    elif code in (1, 2):
        count = 2
    else:
        if len(packet) < 2:
            raise ValueError("Opus code-3 packet without a frame count")
        count = packet[1] & 0x3F
    return frame * count


def _audio_packets(data: bytes) -> tuple[list[tuple[_Page, bytes]], list[bytes]]:
    pages = _pages(data)
    if not pages:
        raise ValueError("no Ogg pages")
    serials = {p.serial for p, _ in pages}
    if len(serials) != 1:
        raise ValueError("chained or multiplexed Ogg streams are not supported")
    packets = _packets([p for p, _ in pages])
    if len(packets) < 2 or not packets[0].startswith(b"OpusHead") or not packets[1].startswith(b"OpusTags"):
        raise ValueError("not an Ogg/Opus stream")
    return pages, packets[2:]


def silence_packets_from(ogg_bytes: bytes) -> list[bytes]:
    """The audio packets of an Ogg/Opus stream of pure silence (see
    `make_silence_packets` in `audio_store`)."""
    _, audio = _audio_packets(ogg_bytes)
    if not audio:
        raise ValueError("silence stream has no audio packets")
    return audio


def with_gain(data: bytes, gain_db: float) -> bytes:
    """`data` (an Ogg/Opus file) played `gain_db` louder: the "output gain" of
    its header, which every decoder has to apply (RFC 7845, 5.1). Only the
    first page changes."""
    if gain_db == 0:
        return data
    first, raw = _first_page(data)
    if not first.body.startswith(b"OpusHead") or len(first.body) < 19:
        raise ValueError("not an Ogg/Opus stream")
    (had,) = struct.unpack_from("<h", first.body, 16)
    gain = max(-32768, min(32767, had + round(gain_db * 256)))
    first.body = first.body[:16] + struct.pack("<h", gain) + first.body[18:]
    return first.encode() + data[len(raw):]


def _first_page(data: bytes) -> tuple[_Page, bytes]:
    if len(data) < _HEADER.size:
        raise ValueError("truncated Ogg page header")
    nsegs = data[_HEADER.size - 1]
    end = _HEADER.size + nsegs + sum(data[_HEADER.size:_HEADER.size + nsegs])
    return _pages(data[:end])[0]


def pad(data: bytes, pad_ms: int, silence: list[bytes]) -> bytes:
    """`data` (an Ogg/Opus file) with `pad_ms` of silence appended: its own
    pages unchanged except the last (end-of-stream flag cleared, CRC redone),
    then one page of `silence` packets ending exactly `pad_ms` later."""
    if pad_ms < 0:
        raise ValueError("negative pad")
    pages, audio = _audio_packets(data)
    last, _ = pages[-1]
    if last.granule < 0:
        raise ValueError("last page has no granule position")
    if pad_ms == 0:
        return data
    decoded = sum(packet_samples(p) for p in audio)  # granule units, pre-skip included
    target = last.granule + pad_ms * 48
    # Packets to append: enough that the stream decodes at least `target`
    # samples (the original's trimmed tail counts toward it).
    need = target - decoded
    chosen: list[bytes] = []
    i = 0
    while need > 0 or not chosen:
        # The first silence packet is the encoder's intra frame; repeat the
        # steady-state ones after it for long pauses.
        if i < len(silence):
            p = silence[i]
        elif len(silence) > 1:
            p = silence[1 + (i - 1) % (len(silence) - 1)]
        else:
            p = silence[0]
        chosen.append(p)
        need -= packet_samples(p)
        i += 1
    if len(chosen) > 255:
        raise ValueError("pad too long for one page")

    lacing = bytearray()
    for p in chosen:
        n = len(p)
        lacing += b"\xff" * (n // 255) + bytes([n % 255])
    if len(lacing) > 255:
        raise ValueError("pad too long for one page")

    out = bytearray()
    for _, raw in pages[:-1]:
        out += raw
    out += _Page(last.flags & ~_FLAG_EOS, last.granule, last.serial, last.seq, last.lacing, last.body).encode()
    out += _Page(_FLAG_EOS, target, last.serial, last.seq + 1, bytes(lacing), b"".join(chosen)).encode()
    return bytes(out)
