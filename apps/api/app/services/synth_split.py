"""Synthesize text longer than an engine's `max_chars` in pieces.

textpipe keeps every chunk's `normalized_text` within the engine limit when
a book is imported, but normalization rules change over time and
`startup_repairs.backfill_normalization_fixes` rewrites stored chunks in place
("235-8" -> "two hundred and thirty-five to eight", "Pelagius II" ->
"Pelagius the Second"), which can push a chunk a few characters past the
limit. The engine then 400s, deterministically, and the part can never be
prepared. Instead, `EngineManager` splits such text at the best clause
boundary (textpipe's own `split_long_text`), synthesizes each piece, and
joins the results here into one response shaped exactly like a single
engine call: one WAV, word timings shifted onto the whole text.
"""

from __future__ import annotations

import base64
import io
import re
import wave

from textpipe.chunk import split_long_text

from app.engine_schemas import SynthesizeMeta, SynthesizeResponse, WordTiming

# The engine contract's 400 detail (`engines/common/server.py`).
_MAX_CHARS_RE = re.compile(r"text exceeds max_chars \((\d+) > (\d+)\)")


def max_chars_from_error(body: str) -> int | None:
    """The limit named in an engine's "text exceeds max_chars" 400, if any."""
    m = _MAX_CHARS_RE.search(body)
    return int(m.group(2)) if m else None


def split_for_engine(text: str, limit: int) -> list[tuple[int, int]]:
    """(start, end) ranges of `text`, each piece stripped of surrounding
    whitespace and at most `limit` characters, in order. Empty pieces are
    dropped."""
    out: list[tuple[int, int]] = []
    for s, e in split_long_text(text, limit):
        piece = text[s:e]
        lead = len(piece) - len(piece.lstrip())
        trail = len(piece) - len(piece.rstrip())
        if e - trail > s + lead:
            out.append((s + lead, e - trail))
    return out


def join_synths(pieces: list[tuple[int, SynthesizeResponse]], seed: int | None) -> SynthesizeResponse:
    """Joins per-piece responses (each paired with its piece's start offset
    in the full text) into one: PCM concatenated, words shifted in time by
    the audio before them and in `char_start`/`char_end` by the piece
    offset. If any piece came back without word timings the joined response
    has none either (`timing_source="none"`), so the caller interpolates
    over the whole chunk rather than mixing native and missing timings."""
    if not pieces:
        raise ValueError("no pieces to join")
    rate: int | None = None
    params = None
    frames: list[bytes] = []
    words: list[WordTiming] | None = []
    elapsed = 0.0
    gen_time = 0.0
    retries = 0
    degraded = False
    source = "native"
    for offset, synth in pieces:
        with wave.open(io.BytesIO(base64.b64decode(synth.audio_wav_b64)), "rb") as wf:
            p = (wf.getnchannels(), wf.getsampwidth(), wf.getframerate())
            if params is None:
                params, rate = p, wf.getframerate()
            elif p != params:
                raise ValueError(f"engine returned mismatched audio formats: {params} vs {p}")
            n = wf.getnframes()
            frames.append(wf.readframes(n))
        if words is not None:
            if synth.words is None or synth.timing_source == "none":
                words = None
            else:
                source = synth.timing_source
                for w in synth.words:
                    words.append(
                        WordTiming(
                            w=w.w,
                            s=w.s + elapsed,
                            e=w.e + elapsed,
                            char_start=w.char_start + offset,
                            char_end=w.char_end + offset,
                        )
                    )
        assert rate is not None
        elapsed += n / rate
        gen_time += synth.meta.gen_time_s
        retries += synth.meta.retries
        degraded = degraded or synth.meta.degraded

    assert params is not None and rate is not None
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(params[0])
        out.setsampwidth(params[1])
        out.setframerate(rate)
        for f in frames:
            out.writeframes(f)
    return SynthesizeResponse(
        sample_rate=rate,
        duration_s=elapsed,
        audio_wav_b64=base64.b64encode(buf.getvalue()).decode("ascii"),
        words=words,
        timing_source=source if words is not None else "none",
        meta=SynthesizeMeta(seed=seed, gen_time_s=gen_time, retries=retries, degraded=degraded),
    )
