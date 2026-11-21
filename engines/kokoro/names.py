"""Proper-name pronunciations for Kokoro's English G2P (offline).

misaki's gold/silver lexicons know ~170k words but few proper names; for
the rest it either strips a suffix and pronounces the stem ("Abbas" ->
"Abba"+s) or asks espeak. This layer adds the CMU Pronouncing Dictionary
(BSD-2, `data/cmudict.dict`, licence in `data/CMUDICT-LICENSE`; first
pronunciation of every alphabetic entry) for tokens that are

  * tagged NNP/NNPS by spaCy,
  * written capitalised (Abbas / Abbas's / ABBAS is left to misaki), and
  * NOT an exact misaki gold/silver entry (before any stemming).

Anything else falls through to misaki unchanged. `install(g2p)` wraps
`g2p.lexicon` in place; MToken timings are untouched because only the
phoneme string for a token changes. Pure Python, no GPL code, no torch.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).parent / "data" / "cmudict.dict"

_VOWELS = {
    "AA": "ɑ", "AE": "æ", "AH": "ʌ", "AO": "ɔ", "AW": "W", "AY": "I",
    "EH": "ɛ", "ER": "ɜɹ", "EY": "A", "IH": "ɪ", "IY": "i", "OW": "O",
    "OY": "Y", "UH": "ʊ", "UW": "u",
}
_CONS = {
    "B": "b", "CH": "ʧ", "D": "d", "DH": "ð", "F": "f", "G": "ɡ", "HH": "h",
    "JH": "ʤ", "K": "k", "L": "l", "M": "m", "N": "n", "NG": "ŋ", "P": "p",
    "R": "ɹ", "S": "s", "SH": "ʃ", "T": "t", "TH": "θ", "V": "v", "W": "w",
    "Y": "j", "Z": "z", "ZH": "ʒ",
}


def arpabet_to_misaki(arpa: str) -> str | None:
    """CMUdict pronunciation ("AH0 B AA1 S") -> misaki US phonemes.

    Stress marks go right before their vowel, like misaki's lexicon
    (ˈ primary, ˌ secondary, none for unstressed). Returns None on a
    symbol it doesn't know."""
    out: list[str] = []
    for sym in arpa.split():
        stress = ""
        if sym[-1].isdigit():
            stress = sym[-1]
            sym = sym[:-1]
        if sym in _CONS:
            out.append(_CONS[sym])
        elif sym in _VOWELS:
            mark = "ˈ" if stress == "1" else "ˌ" if stress == "2" else ""
            if sym == "AH":
                v = "ʌ" if stress in ("1", "2") else "ə"
            elif sym == "ER":
                v = "ɜɹ" if stress in ("1", "2") else "əɹ"
            else:
                v = _VOWELS[sym]
            out.append(mark + v)
        else:
            return None
    ps = "".join(out)
    # American flapping, as in misaki's lexicon: t between a vowel (or r)
    # and an unstressed vowel -> ɾ ("water", "city"), unless stressed after.
    return _FLAP.sub(r"\1ɾ", ps)


_FLAP = re.compile(r"([AIOWYæɑɔəɛɜɪʊʌiuɹ])t(?=[AIOWYæɑɔəɛɜɪʊʌiu])")


@lru_cache(maxsize=1)
def _load() -> dict[str, str]:
    d: dict[str, str] = {}
    with DATA.open(encoding="utf-8") as f:
        for line in f:
            w, _, p = line.rstrip("\n").partition(" ")
            if w and p:
                d[w] = p
    # CMUdict spells some initialisms letter by letter ("abd" = "A B D"):
    # fine for "ABD", wrong for a name written "Abd". Drop those.
    letters = {c: d.get(c) for c in "abcdefghijklmnopqrstuvwxyz"}
    if all(letters.values()):
        for w in [w for w in d if 2 <= len(w) <= 5]:
            if " ".join(letters[c] for c in w) == d[w]:
                del d[w]
    return d


def cmu_phonemes(word: str) -> str | None:
    """Misaki phonemes for `word` (any case) from CMUdict, or None."""
    arpa = _load().get(word.lower())
    return arpabet_to_misaki(arpa) if arpa else None


def _suffix_s(ps: str) -> str:
    last = ps[-1]
    if last in "ptkfθ":
        return ps + "s"
    if last in "szʃʒʧʤ":
        return ps + "ᵻz"
    return ps + "z"


# --- names with non-English letters (Erdoğan, Atatürk, Wałęsa, Dvořák) ------
#
# 1. fold the diacritics and look the ASCII spelling up in CMUdict;
# 2. else, if a letter identifies the language, run espeak-ng (a separate
#    process, see espeak_cli) in that language's voice and map its IPA onto
#    misaki's US phoneme inventory;
# 3. else (ü ö é ... could be anything) return None; NamesLexicon then lets
#    misaki handle the diacritic-folded spelling (misaki, then espeak en).

_FOLD_EXTRA = {
    "ı": "i", "ğ": "g", "Ğ": "G", "İ": "I", "ø": "o", "Ø": "O", "æ": "ae",
    "Æ": "Ae", "ł": "l", "Ł": "L", "ß": "ss", "đ": "d", "Đ": "D", "œ": "oe",
    "Œ": "Oe", "ð": "d", "Ð": "D", "þ": "th", "Þ": "Th",
}


def fold(word: str) -> str:
    """ASCII-fold a word: NFKD without combining marks, plus the letters
    that don't decompose (ı ğ ø æ ł ß ...)."""
    s = "".join(_FOLD_EXTRA.get(c, c) for c in word)
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


# Letters that pin a language down -> espeak-ng voice.
_LANG_LETTERS = {
    "tr": "ğışİ", "pl": "łżśźćńęą", "cs": "řěů", "hu": "őű", "es": "ñ",
    "pt": "ãõ", "nb": "øå", "ro": "șțăâî", "is": "ðþ",
}
_LETTER_LANG = {c: lang for lang, cs in _LANG_LETTERS.items() for c in cs + cs.upper()}
# ş/ţ with a cedilla instead of a comma below are the same Romanian/Turkish
# letters; a bare 'ş' means Turkish above.
_LETTER_LANG.update({"ț": "ro", "ș": "ro", "Ț": "ro", "Ș": "ro"})


def language_of(word: str) -> str | None:
    for c in word:
        lang = _LETTER_LANG.get(c)
        if lang:
            return lang
    return None


# espeak IPA -> misaki US phonemes. Applied in order (longest first within
# a group); misaki's own E2M table (espeak_cli.load_misaki_espeak) is not
# reused verbatim because it is tuned for *English* espeak output (e.g.
# e -> A, o -> ɔ, no handling of ø/y/ɲ), but these rules include its
# entries. Choices made by ear:
#   ø œ -> ɜ   (Bjørn ~ "byurn", the English vowel nearest to a rounded e)
#   y ʏ -> u   (ü: "Atatürk" if ever reached this way ~ "ootoo-")
#   ç x -> h / k   (x as in ach -> k, like misaki; palatal ç -> h)
#   ɣ -> ɡ     (Spanish allophone: Aguirre); Turkish ğ gives no phone at all
_IPA_RULES: tuple[tuple[str, str], ...] = (
    ("a^ɪ", "I"), ("a^ʊ", "W"), ("e^ɪ", "A"), ("o^ʊ", "O"), ("ɔ^ɪ", "Y"),
    ("t^ʃ", "ʧ"), ("d^ʒ", "ʤ"), ("t^s", "ts"), ("d^z", "dz"), ("^", ""),
    ("ɛ̃", "ɛ"), ("ɑ̃", "ɑ"), ("̃", ""),
    ("oː", "O"), ("eː", "A"), ("iː", "i"), ("uː", "u"), ("aː", "ɑ"), ("ɑː", "ɑ"),
    ("øː", "ɜ"), ("yː", "u"), ("ɛː", "ɛ"), ("ɔː", "ɔ"), ("ɜː", "ɜɹ"),
    ("ɲ", "nj"), ("ʎ", "lj"), ("ɚ", "əɹ"),
    ("r̝", "ɹ"), ("ɹ", "ɹ"), ("ɾ", "ɹ"), ("r", "ɹ"), ("ɽ", "ɹ"), ("ʁ", "ɹ"), ("ɻ", "ɹ"),
    ("ø", "ɜ"), ("œ", "ɜ"), ("y", "u"), ("ʏ", "u"), ("ɯ", "ə"), ("ɨ", "ɪ"), ("ɐ", "ə"),
    ("a", "ɑ"), ("e", "ɛ"), ("o", "O"), ("ɒ", "ɑ"), ("ɤ", "ə"),
    ("x", "k"), ("χ", "k"), ("ç", "h"), ("ɣ", "ɡ"), ("g", "ɡ"), ("β", "b"),
    ("ʂ", "ʃ"), ("ɕ", "ʃ"), ("ʑ", "ʒ"), ("ʐ", "ʒ"), ("ɫ", "l"), ("ɭ", "l"),
    ("ɟ", "ʤ"), ("c", "ʧ"), ("ʝ", "j"), ("ɬ", "l"), ("ʋ", "v"),
    ("ʰ", ""), ("ʲ", ""), ("ʼ", ""), ("ː", ""), ("ˑ", ""), ("ʔ", ""), ("͡", ""),
    ("̩", ""), ("̯", ""), ("̥", ""), ("̝", ""), ("̞", ""), ("̪", ""), ("̺", ""), (".", ""),
    (" ", ""), ("-", ""), ("_", ""),
)
_ALLOWED = set("AIOWYabdefhijklmnpstuvwzæðŋɑɔəɛɜɡɪɹʃʊʌʒʤʧθˈˌ")
_MV = set("AIOWYæɑɔəɛɜɪʊʌiu")


def espeak_ipa_to_misaki(ipa: str) -> str | None:
    """espeak-ng IPA (tie '^', stress before the syllable's onset) -> misaki
    US phonemes with stress marks placed before the vowel, as misaki does.
    None if a phone has no mapping. A primary stress on the last syllable of
    a 3+ syllable word moves to the first (Er-do-AN -> ER-doh-ahn: how
    English speakers say these names)."""
    ps = ipa.strip()
    for old, new in _IPA_RULES:
        ps = ps.replace(old, new)
    if not ps or any(c not in _ALLOWED for c in ps):
        return None
    # stress mark -> directly before the next vowel
    out: list[str] = []
    pending = ""
    for c in ps:
        if c in "ˈˌ":
            pending = c
        elif c in _MV:
            out.append(pending + c)
            pending = ""
        else:
            out.append(c)
    s = "".join(out)
    vowels = re.findall(r"[ˈˌ]?[AIOWYæɑɔəɛɜɪʊʌiu]", s)
    if len(vowels) >= 3 and vowels[-1].startswith("ˈ") and not any(v.startswith("ˈ") for v in vowels[:-1]):
        s = s.replace("ˈ", "", 1)
        m = re.search(r"[AIOWYæɑɔəɛɜɪʊʌiu]", s)
        s = s[: m.start()] + "ˈ" + s[m.start() :]
    if "ˈ" not in s and not any(c in "ˌ" for c in s):
        m = re.search(r"[AIOWYæɑɔəɛɜɪʊʌiu]", s)
        if m:
            s = s[: m.start()] + "ˈ" + s[m.start() :]
    return s


@lru_cache(maxsize=4096)
def espeak_phonemes(word: str, lang: str) -> str | None:
    try:
        from . import espeak_cli
    except ImportError:  # imported as a top-level module (tests, scripts)
        import espeak_cli

    raw = espeak_cli.phonemize_word(word, lang)
    return espeak_ipa_to_misaki(raw) if raw else None


@lru_cache(maxsize=4096)
def foreign_name_phonemes(word: str) -> str | None:
    """Misaki phonemes for a capitalised word with non-ASCII letters, or
    None (leave it to misaki, which sees the folded spelling)."""
    folded = fold(word)
    ps = cmu_phonemes(folded)
    if ps is not None:
        return ps
    lang = language_of(word)
    if lang is None:
        return None
    return espeak_phonemes(word, lang)


_NNP_TAGS = ("NNP", "NNPS")
_WORD = re.compile(r"^[A-Z][a-z]+$")


def _is_foreign(word: str) -> bool:
    """Capitalised, all letters (rest lower-case), at least one non-ASCII."""
    return (
        len(word) > 1
        and not word.isascii()
        and word[0].isupper()
        and word.isalpha()
        and word[1:].islower()
    )


def name_phonemes(word: str, tag: str | None, golds, silvers) -> str | None:
    """The names-layer decision for one token text (pure function).

    `word` is the token text with curly apostrophes already straightened.
    Returns misaki phonemes, or None to leave the token to misaki."""
    if tag not in _NNP_TAGS:
        return None
    base, poss = word, False
    if base[-2:] in ("'s", "'S"):
        base, poss = base[:-2], True
    elif base.endswith("s'") and len(base) > 3:
        base = base[:-1]  # "Abbas'": possessive, no extra syllable
    foreign = _is_foreign(base)
    if not foreign and not _WORD.match(base):
        return None
    if base in golds or base in silvers:
        return None
    look = foreign_name_phonemes if foreign else cmu_phonemes
    ps = look(base)
    plural = False
    if ps is None and tag == "NNPS" and base.endswith("s") and len(base) > 3:
        stem = base[:-1]
        if stem not in golds and stem not in silvers:
            sp = look(stem)
            if sp:
                ps, plural = sp, True
    if ps is None:
        return None
    if plural or (poss is True):
        # "Abbas's" = base + iz; plural "Nassers" = base + z
        ps = _suffix_s(ps)
    return ps


def install(g2p) -> None:
    """Wrap `g2p.lexicon` so name tokens consult CMUdict first. Idempotent."""
    lex = g2p.lexicon
    if isinstance(lex, NamesLexicon):
        return
    g2p.lexicon = NamesLexicon(lex)
    if getattr(g2p, "fallback", None) is not None:
        g2p.fallback = FoldedFallback(g2p.fallback)


class FoldedFallback:
    """misaki's espeak fallback, but a non-ASCII proper name is phonemized
    from its diacritic-folded spelling (espeak en reads "Öcalan" as "ɜɹ...",
    "Ocalan" as "Oh-"). Only the string handed to espeak changes."""

    def __init__(self, inner) -> None:
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def __call__(self, tk):
        text = tk.text
        if tk.tag in _NNP_TAGS and not text.isascii() and text[:1].isupper():
            folded = fold(text)
            if folded != text:
                tk.text = folded
                try:
                    return self._inner(tk)
                finally:
                    tk.text = text
        return self._inner(tk)


class NamesLexicon:
    """Delegating wrapper around misaki's `Lexicon` (same call signature)."""

    def __init__(self, inner) -> None:
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def __call__(self, tk, ctx):
        inner = self._inner
        text = tk.text if tk._.alias is None else tk._.alias
        word = text.replace("‘", "'").replace("’", "'")
        if tk.tag in _NNP_TAGS and word[:1].isupper() and tk._.alias is None:
            ps = name_phonemes(word, tk.tag, inner.golds, inner.silvers)
            if ps is not None:
                from misaki.en import apply_stress

                stress = 0.5  # same as misaki for a Capitalised word
                ps = apply_stress(ps, stress)
                return apply_stress(inner.append_currency(ps, tk._.currency), tk._.stress), 4
            if not word.isascii() and tk.tag in _NNP_TAGS and tk._.alias is None:
                # ü/ö/é...: no language to guess; let misaki read the folded
                # spelling (its lexicon, then espeak en). Timings untouched.
                folded = fold(text)
                if folded != text:
                    tk._.alias = folded
                    try:
                        return inner(tk, ctx)
                    finally:
                        tk._.alias = None
        return inner(tk, ctx)
