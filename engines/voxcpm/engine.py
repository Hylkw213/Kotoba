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
- **Voices of the user's own**: made the same way, from a description
  (`design_voice`), or cloned from a recording. The take the user saves, or
  the recording, is the clip (`common/own_voices.py`).
- **Text**: the model takes bracketed text for an instruction about how to
  speak and doesn't read it, at the start of a text ("(whispering) ...") and
  often in the middle too, so brackets are turned into pauses
  (`speakable`). Otherwise sent as given. voxcpm's optional normalizer is English/Chinese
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
import re
import shutil
import sys
import types
from pathlib import Path

import numpy as np

from common.backend import EngineBackend, ProgressCallback, SynthResult, UnknownVoiceError, VoiceManagementError
from common.languages import label
from common.own_voices import OwnVoiceStore, default_dir
from common.schemas import InfoResponse, Voice

logger = logging.getLogger("engine.voxcpm")

REPO_ID = "openbmb/VoxCPM2"
# Commit of openbmb/VoxCPM2 (looked up 2026-12-12) the weights come from.
REVISION = "7936080b41163874f38610f46f438e2c0757f9fd"
VOXCPM_VERSION = "2.0.3"
SAMPLE_RATE = 48000
MAX_CHARS = 300
VOICES_DIR = Path(__file__).parent / "voices"

LANGUAGES = ["en-US", "en-GB", "da", "de", "es", "fi", "fr", "it", "ja", "ko", "nl", "no", "pl", "pt", "ru", "sv", "tr", "zh"]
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


_CJK = "\u3041-\u30ff\u4e00-\u9fff"
_OPEN, _CLOSE = re.escape("([{（［｛【"), re.escape(")]}）］｝】")


def speakable(text: str) -> str:
    """`text` with its brackets turned into pauses: "He laughed (quietly) and
    left." -> "He laughed, quietly, and left." The model would leave out what
    is between them."""
    if not re.search(f"[{_OPEN}{_CLOSE}]", text):
        return text
    # Chinese and Japanese write no space around a bracket.
    text = re.sub(rf"(?<=[{_CJK}])[{_OPEN}](?=\w)|(?<=\w)[{_CLOSE}](?=[{_CJK}])", "，", text)
    out = re.sub(rf"(?<=\w)[{_OPEN}](\w+)[{_CLOSE}]", r"\1", text)  # "book(s)"
    out = re.sub(rf"(?<=\w)\s+[{_OPEN}]\s*(?=\w)", ", ", out)
    out = re.sub(rf"[{_OPEN}]\s*", "", out)
    out = re.sub(rf"(?<=\w)\s*[{_CLOSE}](?=\s+\w)", ",", out)
    out = re.sub(rf"\s*[{_CLOSE}]", "", out)
    return out if out.strip() else text


# What a take of a described voice says: long enough (about 10 s) to be a good
# reference clip, calm enough to set the tone for a book. British English is
# left out: the narrators needed clips of British voices to get the accent.
DESIGN_TEXTS: dict[str, str] = {
    "en-US": "The morning was quiet, and the house had not yet begun to stir. She opened the window, looked out over the garden, and wondered what the day would bring.",
    "da": "Morgenen var stille, og huset var endnu ikke vågnet. Hun åbnede vinduet, så ud over haven og spekulerede på, hvad dagen ville bringe.",
    "de": "Der Morgen war still, und das Haus war noch nicht erwacht. Sie öffnete das Fenster, blickte über den Garten und fragte sich, was der Tag wohl bringen würde.",
    "es": "La mañana estaba tranquila y la casa aún no había despertado. Ella abrió la ventana, miró hacia el jardín y se preguntó qué traería el día.",
    "fi": "Aamu oli hiljainen, eikä talo ollut vielä herännyt. Hän avasi ikkunan, katseli puutarhaan ja mietti, mitä päivä toisi tullessaan.",
    "fr": "Le matin était calme, et la maison ne s'était pas encore réveillée. Elle ouvrit la fenêtre, regarda le jardin et se demanda ce que la journée allait apporter.",
    "it": "La mattina era tranquilla e la casa non si era ancora svegliata. Lei aprì la finestra, guardò il giardino e si chiese che cosa avrebbe portato la giornata.",
    "ja": "静かな朝で、家の中はまだ眠っていました。彼女は窓を開けて庭を眺め、今日はどんな一日になるのだろうと思いました。",
    "ko": "아침은 고요했고, 집은 아직 깨어나지 않았습니다. 그녀는 창문을 열고 정원을 바라보며 오늘은 어떤 하루가 될지 생각했습니다.",
    "nl": "De ochtend was stil en het huis was nog niet ontwaakt. Ze opende het raam, keek uit over de tuin en vroeg zich af wat de dag zou brengen.",
    "no": "Morgenen var stille, og huset hadde ennå ikke våknet. Hun åpnet vinduet, så ut over hagen og lurte på hva dagen ville bringe.",
    "pl": "Poranek był cichy, a dom jeszcze się nie obudził. Otworzyła okno, spojrzała na ogród i zastanawiała się, co przyniesie dzień.",
    "pt": "A manhã estava calma e a casa ainda não tinha acordado. Ela abriu a janela, olhou para o jardim e perguntou-se o que o dia traria.",
    "ru": "Утро было тихим, и дом ещё не проснулся. Она открыла окно, посмотрела на сад и подумала о том, что принесёт этот день.",
    "sv": "Morgonen var stilla och huset hade ännu inte vaknat. Hon öppnade fönstret, såg ut över trädgården och undrade vad dagen skulle föra med sig.",
    "tr": "Sabah sessizdi ve ev henüz uyanmamıştı. Pencereyi açtı, bahçeye baktı ve günün ne getireceğini merak etti.",
    "zh": "清晨很安静，屋子里的人都还没有醒来。她打开窗户，望着外面的花园，心里想着这一天会带来什么。",
}


def clean_description(description: str) -> str:
    """The description as one line without brackets: it is sent to the model
    between a pair of them."""
    text = " ".join(re.sub(f"[{_OPEN}{_CLOSE}]", " ", description or "").split())
    if not 3 <= len(text) <= 300:
        raise VoiceManagementError(400, "describe the voice in 3 to 300 characters")
    return text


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
        self._own = OwnVoiceStore(default_dir(self.engine_id))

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
            voice_design_languages=list(DESIGN_TEXTS),
            voice_clone_languages=LANGUAGES,
        )

    def voices(self) -> list[Voice]:
        return catalog() + self._own.list_voices()

    def delete_voice(self, voice_id: str) -> None:
        if self._own.delete(voice_id):
            return
        if any(v.id == voice_id for v in catalog()):
            raise VoiceManagementError(409, f"{voice_id!r} comes with VoxCPM2 and cannot be removed")
        raise UnknownVoiceError(voice_id)

    def design_text(self, description: str, language: str) -> str:
        clean_description(description)
        if language not in DESIGN_TEXTS:
            raise VoiceManagementError(400, f"can't make a voice in {language!r}")
        return DESIGN_TEXTS[language]

    def design_voice(self, description: str, language: str, seed: int) -> SynthResult:
        text = self.design_text(description, language)
        return self._generate(f"({clean_description(description)}){text}", language, seed)

    def keep_take(self, description: str, language: str, audio: np.ndarray, sample_rate: int) -> str:
        return self._own.keep_take(clean_description(description), language, audio, sample_rate)

    def save_design(self, take_id: str, name: str) -> Voice:
        return self._own.save_take(take_id, name)

    def clone_voice(
        self, name: str, language: str, audio: np.ndarray, sample_rate: int, try_out: bool = False
    ) -> Voice:
        if language not in LANGUAGES:
            raise VoiceManagementError(400, f"can't make a voice in {language!r}")
        return self._own.clone(name, language, audio, sample_rate, try_out)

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
        own = self._own.get(voice)
        if own is not None:
            code, path = own.language, own.clip
        else:
            code, clip = split_voice_id(voice)
            path = VOICES_DIR / f"{clip}.flac"
        return self._generate(speakable(text), code, seed, path)

    def _generate(self, text: str, code: str, seed: int | None, reference: Path | None = None) -> SynthResult:
        if self._model is None:
            raise RuntimeError("engine not loaded")
        import torch

        if seed is not None:
            torch.manual_seed(seed)
        wav = self._model.generate(
            text=text,
            reference_wav_path=str(reference) if reference else None,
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
