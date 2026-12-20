"""Zonos 3 Mini engine backend (Zyphra, Apache-2.0).

A small mixture-of-experts speech language model (~100M active
parameters) that speaks 44 languages, Dutch among them, at 44.1 kHz. In
the October benchmark: 6x real time on an RX 7900 XT, 2x on 4 CPU cores
(float32), English word error rate 5.5-7%.

- **Model code**: Zyphra publishes the model as a transformers
  `trust_remote_code` repository (`Zyphra/ZONOS3-Mini-hf`): its
  `modeling_zonos3.py` is downloaded and run. It is pinned to `REVISION`
  (weights and code alike), so a changed repository can't change what
  runs here; the code at that commit was read before pinning (it imports
  only torch, transformers, safetensors and Zyphra's `zyphra-textnorm`).
- **Voices**: the model's 27 preset voices. Any of them can read any
  language; a language without a preset of its own (Dutch, Swedish, ...)
  gets the neutral American and British presets, listed under that
  language (`BORROWED`). Voice ids are `<language>_<preset>`.
- **Voices of the user's own** (`common/own_voices.py`): cloned from a
  recording, through the model's speaker encoder, or one of the voices here
  read slower or faster. The model takes a speaking rate in UTF-8 bytes per
  second, which says something else in every script, so a pace is only
  offered for languages in Latin script.
- **Word timings**: none from the model; `timing_source="aligned"` makes
  the server time the words with the recognizer (`common/align.py`).
  The recognizer also catches the takes where the model stops a sentence
  early (seen in testing), which the guard then retries with a new seed.
"""

from __future__ import annotations

import gc
import logging
import os

import numpy as np

from common.audio import wav_bytes_to_pcm16
from common.backend import EngineBackend, ProgressCallback, SynthResult, UnknownVoiceError, VoiceManagementError
from common.languages import label
from common.own_voices import OwnVoiceStore, default_dir
from common.schemas import InfoResponse, Pace, Voice

logger = logging.getLogger("engine.zonos")

REPO_ID = "Zyphra/ZONOS3-Mini-hf"
# Commit of Zyphra/ZONOS3-Mini-hf (looked up 2026-12-12): weights, voices
# and the remote modeling code are all fetched at it.
REVISION = "e39d30df560125d9c434acd5cb0e83e4c2d64e0d"
SAMPLE_RATE = 44100
MAX_CHARS = 300

# Kotoba language code -> the model's language code.
LANGUAGES: dict[str, str] = {
    "en-US": "en_us",
    "en-GB": "en_gb",
    "cs": "cs",
    "da": "da",
    "de": "de",
    "es": "es",
    "fi": "fi",
    "fr": "fr_fr",
    "hi": "hi",
    "it": "it",
    "ko": "ko",
    "nl": "nl",
    "no": "no",
    "pl": "pl",
    "pt-BR": "pt_br",
    "ro": "ro",
    "ru": "ru",
    "sv": "sv",
    "tr": "tr",
    "uk": "uk",
}

# Letters per second asked for each pace. Left to itself a voice speaks at 13
# to 17. Measured in English: the same 20 words take 12 s at 9 and 5.3 s at 20.
PACES: dict[Pace, float] = {"very-slow": 9, "slow": 11, "calm": 13, "brisk": 17, "fast": 20}
PACE_LANGUAGES = [code for code in LANGUAGES if code not in ("hi", "ko", "ru", "uk")]

# The presets (from the repository's voices.json at REVISION), by the
# language they were recorded in. Gimmick voices (anime, witch, ASMR) are
# left out of an audiobook app.
PRESETS: dict[str, list[tuple[str, str, str | None]]] = {
    "en-US": [
        ("Savannah", "female", None),
        ("Wyatt", "male", None),
        ("Jett", "male", "Energetic"),
        ("Thaddeus", "male", "Announcer"),
    ],
    "en-GB": [
        ("Imogen", "female", None),
        ("Rupert", "male", None),
        ("Cillian", "male", "Irish"),
    ],
    "de": [("Liesel", "female", None), ("Wolfgang", "male", None)],
    "es": [("Ximena", "female", None), ("Rodrigo", "male", None)],
    "fr": [("Gaspard", "male", None)],
    "hi": [("Ananya", "female", None), ("Arjun", "male", None)],
    "it": [("Ginevra", "female", None), ("Lorenzo", "male", None)],
    "ko": [("Seoyeon", "female", None), ("Minjun", "male", None)],
    "pt-BR": [("Leonor", "female", None), ("Thiago", "male", None)],
}
# Languages without a preset of their own read with these.
BORROWED = [("Savannah", "female", None), ("Wyatt", "male", None), ("Imogen", "female", None), ("Rupert", "male", None)]
DEFAULT_VOICE = "en-US_Savannah"


def catalog() -> list[Voice]:
    out: list[Voice] = []
    for code in LANGUAGES:
        presets = PRESETS.get(code)
        borrowed = presets is None
        for name, gender, style in presets or BORROWED:
            desc = style
            if borrowed:
                desc = "Reads this language with an English voice"
            out.append(
                Voice(
                    id=f"{code}_{name}",
                    name=name,
                    gender=gender,
                    description=desc,
                    language=code,
                    language_label=label(code),
                )
            )
    return out


def split_voice_id(voice_id: str) -> tuple[str, str]:
    code, _, name = voice_id.partition("_")
    if code not in LANGUAGES or not name:
        raise UnknownVoiceError(voice_id)
    known = {n for n, _, _ in PRESETS.get(code) or BORROWED}
    if name not in known:
        raise UnknownVoiceError(voice_id)
    return code, name


class Backend(EngineBackend):
    engine_id = "zonos"

    def __init__(self) -> None:
        self._model = None
        self._requested_device = os.environ.get("ENGINE_DEVICE", "cuda")
        self.device = "cpu"
        self._own = OwnVoiceStore(default_dir(self.engine_id))
        self._speakers: dict[str, object] = {}  # clip name -> speaker embedding

    def info(self) -> InfoResponse:
        return InfoResponse(
            engine_id=self.engine_id,
            display_name="Zonos 3",
            version="3.0-mini",
            license="Apache-2.0",
            max_chars=MAX_CHARS,
            supports_speed=False,
            timing_source="aligned",
            coresident=True,
            sample_rate=SAMPLE_RATE,
            languages=list(LANGUAGES),
            voice_clone_languages=list(LANGUAGES),
            voice_pace_languages=PACE_LANGUAGES,
        )

    def voices(self) -> list[Voice]:
        return catalog() + self._own.list_voices()

    def delete_voice(self, voice_id: str) -> None:
        if self._own.delete(voice_id):
            return
        if any(v.id == voice_id for v in catalog()):
            raise VoiceManagementError(409, f"{voice_id!r} comes with Zonos and cannot be removed")
        raise UnknownVoiceError(voice_id)

    def clone_voice(
        self, name: str, language: str, audio: np.ndarray, sample_rate: int, try_out: bool = False
    ) -> Voice:
        if language not in LANGUAGES:
            raise VoiceManagementError(400, f"can't make a voice in {language!r}")
        return self._own.clone(name, language, audio, sample_rate, try_out)

    def pace_voice(self, name: str, voice_id: str, pace: Pace, try_out: bool = False) -> Voice:
        base = next((v for v in self.voices() if v.id == voice_id), None)
        if base is None:
            raise UnknownVoiceError(voice_id)
        if base.language not in PACE_LANGUAGES:
            raise VoiceManagementError(400, f"can't change the pace in {base.language_label}")
        return self._own.at_pace(name, base, pace, try_out)

    def _speaker(self, voice_id: str) -> tuple[str, dict]:
        """(language, what to pass `generate` for it) of a voice."""
        own = self._own.get(voice_id)
        if own is None:
            code, name = split_voice_id(voice_id)
            return code, {"voice": name}
        if own.base is not None:
            code, kwargs = self._speaker(own.base)
            return code, {**kwargs, "condition_values": {"speaking_rate": PACES[own.pace]}}
        if own.clip.name not in self._speakers:
            import torch

            audio, rate = wav_bytes_to_pcm16(own.clip.read_bytes())
            clip = torch.from_numpy(audio.astype(np.float32) / 32768.0)
            self._speakers[own.clip.name] = self._model.embed_speaker(clip, rate)
        return own.language, {"speaker_embedding": self._speakers[own.clip.name]}

    def load(self, progress_cb: ProgressCallback) -> None:
        import torch
        from transformers import AutoModel

        from common.hf_download import snapshot

        local = snapshot(REPO_ID, REVISION, None, progress_cb, 0, 70)
        device = self._requested_device
        if device == "cuda" and not torch.cuda.is_available():
            logger.warning("ENGINE_DEVICE=cuda but no GPU is visible; running on the CPU")
            device = "cpu"
        kwargs: dict = {"trust_remote_code": True}
        if device == "cpu":
            # bfloat16 (the release's dtype) is slow on most CPUs.
            kwargs["dtype"] = torch.float32
        # From the pinned local snapshot, remote code included.
        model = AutoModel.from_pretrained(local, **kwargs)
        progress_cb("loading", 85)
        self._model = model.to(device).eval()
        self.device = device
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

        code, speaker = self._speaker(voice)
        with torch.inference_mode():
            out = self._model.generate(text, language=LANGUAGES[code], seed=seed, **speaker)
        wav = out.waveform.float().cpu().numpy()
        audio_i16 = np.clip(wav * 32767.0, -32768, 32767).astype(np.int16)
        return SynthResult(
            audio=audio_i16,
            sample_rate=int(out.sampling_rate),
            words=None,
            seed=out.seed,
            language=code,
        )
