"""What Spanish, French, Italian and Portuguese text needs before Kokoro's
G2P (espeak-ng), which reads their numbers itself but not these: "1.234" is
"one. two hundred thirty-four" to it, "M. Dupont" the letter M, "XIXe" noise,
and "-5" loses its minus.

`rules(language)` gives a pattern of named groups, for `normalize.py` to put
before its own, and the function that says a match."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

_UPPER = "A-ZÀ-ÖØ-Þ"
_VULGAR = {
    "1/2": "½", "1/3": "⅓", "2/3": "⅔", "1/4": "¼", "3/4": "¾", "1/5": "⅕", "1/8": "⅛", "3/8": "⅜", "5/8": "⅝", "7/8": "⅞",
}
_SUPER = "⁰¹²³⁴⁵⁶⁷⁸⁹"
_FROM_SUPER = str.maketrans(_SUPER, "0123456789")
_ROMAN = {"I": 1, "V": 5, "X": 10}


@dataclass(frozen=True)
class _Words:
    minus: str
    to: str  # between the numbers of a range
    comma: str  # in "3,50"
    power: str
    per_hour: str
    squared: dict[str, str]
    titles: dict[str, str]  # before a name
    before_number: dict[str, str]
    anywhere: dict[str, str]  # keep the stop when it also ends the sentence


_WORDS = {
    "es": _Words(
        "menos", "a", "coma", "elevado a", "kilómetros por hora",
        {"m²": "metros cuadrados", "km²": "kilómetros cuadrados", "m³": "metros cúbicos"},
        {"Sr.": "señor", "Sra.": "señora", "Srta.": "señorita", "Dr.": "doctor", "Dra.": "doctora", "D.": "don", "Dña.": "doña"},
        {"pág.": "página", "págs.": "páginas", "n.º": "número", "n.o": "número", "nº": "número", "núm.": "número"},
        {"Ud.": "usted", "Uds.": "ustedes", "EE. UU.": "Estados Unidos", "EE.UU.": "Estados Unidos", "etc.": "etcétera"},
    ),
    "fr": _Words(
        "moins", "à", "virgule", "puissance", "kilomètres à l'heure",
        {"m²": "mètres carrés", "km²": "kilomètres carrés", "m³": "mètres cubes"},
        {"M.": "Monsieur", "MM.": "Messieurs", "Dr.": "docteur", "Mme.": "Madame", "Mlle.": "Mademoiselle"},
        {"p.": "page", "pp.": "pages", "n°": "numéro", "nº": "numéro", "no": "numéro"},
        {"av. J.-C.": "avant Jésus-Christ", "apr. J.-C.": "après Jésus-Christ", "ap. J.-C.": "après Jésus-Christ"},
    ),
    "it": _Words(
        "meno", "a", "virgola", "alla", "chilometri all'ora",
        {"m²": "metri quadrati", "km²": "chilometri quadrati", "m³": "metri cubi"},
        {"Sig.": "signor", "Sig.ra": "signora", "Sig.na": "signorina", "Dott.": "dottor", "Dott.ssa": "dottoressa", "Prof.": "professor"},
        {"pag.": "pagina", "pagg.": "pagine", "n.": "numero"},
        {"ecc.": "eccetera"},
    ),
    "pt": _Words(
        "menos", "a", "vírgula", "elevado a", "quilômetros por hora",
        {"m²": "metros quadrados", "km²": "quilômetros quadrados", "m³": "metros cúbicos"},
        {"Sr.": "senhor", "Sra.": "senhora", "Srta.": "senhorita", "Dr.": "doutor", "Dra.": "doutora"},
        {"pág.": "página", "págs.": "páginas", "n.º": "número", "n.o": "número"},
        {"etc.": "etcétera"},
    ),
}

# Read as English by the Spanish G2P.
_ES_FRACTIONS = {"½": "medio", "¼": "un cuarto", "¾": "tres cuartos", "⅓": "un tercio", "⅔": "dos tercios"}

# "D." and "M." are initials after a name or another initial ("Franklin D.
# Roosevelt", "J. M. Coetzee"), and titles after these, capitalized as they
# may be at the start of a sentence. After any other capitalized word the
# letter stays: read as a letter is better than a wrong "don".
_BEFORE_TITLE = {
    "D.": frozenset(
        "a al ante aquel aquí así aunque buenas bueno buenos como con conde contra cuando de del desde después "
        "doctor donde dijo duque e el en entonces entre era eran es ese esta estaba este excelentísimo fue general "
        "gracias ha había hacia hasta hoy ilustrísimo infante las le lo los marqués mas mientras muy más ni no "
        "nuestro o para pero por porque presidente príncipe pues que querido quien rey se según señor si siempre "
        "sin sobre su sí también tampoco tras un y ya".split()
    ),
    "M.": frozenset(
        "a ah ainsi alors après au aujourd'hui aussi avant avec bien bon bonjour bonsoir car ce celui cependant "
        "cet cette chaque cher chez comme comment contre d'abord d'ailleurs d'après dans de demain depuis derrière "
        "des devant donc du déjà elle en enfin ensuite entre est et eh excepté feu hier hormis ici il jamais jusque là "
        "le lorsque mais malgré merci moi même ni non notre nous on or ou outre où oui par parce pardon parfois "
        "pendant pour pourquoi pourtant puis puisque quand quant que quel quelquefois qui quoique sa sans sauf "
        "selon si sinon soit son sous souvent suivant sur tandis toujours tout toutefois un vers voici voilà "
        "votre vous".split()
    ),
}
_WORD_BEFORE_RE = re.compile(r"(?<![\w'’-])([^\W\d_][\w'’-]*)\s+$")
_INITIAL_BEFORE_RE = re.compile(r"(?<!\w)[" + _UPPER + r"]\.(?:\s*|-)$")


def _is_initial(title: str, before: str) -> bool:
    if title not in _BEFORE_TITLE:
        return False
    if _INITIAL_BEFORE_RE.search(before):
        return True
    word = _WORD_BEFORE_RE.search(before)
    return bool(word) and word[1][0].isupper() and word[1].lower().replace("’", "'") not in _BEFORE_TITLE[title]


def _alternatives(words: dict[str, str]) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


def _roman(numeral: str) -> int:
    values = [_ROMAN[c] for c in numeral]
    return sum(-v if v < after else v for v, after in zip(values, [*values[1:], 0]))


def _real(whole: str, fraction: str, word: str) -> str:
    return f"{whole} {word} {fraction}"


def _fraction(text: str, language: str, after: str) -> str:
    if "\u2044" in text:
        left, below = text.split("\u2044")
        character = _VULGAR.get(f"{left[-1]}/{below}")
        if character is None:
            return text
        text = left[:-1] + character
    if language != "es" or text[-1] not in _ES_FRACTIONS:
        return text
    spoken, whole = _ES_FRACTIONS[text[-1]], text[:-1].strip()
    if spoken == "medio" and re.match(r"\s(?:de\s)?[a-záéíóúñ]+as?\b", after):
        spoken = "media"
    return f"{whole} y {spoken}" if whole else text[:-1] + spoken


@lru_cache(maxsize=8)
def rules(language: str) -> tuple[str, Callable[[re.Match[str]], str]] | None:
    """None for a language that has none."""
    language = language.split("-")[0].lower()
    words = _WORDS.get(language)
    if words is None:
        return None
    # In Spanish "1,234" is a thousand too, in Mexico: it stays as it is.
    decimals = r"\d{1,2}" if language == "es" else r"\d+"
    parts = [
        r"(?P<x_title>(?<![\w.])(?:" + _alternatives(words.titles) + r")(?=\s+[" + _UPPER + r"][^\W\d_]))",
        r"(?P<x_number>(?<!\w)(?:" + _alternatives(words.before_number) + r")(?=\s?\d))",
        r"(?P<x_word>(?<![\w.])(?:" + _alternatives(words.anywhere) + r")(?!\w))",
        # After a word: at the start of a line a hyphen opens speech.
        r"(?P<x_minus>(?:(?<=[^\W\d_]\s)|(?<=\())-(?=\d)|\u2212\s?(?=\d))",
        r"(?P<x_range>(?<=\d)[\u2012\u2013](?=\d))",
        # "21⁄2" is what NFKC made of "2½" before `clean.nfkc` left it alone.
        r"(?P<x_fraction>\d+\u2044\d(?!\d)" + (r"|\d*\s?[½¼¾⅓⅔])" if language == "es" else ")"),
        r"(?P<x_unit>(?<=\d)\s?(?:km/h|(?:" + _alternatives(words.squared) + r"))(?!\w))",
        r"(?P<x_raised>(?<!\b[A-Za-z])[" + _SUPER + r"]+)",
        r"(?P<x_decimal>(?<![\w.,])\d+," + decimals + r"(?![.,]?\d))",
    ]
    if language == "pt":
        parts.insert(0, r"(?P<x_reais>R\$\s?(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d{1,2})?(?!\d)(?:\s(?:mil|milhão|milhões|bilhão|bilhões)\b)?)")
    if language == "fr":
        parts.append(r"(?P<x_century>\b(?=[IVX]{1,6}(?:e|ème|er|ère)\b)X{0,3}(?:IX|IV|V?I{0,3})(?:e|ème|er|ère)\b|(?<![\w.,])[1-9]\d?(?:e|ème|er|ère)\b)")
    else:
        parts.append(r"(?P<x_ordinal>(?<![\w.,])\d{1,4}\.(?:[ºª]|[oa]\b))")
        parts.append(r"(?P<x_thousands>(?<![\w.,])[1-9]\d{0,2}(?:\.\d{3})+(?:,\d+)?(?![.,]?\d))")

    def say(m: re.Match[str]) -> str:
        kind, text = m.lastgroup, m[0]
        if kind == "x_title":
            before = m.string[max(0, m.start() - 40) : m.start()]
            return text if _is_initial(text, before) else words.titles[text]
        if kind == "x_number":
            return words.before_number[text] + ("" if m.string[m.end()].isspace() else " ")
        if kind == "x_word":
            ends = text[-1] == "." and re.match(r"[\"”»’)]*(?:\s+[\"“«¿¡—(]*[" + _UPPER + r"]|\s*$)", m.string[m.end() :])
            return words.anywhere[text] + ("." if ends else "")
        if kind == "x_minus":
            return words.minus + " "
        if kind == "x_range":
            return f" {words.to} "
        if kind == "x_fraction":
            return _fraction(text, language, m.string[m.end() :])
        if kind == "x_unit":
            unit = text.strip()
            return " " + (words.per_hour if unit == "km/h" else words.squared[unit])
        if kind == "x_raised":
            before = re.search(r"(?<![\d.,])(?!(?:1[5-9]|20)\d\d$)[\d.,]*\d$", m.string[: m.start()])
            return f" {words.power} {text.translate(_FROM_SUPER)}" if before else ""  # else a note's number
        if kind == "x_ordinal":
            return text[:-2] + {"o": "º", "a": "ª"}.get(text[-1], text[-1])
        if kind == "x_century":
            numeral = re.match("[IVX]+|\\d+", text)
            assert numeral
            number = int(numeral[0]) if numeral[0].isdigit() else _roman(numeral[0])
            if number == 1:
                return "première" if text.endswith("ère") else "premier" if text.endswith("er") else text
            from num2words import num2words

            return num2words(number, lang="fr", to="ordinal").replace("vingtsième", "vingtième")
        if kind == "x_reais":
            amount = re.fullmatch(r"R\$\s?([\d.]+)(?:,(\d+))?(?:\s(\w+))?", text)
            assert amount
            whole, cents, scale = amount[1].replace(".", ""), int((amount[2] or "0").ljust(2, "0")), amount[3]
            if scale:
                number = _real(whole, amount[2], words.comma) if amount[2] else whole
                return f"{number} {scale} {'reais' if scale == 'mil' else 'de reais'}"
            spoken = f"{whole} {'real' if whole == '1' else 'reais'}"
            return spoken + (f" e {cents} centavo{'' if cents == 1 else 's'}" if cents else "")
        whole, _, fraction = text.replace(".", "").partition(",")
        return _real(whole, fraction, words.comma) if fraction else whole

    return "|".join(parts), say
