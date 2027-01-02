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
and `chunks.json` is a fraction of `text.json`'s size. At the last sentence
that is read it is 1 (`is_last_read`). The per-doc
sentence->fraction map is cached in memory keyed on the file's mtime,
since the player PUTs a new position every few seconds while playing.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from app.services import chunk_store
from app.services.recording_parts import unread_parts

_log = logging.getLogger(__name__)

# doc_dir -> (chunks.json mtime_ns, {sentence_id: fraction})
_cache: dict[Path, tuple[int, dict[str, float]]] = {}
# doc_dir -> (text.json mtime_ns, each block's last sentence and, for a block
# that can be skipped, its kind)
_ends: dict[Path, tuple[int, list[tuple[str, str | None]]]] = {}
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


def is_last_read(doc_dir: Path, sentence_id: str | None, by_kind: dict[str, bool]) -> bool:
    """Whether nothing that is read aloud comes after `sentence_id`: the book
    is done there, also with a list of references after it, or when it is so
    short that its last chunk starts well before 99%. `by_kind`: the kinds of
    block this book leaves out (`documents.skip_kinds`). Reads two files the
    first time: call off the event loop."""
    if by_kind.get("unread"):
        return _is_last_recorded(doc_dir, sentence_id)
    path = doc_dir / "text.json"
    try:
        mtime_ns = path.stat().st_mtime_ns
        cached = _ends.get(doc_dir)
        if cached is None or cached[0] != mtime_ns:
            blocks = json.loads(path.read_text(encoding="utf-8")).get("blocks", [])
            ends = [
                (b["sentences"][-1]["id"], b.get("kind") if b.get("skippable") else None)
                for b in blocks
                if b.get("sentences")
            ]
            if len(_ends) >= _MAX_CACHED_DOCS:
                _ends.pop(next(iter(_ends)), None)
            cached = _ends[doc_dir] = (mtime_ns, ends)
    except (OSError, ValueError, KeyError):
        return False
    for last, kind in reversed(cached[1]):
        read = not (kind and by_kind.get(kind))
        if sentence_id == last or (not read and sentence_id and sentence_id.split(":")[0] == last.split(":")[0]):
            return True
        if read:
            return False
    return False


# More of the book than this after the last part a recording has: that is a
# recording of its first part, not an afterword. In step with `playerRuntime.ts`.
MUCH_UNREAD = 0.1


def _is_last_recorded(doc_dir: Path, sentence_id: str | None) -> bool:
    try:
        chunks = chunk_store.load_chunks_from_dir_sync(doc_dir)
    except (OSError, ValueError):
        return False
    unread = unread_parts(doc_dir)
    at = next((i for i in reversed(range(len(chunks))) if unread.get(chunks[i]["id"]) != chunks[i].get("text_hash")), None)
    if at is None or not sentence_id:
        return False
    end = chunks[-1]["char_end"]
    if end <= 0 or (end - chunks[at]["char_end"]) / end > MUCH_UNREAD:
        return False
    return sentence_id in chunks[at]["sentence_ids"][-1:] or any(sentence_id in c["sentence_ids"] for c in chunks[at + 1 :])


def invalidate(doc_dir: Path) -> None:
    _cache.pop(doc_dir, None)
    _ends.pop(doc_dir, None)
