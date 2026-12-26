"""Word timings for engines that don't produce them (Zonos, VoxCPM2).

Kokoro and Kitten know where every word falls in their audio. The other
engines only return audio, so this module listens to that audio with a small speech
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
3. When anything was heard, the recognizer is given the text itself and says
   when each piece of it is spoken (`_piece_times`, Whisper's own alignment
   heads). That also times the words it misheard, which matters most in the
   languages it knows least (Swahili, Danish, Hindi): there the times of
   step 2 could be a second off. Checked against the durations Kitten and
   Kokoro predict, in 17 languages: half the words within 35 ms, 90% within
   110 ms.
4. The result also says how much of the text was actually heard
   (`heard`) and whether the audio reaches the end of the text
   (`complete`): the guard (`common/guard.py`) retries a chunk that comes
   back cut short, which both Zonos 3 and VoxCPM2 did now and then in
   testing (the last sentence of a chunk silently missing).

Why not a CTC forced aligner, like the one removed in October (ADR 7):
the permissive CTC checkpoints are English-only (wav2vec2-base-960h), and
the multilingual MMS aligner weights are CC BY-NC. Whisper is permissive
and multilingual, and recognition doubles as the "did it say the whole
chunk" check.

Chinese and Japanese have no spaces: there the text and what was heard are
compared character by character (the recognizer cuts words its own way), and
the characters' times are joined into words (jieba, fugashi) afterwards.

Every timing returned satisfies the contract's invariants: one entry per
whitespace-delimited token of `text` (per word for Chinese and Japanese), `text[char_start:char_end] == w`,
non-overlapping, monotonically increasing, inside the audio.
"""

from __future__ import annotations

import difflib
import importlib.util
import logging
import os
import re
import threading
import unicodedata
from dataclasses import dataclass, replace
from functools import lru_cache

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
# Whisper puts a word's start this much too early (the median over the same
# 17 languages, 34 to 89 ms).
LATE_S = 0.053
# What Whisper takes in one go.
MAX_FORCED_S = 30.0
MAX_FORCED_TOKENS = 440

_WORD_RE = re.compile(r"\S+")
_CJK = "\u3005-\u3007\u3041-\u309f\u30a1-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_CJK_RE = re.compile(f"[{_CJK}]")
# In Chinese or Japanese text: one character, or a word or number in between.
_UNIT_RE = re.compile(rf"[{_CJK}]|(?:(?![{_CJK}])[^\W_])+(?:[.,:'’-](?:(?![{_CJK}])[^\W_])+)*")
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


def is_here() -> bool:
    """Whether the recognizer can be used without downloading anything."""
    if importlib.util.find_spec("faster_whisper") is None:
        return False
    from huggingface_hub import try_to_load_from_cache

    return isinstance(try_to_load_from_cache(MODEL_ID, "model.bin", revision=MODEL_REVISION), str)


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


def _piece_times(text: str, audio: np.ndarray, sr: int, language: str | None) -> list[tuple[int, int, float]]:
    """(first character, last + 1, start in seconds) of each piece Whisper
    cuts `text` in, taking for granted that it is what was said. Empty when it
    can't: too long, or a language Whisper doesn't have."""
    from faster_whisper.audio import pad_or_trim  # pyright: ignore[reportMissingImports] -- as in `_load`
    from faster_whisper.tokenizer import Tokenizer  # pyright: ignore[reportMissingImports] -- as in `_load`

    model = _load()
    lang = (language or "").split("-")[0].lower()
    if not lang or len(audio) / sr > MAX_FORCED_S:
        return []
    pieces = model.hf_tokenizer.encode(" " + text, add_special_tokens=False)
    if not pieces.ids or len(pieces.ids) > MAX_FORCED_TOKENS:
        return []
    tokenizer = Tokenizer(model.hf_tokenizer, True, task="transcribe", language=lang)
    with _run_lock:
        features = model.feature_extractor(_resample(audio, sr))
        frames = min(features.shape[-1], 3000)
        encoded = model.encode(pad_or_trim(features[:, :3000]))
        [found] = model.model.align(encoded, tokenizer.sot_sequence, [pieces.ids], frames, median_filter_width=7)
    starts: dict[int, float] = {}
    for piece, frame in found.alignments:
        starts.setdefault(piece, frame / model.tokens_per_second)
    return [(max(0, a - 1), max(0, b - 1), starts[i]) for i, (a, b) in enumerate(pieces.offsets) if i in starts]


def place_words(words: list[WordTiming], pieces: list[tuple[int, int, float]], duration: float) -> list[WordTiming]:
    """`words` at the times of the `pieces` they are made of. A word ends
    where its last letter does: the comma after it is the pause."""
    out: list[WordTiming] = []
    before = 0.0
    for w in words:
        sounds = [i for i, ch in enumerate(w.w) if ch.isalnum()]
        first, last = (sounds[0], sounds[-1] + 1) if sounds else (0, len(w.w))
        start = next((t for a, b, t in pieces if b > w.char_start + first), None)
        end = next((t for a, b, t in pieces if a >= w.char_start + last), None)
        s = min(max(before, duration if start is None else start + LATE_S), duration)
        e = min(max(s, duration if end is None else end + LATE_S), duration)
        out.append(w.model_copy(update={"s": round(s, 3), "e": round(e, 3)}))
        before = e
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
    found = match_words(text, rec, duration, language)
    if not rec:
        return found
    try:
        pieces = _piece_times(text, audio, sr, language)
    except Exception:  # noqa: BLE001 -- the times from what was heard still do
        logger.warning("couldn't time the text itself; using what was heard", exc_info=True)
        pieces = []
    return replace(found, words=place_words(found.words, pieces, duration)) if pieces else found


def _cut_words(text: str, language: str | None) -> list[str]:
    """Chinese or Japanese text as words; as characters without the package
    that knows them."""
    try:
        if (language or "").startswith("ja"):
            return [w.surface for w in _japanese()(text)]
        import jieba

        return jieba.lcut(text)
    except Exception:  # noqa: BLE001 -- timings per character still work
        logger.warning("no word list for %s; timing characters", language, exc_info=True)
        return list(text)


@lru_cache(maxsize=1)
def _japanese():
    import fugashi

    return fugashi.Tagger()  # pyright: ignore[reportAttributeAccessIssue] -- from its compiled part


def _split_heard(recognized: list[_Recognized]) -> list[_Recognized]:
    """What was heard, per character: each gets an even share of its word."""
    out = []
    for r in recognized:
        units = _UNIT_RE.findall(r.text)
        step = (r.end - r.start) / max(1, len(units))
        out += [_Recognized(u, r.start + i * step, r.start + (i + 1) * step) for i, u in enumerate(units)]
    return out


def _match_unspaced(text: str, recognized: list[_Recognized], duration: float, language: str | None) -> Alignment:
    units = [(m.group(0), m.start(), m.end()) for m in _UNIT_RE.finditer(text)]
    found, heard = _match(units, _split_heard(recognized), duration)
    # The word each character is in.
    word_of: list[int] = []
    for n, word in enumerate(_cut_words(text, language)):
        word_of += [n] * len(word)
    if len(word_of) != len(text):  # a tagger that drops spaces
        word_of = list(range(len(text)))
    words: list[WordTiming] = []
    heard_words: set[int] = set()
    last = None
    for i, t in enumerate(found.words):
        n = word_of[t.char_start]
        # A number the word list cut in two stays one word, so does "Alice's".
        if words and n == last and words[-1].char_end == t.char_start:
            w = words[-1]
            words[-1] = WordTiming(
                w=text[w.char_start : t.char_end], s=w.s, e=t.e, char_start=w.char_start, char_end=t.char_end
            )
        else:
            words.append(t)
        last = word_of[t.char_end - 1]
        if i in heard:
            heard_words.add(len(words) - 1)
    return replace(found, words=words, heard=len(heard_words), total=len(words))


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


def match_words(
    text: str, recognized: list[_Recognized], duration: float, language: str | None = None
) -> Alignment:
    """Pure part of `align`: pair `text`'s words with `recognized` words and
    time every word of `text`."""
    if (language or "").split("-")[0] in ("zh", "ja") and _CJK_RE.search(text):
        return _match_unspaced(text, recognized, duration, language)
    tokens = [(m.group(0), m.start(), m.end()) for m in _WORD_RE.finditer(text)]
    return _match(tokens, recognized, duration)[0]


def _match(
    tokens: list[tuple[str, int, int]], recognized: list[_Recognized], duration: float
) -> tuple[Alignment, set[int]]:
    """The alignment, and which of `tokens` were heard."""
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
    found = Alignment(
        words=words,
        heard=len(heard),
        total=total,
        complete=complete,
        transcript=" ".join(r.text for r in recognized),
    )
    return found, heard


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
