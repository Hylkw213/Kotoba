"""Maps engine word timings (character offsets into the *normalized* text
the engine was given) back to the chunk's *source* text, via textpipe's
normalization span map — the linchpin the plan calls out for anything
beyond Kokoro's native English timings.

`chunks.json` persists `text` and `normalized_text` but not the span map
itself (see `textpipe.types.NormalizedText`), so it's recomputed here via
`textpipe.normalize.normalize(chunk_text)` — deterministic, so recomputing
gives byte-identical spans to what produced `normalized_text` at chunk time
(asserted below as a cheap sanity check).

When several normalized words fall inside one expansion span (e.g. a year
"1999" expanding to "nineteen ninety-nine", three engine words), they all
map to the *same* enclosing source span and are collapsed into one output
word covering that source token, with `s = min(...)`, `e = max(...)`.
"""

from __future__ import annotations

import logging
import math
import re
from typing import Any, Literal

from textpipe.normalize import NormalizedText, map_norm_to_src, normalize

TimingSourceOut = Literal["native", "aligned", "interpolated", "none"]

logger = logging.getLogger(__name__)

_WORD_RE = re.compile(r"\S+")


def _map_word_range(nt: NormalizedText, chunk_text: str, start: int, end: int) -> tuple[int, int]:
    """Maps one word's `[start, end)` normalized-text range to source
    offsets. `map_norm_to_src` (the shared span-map utility) always returns
    the union of every span the query overlaps — right for mapping a whole
    sentence/chunk range, but too coarse here: `normalize()` represents a
    long run of *untouched* text as a single passthrough span (its gap-
    filling doesn't create one span per word), so naively calling it per
    word would map every word in that run to the *entire* run and collapse
    them all together. So: when the query sits fully inside one span that
    is a passthrough (`nt.text[ns:ne] == chunk_text[ss:se]`, i.e. copied
    verbatim, not the output of a transformation), map it with an exact
    per-character offset instead — that keeps distinct untouched words
    distinct. Anything else (the query touches a transformed span, e.g. a
    number/abbreviation expansion, or straddles a span boundary) falls
    back to the shared union logic, which is exactly the desired "collapse
    to the whole source token" behavior for that case.
    """
    overlapping = [s for s in nt.spans if s[1] > start and s[0] < end]
    if len(overlapping) == 1:
        ns, ne, ss, se = overlapping[0]
        if start >= ns and end <= ne and nt.text[ns:ne] == chunk_text[ss:se]:
            return (ss + (start - ns), ss + (end - ns))
    return map_norm_to_src(nt, start, end)


def map_words_to_source(
    engine_words: list[dict[str, Any]],
    chunk_text: str,
    chunk_normalized_text: str,
    language: str | None = None,
) -> list[dict[str, Any]]:
    """`engine_words`: `[{w, s, e, char_start, char_end}, ...]` with
    `char_start`/`char_end` into `chunk_normalized_text`. Returns the same
    shape with offsets into `chunk_text` instead, collapsing runs of
    normalized words that map into the same source span."""
    nt = normalize(chunk_text, language)
    assert nt.text == chunk_normalized_text, (
        "normalize(chunk.text) does not reproduce chunk.normalized_text — "
        "normalize() is expected to be a pure, deterministic function of "
        "chunk.text; something upstream changed it."
    )

    out: list[dict[str, Any]] = []
    pending: dict[str, Any] | None = None
    for w in engine_words:
        src_start, src_end = _map_word_range(nt, chunk_text, w["char_start"], w["char_end"])
        if pending is not None and pending["char_start"] == src_start and pending["char_end"] == src_end:
            pending["s"] = min(pending["s"], w["s"])
            pending["e"] = max(pending["e"], w["e"])
            continue
        if pending is not None:
            out.append(pending)
        pending = {"char_start": src_start, "char_end": src_end, "s": w["s"], "e": w["e"]}
    if pending is not None:
        out.append(pending)

    for entry in out:
        entry["w"] = chunk_text[entry["char_start"] : entry["char_end"]]
    return out


def interpolate_words(chunk_text: str, duration_s: float) -> list[dict[str, Any]]:
    """No timing info at all from the engine: split the *source* text on
    whitespace and distribute `duration_s` proportionally to each token's
    character length. Never emits a word with `s`/`e` of `None`."""
    tokens = [(m.start(), m.end()) for m in _WORD_RE.finditer(chunk_text)]
    if not tokens:
        return []
    total_chars = sum(e - s for s, e in tokens) or 1
    words: list[dict[str, Any]] = []
    t = 0.0
    for s, e in tokens:
        frac = (e - s) / total_chars
        dur = duration_s * frac
        words.append({"w": chunk_text[s:e], "s": t, "e": t + dur, "char_start": s, "char_end": e})
        t += dur
    return words


def sanitize_word_times(words: list[dict[str, Any]], duration_s: float) -> list[dict[str, Any]]:
    """Repairs engine word times in place so the read-along highlight can't
    jump around: every time inside `[0, duration_s]` (a time that isn't a
    number becomes the previous word's end), each word's end no earlier
    than its start, and starts that never go backwards. The words are in
    text order already; their times now are too. Returns `words`."""
    limit = duration_s if duration_s and duration_s > 0 and math.isfinite(duration_s) else None

    def clamp(t: Any, fallback: float) -> float:
        try:
            t = float(t)
        except (TypeError, ValueError):
            return fallback
        if not math.isfinite(t):
            return fallback
        t = max(t, 0.0)
        return min(t, limit) if limit is not None else t

    prev_s = prev_e = 0.0
    for w in words:
        s = max(clamp(w.get("s"), prev_e), prev_s)
        e = max(clamp(w.get("e"), s), s)
        w["s"], w["e"] = s, e
        prev_s, prev_e = s, e
    return words


def compute_words(
    *,
    chunk_text: str,
    chunk_normalized_text: str,
    engine_words: list[dict[str, Any]] | None,
    engine_timing_source: str,
    duration_s: float,
    language: str | None = None,
) -> tuple[list[dict[str, Any]], TimingSourceOut]:
    """Top-level entry point used by the scheduler after a `/synthesize`
    call: maps or interpolates word timings and reports which happened."""
    # "aligned" (Kitten, Zonos, VoxCPM2: timed by the engine's recognizer,
    # engines/common/align.py) has the same shape as native timings.
    if engine_timing_source not in ("native", "aligned") or engine_words is None:
        return interpolate_words(chunk_text, duration_s), "interpolated"
    # `normalized_text` was persisted at extraction time; if textpipe's
    # normalizer has changed since, the span map can't be trusted. That must
    # not fail synthesis (the audio is fine): fall back to proportional timing.
    if normalize(chunk_text, language).text != chunk_normalized_text:
        logger.warning(
            "normalize(chunk.text) no longer reproduces stored normalized_text "
            "(normalizer changed since extraction?); interpolating word timings for chunk %r",
            chunk_text[:60],
        )
        return interpolate_words(chunk_text, duration_s), "interpolated"
    mapped = map_words_to_source(engine_words, chunk_text, chunk_normalized_text, language)
    sanitize_word_times(mapped, duration_s)
    return mapped, "aligned" if engine_timing_source == "aligned" else "native"
