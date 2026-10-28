"""`documents.reading_progress`: how far through a document its saved
reading position is, as a 0..1 fraction of the document's text.

The position itself is a sentence id (`documents.position_sentence_id`,
e.g. `"b12:s3"`) which means nothing without the doc's `chunks.json`, and
the library grid needs a number for every card at once -- so rather than
have `GET /api/docs` open sixty chunk files per request, the fraction is
computed once whenever the position changes (`PUT /{id}/position`, the
KOReader JSON import, the `.sdr` sidecar import -- see
`services/koreader_sidecar.py`) and stored on the row.

The fraction is `chunk.char_start / total_chars` for the chunk that holds
the sentence, with `total_chars` the last chunk's `char_end` -- chunk
granularity (<= ~300 chars) is far finer than any progress display needs,
and `chunks.json` is a fraction of `text.json`'s size. The per-doc
sentence->fraction map is cached in memory keyed on the file's mtime,
since the player PUTs a new position every few seconds while playing.
"""

from __future__ import annotations

import logging
from pathlib import Path

from app.services import chunk_store

_log = logging.getLogger(__name__)

# doc_dir -> (chunks.json mtime_ns, {sentence_id: fraction})
_cache: dict[Path, tuple[int, dict[str, float]]] = {}
_MAX_CACHED_DOCS = 32


def _load_map(doc_dir: Path) -> dict[str, float] | None:
    chunks_path = doc_dir / "chunks.json"
    try:
        mtime_ns = chunks_path.stat().st_mtime_ns
    except OSError:
        return None
    cached = _cache.get(doc_dir)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    try:
        chunks = chunk_store.load_chunks_from_dir_sync(doc_dir)
    except (OSError, ValueError):
        return None
    if not isinstance(chunks, list) or not chunks:
        return None
    total = max((int(c.get("char_end") or 0) for c in chunks), default=0)
    mapping: dict[str, float] = {}
    if total > 0:
        for c in chunks:
            frac = min(1.0, max(0.0, int(c.get("char_start") or 0) / total))
            for sid in c.get("sentence_ids") or []:
                mapping[sid] = frac
    if len(_cache) >= _MAX_CACHED_DOCS:
        _cache.pop(next(iter(_cache)))
    _cache[doc_dir] = (mtime_ns, mapping)
    return mapping


def fraction_for_sentence(doc_dir: Path, sentence_id: str | None) -> float | None:
    """0..1 fraction for `sentence_id`, `0.0` for a cleared position
    (`None`), or `None` if the doc has no readable `chunks.json` yet / the
    sentence isn't in it (callers store NULL in that case -- "unknown",
    not "0%")."""
    if sentence_id is None:
        return 0.0
    mapping = _load_map(doc_dir)
    if mapping is None:
        return None
    return mapping.get(sentence_id)


def invalidate(doc_dir: Path) -> None:
    _cache.pop(doc_dir, None)
