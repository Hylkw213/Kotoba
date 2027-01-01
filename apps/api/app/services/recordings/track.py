"""A recording as Opus, and its parts cut from that without encoding again.

Each file is encoded once (`encode`, to `track-<n>.opus`). A part is then just
the packets of its stretch in an Ogg stream of its own: 20 ms each, so the
parts of a book put one after the other are exactly the recording. A decoder
needs some packets before it is right; the four before the part go along and
the header says to throw their sound away ("pre-skip", RFC 7845, 4.2).

Also used while the file is still being encoded: `Track` reads on from where
it was.
"""

from __future__ import annotations

import struct
import subprocess
import threading
from pathlib import Path

from app.services import ogg_opus

FRAME_SAMPLES = 960  # 20 ms at 48 kHz
PREROLL = 4
# Speech in mono. Kotoba's own voices are 24k; a person in a room asks for more.
BITRATE = "48k"
SILENCE_FRAMES = 3


def encode(source: Path, target: Path, stop: threading.Event | None = None) -> bool:
    """Whether the whole file was encoded. ffmpeg hands its output over here
    instead of writing it itself: when this process is gone, whatever ended
    it, it can't go on."""
    proc = subprocess.Popen(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-protocol_whitelist", "file,pipe",
            "-i", str(source), "-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1",
            "-ac", "1", "-c:a", "libopus", "-b:a", BITRATE, "-frame_duration", "20",
            "-page_duration", "1000000", "-flush_packets", "1", "-f", "ogg", "pipe:1",
        ],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True, bufsize=0,
    )
    assert proc.stdout is not None
    try:
        with target.open("wb", buffering=0) as f:
            while data := proc.stdout.read(1 << 16):
                f.write(data)
                if stop is not None and stop.is_set():
                    return False
        return proc.wait() == 0
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        proc.wait()


class Track:
    """The packets of one encoded file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._at = 0  # bytes read so far
        self._packets: list[tuple[int, int]] = []  # (offset, size) in the file
        self._headers = 2
        self.pre_skip = 312
        self._open: list[tuple[int, int]] = []  # a packet that goes on in the next page

    def read_on(self) -> int:
        """Takes in the pages written since; returns how many frames there are."""
        with self.path.open("rb") as f:
            f.seek(self._at)
            while True:
                head = f.read(ogg_opus._HEADER.size)
                if len(head) < ogg_opus._HEADER.size or not head.startswith(b"OggS"):
                    break
                lacing = f.read(head[-1])
                size = sum(lacing)
                body_at = self._at + len(head) + len(lacing)
                body = f.read(size)
                if len(lacing) < head[-1] or len(body) < size:
                    break
                off = 0
                start = 0
                for seg in lacing:
                    off += seg
                    if seg < 255:
                        self._add(body, body_at, start, off)
                        start = off
                if start < off:  # goes on in the next page
                    raise ValueError("a packet over two pages")
                self._at = body_at + size
        return len(self._packets)

    @property
    def count(self) -> int:
        return len(self._packets)

    def _add(self, body: bytes, body_at: int, start: int, end: int) -> None:
        if self._headers:
            if body[start:].startswith(b"OpusHead"):
                (self.pre_skip,) = struct.unpack_from("<H", body, start + 10)
            self._headers -= 1
            return
        if ogg_opus.packet_samples(body[start : start + 2]) != FRAME_SAMPLES:
            raise ValueError("a packet that isn't 20 ms")
        self._packets.append((body_at + start, end - start))

    def packets(self, lo: int, hi: int) -> list[bytes]:
        lo, hi = max(0, lo), min(hi, len(self._packets))
        if lo >= hi:
            return []
        begin, (last, size) = self._packets[lo][0], self._packets[hi - 1]
        with self.path.open("rb") as f:
            f.seek(begin)
            data = f.read(last + size - begin)
        return [data[o - begin : o - begin + n] for o, n in self._packets[lo:hi]]


def build(packets: list[bytes], pre_skip: int, samples: int) -> bytes:
    """An Ogg/Opus file that plays `samples` (48 kHz) of `packets`, after the first `pre_skip`."""
    samples = min(samples, len(packets) * FRAME_SAMPLES - pre_skip)
    head = b"OpusHead" + struct.pack("<BBHIhB", 1, 1, pre_skip, 48000, 0, 0)
    tags = b"OpusTags" + struct.pack("<I", 6) + b"Kotoba" + struct.pack("<I", 0)
    page = ogg_opus._Page
    out = [
        page(ogg_opus._FLAG_BOS, 0, 1, 0, bytes([len(head)]), head).encode(),
        page(0, 0, 1, 1, bytes([len(tags)]), tags).encode(),
    ]
    done, seq = 0, 2
    lacing, body, n = bytearray(), bytearray(), 0

    def flush(last: bool) -> None:
        nonlocal lacing, body, n, seq, done
        done += n
        granule = min(done * FRAME_SAMPLES, pre_skip + samples) if last else done * FRAME_SAMPLES
        out.append(page(ogg_opus._FLAG_EOS if last else 0, granule, 1, seq, bytes(lacing), bytes(body)).encode())
        lacing, body, n, seq = bytearray(), bytearray(), 0, seq + 1

    for p in packets:
        need = len(p) // 255 + 1
        if n >= 50 or len(lacing) + need > 255:
            flush(False)
        lacing += b"\xff" * (len(p) // 255) + bytes([len(p) % 255])
        body += p
        n += 1
    flush(True)
    return b"".join(out)
