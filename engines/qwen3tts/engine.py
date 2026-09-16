"""Qwen3-TTS-12Hz-1.7B-CustomVoice backend — high-fidelity preset-voice
engine (M6).

`qwen-tts==0.1.1` wraps `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` (Apache-2.0):
a discrete multi-codebook LM (talker) + a 12Hz neural codec, loaded via a
HuggingFace-style `Qwen3TTSModel.from_pretrained(...)` that does its own
multi-GB `snapshot_download` (weights + `speech_tokenizer/` subfolder +
`generation_config.json`) — same coarse before/after progress reporting as
`engines/kokoro/engine.py` and `engines/chatterbox/engine.py`, no
fine-grained hook exposed.

Only the CustomVoice checkpoint is used: the plan's research found the
Base/VoiceClone variant broken on AMD, so it's not offered (and this module
never imports/loads it). Preset voices come straight from the model's own
config (`model.get_supported_speakers()`, sourced from
`config.talker_config.spk_id` downloaded with the checkpoint) — `Ryan` and
`Aiden` are two of nine; the others aren't exposed here per the plan
(English-only project, and only these two were vetted).

No native word timings (`generate_custom_voice` returns raw audio only), so
`common.align` (CTC forced alignment) supplies `words[]`, same as
Chatterbox — `timing_source="aligned"`.

`attn_implementation="sdpa"` per the plan: flash-attention wheels aren't
built for ROCm in the base image, and `qwen-tts`'s own CLI demo defaults to
`flash_attention_2` — sdpa is the safe, always-available fallback baked
into `torch` itself.
"""

from __future__ import annotations

import logging
import os
import random

import numpy as np

from common.align import align
from common.backend import EngineBackend, ProgressCallback, SynthResult
from common.schemas import InfoResponse, Voice

logger = logging.getLogger("engine.qwen3tts")

SAMPLE_RATE = 24000  # Qwen3TTSConfig.sample_rate default; confirmed by the
# speech_tokenizer's own decode() (returns (wavs, sample_rate) — the model
# card's own usage doc quotes "12Hz tokenization (output audio typically
# 24kHz)").
MAX_CHARS = 300
LANGUAGE = "English"  # project is English-only (CLAUDE.md); the model
# card's own usage example passes this exact string.

# The CustomVoice checkpoint on the Hub. Kept as a module constant so
# `prefetch()` can pull weights without constructing (and device-placing)
# the model.
CUSTOM_VOICE_REPO_ID = "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"

# Two of the model's nine built-in speakers (see module docstring); per the
# plan, only these two are offered. Speaker lookup inside qwen_tts is
# case-insensitive (`speaker.lower()` against `spk_id` keys), so the exact
# case here doesn't matter for `synth()` — kept title-cased to match the
# model card.
_PRESET_VOICES = [
    Voice(
        id="Ryan",
        name="Ryan",
        gender="male",
        description="Dynamic male voice with strong rhythmic drive.",
        language="en-US",
        language_label="English",
    ),
    Voice(
        id="Aiden",
        name="Aiden",
        gender="male",
        description="Sunny American male voice with a clear midrange.",
        language="en-US",
        language_label="English",
    ),
]


class Backend(EngineBackend):
    engine_id = "qwen3tts"

    def __init__(self) -> None:
        self.model = None
        requested = os.environ.get("ENGINE_DEVICE", "cuda")
        self._requested_device = requested
        self.device = "cpu"  # refined once torch is imported in load()

    def info(self) -> InfoResponse:
        return InfoResponse(
            engine_id=self.engine_id,
            display_name="Qwen3-TTS",
            version="12hz-1.7b-customvoice",
            license="Apache-2.0",
            max_chars=MAX_CHARS,
            supports_speed=False,
            timing_source="aligned",
            coresident=False,
            voice_kind="preset",
            sample_rate=SAMPLE_RATE,
        )

    def voices(self) -> list[Voice]:
        return list(_PRESET_VOICES)

    # -- load / unload -------------------------------------------------------
    def load(self, progress_cb: ProgressCallback) -> None:
        import torch

        progress_cb("downloading", 0)

        if self._requested_device == "cuda" and not torch.cuda.is_available():
            logger.warning(
                "ENGINE_DEVICE=cuda requested but torch.cuda.is_available() is "
                "False (no ROCm/CUDA GPU visible) — falling back to CPU."
            )
            device = "cpu"
        else:
            device = self._requested_device

        from qwen_tts import Qwen3TTSModel

        dtype = torch.bfloat16 if device != "cpu" else torch.float32

        # `Qwen3TTSModel.from_pretrained()` internally does
        # `AutoProcessor.from_pretrained(path, fix_mistral_regex=True)`,
        # which (as of transformers 4.57.3) unconditionally calls
        # `huggingface_hub.model_info()` over the network to detect a base
        # Mistral tokenizer — *unless* `path` is already a local directory
        # (`_is_local`), in which case that network call is skipped
        # entirely. Under `HF_HUB_OFFLINE=1` this network call raises
        # `OfflineModeIsEnabled` and load() fails outright even though the
        # weights are fully cached (confirmed by direct
        # `docker compose run -e HF_HUB_OFFLINE=1 ...` repro — see
        # PROGRESS.md). Work around it by resolving the repo id to its
        # already-cached local snapshot directory ourselves first —
        # `snapshot_download` itself fully respects `HF_HUB_OFFLINE` (it
        # just returns the cached path with no network call once
        # everything is local) — and handing `from_pretrained()` that path
        # instead of the bare repo id, which is what avoids the code path
        # above entirely, online or offline.
        repo_or_path = CUSTOM_VOICE_REPO_ID
        try:
            from huggingface_hub import snapshot_download

            repo_or_path = snapshot_download(repo_id=CUSTOM_VOICE_REPO_ID)
        except Exception:  # noqa: BLE001 - fall back to the bare repo id (online path)
            logger.exception(
                "could not resolve %s to a local snapshot path; falling back "
                "to letting from_pretrained() resolve it (requires network)",
                CUSTOM_VOICE_REPO_ID,
            )

        # from_pretrained() does its own multi-GB HF snapshot_download (talker
        # weights + speech_tokenizer/ subfolder + generation_config.json); no
        # fine-grained progress hook is exposed, so coarse before/after
        # stages, same pattern as engines/kokoro + engines/chatterbox.
        self.model = Qwen3TTSModel.from_pretrained(
            repo_or_path,
            device_map=device,
            dtype=dtype,
            attn_implementation="sdpa",
        )
        self.device = device
        progress_cb("loading", 60)

        # ROCm workaround (see engines/kokoro/engine.py's docstring for the
        # full story): MIOpen JIT-compiles a dropout kernel for any
        # `nn.LSTM` with `dropout>0` on gfx1100, which #includes rocrand
        # headers the PyTorch ROCm wheel doesn't ship ->
        # `miopenStatusUnknownError`. Qwen3-TTS's talker/codec are
        # transformer-based (no LSTM in the CustomVoice path as of this
        # writing), so this is normally a no-op — kept as a cheap defensive
        # guard for consistency with every other engine in this repo, in
        # case that ever changes upstream.
        underlying = getattr(self.model, "model", None)
        if underlying is not None:
            for m in underlying.modules():
                if isinstance(m, torch.nn.LSTM) and m.dropout:
                    m.dropout = 0.0

        # Sanity-check the two preset voices we offer actually exist in
        # this checkpoint's speaker table; log loudly rather than raise so
        # a Hub-side rename doesn't turn into a hard load failure — the
        # warm-up synth right after this will fail loudly anyway if a name
        # is genuinely wrong.
        supported = None
        try:
            supported = self.model.get_supported_speakers()
        except Exception:  # noqa: BLE001
            pass
        if supported is not None:
            missing = [v.id for v in _PRESET_VOICES if v.id.lower() not in supported]
            if missing:
                logger.warning(
                    "preset voice(s) %s not found in model's supported speakers %s",
                    missing, supported,
                )

        progress_cb("loading", 100)

    def unload(self) -> None:
        self.model = None
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass

    def prefetch(self) -> None:
        """Download-only path: pull the CustomVoice checkpoint (including
        its `speech_tokenizer/` subfolder and `generation_config.json`) and
        the forced-aligner's wav2vec2 weights into HF_HOME without
        constructing (and device-placing) either model."""
        from huggingface_hub import snapshot_download

        logger.info("prefetching Qwen3-TTS CustomVoice weights (%s)", CUSTOM_VOICE_REPO_ID)
        snapshot_download(repo_id=CUSTOM_VOICE_REPO_ID)
        logger.info("prefetching forced-alignment model")
        from common.align import _load as _load_aligner

        _load_aligner("cpu")

    # -- synth ---------------------------------------------------------------
    def synth(
        self, text: str, voice: str, speed: float = 1.0, seed: int | None = None
    ) -> SynthResult:
        import torch

        if self.model is None:
            raise RuntimeError("engine not loaded")

        actual_seed = seed if seed is not None else random.SystemRandom().randint(0, 2**31 - 1)
        torch.manual_seed(actual_seed)
        np.random.seed(actual_seed % (2**32 - 1))
        random.seed(actual_seed)

        wavs, sr = self.model.generate_custom_voice(
            text=text,
            speaker=voice,
            language=LANGUAGE,
        )
        audio_f32 = np.asarray(wavs[0], dtype=np.float32)
        audio_f32 = np.clip(audio_f32, -1.0, 1.0)
        audio_i16 = (audio_f32 * 32767.0).astype(np.int16)

        try:
            words = align(audio_i16, sr, text)
        except Exception:  # noqa: BLE001 - align() already guards internally; belt & suspenders
            logger.exception("word alignment failed")
            words = None

        return SynthResult(
            audio=audio_i16,
            sample_rate=sr,
            words=words,
            seed=seed,
            retries=0,
        )
