"""Kokoro-82M engine backend.

Fast/default engine, coresident with a heavy engine (<1 GB VRAM). Word
timings are native for every language: the G2P gives a token per word, and
`frontend.join_timestamps` gives each one a `start_ts`/`end_ts` from the
model's per-phoneme durations. For English the tokens are misaki's `en.G2P`'s
(lang codes "a"/"b"), for Chinese and Japanese they come from `cjk.py`, and
for the languages espeak-ng does (es/fr/hi/it/pt-BR, lang codes
"e"/"f"/"h"/"i"/"p"), which come back as one string of phonemes for the whole
text, from `common/spoken_words.py`. Tokens without phonemes (some punctuation)
get no timestamp: those are interpolated from neighbouring tokens here so
`words[]` never contains a `None`.

There is one `Frontend` (G2P, see `frontend.py`) per language actually used,
cached in `self._frontends`, and one model for all of them.

Synthesis is split in two (`prepare` -> `synth_prepared`, see
`common/backend.py`) so the server can run the CPU-bound G2P of one
request while the GPU is busy with another's forward pass. Phonemizing a
~300-char chunk costs about as much wall time as the forward pass itself,
so with both under one lock the GPU idled roughly half of every request.

espeak-ng (English out-of-vocabulary words, and all of the non-English
G2P) runs as a separate `espeak-ng` process, not in-process through the
GPL `phonemizer`/`espeakng-loader` packages -- see `espeak_cli.py`.

Proper names: for the American-English pipeline ("a") `names.install` wraps
the G2P's lexicon so NNP-tagged capitalised words that misaki doesn't know
exactly are looked up in the vendored CMU Pronouncing Dictionary first
(fixes "Abbas" -> "Abba's"); see `names.py`. Only phonemes change, so word
timings are unaffected.

Model runtime: PyTorch (`KModel`) on a GPU, ONNX Runtime with the same
weights on a CPU (`onnx_model.py`, ADR 41); `KOKORO_RUNTIME=torch|onnx`
overrides that. G2P, voice packs (numpy
arrays) and word timings are shared; only the forward pass differs
(`_infer`). With ONNX nothing here imports torch or the `kokoro` package,
so neither has to be installed.

On a GPU with `KOTOBA_CPU_FIRST=1` (the desktop app, ADR 56) it starts on
ONNX, which speaks after about 3 seconds, and moves to PyTorch on the graphics
card when the api asks (`load_gpu`), which takes longer. Only when the ONNX
weights are here already; without them it loads as always, and fetches them for
the next time.
"""

from __future__ import annotations

import gc
import importlib.util
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from common import rocm, spoken_words
from common.backend import (
    EngineBackend,
    PreparedSynth,
    ProgressCallback,
    SynthResult,
    UnknownVoiceError,
)
from common.hf_download import snapshot
from common.schemas import BlendComponent, InfoResponse, Voice, WordTiming
from common.vram import release_cached

from . import espeak_cli, names
from .frontend import MAX_PHONEMES, Frontend, join_timestamps
from .onnx_model import (
    ONNX_REPO_ID,
    ONNX_REVISION,
    OnnxKokoro,
    runtime_from_env,
    thread_count,
    variant_file,
)
from .voice_pack import load_pack
from .voice_store import VoiceStore, default_voices_dir

logger = logging.getLogger("engine.kokoro")

SAMPLE_RATE = 24000
MAX_CHARS = 300
_WARM_UP_PHONEMES = "wˈɔɹmɪŋ ˌʌp ðə mˈɑdᵊl."
# Tries to get to the graphics card before it stays on the CPU until the next
# load. A full card doesn't count: that passes.
GPU_TRIES = 3
# After it couldn't start on the CPU, this long until it may try that again: a
# damaged file never works, and every try reads all of it.
CPU_RETRY_S = 60.0
REPO_ID = "hexgrad/Kokoro-82M"
# Commit of hexgrad/Kokoro-82M (looked up 2026-10-28) that everything is
# fetched at: the model (config.json, kokoro-v1_0.pth, see `_load_model`)
# and the voice packs. A moved or compromised `main` can't swap any of them.
# kokoro's own KModel would download with no revision (following `main`), so
# the engine builds it from pinned local files.
REVISION: str | None = "f3ff3571791e39611d31c381e3a41a3af07b4987"
MODEL_FILE = "kokoro-v1_0.pth"
VOICES_PATH = Path(__file__).parent / "voices.json"

# The G2P is per language, keyed by this single-char code. Every voice id in
# voices.json is prefixed with its code (`af_*`/`am_*` -> "a", `bf_*`/`bm_*`
# -> "b", `ef_*`/`em_*` -> "e", ...), so the one a given voice needs is just
# its id's first character — no separate "lang_code" field needed on the wire
# `Voice` model.
_ALL_LANG_CODES = "abefhijpz"  # a=en-US b=en-GB e=es f=fr h=hi i=it j=ja p=pt-BR z=zh
_LANGUAGES = ["en-US", "en-GB", "es", "fr", "hi", "it", "ja", "pt-BR", "zh"]


def _load_model(device: str, progress_cb: ProgressCallback):
    """The KModel, from config.json and the weights at REVISION (downloaded
    into the HF cache on first use), on `device`, in eval mode."""
    espeak_cli.install()  # `import kokoro` imports misaki.espeak
    from kokoro import KModel

    folder = Path(snapshot(REPO_ID, REVISION, ["config.json", MODEL_FILE], progress_cb, end=70.0))
    progress_cb("loading", 70)
    return (
        KModel(repo_id=REPO_ID, config=str(folder / "config.json"), model=str(folder / MODEL_FILE))
        .to(device)
        .eval()
    )


def _load_onnx(env, progress_cb: ProgressCallback) -> OnnxKokoro:
    """The ONNX export at ONNX_REVISION, with the vocab and context length
    from the same config.json the torch model uses."""
    from huggingface_hub import hf_hub_download

    config = json.loads(Path(hf_hub_download(repo_id=REPO_ID, filename="config.json", revision=REVISION)).read_text(encoding="utf-8"))
    variant = variant_file(env)
    folder = snapshot(ONNX_REPO_ID, ONNX_REVISION, [variant], progress_cb, end=70.0)
    return OnnxKokoro(
        str(Path(folder) / variant),
        vocab=config["vocab"],
        context_length=config["plbert"]["max_position_embeddings"],
        providers=env.get("KOKORO_ONNX_PROVIDERS"),
        threads=thread_count(env),
    )


def _onnx_model_ready(env) -> bool:
    """Is all of the ONNX export here, and the runtime to run it?"""
    from huggingface_hub import try_to_load_from_cache

    return importlib.util.find_spec("onnxruntime") is not None and all(
        isinstance(try_to_load_from_cache(repo, name, revision=revision), str)
        for repo, name, revision in ((REPO_ID, "config.json", REVISION), (ONNX_REPO_ID, variant_file(env), ONNX_REVISION))
    )


def _fetch_onnx_in_background(env, done: Callable[[], None]) -> None:
    """The ONNX export (330 MB), for the next start, then `done`. Best effort."""

    def fetch() -> None:
        try:
            snapshot(ONNX_REPO_ID, ONNX_REVISION, [variant_file(env)], lambda *_: None, end=100.0)
        except Exception:  # noqa: BLE001
            logger.info("couldn't fetch the voice for the CPU; trying again next time", exc_info=True)
        else:
            done()

    threading.Thread(target=fetch, name="fetch-onnx", daemon=True).start()


def _torch_model_ready() -> bool:
    """Is the PyTorch model downloaded, and PyTorch there to run it? (An
    install from before ONNX Runtime was the default on a CPU.)"""
    from huggingface_hub import try_to_load_from_cache

    return all(importlib.util.find_spec(m) for m in ("torch", "kokoro")) and all(
        isinstance(try_to_load_from_cache(REPO_ID, f, revision=REVISION), str) for f in ("config.json", MODEL_FILE)
    )


def _remove_torch_model() -> None:
    """Deletes the PyTorch weights (330 MB) an older install left behind,
    where there is no PyTorch any more to run them (ADR 43). Only when the
    desktop app says the model cache is its own (`KOTOBA_OWN_MODELS`):
    anywhere else other programs may share it. Never fails."""
    if os.environ.get("KOTOBA_OWN_MODELS") != "1" or importlib.util.find_spec("torch"):
        return
    try:
        from huggingface_hub import constants, try_to_load_from_cache

        found = try_to_load_from_cache(REPO_ID, MODEL_FILE, revision=REVISION)
        if not isinstance(found, str):
            return
        cache = Path(constants.HF_HUB_CACHE).resolve()
        # The snapshot's file links to a blob, which may link to a shared one.
        chain = [Path(found)]
        while chain[-1].is_symlink():
            chain.append(chain[-1].parent / os.readlink(chain[-1]))
        for path in chain:
            if (path.parent.resolve() / path.name).is_relative_to(cache):
                path.unlink(missing_ok=True)
        logger.info("removed the PyTorch model, which nothing uses any more")
    except OSError:
        logger.warning("couldn't remove the PyTorch model", exc_info=True)


def _download_pack(voice_id: str) -> Path:
    from huggingface_hub import hf_hub_download

    return Path(hf_hub_download(repo_id=REPO_ID, filename=f"voices/{voice_id}.pt", revision=REVISION))


def _cached_pack(voice_id: str) -> Path | None:
    from huggingface_hub import try_to_load_from_cache

    found = try_to_load_from_cache(REPO_ID, f"voices/{voice_id}.pt", revision=REVISION)
    return Path(found) if isinstance(found, str) else None


def _lang_code_for_voice(voice_id: str) -> str:
    code = voice_id[:1]
    if code not in _ALL_LANG_CODES:
        raise UnknownVoiceError(voice_id)
    return code


def _split_segment(graphemes: str, phonemes: str, tokens: list) -> list[tuple[str, str, list]]:
    """Split one over-long (> MAX_PHONEMES) segment into several that fit,
    at token (word) boundaries, instead of truncating the tail.

    A token's slice of the phoneme string is `token.phonemes` plus one space
    if it has trailing whitespace (how `en_tokenize` joins them and how
    `join_timestamps` walks them), so tokens are packed greedily by that
    length and each piece's phonemes are rebuilt from its tokens. Without
    tokens, splits the phoneme string at spaces. A single word longer than
    the limit is still hard-cut (nothing better to do)."""
    if not tokens:
        pieces, cur = [], ""
        for w in phonemes.split(" "):
            w = w[:MAX_PHONEMES]
            if cur and len(cur) + 1 + len(w) > MAX_PHONEMES:
                pieces.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}" if cur else w
        if cur:
            pieces.append(cur)
        return [(graphemes if i == 0 else "", p, []) for i, p in enumerate(pieces)]

    groups: list[list] = [[]]
    size = 0
    for t in tokens:
        n = len(t.phonemes or "") + (1 if t.whitespace else 0)
        if groups[-1] and size + n > MAX_PHONEMES + 1:  # +1: trailing space is stripped
            groups.append([])
            size = 0
        groups[-1].append(t)
        size += n
    out = []
    for g in groups:
        ps = "".join((t.phonemes or "") + (" " if t.whitespace else "") for t in g).strip()
        if len(ps) > MAX_PHONEMES:
            ps = ps[:MAX_PHONEMES]
        if not ps:
            continue
        gs = "".join((t.text or "") + (t.whitespace or "") for t in g)
        out.append((gs, ps, g))
    return out


@dataclass
class _KokoroPrepared(PreparedSynth):
    """`prepare`'s output: the request's text already phonemized.

    `segments` is one entry per phoneme string the model will be run on --
    `(graphemes, phonemes, tokens)`, from `Frontend.segments`. The GPU phase
    fills in the tokens' `start_ts`/`end_ts` from `pred_dur`.
    """

    lang_code: str = "a"
    segments: list[tuple[str, str, list]] = field(default_factory=list)


class Backend(EngineBackend):
    engine_id = "kokoro"

    def __init__(self) -> None:
        # lang code -> G2P; "a" is made in `load()`, the rest on first use.
        self._frontends: dict[str, Frontend] = {}
        self._kmodel = None  # the torch model, unless KOKORO_RUNTIME=onnx
        self._store: VoiceStore | None = None
        requested = os.environ.get("ENGINE_DEVICE", "cuda")
        self._requested_device = requested
        self.device = "cpu"  # refined once torch is imported in load()
        # "torch" or "onnx"; with onnx, `self._onnx` runs the model instead
        # of `self._kmodel`.
        self._runtime, self._runtime_forced = runtime_from_env(os.environ)
        self._onnx: OnnxKokoro | None = None
        self._wants_cpu_first = (
            os.environ.get("KOTOBA_CPU_FIRST") == "1" and self._runtime == "torch" and not self._runtime_forced
        )
        # None until it was looked up, which /health asks every time.
        self._cpu_first: bool | None = None
        self._gpu_failures = 0  # since the last load
        self._skip_cpu = False  # the next load: it just failed there
        # When the CPU gets another chance after that, if nothing loads before.
        self._cpu_again_at: float | None = None
        self._started_on_cpu = False  # the last load, also one that failed
        self._load_lock = threading.Lock()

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
            sample_rate=SAMPLE_RATE,
            languages=_LANGUAGES,
            # Every voice comes with the model: nothing to install or delete.
            supports_voice_management=False,
            supports_blends=True,
        )

    def _voice_store(self) -> VoiceStore:
        if self._store is None:
            catalog = [Voice(**v) for v in json.loads(VOICES_PATH.read_text(encoding="utf-8"))]
            self._store = VoiceStore(
                default_voices_dir(),
                catalog,
                downloader=_download_pack,
                tensor_loader=load_pack,
                cache_lookup=_cached_pack,
            )
        return self._store

    def voices(self) -> list[Voice]:
        return self._voice_store().list_voices()

    def install_voice(self, voice_id: str) -> Voice:
        return self._voice_store().install(voice_id)

    def delete_voice(self, voice_id: str) -> None:
        self._voice_store().delete(voice_id)

    def create_blend(self, name: str, components: list[BlendComponent], try_out: bool = False) -> Voice:
        return self._voice_store().create_blend(name, components, try_out)

    def cpu_first(self) -> bool:
        if self._cpu_again_at is not None and time.monotonic() >= self._cpu_again_at:
            self._try_cpu_again()
        if self._cpu_first is None:
            self._cpu_first = self._wants_cpu_first and _onnx_model_ready(os.environ)
        return self._cpu_first

    def downloaded(self) -> bool:
        if self._loaded():
            return True
        if self.cpu_first() or self._runtime == "onnx":
            model = _onnx_model_ready(os.environ)
        else:
            model = _torch_model_ready()
        store = self._voice_store()
        return model and store.has_pack(store.default_voice)

    def _onnx_fetched(self) -> None:
        """Without a load that would tell: the next one starts on the CPU now.
        Not while the model is on the graphics card, where it stays."""
        with self._load_lock:  # a load that is busy goes first
            if self._loaded() or self._skip_cpu:
                return
            self._cpu_first = None
            if self.cpu_first():
                self.device = "cpu"

    def _try_cpu_again(self) -> None:
        """It couldn't start there, maybe for a lack of memory, and nothing was
        loaded since: with a full graphics card the api doesn't ask for that."""
        if not self._load_lock.acquire(blocking=False):
            return  # a load is busy, and decides
        try:
            if self._loaded():
                return  # kept: its first words can still fail (`load_failed`)
            self._cpu_again_at = None
            first = self._wants_cpu_first and _onnx_model_ready(os.environ)
            if first:
                self.device = "cpu"
            self._cpu_first, self._skip_cpu = first, False
        finally:
            self._load_lock.release()

    def cpu_start_failed(self) -> bool:
        if not self._started_on_cpu:
            return False
        self._started_on_cpu = False
        self._onnx, self._frontends = None, {}
        self._cpu_first, self._skip_cpu = False, True
        self._cpu_again_at = time.monotonic() + CPU_RETRY_S
        self.device = self._requested_device
        return True

    def load_failed(self) -> None:
        again_at = self._cpu_again_at
        self.unload()  # the CPU is next, if it can start there
        if again_at is not None:  # but it just failed there too
            self._cpu_first, self._skip_cpu = False, True
            self._cpu_again_at = again_at
            self.device = self._requested_device

    def load_gpu(self) -> Callable[[], None]:
        self._cpu_first = False
        import torch

        if not torch.cuda.is_available():  # that doesn't pass
            raise RuntimeError("no graphics card that PyTorch can use")
        try:
            model = self._load_torch_model(lambda *_: None)
            # Its first pass takes seconds (MIOpen builds its kernels).
            store = self._voice_store()
            self._infer_torch(model, _WARM_UP_PHONEMES, store.pack(store.default_voice), 1.0)
        except Exception as exc:
            if "out of memory" not in str(exc).lower():
                self._gpu_failures += 1
            self._cpu_first = self._gpu_failures < GPU_TRIES
            raise

        def switch() -> None:
            self._kmodel, self._onnx = model, None
            self.device = self._requested_device

        return switch

    @staticmethod
    def device_of(model) -> str:
        return str(model.device).split(":")[0]

    def load(self, progress_cb: ProgressCallback) -> None:
        with self._load_lock:
            self._load(progress_cb)

    def _load(self, progress_cb: ProgressCallback) -> None:
        # Looked up again: it may have been fetched.
        self._cpu_first, self._skip_cpu = (False if self._skip_cpu else None), False
        self._gpu_failures = 0
        self._started_on_cpu = self.cpu_first()
        if self._started_on_cpu:
            # Nothing but the CPU: the graphics card is the next step.
            self._onnx = _load_onnx({**os.environ, "KOKORO_ONNX_PROVIDERS": ""}, progress_cb)
            self.device = self._onnx.device
            self._load_frontend_and_voice(progress_cb)
            return
        if self._wants_cpu_first and not _onnx_model_ready(os.environ):
            _fetch_onnx_in_background(os.environ, self._onnx_fetched)
        if self._runtime == "onnx":
            try:
                self._load_onnx_model(progress_cb)
            except Exception:
                # Updated while offline, say: keep speaking with the model
                # that is already here. The next start tries ONNX again.
                if self._runtime_forced or not _torch_model_ready():
                    raise
                logger.warning("couldn't load Kokoro's ONNX model; using PyTorch until the next start", exc_info=True)
                self._runtime = "torch"
            else:
                self._load_frontend_and_voice(progress_cb)
                _remove_torch_model()
                return
        self._kmodel = self._load_torch_model(progress_cb)
        self.device = self.device_of(self._kmodel)
        self._load_frontend_and_voice(progress_cb)

    def _load_torch_model(self, progress_cb: ProgressCallback):
        """The PyTorch model on the graphics card (or the CPU without one)."""
        import torch

        if self._requested_device == "cuda" and not torch.cuda.is_available():
            logger.warning(
                "ENGINE_DEVICE=cuda requested but torch.cuda.is_available() is "
                "False (no ROCm/CUDA GPU visible) — falling back to CPU."
            )
            device = "cpu"
        else:
            device = self._requested_device

        # Before the model is built. The server leaves it to us when it expected
        # to start on the CPU.
        rocm.use_standard_attention()
        # The model is downloaded at the pinned REVISION on first use (HF_HOME
        # points at the models dir).
        model = _load_model(device, progress_cb)
        # ROCm workaround: MIOpen's RNN path JIT-compiles a dropout kernel
        # whenever an LSTM carries a non-zero `dropout`, and that kernel
        # #includes rocrand headers the PyTorch ROCm wheel doesn't ship ->
        # "miopenStatusUnknownError". The model runs in eval mode where
        # dropout is a no-op, so zeroing it is output-identical.
        for m in model.modules():
            if isinstance(m, torch.nn.LSTM) and m.dropout:
                m.dropout = 0.0
        return model

    def _load_onnx_model(self, progress_cb: ProgressCallback) -> None:
        self._onnx = _load_onnx(os.environ, progress_cb)
        self.device = self._onnx.device

    def _load_frontend_and_voice(self, progress_cb: ProgressCallback) -> None:
        """What the warm-up synth in common/server.py needs besides the
        model: American English G2P and the default voice (downloaded here
        if it is missing)."""
        frontend = Frontend("a")
        # Proper names from CMUdict (see names.py); American English only.
        names.install(frontend.g2p)
        self._frontends = {"a": frontend}
        progress_cb("loading", 80)
        store = self._voice_store()
        store.ensure_default()
        store.pack(store.default_voice)
        store.fetch_missing_in_background()
        progress_cb("loading", 100)

    def _loaded(self) -> bool:
        return self._onnx is not None or self._kmodel is not None

    def _infer(self, phonemes: str, pack: np.ndarray, speed: float):
        """One forward pass: (audio as float32, pred_dur or None), both
        numpy, on whichever runtime is loaded. `pack` is the voice's style
        array, one row per phoneme count."""
        if self._onnx is not None:
            out = self._onnx.run(phonemes, pack[len(phonemes) - 1], speed)
            return out.audio, out.pred_dur
        return self._infer_torch(self._kmodel, phonemes, pack, speed)

    @staticmethod
    def _infer_torch(model, phonemes: str, pack: np.ndarray, speed: float):
        import torch

        ref_s = pack[len(phonemes) - 1]
        output = model(phonemes, torch.from_numpy(ref_s).to(model.device), speed, return_output=True)
        if output.audio is None:
            return None, None
        pred_dur = None if output.pred_dur is None else output.pred_dur.detach().cpu().numpy()
        return output.audio.detach().cpu().numpy().astype(np.float32), pred_dur

    def _get_frontend(self, lang_code: str) -> Frontend:
        """The cached G2P for `lang_code`, made on first use."""
        if not self._loaded():
            raise RuntimeError("engine not loaded")
        frontend = self._frontends.get(lang_code)
        if frontend is None:
            frontend = self._frontends[lang_code] = Frontend(
                lang_code, english=self._frontends.get("a"), vocab=getattr(self._onnx or self._kmodel, "vocab", None)
            )
        return frontend

    def unload(self) -> None:
        self._frontends = {}
        self._kmodel = None
        self._onnx = None
        self._cpu_first = self._cpu_again_at = None
        # Without the ONNX model it goes to the graphics card again: the api
        # has to see that, to make room for it.
        if self.cpu_first():
            self.device = "cpu"  # where it starts again
        # Collect first so the dropped model's tensors are actually freed;
        # empty_cache only releases blocks nothing references any more.
        gc.collect()
        release_cached()

    def prepare(self, text: str, voice: str, speed: float = 1.0) -> _KokoroPrepared:
        """CPU phase: grapheme-to-phoneme, no GPU touched.

        This is roughly half of a short chunk's wall time (misaki's G2P is
        pure Python), which is why it runs outside the server's GPU lock —
        see `EngineBackend.prepare`."""
        lang_code = _lang_code_for_voice(voice)
        segments: list[tuple[str, str, list]] = []
        for graphemes, phonemes, tokens in self._get_frontend(lang_code).segments(text):
            if len(phonemes) > MAX_PHONEMES:
                pieces = _split_segment(graphemes, phonemes, tokens)
                logger.warning(
                    "phoneme segment too long (%d > %d); split into %d pieces: %.80r",
                    len(phonemes), MAX_PHONEMES, len(pieces), graphemes,
                )
                segments.extend(pieces)
            else:
                segments.append((graphemes, phonemes, tokens))

        return _KokoroPrepared(
            text=text, voice=voice, speed=speed, lang_code=lang_code, segments=segments
        )

    def synth_prepared(self, prepared: PreparedSynth, seed: int | None = None) -> SynthResult:
        """GPU phase: one `KModel` forward per prepared phoneme segment.

        Retried with a fresh seed by the hallucination guard, so it must
        leave `prepared` reusable — `join_timestamps` only overwrites the
        tokens' timestamps, which this recomputes from each run's own
        `pred_dur` anyway."""
        assert isinstance(prepared, _KokoroPrepared)
        if not self._loaded():
            raise RuntimeError("engine not loaded")
        # ONNX Runtime's random ops take no seed: a retry still gets fresh
        # noise, it just isn't reproducible.
        if self._onnx is None and seed is not None:
            import torch

            torch.manual_seed(seed)
        pack = self._voice_store().pack(prepared.voice)

        audio_chunks: list[np.ndarray] = []
        words: list[WordTiming] = []
        cursor = 0
        time_offset = 0.0
        text = prepared.text

        expected_words = 0
        dropped = 0
        for graphemes, phonemes, tokens in prepared.segments:
            n_seg_words = sum(1 for t in tokens if spoken_words.has_letter(t.text or ""))
            expected_words += n_seg_words
            audio_f32, pred_dur = self._infer(phonemes, pack, prepared.speed)
            if audio_f32 is None:
                dropped += 1
                logger.warning(
                    "segment produced no audio (chunk %.60r; segment %.80r)", text, graphemes
                )
                continue
            chunk_duration = len(audio_f32) / SAMPLE_RATE
            audio_chunks.append(audio_f32)

            if tokens and pred_dur is not None:
                join_timestamps(tokens, pred_dur)

            found, cursor = spoken_words.word_timings(text, tokens, chunk_duration, time_offset, cursor)
            words += found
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
            expected_words=expected_words,
        )

    def synth(
        self, text: str, voice: str, speed: float = 1.0, seed: int | None = None
    ) -> SynthResult:
        return self.synth_prepared(self.prepare(text, voice, speed), seed=seed)
