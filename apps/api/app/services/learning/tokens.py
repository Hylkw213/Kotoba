"""A sentence's words, their base forms and readings.

- Chinese: jieba finds the words and pypinyin their reading, both with the
  dictionary when it is there. By itself jieba knows simplified text and
  guesses the rest ("學而", "故善"), and nobody can look up a guess.
- Japanese: MeCab with the small UniDic (fugashi) finds words, base forms and
  kana. Its units are smaller than what a learner calls a word, so the endings
  of a verb or adjective are joined to it ("食べ" + "まし" + "た"), and so are
  pieces that the dictionary has as one word ("ほし" + "ぶどう", raisins).
- Everything else is split on spaces and punctuation. The base form comes
  from simplemma's word lists ("hablaba" -> "hablar") for the languages it has,
  and for Turkish and Korean from the dictionary when it is there.

Where words begin and end can be corrected (`Splits`): a text the user joined
or split is read that way everywhere.
"""

from __future__ import annotations

import re
import threading
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from app.services.learning import dictionary, levels

# Part of the key of everything cached from this module: bump it when the
# words or base forms it gives change.
VERSION = 7

UNSPACED = {"zh", "ja"}
# Languages with a reading above the text.
WITH_READING = {"zh", "ja"}

_HAS_WORD = re.compile(r"[^\W\d_]")
# Letters and marks, with an apostrophe or hyphen only inside: "l'eau",
# "aujourd'hui", "rock-'n-roll". `\w` has no marks: the vowels of Hindi, Tamil
# and Thai, and the vowel signs of Arabic and Hebrew.
_MARKS = "".join(c for c in map(chr, range(0x300, 0x10000)) if unicodedata.category(c) in ("Mn", "Mc"))
_WORD = re.compile(rf"[^\W\d_](?:[\w{_MARKS}\u200c\u200d]|['’\-](?=[^\W\d_]))*")
# Little words glued to the next one by an apostrophe ("l'eau", "dell'uomo").
_ELIDED = {
    "fr": re.compile(r"^(?:[cdjlmnst]|qu|jusqu|lorsqu|puisqu|quoiqu)['’](?=\w)", re.I),
    "it": re.compile(r"^(?:l|un|d|c|s|m|t|v|n|dell|all|dall|nell|sull|coll|quell|quest|bell|sant|dov|com|cos)['’](?=\w)", re.I),
    "ca": re.compile(r"^(?:[dlmnst])['’](?=\w)", re.I),
}

_SIMPLEMMA = frozenset(
    "bg ca cs da de el en es et fi fr ga gl hi hu id is it la lt lv mk nl no pl pt ro ru sk sl sv sw tl tr uk".split()
)
_SIMPLEMMA_NAMES = {"no": "nb"}


@dataclass(frozen=True)
class Token:
    start: int
    end: int
    lemma: str
    reading: str | None = None
    # How hard it is ("N3", see levels.py), or NAME. Japanese only.
    mark: str | None = None


NAME = "name"

Splits = dict[str, list[str]]

_lock = threading.Lock()


@lru_cache(maxsize=1)
def _jieba(stamp: int) -> tuple[Any, bool]:
    """The splitter, and whether it may make up words. `stamp`: of the
    dictionary it is made from."""
    import logging

    import jieba

    jieba.setLogLevel(logging.WARNING)
    words = dictionary.segment_words()
    if not words:
        return dictionary.plain_jieba(), True
    tokenizer = jieba.Tokenizer()
    # What jieba makes of a dictionary file: the words, and every beginning
    # of a word with 0.
    tokenizer.FREQ = dict(words)
    for word in words:
        for n in range(1, len(word)):
            tokenizer.FREQ.setdefault(word[:n], 0)
    # Never less than jieba's own: with a small total, words fall apart.
    tokenizer.total = max(60_000_000, sum(words.values()))
    tokenizer.initialized = True
    return tokenizer, False


@lru_cache(maxsize=1)
def _mecab() -> Any:
    import fugashi

    return fugashi.Tagger()  # pyright: ignore[reportAttributeAccessIssue] -- a compiled module


# Words simplemma gives a base form that says something else to a learner
# ("nosotros" -> "yo", "sí" -> "él", "enkele" -> "enkel"): their own base.
_OWN_BASE = {
    "es": frozenset(
        "sí se lo le les me te nos os mí ti nosotros nosotras vosotros vosotras ella ellas ello ellos usted ustedes "
        "muy gracias parís lucía".split()
    ),
    "nl": frozenset(
        "enkele geloof god uw alle eerste laatste beter beste meer meest verder zitten vallen vragen vos a".split()
    ),
}
# Forms it takes for another verb's, or doesn't know.
_VERB_FORMS = {
    "es": {"visto": "ver", "vistos": "ver", "muera": "morir", "mueras": "morir", "mueran": "morir"},
}
# Spanish before 1959.
_OLD_SPANISH = {"fué": "fue", "fuí": "fui", "dió": "dio", "vió": "vio", "á": "a", "é": "e", "ó": "o", "ú": "u"}
# Dutch before 1947: "oogen", "zooals", "menschen", "visschen".
_OLD_DUTCH = [
    (re.compile(r"([aeo])\1(?=[b-df-hj-np-tv-z][aeiou])"), r"\1"),
    (re.compile(r"^zoo(?=[aeiou])"), "zo"),
    (re.compile(r"(?<=\w)s?sch(?=(?:en?|t|te|ten)?$)"), "s"),
    (re.compile(r"(?<=\w)s?sch(?=en?$)"), "ss"),
]


_ACUTE = dict(zip("aeiouáéíóú", "áéíóúaeiou"))


def _modern(word: str, language: str) -> str:
    """An old spelling, as free books often have, the way it is written now."""
    if language not in ("es", "nl"):
        return word
    import simplemma

    small = word.lower()
    if language == "es":
        if small in _OLD_SPANISH or simplemma.is_known(small, lang="es"):
            return _OLD_SPANISH.get(small, word)
        # Printed without its accent, or with one too many: "podia", "recluído".
        accents = [small[:i] + _ACUTE[c] + small[i + 1 :] for i, c in enumerate(small) if c in _ACUTE]
        # Before the academy settled it: "cojido", "lenguage", "esclamó".
        old = [w for a, b in (("j(?=[eiéí])", "g"), ("g(?=[eiéí])", "j"), ("^es(?=[^aeiouáéíóús])", "ex")) if (w := re.sub(a, b, small)) != small]
        return next((w for w in accents + old if simplemma.is_known(w, lang="es")), word)
    # Accents that only stress a word: "zóó", "vóór", "òf". Not "café".
    plain = "".join(c for c in unicodedata.normalize("NFD", small) if c not in "\u0300\u0301")
    if not plain:
        return word
    if plain != small and small != "één" and not simplemma.is_known(small, lang="nl"):
        small = {"zoo": "zo", "eene": "een", "eenen": "een"}.get(plain, plain)
        if small != plain or simplemma.is_known(small, lang="nl"):
            return small
    seen = [word.lower()]
    for old, new in _OLD_DUTCH:
        seen += [w for v in list(seen) if (w := old.sub(new, v)) not in seen]
    # Both can apply ("Engelsche" one, "geheele" the other); the last is the
    # most changed. Only a word that exists counts.
    return next((w for w in reversed(seen[1:]) if simplemma.is_known(w, lang="nl")), word)


def lemma(word: str, language: str) -> str:
    """The base form of a word on its own, in the case a dictionary has it."""
    if language in dictionary.BASE_FORMS and (base := dictionary.base_form(language, word)):
        return base
    base = _lemma(word, language)
    if language == "sw" and base == word.lower():  # not on simplemma's list
        return dictionary.base_form(language, word) or base
    return base


@lru_cache(maxsize=200_000)
def _lemma(word: str, language: str) -> str:
    word = unicodedata.normalize("NFC", word).replace("’", "'")
    word = dictionary.small(word, language) if language == "tr" else _modern(word, language)
    if word.lower() in _OWN_BASE.get(language, ()):
        return word.lower()
    if form := _VERB_FORMS.get(language, {}).get(word.lower()):
        return form
    if language not in _SIMPLEMMA:
        return word.lower()
    import simplemma

    code = _SIMPLEMMA_NAMES.get(language, language)
    # German nouns keep their capital; elsewhere one only means that the word
    # starts a sentence or is a name.
    if language == "de":
        return simplemma.lemmatize(word, lang=code)
    # Its Dutch list marks where a compound is joined: "hoofd_zaak".
    base = simplemma.lemmatize(word.lower(), lang=code).lower().replace("_", "")
    # "Rose's" is of Rose; "foto's" it knows.
    return _lemma(base[:-2], language) if language in ("en", "nl") and len(base) > 3 and base.endswith("'s") else base


def _hiragana(text: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in text)


def has_kanji(text: str) -> bool:
    return any("\u4e00" <= c <= "\u9fff" or "\u3400" <= c <= "\u4dbf" or c == "々" for c in text)


def pinyin(word: str, heard: str | None = None) -> str:
    """How a word is read: as the dictionary says. It has several readings
    for some; then the one pypinyin picks (`heard`: in its sentence)."""
    if heard is None:
        heard = "".join(_syllables(word))
    known = dictionary.readings(word)
    if not known:
        return heard
    if word == "子":  # "master" in a text, only a suffix inside a word
        return "zǐ"
    if word in ("东西", "東西"):  # "thing"; "east and west" is far rarer
        return "dōngxi"
    return next((r for r in known if dictionary.same_reading(r, heard)), known[0]).replace(" ", "")


def _syllables(text: str) -> list[str]:
    """One reading per character; other characters stand for themselves."""
    from pypinyin import Style, lazy_pinyin

    return lazy_pinyin(text, style=Style.TONE, errors=list)


def _chinese(text: str) -> list[Token]:
    out, at = [], 0
    splitter, guess = _jieba(dictionary.stamp("zh"))
    heard = _syllables(text)
    words: list[str] = []
    for word in splitter.cut(text, HMM=guess):
        # "The Master said" is a word, but 曾子曰 is "Zengzi said".
        if word == "子曰" and words and len(words[-1]) == 1 and has_kanji(words[-1]):
            words += [words.pop() + "子", "曰"] if splitter.FREQ.get(words[-1] + "子") else ["子", "曰"]
        else:
            words.append(word)
    for word in words:
        end = at + len(word)
        if _HAS_WORD.search(word):
            here = "".join(heard[at:end]) if len(heard) == len(text) else None
            out.append(Token(at, end, word, pinyin(word, here) if has_kanji(word) else None))
        at = end
    return out


def _japanese_mark(feature: Any, base: str, after_te: bool = False, after_number: bool = False) -> str | None:
    if feature.pos2 == "固有名詞":
        # MeCab takes the 王 (king) of 王さま for a surname.
        return (levels.level("ja", [base], _hiragana(feature.kanaBase or base)) if len(base) == 1 else None) or NAME
    # Endings, parts of words and numbers have no level of their own.
    if feature.pos1 in ("助詞", "助動詞", "接頭辞", "接尾辞") or feature.pos2 in ("数詞", "助動詞語幹"):
        return None
    if after_number and feature.pos3 == "助数詞可能":
        return None  # 五分
    if after_te and feature.pos1 == "動詞" and feature.pos2 == "非自立可能":
        return None  # 見ている: いる is an ending there, not "to be somewhere"
    # くせ is 癖 here, by MeCab ("アリス-外国": which of two written the same).
    meant = (feature.lemma or base).split("-")[0]
    read = _hiragana(feature.kanaBase or base)
    return (
        levels.level("ja", [base, meant] if has_kanji(base) else [meant, base], read)
        # Another form of it: 言える of 言う, おっきい of 大きい.
        or levels.level("ja", [meant], _hiragana(feature.lForm or read))
        # In kana, and MeCab doesn't say how else it is written.
        or (None if has_kanji(base + meant) else levels.level_by_reading("ja", read))
    )


# What a compound can be made of, and end with, by MeCab's kinds of words.
_PIECES = {"名詞", "接頭辞", "接尾辞", "形状詞", "代名詞"}
_COUNTERS = {"つ", "人", "月", "回", "度", "人目", "番目"}
_ASKING = {"どう", "いつ", "だれ", "誰", "なに", "何", "なん", "どこ", "どっ", "いくつ", "いく", "どれ", "なぜ"}
_MOST_PIECES = 4


@lru_cache(maxsize=50_000)
def _one_word(word: str, _stamp: int) -> tuple[bool, float, list[str]]:
    """Whether the Japanese dictionary has it, how common, and its readings."""
    entries = dictionary.ranked("ja", "en", word)
    return bool(entries), entries[0][0] if entries else 0.0, [r for _, r in entries if r]


def _compounds(text: str, found: list[Token], heads: list[Any], ended: list[bool]) -> list[Token]:
    """`found` with the pieces joined that are one word in the dictionary.
    `heads`: MeCab's features of each one's first unit; `ended`: whether
    endings were joined to it."""
    stamp = dictionary.stamp("ja")
    if not stamp:
        return found

    def joined(i: int, j: int) -> Token | None:
        parts, kinds = found[i : j + 1], heads[i : j + 1]
        if any(a.end != b.start for a, b in zip(parts, parts[1:])) or any(ended[i:j]):
            return None
        word = text[parts[0].start : parts[-1].end]
        first, last = kinds[0], kinds[-1]
        base = word
        if text[parts[0].start : parts[0].end] in _ASKING and j == i + 1 and last.pos1 in ("助詞", "動詞") and word != "どうし":
            # いつも, だれか, どうして: always, somebody, why.
            known, rank, _ = _one_word(word, stamp)
            if not known or rank < 0.5:
                return None
        elif last.pos1 == "動詞" and last.pos2 == "一般" and j == i + 1 and first.pos1 == "動詞" and first.cForm.startswith("連用形"):
            base = text[parts[0].start : parts[0].end] + parts[-1].lemma  # 引き + 返しました
            if not _one_word(base, stamp)[0]:
                return None
        else:
            if ended[j] or last.pos1 not in ("名詞", "接尾辞", "形状詞"):
                return None
            for k in kinds[:-1]:
                if k.pos1 not in _PIECES and not (k.pos1 == "動詞" and k.cForm.startswith("連用形")) and not (k.pos1 == "形容詞" and k.cForm.startswith("語幹")):
                    return None
            if first.pos1 == "接尾辞":
                return None
            # 三人 and 一つ, but 一分 is a minute as often as a tenth.
            if any(k.pos2 == "数詞" for k in kinds) and text[parts[-1].start : parts[-1].end] not in _COUNTERS:
                return None
            # Two letters of kana are too easily another word.
            if text[parts[-1].start : parts[-1].end] in ("さん", "ちゃん", "さま") and _one_word(word, stamp)[1] < 0 and not first.pos1 == "接頭辞":
                return None  # Mr Mouse, ねずみさん, is no geometric progression
            if len(word) < 3 and not has_kanji(word) or not _one_word(word, stamp)[0]:
                return None
        heard = "".join(p.reading or _hiragana(text[p.start : p.end]) for p in parts)
        # 三月 is さんがつ, not さん + つき; but 二度 can be にど, as it was split.
        readings = _one_word(base, stamp)[2] if base == word else []
        reading = heard if heard in readings or not readings else readings[0]
        marks = [p.mark for p in parts if p.mark and p.mark != NAME]
        mark = (levels.level("ja", [word], reading) if base == word else None) or min(marks, default=None)
        return Token(parts[0].start, parts[-1].end, base, reading if has_kanji(word) else None, mark)

    out: list[Token] = []
    i = 0
    while i < len(found):
        for j in range(min(len(found), i + _MOST_PIECES) - 1, i, -1):
            if one := joined(i, j):
                out.append(one)
                i = j + 1
                break
        else:
            out.append(found[i])
            i += 1
    return out


# How MeCab reads these is rare or formal: 私 is わたし before わたくし.
_USUAL_READINGS = {
    "私": "わたし", "日本": "にほん", "明日": "あした", "傍": "そば", "恰好": "かっこう", "空地": "あきち", "狡い": "ずるい",
}
# Words it takes for a name that is written the same (大分: だいぶ, and the
# city おおいた).
_NO_NAMES = {"大分": "だいぶ", "平生": "へいぜい", "真中": "まんなか", "容子": "ようす"}
_PLACE_AFTER_RE = re.compile(r"[県市駅港藩郡]|空港")


def _japanese(text: str) -> list[Token]:
    out: list[Token] = []
    heads: list[Any] = []
    ended: list[bool] = []
    at = 0
    joins = False  # whether an ending may be joined to the last token
    after_te = after_number = False
    for node in _mecab()(text):
        start = text.index(node.surface, at)
        at = start + len(node.surface)
        f = node.feature
        number, after_number = after_number, f.pos2 == "数詞"
        if f.pos1 in ("補助記号", "空白", "記号") or not _HAS_WORD.search(node.surface):
            joins = after_te = False
            continue
        te, after_te = after_te, f.pos2 == "接続助詞" and node.surface in ("て", "で")
        reading = _hiragana(f.kana or "") if has_kanji(node.surface) and f.kana else None
        reading = _USUAL_READINGS.get(node.surface, reading)
        no_name = _NO_NAMES.get(node.surface) if f.pos2 == "固有名詞" and not _PLACE_AFTER_RE.match(text, at) else None
        ending = f.pos1 == "助動詞" or (f.pos1 == "助詞" and f.pos2 == "接続助詞" and node.surface in ("て", "で", "ば"))
        if te and f.lemma == "です":  # どうしてですか: no form of する
            ending = False
        if ending and joins and out[-1].end == start:
            last = out[-1]
            grown = last.reading + _hiragana(f.kana or node.surface) if last.reading else None
            out[-1] = Token(last.start, at, last.lemma, grown, last.mark)
            ended[-1] = True
            continue
        base = f.orthBase or f.lemma or node.surface
        mark = levels.level("ja", [node.surface], no_name) if no_name else _japanese_mark(f, base, te, number)
        out.append(Token(start, at, base, no_name or reading, mark))
        heads.append(f)
        ended.append(False)
        joins = f.pos1 in ("動詞", "形容詞")
    return _compounds(text, out, heads, ended)


def _spaced(text: str, language: str) -> list[Token]:
    out = []
    elided = _ELIDED.get(language)
    for m in _WORD.finditer(text):
        start, end = m.span()
        while elided and (cut := elided.match(text[start:end])):
            out.append(Token(start, start + cut.end(), text[start : start + cut.end()].lower().replace("’", "'")))
            start += cut.end()
        word = text[start:end]
        name = language in _SIMPLEMMA and in_mid_sentence(text[:start], word, language) and _is_name(word, language)
        out.append(Token(start, end, word if name else lemma(word, language)))
    return out


def in_mid_sentence(before: str, word: str, language: str) -> bool:
    """A capital that isn't there because a sentence starts."""
    return language != "de" and word[:1].isupper() and not word.isupper() and re.search(r"[^\W\d_][,;]?\s+$", before) is not None


@lru_cache(maxsize=50_000)
def _is_name(word: str, language: str) -> bool:
    """Tomás, which is also "you take" without its capital."""
    import simplemma

    code = _SIMPLEMMA_NAMES.get(language, language)
    small = dictionary.small(word, language)
    return simplemma.lemmatize(word, lang=code) == word and simplemma.lemmatize(small, lang=code).lower() != small


_LATIN = re.compile(r"[A-Za-zÀ-ɏ]+")


def tokenize(text: str, language: str, splits: Splits | None = None) -> list[Token]:
    """The words of `text`, with offsets into it. Punctuation and numbers are
    left out."""
    if language in UNSPACED:
        with _lock:  # neither jieba's nor MeCab's objects are made for threads
            found = _chinese(text) if language == "zh" else _japanese(text)
        # English in between (a licence) is not of this language, and jieba
        # cuts it up: "United S ta tes".
        found = [t for t in found if not _LATIN.fullmatch(text[t.start : t.end])]
    else:
        found = _spaced(text, language)
    return _corrected(text, language, found, splits) if splits else found


def _corrected(text: str, language: str, found: list[Token], splits: Splits) -> list[Token]:
    """Reads the texts in `splits` the way the user said."""
    for whole in sorted(splits, key=len, reverse=True):
        at = text.find(whole)
        while at != -1:
            end = at + len(whole)
            touched = [t for t in found if t.start < end and t.end > at]
            # Only where it falls together with word ends: "上海" in "海上海风"
            # is not the city.
            if touched and touched[0].start == at and touched[-1].end == end:
                parts, start = [], at
                for part in splits[whole]:
                    if _HAS_WORD.search(part):
                        parts.append(Token(start, start + len(part), *_alone(part, language)))
                    start += len(part)
                i = found.index(touched[0])
                found = found[:i] + parts + found[i + len(touched) :]
            at = text.find(whole, end)
    return found


def _alone(word: str, language: str) -> tuple[str, str | None, str | None]:
    """Base form, reading and mark of a word without its sentence."""
    if language == "zh":
        return word, pinyin(word) if has_kanji(word) else None, None
    if language == "ja":
        with _lock:
            nodes = list(_mecab()(word))
        base = (nodes[0].feature.orthBase or word) if len(nodes) == 1 else word
        kana = "".join(_hiragana(n.feature.kana or n.surface) for n in nodes)
        # Joined by hand, it can be a word of the list: 女の子.
        mark = _japanese_mark(nodes[0].feature, base) if len(nodes) == 1 else levels.level("ja", [word], kana)
        return base, kana if has_kanji(word) else None, mark
    return lemma(word, language), None, None


# Forms neither the word lists nor the dictionary have.
_SPANISH_FORMS = {
    "del": ["de"], "al": ["a"],
    **{f: [f[:2] + "o"] if f[0] == "m" else [f[:3] + "o"] for f in
       ("mía", "míos", "mías", "tuya", "tuyos", "tuyas", "suya", "suyos", "suyas")},
}


def mark_in(before: str, word: str, after: str, language: str) -> str | None:
    """The level of a word (or that it is a name) in its sentence."""
    if language != "ja":
        return None
    for t in tokenize(before + word + after, language):
        if (t.start, t.end) == (len(before), len(before) + len(word)):
            return t.mark
    return _alone(word, language)[2]


def japanese_form(before: str, word: str, after: str) -> tuple[str | None, bool]:
    """The word in the writing that tells it from others that sound the
    same, judged by its sentence: くせ is 癖 (habit), not 救世 (salvation).
    And whether it is a particle or an ending there."""
    with _lock:
        at = 0
        text = before + word + after
        for node in _mecab()(text):
            start = text.index(node.surface, at)
            at = start + len(node.surface)
            if start == len(before):
                # "アリス-外国": which of two words written the same.
                form = (node.feature.lemma or "").split("-")[0]
                return form or None, node.feature.pos1 in ("助詞", "助動詞")
            if start > len(before):
                break
    return None, False


def helps_a_verb(before: str, word: str, after: str) -> bool:
    """みる in あけてみる: "to try" there, not "to see"."""
    with _lock:
        at, text, te = 0, before + word + after, False
        for node in _mecab()(text):
            start = text.index(node.surface, at)
            at = start + len(node.surface)
            f = node.feature
            if start >= len(before):
                return te and start == len(before) and f.pos1 == "動詞" and f.pos2 == "非自立可能"
            te = f.pos2 == "接続助詞" and node.surface in ("て", "で")
    return False


_ENDINGS = {
    "ない": "negative", "ぬ": "negative", "ます": "polite", "た": "past", "たい": "“want to”", "れる": "passive or “can”",
    "られる": "passive or “can”", "せる": "“make or let do”", "させる": "“make or let do”", "まい": "“probably not”",
    "たがる": "“wants to”", "です": "polite", "ば": "“if”",
}
_VERB_SHAPES = {"命令形": "command", "意志推量形": "“let's” or “will”", "仮定形": "“if”"}


def shape(before: str, word: str, after: str) -> str | None:
    """Which form of a Japanese verb or adjective this is, in words:
    "polite, past". None for a plain one and for other words."""
    out: list[str] = []
    with _lock:
        nodes = list(_mecab()(before + word + after))
        at, text = 0, before + word + after
        for i, node in enumerate(nodes):
            start = text.index(node.surface, at)
            at = start + len(node.surface)
            if start < len(before) or at > len(before) + len(word):
                continue
            f = node.feature
            if start == len(before):
                if f.pos1 not in ("動詞", "形容詞"):
                    return None
            elif f.pos1 == "助詞" and node.surface in ("て", "で"):
                follow = nodes[i + 1].feature if i + 1 < len(nodes) and at == len(before) + len(word) else None
                ongoing = follow is not None and follow.pos1 == "動詞" and (follow.orthBase or "") in ("いる", "居る")
                out.append("te-form, “is …ing” with いる" if ongoing else "te-form (“… and”)")
            elif found := _ENDINGS.get(f.orthBase or node.surface) or _ENDINGS.get(node.surface):
                out.append(found)
            if found := next((v for k, v in _VERB_SHAPES.items() if (f.cForm or "").startswith(k)), None):
                if found not in out and "“if”" not in out:
                    out.append(found)
    return ", ".join(dict.fromkeys(out)) or None


def candidates(surface: str, base: str, language: str) -> list[str]:
    """What to look up in a dictionary for a word, best first."""
    out = [base, surface]
    plain = surface.replace("’", "'")
    small_word = dictionary.small(plain, language)
    out += [plain, small_word, lemma(plain, language), lemma(small_word, language)]
    if language == "es":
        out += _SPANISH_FORMS.get(plain.lower(), [])
    if language == "nl" and (small := re.fullmatch(r"(.{3,}?)(?:[tpk]?je)s?", plain.lower())):
        out += [plain.lower().removesuffix("s"), small[1] + "t", small[1], small[1] + "k"]  # "gezichtjes"
    if language == "nl" and plain.lower().endswith("en"):  # "ouden", "hoogen"
        out += [lemma(plain.lower()[:-1], language)]
    if language not in UNSPACED:
        out.append(base.capitalize())  # German nouns at the start of a sentence
        if "-" in plain:
            out.append(plain.split("-")[-1])
    if "'" in plain:
        head, tail = plain.rsplit("'", 1)
        out.append(head if tail.lower() == "s" else tail)
    return [w for w in dict.fromkeys(out) if w]
