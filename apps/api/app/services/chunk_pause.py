"""The pause between consecutive chunks of continuous playback.

Each chunk is synthesized (and silence-trimmed by the engine) on its own, so
consecutive chunks would meet with ~0.12 s of silence, shorter than the
engine's own sentence pauses. Everything that streams chunk audio to a player
or lays chunks end to end (`.webm`/`.opus` routes, `/audio/durations`, exports)
therefore appends TRAILING silence of `tail_pause_ms` to each chunk. Trailing
(not leading) keeps the word timings, which start at 0 at the chunk start,
valid unchanged.

`tail_pause_ms(chunk) = CHUNK_PAUSE_MS + gap_before_ms of the next chunk that
is actually played` (textpipe's `gap_before_ms`: 400 before a paragraph, 1000
before a heading); the last chunk gets just `CHUNK_PAUSE_MS`.

Exception: a long sentence can be split across chunks (consecutive chunks
share a sentence id: the next played chunk's first `sentence_ids` entry is
this chunk's last, or it is marked `continues`). A sentence-boundary pause in the middle of a sentence
sounds broken, so such a chunk gets only `CONTINUATION_PAUSE_MS` (the engine's
trimmed ~0.12 s plus this is about a normal word gap) and no `gap_before_ms`.

The pad is part of the cached padded file's name (`audio_store._levelled_path`),
so changed pauses just produce new files lazily; old `.pad<ms>` files stay
orphaned until the chunk's audio is regenerated/dropped.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import Any

CHUNK_PAUSE_MS = 350
CONTINUATION_PAUSE_MS = 60


def tail_pauses_ms(chunks: Iterable[dict[str, Any]], skipped_ids: Collection[str] = ()) -> dict[str, int]:
    """`{chunk_id: tail pause in ms}` for every chunk (any order; sorted by
    `index` here). `skipped_ids` are chunks that are not played (skipped
    blocks, failed chunks): they never count as "the next chunk" for the one
    before them, so the pause there is decided by the next played chunk."""
    out: dict[str, int] = {}
    next_gap = 0
    next_first: str | None = None  # first sentence id of the next played chunk
    next_continues = False
    for c in sorted(chunks, key=lambda c: c.get("index", 0), reverse=True):
        sids = c.get("sentence_ids") or []
        if sids and next_first is not None and (next_continues or sids[-1] == next_first):
            out[c["id"]] = CONTINUATION_PAUSE_MS
        else:
            out[c["id"]] = CHUNK_PAUSE_MS + int(next_gap)
        if c["id"] not in skipped_ids:
            next_gap = c.get("gap_before_ms") or 0
            next_first = sids[0] if sids else None
            next_continues = bool(c.get("continues"))
    return out
