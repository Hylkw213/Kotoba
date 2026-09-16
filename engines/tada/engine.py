"""Hume TADA backend — experimental reference-clip engine, compose profile
`experimental` (M6).

Per the plan, TADA is "unverified on AMD — smoke test only": bounded effort,
a documented failure is an acceptable outcome here (unlike Qwen3-TTS).

`hume-tada==0.1.9` (code MIT, weights under the Llama 3.2 Community
License — see `engines/tada/Dockerfile`) ships three HF-style sub-models,
all `PreTrainedModel.from_pretrained(...)`. NOTE: the package's own shipped
unit tests reference a repo "HumeAI/TADA" that does not exist on the Hub
(confirmed 401/"Repository Not Found" against the live Hub) — the real
repo ids, below, were found by querying `HfApi().model_info(...)` directly:
  - `Encoder` (`HumeAI/tada-codec`, `subfolder="encoder"`) turns a
    reference clip (+ its transcript) into a conditioning "prompt".
  - `TadaForCausalLM` (`HumeAI/tada-1b`, a flat repo — no `subfolder=`) is
    the actual Llama-3.2-backbone talker; its own `from_pretrained()`
    *also* transparently pulls the neural-codec decoder from a second,
    always-hardcoded repo (`HumeAI/tada-codec`, `subfolder="decoder"`) —
    that's upstream's own wiring (`tada.modules.tada.TadaForCausalLM.
    from_pretrained`), not a choice made here.
  - `model.generate(prompt=..., text=...)` returns fully decoded waveform
    tensors (`GenerationOutput.audio`) — no separate encode/decode step is
    needed on our side, unlike Chatterbox/Qwen3-TTS which return raw codec
    output only.

Reference-clip cloning here needs a *transcript* of the clip, not just the
audio (`Encoder.forward` aligns text to audio internally). Shipped voices
carry a hand-written transcript (`voices.json`'s `prompt_text`, an
internal-only field — not part of the wire `Voice` schema). For
user-uploaded voices (`common.voices`, which stores audio only, no
transcript) `text=None` is passed to the encoder instead: TADA's own
`Encoder.forward` then auto-transcribes the reference clip with
`nvidia/parakeet-ctc-1.1b` (an extra ASR model, downloaded on first use).
This is a real, upstream-provided fallback, not a hack — but it's
unverified on this hardware; see PROGRESS.md for the actual outcome.

No native word timings for the generated speech, so `common.align` (CTC
forced alignment) supplies `words[]`, same as Chatterbox/Qwen3-TTS —
`timing_source="aligned"`.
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

logger = logging.getLogger("engine.tada")

SAMPLE_RATE = 24000  # hardcoded throughout tada's own decoder/tests
MAX_CHARS = 300
VOICES_DIR = Path(__file__).parent / "voices"
VOICES_META_PATH = VOICES_DIR / "voices.json"

# NOTE: the package's own shipped unit tests (`tada/modules/tada_test.py`
# in the `hume-tada` wheel) reference a repo called "HumeAI/TADA" for both
# the llm and encoder — that repo does not exist on the Hub (confirmed:
# 401/"Repository Not Found" — likely a since-renamed internal name that
# never made it into the 0.1.9 release's tests). The real public repos
# (verified via `HfApi().model_info(...)` against the live Hub) are:
#   - "HumeAI/tada-1b": a flat repo (config.json + model.safetensors at
#     the repo root, no subfolder) — the actual English "TADA-1B" the plan
#     calls for. `TadaForCausalLM.from_pretrained(LLM_REPO_ID)` (no
#     `subfolder=`) loads it correctly.
#   - "HumeAI/tada-codec": subfolders `encoder`/`decoder`/`aligner`/
#     `spkr-verf` (+ per-language `aligner-<lang>`). The encoder is loaded
#     from here explicitly; the decoder is pulled from here *automatically
#     and unconditionally* inside `TadaForCausalLM.from_pretrained()`
#     itself (upstream's own wiring, not a choice made here — see module
#     docstring).
LLM_REPO_ID = "HumeAI/tada-1b"
CODEC_REPO_ID = "HumeAI/tada-codec"


def _display_name(voice_id: str) -> str:
    return voice_id.replace("-", " ").replace("_", " ").title()


class Backend(EngineBackend):
    engine_id = "tada"

    def __init__(self) -> None:
        self.encoder = None
        self.model = None
        self._shipped_meta: dict[str, dict] | None = None
        requested = os.environ.get("ENGINE_DEVICE", "cuda")
        self._requested_device = requested
        self.device = "cpu"  # refined once torch is imported in load()

    def info(self) -> InfoResponse:
        return InfoResponse(
            engine_id=self.engine_id,
            display_name="Hume TADA (experimental)",
            version="tada-0.1.9",
            license="MIT (code) / Llama 3.2 Community License (weights)",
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

    def _prompt_text(self, voice_id: str) -> str | None:
        """Known transcript for a shipped voice, or None for a
        user-uploaded one (see module docstring for what None triggers)."""
        return self._load_shipped_meta().get(voice_id, {}).get("prompt_text")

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

        from tada.modules.encoder import Encoder
        from tada.modules.tada import TadaForCausalLM

        dtype = torch.bfloat16 if device != "cpu" else torch.float32

        self.encoder = Encoder.from_pretrained(CODEC_REPO_ID, subfolder="encoder").to(device)
        self.encoder.eval()
        progress_cb("loading", 40)

        # TadaForCausalLM.from_pretrained() internally also loads the
        # decoder from HumeAI/tada-codec (see module docstring) — one call
        # pulls both.
        self.model = TadaForCausalLM.from_pretrained(LLM_REPO_ID, dtype=dtype).to(device)
        self.model.eval()
        self.device = device
        progress_cb("loading", 80)

        # ROCm workaround (see engines/kokoro/engine.py's docstring for the
        # full story): MIOpen JIT-compiles a dropout kernel for any
        # `nn.LSTM` with `dropout>0` on gfx1100. TADA's backbone is a
        # Llama (transformer) LM with no LSTM anywhere in its own modules
        # as of this writing — this is a cheap defensive no-op, kept only
        # for consistency with every other engine in this repo.
        for m in self.model.modules():
            if isinstance(m, torch.nn.LSTM) and m.dropout:
                m.dropout = 0.0

        progress_cb("loading", 100)

    def unload(self) -> None:
        self.model = None
        self.encoder = None
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass

    def prefetch(self) -> None:
        """Download-only path: pull both HF repos TADA needs (see module
        docstring) and the forced-aligner's wav2vec2 weights into HF_HOME
        without constructing (and device-placing) any model."""
        from huggingface_hub import snapshot_download

        logger.info("prefetching TADA llm+encoder weights (%s)", LLM_REPO_ID)
        snapshot_download(repo_id=LLM_REPO_ID)
        logger.info("prefetching TADA codec (decoder) weights (%s)", CODEC_REPO_ID)
        snapshot_download(repo_id=CODEC_REPO_ID)
        logger.info("prefetching forced-alignment model")
        from common.align import _load as _load_aligner

        _load_aligner("cpu")

    # -- synth ---------------------------------------------------------------
    def synth(
        self, text: str, voice: str, speed: float = 1.0, seed: int | None = None
    ) -> SynthResult:
        import torch
        import torchaudio

        if self.model is None or self.encoder is None:
            raise RuntimeError("engine not loaded")

        actual_seed = seed if seed is not None else random.SystemRandom().randint(0, 2**31 - 1)
        torch.manual_seed(actual_seed)
        np.random.seed(actual_seed % (2**32 - 1))
        random.seed(actual_seed)

        voice_path = self._voice_path(voice)
        ref_audio, ref_sr = torchaudio.load(str(voice_path))
        ref_audio = ref_audio.to(self.device)

        prompt_text = self._prompt_text(voice)
        prompt = self.encoder(
            ref_audio,
            text=[prompt_text] if prompt_text else None,
            audio_length=torch.tensor([ref_audio.shape[-1]], device=self.device),
            sample_rate=ref_sr,
        )

        output = self.model.generate(prompt=prompt, text=text)
        wav = output.audio[0]
        if wav is None:
            raise RuntimeError("TADA decoder failed to produce audio for this input")

        audio_f32 = wav.detach().to("cpu").to(torch.float32).numpy()
        audio_f32 = np.clip(audio_f32, -1.0, 1.0)
        audio_i16 = (audio_f32 * 32767.0).astype(np.int16)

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


def _models_root() -> str:
    return os.environ.get("MODELS_DIR", "/models")
