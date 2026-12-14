"""Bugs the chaos tests (tests/chaos/, docs/chaos-testing-plan.md) found,
pinned as small deterministic tests, `xfail(strict=True)` until fixed."""

from __future__ import annotations

import io
import zipfile
import zlib
from pathlib import Path

import pytest

from textpipe import pipeline
from textpipe.epub_reader import EpubError

SAMPLE = Path(__file__).resolve().parents[3] / "samples" / "outline.epub"


def _epub_with_broken_deflate_stream() -> bytes:
    """outline.epub with one content document's compressed bytes damaged so
    that zlib (not the CRC check) is what notices."""
    src = zipfile.ZipFile(SAMPLE)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            dst.writestr(name, src.read(name), zipfile.ZIP_STORED if name == "mimetype" else zipfile.ZIP_DEFLATED)
    data = bytearray(out.getvalue())
    info = zipfile.ZipFile(io.BytesIO(bytes(data))).getinfo("EPUB/chapter1.xhtml")
    start = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    for i in range(start + 2, start + info.compress_size - 2, 3):
        trial = bytearray(data)
        trial[i] ^= 0xFF
        try:
            zipfile.ZipFile(io.BytesIO(bytes(trial))).read("EPUB/chapter1.xhtml")
        except zlib.error:
            return bytes(trial)
        except Exception:  # noqa: BLE001 - CRC or other: try the next byte
            continue
    pytest.skip("couldn't make a zlib-level corruption of the sample")


@pytest.mark.xfail(strict=True, reason="chaos finding: a damaged EPUB shows a raw zlib error")
def test_broken_deflate_stream_is_handled_like_a_bad_crc(tmp_path):
    """The api shows the exception text to the user, so a raw "Error -3 while
    decompressing data" must never escape. Like a bad CRC, a damaged member
    is skipped with a warning (the rest of the book imports) or, where it
    is essential, reported as "This EPUB is damaged" (EpubError)."""
    path = tmp_path / "damaged.epub"
    path.write_bytes(_epub_with_broken_deflate_stream())
    try:
        _doc, chunks = pipeline.run(str(path))
    except EpubError:
        return
    assert chunks, "nothing imported"
