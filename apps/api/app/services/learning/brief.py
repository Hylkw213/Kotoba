"""A dictionary's explanation in a few words.

Wiktionary explains a word at length: historia is "history (the aggregate of
past events)", three more kinds of history, a story, and the letter H. Reading
on, one wants "history, story". The whole of it stays one click away.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping
from functools import lru_cache
from typing import Any

MOST = 4
# A longer one is an explanation, no translation.
_WORDS = 4
# "Forms ad hoc verbs from nouns", "used after the thing owned", "a surname".
_ABOUT = re.compile(
    r"(?:only )?(?:used|indicat|express|denot|introduc|form(?:s|ing) |refer|the (?:name|letter)|name of|(?:male|female|unisex|given) |a (?:surname|female|male|given|letter)|"
    r"in (?:various|certain|some) |abbr\b|abbreviation|precedes |initialism|synonym|alternative|best translated|marks?\b|variant|unofficial variant|which |e\.g|see |any of |(?:once|sometimes|usually|often|especially|typically) )", re.I
)
# Says what a word is besides, never what it is in a story.
_MINOR = re.compile(r"\b(?:(?:sur|given |family |first )names?|the letter \w\b|letter \w/|(?:Latin|Cyrillic|Greek)[- ]script letter|spelling alphabet)", re.I)
_SELDOM = {"obsolete", "archaic", "rare", "dated", "dialectal", "historical"}
_LOOSE = {"slang", "colloquial"}
# No word for "eight" or "what" that a reader looks for; still under "more".
_COARSE = {"vulgar", "derogatory", "offensive", "x-rated", "euphemistic"}
# Not every one is labelled so: amigo is "penis" in slang.
_BODY = re.compile(r"\b(?:penis|vagina|vulva|anus|butt(?:ocks|hole)?|testicles?|breasts?|orgasm|to ejaculate)\b", re.I)
# "feminine singular of ese", "genitive/accusative of вони́ (voný)", "plural of
# cuyo (“whose”)", "plural of ese; those": which form of what, and sometimes
# what that means.
_FORM = re.compile(
    r"^(?!an? |the )(?=[^;:(]{0,90}?\b(?:singular|plural|masculine|feminine|neuter|form|spelling|misspelling|participle|gerund|infinitive|indicative|subjunctive|imperative|"
    r"conditional|comparative|superlative|diminutive|augmentative|contraction|genitive|dative|accusative|nominative|vocative|locative|instrumental|ergative|oblique|partitive|"
    r"prepositional|attributive|predicative|reflexive|ellipsis|clipping|apocope)\b[^;:(]{0,40}? of )"
    r"(?P<form>(?:[\w/’'-]+,? ){0,9}?[\w/’'-]+) of (?P<of>[^;,:(]+?)"
    r"(?P<notes>(?: \((?:[^()]|\([^()]*\))*\))*)(?: combined with .+)?(?:(?:[;:,.]|\. ) ?(?P<rest>.+)|\.)?$"
)
# Italian: "compound of the infinitive raggiungere with la", "compound of
# pubblicando, the gerund of pubblicare, with le".
_COMPOUND = re.compile(
    r"^compound of (?:the (?P<form>[\w-]+) (?P<of>[^\s,]+)|[^,]+, the (?P<form2>[^,]+?) (?:form )?of (?P<of2>[^\s,]+),) with (?P<and>[\w', ]+)$", re.I
)
# Chinese: "old variant of 溪[xī]", "see 平陸縣|平陆县[Píng lù Xiàn]", "used in 珊瑚[shān hú]".
_SEE = re.compile(
    r"^(?:(?P<used>used in)|(?:[A-Za-z]+ ){0,2}(?:variant|equivalent|form) of|see(?: also)?|same as) "
    r"(?P<of>[\u3400-\u9fff][^\[\s|]*)(?:\|[^\[\s]+)?(?:\[(?P<how>[^\]]*)\])?$"
)
# "a house" is "house", but "a lot" isn't "lot".
_ARTICLE = re.compile(r"^an? (?!(?:/|lot|few|little|while|bit|great|good)(?!\w))", re.I)
_LEAD = re.compile(r"^(?:to be |to |an? |the )", re.I)


_KINDS = {
    "adj": "adjective", "adv": "adverb", "prep": "preposition", "conj": "conjunction", "intj": "interjection", "pron": "pronoun",
    "det": "determiner", "num": "number", "postp": "postposition", "adv_phrase": "phrase", "prep_phrase": "phrase",
}


# JMdict's, which say it in a sentence.
_LONG_KINDS = [
    (re.compile(pattern), name) for pattern, name in (
        (r"noun or participle .*suru|suru verb|su verb", "suru verb"),
        (r"nouns which may take .*'no'", "no-adjective"),
        (r"adjectival nouns", "na-adjective"),
        (r"'taru' adjective", "taru-adjective"),
        (r"noun or verb acting prenominally|pre-noun adjectival", "before a noun"),
        (r"adverb taking the 'to'", "adverb"),
        (r"expressions", "expression"),
        (r"noun, used as a (?:suffix|prefix)", "noun"),
        (r"Godan verb", "verb (godan)"),
        (r"Ichidan verb", "verb (ichidan)"),
        (r"Kuru verb", "verb (irregular)"),
        (r"numeric", "number"),
    )
]


def kind_name(kind: str | None) -> str | None:
    if not kind:
        return kind
    return _KINDS.get(kind) or next((name for pattern, name in _LONG_KINDS if pattern.match(kind)), kind)


@lru_cache(maxsize=10_000)
def _form(meaning: str) -> tuple[str, str, str | None] | None:
    """Which form, of which word, and what it means when that is said too; of
    a meaning that says so."""
    if m := _COMPOUND.match(meaning):
        return f"{m['form'] or m['form2']} + {m['and']}", m["of"] or m["of2"], None
    if (m := _FORM.match(meaning)) is None:
        return None
    rest = m["rest"]
    if rest and rest.startswith("literally "):  # “to the, at the”
        rest = said[1] if (said := re.match(r"literally “([^”]+)”", rest)) else rest.removeprefix("literally ")
    quoted = re.search(r"“([^”]+)”", m["notes"] or "")
    return m["form"], re.split(r" (?:and|or) ", m["of"])[0].strip("“”"), quoted[1] if quoted else rest


def _bare(meaning: str) -> str:
    """Without what stands in brackets, also inside brackets. Not the "(not)"
    of けっして, "(not) ever": it is the whole point."""
    meaning = re.sub(r"\(not\)", "not", meaning)
    while (less := re.sub(r"\s*\([^()]*\)", "", meaning)) != meaning:
        meaning = less
    return re.sub(r"\s*\([^()]*$", "", meaning).strip()


def _pieces(meaning: str) -> list[str]:
    """The translations a meaning gives: "to happen, to befall" is two."""
    # "third-person masculine singular pronoun: he, it", "Used as a copula. to be".
    meaning = re.sub(r"^[\w ,-]*\b(?:pronoun|case): ", "", _bare(meaning))
    meaning = re.sub(r"^the form of .*; ", "", meaning)  # Italian lo: before which letters, at length; "the"
    split = [p.strip(" .:…") for p in re.split(r"[;,|]|\.\s(?=[A-Z])|(?<=\w{4})(?<!abbr)\.\s", meaning)]
    found = [_ARTICLE.sub("", p) for p in split if not _form(p)]
    return [p for p in found if p and len(_LEAD.sub("", p).split()) <= _WORDS and "[" not in p and not _ABOUT.match(p)]


def _key(piece: str) -> str:
    return _LEAD.sub("", piece).casefold()


def _like_the_first(pieces: list[str]) -> list[str]:
    """"to do, carry out": one "to" is enough."""
    return pieces[:1] + [re.sub(r"^to (?!be\b)", "", p) for p in pieces[1:]]


def short(meaning: str) -> str:
    """One meaning in at most two words for it; as it is when it gives none."""
    return ", ".join(_like_the_first(_pieces(meaning)[:2])) or _bare(meaning) or meaning


def is_minor(entry: dict[str, Any]) -> bool:
    """Only a name or a letter that happens to be written the same."""
    if entry.get("kind") in ("character", "letter", "symbol"):
        return True
    return all(_MINOR.search(m) for m in entry["meanings"])


def brief(entry: dict[str, Any]) -> list[str]:
    """The word in a few translations: the first of every meaning, for a word
    with few meanings the others too. After the first meaning come the ones
    that it `usual`ly has: cuenta is an account before an operation."""
    senses = entry.get("senses") or []
    notes = [set((senses[i].get("notes") if i < len(senses) else None) or []) for i in range(len(entry["meanings"]))]
    notes = [{n.lower().split()[0].strip(",") for n in some if n.strip()} for some in notes]  # "rare term"
    use = [(m, n) for m, n in zip(entry["meanings"], notes) if not (_SELDOM | _COARSE) & n and not _MINOR.search(m) and not (_LOOSE & n and _BODY.search(m))]
    use = [m for m, _ in sorted(use, key=lambda x: bool(_LOOSE & x[1]))] or entry["meanings"]
    usual = {_key(u) for u in entry.get("usual") or []}
    use = use[:1] + sorted(use[1:], key=lambda m: not usual & {_key(p) for p in _pieces(m)})
    given = [sorted(_pieces(m), key=lambda p: _key(p) not in usual) for m in use]
    if only := entry.get("only"):
        given = [*given[:1], [only], *given[1:]]
    out: dict[str, str] = {}
    for nth in range(3):
        for pieces in given:
            # The second words only for a word that the first ones say little of.
            if nth < len(pieces) and len(out) < (MOST if nth == 0 else 3):
                out.setdefault(_key(pieces[nth]), pieces[nth])
    if len(out) == 1:
        # "to advance (to move forwards)" says more than "to advance".
        for note in (n for m in use for n in re.findall(r"\(([^()]*)\)", m)):
            if len(_LEAD.sub("", note).split()) <= 2 and re.match(r"to ", note) and _key(note) not in out and not _ABOUT.match(note):
                out[_key(note)] = note
                break
    return _like_the_first(list(out.values())) or [short(use[0])]


def _of_form(entry: dict[str, Any], look_up: Callable[[str], list[dict[str, Any]]], hops: int = 2) -> dict[str, Any] | None:
    """An entry that says which form of a word this is, not what it means
    ("esa": "feminine singular of ese"), with that word's meanings instead.
    None: it says what it means, or nobody does."""
    forms = [_form(m) for m in entry["meanings"]]
    if not any(forms):
        return None
    senses = entry.get("senses") or []
    said = [
        (own, senses[i] if i < len(senses) else {})
        for i, (m, f) in enumerate(zip(entry["meanings"], forms)) if (own := f[2] if f else m)
    ]
    if said and not all(_ABOUT.match(m) for m, _ in said):
        return {**entry, "meanings": [m for m, _ in said], "senses": [s for _, s in said]}
    if entry["kind"] == "contraction":
        return None  # one of its two words would be half of it
    word = next(f[1] for f in forms if f)
    found = [e for e in look_up(word) if not is_minor(e)] if hops else []
    if entry["kind"] in ("pron", "det", "article"):  # Czech je is "them", and "is"
        found = [e for e in found if e["kind"] in ("pron", "det", "article")]
    found.sort(key=lambda e: e["kind"] != entry["kind"])
    for base in found:
        if not all(_form(m) for m in base["meanings"]):
            return _of_form(base, look_up, 0) or base
        if deeper := _of_form(base, look_up, hops - 1):
            return deeper
    return None


def _see(meaning: str, look_up: Callable[[str], list[dict[str, Any]]], hops: int = 2) -> list[str] | None:
    """What a Chinese meaning that only names another word comes down to:
    "variant of 溪[xī]" is a stream."""
    m = _SEE.match(meaning)
    if m is None or not hops:
        return None
    found = look_up(m["of"])
    how = (m["how"] or "").replace(" ", "").casefold()
    found.sort(key=lambda e: (e.get("reading") or "").replace(" ", "").casefold() != how)
    for e in found:
        means = [x for x in e["meanings"] if not _SEE.match(x)]
        words = brief({**e, "meanings": means, "senses": []}) if means else _see(e["meanings"][0], look_up, hops - 1)
        if words:
            return [f"in {m['of']}: {', '.join(words[:2])}"] if m["used"] else words
    return None


def _letters(word: str) -> str:
    """To compare words by: without the stress in "ста́ть", and "-kubwa" is kubwa."""
    plain = re.sub(r"(?<=[\u0400-\u04ff])[\u0300\u0301]", "", unicodedata.normalize("NFD", word))
    return unicodedata.normalize("NFC", plain).casefold().lstrip("-")


def shorten(entries: list[dict[str, Any]], look_up: Callable[[str], list[dict[str, Any]]] = lambda _: []) -> list[dict[str, Any]]:
    """The entries with their `brief`, and `short` for each meaning. `look_up`
    finds the word that an entry says it is a form of."""
    for e in entries:
        meant = _of_form(e, look_up)
        seen = [_see(m, look_up) for m in e["meanings"]]
        own = [m for m, s in zip(e["meanings"], seen) if not s]
        # What it says itself comes before what another word says for it.
        e["brief"] = brief(meant or ({**e, "meanings": own, "senses": []} if any(seen) and own else e)) if own else next(s for s in seen if s)
        e["short"] = [
            ", ".join(s[:2]) if s else short(f[2]) if (f := _form(m)) and f[2] else ", ".join(e["brief"][:2]) if f and meant else short(m)
            for m, s in zip(e["meanings"], seen)
        ]
        if meant and not e.get("form") and (f := _form(e["meanings"][0])):
            e["form"] = f"{f[0]} of {f[1]}"
        e["kind"] = kind_name(e["kind"])
        if e.get("form") and (f := _form(e["form"])):  # the word stands right above it
            e["form"] = f[0] if _letters(f[1]) == _letters(e["word"]) else f"{f[0]} of {f[1]}"
        e.pop("usual", None)
        e.pop("only", None)
    return entries


def usual_first(entries: Iterable[Any], usual: Mapping[str, list[str]]) -> Iterator[Any]:
    """Dictionary entries (`dictionary.Entry`) that know what the word usually
    means, by a smaller dictionary. Of words written the same, the one that
    means that is the likelier: French livre is a book before a pound."""
    for word, reading, kind, meanings, rank, more in entries:
        if known := usual.get(word.casefold()):
            said = {_key(p) for m in meanings for p in _pieces(m)}
            fits = [u for u in known if _key(u) in said]
            only = next((u[1:] for u in known if u.startswith("=")), None)
            if only and not fits and kind == "verb" and len(only.split()) == 1:
                # hacer, "make", where the other lists doing, creating, writing.
                more = {**(more or {}), "usual": [only], "only": f"to {only}"}
            # Not for he, them: le is "to him" long before "to them (singular)".
            if fits and rank >= 1 and kind not in ("pron", "det", "article"):
                rank += 5 if fits[0] == known[0] else 1
                more = {**(more or {}), "usual": fits}
        yield word, reading, kind, meanings, rank, more
