"""Offline dictionaries, one per pair of languages: words of the language
being learned, explained in one the user reads.

Where each comes from (`source_for`), best first:

- Chinese -> English: CC-CEDICT, with pinyin.
- Japanese -> English, Dutch, German, French, Spanish, Russian, Swedish...:
  JMdict, with kana.
- some languages -> English: an extract of the English Wiktionary
  (kaikki.org). It also lists the forms of each word, which matters most for
  languages with many (Turkish, Korean).
- any other pair of its 27 languages: WikDict, made from Wiktionary.

There may be nothing for a pair; the app then offers English, and says so.
All are free (CC BY-SA, see THIRD_PARTY_NOTICES.md). Each becomes one small
SQLite file, `<data>/learning/dictionaries/<from>-<to>.sqlite3`:
`entries(word, reading, kind, meanings, rank, more)`, `meanings` a JSON list and
`more` the row of `details(more)` with what else is known (`More`; spellings of
one word share it). The Chinese one also has
`segment(word, freq)`, which `tokens.py` finds the words of a text with, those
from kaikki.org `forms(form, word, kind, how)`, and the Japanese ones
`kanji(char, sounds, native, meanings)` from KANJIDIC2.
"""

from __future__ import annotations

import gzip
import json
import logging
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

from app.config import get_data_dir
from app.services.learning.brief import usual_first

_log = logging.getLogger(__name__)

FORMAT = 3
# How common a Chinese word counts as that jieba never saw: enough for it to
# beat the same characters apart.
RARE = 50

_WIKDICT = frozenset(
    "bg ca cs da de el en es et fi fr ga id it ja ku la lt mg nl no pl pt ru sv tr zh".split()
)
# By their name on kaikki.org, and MB. Bigger than WikDict, which often lacks
# the meaning a text has ("correr" was "drive" there, "mirar" "face"), and forms.
_KAIKKI = {
    "ko": ("Korean", 22), "hi": ("Hindi", 18), "uk": ("Ukrainian", 36), "sw": ("Swahili", 8), "ro": ("Romanian", 40),
    "cs": ("Czech", 24), "da": ("Danish", 12), "nl": ("Dutch", 31), "no": ("Norwegian Bokmål", 12),
    "sv": ("Swedish", 34), "tr": ("Turkish", 38),
    "es": ("Spanish", 103), "fr": ("French", 60), "de": ("German", 100), "it": ("Italian", 77), "pt": ("Portuguese", 61),
    "pl": ("Polish", 90), "ru": ("Russian", 91), "fi": ("Finnish", 274),
}
_KANJIDIC = "https://www.edrdg.org/kanjidic/kanjidic2.xml.gz"
_JMDICT = {
    "en": "eng", "nl": "dut", "de": "ger", "fr": "fre", "es": "spa",
    "ru": "rus", "sv": "swe", "hu": "hun", "sl": "slv",
}


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    url: str
    size_mb: float
    license: str


def source_for(learning: str, reading: str) -> Source | None:
    if learning == reading:
        return None
    if learning == "zh" and reading == "en":
        return Source("cedict", "CC-CEDICT", "https://www.mdbg.net/chinese/export/cedict/cedict_1_0_ts_utf-8_mdbg.txt.gz", 4, "CC BY-SA 4.0")
    if learning == "ja" and reading in _JMDICT:
        # The English one has example sentences.
        name, size = ("JMdict_e_examp", 14) if reading == "en" else ("JMdict", 22)
        return Source("jmdict", "JMdict", f"https://www.edrdg.org/pub/Nihongo/{name}.gz", size, "CC BY-SA 4.0")
    if learning in _KAIKKI and reading == "en":
        name, size = _KAIKKI[learning]
        url = f"https://kaikki.org/dictionary/{quote(name)}/kaikki.org-dictionary-{quote(name.replace(' ', ''))}.jsonl.gz"
        return Source("kaikki", "Wiktionary (kaikki.org)", url, size, "CC BY-SA 4.0")
    return _small_source(learning, reading)


def _small_source(learning: str, reading: str) -> Source | None:
    if learning in _WIKDICT and reading in _WIKDICT:
        url = f"https://download.wikdict.com/dictionaries/sqlite/2/{learning}-{reading}.sqlite3"
        return Source("wikdict", "WikDict (Wiktionary)", url, 10, "CC BY-SA 4.0")
    return None


def best_reading_language(learning: str, reads: list[str]) -> str | None:
    """Which of the user's languages to explain `learning` in: the first
    with a dictionary, else English when there is one."""
    for code in reads:
        if source_for(learning, code) is not None:
            return code
    return "en" if source_for(learning, "en") is not None else None


def folder() -> Path:
    return get_data_dir() / "learning" / "dictionaries"


def path(learning: str, reading: str) -> Path:
    return folder() / f"{learning}-{reading}.sqlite3"


@lru_cache(maxsize=64)
def _info(file: str, _stamp: int) -> dict[str, str]:
    try:
        conn = sqlite3.connect(f"{Path(file).resolve().as_uri()}?mode=ro", uri=True)
        try:
            return dict(conn.execute("SELECT key, value FROM info").fetchall())
        finally:
            conn.close()
    except sqlite3.Error:
        return {}


def _about(learning: str, reading: str) -> dict[str, str]:
    file = path(learning, reading)
    try:
        stamp = file.stat().st_mtime_ns
    except OSError:
        return {}
    return _info(str(file), stamp)


def _stamp_of(file: Path) -> int | None:
    try:
        return file.stat().st_mtime_ns
    except OSError:
        return None


# (file, its time) of dictionaries found to be broken inside.
_damaged: set[tuple[str, int | None]] = set()


def usable(learning: str, reading: str) -> bool:
    """It is here, and made by this version of the app: one in an older
    format, or a damaged one, has to be downloaded again."""
    file = path(learning, reading)
    if _damaged and (str(file), _stamp_of(file)) in _damaged:
        return False
    return _about(learning, reading).get("format") == str(FORMAT)


def partial(learning: str, reading: str) -> bool:
    """The small dictionary that comes first is here, the full one isn't yet."""
    source = source_for(learning, reading)
    return usable(learning, reading) and source is not None and _about(learning, reading).get("name") != source.name


def installed() -> list[tuple[str, str]]:
    out = []
    for f in sorted(folder().glob("*-*.sqlite3")) if folder().is_dir() else []:
        a, b = f.stem.split("-", 1)
        out.append((a, b))
    return out


def clean_up(learning: str | None = None, reading: str | None = None) -> None:
    """Removes what an install that was stopped left behind: a process that
    is ended doesn't tidy up. Of one pair, or (when the app starts) all."""
    for left in folder().glob(f"{_NEW}{learning}-{reading}-*" if learning else f"{_NEW}*"):
        shutil.rmtree(left, ignore_errors=True)


def plain_jieba() -> Any:
    """jieba with its own word list. It keeps that in a file it trusts, in the
    temp folder everyone on the computer can write to; here in one of our own."""
    import jieba

    splitter = jieba.Tokenizer()
    with tempfile.TemporaryDirectory(prefix="kotoba-jieba-") as own:
        splitter.tmp_dir = own  # pyright: ignore[reportAttributeAccessIssue] -- untyped; None until set
        splitter.initialize()
    return splitter


# -- installing (in a worker process) -----------------------------------------

_NEW = ".new-"

# What only some dictionaries say of a word: `also` (other ways to write it),
# `ipa`, `gender`, and `senses`, as many as there are meanings, each with some
# of `notes`, `use` ("transitive"), `only` (the writings that have this
# meaning) and `example` (a sentence and its translation).
More = dict[str, Any]
Entry = tuple[str, str | None, str | None, list[str], float, More | None]
# A form, the word it is of, what kind of word that is, and which form.
Form = tuple[str, str, str, str]
# A character, its Chinese-derived and native Japanese readings, its meanings.
Kanji = tuple[str, list[str], list[str], list[str]]


def install(learning: str, reading: str, target: str, report: Callable[..., None]) -> int:
    """Downloads and converts one dictionary; returns how many words it has.

    A big one takes minutes, and its site can be down. Where there is a small
    one for the same languages, that comes first: usable within seconds, and
    it stays when the full one can't be had (`partial`)."""
    import httpx

    source = source_for(learning, reading)
    if source is None:
        raise RuntimeError("there is no dictionary for these languages")
    out = Path(target)
    out.parent.mkdir(parents=True, exist_ok=True)
    clean_up(learning, reading)

    def only_https(request: httpx.Request) -> None:  # redirects too
        if request.url.scheme != "https":
            raise RuntimeError(f"{source.name} sent the download to an address that isn't secure")

    with (
        tempfile.TemporaryDirectory(dir=out.parent, prefix=f"{_NEW}{learning}-{reading}-") as tmp,
        httpx.Client(follow_redirects=True, timeout=60, event_hooks={"request": [only_https]}) as web,
    ):
        raw = Path(tmp) / "download"

        def fetch(url: str, into: Path, size_mb: float, upto: float) -> None:
            most = 4e6 * size_mb + 100e6  # they grow, but not to a full disk
            with web.stream("GET", url) as r, open(into, "wb") as f:
                if r.status_code == 404:
                    raise RuntimeError(f"{source.name} has no dictionary for these languages")
                r.raise_for_status()
                total = int(r.headers.get("content-length") or size_mb * 1e6)
                done, told = 0, 0.0
                for part in r.iter_bytes():
                    f.write(part)
                    done += len(part)
                    if done > most:
                        raise RuntimeError(f"{source.name} is far bigger than it should be")
                    if time.monotonic() - told > 0.5:
                        told = time.monotonic()
                        report("downloading", min(upto, upto * done / total))

        small = _small_source(learning, reading) if source.id == "kaikki" else None
        there = usable(learning, reading)

        def fetch_small() -> dict[str, list[str]]:
            """What words usually mean, by the small dictionary; which is put
            in place when there is none yet."""
            if small is None:
                return {}
            first, made = Path(tmp) / "small", Path(tmp) / "first.sqlite3"
            try:
                fetch(small.url, first, small.size_mb, 3.0)
                if not there and write(made, _wikdict(first), small):
                    made.replace(out)
                    report("installing", 3.0)
                return _usual(first)
            except (httpx.HTTPError, sqlite3.Error, RuntimeError) as exc:
                _log.warning("no small %s-%s dictionary: %s", learning, reading, exc)
                return {}

        usual = {} if there else fetch_small()
        try:
            fetch(source.url, raw, source.size_mb, 95.0)
        except (httpx.HTTPError, RuntimeError) as exc:
            if there or not usable(learning, reading):
                raise
            _log.warning("the full %s-%s dictionary has to wait: %s", learning, reading, exc)
            return 0
        usual = usual or fetch_small()
        kanji: list[Kanji] = []
        if source.id == "jmdict":
            characters = Path(tmp) / "characters"
            fetch(_KANJIDIC, characters, 1.5, 95.0)
            kanji = list(_kanjidic(characters, reading))
        report("installing", 95.0)
        forms: set[Form] = set()
        entries = {
            "cedict": lambda: _cedict(raw),
            "jmdict": lambda: _jmdict(raw, _JMDICT[reading]),
            "wikdict": lambda: _wikdict(raw),
            "kaikki": lambda: usual_first(_kaikki(raw, forms), usual),
        }[source.id]()
        made = Path(tmp) / "made.sqlite3"
        count = write(made, entries, source, forms, kanji)
        if not count:
            raise RuntimeError(f"{source.name} came without any words")
        made.replace(out)
    return count


def write(
    target: Path, entries: Iterator[Entry], source: Source, forms: set[Form] | None = None, kanji: list[Kanji] | None = None
) -> int:
    """`forms` may fill up while `entries` are read."""
    conn = sqlite3.connect(target)
    try:
        conn.execute("CREATE TABLE entries (word TEXT, reading TEXT, kind TEXT, meanings TEXT, rank REAL, more INTEGER)")
        conn.execute("CREATE TABLE details (id INTEGER PRIMARY KEY, more TEXT)")
        details: dict[str, int] = {}

        def kept(more: More | None) -> int | None:
            return details.setdefault(_json(more), len(details) + 1) if more else None

        conn.execute("CREATE TABLE info (key TEXT PRIMARY KEY, value TEXT)")
        conn.executemany(
            "INSERT INTO entries VALUES (?, ?, ?, ?, ?, ?)",
            (
                # As it is written, when that isn't how it is found: "Straße".
                (fold(w), r, k, _json(m), rank, kept({**(more or {}), "as": as_is} if (as_is := _unmarked(w)) != fold(w) else more))
                for w, r, k, m, rank, more in entries if w and m
            ),
        )
        conn.executemany("INSERT INTO details VALUES (?, ?)", ((i, more) for more, i in details.items()))
        conn.execute("CREATE INDEX idx_word ON entries (word)")
        if forms:
            conn.execute("CREATE TABLE forms (form TEXT, word TEXT, kind TEXT, how TEXT, PRIMARY KEY (form, word, kind)) WITHOUT ROWID")
            # Listed more than once: with what says which form it is.
            conn.executemany("INSERT OR IGNORE INTO forms VALUES (?, ?, ?, ?)", sorted(forms, key=_form_order))
        if kanji:
            conn.execute("CREATE TABLE kanji (char TEXT PRIMARY KEY, sounds TEXT, native TEXT, meanings TEXT) WITHOUT ROWID")
            conn.executemany("INSERT OR IGNORE INTO kanji VALUES (?, ?, ?, ?)", ((c, _json(a), _json(b), _json(m)) for c, a, b, m in kanji))
        if source.id == "cedict":
            conn.execute("CREATE TABLE segment (word TEXT, freq INTEGER)")
            conn.executemany("INSERT INTO segment VALUES (?, ?)", _frequencies(conn))
        conn.executemany(
            "INSERT INTO info VALUES (?, ?)",
            [("format", str(FORMAT)), ("name", source.name), ("license", source.license), ("url", source.url)],
        )
        conn.commit()
        return conn.execute("SELECT count(*) FROM entries").fetchone()[0]
    finally:
        conn.close()


def _form_order(form: Form) -> tuple[str, str, str, bool, str]:
    written, word, kind, how = form
    return written, word, kind, not how, how


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _frequencies(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    """How common each Chinese word is, by jieba's count. That counts
    simplified text only, so a traditional word has its twin's (same
    explanation, same reading)."""
    counted = plain_jieba()
    twins: dict[tuple[str, str], list[str]] = {}
    for word, reading, meanings in conn.execute("SELECT word, reading, meanings FROM entries"):
        twins.setdefault((reading, meanings), []).append(word)
    freq: dict[str, int] = {}
    for words in twins.values():
        best = max(counted.FREQ.get(w) or 0 for w in words)
        for w in words:
            freq[w] = max(freq.get(w, 0), best)
    return list(freq.items())


def small(word: str, language: str) -> str:
    """In lower case. Turkish has two letters here: "Işık" is "ışık" and "İyi"
    is "iyi"."""
    if language == "tr":
        word = unicodedata.normalize("NFC", word).replace("I", "ı").replace("İ", "i")
    return word.lower()


def _with_small(words: list[str], language: str) -> list[str]:
    """For Turkish, what `fold` can't tell: first "ırmak" for "Irmak", then
    the word itself, as names are listed under ("Irak")."""
    return [v for w in words for v in (small(w, language), w)] if language == "tr" else words


def fold(word: str) -> str:
    """How words are compared: composed and in lower case. Accents count:
    "si" and "sí" are two words. What only a dictionary writes doesn't: the
    stress in "челове́к", the dot in Hindi "ताक़त"."""
    return _unmarked(word.replace("İ", "i")).casefold()


def _unmarked(word: str) -> str:
    return unicodedata.normalize("NFC", _NUKTA.sub("", _STRESS.sub("", unicodedata.normalize("NFD", word))))


# Not "й" and "ё", which are letters.
_STRESS = re.compile(r"(?<=[\u0400-\u04ff])[\u0300\u0301]")
# Of the letters for Persian and Arabic sounds; the one in "ड़" is needed.
_NUKTA = re.compile(r"(?<=[कखगजफ])\u093c")


_TONES = {"a": "āáǎà", "e": "ēéěè", "i": "īíǐì", "o": "ōóǒò", "u": "ūúǔù", "ü": "ǖǘǚǜ"}


def pinyin_marks(numbered: str) -> str:
    """"ni3 hao3" -> "nǐ hǎo"."""

    def one(syllable: str) -> str:
        syllable = syllable.replace("u:", "ü").replace("U:", "Ü").replace("v", "ü")
        if not syllable or syllable[-1] not in "12345":
            return syllable
        body, tone = syllable[:-1], int(syllable[-1])
        if tone == 5:
            return body
        low = body.lower()
        # a and e always carry the mark, then the o of "ou", else the last vowel.
        at = next((low.index(v) for v in ("a", "e", "ou") if v in low), None)
        if at is None:
            at = max((i for i, c in enumerate(low) if c in "iouü"), default=None)
        if at is None:
            return body
        marked = _TONES[low[at]][tone - 1]
        return body[:at] + (marked.upper() if body[at].isupper() else marked) + body[at + 1 :]

    return " ".join(one(s) for s in numbered.split())


_CEDICT = re.compile(r"^(\S+) (\S+) \[([^\]]*)\] /(.*)/\s*$")


def _cedict(raw: Path) -> Iterator[Entry]:
    with gzip.open(raw, "rt", encoding="utf-8") as f:
        for line in f:
            m = _CEDICT.match(line)
            if not m:
                continue
            traditional, simplified, pinyin, meanings = m.groups()
            # Readings in the explanations are numbered too: "CL:個|个[ge4]".
            glosses = [
                re.sub(r"\[([a-zA-Z:]+\d(?: [a-zA-Z:]+\d)*)\]", lambda g: f"[{pinyin_marks(g[1])}]", g)
                for g in meanings.split("/")
                if g and not g.startswith("CL:")
            ]
            # Names and rare variants after ordinary words.
            rank = 1.0
            if pinyin[:1].isupper() or meanings.startswith(("variant of", "old variant", "surname ")):
                rank = 0.0
            elif all(g.startswith(("used in ", "see ", "variant of", "old variant")) for g in glosses):
                rank = 0.5
            for word in {traditional, simplified}:
                yield word, pinyin_marks(pinyin), None, glosses, rank, None


def _jmdict(raw: Path, language: str) -> Iterator[Entry]:
    from lxml import etree  # pyright: ignore[reportAttributeAccessIssue] -- compiled, ships no types

    lang_attr = "{http://www.w3.org/XML/1998/namespace}lang"
    with gzip.open(raw, "rb") as f:
        # The parts of speech are entities ("&v5k;") that the file defines
        # itself. "internal": one that names another file isn't read.
        for _, entry in etree.iterparse(f, tag="entry", load_dtd=False, no_network=True, resolve_entities="internal", huge_tree=True):
            kana = [r.findtext("reb") for r in entry.iterfind("r_ele")]
            kanji = [k.findtext("keb") for k in entry.iterfind("k_ele")]
            common = entry.find("k_ele/ke_pri") is not None or entry.find("r_ele/re_pri") is not None
            usually_kana = any("usually written using kana" in (m.text or "") for m in entry.iterfind("sense/misc"))
            kind = next((p.text for p in entry.iterfind("sense/pos") if p.text), None)
            if kind:  # "noun (common) (futsuumeishi)"
                kind = re.sub(r"\s*\((?:common|futsuumeishi|keiyoushi|keiyodoshi|fukushi|kandoushi|setsuzokushi|rentaishi)\)", "", kind)
            meanings, senses = [], []
            use: str | None = None
            for sense in entry.iterfind("sense"):
                # A sense without them has those of the one before.
                if pos := [p.text or "" for p in sense.iterfind("pos")]:
                    use = next((u for u in ("intransitive", "transitive") if any(p.startswith(u) for p in pos)), None)
                    if sum("transitive" in p for p in pos) > 1:
                        use = None
                glosses = [g.text for g in sense.iterfind("gloss") if g.text and g.get(lang_attr, "eng") == language]
                if not glosses:
                    continue
                meanings.append("; ".join(glosses[:6]))
                info = [t.text or "" for tag in ("s_inf", "field", "misc") for t in sense.iterfind(tag)]
                example = None
                for x in sense.iterfind("example"):
                    said = {t.get(lang_attr): t.text for t in x.iterfind("ex_sent")}
                    if said.get("jpn") and said.get("eng") and (example is None or len(said["jpn"]) < len(example[0])):
                        example = [said["jpn"], said["eng"]]
                senses.append({k: v for k, v in {
                    "notes": [i for i in info if i and "using kana" not in i][:3], "use": use,
                    "only": [t.text for t in sense.iterfind("stagk") if t.text], "example": example,
                }.items() if v})
            if not meanings:
                entry.clear()
                continue
            # Not the spellings nobody uses: 奔る for 走る.
            usual = [
                k.findtext("keb") for k in entry.iterfind("k_ele")
                if not any(re.search("rare|search-only|irregular|out-dated", i.text or "") for i in k.iterfind("ke_inf"))
            ]
            entry.clear()
            more: More = {"also": usual[:4], "kana": usually_kana, "senses": senses}
            for word in kanji:
                yield word, kana[0], kind, meanings, 1.0 if common else 0.0, more
            for word in kana:
                yield word, None, kind, meanings, (1.0 if common else 0.0) - (0.0 if usually_kana or not kanji else 0.5), more


def _kanjidic(raw: Path, language: str) -> Iterator[Kanji]:
    from lxml import etree  # pyright: ignore[reportAttributeAccessIssue] -- compiled, ships no types

    with gzip.open(raw, "rb") as f:
        for _, c in etree.iterparse(f, tag="character", load_dtd=False, no_network=True, resolve_entities="internal"):
            said = [(m.get("m_lang", "en"), m.text) for m in c.iterfind("reading_meaning/rmgroup/meaning") if m.text]
            meanings = [t for lang, t in said if lang == language] or [t for lang, t in said if lang == "en"]
            read = {k: [r.text for r in c.iterfind("reading_meaning/rmgroup/reading") if r.get("r_type") == k and r.text] for k in ("ja_on", "ja_kun")}
            char = c.findtext("literal")
            c.clear()
            if char and meanings:
                # "ひら.く": く is written behind the character. "-びら.き" only in compounds.
                native = [r for r in read["ja_kun"] if "-" not in r] or [r.strip("-") for r in read["ja_kun"]]
                # "か.つ" and the noun "かつ" are one to a learner.
                native = list({r.replace(".", ""): r.replace(".", "·") for r in reversed(native)}.values())[::-1]
                yield char, read["ja_on"][:3], native[:4], meanings[:4]


def _usual(raw: Path) -> dict[str, list[str]]:
    """WikDict's translations of each word, the likeliest first. A word with
    just the one, of no meaning in particular, has it as "=make" too."""
    conn = sqlite3.connect(f"{raw.resolve().as_uri()}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA trusted_schema=OFF")
        found: dict[str, list[str]] = {}
        for word, translations in conn.execute(
            "SELECT written_rep, CASE WHEN count(*) OVER (PARTITION BY written_rep) = 1 AND sense IS NULL AND instr(trans_list, '|') = 0 "
            "THEN trans_list || '|=' || trans_list ELSE trans_list END "
            "FROM translation WHERE trans_list IS NOT NULL ORDER BY written_rep, score DESC"
        ):
            known = found.setdefault(fold(word), [])
            known += [t for t in map(str.strip, translations.split("|")) if t and t not in known][: 6 - len(known)]
        return found
    finally:
        conn.close()


def _wikdict(raw: Path) -> Iterator[Entry]:
    conn = sqlite3.connect(f"{raw.resolve().as_uri()}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA trusted_schema=OFF")  # somebody else's database
        rows = conn.execute(
            "SELECT written_rep, lexentry, sense, trans_list, score FROM translation "
            "WHERE trans_list IS NOT NULL ORDER BY written_rep, lexentry, score DESC"
        )
        key, meanings, best = None, [], 0.0
        for word, lexentry, sense, translations, score in rows:
            if (word, lexentry) != key:
                if key is not None:
                    yield key[0], None, _wikdict_kind(key[1]), meanings[:8], best, None
                key, meanings, best = (word, lexentry), [], score or 0.0
            text = ", ".join(t.strip() for t in translations.split("|") if t.strip())
            sense = _plain(sense) if sense else None
            meanings.append(f"{text} ({sense})" if sense and len(sense) < 80 else text)
        if key is not None:
            yield key[0], None, _wikdict_kind(key[1]), meanings[:8], best, None
    finally:
        conn.close()


def _plain(text: str) -> str:
    """Without the markup some pages left: "#{upea|upealla}# tavalla" and
    "[[Appendix:Swahili_noun_classes#N class|n class_((IX))]]"."""
    text = re.sub(r"#\{(?:[^{}|]*\|)?([^{}|]*)\}#?", r"\1", text)
    text = re.sub(r"\[\[(?:[^\[\]|]*\|)?([^\[\]|]*)\]\]", r"\1", text)
    text = re.sub(r"_\(\(([^()]+|\([^()]*\))\)\)", r" \1", text)
    return re.sub(r"\s+", " ", text.replace(" ()", "")).strip()


def _wikdict_kind(lexentry: str | None) -> str | None:
    """"eng/hablar__Verb__1" -> "verb"."""
    parts = (lexentry or "").split("__")
    return parts[-2].replace("_", " ").lower() if len(parts) >= 3 else None


# In a word's list of forms, but not forms of it.
_NOT_FORMS = {"romanization", "table-tags", "inflection-template", "class", "hanja", "hangeul", "alternative"}
# Senses that say nothing about how much a word is used today.
_RARE = {"obsolete", "archaic", "rare", "dated", "dialectal", "historical"}
# Explained after the ordinary words that are written the same.
_LAST = {"character", "letter", "symbol", "name", "suffix", "prefix", "infix", "interfix", "syllable"}
# These list each other as their forms; what each says of itself is better.
_PRONOUNS = {"pron", "det", "article"}
# What such a form says of itself is worth showing: "to the, at the".
_SAY_IT = {*_PRONOUNS, "contraction"}
_EVERYWHERE = {"conj": 2.75, "prep": 4.0, "postp": 4.0, "particle": 2.0, "adv": 2.7, "adj": 1.5}
# Common words whose usual kind the number of meanings gets wrong: Danish have
# is "to have" before "garden", Dutch daar "there" before "since".
_USUALLY = {
    "da": {"have": "verb", "le": "verb", "jo": "adv", "nu": "adv"},
    "fr": {"puis": "adv"},
    "it": {"ora": "adv"},
    "nl": {"daar": "adv", "hoeven": "verb"},
    "pl": {"to": "pron"},
    "ru": {"раз": "noun"},
}


_FORM_TAGS = {
    "past", "present", "future", "participle", "singular", "plural", "first-person", "second-person", "third-person", "comparative",
    "superlative", "imperative", "subjunctive", "infinitive", "gerund", "diminutive", "genitive", "dative", "accusative", "definite",
    "indefinite", "conditional", "passive", "supine", "vocative", "instrumental", "locative", "ablative", "negative",
}
_GENDERS = ("masculine", "feminine", "neuter", "common-gender")
_GENDER_CODES = {"m": "masculine", "f": "feminine", "n": "neuter", "c": "common-gender"}
_SENSE_NOTES = {"informal", "colloquial", "slang", "vulgar", "formal", "literary", "figuratively", "derogatory", "polite", "reflexive", *_RARE}


def _kaikki_sense(sense: dict[str, Any]) -> dict[str, Any]:
    tags = sense.get("tags") or []
    use = [t for t in ("transitive", "intransitive") if t in tags]
    said = [
        (x["text"], x.get("english") or x.get("translation")) for x in sense.get("examples") or []
        if 8 <= len(x.get("text") or "") <= 120 and (x.get("english") or x.get("translation"))
    ]
    return {k: v for k, v in {
        "notes": [t for t in tags if t in _SENSE_NOTES][:3], "use": use[0] if len(use) == 1 else None,
        "example": list(min(said, key=lambda x: len(x[0]))) if said else None,
    }.items() if v}


def _kaikki(raw: Path, forms: set[Form]) -> Iterator[Entry]:
    """The entries; fills `forms` on the way."""
    # Which form it is, by what all its places in the table say: "liep" is
    # past singular, in the first person and the others.
    listed: dict[tuple[str, str, str], list[str]] = {}
    with gzip.open(raw, "rt", encoding="utf-8") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            word, kind = e.get("word"), e.get("pos") or ""
            if not word:
                continue
            meanings, senses, used = [], [], 0
            for s in e.get("senses", []):
                of = s.get("form_of") or []
                if e.get("lang_code") == "sw":
                    # Its verbs and adjectives are named without what goes in
                    # front: "m class I inflected form of -fupi".
                    if not of and (named := _SWAHILI_FORM_OF.match((s.get("glosses") or [""])[-1])):
                        of = [{"word": named[1]}]
                    # "Reciprocal form of -shinda: to compete" is a word.
                    said_too = ": " in (s.get("glosses") or [""])[-1]
                    of = [] if said_too else [{"word": (o.get("word") or "").lstrip("-")} for o in of]
                if kind not in _LAST:
                    how = _plain((s.get("glosses") or [""])[-1])
                    forms.update(
                        (fold(word), fold(o["word"]), kind, how if len(how) <= 80 else "")
                        for o in of if o.get("word") and fold(o["word"]) != fold(word)
                    )
                if glosses := s.get("glosses"):
                    # "inflection of zulk:" stands above it, and is left out here.
                    named = next((o["word"] for o in of if o.get("word")), None) if len(glosses) > 1 and " of " not in glosses[-1] else None
                    meanings.append(_plain(glosses[-1]) + (f" of {named}" if named else ""))
                    senses.append(_kaikki_sense(s))
                    if not of and not s.get("alt_of") and not _RARE & set(s.get("tags") or []):
                        used += 1
            # A word with more meanings is a more common one, mostly: "bij" is
            # "at" before "bee".
            rank = 0.0 if not used else 0.5 if kind in _LAST else 1.0 + min(used, 30)
            reading = None
            # Not from a Korean word's page in Chinese characters.
            table = e.get("forms", []) if used and kind not in _LAST and not _CJK.search(word) else []
            for x in e.get("forms", []):
                if x.get("form") and "romanization" in x.get("tags", []):
                    reading = x["form"]
                    break
            # Five sixths of what a Finnish noun has are "my", "your"...:
            # `_FINNISH_WHOSE` finds those.
            whose = e.get("lang_code") == "fi" and kind != "verb"
            for x in table:
                if kind == "noun" and {"masculine", "feminine"} & set(x.get("tags") or []):
                    continue  # esposo is a husband, and no form of esposa
                if whose and _PERSONS & set(x.get("tags") or []):
                    continue
                form = x.get("form") or ""
                if form and " " not in form and " " not in word and form != "-" and not _NOT_FORMS & set(x.get("tags") or []):
                    form = fold(form)
                    if form != fold(word):
                        tags = [t for t in x.get("tags") or [] if t in _FORM_TAGS]
                        at = (form, fold(word), kind)
                        listed[at] = [t for t in listed[at] if t in tags] if at in listed else tags
            if meanings:
                genders = [t for t in _GENDERS if any(t in (s.get("tags") or []) for s in e.get("senses", []))]
                genders = genders or [g for t in e.get("head_templates", []) for g in [_GENDER_CODES.get((t.get("args") or {}).get("1", ""))] if g]
                ipa = next((x["ipa"] for x in e.get("sounds", []) if x.get("ipa")), None)
                more = {k: v for k, v in {
                    "ipa": ipa, "gender": " or ".join(genders) if kind == "noun" else None, "senses": senses[:8] if any(senses) else None,
                }.items() if v}
                yield word, reading, kind, meanings[:8], rank, more
    # In the table of very many verbs: the auxiliary they take ("er løbet").
    shared = Counter(form for form, _, _ in listed)
    forms.update((*at, " ".join(tags)) for at, tags in listed.items() if shared[at[0]] <= 12)


_SWAHILI_FORM_OF = re.compile(r".* form of -(\w+)\.?$")
_PERSONS = {"first-person", "second-person", "third-person"}
_CJK = re.compile(r"[\u3400-\u9fff]")

# -- looking up ----------------------------------------------------------------

_local = threading.local()


class _Rows(list[tuple[Any, ...]]):
    def fetchall(self) -> list[tuple[Any, ...]]:
        return self

    def fetchone(self) -> tuple[Any, ...] | None:
        return self[0] if self else None


class _Reader:
    """An installed dictionary. One that turns out to be broken (a power cut,
    a bad disk) has no words from then on: `usable` says so, and the app offers
    to download it again."""

    def __init__(self, file: Path, stamp: int) -> None:
        self._key = (str(file), stamp)
        self._conn = sqlite3.connect(f"{file.resolve().as_uri()}?mode=ro", uri=True)

    def execute(self, sql: str, values: Sequence[Any] = ()) -> _Rows:
        try:
            return _Rows(self._conn.execute(sql, values))
        except sqlite3.DatabaseError as exc:
            code = getattr(exc, "sqlite_errorcode", None)
            if code is None:
                broken = "decode" in str(exc)
            else:
                broken = code & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_IOERR)
            if not broken:
                raise
            _log.warning("the dictionary %s is damaged: %s", self._key[0], exc)
            _damaged.add(self._key)
            return _Rows()

    def close(self) -> None:
        self._conn.close()


def _open(learning: str, reading: str) -> _Reader | None:
    """This thread's connection; reopened when the file was replaced."""
    if not usable(learning, reading):
        return None
    file = path(learning, reading)
    try:
        stamp = file.stat().st_mtime_ns
    except OSError:
        return None
    held: dict[str, tuple[int, _Reader]] = _local.__dict__.setdefault("open", {})
    known = held.get(str(file))
    if known is not None and known[0] == stamp:
        return known[1]
    if known is not None:
        known[1].close()
    conn = _Reader(file, stamp)
    held[str(file)] = (stamp, conn)
    return conn


def look_up(learning: str, reading: str, words: list[str], limit: int = 6, written: str | None = None) -> list[dict[str, Any]]:
    """The entries of the first of `words` (the word as written, its base
    form...) that has any. `written`: the word as it is in the text; a
    dictionary that lists forms knows its base form better than we do."""
    conn = _open(learning, reading)
    if conn is None:
        return []
    for form in _with_small([written], learning) if written else []:
        if found := _by_form(conn, learning, fold(form), fold(words[0]) if words else None):
            return found[:limit]
    for word in dict.fromkeys(_with_small(words, learning)):
        if rows := _entries(conn, fold(word), limit):
            name = _about(learning, reading).get("name", "")
            found = [_entry(word, *row[1:]) for row in rows]
            for e in found if name.startswith("WikDict") else []:
                e["kind"] = _kind_name(e["kind"])
            return found
    return []


def _entries(conn: _Reader, word: str, limit: int = 20) -> list[tuple[float, str | None, str | None, str, str | None]]:
    return conn.execute(
        "SELECT rank, reading, kind, meanings, d.more FROM entries e LEFT JOIN details d ON d.id = e.more "
        "WHERE word = ? ORDER BY rank DESC, e.rowid LIMIT ?", (word, limit)
    ).fetchall()


# WikDict names the kinds of words in the language they are of.
_KINDS = [
    (re.compile(pattern), name) for pattern, name in (
        (r"nompr|(sustantivo|nombre) propio|erisnimi|rzeczowniknazwa|prénom|nom de famille|фам", "name"),
        (r"loc|redewendung|wortverbindung|espr|związek|frase", "expression"),
        (r"sprichwort|przysłowie|proverbi?o", "proverb"),
        (r"adverb|advérbio|avv|adv$|przysłówek", "adverb"),
        (r"adj|agg|прил|przymiotnik", "adjective"),
        (r"verb|czasownik|гл$", "verb"),
        (r"sub?stanti|sost|nome?$|rzeczownik|сущ", "noun"),
        (r"pr[äeé]p|pref?$|postpos", "preposition"),
        (r"pron|zaimek|мест", "pronoun"),
        (r"inter|wykrzyknik", "interjection"),
        (r"[ck]on[jgi]", "conjunction"),
        (r"num|liczebnik|числ", "number"),
        (r"abk|skrót|lyhenne|acron", "abbreviation"),
    )
]


def _kind_name(kind: str | None) -> str | None:
    if not kind:
        return None
    name = next((name for pattern, name in _KINDS if pattern.match(kind)), kind)
    gender = [g for own, g in (("masculino", "masculine"), ("femenino", "feminine")) if own in kind] if name == "noun" else []
    return f"{name}, {' or '.join(gender)}" if gender else name


def ranked(learning: str, reading: str, word: str) -> list[tuple[float, str | None]]:
    """How common each entry of exactly this word is, and its reading."""
    conn = _open(learning, reading)
    return [(row[0], row[1]) for row in _entries(conn, fold(word), 3)] if conn is not None else []


def _entry(word: str, reading: str | None, kind: str | None, meanings: str, more: str | None, form: str | None = None) -> dict[str, Any]:
    """`form`: which form of it the text has, when the dictionary says."""
    rest = json.loads(more) if more else {}
    return {
        "word": rest.pop("as", word), "reading": reading, "kind": kind, "meanings": json.loads(meanings),
        **rest, **({"form": form} if form else {}),
    }


# How much sooner an entry comes that is the base form tokens.py finds, too:
# hermana is a sister before it is of hermanar, to unite.
_SAME_BASE = 3.0


def _by_form(conn: _Reader, learning: str, written: str, base: str | None = None) -> list[dict[str, Any]]:
    """What a form can be, likeliest first: Danish "tog" is "took" before
    "train". Empty when the dictionary has no forms, or not this one."""
    try:
        found = _forms_of(conn, learning, written)
    except sqlite3.Error:
        return []
    if not found and learning in ("ko", "tr", "sw", "fi"):
        found = _without_ending(conn, learning, written)
    return [entry for _, entry in sorted(found, key=lambda f: -f[0] * (_SAME_BASE if fold(f[1]["word"]) == base else 1.0))]


def _forms_of(conn: _Reader, learning: str, written: str) -> list[tuple[float, dict[str, Any]]]:
    own = _entries(conn, written)
    # A bare Korean noun is rare, it has a particle: 작고 is "small and" (작다),
    # not "death". But 바람 is wind before "wishing".
    itself = 0.3 if learning == "ko" and (ord(written[-1]) - 0xAC00) % 28 != 16 else 3.0

    nouns = any(row[0] >= 1 and row[2] == "noun" for row in own)

    usually = _USUALLY.get(learning, {}).get(written)

    def weight(rank: float, kind: str | None, meanings: str) -> float:
        if kind == usually and rank >= 1:
            return 70.0
        if rank < 1 and re.match(r'\["(?:misspelling|ungrammatical|obsolete|nonstandard|alternative)', meanings, re.I):
            return 0.5
        if kind == "contraction" and rank < 1 and not re.search("[;:“]", meanings):
            return 5.0 if nouns else 14.0  # it says no more than of what
        if kind == "contraction":
            return 40.0
        if kind == "article":  # Swedish det is "it" before "the"
            return 45.0 if written in ("det", "den", "de") and learning in ("sv", "da", "no") else 60.0
        if kind in _PRONOUNS:
            return 50.0 if rank >= 1 or kind != "pron" else 20.0
        # The number of its meanings says little of a word like "want" (because):
        # it is everywhere, and the cloth of that name isn't.
        often = _EVERYWHERE.get(kind or "", 1.0)
        if kind == "conj" and (rank >= 3 or "..." in meanings):
            often = 1.0 if "..." in meanings and rank < 3 else 4.0
        elif kind == "verb" and rank >= 8:  # to be, to have, to do: not "a being"
            often = 1.5
        elif kind == "num" and learning != "ko":  # 해 is the sun before 10²⁰
            often = 3.0
        return rank * itself * often if rank >= 1 else rank

    # "past of løbe" says nothing beside "løbe" itself; "his" does beside "he".
    found = [(weight(row[0], row[2], row[3]), _entry(written, *row[1:])) for row in own if row[0] > 0 or row[2] in _SAY_IT]
    # A form with a page of its own is one that people come across.
    paged = {row[2] for row in own if row[0] == 0}
    for word, kind, how in conn.execute("SELECT word, kind, how FROM forms WHERE form = ?", (written,)).fetchall():
        if kind in _PRONOUNS and any(row[2] in _SAY_IT for row in own):
            continue
        found += [
            # лев is a lion, and hardly ever the short form of "left".
            (row[0] * (0.2 if how.startswith("short ") else 3.0 if kind in paged else 1.0), _entry(word, *row[1:], form=how))
            for row in _entries(conn, word) if row[0] > 0 and row[2] == kind
        ]
    return found or [(row[0], _entry(written, *row[1:])) for row in own]


_KOREAN_PARTICLES = sorted(
    "은 는 이 가 을 를 의 에 도 만 와 과 로 으로 에서 에게 에게서 한테 께 께서 까지 부터 보다 처럼 마다 조차 마저 밖에 이나 나 "
    "이란 란 이라고 라고 이랑 랑 하고 들 이다 입니다 이었습니다 였습니다 이에요 예요 에는 에도 에서는 에서도 에게는 으로는 로는 과는 와는 까지도".split(),
    key=len, reverse=True,
)


def _without_ending(conn: _Reader, learning: str, written: str) -> list[tuple[float, dict[str, Any]]]:
    """Endings no table lists. Korean glues particles to a noun: 여우가 is 여우
    (fox) + 가. Turkish stacks them: varmadan is varma + dan."""
    if learning == "sw":
        return _swahili_verb(conn, written)
    if learning == "fi":
        # talossani, in my house: talossa. talomme, our house: talo, or its
        # genitive talon. taloonsa, into their house: taloon.
        cut = [written.removesuffix(e) for e in _FINNISH_WHOSE if written.endswith(e)]
        cut += [written[:-2]] if re.search(r"(.)\1n$", written) else []  # talossaan
        shorter = [w for c in cut if len(c) > 2 for w in (c, c + "n", c + "t")]
    elif learning == "tr":
        shorter = [written[:-n] for n in range(1, 7) if len(written) - n >= 4]
    else:
        once = [written.removesuffix(p) for p in _KOREAN_PARTICLES if written.endswith(p)]
        shorter = once + [w.removesuffix(p) for w in once for p in _KOREAN_PARTICLES if w.endswith(p)]
    for word in shorter:
        found = _forms_of(conn, learning, word) if word else []
        if learning == "ko":  # 사자의 is of a lion (사자), not of "let's buy"
            found = [f for f in found if f[1]["kind"] not in ("verb", "adj")] or found
        if found:
            return found
    return _korean_verb(conn, written) if learning == "ko" else []


_FINNISH_WHOSE = ("nsa", "nsä", "mme", "nne", "ni", "si")

_KOREAN_ENDINGS = sorted(
    "고 지 지만 지요 죠 게 게요 는 는데 은데 던 던데 니 네 네요 거나 거든 도록 든지 자마자 면서 으면서 면 으면 으니 니까 으니까 려고 으려고 러 으러 "
    "습니다 습니까 을 을까 을까요 을게 을게요 은 음 기 기에 기도 겠다 겠지 겠지요 겠습니다 다고 다는 다가 다면 라고 자고 냐고 구나 군요 어 아 어요 아요 "
    "수록 을수록 는지 은지 자 세요 으세요 어서 아서 어도 아도 어야 아야".split(),
    key=len, reverse=True,
)
# The last consonant of a syllable, by its place in Unicode: ㄴ, ㄹ, ㅁ, ㅂ, ㅆ.
_KOREAN_LAST = {4, 8, 16, 17, 20}


def _korean_verb(conn: _Reader, written: str) -> list[tuple[float, dict[str, Any]]]:
    """믿었고 is 믿었다 (believed) with another ending, and 자유로워질 is of
    자유로워지다: the ending can be the last consonant of a syllable."""
    if written.endswith("히") and (found := _forms_of(conn, "ko", written[:-1] + "하다")):
        return found  # 단단히, firmly
    stems = [written.removesuffix(e) for e in _KOREAN_ENDINGS if written.endswith(e) and len(written) > len(e)]
    for stem in [written, *stems]:
        last = (ord(stem[-1]) - 0xAC00) % 28 if "가" <= stem[-1] <= "힣" else 0
        bare = [stem[:-1] + chr(ord(stem[-1]) - last)] if last in _KOREAN_LAST else []
        for s in (stem, *bare):
            tries = [s if s.endswith("다") and s != written else s + "다", *([s] if s != written else [])]
            # 믿었, 갔, and the polite 시: what the table has without them.
            tries += [s.removesuffix(x) + "다" for x in ("았", "었", "였", "겠", "시", "으시", "시겠") if s.endswith(x) and s != x]
            for word in tries:
                if found := [f for f in _forms_of(conn, "ko", word) if f[1]["kind"] in ("verb", "adj")]:
                    return [f for f in found if fold(f[1]["word"]) == word] or found
    return []


# Who, when, which one and whom, in front of a Swahili verb: a-taka-ye-m-fanya,
# "who will make him". And its infinitive: ku-zi-fikia, "to reach them".
_SWAHILI = re.compile(
    r"(?:(?:na|ta|(?:ha)?(?:ni|si|u|a|tu|m|mw|wa|i|li|ya|ki|vi|zi|ku|pa)(?:taka|na|li|ta|me|ka|ki|nge|ngali|ja|si|po))(?:ye|yo|o|lo|cho|vyo|zo|po|ko|mo)?|ku|kw|ha?(?:wa|tu|m|i|li|ya|ki|vi|zi|u))"
    r"(ni|ku|mw|m|wa|tu|i|li|ya|ki|vi|zi|u|pa|ji)?$"
)
# Endings that change who does it to whom, and what they were without.
_SWAHILI_ENDINGS = (("ishia", "isha"), ("eshea", "esha"), ("iwa", "a"), ("ewa", "a"), ("wa", "a"), ("ia", "a"), ("ea", "a"), ("ana", "a"), ("ika", "a"), ("eka", "a"), ("e", "a"), ("i", "a"))


def _swahili_verb(conn: _Reader, written: str) -> list[tuple[float, dict[str, Any]]]:
    """The longest verb this can be a form of."""
    rests = [written[i:] for i in range(1, len(written) - 2) if _SWAHILI.match(written[:i])]
    if written.endswith("e"):  # tushindane, "let's compete"
        rests += [written[len(who):] for who in ("ni", "tu", "wa", "u", "a", "m") if written.startswith(who)]
    for rest in rests:
        for word in (rest, *(rest.removesuffix(a) + b for a, b in _SWAHILI_ENDINGS if rest.endswith(a))):
            if found := [f for f in _forms_of(conn, "sw", word) if f[1]["kind"] == "verb"]:
                return found
    return []


# Languages whose base forms come from the dictionary: words are built from too
# many endings for a list.
BASE_FORMS = ("ko", "tr")


def lists_forms(learning: str, reading: str) -> bool:
    conn = _open(learning, reading)
    return conn is not None and conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'forms'").fetchone() is not None


@lru_cache(maxsize=200_000)
def _base_form(learning: str, written: str, _stamp: int) -> str | None:
    conn = _open(learning, "en")
    if conn is None:
        return None
    for form in _with_small([written], learning):
        if found := _by_form(conn, learning, fold(form)):
            return fold(found[0]["word"])
    return None


def base_form(learning: str, written: str) -> str | None:
    """The word `written` is most likely a form of; None when the dictionary
    into English isn't there or doesn't say."""
    return _base_form(learning, written, stamp(learning))


def stamp(learning: str) -> int:
    """Changes when the dictionary the words of a text are found with does."""
    try:
        return path(learning, "en").stat().st_mtime_ns if learning in ("zh", "ja", "sw", *BASE_FORMS) else 0
    except OSError:
        return 0


def segment_words() -> dict[str, int]:
    """Every Chinese word and how common it is; empty without the dictionary."""
    conn = _open("zh", "en")
    try:
        rows = conn.execute("SELECT word, freq FROM segment") if conn is not None else []
        return {word: max(freq, RARE) for word, freq in rows}
    except sqlite3.Error:  # installed by an older version
        return {}


def readings(word: str) -> list[str]:
    """The pinyin of a Chinese word, ordinary words before names."""
    conn = _open("zh", "en")
    if conn is None:
        return []
    rows = conn.execute("SELECT reading, rank FROM entries WHERE word = ? ORDER BY rank DESC, rowid", (fold(word),)).fetchall()
    # Not the one it only has inside another word: 似 is shì in 似的 alone.
    whole = [r for r, rank in rows if r and rank != 0.5]
    return list(dict.fromkeys(whole or [r for r, _ in rows if r]))


# Languages that write two nouns as one word, and what can go in between.
_COMPOUNDING = {
    "de": ("", "s", "es", "n", "en"), "nl": ("", "s", "en", "e"), "sv": ("", "s"), "da": ("", "s", "e"), "no": ("", "s", "e"),
    "fi": ("", "n"), "ko": ("",),
}


def halves(learning: str, reading: str, word: str, lemma: Callable[[str, str], str]) -> list[dict[str, Any]]:
    """The two nouns that a word the dictionary lacks is made of, with the
    longest second one: "noordenwind" is north and wind."""
    least = 1 if learning == "ko" else 3
    for at in range(least, len(word) - least + 1) if learning in _COMPOUNDING else ():
        second = [e for e in look_up(learning, reading, [word[at:], lemma(word[at:], learning)], written=word[at:]) if (e["kind"] or "").startswith("noun")]
        for between in _COMPOUNDING[learning] if second else ():
            head = word[:at].removesuffix(between)
            if len(head) < least or head + between != word[:at]:
                continue
            first = [e for e in look_up(learning, reading, [head], 20) if (e["kind"] or "").startswith(("noun", "adj"))]
            if first:
                return [first[0], second[0]]
    return []


def characters(learning: str, reading: str, word: str) -> list[dict[str, Any]]:
    """What each Chinese character of a word means by itself, and its
    readings; none for a word that is just the one, explained already."""
    conn = _open(learning, reading)
    chars = list(dict.fromkeys(c for c in word if _CJK.match(c)))
    if conn is None or not chars or (learning == "zh" and len(word) == 1):
        return []
    out = []
    for c in chars:
        if learning == "zh":
            if found := look_up(learning, reading, [c], limit=1):
                out.append({"char": c, "sounds": [found[0]["reading"]], "native": [], "meanings": found[0]["meanings"][:3]})
            continue
        try:
            row = conn.execute("SELECT sounds, native, meanings FROM kanji WHERE char = ?", (c,)).fetchone()
        except sqlite3.Error:
            return []
        if row:
            out.append({"char": c, **dict(zip(("sounds", "native", "meanings"), map(json.loads, row)))})
    return out


def same_reading(a: str, b: str) -> bool:
    return a.replace(" ", "").lower() == b.replace(" ", "").lower()


def phrases(learning: str, reading: str, before: str, word: str, after: str, limit: int = 3) -> list[dict[str, Any]]:
    """Longer entries the word is part of right here, longest first. A
    comma inside doesn't matter: 巧言、令色 is the saying 巧言令色."""
    left = re.sub(r"[\W\d_]", "", before)[-7:]
    right = re.sub(r"[\W\d_]", "", after)[:7]
    text, at, end = left + word + right, len(left), len(left) + len(word)
    spans = [
        (i, j) for i in range(at + 1) for j in range(end, len(text) + 1)
        if max(3, len(word) + 1) <= j - i <= 10 and re.search(r"[\u3400-\u9fff]", text[i:j])
    ]
    out: list[dict[str, Any]] = []
    for i, j in sorted(spans, key=lambda s: s[0] - s[1]):
        found = look_up(learning, reading, [text[i:j]], limit=1)
        if found and not any(found[0]["word"] in p["word"] for p in out):
            out += found
        if len(out) == limit:
            break
    return out


def close_all() -> None:
    """Closes this thread's connections (tests; Windows can't delete an open file)."""
    for _, conn in _local.__dict__.pop("open", {}).values():
        conn.close()
