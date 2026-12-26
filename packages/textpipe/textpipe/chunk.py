"""Pack a block's sentences into TTS-ready chunks.

Rules (from the plan):
- Greedy-pack consecutive sentences up to ``max_chunk_chars`` (default 300).
- Never pack across a block boundary (one block's sentences only).
- Minimum ~``min_chunk_chars`` (default 60): short sentences get packed
  with their neighbours; a leftover short tail chunk gets merged into the
  previous chunk when that doesn't blow the packing budget too far.
- A sentence whose normalized length exceeds ``max_chunk_chars`` is split
  into N = ceil(len/budget) roughly equal fragments (never a max-sized piece
  plus a tiny orphan). Cut preference: ``; : — –`` / spaced hyphen, then a
  comma before and/but/which/or/so/..., then any comma or ellipsis, then a
  word boundary that doesn't leave a function word (the, of, for...) dangling.
  Fragments tile the sentence range exactly (no text lost). Each fragment keeps the original sentence's id, so a chunk whose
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

import bisect
import hashlib
import re
from dataclasses import dataclass
from functools import lru_cache

from .language import CJK_RE, is_cjk
from .normalize import normalize
from .types import Block, Chunk, PipelineOptions, Sentence

_HEADING_KINDS = {"title", "section-header"}

# Cut-point tiers for split_long_text, best first. Each regex's match END is
# the cut offset (the left piece keeps the punctuation).
_CUT_TIERS = [
    re.compile(r"[;:\u2014\u2013]\s*|\s+-\s+|[。！？；：]+[」』”’）]*"),
    re.compile(r",\s+(?=(?:and|but|which|or|so|yet|because|while|although|though|whereas)\b)"),
    re.compile(r",\s+|(?:\.\.\.|\u2026)\s*|[，、」』]|,(?=[\u4e00-\u9fff])"),
]
# A cut must leave each side at least this fraction of the ideal piece size.
_MIN_SIDE = 0.5
# Never end a piece on one of these ("for | the blood-spattered guilt").
_FUNCTION_WORDS = frozenset(
    "the a an of for to in on with and or but at by from as that".split()
)


@dataclass
class Piece:
    sentence_id: str
    start: int
    end: int
    text: str


@lru_cache(maxsize=4096)  # packing measures the same sentences again
def _norm_len(text: str) -> int:
    """Length of `text` after TTS normalization.

    Chunk budgets are spent against the text the ENGINE receives, not the
    source: normalization expands tokens ("1999" -> "nineteen ninety-nine",
    "Dr." -> "Doctor"), and a chunk that fits in 300 source chars can blow
    past an engine's max_chars once expanded (the engine then 400s).
    """
    return len(normalize(text).text)


def _nearest(
    candidates: list[int], target: float, length: int, lo: float, hi: float, max_len: int, parts: int
) -> int | None:
    # the cut must not force an extra piece (ceil on each side sums to `parts`)
    ok = [
        c
        for c in candidates
        if 0 < c < length
        and lo <= c <= hi
        and -(-c // max_len) + -(-(length - c) // max_len) <= parts
    ]
    if not ok:
        return None
    return min(ok, key=lambda c: abs(c - target))


_SPACE_RE = re.compile(r"\s+")
# How far past a cut's furthest possible position `split_long_text` and
# `_word_cut` look: enough for `_CUT_TIERS`' lookahead (", although").
_SCAN_MARGIN = 64


def _word_cut(text: str, target: float, start: int = 0) -> int:
    """Word-boundary cut nearest `target` in `text[start:]` (the result is
    relative to `start` too), moved back so the left piece doesn't end on a
    dangling function word.

    Only scans up to a little past `target`, where the cut almost always
    is; the rest of the text only when no space there can be the nearest."""
    n = len(text) - start
    window = min(n, int(target) + _SCAN_MARGIN)
    limit = n if window == n else window  # a space run cut off at the window's end doesn't count
    spaces = [c for m in _SPACE_RE.finditer(text, start, start + window) if 0 < (c := m.end() - start) < limit]
    if window < n and (not spaces or min(abs(c - target) for c in spaces) >= window - target):
        spaces = [c for m in _SPACE_RE.finditer(text, start) if 0 < (c := m.end() - start) < n]
    if not spaces:
        return max(1, min(int(target), n - 1))
    cut = nearest = min(spaces, key=lambda c: abs(c - target))
    while True:
        # `text[start:start + cut].rstrip()`, then its last word, without
        # copying the piece on every step back.
        e = start + cut
        while e > start and text[e - 1].isspace():
            e -= 1
        k = text.rfind(" ", start, e)
        j = k - start if k != -1 else -1
        if j <= 0:
            # Back at the first word. If that's a function word too, the
            # whole piece is nothing but them: no cut is better than another,
            # so keep the even one rather than a one-word piece.
            first = text[start:e].lower().strip("\"'()[] ")
            return nearest if first in _FUNCTION_WORDS else cut
        last = text[k + 1 : e].lower().strip("\"'()[]")
        if last not in _FUNCTION_WORDS:
            break
        i = bisect.bisect_right(spaces, min(j + 1, cut - 1)) - 1  # `spaces` is ascending
        if i < 0:
            break
        cut = spaces[i]
    return cut


def split_long_text(text: str, max_len: int = 350) -> list[tuple[int, int]]:
    """Split text into (start, end) sub-ranges each <= max_len. Ranges tile
    [0, len(text)) exactly.

    Aims for N = ceil(len/max_len) roughly equal pieces: the first cut goes
    nearest len/N, at the best boundary available (``; : - -`` and spaced
    hyphen, then comma before a conjunction, then any comma/ellipsis, then
    a word boundary that avoids stranding a function word), and the rest is
    split the same way, in a loop. Each cut only scans the text up to a
    little past where it can fall, so even a huge input splits in linear
    time (it used to recurse once per piece, rescanning the rest each time)."""
    out: list[tuple[int, int]] = []
    offset = 0
    total = len(text)
    while total - offset > max_len:
        n = total - offset
        parts = -(-n // max_len)
        target = n / parts
        lo, hi = target * _MIN_SIDE, target * (2 - _MIN_SIDE)
        # A cut lands at `hi` at most; a match ending there may need a few
        # characters of lookahead past it.
        end = offset + int(hi) + _SCAN_MARGIN
        cut = None
        for rx in _CUT_TIERS:
            ends = [m.end() - offset for m in rx.finditer(text, offset, end)]
            cut = _nearest(ends, target, n, lo, hi, max_len, parts)
            if cut is not None:
                break
        if cut is None:
            cut = _word_cut(text, target, offset)
        cut = max(1, min(cut, n - 1))
        out.extend((s + offset, e + offset) for s, e in split_long_text(text[offset : offset + cut], max_len))
        offset += cut
    out.append((offset, total))
    return out


def _sentence_to_pieces(
    sentence_id: str, start: int, end: int, text: str, max_chunk_chars: int = 300
) -> list[Piece]:
    norm = _norm_len(text)
    if norm <= max_chunk_chars:
        return [Piece(sentence_id, start, end, text)]
    # budget in SOURCE chars, shrunk by the normalization expansion ratio
    ratio = max(1.0, norm / max(1, len(text)))
    src_budget = max(40, int(max_chunk_chars / ratio))
    pieces = []
    for s, e in split_long_text(text, src_budget):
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
    out: list[Piece] = []
    for _ in range(4):
        ratio = _norm_len(piece.text) / max(1, len(piece.text))
        src_budget = min(src_budget, int(max_chunk_chars / max(ratio, 1.0)))
        src_budget = max(40, src_budget)
        out = []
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
    """The pieces with a space between them; Chinese and Japanese ones as they
    stand, so a place in the chunk stays the same place in the book."""
    text = group[0].text
    for before, piece in zip(group, group[1:]):
        glued = piece.start == before.end and CJK_RE.match(piece.text)
        text += piece.text if glued else f" {piece.text}"
    return text


def _whole_sentences(sentences: list[Sentence]) -> list[list[Sentence]]:
    """Each sentence with the parts it was cut into (`sentence_parts.py`)."""
    out: list[list[Sentence]] = []
    for s in sentences:
        if s.continues and out:
            out[-1].append(s)
        else:
            out.append([s])
    return out


def _group_sentence_ids(group: list[Piece], parts: dict[str, list[Sentence]]) -> list[str]:
    ids: list[str] = []
    for p in group:
        for s in parts[p.sentence_id]:
            if s.char_start < p.end and s.char_end > p.start and s.id not in ids[-1:]:
                ids.append(s.id)
    return ids


def _budget(text: str, opts: PipelineOptions) -> tuple[int, int]:
    """(max, min) characters per chunk. A Chinese or Japanese character takes
    about as long to say as 2.5 letters."""
    if is_cjk(text):
        return int(opts.max_chunk_chars / 2.5), int(opts.min_chunk_chars / 2.5)
    return opts.max_chunk_chars, opts.min_chunk_chars


def chunk_block(
    document_text: str, block: Block, opts: PipelineOptions, language: str | None = None
) -> list[Chunk]:
    """Build Chunk objects for one block's sentences. IDs/index are block-
    local (``<block.id>:<i>``, ``i``); pipeline.py renumbers them globally
    and fixes up the very first chunk's gap_before_ms to 0."""
    max_chars, min_chars = _budget(block.text, opts)
    all_pieces: list[Piece] = []
    parts = {whole[0].id: whole for whole in _whole_sentences(block.sentences)}
    for first, whole in parts.items():
        start, end = whole[0].char_start, whole[-1].char_end
        text = document_text[start:end]
        if not text.strip():
            continue
        all_pieces.extend(_sentence_to_pieces(first, start, end, text, max_chars))

    if not all_pieces:
        return []

    groups = _pack_pieces(all_pieces, max_chars)
    groups = _merge_short_tail(groups, min_chars, max_chars)
    groups = _enforce_norm_limit(groups, max_chars)

    is_heading = block.kind in _HEADING_KINDS
    chunks: list[Chunk] = []
    for i, group in enumerate(groups):
        text = _group_text(group)
        nt = normalize(text, language)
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
                sentence_ids=_group_sentence_ids(group, parts),
                char_start=group[0].start,
                char_end=group[-1].end,
                text=text,
                normalized_text=nt.text,
                text_hash=text_hash,
                gap_before_ms=gap_before_ms,
                is_heading=is_heading,
                continues=group[0].start > parts[group[0].sentence_id][0].char_start,
                language=language,
            )
        )
    return chunks
