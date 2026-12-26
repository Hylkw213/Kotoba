"""Shared image post-processing for embedded document images (EPUB <img>/
SVG <image>, PDF "picture" boxes rendered/extracted by extract.py): size
capping and content-hash naming so identical image bytes reused across a
document (e.g. a repeated logo) dedupe to a single on-disk file.

Uses Pillow (a real dependency -- see pyproject.toml, not conditional, so
this always works both under `uv run` and in the `apps/api` Docker image)
for decoding/resizing. Only ever runs on raster bytes already extracted by
epub.py/extract.py (a manifest item's bytes, an extracted PDF XObject, or a
rendered page-clip PNG) -- never on SVG, which is unsupported (see
epub.py's module docstring: no `cairosvg` dependency).
"""

from __future__ import annotations

import hashlib
import io

from PIL import Image

# Longer side, in pixels, an embedded image is downscaled to if it exceeds
# this -- keeps a full-resolution photo scan from ballooning a document's
# `images/` dir (and the browser payload for the reader) for no benefit at
# reader-column display sizes.
MAX_DIMENSION = 2000

_PILLOW_FORMAT_BY_EXT = {
    "jpg": "JPEG",
    "jpeg": "JPEG",
    "png": "PNG",
    "gif": "GIF",
    "webp": "WEBP",
}


def probe(data: bytes) -> tuple[int, int] | None:
    """Returns (width, height) for `data`, or None if Pillow can't decode
    it (e.g. malformed bytes, or a format it doesn't support)."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            return im.size
    except Exception:
        return None


def downscale_if_needed(data: bytes, ext: str, max_dimension: int = MAX_DIMENSION) -> tuple[bytes, str, int, int]:
    """Returns `(data, ext, width, height)`. If Pillow can't decode `data`
    at all, returns `(data, ext, 0, 0)` unchanged -- callers should treat a
    `(0, 0)` size as "dimensions unknown" rather than fail the whole
    extraction over one bad image. If the longer side is already
    <= `max_dimension`, returns the original bytes byte-for-byte (no
    re-encoding, so a JPEG stays exactly the source JPEG). Otherwise
    resizes (Lanczos) so the longer side is `max_dimension` and re-encodes
    in the same format (falling back to PNG for a format Pillow can't
    re-save, e.g. one it can only read).

    `max_dimension` defaults to the module-level `MAX_DIMENSION` (embedded
    document images); callers wanting a smaller cap -- e.g.
    `covers.py`'s cover thumbnails, which only ever render at library-grid
    tile size -- pass a smaller value explicitly."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            width, height = im.size
            if max(width, height) <= max_dimension:
                return data, ext, width, height
            scale = max_dimension / max(width, height)
            new_size = (max(1, round(width * scale)), max(1, round(height * scale)))
            resized = im.convert("RGBA") if im.mode in ("P", "LA") else im.copy()
            resized = resized.resize(new_size, Image.Resampling.LANCZOS)
            save_format = _PILLOW_FORMAT_BY_EXT.get(ext.lower()) or im.format or "PNG"
            if save_format == "JPEG" and resized.mode in ("RGBA", "P", "LA"):
                resized = resized.convert("RGB")
            buf = io.BytesIO()
            resized.save(buf, format=save_format)
            return buf.getvalue(), ext, new_size[0], new_size[1]
    except Exception:
        return data, ext, 0, 0


def content_hash(data: bytes) -> str:
    """A short, filesystem-safe, deterministic id for `data` -- used as the
    on-disk/URL filename stem so identical bytes across a document (or
    across re-extractions of the same document) always land at the same
    path, giving dedup for free."""
    return hashlib.sha256(data).hexdigest()[:16]
