"""Text -> phonemes, and durations -> word timings, for Kokoro: the parts of
`kokoro.KPipeline` the engine uses, without the `kokoro` package, which
imports PyTorch at the top. Both runtimes (torch and ONNX) go through this.

Adapted from kokoro 0.9.4, kokoro/pipeline.py (Apache License 2.0,
https://github.com/hexgrad/kokoro). Changes: no model, voice or download
code; durations are numpy arrays; phoneme strings over the model's limit are
returned whole, for the engine to split, where KPipeline cut off the end.

misaki (the G2P itself) is imported when a `Frontend` is made, so the rest
is unit-tested without it.
"""

from __future__ import annotations

import logging
import re
from typing import Container, Iterator

import numpy as np

from common import spoken_words

from . import espeak_cli

logger = logging.getLogger("engine.kokoro.frontend")

# The model's phoneme context window: voice packs have one style row per
# phoneme count, up to this many.
MAX_PHONEMES = 510
# Characters per espeak call.
CHUNK_CHARS = 400

# lang code (a voice id's first letter) -> espeak-ng language. "a" (American)
# and "b" (British English) use misaki's own English G2P instead.
# "z" (Mandarin) and "j" (Japanese) have their own, in cjk.py.
ESPEAK_LANGUAGES = {"e": "es", "f": "fr-fr", "h": "hi", "i": "it", "p": "pt-br"}

# Where to break a too-long run of English tokens, best first.
_BREAKS = ("!.?…", ":;", ",—")
_CLOSERS = (")", "”")


def tokens_to_ps(tokens: list) -> str:
    return "".join(t.phonemes + (" " if t.whitespace else "") for t in tokens).strip()


def tokens_to_text(tokens: list) -> str:
    return "".join(t.text + t.whitespace for t in tokens).strip()


def _break_point(tokens: list, next_count: int) -> int:
    """How many of `tokens` to emit: up to the last sentence end, else the
    last colon/semicolon, else the last comma/dash, else all of them."""
    for marks in _BREAKS:
        z = next((i for i in range(len(tokens) - 1, -1, -1) if tokens[i].phonemes in set(marks)), None)
        if z is None:
            continue
        z += 1
        if z < len(tokens) and tokens[z].phonemes in _CLOSERS:
            z += 1
        if next_count - len(tokens_to_ps(tokens[:z])) <= MAX_PHONEMES:
            return z
    return len(tokens)


def en_tokenize(tokens: list) -> Iterator[tuple[str, str, list]]:
    """Group misaki's tokens into (text, phonemes, tokens) segments that fit
    the model. Sets a missing `phonemes` to ""."""
    tks: list = []
    pcount = 0
    for t in tokens:
        t.phonemes = "" if t.phonemes is None else t.phonemes
        next_ps = t.phonemes + (" " if t.whitespace else "")
        next_pcount = pcount + len(next_ps.rstrip())
        if next_pcount > MAX_PHONEMES:
            z = _break_point(tks, next_pcount)
            yield tokens_to_text(tks[:z]), tokens_to_ps(tks[:z]), tks[:z]
            tks = tks[z:]
            pcount = len(tokens_to_ps(tks))
            if not tks:
                next_ps = next_ps.lstrip()
        tks.append(t)
        pcount += len(next_ps)
    if tks:
        yield tokens_to_text(tks), tokens_to_ps(tks), tks


def split_text(text: str) -> list[str]:
    """Text in a language espeak-ng does -> pieces of about CHUNK_CHARS, at
    sentence ends. Newlines always split. A longer sentence stays whole."""
    out: list[str] = []
    for line in re.split(r"\n+", text.strip()):
        if not line.strip():
            continue
        parts = re.split(r"([.!?]+)", line)
        current = ""
        for i in range(0, len(parts), 2):
            sentence = "".join(parts[i : i + 2])  # with its punctuation
            if len(current) + len(sentence) <= CHUNK_CHARS:
                current += sentence
            else:
                if current:
                    out.append(current.strip())
                current = sentence
        if current:
            out.append(current.strip())
    return [c for c in out if c]


def join_timestamps(tokens: list, pred_dur: np.ndarray) -> None:
    """Set `start_ts`/`end_ts` (seconds) on each token from the model's
    per-phoneme frame counts (`pred_dur`, with a pad at both ends).

    A frame is 600 samples at 24 kHz, 1/40 s. Positions are counted in half
    frames, so a space's duration can be shared by the words around it.

    The sound is one frame (25 ms) ahead of the durations: measured on where
    it is quietest between two words, 15 to 30 ms before the middle of the
    space in each of the eight languages. KPipeline takes off three, which
    puts the end of a word inside its last sound."""
    half_frames_per_second = 80
    dur = [int(d) for d in pred_dur]
    if not tokens or len(dur) < 3:  # at least pad, phoneme, pad
        return
    left = right = 2 * max(0, dur[0] - 1)
    i = 1
    for t in tokens:
        if i >= len(dur) - 1:
            break
        if not t.phonemes:
            if t.whitespace:  # KPipeline skips one more here, and is off from there
                left = right + dur[i]
                right = left + dur[i]
                i += 1
            continue
        j = i + len(t.phonemes)
        if j >= len(dur):
            break
        t.start_ts = left / half_frames_per_second
        space = dur[j] if t.whitespace else 0
        left = right + 2 * sum(dur[i:j]) + space
        t.end_ts = left / half_frames_per_second
        right = left + space
        i = j + (1 if t.whitespace else 0)


class Frontend:
    """One language's G2P (misaki)."""

    def __init__(self, lang_code: str, english: Frontend | None = None, vocab: Container[str] | None = None) -> None:
        """`english` reads the Latin words in Chinese and Japanese text, and
        `vocab` is what the model has a sound for: anything else would shift
        their word timings."""
        # misaki is installed without its GPL `[en]` extra, so the stock
        # `misaki.espeak` can't load: use the espeak-ng program instead.
        espeak = espeak_cli.install()
        self.lang_code = lang_code
        self._vocab = vocab
        if lang_code in ("a", "b"):
            from misaki import en

            british = lang_code == "b"
            try:
                fallback = espeak.EspeakFallback(british=british)
            except Exception as exc:  # noqa: BLE001
                logger.warning("no espeak-ng: words missing from the dictionary will be skipped (%s)", exc)
                fallback = None
            self.g2p = en.G2P(trf=False, british=british, fallback=fallback, unk="")
        elif lang_code in ("z", "j"):
            from . import cjk

            def spoken(text: str) -> str:
                return tokens_to_ps(self._known(english.g2p(text)[1])) if english else ""

            self.g2p = (cjk.Chinese if lang_code == "z" else cjk.Japanese)(spoken)
        else:
            self.g2p = espeak.EspeakG2P(language=ESPEAK_LANGUAGES[lang_code])

    def _known(self, tokens: list) -> list:
        for t in tokens:
            t.phonemes = "".join(c for c in t.phonemes or "" if self._vocab is None or c in self._vocab)
        return tokens

    def segments(self, text: str) -> Iterator[tuple[str, str, list]]:
        """(text, phonemes, tokens) per model run. Phonemes can exceed MAX_PHONEMES (one
        very long word or sentence); the caller splits those."""
        if self.lang_code in ("a", "b"):
            _, tokens = self.g2p(text)
            yield from (s for s in en_tokenize(tokens) if s[1])
            return
        if self.lang_code in ("z", "j"):
            yield from (s for s in en_tokenize(self._known(self.g2p(text))) if s[1])
            return
        for chunk in split_text(text):
            phonemes, _ = self.g2p(chunk)
            if phonemes:
                # The model skips what it has no sound for, so the durations do.
                yield chunk, phonemes, self._known(spoken_words.tokens(chunk, phonemes, self._alone))

    def _alone(self, words: list[str]) -> list[str]:
        self.g2p.backend.prepare_words(words)
        return [self.g2p(w)[0] for w in words]
