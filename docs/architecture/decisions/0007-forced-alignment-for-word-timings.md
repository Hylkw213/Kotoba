# 7. Engines without native timings are forced-aligned, not guessed

Date: 2026-09-12

## Status

Accepted

Superseded: Qwen3-TTS (the last engine that used forced alignment) was
removed on 2026-10-28, together with `engines/common/align.py`.

## Context

Word-level highlighting needs per-word start/end times in the synthesized
audio. Kokoro emits them natively; Chatterbox, Qwen3-TTS and TADA do not.
Interpolating from character counts drifts badly within a few seconds.

## Decision

Non-native engines run CTC forced alignment (`ctc-forced-aligner` against
`facebook/wav2vec2-base-960h`) over their own output, normalized into the
same `{w, s, e, char_start, char_end}` shape the contract uses. The engine
reports `timing_source` as `native` or `aligned` so the client knows which
it got.

## Consequences

- One highlighting implementation serves every engine.
- Every non-Kokoro engine pays for a second model in VRAM and a second
  pass per chunk.
- Two sharp edges are recorded in the module itself: the PyPI package of
  the same name is a **namesquat** and not this aligner, and the aligner
  crashes on any word containing a character outside wav2vec2's
  letters-and-apostrophe vocabulary, so text must be sanitized before it
  is handed over.
- The MMS weights were rejected on licensing (non-commercial); the chosen
  weights are not.

## Source

`engines/common/align.py`, `engines/common/tests/test_align.py`
