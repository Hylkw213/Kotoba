"""Kokoro-82M engine backend.

Fast/default engine, coresident with a heavy engine (<1 GB VRAM). Word
timings are native FOR ENGLISH ONLY: misaki's `en.G2P` (lang codes "a"/"b")
returns tokens, and `frontend.join_timestamps` gives each one a
`start_ts`/`end_ts` from the model's per-phoneme durations. Punctuation-only
tokens (and, in principle, any token the aligner skips) never get a
timestamp assigned — those are interpolated from neighbouring tokens here so
`words[]` never contains a `None`.

Every other language (es/fr/hi/it/pt-BR, lang codes "e"/"f"/"h"/"i"/"p")
goes through `misaki.espeak.EspeakG2P` instead, which returns phonemes with
no tokens, so `words[]` comes back empty for that chunk — the audio itself
still synthesizes correctly, there is just no word-level highlighting data
for it. `info().timing_source` stays `"native"` (it describes the engine's
*capability*, and English is still native); this module-level limitation is
the accurate per-request caveat.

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
"""

from __future__ import annotations

import gc
import importlib.util
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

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
REPO_ID = "hexgrad/Kokoro-82M"
# Commit of hexgrad/Kokoro-82M (looked up 2026-10-28) that everything is
# fetched at: the model (config.json, kokoro-v1_0.pth, see `_load_model`)
# and the voice packs. A moved or compromised `main` can't swap any of them.
# kokoro's own KModel would download with no revision (following `main`), so
# the engine builds it from pinned local files.
REVISION: str | None = "f3ff3571791e39611d31c381e3a41a3af07b4987"
MODEL_FILE = "kokoro-v1_0.pth"
VOICES_PATH = Path(__file__).parent / "voices.json"
_WORDISH = re.compile(r"[A-Za-z0-9]")

# The G2P is per language, keyed by this single-char code. Every voice id in
# voices.json is prefixed with its code (`af_*`/`am_*` -> "a", `bf_*`/`bm_*`
# -> "b", `ef_*`/`em_*` -> "e", ...), so the one a given voice needs is just
# its id's first character — no separate "lang_code" field needed on the wire
# `Voice` model.
_ALL_LANG_CODES = "abefhip"  # a=en-US b=en-GB e=es f=fr h=hi i=it p=pt-BR
_LANGUAGES = ["en-US", "en-GB", "es", "fr", "hi", "it", "pt-BR"]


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


@dataclass
class _KokoroPrepared(PreparedSynth):
    """`prepare`'s output: the request's text already phonemized.

    `segments` is one entry per phoneme string the model will be run on --
    `(graphemes, phonemes, tokens)`, from `Frontend.segments`. For English
    `tokens` are `misaki` `MToken`s whose
    `start_ts`/`end_ts` the GPU phase fills in from `pred_dur`; for every
    other language it's empty (see this module's docstring).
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

    def load(self, progress_cb: ProgressCallback) -> None:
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
        import torch

        if self._requested_device == "cuda" and not torch.cuda.is_available():
            logger.warning(
                "ENGINE_DEVICE=cuda requested but torch.cuda.is_available() is "
                "False (no ROCm/CUDA GPU visible) — falling back to CPU."
            )
            device = "cpu"
        else:
            device = self._requested_device

        # The model is downloaded at the pinned REVISION on first use (HF_HOME
        # points at the models dir).
        model = _load_model(device, progress_cb)
        self.device = device
        # ROCm workaround: MIOpen's RNN path JIT-compiles a dropout kernel
        # whenever an LSTM carries a non-zero `dropout`, and that kernel
        # #includes rocrand headers the PyTorch ROCm wheel doesn't ship ->
        # "miopenStatusUnknownError". The model runs in eval mode where
        # dropout is a no-op, so zeroing it is output-identical.
        for m in model.modules():
            if isinstance(m, torch.nn.LSTM) and m.dropout:
                m.dropout = 0.0
        self._kmodel = model
        self._load_frontend_and_voice(progress_cb)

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
        ref_s = pack[len(phonemes) - 1]
        if self._onnx is not None:
            out = self._onnx.run(phonemes, ref_s, speed)
            return out.audio, out.pred_dur
        import torch

        model = self._kmodel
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
            frontend = self._frontends[lang_code] = Frontend(lang_code)
        return frontend

    def unload(self) -> None:
        self._frontends = {}
        self._kmodel = None
        self._onnx = None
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
            n_seg_words = sum(1 for t in tokens if _has_alnum(t.text or ""))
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
            expected_words=expected_words if prepared.lang_code in "ab" else None,
        )

    def synth(
        self, text: str, voice: str, speed: float = 1.0, seed: int | None = None
    ) -> SynthResult:
        return self.synth_prepared(self.prepare(text, voice, speed), seed=seed)
