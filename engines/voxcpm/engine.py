"""VoxCPM2 engine backend (OpenBMB, Apache-2.0, 2B parameters). GPU only.

The most natural-sounding of the engines tested in October, and by far the
heaviest: 1.5x real time on an RX 7900 XT holding 7.6 GB of video memory,
0.3x on 4 CPU cores (a book would take three times its own length). The
desktop app therefore offers it only with a GPU runtime (ROCm/CUDA) and
never starts it on the CPU flavor; `load()` refuses a CPU-only machine as
well.

- **Voices**: VoxCPM2 has no presets. It clones a voice from a short
  clip, so each Kotoba voice is a clip shipped in `voices/` (24 kHz FLAC).
  They were made once with VoxCPM2's own voice design (a description such
  as "a calm, warm female audiobook narrator") and are kept fixed, so a
  voice sounds the same on every machine and through a whole book. The
  model keeps the clip's accent, so British English has clips of its own
  (`*_gb`, read by Kokoro's British voices Emma and George); every other
  language reads with the two designed ones. Ids are `<language>_<clip>`.
- **Text**: sent as given. voxcpm's optional normalizer is English/Chinese
  only (it would read Dutch digits in English), and Kotoba's text
  pipeline has normalized English already.
- **torchaudio**: `voxcpm` imports it at module load for its first-
  generation model and its denoiser, neither of which runs here. The app's
  runtime doesn't have torchaudio (nothing else needs it, and its wheels
  stop at torch 2.11), so a stand-in module that fails if actually used is
  put in its place before the import (`_torchaudio_stub`).
- **Word timings**: none from the model; `timing_source="aligned"` makes
  the server time the words with the recognizer (`common/align.py`), which
  also catches a take cut short (seen in testing) for the guard to retry.
"""

from __future__ import annotations

import gc
import importlib.util
import logging
import os
import shutil
import sys
import types
from pathlib import Path

import numpy as np

from common.backend import EngineBackend, ProgressCallback, SynthResult, UnknownVoiceError
from common.languages import label
from common.schemas import InfoResponse, Voice

logger = logging.getLogger("engine.voxcpm")

REPO_ID = "openbmb/VoxCPM2"
# Commit of openbmb/VoxCPM2 (looked up 2026-12-12) the weights come from.
REVISION = "7936080b41163874f38610f46f438e2c0757f9fd"
VOXCPM_VERSION = "2.0.3"
SAMPLE_RATE = 48000
MAX_CHARS = 300
VOICES_DIR = Path(__file__).parent / "voices"

LANGUAGES = ["en-US", "en-GB", "da", "de", "es", "fi", "fr", "it", "ko", "nl", "no", "pl", "pt", "ru", "sv", "tr"]
CLIPS: list[tuple[str, str, str, str]] = [
    ("narrator_f", "Clara", "female", "Calm, warm narrator"),
    ("narrator_m", "Henry", "male", "Deep, measured narrator"),
]
# Languages whose accent the clips above would get wrong.
CLIPS_BY_LANGUAGE: dict[str, list[tuple[str, str, str, str]]] = {
    "en-GB": [
        ("narrator_f_gb", "Emma", "female", "Clear British narrator"),
        ("narrator_m_gb", "George", "male", "Warm British narrator"),
    ],
}


def clips_for(code: str) -> list[tuple[str, str, str, str]]:
    return CLIPS_BY_LANGUAGE.get(code, CLIPS)
DEFAULT_VOICE = "en-US_narrator_f"


class GpuRequiredError(RuntimeError):
    pass


def catalog() -> list[Voice]:
    return [
        Voice(
            id=f"{code}_{clip}",
            name=name,
            gender=gender,
            description=desc,
            language=code,
            language_label=label(code),
        )
        for code in LANGUAGES
        for clip, name, gender, desc in clips_for(code)
    ]


def split_voice_id(voice_id: str) -> tuple[str, str]:
    code, _, clip = voice_id.partition("_")
    if code not in LANGUAGES or clip not in {c for c, *_ in clips_for(code)}:
        raise UnknownVoiceError(voice_id)
    return code, clip


def _torchaudio_stub() -> types.ModuleType:
    mod = types.ModuleType("torchaudio")
    mod.__kotoba_stub__ = True

    def _missing(*_a, **_k):
        raise RuntimeError("torchaudio is not installed (VoxCPM2's own path doesn't need it)")

    mod.load = mod.save = _missing
    mod.functional = types.SimpleNamespace(resample=_missing, loudness=_missing, gain=_missing)
    return mod


def _import_voxcpm():
    """`voxcpm.VoxCPM`, imported with the torchaudio stand-in in place.
    The stand-in is in `sys.modules` only during the import: afterwards
    transformers' "is torchaudio installed" checks must still say no."""
    if "voxcpm" in sys.modules or importlib.util.find_spec("torchaudio") is not None:
        from voxcpm import VoxCPM

        return VoxCPM
    # transformers asks importlib whether torchaudio exists (and chokes on
    # a stand-in without a spec): settle those cached checks first.
    import transformers  # noqa: F401
    from transformers import LlamaTokenizerFast  # noqa: F401
    from transformers.utils import is_torchaudio_available

    is_torchaudio_available()
    sys.modules["torchaudio"] = _torchaudio_stub()
    try:
        from voxcpm import VoxCPM
    finally:
        sys.modules.pop("torchaudio", None)
    return VoxCPM


class Backend(EngineBackend):
    engine_id = "voxcpm"

    def __init__(self) -> None:
        self._model = None
        self._requested_device = os.environ.get("ENGINE_DEVICE", "cuda")
        self.device = "cpu"

    def info(self) -> InfoResponse:
        return InfoResponse(
            engine_id=self.engine_id,
            display_name="VoxCPM2",
            version=VOXCPM_VERSION,
            license="Apache-2.0",
            max_chars=MAX_CHARS,
            supports_speed=False,
            timing_source="aligned",
            coresident=False,
            sample_rate=SAMPLE_RATE,
            languages=LANGUAGES,
        )

    def voices(self) -> list[Voice]:
        return catalog()

    def load(self, progress_cb: ProgressCallback) -> None:
        import torch

        from common.hf_download import snapshot

        if self._requested_device == "cpu" or not torch.cuda.is_available():
            raise GpuRequiredError("VoxCPM2 needs a graphics card: on the CPU it is slower than real time")
        local = snapshot(REPO_ID, REVISION, None, progress_cb, 0, 60)
        progress_cb("loading", 60)
        VoxCPM = _import_voxcpm()
        # torch.compile (voxcpm's `optimize`) roughly doubles the speed on a
        # GPU; VOXCPM_COMPILE=0 turns it off if a machine's compiler chokes.
        # It needs a C compiler (triton builds its launcher with one).
        compile_ = os.environ.get("VOXCPM_COMPILE", "1") != "0" and bool(shutil.which("cc") or shutil.which("gcc"))
        if not compile_:
            logger.info("torch.compile off (VOXCPM_COMPILE=0 or no C compiler): VoxCPM2 runs slower")
        self._model = VoxCPM.from_pretrained(local, load_denoiser=False, device="cuda", optimize=compile_)
        self.device = "cuda"
        progress_cb("loading", 100)

    def unload(self) -> None:
        self._model = None
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass

    def synth(self, text: str, voice: str, speed: float = 1.0, seed: int | None = None) -> SynthResult:
        if self._model is None:
            raise RuntimeError("engine not loaded")
        import torch

        code, clip = split_voice_id(voice)
        if seed is not None:
            torch.manual_seed(seed)
        wav = self._model.generate(
            text=text,
            reference_wav_path=str(VOICES_DIR / f"{clip}.flac"),
            cfg_value=2.0,
            inference_timesteps=10,
            normalize=False,
        )
        audio_i16 = np.clip(np.asarray(wav, dtype=np.float32) * 32767.0, -32768, 32767).astype(np.int16)
        return SynthResult(
            audio=audio_i16,
            sample_rate=int(self._model.tts_model.sample_rate),
            words=None,
            seed=seed,
            language=code,
        )
