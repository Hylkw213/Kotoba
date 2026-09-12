"""Pack a block's sentences into TTS-ready chunks.

Rules (from the plan):
- Greedy-pack consecutive sentences up to ``max_chunk_chars`` (default 300).
- Never pack across a block boundary (one block's sentences only).
- Minimum ~``min_chunk_chars`` (default 60): short sentences get packed
  with their neighbours; a leftover short tail chunk gets merged into the
  previous chunk when that doesn't blow the packing budget too far.
- A sentence longer than 350 chars is split (it would otherwise force an
  oversized, unsplittable chunk): first at ``; : —``, then at the nearest
  ``, and|, but|, which`` to the midpoint, then a hard word-boundary wrap.
  Each fragment keeps the original sentence's id, so a chunk whose
  ``sentence_ids`` repeats an id already used by the previous chunk is
  implicitly a continuation of that split sentence.
- ``gap_before_ms``: 1000 before a heading block's first chunk, 400 before
  any other block's first chunk (paragraph break), 0 for every other chunk
  (mid-paragraph). The very first chunk of the whole document is special-
  cased to 0 by ``pipeline.py`` once chunks are assembled in doc order.
- ``is_heading`` mirrors the owning block's kind.
- ``text_hash = sha256(normalized_text.encode()).hexdigest()``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from .normalize import normalize
from .types import Block, Chunk, PipelineOptions

_HEADING_KINDS = {"title", "section-header"}

_STAGE1_RE = re.compile(r"[;:—]\s*")
_STAGE2_RE = re.compile(r",\s+(?:and|but|which)\b")


@dataclass
class Piece:
    sentence_id: str
    start: int
    end: int
    text: str


def _norm_len(text: str) -> int:
    """Length of `text` after TTS normalization.

    Chunk budgets are spent against the text the ENGINE receives, not the
    source: normalization expands tokens ("1999" -> "nineteen ninety-nine",
    "Dr." -> "Doctor"), and a chunk that fits in 300 source chars can blow
    past an engine's max_chars once expanded (the engine then 400s).
    """
    return len(normalize(text).text)


def _best_cut(text: str, candidates: list[int]) -> int | None:
    if not candidates:
        return None
    mid = len(text) / 2
    # avoid degenerate cuts that leave an empty side
    candidates = [c for c in candidates if 0 < c < len(text)]
    if not candidates:
        return None
    return min(candidates, key=lambda c: abs(c - mid))


def _word_boundary_cut(text: str, max_len: int) -> int:
    idx = text.rfind(" ", 0, max_len)
    if idx <= 0:
        return min(max_len, len(text))
    return idx + 1


def split_long_text(text: str, max_len: int = 350) -> list[tuple[int, int]]:
    """Split text into (start, end) sub-ranges each <= max_len, cutting at
    the best available boundary. Ranges tile [0, len(text)) exactly."""
    if len(text) <= max_len:
        return [(0, len(text))]

    cut = _best_cut(text, [m.end() for m in _STAGE1_RE.finditer(text)])
    if cut is None:
        cut = _best_cut(text, [m.end() for m in _STAGE2_RE.finditer(text)])
    if cut is None:
        cut = _word_boundary_cut(text, max_len)
    cut = max(1, min(cut, len(text) - 1))

    left = text[:cut]
    right = text[cut:]
    left_ranges = split_long_text(left, max_len)
    right_ranges = [(s + cut, e + cut) for s, e in split_long_text(right, max_len)]
    return left_ranges + right_ranges


def _sentence_to_pieces(sentence_id: str, start: int, end: int, text: str) -> list[Piece]:
    if len(text) <= 350:
        return [Piece(sentence_id, start, end, text)]
    pieces = []
    for s, e in split_long_text(text, 350):
        frag = text[s:e].strip()
        if not frag:
            continue
        # re-derive absolute offsets accounting for stripped leading space
        lead_ws = len(text[s:e]) - len(text[s:e].lstrip())
        pieces.append(Piece(sentence_id, start + s + lead_ws, start + s + lead_ws + len(frag), frag))
    return pieces


def _pack_pieces(pieces: list[Piece], max_chunk_chars: int) -> list[list[Piece]]:
    groups: list[list[Piece]] = []
    current: list[Piece] = []
    current_len = 0
    for piece in pieces:
        if not piece.text:
            continue
        piece_len = _norm_len(piece.text)
        if not current:
            current = [piece]
            current_len = piece_len
            continue
        proposed_len = current_len + 1 + piece_len
        if proposed_len <= max_chunk_chars:
            current.append(piece)
            current_len = proposed_len
        else:
            groups.append(current)
            current = [piece]
            current_len = piece_len
    if current:
        groups.append(current)
    return groups


def _merge_short_tail(groups: list[list[Piece]], min_chunk_chars: int, max_chunk_chars: int) -> list[list[Piece]]:
    if len(groups) < 2:
        return groups
    merged: list[list[Piece]] = [groups[0]]
    for group in groups[1:]:
        group_len = _norm_len(_group_text(group))
        if group_len < min_chunk_chars:
            prev = merged[-1]
            prev_len = _norm_len(_group_text(prev))
            if prev_len + 1 + group_len <= max_chunk_chars:
                merged[-1] = prev + group
                continue
        merged.append(group)
    return merged


def _split_piece_to_fit(piece: Piece, max_chunk_chars: int) -> list[Piece]:
    """Re-split a single piece whose NORMALIZED text alone exceeds the budget.

    Shrink the source-side budget by the observed expansion ratio until every
    fragment fits; give up after a few rounds and return what we have (the
    scheduler treats an over-long chunk as a permanent failure, so this is a
    best effort, not a guarantee we can always meet).
    """
    src_budget = max_chunk_chars
    for _ in range(4):
        ratio = _norm_len(piece.text) / max(1, len(piece.text))
        src_budget = min(src_budget, int(max_chunk_chars / max(ratio, 1.0)))
        src_budget = max(40, src_budget)
        out: list[Piece] = []
        for start, end in split_long_text(piece.text, src_budget):
            frag = piece.text[start:end].strip()
            if not frag:
                continue
            lead_ws = len(piece.text[start:end]) - len(piece.text[start:end].lstrip())
            abs_start = piece.start + start + lead_ws
            out.append(Piece(piece.sentence_id, abs_start, abs_start + len(frag), frag))
        if all(_norm_len(p.text) <= max_chunk_chars for p in out):
            return out
        src_budget = int(src_budget * 0.7)
    return out or [piece]


def _enforce_norm_limit(groups: list[list[Piece]], max_chunk_chars: int) -> list[list[Piece]]:
    """Final guard: normalization is not compositional, so a packed group can
    still exceed the budget even when each piece fit individually."""
    out: list[list[Piece]] = []
    for group in groups:
        if _norm_len(_group_text(group)) <= max_chunk_chars:
            out.append(group)
            continue
        if len(group) == 1:
            out.extend([p] for p in _split_piece_to_fit(group[0], max_chunk_chars))
            continue
        # re-pack this group's pieces one at a time, verifying as we go
        current: list[Piece] = []
        for piece in group:
            candidate = current + [piece]
            if current and _norm_len(_group_text(candidate)) > max_chunk_chars:
                out.append(current)
                current = [piece]
            else:
                current = candidate
        if current:
            if _norm_len(_group_text(current)) > max_chunk_chars and len(current) == 1:
                out.extend([p] for p in _split_piece_to_fit(current[0], max_chunk_chars))
            else:
                out.append(current)
    return out


def _group_text(group: list[Piece]) -> str:
    return " ".join(p.text for p in group)


def _group_sentence_ids(group: list[Piece]) -> list[str]:
    ids: list[str] = []
    for p in group:
        if not ids or ids[-1] != p.sentence_id:
            ids.append(p.sentence_id)
    return ids


def chunk_block(document_text: str, block: Block, opts: PipelineOptions) -> list[Chunk]:
    """Build Chunk objects for one block's sentences. IDs/index are block-
    local (``<block.id>:<i>``, ``i``); pipeline.py renumbers them globally
    and fixes up the very first chunk's gap_before_ms to 0."""
    all_pieces: list[Piece] = []
    for sentence in block.sentences:
        text = document_text[sentence.char_start : sentence.char_end]
        if not text.strip():
            continue
        all_pieces.extend(_sentence_to_pieces(sentence.id, sentence.char_start, sentence.char_end, text))

    if not all_pieces:
        return []

    groups = _pack_pieces(all_pieces, opts.max_chunk_chars)
    groups = _merge_short_tail(groups, opts.min_chunk_chars, opts.max_chunk_chars)
    groups = _enforce_norm_limit(groups, opts.max_chunk_chars)

    is_heading = block.kind in _HEADING_KINDS
    chunks: list[Chunk] = []
    for i, group in enumerate(groups):
        text = _group_text(group)
        nt = normalize(text)
        text_hash = hashlib.sha256(nt.text.encode("utf-8")).hexdigest()
        gap_before_ms = 0
        if i == 0:
            gap_before_ms = 1000 if is_heading else 400
        chunks.append(
            Chunk(
                id=f"{block.id}:{i}",
                index=i,
                chapter_id=block.chapter_id,
                block_id=block.id,
                sentence_ids=_group_sentence_ids(group),
                char_start=group[0].start,
                char_end=group[-1].end,
                text=text,
                normalized_text=nt.text,
                text_hash=text_hash,
                gap_before_ms=gap_before_ms,
                is_heading=is_heading,
            )
        )
    return chunks
