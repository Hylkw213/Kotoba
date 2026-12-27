"""Chinese and Japanese G2P for Kokoro, with one token per word.

misaki's own `zh.ZHG2P` and `cutlet.Cutlet` (the ones Kokoro v1.0 was trained
with) return a phoneme string only. Here their parts are called word by word,
so the engine gets tokens as it does for English: native word timings, and
long text cut at a sentence end. The phonemes are the same as misaki's, but
for words in Latin letters (they go through the English G2P, where misaki
hands the model the letters themselves) and Japanese brackets (misaki's « is
no sound the model knows).

`place` finds each word's text in the source: numbers are spelled out and
characters normalized before the words are cut.
"""

from __future__ import annotations

import re
import tempfile
import unicodedata
from dataclasses import dataclass
from typing import Callable

# (what it says in, phonemes) of one word, punctuation mark or space.
Word = tuple[str, str]
English = Callable[[str], str]

_LATIN = re.compile(r"[A-Za-z][A-Za-z'’ .-]*[A-Za-z]|[A-Za-z]")
_HAN = re.compile(r"[\u4e00-\u9fff]+")
# How far ahead of the last word a word is looked for in the source.
_REACH = 24


@dataclass
class Token:
    """What the engine reads of misaki's `MToken`."""

    text: str
    phonemes: str
    whitespace: str = " "
    start_ts: float | None = None
    end_ts: float | None = None


def place(words: list[Word], text: str) -> list[Token]:
    """A token for each word, its `text` as it stands in `text`. Words that
    aren't there (a number spelled out) become one token together, for what
    stands between their neighbours."""
    out: list[Token] = []
    cursor = 0
    lost: list[str] = []

    def flush(until: int) -> None:
        if lost:
            out.append(Token(text[cursor:until].strip(), " ".join(lost)))
            lost.clear()

    for surface, phonemes in words:
        if not surface.strip():
            continue
        at = text.find(surface, cursor, cursor + _REACH + len(surface))
        # Something in between that no word stood for: it is this one.
        if at == -1 or (not lost and re.search(r"\w", text[cursor:at])):
            if phonemes:
                lost.append(phonemes)
            continue
        flush(at)
        out.append(Token(text[at : at + len(surface)], phonemes))
        cursor = at + len(surface)
    flush(len(text))
    return out


_OPENING = frozenset("“(")
_CLOSING = frozenset(".,!?:;”)…")


def _space(tokens: list[Token]) -> list[Token]:
    """No space before a closing mark or after an opening one."""
    for a, b in zip(tokens, tokens[1:]):
        if (b.phonemes and b.phonemes[0] in _CLOSING) or (a.phonemes and a.phonemes[-1] in _OPENING):
            a.whitespace = ""
        if not a.phonemes:
            a.whitespace = ""
    return tokens


class Chinese:
    def __init__(self, english: English) -> None:
        import cn2an
        import jieba
        from misaki.zh import ZHG2P

        # jieba keeps its word list in a file it trusts, in the temp folder
        # everyone on the computer can write to: here in one of our own.
        with tempfile.TemporaryDirectory(prefix="kotoba-jieba-") as own:
            jieba.dt.tmp_dir = own
            jieba.dt.initialize()
        self._numbers = lambda text: cn2an.transform(text, "an2cn")
        self._cut = lambda text: jieba.lcut(text, cut_all=False)
        self._ipa = lambda word: ZHG2P.word2ipa(word).replace(chr(815), "")
        self._mark = lambda mark: ZHG2P.map_punctuation(mark).strip()
        self._english = english

    def __call__(self, text: str) -> list[Token]:
        try:
            spoken = self._numbers(text)
        except ValueError:  # a number cn2an can't read: "007"
            spoken = text
        words: list[Word] = []
        for piece in re.findall(rf"{_HAN.pattern}|{_LATIN.pattern}|\S", spoken):
            if _HAN.fullmatch(piece):
                words += [(w, self._ipa(w)) for w in self._cut(piece)]
            elif _LATIN.fullmatch(piece):
                words.append((piece, self._english(piece)))
            elif (digit := unicodedata.digit(piece, None)) is not None:  # "²" and "①", too
                words.append((piece, self._ipa("零一二三四五六七八九"[digit])))
            else:
                words.append((piece, "" if piece.isalnum() else self._mark(piece)))
        return _space(place(words, text))


class Japanese:
    def __init__(self, english: English) -> None:
        import jaconv
        from misaki import cutlet

        self._cutlet = cutlet.Cutlet()
        self._words = cutlet.JA_WORDS
        self._word = cutlet.Word
        self._kana = jaconv.kata2hira
        self._english = english

    def __call__(self, text: str) -> list[Token]:
        words: list[Word] = []
        normal = self._cutlet._normalize_text(text)
        for piece in re.findall(rf"{_LATIN.pattern}|(?:(?![A-Za-z]).)+", normal, re.DOTALL):
            words += [(piece, self._english(piece))] if _LATIN.fullmatch(piece) else self._japanese(piece)
        tokens = _space(place(words, text))
        for a, b in zip(tokens, tokens[1:]):
            # A glottal stop belongs to the sound next to it, also across words.
            if (a.phonemes.endswith("ʔ") and b.phonemes[:1] not in ('"', "(", "“")) or (
                b.phonemes.startswith("ʔ") and a.phonemes[-1:] not in tuple('!",.:;?)—…”')
            ):
                a.whitespace = ""
        return tokens

    def _japanese(self, text: str) -> list[Word]:
        """As `Cutlet.__call__` and the first half of `_romaji_tokens`."""
        nodes = [
            self._word(
                w.surface,
                self._kana(w.feature.pron or w.feature.kana or w.surface),
                6 if w.char_type == 7 or not w.is_unk else w.char_type,
            )
            for w in self._cutlet.tagger(text)
        ]
        out: list[Word] = []
        i = 0
        while i < len(nodes):
            # The longest run of one kind of character that is one word.
            z = next((z for z in range(i + 1, len(nodes)) if nodes[z].char_type != nodes[i].char_type), len(nodes))
            j = next((j for j in range(z, i, -1) if "".join(w.surface for w in nodes[i:j]) in self._words), i + 1)
            word = self._word("".join(w.surface for w in nodes[i:j]), "".join(w.hira for w in nodes[i:j]), nodes[i].char_type)
            sound = self._cutlet._romaji_word(word).replace("っ", "").strip()
            out.append((word.surface, sound))
            i = j
        return out
