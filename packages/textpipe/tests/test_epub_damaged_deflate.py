"""A damaged deflate stream inside an EPUB is reported as a damaged EPUB,
not as a raw zlib error (docs/chaos-findings-2026-12-14.md, F-5)."""

from __future__ import annotations

import io
import zipfile
import zlib
from pathlib import Path

import pytest

from textpipe import pipeline
from textpipe.epub_reader import EpubBook, EpubError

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


def test_broken_deflate_stream_is_handled_like_a_bad_crc(tmp_path):
    """The api shows the exception text to the user, so a damaged member must
    never surface as "Error -3 while decompressing data: invalid distance
    too far back". Like a bad CRC it is a damaged EPUB: an `EpubError` where
    the member is needed (strict reads: the container, the OPF), otherwise
    that member is skipped with a warning and the rest of the book imports."""
    path = tmp_path / "damaged.epub"
    path.write_bytes(_epub_with_broken_deflate_stream())

    with EpubBook(path) as book:
        with pytest.raises(EpubError, match="This EPUB is damaged"):
            book.read_member("EPUB/chapter1.xhtml", strict=True)
        assert book.read_member("EPUB/chapter1.xhtml") == b""

    document_text, chunks = pipeline.run(str(path))
    assert chunks, "the undamaged chapters still import"
