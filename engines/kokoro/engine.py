"""Kokoro-82M engine backend.

Fast/default engine, coresident with a heavy engine (<1 GB VRAM). Word
timings are native FOR ENGLISH ONLY: `KPipeline`'s `en.G2P` frontend (lang
codes "a"/"b") attaches `start_ts`/`end_ts` to each `misaki.token.MToken` it
produces (see `kokoro.pipeline.KPipeline.join_timestamps`). Punctuation-only
tokens (and, in principle, any token the aligner skips) never get a
timestamp assigned — those are interpolated from neighbouring tokens here so
`words[]` never contains a `None`.

Every other language (es/fr/hi/it/pt-BR, lang codes "e"/"f"/"h"/"i"/"p")
goes through `misaki.espeak.EspeakG2P` instead, which returns phonemes with
no token list at all (`kokoro.pipeline.KPipeline.__call__`'s non-English
branch calls `self.g2p(chunk)` and gets back `(phonemes, None)` — confirmed
against the installed `kokoro==0.9.4`/`misaki==0.9.4`). `result.tokens` is
therefore always `None`/empty for those languages, so `words[]` comes back
empty for that chunk — the audio itself still synthesizes correctly, there
is just no word-level highlighting data for it. `info().timing_source`
stays `"native"` (it describes the engine's *capability*, and English is
still native); this module-level limitation is the accurate per-request
caveat.

`KPipeline` instances are per-language (one G2P frontend per `lang_code`,
picked at construction time); `self._pipelines` caches one per language
actually used, all sharing the single loaded `KModel` — see
`_get_pipeline()`.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

import numpy as np

from common.backend import EngineBackend, ProgressCallback, SynthResult
from common.schemas import InfoResponse, Voice, WordTiming

logger = logging.getLogger("engine.kokoro")

SAMPLE_RATE = 24000
MAX_CHARS = 300
VOICES_PATH = Path(__file__).parent / "voices.json"
_WORDISH = re.compile(r"[A-Za-z0-9]")

# `KPipeline` is per-language (its G2P is picked once at construction time
# from `lang_code` — see `kokoro.pipeline.KPipeline.__init__`), so one
# instance is kept per language actually in use, keyed by this single-char
# code. Every voice id in voices.json is prefixed with its code
# (`af_*`/`am_*` -> "a", `bf_*`/`bm_*` -> "b", `ef_*`/`em_*` -> "e", ...),
# so the pipeline a given voice needs is just its id's first character —
# no separate "lang_code" field needed on the wire `Voice` model.
_ALL_LANG_CODES = "abefhip"  # a=en-US b=en-GB e=es f=fr h=hi i=it p=pt-BR
_LANGUAGES = ["en-US", "en-GB", "es", "fr", "hi", "it", "pt-BR"]


def _lang_code_for_voice(voice_id: str) -> str:
    code = voice_id[:1]
    if code not in _ALL_LANG_CODES:
        raise ValueError(f"unknown voice id {voice_id!r} (no language prefix match)")
    return code


def _has_alnum(text: str) -> bool:
    return bool(_WORDISH.search(text))


def _fill_timestamps(tokens: list, chunk_duration: float) -> list[tuple[float, float]]:
    """Return a (start, end) pair per token, all floats, never None.

    Tokens with native `start_ts`/`end_ts` (from `join_timestamps`) are kept
    as-is; gaps (typically punctuation, whose phonemes are empty so the
    aligner skips them) are filled by distributing the surrounding known
    interval proportionally by character length.
    """
    n = len(tokens)
    if n == 0:
        return []

    known = [
        i for i, t in enumerate(tokens) if t.start_ts is not None and t.end_ts is not None
    ]
    if not known:
        # No native timing at all (shouldn't normally happen) — spread
        # proportionally across the whole chunk by character length.
        total_len = sum(max(len(t.text), 1) for t in tokens) or 1
        out: list[tuple[float, float]] = []
        acc = 0.0
        for t in tokens:
            w = max(len(t.text), 1) / total_len
            s, acc = acc, acc + w * chunk_duration
            out.append((s, acc))
        return out

    out_: list[tuple[float, float] | None] = [None] * n
    for i in known:
        out_[i] = (tokens[i].start_ts, tokens[i].end_ts)

    def spread(indices: list[int], start_bound: float, end_bound: float) -> None:
        if not indices:
            return
        span = max(end_bound - start_bound, 0.0)
        total_len = sum(max(len(tokens[j].text), 1) for j in indices) or 1
        acc = start_bound
        for j in indices:
            w = max(len(tokens[j].text), 1) / total_len
            s, acc = acc, acc + w * span
            out_[j] = (s, acc)

    first = known[0]
    if first > 0:
        spread(list(range(0, first)), 0.0, out_[first][0])

    for a, b in zip(known, known[1:]):
        if b - a > 1:
            spread(list(range(a + 1, b)), out_[a][1], out_[b][0])

    last = known[-1]
    if last < n - 1:
        spread(list(range(last + 1, n)), out_[last][1], chunk_duration)

    return [x for x in out_]  # type: ignore[return-value]


class Backend(EngineBackend):
    engine_id = "kokoro"

    def __init__(self) -> None:
        # `self.pipeline` is kept as the "a" (American English) pipeline —
        # loaded eagerly in `load()`, same as before this change — while
        # `self._pipelines` holds every lang_code's `KPipeline`, populated
        # lazily on first use by `_get_pipeline()`. Both point at the same
        # dict entries once "a" exists; `self.pipeline` is kept as a
        # separate attribute only because `common/server.py`'s warm-up
        # synth and `load()`'s own default-voice preload run before
        # `_get_pipeline()` would otherwise be called.
        self.pipeline = None
        self._pipelines: dict[str, object] = {}
        self._voices_cache: list[Voice] | None = None
        requested = os.environ.get("ENGINE_DEVICE", "cuda")
        self._requested_device = requested
        self.device = "cpu"  # refined once torch is imported in load()

    def info(self) -> InfoResponse:
        return InfoResponse(
            engine_id=self.engine_id,
            display_name="Kokoro",
            version="0.9.4",
            license="Apache-2.0",
            max_chars=MAX_CHARS,
            supports_speed=True,
            timing_source="native",
            coresident=True,
            voice_kind="preset",
            sample_rate=SAMPLE_RATE,
            languages=_LANGUAGES,
        )

    def voices(self) -> list[Voice]:
        if self._voices_cache is None:
            data = json.loads(VOICES_PATH.read_text())
            self._voices_cache = [Voice(**v) for v in data]
        return self._voices_cache

    def load(self, progress_cb: ProgressCallback) -> None:
        import torch
        from kokoro import KPipeline

        progress_cb("downloading", 0)

        if self._requested_device == "cuda" and not torch.cuda.is_available():
            logger.warning(
                "ENGINE_DEVICE=cuda requested but torch.cuda.is_available() is "
                "False (no ROCm/CUDA GPU visible) — falling back to CPU."
            )
            device = "cpu"
        else:
            device = self._requested_device

        # KPipeline() downloads the base model + G2P assets from HF on first
        # use (HF_HOME points at the /models bind mount). No fine-grained
        # progress hook is exposed, so we report coarse before/after stages.
        self.pipeline = KPipeline(lang_code="a", device=device)
        self._pipelines = {"a": self.pipeline}
        self.device = device
        # ROCm workaround: MIOpen's RNN path JIT-compiles a dropout kernel
        # whenever an LSTM carries a non-zero `dropout`, and that kernel
        # #includes rocrand headers the PyTorch ROCm wheel doesn't ship ->
        # "miopenStatusUnknownError". The model runs in eval mode where
        # dropout is a no-op, so zeroing it is output-identical. Every
        # other-language `KPipeline` below reuses this SAME `KModel`
        # instance (see `_get_pipeline`), so zeroing it here once is
        # enough — there's only ever one underlying `nn.Module`.
        if self.pipeline.model is not None:
            for m in self.pipeline.model.modules():
                if isinstance(m, torch.nn.LSTM) and m.dropout:
                    m.dropout = 0.0
        progress_cb("loading", 80)
        # Pre-load the default voice pack so the warm-up synth in
        # common/server.py doesn't pay for it on top of MIOpen search.
        default_voice = self.voices()[0].id
        self.pipeline.load_voice(default_voice)
        progress_cb("loading", 100)

    def _get_pipeline(self, lang_code: str):
        """Returns the cached `KPipeline` for `lang_code`, lazily creating
        (and caching) it on first use. Every non-"a" pipeline is
        constructed with `model=<the "a" pipeline's KModel>` (per
        `KPipeline`'s own docstring: "you should reuse one KModel instance
        across all of them") so switching languages mid-session doesn't
        re-download or re-place a second copy of the ~80M-param model on
        the GPU — only the (cheap, CPU-side) G2P frontend differs."""
        pipeline = self._pipelines.get(lang_code)
        if pipeline is not None:
            return pipeline
        if self.pipeline is None:
            raise RuntimeError("engine not loaded")
        from kokoro import KPipeline

        pipeline = KPipeline(lang_code=lang_code, device=self.device, model=self.pipeline.model)
        self._pipelines[lang_code] = pipeline
        return pipeline

    def unload(self) -> None:
        self.pipeline = None
        self._pipelines = {}
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass

    def synth(
        self, text: str, voice: str, speed: float = 1.0, seed: int | None = None
    ) -> SynthResult:
        import torch

        if self.pipeline is None:
            raise RuntimeError("engine not loaded")
        if seed is not None:
            torch.manual_seed(seed)

        pipeline = self._get_pipeline(_lang_code_for_voice(voice))

        audio_chunks: list[np.ndarray] = []
        words: list[WordTiming] = []
        cursor = 0
        time_offset = 0.0

        for result in pipeline(text, voice=voice, speed=speed):
            if result.audio is None:
                continue
            audio_f32 = result.audio.detach().to("cpu").numpy().astype(np.float32)
            chunk_duration = len(audio_f32) / SAMPLE_RATE
            audio_chunks.append(audio_f32)

            tokens = result.tokens or []
            spans = _fill_timestamps(tokens, chunk_duration)
            for token, (s, e) in zip(tokens, spans):
                token_text = token.text or ""
                if not token_text:
                    continue
                idx = text.find(token_text, cursor)
                if idx == -1:
                    # Token text doesn't literally appear ahead of the cursor
                    # (e.g. normalization drift) — best-effort placement.
                    idx = cursor
                char_start = idx
                char_end = idx + len(token_text)
                cursor = char_end
                if _has_alnum(token_text):
                    words.append(
                        WordTiming(
                            w=token_text,
                            s=time_offset + s,
                            e=time_offset + e,
                            char_start=char_start,
                            char_end=char_end,
                        )
                    )
            time_offset += chunk_duration

        if audio_chunks:
            audio_f32 = np.concatenate(audio_chunks)
        else:
            audio_f32 = np.zeros(0, dtype=np.float32)

        audio_i16 = np.clip(audio_f32 * 32767.0, -32768, 32767).astype(np.int16)

        return SynthResult(
            audio=audio_i16,
            sample_rate=SAMPLE_RATE,
            words=words,
            seed=seed,
            retries=0,
        )
