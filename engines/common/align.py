"""Forced alignment for engines with no native word timings (M5).

`ctc-forced-aligner` (https://github.com/MahmoudAshraf97/ctc-forced-aligner,
installed from git — the PyPI package of the same name is a namesquat, NOT
this project) run against `facebook/wav2vec2-base-960h` (NOT the NC-licensed
MMS weights) gives us per-word start/end times in the synthesized audio.
`align()` turns that into the uniform `{w, s, e, char_start, char_end}` shape
from `common.schemas`.

Used by Chatterbox, Qwen3-TTS, and TADA backends (`timing_source="aligned"`).
Not implemented in M0 — Kokoro uses native timestamps instead.

Implementation notes (read before touching this file):

- The aligner model is loaded lazily and cached as a module-level singleton
  per device (`_load`), on whichever device the caller passes (normally the
  engine's own `self.device`). `HF_HOME` is set by compose, so
  `transformers.AutoModelForCTC.from_pretrained` caches weights under
  `/models/hf` automatically — no extra plumbing needed here.
- wav2vec2's vocabulary is plain English letters (+apostrophe); it has no
  digits or punctuation. `ctc_forced_aligner`'s own `preprocess_text` +
  `get_alignments`/`get_spans` pipeline *crashes* (assertion error) if you
  feed it a word that contains an out-of-vocabulary character, because the
  per-word token list it builds for bookkeeping (`tokens_starred`) and the
  actual CTC-decoded target sequence silently diverge as soon as one
  character gets filtered out (empty/numeral words, "3D", "COVID19", ...).
  So *before* calling into the library we filter each whitespace-delimited
  word down to the characters the model's tokenizer actually knows about;
  words that end up with zero alignable characters (numbers, bare
  punctuation, emoji, ...) are dropped from the aligner's input entirely
  (not fed to it at all) and their timing is interpolated afterwards from
  neighbouring aligned words — proportionally by character length, the same
  trick `engines/kokoro/engine.py::_fill_timestamps` uses for punctuation
  tokens. This is also the fallback if alignment fails outright for any
  other reason: we never raise out of `align()`, we degrade to full
  proportional interpolation and let `guard.py`'s coverage check flag it.
- Word spans (`char_start`/`char_end`) come directly from a `\\S+` scan over
  the *original* `text` — not from the library's own text splitting — so
  `text[char_start:char_end] == w` always holds, satisfying the contract
  test's offset invariant regardless of how normalization inside the
  aligner mangled its copy of the word.
- The pre-filter/index-mapping/interpolation pipeline is split into pure
  helpers (`_prefilter`, `_map_aligned_results`, `_interpolate`,
  `_enforce_invariants`) with no torch dependency, so it's unit-testable
  against a faked aligner `results` list without a GPU — see
  `engines/common/tests/test_align.py`. `_map_aligned_results` in
  particular discards the *entire* aligned-results mapping (falling back
  to full interpolation) rather than trusting a partial/positionally-
  shifted one whenever the aligner returns a different number of segments
  than words were sent to it — trusting a naive `zip` there would silently
  attribute one word's real timing to a different word. `_enforce_invariants`
  is a final defensive pass applied on every return path that clamps any
  span/timestamp forward (never backward) to guarantee non-overlapping,
  monotonically increasing output regardless of what upstream produced.
"""

from __future__ import annotations

import logging
import os
import re
import threading

import numpy as np

from common.schemas import WordTiming

# `torch` (and, transitively, `ctc_forced_aligner`) is only imported lazily,
# inside the functions that actually touch the model/GPU (`_load`,
# `_to_waveform`, `align()`'s device check, `_run_aligner`'s callees). That
# keeps the pure pre-filter/index-mapping/interpolation/invariant helpers
# below (`_prefilter`, `_map_aligned_results`, `_interpolate`,
# `_enforce_invariants`) importable — and unit-testable — without torch or a
# GPU; see `engines/common/tests/test_align.py`.

logger = logging.getLogger("engine.align")

MODEL_ID = "facebook/wav2vec2-base-960h"
ALIGN_SAMPLE_RATE = 16000
LANGUAGE = "eng"

_WORD_RE = re.compile(r"\S+")

_lock = threading.Lock()
_cache: dict[str, object] = {"device": None, "model": None, "tokenizer": None, "vocab": None}


def _load(device: str):
    with _lock:
        if _cache["device"] == device and _cache["model"] is not None:
            return _cache["model"], _cache["tokenizer"], _cache["vocab"]

        import torch
        from ctc_forced_aligner import load_alignment_model

        logger.info("loading forced-alignment model %s on device=%s", MODEL_ID, device)
        model, tokenizer = load_alignment_model(device, MODEL_ID, None, torch.float32)
        vocab = {k.lower(): v for k, v in tokenizer.get_vocab().items()}
        _cache.update(device=device, model=model, tokenizer=tokenizer, vocab=vocab)
        logger.info("forced-alignment model ready")
        return model, tokenizer, vocab


def _vocab_chars(vocab: dict[str, int]) -> set[str]:
    """Single-character vocab entries — the alphabet the CTC model can
    actually emit. Multi-char special tokens (<pad>, <s>, ...) are excluded;
    they're never valid word content."""
    return {k for k in vocab if len(k) == 1}


def _alignable(word: str, allowed: set[str]) -> str:
    """Normalize `word` the way the aligner will, then strip anything not
    in `allowed` so the token we hand the aligner exactly matches what it
    can decode (see module docstring for why this must be exact)."""
    from ctc_forced_aligner.text_utils import text_normalize

    normalized = text_normalize(word, LANGUAGE)
    return "".join(ch for ch in normalized if ch in allowed)


def _prefilter(
    words_raw: list[str], allowed: set[str]
) -> tuple[list[int], list[str], list[str]]:
    """Pure pre-filter step: decide which whitespace-delimited words are
    alignable at all, and build the aligner's input in lockstep.

    Returns `(align_idx, tokens, text_pieces)`, all the same length —
    `align_idx[j]` is the index into `words_raw` that `tokens[j]`/
    `text_pieces[j]` came from. A word whose `_alignable()` filtering
    leaves zero characters (bare punctuation, pure numbers, "$12,345.67",
    an em dash, ...) is dropped here and never appears in any of the three
    lists; its timing is filled in later by `_interpolate`'s proportional
    fallback. A word that filters down to *some* content ("3D" -> "d")
    is kept, aligned against just that surviving content.

    No torch/model dependency — only needs the vocab's allowed-character
    set — so this is directly unit-testable without a GPU.
    """
    align_idx: list[int] = []
    tokens: list[str] = []
    text_pieces: list[str] = []
    for i, w in enumerate(words_raw):
        norm = _alignable(w, allowed)
        if norm:
            align_idx.append(i)
            tokens.append(" ".join(list(norm)))
            text_pieces.append(w)
    return align_idx, tokens, text_pieces


def _map_aligned_results(
    align_idx: list[int], results: list[dict]
) -> tuple[dict[int, float], dict[int, float]]:
    """Map the aligner's per-token `results` (in the same order as the
    `tokens`/`text_pieces` built by `_prefilter`) back onto original word
    indices via `align_idx`.

    This mapping is only trustworthy when `len(results) == len(align_idx)`
    — `postprocess_results` returns exactly one entry per input token when
    everything goes as expected, so under that condition `results[j]`
    unambiguously belongs to `align_idx[j]`. If the aligner ever returns a
    *different* count (a segmentation edge case, an assertion recovering
    partway through, ...), there is no reliable way to tell *which*
    original words the returned segments belong to — trusting a naive
    positional zip in that case would silently attribute real timing data
    to the wrong words for every word from the point of divergence onward
    (an off-by-one that compounds down the rest of the list). So on any
    count mismatch we discard the partial mapping entirely and let the
    caller fall back to full proportional interpolation instead — better a
    word with honestly-interpolated timing than one with a neighbour's
    stolen timing.
    """
    if len(results) != len(align_idx):
        logger.warning(
            "align(): aligner returned %d segments for %d alignable words — "
            "mapping is unreliable, discarding partial alignment and "
            "falling back to full interpolation",
            len(results), len(align_idx),
        )
        return {}, {}

    aligned_s: dict[int, float] = {}
    aligned_e: dict[int, float] = {}
    for orig_i, res in zip(align_idx, results):
        aligned_s[orig_i] = float(res["start"])
        aligned_e[orig_i] = float(res["end"])
    return aligned_s, aligned_e


def _enforce_invariants(words: list[WordTiming]) -> list[WordTiming]:
    """Defensive final pass, applied to every `align()` return path
    (success and both fallbacks): guarantee non-overlapping, strictly
    increasing char spans and monotonic non-decreasing `s`/`e`, no matter
    what upstream produced.

    This is belt-and-suspenders on top of the root-cause fixes above (which
    should already make overlap structurally impossible) — a hedge against
    some *future* aligner-library quirk we haven't seen yet, not a
    replacement for fixing the actual cause of any given corruption.
    Clamps forward only: a span/time that would start before the previous
    entry's end gets pulled up to meet it; we never widen anything
    backwards to "fix" a gap. A word's own end is then clamped to be no
    earlier than its (possibly-adjusted) start.
    """
    fixed: list[WordTiming] = []
    prev_char_end = 0
    prev_e = 0.0
    for w in words:
        char_start = max(w.char_start, prev_char_end)
        char_end = max(w.char_end, char_start)
        s = max(w.s, prev_e)
        e = max(w.e, s)
        if (char_start, char_end, s, e) != (w.char_start, w.char_end, w.s, w.e):
            w = w.model_copy(update={
                "char_start": char_start, "char_end": char_end, "s": s, "e": e,
            })
        fixed.append(w)
        prev_char_end = char_end
        prev_e = e
    return fixed


def _to_waveform(audio: np.ndarray, sample_rate: int, dtype, device: str) -> "torch.Tensor":
    import torch

    if audio.size == 0:
        return torch.zeros(1, dtype=dtype, device=device)
    if np.issubdtype(audio.dtype, np.integer):
        wav = audio.astype(np.float32) / 32768.0
    else:
        wav = audio.astype(np.float32)
    tensor = torch.from_numpy(np.ascontiguousarray(wav))
    if sample_rate != ALIGN_SAMPLE_RATE:
        import torchaudio

        tensor = torchaudio.functional.resample(tensor, sample_rate, ALIGN_SAMPLE_RATE)
    return tensor.to(dtype=dtype, device=device)


def _spread(
    indices: list[int],
    start_bound: float,
    end_bound: float,
    lens: list[int],
    out_s: list[float],
    out_e: list[float],
) -> None:
    if not indices:
        return
    span = max(end_bound - start_bound, 0.0)
    total_len = sum(lens[j] for j in indices) or 1
    acc = start_bound
    for j in indices:
        w = lens[j] / total_len
        s, acc = acc, acc + w * span
        out_s[j], out_e[j] = s, acc


def _interpolate(
    words_raw: list[str],
    spans: list[tuple[int, int]],
    aligned_s: dict[int, float],
    aligned_e: dict[int, float],
    duration_s: float,
) -> list[WordTiming]:
    n = len(words_raw)
    lens = [max(len(w), 1) for w in words_raw]
    out_s: list[float] = [0.0] * n
    out_e: list[float] = [0.0] * n
    for i, s in aligned_s.items():
        out_s[i] = s
        out_e[i] = aligned_e[i]

    known = sorted(aligned_s.keys())
    if not known:
        _spread(list(range(n)), 0.0, duration_s, lens, out_s, out_e)
    else:
        first = known[0]
        if first > 0:
            _spread(list(range(first)), 0.0, out_s[first], lens, out_s, out_e)
        for a, b in zip(known, known[1:]):
            if b - a > 1:
                _spread(list(range(a + 1, b)), out_e[a], out_s[b], lens, out_s, out_e)
        last = known[-1]
        if last < n - 1:
            _spread(list(range(last + 1, n)), out_e[last], duration_s, lens, out_s, out_e)

    words: list[WordTiming] = []
    for i in range(n):
        s = min(max(out_s[i], 0.0), duration_s)
        e = min(max(out_e[i], s), duration_s)
        words.append(
            WordTiming(w=words_raw[i], s=s, e=e, char_start=spans[i][0], char_end=spans[i][1])
        )
    return words


def _run_aligner(
    model, tokenizer, waveform: torch.Tensor, tokens: list[str], text_pieces: list[str]
) -> list[dict]:
    from ctc_forced_aligner import generate_emissions, get_alignments, get_spans, postprocess_results

    emissions, stride = generate_emissions(model, waveform, batch_size=1)

    tokens_starred = ["<star>"] + tokens + ["<star>"]
    text_starred = ["<star>"] + text_pieces + ["<star>"]

    segments, scores, blank_token = get_alignments(emissions, tokens_starred, tokenizer)
    spans = get_spans(tokens_starred, segments, blank_token)
    return postprocess_results(text_starred, spans, stride, scores)


def align(audio: np.ndarray, sample_rate: int, text: str) -> list[WordTiming]:
    """Run CTC forced alignment of `audio` against `text`.

    Never raises: on any failure (aligner crash, no alignable characters,
    OOM, ...) falls back to proportional interpolation across the whole
    duration so callers always get one `WordTiming` per whitespace-delimited
    word in `text`, never `None`/dropped.
    """
    matches = list(_WORD_RE.finditer(text))
    if not matches:
        return []

    words_raw = [m.group(0) for m in matches]
    spans = [(m.start(), m.end()) for m in matches]
    duration_s = audio.shape[0] / sample_rate if sample_rate else 0.0

    import torch

    device = os.environ.get("ENGINE_DEVICE", "cpu")
    if device == "cuda" and not torch.cuda.is_available():
        device = "cpu"

    try:
        model, tokenizer, vocab = _load(device)
        allowed = _vocab_chars(vocab)

        align_idx, tokens, text_pieces = _prefilter(words_raw, allowed)

        if not tokens:
            logger.warning("align(): no alignable words in %r chars of text", len(text))
            return _enforce_invariants(_interpolate(words_raw, spans, {}, {}, duration_s))

        waveform = _to_waveform(audio, sample_rate, model.dtype, device)
        results = _run_aligner(model, tokenizer, waveform, tokens, text_pieces)
        aligned_s, aligned_e = _map_aligned_results(align_idx, results)

        return _enforce_invariants(
            _interpolate(words_raw, spans, aligned_s, aligned_e, duration_s)
        )
    except Exception:  # noqa: BLE001 - alignment must never take down synth()
        logger.exception("align(): forced alignment failed, falling back to interpolation")
        return _enforce_invariants(_interpolate(words_raw, spans, {}, {}, duration_s))
