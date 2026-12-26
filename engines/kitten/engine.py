"""Kitten TTS 2 Mini engine backend (KittenML, Apache-2.0, 82M parameters).

A Kokoro-sized model with native voices in 15 languages, Dutch among them
(Sanne, Fenna, Daan, Bram, Joris). In the October benchmark it ran at 6x
real time on 4 CPU cores (ONNX int8) and 27x on an RX 7900 XT (PyTorch),
with an English word error rate of 6% (Kokoro: 5%).

- **Runtime**: `ENGINE_DEVICE=cuda` with a GPU visible runs the float32
  PyTorch weights on it; otherwise the int8 ONNX graph on the CPU (the
  model's own default, and faster there than torch). Both come from the
  same repository at `REVISION`, fetched once into the HF cache, only the
  files the chosen runtime needs.
- **Text front end**: `kittenml`'s own (`kittentts2_tiny.frontend`). For
  English that is misaki's lexicon plus a small G2P model; every other
  language goes through espeak-ng. kittenml loads espeak-ng into the
  process through the GPL `phonemizer` package; here its vendored
  `frontend/espeak.py` (misaki's Apache-2.0 code) is executed with
  `phonemizer` and `espeakng_loader` resolved to Kokoro's stand-ins, which
  run the `espeak-ng` program as a separate process
  (`engine_kokoro/espeak_cli.py`, ADR 26). Nothing GPL is imported.
- **Word timings**: native. The model predicts how long each phoneme lasts,
  like Kokoro; kittenml uses that only to cut the ends off. `_speak` keeps it,
  and `common/spoken_words.py` says which phonemes are which word.
- **Blends**: a voice is a pack of style vectors, and one model speaks every
  language, so a weighted sum of packs is a voice too, also across languages
  (`common/blends.py`). It reads the language of the voice that weighs most.
- **ROCm**: the model's LSTMs carry dropout, which makes MIOpen JIT a
  kernel the torch wheel can't build (the same bug Kokoro works around).
  Dropout is a no-op in eval mode, so it is zeroed after loading.
"""

from __future__ import annotations

import gc
import importlib.util
import logging
import os
import sys

import numpy as np

from common import spoken_words
from common.backend import EngineBackend, ProgressCallback, SynthResult, UnknownVoiceError, VoiceManagementError
from common.blends import BlendStore
from common.languages import label
from common.own_voices import default_dir
from common.schemas import BlendComponent, InfoResponse, Voice, WordTiming

logger = logging.getLogger("engine.kitten")

REPO_ID = "KittenML/kitten-tts-2-mini"
# Commit of KittenML/kitten-tts-2-mini (looked up 2026-12-12) everything is
# fetched at, so a moved `main` can't swap the weights.
REVISION = "8e89ae2a718ee4bb893c67d67657e520e6112faf"
SAMPLE_RATE = 24000
FRAMES_PER_SECOND = 40  # of the durations the model predicts
MAX_CHARS = 300
KITTENML_VERSION = "0.9.9"

# Languages offered, with the code the voice carries. Japanese is left out:
# its front end needs pyopenjtalk & co (kittenml's "ja" extra).
LANGUAGES: dict[str, str] = {
    "en": "en-US",
    "de": "de",
    "es": "es",
    "it": "it",
    "pt": "pt",
    "ru": "ru",
    "hi": "hi",
    "da": "da",
    "fi": "fi",
    "fr": "fr",
    "ko": "ko",
    "nl": "nl",
    "sv": "sv",
    "sw": "sw",
    "tr": "tr",
}
DEFAULT_VOICE = "en_grace"
_ESPEAK_MODULE = "kittenml.kittentts2_tiny.frontend.espeak"


def install_espeak_cli() -> None:
    """Makes kittenml's espeak front end run the `espeak-ng` program.
    Idempotent; must run before the first synthesis in a non-English
    language (the front end imports the module lazily)."""
    current = sys.modules.get(_ESPEAK_MODULE)
    if current is not None and getattr(current, "__kotoba_cli__", False):
        return
    from engine_kokoro import espeak_cli

    espeak_cli.install()  # misaki.espeak too (English out-of-vocabulary words)
    spec = importlib.util.find_spec(_ESPEAK_MODULE)
    if spec is None or spec.loader is None:
        raise ImportError("kittenml is not installed")
    module = importlib.util.module_from_spec(spec)
    module.__kotoba_cli__ = True
    stubs = espeak_cli._stub_modules()
    # The module also points ESPEAK_DATA_PATH at the bundled library's data
    # (os.environ.setdefault); the espeak-ng program must keep its own.
    stubs["espeakng_loader"].get_data_path = lambda: ""
    saved = {name: sys.modules.get(name) for name in stubs}
    saved_data_path = os.environ.get("ESPEAK_DATA_PATH")
    sys.modules.update(stubs)
    try:
        spec.loader.exec_module(module)
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
        if saved_data_path is None:
            os.environ.pop("ESPEAK_DATA_PATH", None)
        else:
            os.environ["ESPEAK_DATA_PATH"] = saved_data_path
    sys.modules[_ESPEAK_MODULE] = module


def per_chunk(tokens: list[spoken_words.Token], chunks: list[str]) -> list[list[spoken_words.Token]]:
    """`tokens` of the whole text, divided over the phoneme chunks the model
    says one by one (joined by a space in `tokens`)."""
    out: list[list[spoken_words.Token]] = []
    rest = list(tokens)
    for chunk in chunks:
        mine: list[spoken_words.Token] = []
        left = len(chunk)
        while rest and left > 0:
            t = rest.pop(0)
            if len(t.phonemes) > left:  # a number, say, with a chunk's end inside
                rest.insert(0, spoken_words.Token("", t.phonemes[left:].lstrip(), t.whitespace))
                t = spoken_words.Token(t.text, t.phonemes[:left], "")
            left -= len(t.phonemes) + len(t.whitespace)
            mine.append(t)
        if mine:
            mine[-1].whitespace = ""
        out.append(mine)
    return out


def _gender(description: str) -> str | None:
    d = description.lower()
    if "female" in d:
        return "female"
    if "male" in d:
        return "male"
    return None


def catalog(config: dict) -> list[Voice]:
    """The voices offered, from the repository's config.json: every
    language's own voices (the English ones are listed under English only,
    although the model lets them read other languages too)."""
    out: list[Voice] = []
    english = {v["key"] for v in config["voices"].get("en", [])}
    for lang, code in LANGUAGES.items():
        for v in config["voices"].get(lang, []):
            if lang != "en" and v["key"] in english:
                continue
            desc = v.get("description") or ""
            out.append(
                Voice(
                    id=f"{lang}_{v['key']}",
                    name=v["name"],
                    gender=_gender(desc),
                    description=desc if "(" in desc else None,
                    language=code,
                    language_label=label(code),
                )
            )
    return out


def split_voice_id(voice_id: str) -> tuple[str, str]:
    lang, _, key = voice_id.partition("_")
    if lang not in LANGUAGES or not key:
        raise UnknownVoiceError(voice_id)
    return lang, key


def _zero_lstm_dropout(model) -> None:
    import torch

    seen: set[int] = set()

    def walk(o, depth: int) -> None:
        if id(o) in seen or depth > 4:
            return
        seen.add(id(o))
        if isinstance(o, torch.nn.Module):
            for m in o.modules():
                if isinstance(m, torch.nn.LSTM) and m.dropout:
                    m.dropout = 0.0
            return
        for v in vars(o).values() if hasattr(o, "__dict__") else ():
            walk(v, depth + 1)

    walk(model, 0)


class Backend(EngineBackend):
    engine_id = "kitten"

    def __init__(self) -> None:
        self._model = None
        self._config: dict | None = None
        self._requested_device = os.environ.get("ENGINE_DEVICE", "cuda")
        self.device = "cpu"
        self._blends = BlendStore(
            default_dir(self.engine_id), self._presets, prefix=lambda voice_id: voice_id.partition("_")[0]
        )

    def info(self) -> InfoResponse:
        return InfoResponse(
            engine_id=self.engine_id,
            display_name="Kitten TTS",
            version=KITTENML_VERSION,
            license="Apache-2.0",
            max_chars=MAX_CHARS,
            supports_speed=True,
            timing_source="native",
            coresident=True,
            sample_rate=SAMPLE_RATE,
            languages=sorted(set(LANGUAGES.values())),
            supports_blends=True,
        )

    def _repo_config(self) -> dict:
        if self._config is None:
            import json

            from huggingface_hub import hf_hub_download

            path = hf_hub_download(REPO_ID, "config.json", revision=REVISION)
            with open(path, encoding="utf-8") as f:
                self._config = json.load(f)
        return self._config

    def voices(self) -> list[Voice]:
        try:
            config = self._repo_config()
        except Exception:  # noqa: BLE001 -- not downloaded yet: the default only
            logger.info("model not downloaded yet; listing the default voice only")
            return [Voice(id=DEFAULT_VOICE, name="Grace", gender="female", language="en-US", language_label=label("en-US"))]
        return catalog(config) + self._blends.list_voices()

    def _presets(self) -> dict[str, Voice]:
        return {v.id: v for v in catalog(self._repo_config())}

    def create_blend(self, name: str, components: list[BlendComponent], try_out: bool = False) -> Voice:
        return self._blends.create(name, components, try_out)

    def delete_voice(self, voice_id: str) -> None:
        if self._blends.delete(voice_id):
            return
        if voice_id in self._presets():
            raise VoiceManagementError(409, f"{voice_id!r} comes with Kitten TTS and cannot be removed")
        raise UnknownVoiceError(voice_id)

    def _blended(self, voice_id: str) -> str | None:
        """Makes a blend known to the loaded model, as one more voice of its
        language. Returns its key there; None when it isn't a blend."""
        components = self._blends.components(voice_id)
        if components is None:
            return None
        model, (lang, key) = self._model, split_voice_id(voice_id)
        if not any(v["key"] == key for v in model._voices[lang]):
            for old, voices in model._voices.items():  # drop earlier tries
                for k in [v["key"] for v in voices if v["key"].startswith("try_")]:
                    model._packs[model.config["languages"][old]["voices"]].pop(k, None)
                voices[:] = [v for v in voices if not v["key"].startswith("try_")]
            packs = [c.weight * model._pack(*split_voice_id(c.voice)) for c in components]
            model._packs[model.config["languages"][lang]["voices"]][key] = sum(packs[1:], packs[0])
            model._voices[lang].append({"key": key, "name": key})
        return key

    def load(self, progress_cb: ProgressCallback) -> None:
        progress_cb("loading", 0)
        use_gpu = False
        if self._requested_device == "cuda":
            try:
                import torch

                use_gpu = torch.cuda.is_available()
            except ImportError:
                use_gpu = False
            if not use_gpu:
                logger.warning("ENGINE_DEVICE=cuda but no GPU is visible; running ONNX on the CPU")
        install_espeak_cli()
        model = None
        if use_gpu:
            try:
                model = self._load_gpu(progress_cb)
            except Exception:  # noqa: BLE001 -- the CPU build always works
                logger.warning("Kitten TTS failed on the GPU; running ONNX on the CPU instead", exc_info=True)
                self.unload()
        if model is None:
            model = self._load_cpu(progress_cb)
        self._model = model
        self._config = model.config
        progress_cb("loading", 100)

    def _files(self, weights: str, progress_cb: ProgressCallback) -> str:
        from common.hf_download import snapshot

        return snapshot(
            REPO_ID,
            REVISION,
            ["config.json", "vocab.json", "voices_*.npz", "g2p/*", "g2p/**", weights],
            progress_cb,
            0,
            60,
        )

    def _load_gpu(self, progress_cb: ProgressCallback):
        import torch
        from kittenml.kittentts2_tiny import KittenTTS2Tiny

        local = self._files("kitten_tts_2_mini.safetensors", progress_cb)
        progress_cb("loading", 60)
        # PyTorch's own LSTM instead of MIOpen/cuDNN's: MIOpen compiles its
        # RNN dropout kernel at first use, which needs rocrand headers that
        # the trimmed desktop ROCm runtime doesn't have (miopenStatusUnknown
        # Error). This process runs nothing else, so it's off for all of it.
        torch.backends.cudnn.enabled = False
        model = KittenTTS2Tiny(local, backend="torch", device="cuda")
        model._torch_model("en")  # build it now, then fix its LSTMs
        _zero_lstm_dropout(model)
        # Fail here, at load, rather than on the first chunk of a book.
        model.generate("Hello there.", voice=DEFAULT_VOICE.partition("_")[2], language="en", speed=1.0)
        self.device = "cuda"
        return model

    def _load_cpu(self, progress_cb: ProgressCallback):
        from kittenml.kittentts2_tiny import KittenTTS2Tiny

        local = self._files("kitten_tts_2_mini.onnx", progress_cb)
        progress_cb("loading", 60)
        threads = int(os.environ.get("KITTEN_THREADS", "0")) or None
        model = KittenTTS2Tiny(local, backend="onnx", device="cpu", threads=threads)
        self.device = "cpu"
        return model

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
        lang, key = split_voice_id(voice)
        if key.startswith(("blend_", "try_")) and self._blended(voice) is None:
            raise UnknownVoiceError(voice)  # deleted
        if seed is not None:
            np.random.seed(seed % 2**32)
            try:
                import torch

                torch.manual_seed(seed)
            except ImportError:
                pass
        audio, words = self._speak(text, key, lang, speed)
        audio_i16 = np.clip(np.asarray(audio, dtype=np.float32) * 32767.0, -32768, 32767).astype(np.int16)
        return SynthResult(
            audio=audio_i16,
            sample_rate=self._model.sample_rate,
            words=words,
            seed=seed,
            language=LANGUAGES[lang],
            expected_words=len(words),
        )

    def _speak(self, text: str, key: str, lang: str, speed: float) -> tuple[np.ndarray, list[WordTiming]]:
        """What `KittenTTS2Tiny.generate` does, with the time of each word."""
        from engine_kokoro.frontend import join_timestamps
        from kittenml.kittentts2_tiny.model import GAP_S

        model = self._model
        chunks = model.frontend(text, lang)[0]
        runs = per_chunk(spoken_words.tokens(text, " ".join(chunks), lambda words: self._alone(words, lang)), chunks)
        rate = model.sample_rate
        gap = np.zeros(int(GAP_S * rate), dtype=np.float32)
        parts: list[np.ndarray] = []
        words: list[WordTiming] = []
        durations: list[np.ndarray] = []

        def keep(*args):
            wav, dur = type(model)._run(model, *args)
            durations.append(np.asarray(dur).reshape(-1))
            return wav, dur

        cursor = 0
        offset = 0.0
        for i, (phonemes, tokens) in enumerate(zip(chunks, runs)):
            model._run = keep
            try:
                audio = model._chunk(lang, key, phonemes, float(speed), keep_start=(i == 0))
            finally:
                del model._run
            dur = durations.pop()
            for t in tokens:  # what `_tokens` gives the model
                t.phonemes = "".join(c for c in t.phonemes if c in model.vocab or c in "()")
            join_timestamps(tokens, dur[:-1])  # without the last pad: before it is the end mark
            # `_chunk` cuts the pause before every chunk but the first.
            cut = 0.0 if i == 0 else max(0, int(dur[0]) - 1) / FRAMES_PER_SECOND
            length = len(audio) / rate
            for t in tokens:
                if t.start_ts is not None and t.end_ts is not None:
                    t.start_ts = min(max(0.0, t.start_ts - cut), length)
                    t.end_ts = min(max(0.0, t.end_ts - cut), length)
            found, cursor = spoken_words.word_timings(text, tokens, length, offset, cursor)
            words += found
            if parts:
                parts.append(gap)
            parts.append(audio)
            offset += length + GAP_S
        return (np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)), words

    def _alone(self, words: list[str], lang: str) -> list[str]:
        """The phonemes of each word on its own."""
        g2p = self._model.frontend.g2p(lang)
        if lang != "en":  # by espeak-ng: all in one run
            for old, new in g2p.mod.TEXT_MAP.get(lang, {}).items():
                words = [w.replace(old, new) for w in words]
            g2p.g2p.backend.prepare_words(words)
        return [g2p(w).phonemes for w in words]
