# TADA shipped voices (M6, experimental)

TADA needs a reference clip **and its transcript** per voice (its `Encoder`
aligns text to audio to build the voice-clone prompt). These two clips are
copied verbatim from `engines/chatterbox/voices/` — see that directory's
`VOICES.md` for full provenance — with their known transcripts recorded in
`voices.json`'s `prompt_text` field (an internal-only field consumed by
`engines/tada/engine.py`, not part of the wire `Voice` schema returned by
`GET /voices`).

| File | Original source | Provenance |
|---|---|---|
| `bella.wav` | `engines/chatterbox/voices/bella.wav` | Synthetic, Kokoro `af_bella` (Apache-2.0) — see `engines/chatterbox/VOICES.md` |
| `michael.wav` | `engines/chatterbox/voices/michael.wav` | Synthetic, Kokoro `am_michael` (Apache-2.0) — see `engines/chatterbox/VOICES.md` |

Both mono, 24 kHz, 16-bit PCM WAV — already TADA's expected input format
(`Encoder.forward` resamples to 24 kHz internally anyway if given
something else).

User-uploaded voices (`POST /voices`, `common.voices`) don't carry a
transcript at all. `engine.py` passes `text=None` to the encoder for those,
which makes TADA's own `Encoder.forward` fall back to auto-transcribing the
clip with `nvidia/parakeet-ctc-1.1b` (an extra ASR model downloaded on
first use) — a real upstream-provided fallback, not something built here,
but unverified on this hardware. See `PROGRESS.md`'s M6 section for the
actual TADA outcome (this is a `profiles: [experimental]` / "smoke test
only" engine per the plan).
