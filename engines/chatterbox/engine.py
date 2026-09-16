"""Chatterbox Turbo backend — high-fidelity zero-shot voice cloning (M5).

English-only "Turbo" checkpoint (git master of resemble-ai/chatterbox,
`pip install --no-deps` — see `engines/chatterbox/Dockerfile` for why and
what deps are installed manually instead). No native word timings, so
`common.align` (CTC forced alignment against `facebook/wav2vec2-base-960h`)
supplies `words[]`. Voices are 5-10s reference clips: shipped
CC0/synthetic clips in `engines/chatterbox/voices/` (see `VOICES.md`) merged
with user uploads via `common.voices`.

Conditioning (`model.prepare_conditionals`) re-embeds the reference clip and
is not cheap, so it's only redone when the requested `voice` differs from
the last synthesized one (`self._current_voice_id`) — consecutive calls with
the same voice reuse `self.model.conds`.
"""

from __future__ import annotations

import json
import logging
import os
import random
from pathlib import Path

import numpy as np

from common import voices as voices_mod
from common.align import align
from common.backend import EngineBackend, ProgressCallback, SynthResult
from common.schemas import InfoResponse, Voice

logger = logging.getLogger("engine.chatterbox")

SAMPLE_RATE = 24000  # chatterbox.models.s3gen.const.S3GEN_SR
MAX_CHARS = 300
VOICES_DIR = Path(__file__).parent / "voices"
VOICES_META_PATH = VOICES_DIR / "voices.json"

# The Turbo checkpoint on the Hub — kept in sync with
# `chatterbox.tts_turbo.ChatterboxTurboTTS.REPO_ID` so `prefetch()` can pull
# weights without constructing (and thus device-placing) the model.
TURBO_REPO_ID = "ResembleAI/chatterbox-turbo"


def _models_root() -> str:
    return os.environ.get("MODELS_DIR", "/models")


def _display_name(voice_id: str) -> str:
    return voice_id.replace("-", " ").replace("_", " ").title()


class Backend(EngineBackend):
    engine_id = "chatterbox"

    def __init__(self) -> None:
        self.model = None
        self._shipped_meta: dict[str, dict] | None = None
        self._current_voice_id: str | None = None
        requested = os.environ.get("ENGINE_DEVICE", "cuda")
        self._requested_device = requested
        self.device = "cpu"  # refined once torch is imported in load()

    def info(self) -> InfoResponse:
        return InfoResponse(
            engine_id=self.engine_id,
            display_name="Chatterbox",
            version="turbo-git-master",
            license="MIT",
            max_chars=MAX_CHARS,
            supports_speed=False,
            timing_source="aligned",
            coresident=False,
            voice_kind="reference",
            sample_rate=SAMPLE_RATE,
        )

    # -- voices ------------------------------------------------------------
    def _load_shipped_meta(self) -> dict[str, dict]:
        if self._shipped_meta is None:
            meta: dict[str, dict] = {}
            if VOICES_META_PATH.exists():
                for v in json.loads(VOICES_META_PATH.read_text()):
                    meta[v["id"]] = v
            self._shipped_meta = meta
        return self._shipped_meta

    def _shipped_voice_path(self, voice_id: str) -> Path | None:
        p = VOICES_DIR / f"{voice_id}.wav"
        return p if p.exists() else None

    def voices(self) -> list[Voice]:
        meta = self._load_shipped_meta()
        shipped = [
            Voice(
                id=p.stem,
                name=meta.get(p.stem, {}).get("name", _display_name(p.stem)),
                gender=meta.get(p.stem, {}).get("gender"),
                description=meta.get(p.stem, {}).get("description"),
                user_uploaded=False,
            )
            for p in sorted(VOICES_DIR.glob("*.wav"))
        ]
        uploaded = voices_mod.list_stored_voices(self.engine_id, models_root=_models_root())
        return shipped + uploaded

    def _voice_path(self, voice_id: str) -> Path:
        uploaded = voices_mod.voice_clip_path(self.engine_id, voice_id, models_root=_models_root())
        if uploaded is not None:
            return uploaded
        shipped = self._shipped_voice_path(voice_id)
        if shipped is not None:
            return shipped
        raise ValueError(f"unknown voice id {voice_id!r}")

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

        from chatterbox.tts_turbo import ChatterboxTurboTTS

        # from_pretrained() does its own multi-GB HF snapshot_download; no
        # fine-grained progress hook is exposed, so coarse before/after
        # stages, same as engines/kokoro/engine.py.
        self.model = ChatterboxTurboTTS.from_pretrained(device=device)
        self.device = device
        progress_cb("loading", 60)

        # ROCm workaround (see engines/kokoro/engine.py's docstring for the
        # full story): MIOpen JIT-compiles a dropout kernel for any
        # `nn.LSTM` with `dropout>0` on gfx1100, and that kernel #includes
        # rocrand headers the PyTorch ROCm wheel doesn't ship ->
        # `miopenStatusUnknownError`. Chatterbox's VoiceEncoder LSTM is
        # constructed with the (eval-mode-only) default `dropout=0`, so this
        # is normally a no-op here — kept as a cheap defensive guard in case
        # that ever changes upstream, exactly like Kokoro's KPipeline.
        for m in self.model.ve.modules():
            if isinstance(m, torch.nn.LSTM) and m.dropout:
                m.dropout = 0.0

        self._current_voice_id = None
        progress_cb("loading", 100)

    def unload(self) -> None:
        self.model = None
        self._current_voice_id = None
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass

    def prefetch(self) -> None:
        """Download-only path: pull the Turbo checkpoint and the forced-
        aligner's wav2vec2 weights into HF_HOME without constructing (and
        device-placing) either model — lighter than `load()`+`unload()`."""
        from huggingface_hub import snapshot_download

        logger.info("prefetching Chatterbox Turbo weights (%s)", TURBO_REPO_ID)
        snapshot_download(
            repo_id=TURBO_REPO_ID,
            allow_patterns=["*.safetensors", "*.json", "*.txt", "*.pt", "*.model"],
        )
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

        if voice != self._current_voice_id:
            voice_path = self._voice_path(voice)
            self.model.prepare_conditionals(str(voice_path), exaggeration=0.0)
            self._current_voice_id = voice

        wav = self.model.generate(text)  # (1, n_samples) float tensor at self.model.sr
        audio_f32 = wav.squeeze(0).detach().to("cpu").numpy().astype(np.float32)
        audio_i16 = np.clip(audio_f32 * 32767.0, -32768, 32767).astype(np.int16)

        try:
            words = align(audio_i16, SAMPLE_RATE, text)
        except Exception:  # noqa: BLE001 - align() already guards internally; belt & suspenders
            logger.exception("word alignment failed")
            words = None

        return SynthResult(
            audio=audio_i16,
            sample_rate=SAMPLE_RATE,
            words=words,
            seed=seed,
            retries=0,
        )
