"""Forced alignment for engines with no native word timings (M5).

Plan: `ctc-forced-aligner` with `facebook/wav2vec2-base-960h` (NOT the
NC-licensed MMS weights) run inside the engine container, given the
synthesized audio + the source text, returns `WordTiming` entries in the
uniform `{w, s, e, char_start, char_end}` shape from `common.schemas`.

Used by Chatterbox, Qwen3-TTS, and TADA backends (`timing_source="aligned"`).
Not implemented in M0 — Kokoro uses native timestamps instead.
"""

from __future__ import annotations

import numpy as np

from common.schemas import WordTiming


def align(audio: np.ndarray, sample_rate: int, text: str) -> list[WordTiming]:
    """Run CTC forced alignment of `audio` against `text`.

    Raises NotImplementedError until M5.
    """
    raise NotImplementedError("forced alignment lands in M5 (see plan)")
