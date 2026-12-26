"""What a word means right here (#325): which word of the sentence's
translation says it, and which of the dictionary's meanings that is.

The model that matches editions (LaBSE) also puts a word and its translation
close together, in its sixth layer (Wang et al. 2023, arXiv 2301.12140). By
itself that is right about nine times in ten. A match the dictionary agrees
with is right nearly always, so only that one is `sure`. Without the model the
dictionary alone still finds a word that occurs once.
"""

from __future__ import annotations

import re
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from app.services.learning import assets, dictionary, tokens

LAYER_OUTPUT = "/encoder/layer.5/output/LayerNorm/Add_1_output_0"
MAX_TOKENS = 256
# The model takes some 600 MB: given back when nobody looked up a word for a while.
KEEP_S = 180.0
# The least the model must see in a match the dictionary confirms, and in one
# it doesn't.
AGREED, ALONE = 0.02, 0.9
# The characters on either side that say whether a word is only grammar.
NEARBY = 60

_LITTLE = {
    "en": "a an the of to in on at and or but is was were be been am are he she it they him her his hers its their theirs them i you your "
    "my me we us our that this these those as so for from with by had have has not no will would could can do does did than then there which",
    "nl": "de het een van te in op aan en of maar is was waren zijn ben bent hij zij ze het hem haar hun hen ik je jij jou jouw mijn wij we ons "
    "onze dat dit die deze als zo voor met door had heeft hebben niet geen zal zou kan doet dan er om",
    "de": "der die das den dem des ein eine einen einem einer eines von zu in im an am auf und oder aber ist war waren sein er sie es ihm ihn "
    "ihr ich du mir mich dich wir uns dass als so für mit durch hat hatte haben nicht kein wird würde kann dann",
    "fr": "le la les l' un une des du de d' à au aux en et ou mais est était être il elle ils elles lui je j' tu me te se s' nous vous que qu' "
    "qui ce cet cette ces son sa ses mon ma pour avec par a avait avoir ne n' pas y",
    "es": "el la los las un una unos unas de del a al en y o pero es era fue ser él ella ellos lo le les se me te yo nos que su sus mi tu por "
    "para con ha había haber no este esta ese esa como á ó é",
    "zh": "的 了 着 过 過 吗 嗎 呢 吧 啊 地 得 之 也 者 矣 乎 焉 而 其 以 于 於 则 則 所 夫 哉 是 在 把 被 就 才",
}
_STOP = {k: frozenset(v.split()) for k, v in _LITTLE.items()}


# Say nothing as one word of several: "out" of "to sound out", "one" of "one
# and the same".
_LOOSE = frozenset(
    "up down out off away over back about along around through across apart together forth one oneself someone somebody something thing "
    "op af uit weg door iets iemand auf ab aus weg etwas jemand algo alguien uno".split()
)


def _little(word: str, language: str) -> bool:
    return word in _STOP[language] if language in _STOP else len(word) < 2


def _grammar(before: str, word: str, after: str, language: str) -> bool:
    """A word that only holds the sentence together: a translation has
    nothing for it, and whatever is found is chance."""
    if language == "ja":
        return tokens.japanese_form(before, word, after)[1] or tokens.helps_a_verb(before, word, after)
    return language in _STOP and word.lower() in _STOP[language]


# -- the model ------------------------------------------------------------------


def _with_output(model: bytes, name: str) -> bytes:
    """The ONNX model with one more output. A protobuf message with another
    one appended is the two merged, so this is `graph { output { name, type:
    float } }` behind it."""

    def field(number: int, body: bytes) -> bytes:
        size, n = b"", len(body)
        while n > 127:
            size, n = size + bytes([n & 127 | 128]), n >> 7
        return bytes([number << 3 | 2]) + size + bytes([n]) + body

    float_tensor = field(2, field(1, b"\x08\x01"))  # ValueInfo.type.tensor_type.elem_type = FLOAT
    return model + field(7, field(12, field(1, name.encode()) + float_tensor))


class _Matcher:
    def __init__(self, folder: Path) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        model = _with_output((folder / "onnx" / "model_quantized.onnx").read_bytes(), LAYER_OUTPUT)
        self._session = ort.InferenceSession(model, options, providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self._session.get_inputs()}
        self._tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self._tokenizer.enable_truncation(MAX_TOKENS)

    def _read(self, text: str) -> tuple[np.ndarray, list[tuple[int, int]]]:
        e = self._tokenizer.encode(text)
        ids = np.array([e.ids], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": np.ones_like(ids), "token_type_ids": np.zeros_like(ids)}
        hidden = np.asarray(self._session.run([LAYER_OUTPUT], {k: v for k, v in feed.items() if k in self._inputs})[0])[0]
        real = [i for i, (a, b) in enumerate(e.offsets) if b > a]
        return hidden[real], [e.offsets[i] for i in real]

    def pairs(self, a: str, b: str) -> tuple[np.ndarray, list[tuple[int, int]], list[tuple[int, int]]]:
        """How likely each piece of `a` and each of `b` say the same."""
        x, at_x = self._read(a)
        y, at_y = self._read(b)
        near = x @ y.T

        def share(axis: int) -> np.ndarray:
            e = np.exp(near - near.max(axis, keepdims=True))
            return e / e.sum(axis, keepdims=True)

        return np.sqrt(share(0) * share(1)), at_x, at_y


_lock = threading.Lock()
_held: _Matcher | None = None
_letting_go: threading.Timer | None = None


def _drop() -> None:
    global _held
    with _lock:
        _held = None


@lru_cache(maxsize=64)
def _model_pairs(a: str, b: str) -> tuple[np.ndarray, list[tuple[int, int]], list[tuple[int, int]]]:
    global _held, _letting_go
    with _lock:
        if _held is None:
            _held = _Matcher(assets.folder(assets.MATCHER))
        if _letting_go is not None:
            _letting_go.cancel()
        _letting_go = threading.Timer(KEEP_S, _drop)
        _letting_go.daemon = True
        _letting_go.start()
        return _held.pairs(a, b)


def _pairs(a: str, b: str) -> tuple[np.ndarray, list[tuple[int, int]], list[tuple[int, int]]] | None:
    return _model_pairs(a, b) if assets.is_downloaded(assets.MATCHER) else None


# -- the word -------------------------------------------------------------------


def _related(a: str, b: str) -> bool:
    """executioner and execution."""
    k = min(len(a), len(b))
    if a != b and max(a, b, key=len).endswith("teen"):
        return False  # eight and eighteen
    return a == b or (k >= 5 and a[: max(5, k - 2)] == b[: max(5, k - 2)])


@lru_cache(maxsize=20_000)
def _said(meaning: str, language: str) -> list[set[str]]:
    """The words of each of a meaning's glosses ("to open (a door); to unlock")."""
    out = []
    for gloss in re.split(r"[;,]", re.sub(r"\([^)]*\)", "", meaning)):
        words = {w for t in tokens.tokenize(gloss, language) for w in (t.lemma.lower(), gloss[t.start : t.end].lower())}
        out.append({w for w in words if not _little(w, language)})
    return out


class _Translation:
    """A sentence's translation, read once for all the words of the sentence."""

    def __init__(self, sentence: str, translation: str, into: str) -> None:
        self.words = tokens.tokenize(translation, into)
        self.forms = [{w.lemma.lower(), translation[w.start : w.end].lower()} for w in self.words]
        # What only holds the translation together is never the answer.
        self.told = [j for j, forms in enumerate(self.forms) if not any(_little(f, into) for f in forms)]
        self.pairs = _pairs(sentence, translation) if self.words else None
        at_y = self.pairs[2] if self.pairs is not None else []
        self.pieces = [[k for k, (a, b) in enumerate(at_y) if a < w.end and b > w.start] for w in self.words]
        # How well each is said by anything in the sentence.
        self.most = [self.pairs[0][:, at].max() if self.pairs is not None and len(self.pairs[1]) and at else 0.0 for at in self.pieces]


def find(
    sentence: str, start: int, end: int, language: str, translation: str, into: str, meanings: list[str], explained_in: str,
    also: list[str] | None = None, read: _Translation | None = None,
) -> dict[str, Any] | None:
    """`sentence[start:end]` (of `language`) in `translation` (of language
    `into`): its place there, whether that is sure, and which of `meanings` it
    is. None when nothing in it is likely to be the word. `also`: meanings in
    the translation's language, when `meanings` are in another one."""
    read = read or _Translation(sentence, translation, into)
    words = read.words
    if not words:
        return None
    same = explained_in == into
    says = [_said(m, into) for m in (meanings if same else also or [])]
    pairs = read.pairs
    mine = np.array([a < end and b > start for a, b in pairs[1]]) if pairs is not None else None
    if mine is not None and not mine.any():
        return None  # past what the model reads
    if _grammar(sentence[max(0, start - NEARBY) : start], sentence[start:end], sentence[end : end + NEARBY], language):
        return None
    score = np.zeros(len(words))
    best = np.zeros(len(words), dtype=bool)
    if pairs is not None:
        most = pairs[0][mine].max(axis=0)
        for j, theirs in enumerate(read.pieces):
            if theirs:
                score[j] = most[theirs].max()
                # Not when it says another word of the sentence better.
                best[j] = score[j] >= read.most[j]

    found: list[tuple[float, float, int, int]] = []  # score, how well the meaning fits, word, meaning
    for j in read.told:
        forms = read.forms[j]
        if pairs is not None and score[j] < AGREED:
            continue
        for m, glosses in enumerate(says):
            for g, gloss in enumerate(glosses):
                if len(gloss) > 1 and forms & _LOOSE:
                    continue
                exact = bool(forms & gloss)
                if exact or any(_related(f, x) for f in forms for x in gloss):
                    # Rather a gloss that is just this word, and an early one.
                    fits = (1.0 if exact else 0.5) / len(gloss) - 0.05 * g - 0.02 * m
                    found.append((float(score[j]), fits, j, m))
    if pairs is None and len({f[2] for f in found}) > 1:
        found = []
    if found:
        top = max(f[0] for f in found)
        _, _, j, m = max((f for f in found if f[0] == top), key=lambda f: f[1])
        return {"start": words[j].start, "end": words[j].end, "sure": True, "meaning": m if same else None}
    j = int(score.argmax())
    if score[j] >= ALONE and best[j] and not _little(translation[words[j].start : words[j].end].lower(), into):
        return {"start": words[j].start, "end": words[j].end, "sure": False, "meaning": None}
    return None


def meanings_in(into: str, language: str, written: str, base: str) -> list[str]:
    """What the dictionary into `into` says a word is; empty without one."""
    entries = dictionary.look_up(language, into, tokens.candidates(written, base, language), written=written)
    return [m for e in entries for m in e["meanings"]]


def match_all(sentences: list[str], language: str, translation: str, into: str, splits: tokens.Splits | None = None) -> list[list[list[int]]]:
    """For each sentence, its words that `translation` (of all of them
    together) has: [start, start and end there, 1 when that is sure]."""
    between = "" if language in tokens.UNSPACED else " "
    whole = between.join(sentences)
    read = _Translation(whole, translation, into)
    out, at = [], 0
    for sentence in sentences:
        found = []
        for t in tokens.tokenize(sentence, language, splits):
            meanings = meanings_in(into, language, sentence[t.start : t.end], t.lemma)
            if m := find(whole, at + t.start, at + t.end, language, translation, into, meanings, into, read=read):
                found.append([t.start, m["start"], m["end"], int(m["sure"])])
        out.append(found)
        at += len(sentence) + len(between)
    return out
