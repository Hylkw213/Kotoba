"""Word timings for engines that don't produce them (Kitten, Zonos, VoxCPM2).

Kokoro reports where every word falls in its audio. The other engines only
return audio, so this module listens to that audio with a small speech
recognizer and lines the recognized words up with the text that was sent:

1. `faster-whisper` (MIT) with Whisper "base" (MIT weights, multilingual,
   ~145 MB, CTranslate2 int8 on the CPU) transcribes the audio with word
   timestamps. It runs on the CPU on purpose: CTranslate2 has no ROCm
   build, and at ~0.3 s per 20 s chunk on 2 threads it costs far less than
   the synthesis it follows.
2. `match_words` (pure, unit-tested) pairs the text's words with the
   recognized ones in order (`difflib` on normalized forms). A text word
   paired with a recognized word gets that word's start/end; one the
   recognizer missed (a name it spelled differently, a number written out)
   gets a share of the gap around it, by character length, the same way
   Kokoro's engine times punctuation.
3. The result also says how much of the text was actually heard
   (`heard`) and whether the audio reaches the end of the text
   (`complete`): the guard (`common/guard.py`) retries a chunk that comes
   back cut short, which both Zonos 3 and VoxCPM2 did now and then in
   testing (the last sentence of a chunk silently missing).

Why not a CTC forced aligner, like the one removed in October (ADR 7):
the permissive CTC checkpoints are English-only (wav2vec2-base-960h), and
the multilingual MMS aligner weights are CC BY-NC. Whisper is permissive
and multilingual, and recognition doubles as the "did it say the whole
chunk" check.

Every timing returned satisfies the contract's invariants: one entry per
whitespace-delimited token of `text`, `text[char_start:char_end] == w`,
non-overlapping, monotonically increasing, inside the audio.
"""

from __future__ import annotations

import difflib
import logging
import os
import re
import threading
import unicodedata
from dataclasses import dataclass

import numpy as np

from common.schemas import WordTiming

logger = logging.getLogger("engine.align")

MODEL_ID = "Systran/faster-whisper-base"
# Commit of Systran/faster-whisper-base (looked up 2026-12-12).
MODEL_REVISION = "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"
MODEL_FILES = ["config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*"]
ALIGN_SAMPLE_RATE = 16000
# Below this many alignable words the completeness check is skipped: a
# recognizer missing one word of three says nothing about truncation.
MIN_WORDS_FOR_COMPLETENESS = 6
# The audio must reach at least this far into the text (by word index of
# the last word heard) to count as complete.
TAIL_FRACTION = 0.8

_WORD_RE = re.compile(r"\S+")
_lock = threading.Lock()
_run_lock = threading.Lock()
_model = None


@dataclass
class Alignment:
    words: list[WordTiming]
    heard: int  # text words paired with a recognized word
    total: int  # text words that could be paired at all (not bare punctuation)
    complete: bool  # the recognized speech reaches the end of the text
    transcript: str = ""


@dataclass
class _Recognized:
    text: str
    start: float
    end: float


def normalize(word: str) -> str:
    """Lowercase, accents kept, everything but letters and digits dropped:
    "Watson," -> "watson", "1,250" -> "1250", "don't" -> "dont"."""
    word = unicodedata.normalize("NFKC", word).casefold()
    return "".join(ch for ch in word if ch.isalnum())


def _load():
    global _model
    with _lock:
        if _model is None:
            from faster_whisper import WhisperModel  # pyright: ignore[reportMissingImports] -- only engines without their own timings install it

            from common.hf_download import snapshot

            local = snapshot(MODEL_ID, MODEL_REVISION, MODEL_FILES)
            threads = int(os.environ.get("ALIGN_THREADS", "2"))
            logger.info("loading aligner %s (cpu, int8, %d threads)", MODEL_ID, threads)
            _model = WhisperModel(local, device="cpu", compute_type="int8", cpu_threads=threads)
        return _model


def preload() -> None:
    """Download (first time) and load the recognizer, so the first chunk
    doesn't pay for it. Engines call this from `load()`."""
    _load()


def _resample(audio: np.ndarray, sr: int) -> np.ndarray:
    """Mono float32 in [-1, 1] at 16 kHz, from int16 or float audio."""
    if np.issubdtype(audio.dtype, np.integer):
        a = audio.astype(np.float32) / 32768.0
    else:
        a = audio.astype(np.float32)
    if sr == ALIGN_SAMPLE_RATE:
        return a
    from scipy.signal import resample_poly  # pyright: ignore[reportMissingImports] -- only engines without their own timings install it

    g = np.gcd(sr, ALIGN_SAMPLE_RATE)
    return resample_poly(a, ALIGN_SAMPLE_RATE // g, sr // g).astype(np.float32)


def recognize(audio: np.ndarray, sr: int, language: str | None) -> list[_Recognized]:
    model = _load()
    lang = (language or "").split("-")[0].lower() or None
    with _run_lock:  # one transcription at a time: it already uses its threads
        return _transcribe(model, audio, sr, lang)


def _transcribe(model, audio: np.ndarray, sr: int, lang: str | None) -> list[_Recognized]:
    segments, _ = model.transcribe(
        _resample(audio, sr),
        language=lang,
        beam_size=1,
        word_timestamps=True,
        condition_on_previous_text=False,
        vad_filter=False,
    )
    out: list[_Recognized] = []
    for seg in segments:
        for w in seg.words or []:
            out.append(_Recognized(w.word.strip(), float(w.start), float(w.end)))
    return out


def align(text: str, audio: np.ndarray, sr: int, language: str | None) -> Alignment:
    """Word timings for `text` spoken in `audio`. Never raises: if the
    recognizer fails, every word is spread over the audio by length and the
    chunk is reported as unheard (the guard then retries it)."""
    duration = len(audio) / sr if sr else 0.0
    try:
        rec = recognize(audio, sr, language)
    except Exception:  # noqa: BLE001 -- a broken aligner must not stop synthesis
        logger.exception("aligner failed; spreading word timings evenly")
        rec = []
    return match_words(text, rec, duration)


def _same_speech(n_text: int, n_heard: int) -> bool:
    """Whether `n_text` words recognized as `n_heard` different words is
    plausibly the same stretch of speech: a few words read out long (a
    number, an abbreviation) or about as many words misheard. Not a whole
    sentence heard as a handful of noise tokens ("R5 -4 -C -A"), which is
    what a garbled or cut-off take sounds like to the recognizer."""
    if n_text <= 4:
        return n_heard <= 8 * n_text
    return 0.5 <= n_heard / n_text <= 2.0


# Words one written-out number stands for. The recognizer writes numbers as
# digits ("645", "2,350", "$17.50") while the text has them spelled out
# ("six forty-five", "two thousand three hundred and fifty"), so a heard
# number counts as this many words when comparing how much was said.
WORDS_PER_HEARD_NUMBER = 3


def _heard_words(heard: list[str]) -> int:
    return sum(WORDS_PER_HEARD_NUMBER if any(ch.isdigit() for ch in w) else 1 for w in heard)


def match_words(text: str, recognized: list[_Recognized], duration: float) -> Alignment:
    """Pure part of `align`: pair `text`'s words with `recognized` words and
    time every word of `text`."""
    tokens = [(m.group(0), m.start(), m.end()) for m in _WORD_RE.finditer(text)]
    norm = [normalize(t[0]) for t in tokens]
    alignable = [i for i, n in enumerate(norm) if n]
    rec = [r for r in recognized if normalize(r.text)]
    rec_norm = [normalize(r.text) for r in rec]

    times: dict[int, tuple[float, float]] = {}
    heard: set[int] = set()
    sm = difflib.SequenceMatcher(None, [norm[i] for i in alignable], rec_norm, autojunk=False)
    for op, a0, a1, b0, b1 in sm.get_opcodes():
        if op == "equal" or (op == "replace" and a1 - a0 == b1 - b0):
            # Same word, or a one-for-one misrecognition ("Siobhan" heard as
            # "Shivan"): either way the word was spoken right there.
            for k in range(a1 - a0):
                i = alignable[a0 + k]
                r = rec[b0 + k]
                times[i] = (r.start, r.end)
                heard.add(i)
        elif op == "replace" and a1 - a0 > 0 and b1 - b0 > 0 and _same_speech(a1 - a0, _heard_words(rec_norm[b0:b1])):
            # Several words heard as a different number of words ("1,250"
            # as "one thousand two hundred fifty"): the span is spoken, its
            # inner timing unknown. Pin the outer edges, interpolate inside.
            first, last = alignable[a0], alignable[a1 - 1]
            times[first] = (rec[b0].start, rec[b0].end if first != last else rec[b1 - 1].end)
            if last != first:
                times[last] = (rec[b1 - 1].start, rec[b1 - 1].end)
            heard.update(alignable[a0:a1])

    total = len(alignable)
    if total >= MIN_WORDS_FOR_COMPLETENESS:
        last_heard = max((alignable.index(i) for i in heard), default=-1)
        complete = (last_heard + 1) >= TAIL_FRACTION * total
    else:
        complete = True
    words = _fill(tokens, times, duration)
    return Alignment(
        words=words,
        heard=len(heard),
        total=total,
        complete=complete,
        transcript=" ".join(r.text for r in recognized),
    )


def _fill(tokens, times: dict[int, tuple[float, float]], duration: float) -> list[WordTiming]:
    """Every token gets a time: known ones keep theirs (clamped to stay in
    order), runs of unknown ones share the gap between their neighbours by
    character length."""
    n = len(tokens)
    starts = [0.0] * n
    ends = [0.0] * n
    known = sorted(times)
    # clamp known times into order and into the audio
    prev_end = 0.0
    for i in known:
        s, e = times[i]
        s = min(max(s, prev_end), duration)
        e = min(max(e, s), duration)
        times[i] = (s, e)
        prev_end = e

    i = 0
    while i < n:
        if i in times:
            starts[i], ends[i] = times[i]
            i += 1
            continue
        j = i
        while j < n and j not in times:
            j += 1
        left = ends[i - 1] if i > 0 else 0.0
        right = times[j][0] if j < n else duration
        right = max(right, left)
        lengths = [max(1, len(tokens[k][0])) for k in range(i, j)]
        span = right - left
        acc = left
        total_len = sum(lengths)
        for k, ln in zip(range(i, j), lengths):
            step = span * ln / total_len
            starts[k], ends[k] = acc, acc + step
            acc += step
        i = j
    return [
        WordTiming(w=tok, s=round(starts[k], 3), e=round(ends[k], 3), char_start=cs, char_end=ce)
        for k, (tok, cs, ce) in enumerate(tokens)
    ]
