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
actually used — see `_get_pipeline()`. Only the "a" pipeline owns a
`KModel`; the others are built `model=False`, since inference runs through
`KPipeline.infer(self._model(), ...)` against that one model.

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

Model runtime: PyTorch (`KModel`) by default; `KOKORO_RUNTIME=onnx` runs
the same weights on ONNX Runtime instead (`onnx_model.py`: the route to
NPUs and other accelerators torch can't use). G2P, voice packs and word
timings are shared; only the forward pass differs (`_infer`).
"""

from __future__ import annotations

import gc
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
from common.schemas import BlendComponent, InfoResponse, Voice, WordTiming

from . import espeak_cli, names
from .onnx_model import (
    ONNX_REPO_ID,
    ONNX_REVISION,
    OnnxKokoro,
    runtime_from_env,
    thread_count,
    variant_file,
)
from .voice_store import VoiceStore, default_voices_dir

logger = logging.getLogger("engine.kokoro")

SAMPLE_RATE = 24000
MAX_CHARS = 300
REPO_ID = "hexgrad/Kokoro-82M"
# Commit of hexgrad/Kokoro-82M (looked up 2026-10-28) that everything is
# fetched at: the model (config.json, kokoro-v1_0.pth, see `_load_model`)
# and the voice packs. A moved or compromised `main` can't swap any of them.
# kokoro's own KModel/KPipeline would download with no revision (following
# `main`), so the engine builds the KModel from pinned local files and
# never lets KPipeline fetch a model or voice itself.
REVISION: str | None = "f3ff3571791e39611d31c381e3a41a3af07b4987"
MODEL_FILE = "kokoro-v1_0.pth"
# `KModel`'s phoneme context window: `KPipeline.infer` indexes the voice
# pack by `len(ps) - 1`, so a longer phoneme string would IndexError.
# Upstream truncates at exactly this; so do we (see `prepare`).
MAX_PHONEMES = 510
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


def _kpipeline():
    """`kokoro.KPipeline`, imported only after `misaki.espeak` has been
    swapped for the espeak-ng-as-a-subprocess version (`espeak_cli`):
    misaki is installed without its GPL `[en]` extra, so the stock
    `misaki.espeak` (which kokoro imports at import time) can't load."""
    espeak_cli.install()
    from kokoro import KPipeline

    return KPipeline


def _load_model(device: str):
    """The KModel, from config.json and the weights at REVISION (downloaded
    into the HF cache on first use), on `device`, in eval mode."""
    from huggingface_hub import hf_hub_download
    from kokoro import KModel

    config = hf_hub_download(repo_id=REPO_ID, filename="config.json", revision=REVISION)
    weights = hf_hub_download(repo_id=REPO_ID, filename=MODEL_FILE, revision=REVISION)
    return KModel(repo_id=REPO_ID, config=config, model=weights).to(device).eval()


def _load_onnx(env) -> OnnxKokoro:
    """The ONNX export at ONNX_REVISION, with the vocab and context length
    from the same config.json the torch model uses."""
    from huggingface_hub import hf_hub_download

    config = json.loads(Path(hf_hub_download(repo_id=REPO_ID, filename="config.json", revision=REVISION)).read_text())
    model = hf_hub_download(repo_id=ONNX_REPO_ID, filename=variant_file(env), revision=ONNX_REVISION)
    return OnnxKokoro(
        model,
        vocab=config["vocab"],
        context_length=config["plbert"]["max_position_embeddings"],
        providers=env.get("KOKORO_ONNX_PROVIDERS"),
        threads=thread_count(env),
    )


def _download_pack(voice_id: str) -> Path:
    from huggingface_hub import hf_hub_download

    return Path(hf_hub_download(repo_id=REPO_ID, filename=f"voices/{voice_id}.pt", revision=REVISION))


def _cached_pack(voice_id: str) -> Path | None:
    from huggingface_hub import try_to_load_from_cache

    found = try_to_load_from_cache(REPO_ID, f"voices/{voice_id}.pt", revision=REVISION)
    return Path(found) if isinstance(found, str) else None


def _load_pack_tensor(path: Path):
    import torch

    return torch.load(path, weights_only=True)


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
    `(graphemes, phonemes, tokens)`, mirroring what `KPipeline.__call__`
    iterates internally. For English `tokens` are `misaki` `MToken`s whose
    `start_ts`/`end_ts` the GPU phase fills in from `pred_dur`; for every
    other language it's empty (see this module's docstring).
    """

    lang_code: str = "a"
    segments: list[tuple[str, str, list]] = field(default_factory=list)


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
        self._store: VoiceStore | None = None
        requested = os.environ.get("ENGINE_DEVICE", "cuda")
        self._requested_device = requested
        self.device = "cpu"  # refined once torch is imported in load()
        # "torch" or "onnx" (KOKORO_RUNTIME); with onnx, `self._onnx` runs
        # the model and the "a" pipeline is model-less like the others.
        self._runtime = runtime_from_env(os.environ)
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
            supports_voice_management=True,
            supports_blends=True,
        )

    def _voice_store(self) -> VoiceStore:
        if self._store is None:
            catalog = [Voice(**v) for v in json.loads(VOICES_PATH.read_text())]
            self._store = VoiceStore(
                default_voices_dir(),
                catalog,
                downloader=_download_pack,
                tensor_loader=_load_pack_tensor,
                cache_lookup=_cached_pack,
            )
        return self._store

    def voices(self) -> list[Voice]:
        return self._voice_store().list_voices()

    def install_voice(self, voice_id: str) -> Voice:
        return self._voice_store().install(voice_id)

    def delete_voice(self, voice_id: str) -> None:
        self._voice_store().delete(voice_id)

    def create_blend(self, name: str, components: list[BlendComponent]) -> Voice:
        return self._voice_store().create_blend(name, components)

    def load(self, progress_cb: ProgressCallback) -> None:
        if self._runtime == "onnx":
            self._load_onnx_runtime(progress_cb)
            return
        import torch
        KPipeline = _kpipeline()

        progress_cb("downloading", 0)

        if self._requested_device == "cuda" and not torch.cuda.is_available():
            logger.warning(
                "ENGINE_DEVICE=cuda requested but torch.cuda.is_available() is "
                "False (no ROCm/CUDA GPU visible) — falling back to CPU."
            )
            device = "cpu"
        else:
            device = self._requested_device

        # The model is downloaded at the pinned REVISION on first use (HF_HOME
        # points at the models dir), then handed to the "a" pipeline. No
        # fine-grained progress hook is exposed, so we report coarse
        # before/after stages.
        self.pipeline = KPipeline(lang_code="a", repo_id=REPO_ID, model=_load_model(device), device=device)
        # Proper names from CMUdict (see names.py); American English only.
        names.install(self.pipeline.g2p)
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
        # (Packs come from our voice store, never from KPipeline's own HF
        # fetch; the default voice is downloaded here if it is missing.)
        store = self._voice_store()
        store.ensure_default()
        store.pack(store.default_voice)
        progress_cb("loading", 100)

    def _load_onnx_runtime(self, progress_cb: ProgressCallback) -> None:
        KPipeline = _kpipeline()
        progress_cb("downloading", 0)
        self._onnx = _load_onnx(os.environ)
        self.pipeline = KPipeline(lang_code="a", repo_id=REPO_ID, model=False)
        names.install(self.pipeline.g2p)
        self._pipelines = {"a": self.pipeline}
        self.device = self._onnx.device
        progress_cb("loading", 80)
        store = self._voice_store()
        store.ensure_default()
        store.pack(store.default_voice)
        progress_cb("loading", 100)

    def _infer(self, phonemes: str, pack, speed: float):
        """One forward pass: (audio as float32 numpy, pred_dur or None), on
        whichever runtime is loaded. `pack` is the voice's style tensor."""
        if self._onnx is not None:
            ref_s = pack[len(phonemes) - 1]
            out = self._onnx.run(phonemes, ref_s.detach().cpu().numpy() if hasattr(ref_s, "detach") else ref_s, speed)
            return out.audio, out.pred_dur
        KPipeline = _kpipeline()
        output = KPipeline.infer(self._model(), phonemes, pack, speed)
        if output is None or output.audio is None:
            return None, None
        return output.audio.detach().to("cpu").numpy().astype(np.float32), output.pred_dur

    def _get_pipeline(self, lang_code: str):
        """Returns the cached `KPipeline` for `lang_code`, lazily creating
        (and caching) it on first use — used as a G2P frontend and voice-
        pack loader, *not* to run the model.

        Every non-"a" pipeline is constructed `model=False`: inference goes
        through `KPipeline.infer(self._model(), ...)` in `synth_prepared`,
        against the single `KModel` the "a" pipeline loaded, so the other
        languages never need a model reference at all (they used to be
        handed the shared one). Only the cheap, CPU-side G2P differs per
        language, and there is exactly one of those per language."""
        pipeline = self._pipelines.get(lang_code)
        if pipeline is not None:
            return pipeline
        if self.pipeline is None:
            raise RuntimeError("engine not loaded")
        KPipeline = _kpipeline()

        pipeline = KPipeline(lang_code=lang_code, repo_id=REPO_ID, model=False)
        self._pipelines[lang_code] = pipeline
        return pipeline

    def _model(self):
        """The one loaded `KModel` (owned by the "a" pipeline)."""
        if self.pipeline is None or self.pipeline.model is None:
            raise RuntimeError("engine not loaded")
        return self.pipeline.model

    def unload(self) -> None:
        self.pipeline = None
        self._pipelines = {}
        self._onnx = None
        # Collect first so the dropped model's tensors are actually freed;
        # empty_cache only releases blocks nothing references any more.
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass

    def prepare(self, text: str, voice: str, speed: float = 1.0) -> _KokoroPrepared:
        """CPU phase: grapheme-to-phoneme, no GPU touched.

        This is roughly half of a short chunk's wall time (misaki's G2P is
        pure Python), which is why it runs outside the server's GPU lock —
        see `EngineBackend.prepare`. It mirrors what `KPipeline.__call__`
        does before calling `KPipeline.infer`: for English the G2P emits
        `MToken`s and `en_tokenize` groups them into model-sized phoneme
        strings; every other language goes through espeak, which returns
        phonemes with no tokens, and is chunked by `KPipeline` itself (run
        here with a model-less pipeline, so it yields phonemes and
        synthesizes nothing)."""
        lang_code = _lang_code_for_voice(voice)
        pipeline = self._get_pipeline(lang_code)
        segments: list[tuple[str, str, list]] = []

        if lang_code in "ab":
            _, tokens = pipeline.g2p(text)
            for graphemes, phonemes, tks in pipeline.en_tokenize(tokens):
                if not phonemes:
                    continue
                if len(phonemes) > MAX_PHONEMES:
                    pieces = _split_segment(graphemes, phonemes, tks)
                    logger.warning(
                        "phoneme segment too long (%d > %d); split into %d pieces: %.80r",
                        len(phonemes), MAX_PHONEMES, len(pieces), graphemes,
                    )
                    segments.extend(pieces)
                else:
                    segments.append((graphemes, phonemes, tks))
        else:
            # `pipeline` is model-less, so KPipeline never loads `voice`
            # (no HF fetch even for a blend id); it only phonemizes/chunks.
            for result in pipeline(text, voice=voice, speed=speed):
                if result.phonemes:
                    segments.append((result.graphemes, result.phonemes, list(result.tokens or [])))

        return _KokoroPrepared(
            text=text, voice=voice, speed=speed, lang_code=lang_code, segments=segments
        )

    def synth_prepared(self, prepared: PreparedSynth, seed: int | None = None) -> SynthResult:
        """GPU phase: one `KModel` forward per prepared phoneme segment.

        Retried with a fresh seed by the hallucination guard, so it must
        leave `prepared` reusable — `join_timestamps` only overwrites the
        tokens' timestamps, which this recomputes from each run's own
        `pred_dur` anyway."""
        KPipeline = _kpipeline()

        assert isinstance(prepared, _KokoroPrepared)
        if self._onnx is not None:
            if self.pipeline is None:
                raise RuntimeError("engine not loaded")
            # ONNX Runtime's random ops take no seed: a retry still gets
            # fresh noise, it just isn't reproducible.
            pack = self._voice_store().pack(prepared.voice)
        else:
            import torch

            model = self._model()
            if seed is not None:
                torch.manual_seed(seed)
            pack = self._voice_store().pack(prepared.voice).to(model.device)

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
                KPipeline.join_timestamps(tokens, pred_dur)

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
