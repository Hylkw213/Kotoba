"""Language detection and normalization for document content.

This module provides two main functions:

1. `normalize_language_tag`: Normalizes language codes from various formats
   (BCP-47, ISO-639-1/2/3, underscores, mixed case) to a canonical form:
   - Lowercase 2-letter base code (e.g., "en", "es")
   - Optional uppercase 2-letter region code after hyphen (e.g., "en-US")
   - Hyphen separator (e.g., "en-US", not "en_US")

2. `detect_language`: Heuristic language detection, no model or download.
   Non-Latin scripts are recognised from their characters (Devanagari ->
   hi, kana -> ja, Han -> zh, Hangul -> ko, Greek, Hebrew, Thai, and
   Cyrillic split into ru/uk/bg by stopwords). Latin-script text is scored
   against per-language stopword lists.

   The Latin list covers more languages than any engine speaks (de, nl,
   sv, da, no, ca, gl, ro, pl, cs, fi, tr, sw next to en/es/fr/it/pt): a
   Dutch book must come back "nl", not be forced onto the nearest
   supported language (its "de"/"en" made it look French; Catalan looked
   Spanish, Galician Portuguese, Swedish Spanish). Callers decide what a
   language without a voice means (Kotoba: no automatic voice switch).

Limitations:
- Short texts (< 20 tokens) can't be told apart and return None.
- Close relatives (da/no/sv, gl/pt, ca/es) are told apart by their
  function words; a passage short on them may come back None.
- Other Devanagari languages (Marathi, Nepali) are reported as "hi", and
  Arabic-script text (ar/fa/ur) as None.
- Texts with high stopword overlap (e.g., mixed-language passages) may
  fail to meet score confidence thresholds.
"""

from __future__ import annotations

import re
from functools import cache
from itertools import islice

# Maps 3-letter ISO 639-2/T codes to 2-letter ISO 639-1 codes
_LANG_3_TO_2 = {
    # English, Spanish, French, Italian, Portuguese, Hindi
    "eng": "en",
    "spa": "es",
    "fra": "fr",
    "fre": "fr",  # alternate form for French
    "ita": "it",
    "por": "pt",
    "hin": "hi",
    # German, Japanese, Chinese (for expansion)
    "deu": "de",
    "ger": "de",  # alternate form for German
    "jpn": "ja",
    "zho": "zh",
    "chi": "zh",  # alternate form for Chinese
    # Every other language the detector or a voice model knows, so an EPUB
    # tagged "nld" or "swe" gets its language instead of None.
    "nld": "nl", "dut": "nl",
    "dan": "da",
    "swe": "sv",
    "nor": "no", "nob": "no", "nno": "no",
    "fin": "fi",
    "pol": "pl",
    "ces": "cs", "cze": "cs",
    "ron": "ro", "rum": "ro",
    "rus": "ru",
    "ukr": "uk",
    "bul": "bg",
    "tur": "tr",
    "kor": "ko",
    "swa": "sw", "swh": "sw",
    "cat": "ca",
    "glg": "gl",
    "ell": "el", "gre": "el",
    "heb": "he",
    "tha": "th",
}

# Two-letter codes that name the same language as the one the voice models
# use: Norwegian Bokmal/Nynorsk are "no" to every model, "iw" is old Hebrew.
_LANG_ALIASES = {"nb": "no", "nn": "no", "iw": "he"}

# Languages the Latin-script stopword scoring can return (Hindi is found by
# its script instead, see `_SCRIPT_RANGES`).
_SUPPORTED_LANGS = {"en", "es", "fr", "it", "pt", "hi"}

# Per-language stopword sets (30-60 very frequent function words each)
_STOPWORDS = {
    "en": {
        "the", "and", "of", "to", "in", "is", "that", "it", "for", "was",
        "with", "as", "on", "at", "from", "by", "this", "have", "or", "be",
        "an", "has", "are", "been", "which", "you", "all", "not", "but",
        "their", "his", "her", "can", "will", "would", "could", "should",
        "do", "does", "did", "may", "might", "must", "shall", "such",
    },
    "es": {
        "el", "la", "de", "que", "y", "en", "los", "del", "las", "por",
        "con", "para", "una", "su", "al", "lo", "como", "más", "o", "pero",
        "este", "uno", "le", "ya", "ese", "ha", "sí", "porque", "esta",
        "son", "entre", "está", "cuando", "muy", "sin", "sobre", "ser",
        "tiene", "también", "me", "hasta", "hay", "donde", "han", "quién",
    },
    "fr": {
        "le", "la", "les", "de", "des", "et", "en", "un", "une", "du",
        "que", "qui", "est", "pour", "par", "avec", "on", "ne", "pas",
        "se", "il", "elle", "ce", "ça", "je", "tu", "nous", "vous",
        "mon", "son", "leur", "mais", "ou", "si", "plus", "moins", "très",
        "bien", "où", "comment", "quel", "quelque", "sans", "donc", "même",
    },
    "it": {
        "il", "la", "di", "che", "e", "un", "una", "per", "non", "con",
        "da", "si", "in", "lo", "è", "a", "le", "dei", "gli",
        "se", "ho", "ha", "sono", "sei", "siamo", "siete", "hanno",
        "mi", "ti", "ci", "vi", "lui", "lei", "loro", "questo", "quello",
        "su", "dal", "dalla", "al", "alla", "così", "anche", "come",
        "più", "meno", "molto", "quanto", "chi", "dove", "quando",
    },
    "pt": {
        "o", "a", "de", "que", "e", "do", "da", "em", "um", "uma",
        "para", "com", "não", "os", "as", "dos", "das", "mais", "por",
        "é", "está", "são", "estão", "sido", "ser", "tem", "tinha",
        "temos", "tenho", "tinham", "tenha", "tenham",
        "ele", "ela", "eles", "elas", "eu", "tu", "nós", "vós",
        "meu", "teu", "seu", "nosso", "vosso", "este", "esse", "aquele",
    },
    "hi": {
        # Hindi stopwords using Devanagari script
        "का", "और", "है", "की", "में", "को", "कर", "से", "हैं",
        "यह", "था", "हो", "हूँ", "हूं", "होंगे", "होंगी", "होगा",
        "होगी", "होता", "होती", "हुआ", "हुई", "हुए", "करना",
        "करे", "करो", "किया", "किए", "करेगा", "करेगी", "करेंगे",
        "नहीं", "ना", "न", "या", "एक", "ऐसे", "जो", "वह",
        "इस", "उस", "कोई", "कुछ", "जब", "कभी", "जहाँ", "वहाँ",
    },
}

# Latin-script languages no engine speaks yet, scored alongside the ones
# above so their books are labelled correctly instead of being pulled onto
# the closest supported language. Each list leans on the words that tell
# it apart from its neighbours (ca/es, gl/pt, nl/de, da/no/sv, cs/pl).
_STOPWORDS.update({
    "de": {
        "der", "die", "das", "und", "ist", "nicht", "ein", "eine", "zu", "den",
        "mit", "sich", "des", "auf", "für", "im", "dem", "es", "von", "sie",
        "er", "war", "ich", "auch", "als", "wie", "noch", "nach", "aus", "bei",
        "um", "wenn", "nur", "oder", "aber", "dass", "wird", "vor", "zum",
        "über", "hat", "haben", "wir", "ihr", "ihn", "ihm", "sein", "seine",
        "einer", "einem", "eines", "kann", "man", "schon", "zur", "wurde",
    },
    "nl": {
        "de", "het", "een", "en", "van", "is", "dat", "niet", "ik", "je",
        "te", "zijn", "op", "met", "hij", "zij", "ze", "was", "voor", "er",
        "aan", "om", "als", "ook", "maar", "door", "bij", "uit", "dan", "tot",
        "nog", "naar", "wat", "wel", "geen", "al", "hem", "haar", "mijn",
        "hun", "deze", "die", "dit", "worden", "werd", "heeft", "hebben",
        "kan", "zou", "toen", "waar", "zich", "nu", "kwam", "wordt",
    },
    "sv": {
        "och", "att", "det", "som", "en", "på", "är", "av", "för", "med",
        "till", "den", "har", "inte", "jag", "om", "ett", "var", "han", "hon",
        "de", "så", "men", "från", "vid", "kan", "eller", "sig", "sin",
        "sitt", "hade", "när", "nu", "skulle", "också", "efter", "under",
        "detta", "vara", "vi", "mig", "honom", "henne", "dem", "ut", "upp",
    },
    "da": {
        "og", "at", "det", "som", "en", "på", "er", "af", "for", "med",
        "til", "den", "har", "ikke", "jeg", "om", "et", "var", "han", "hun",
        "de", "så", "men", "fra", "ved", "kan", "eller", "sig", "sin", "sit",
        "havde", "når", "nu", "skulle", "også", "efter", "under", "dette",
        "være", "vi", "mig", "ham", "hende", "dem", "ud", "op", "hvad", "noget",
        "meget", "blev",
    },
    "no": {
        "og", "at", "det", "som", "en", "på", "er", "av", "for", "med",
        "til", "den", "har", "ikke", "jeg", "om", "et", "var", "han", "hun",
        "de", "så", "men", "fra", "ved", "kan", "eller", "seg", "sin", "sitt",
        "hadde", "når", "nå", "skulle", "også", "etter", "under", "dette",
        "være", "vi", "meg", "ham", "henne", "dem", "ut", "opp", "hva", "noe",
        "mye", "ble",
    },
    "ca": {
        "el", "la", "els", "les", "de", "i", "que", "en", "un", "una",
        "per", "amb", "no", "es", "del", "al", "com", "però", "més", "o",
        "va", "van", "seu", "seva", "aquest", "aquesta", "ha", "hi", "ho",
        "li", "ja", "molt", "quan", "també", "fins", "sense", "sobre",
        "perquè", "ell", "ella", "són", "era", "està", "tot", "dels", "pels",
        "ni", "ningú", "d", "l",
    },
    "gl": {
        "o", "a", "os", "as", "de", "e", "que", "en", "un", "unha", "do",
        "da", "dos", "das", "no", "na", "nun", "nunha", "ao", "á", "co",
        "coa", "polo", "pola", "non", "xa", "moi", "cando", "el", "ela",
        "lle", "lles", "son", "está", "ten", "isto", "iso", "aquí", "tamén",
        "pero", "se", "mais", "como", "ou", "ata", "despois", "sen", "dunha",
        "ningún", "ningunha", "algo",
    },
    "ro": {
        "și", "în", "de", "la", "cu", "nu", "că", "o", "un", "pe", "din",
        "a", "se", "este", "sunt", "pentru", "mai", "care", "ce", "cel",
        "cea", "dar", "sau", "fost", "era", "lui", "ei", "el", "ea", "au",
        "am", "ca", "într", "după", "până", "foarte", "acest", "această",
        "iar", "le", "îl", "îi", "să",
    },
    "pl": {
        "i", "w", "nie", "na", "się", "z", "że", "do", "to", "jest", "jak",
        "o", "po", "ale", "co", "tak", "za", "od", "jego", "jej", "był",
        "była", "są", "by", "już", "tylko", "czy", "ze", "dla", "mnie",
        "go", "mu", "ich", "przez", "pod", "który", "która", "które",
        "jeszcze", "bardzo", "żeby", "gdy", "kiedy",
    },
    "cs": {
        "a", "se", "na", "v", "je", "že", "to", "s", "z", "do", "o", "i",
        "ale", "jako", "jsem", "jsou", "byl", "byla", "bylo", "by", "jeho",
        "její", "už", "jen", "tak", "pro", "po", "od", "které", "který",
        "která", "co", "když", "nebo", "také", "tam", "ani", "si", "mu",
        "jsme", "není", "aby", "jak",
    },
    "fi": {
        "ja", "on", "ei", "se", "että", "oli", "hän", "en", "ole", "mutta",
        "kun", "niin", "jo", "myös", "tai", "kuin", "hänen", "minä", "sinä",
        "me", "he", "joka", "mikä", "tämä", "tuo", "nyt", "vain", "sitten",
        "vielä", "olen", "ovat", "olla", "sen", "hänet", "jotka", "mitä",
    },
    "tr": {
        "bir", "ve", "bu", "da", "de", "için", "ile", "ne", "çok", "o",
        "ama", "gibi", "daha", "var", "mi", "ben", "sen", "ki", "olarak",
        "kadar", "sonra", "her", "şey", "değil", "olan", "onu", "ona",
        "diye", "yok", "en", "kendi", "şu", "nasıl",
    },
    # Kitten speaks Swahili.
    "sw": {
        "na", "ya", "wa", "kwa", "ni", "katika", "za", "hii", "kama", "lakini",
        "au", "yake", "huo", "ile", "hiyo", "pia", "sana", "bado", "kuwa",
        "alikuwa", "walikuwa", "kwamba", "hata", "baada", "kabla", "mimi",
        "wewe", "yeye", "sisi", "wao", "hapa", "ndani", "juu", "chini",
        "kila", "sasa", "nini", "nani", "wapi", "hiki", "huyo", "zake",
        "wake", "yao", "wetu", "hakuna", "ndiyo", "hapana", "tena",
    },
})

# Cyrillic: Russian / Ukrainian / Bulgarian by function words (anything
# else in Cyrillic -- Serbian, Macedonian... -- may come back as the
# nearest of these, or None).
_CYRILLIC_STOPWORDS = {
    "ru": {
        "и", "в", "не", "на", "что", "он", "с", "как", "а", "то", "все",
        "она", "так", "его", "но", "да", "ты", "к", "у", "же", "вы", "за",
        "бы", "по", "только", "ее", "её", "мне", "было", "вот", "от", "меня",
        "еще", "ещё", "нет", "о", "из", "ему", "когда", "был", "была", "уже",
        "чтобы", "они", "это",
    },
    "uk": {
        "і", "в", "не", "на", "що", "він", "з", "як", "а", "то", "все",
        "вона", "так", "його", "але", "та", "ти", "до", "у", "же", "ви",
        "за", "би", "по", "тільки", "її", "мені", "було", "від", "мене",
        "ще", "немає", "о", "із", "йому", "коли", "був", "була", "вже",
        "щоб", "вони", "це", "й",
    },
    "bg": {
        "и", "на", "да", "се", "е", "за", "от", "не", "с", "в", "че", "по",
        "са", "той", "тя", "те", "като", "но", "което", "която", "ще",
        "беше", "един", "една", "ги", "го", "му", "още", "след", "когато",
        "някого", "нещо", "бяха", "съм",
    },
}

# Scripts that name their language outright. Checked before any word
# scoring; "Han" is decided separately (kana present -> ja, else zh).
_SCRIPT_RANGES: list[tuple[str, tuple[tuple[int, int], ...]]] = [
    ("hi", ((0x0900, 0x097F),)),  # Devanagari
    ("kana", ((0x3040, 0x30FF), (0x31F0, 0x31FF), (0xFF66, 0xFF9F))),
    ("han", ((0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0xF900, 0xFAFF))),
    ("ko", ((0xAC00, 0xD7AF), (0x1100, 0x11FF), (0x3130, 0x318F))),  # Hangul
    ("el", ((0x0370, 0x03FF), (0x1F00, 0x1FFF))),  # Greek
    ("he", ((0x0590, 0x05FF),)),  # Hebrew
    ("th", ((0x0E00, 0x0E7F),)),  # Thai
    ("cyrillic", ((0x0400, 0x04FF),)),
    ("arabic", ((0x0600, 0x06FF), (0x0750, 0x077F))),
]


# Chinese and Japanese, with their punctuation, and Thai: written without
# spaces between words.
CJK_RE = re.compile(r"[\u3000-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")
_THAI_RE = re.compile(r"[\u0e00-\u0e7f]")
# How many letters take about as long to say as an English word does.
_CJK_PER_WORD = 2.3
_THAI_PER_WORD = 5.5


_CJK = CJK_RE.pattern[1:-1]
# Chinese puts these among its characters; they are in no CJK block.
_CJK_COMPANY = "\u2014\u2018\u2019\u201c\u201d\u2026\u00b7"
_LINE_END_RE = re.compile(
    rf"(?<=[{_CJK}])[ \t\r]*\n[ \t\r\n]*(?=[{_CJK}{_CJK_COMPANY}])(?!\u3000)|(?<=[{_CJK_COMPANY}])[ \t\r]*\n[ \t\r\n]*(?=[{_CJK}])(?!\u3000)"
)


def join_lines(text: str) -> str:
    """Takes out the line ends within Chinese and Japanese: these are written
    without spaces, so one isn't the end of a word ("\u660e\n\u767d"). Korean has spaces
    and isn't among them."""
    return _LINE_END_RE.sub("", text)


def one_line(text: str) -> str:
    """A title or a name on one line, however it is wrapped and indented in
    the file."""
    return " ".join(join_lines(text).split())


_CJK_CHAPTER_RE = re.compile(
    r"\u7b2c\s*[0-9\uff10-\uff19\u3007\u96f6\u4e00\u4e8c\u4e24\u5169\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d\u5341\u767e\u5343\u5eff\u5345]+\s*"
    r"(?P<word>[\u7ae0\u8a71\u8bdd\u56de\u90e8\u5dfb\u5377\u7bc0\u8282\u7de8\u7f16\u7bc7\u96c6])(?:(?P<rest>[\s\u3000:\uff1a\u3001\u300c\u300e\u3010].*))?"
)


def cjk_chapter(line: str) -> re.Match[str] | None:
    """A line that is a chapter's number, with or without its title: \u7b2c\u4e8c\u56de.
    `word` is what it counts, `rest` the title."""
    line = line.strip()
    if len(line) > 60 or line.endswith(("\u3002", "\uff0c", "\u3001", "\uff1b", "\uff1a")):
        return None
    return _CJK_CHAPTER_RE.fullmatch(line)


def is_cjk(text: str) -> bool:
    """Whether most of `text` is Chinese or Japanese writing."""
    return 2 * len(CJK_RE.findall(text)) > len(text)


def spoken_length(text: str) -> float:
    """How long `text` is to say, in letters: a Chinese or Japanese character
    takes about as long as 2.5 of them."""
    return len(text) + 1.5 * len(CJK_RE.findall(text))


def count_words(text: str) -> int:
    """The words in `text`, by its spaces. Without spaces (Chinese, Japanese,
    Thai): as many as take that long to say, since the listening time is
    estimated from this."""
    cjk, thai = len(CJK_RE.findall(text)), len(_THAI_RE.findall(text))
    if not cjk and not thai:
        return len(text.split())
    rest = _THAI_RE.sub(" ", CJK_RE.sub(" ", text))
    return round(len(rest.split()) + cjk / _CJK_PER_WORD + thai / _THAI_PER_WORD)


def normalize_language_tag(raw: str | None) -> str | None:
    """Normalize language codes from various formats to canonical form.

    Accepts BCP-47, ISO-639-1 (2-letter), ISO-639-2/T (3-letter) codes in
    various formats:
    - Different cases: "EN", "En", "en" -> "en"
    - With region: "en-US", "en_US", "EN-US" -> "en-US"
    - 3-letter codes: "eng" -> "en", "eng-USA" -> "en-US"

    Returns:
    - Lowercase 2-letter code if no region: "en", "es", "fr", "it", "pt", "hi", "de", "ja", "zh"
    - Lowercase 2-letter + hyphen + uppercase 2-letter region: "en-US", "pt-BR"
    - None for: invalid/garbage input, "und" (undetermined), empty/whitespace,
      codes that are too long or obviously invalid (e.g., "xx-yy-zz-ww", "english")
    """
    if not raw:
        return None

    raw = raw.strip()
    if not raw:
        return None

    # Reject obviously invalid forms: full words, too many components
    if len(raw) > 10 or raw == "undetermined" or raw == "und":
        return None

    # Common full-word language names that are garbage
    if raw.lower() in ("english", "spanish", "french", "italian", "portuguese", "hindi"):
        return None

    # Normalize separators: convert underscores to hyphens
    normalized = raw.replace("_", "-").lower()

    # Split into parts
    parts = normalized.split("-")

    if not parts or not parts[0]:
        return None

    lang_code = parts[0].strip()
    region_code = (parts[1].strip() if len(parts) > 1 else None)

    # Reject if too many parts (e.g., "xx-yy-zz-ww")
    if len(parts) > 2 or any(part for part in parts[2:]):
        return None

    # If lang_code is 3 letters, try to map it to 2-letter code
    if len(lang_code) == 3:
        lang_code = _LANG_3_TO_2.get(lang_code)
        if not lang_code:
            return None
    elif len(lang_code) != 2:
        # Not 2 or 3 letters, invalid
        return None
    lang_code = _LANG_ALIASES.get(lang_code, lang_code)

    # Validate region code if present
    if region_code:
        if len(region_code) != 2:
            return None
        # Return with uppercase region code
        return f"{lang_code}-{region_code.upper()}"

    return lang_code


@cache  # a book has few distinct letters, and this runs for 20,000 of them
def _script_of(char: str) -> str | None:
    cp = ord(char)
    for name, ranges in _SCRIPT_RANGES:
        if any(lo <= cp <= hi for lo, hi in ranges):
            return name
    return None


_WORD_RE = re.compile(r"\b\w+\b")


def _first_words(text: str, max_words: int) -> list[str]:
    """The first `max_words` words of `text`, lowercased, without reading
    the rest of a long text."""
    return [m.group().lower() for m in islice(_WORD_RE.finditer(text), max_words)]


def _best_by_stopwords(tokens: list[str], stopwords: dict[str, set[str]]) -> str | None:
    """The language whose stopwords make up the largest share of `tokens`,
    when that share is clear enough: >= 0.08, and >= 0.02 ahead of the
    runner-up."""
    scores = sorted(
        ((lang, sum(1 for t in tokens if t in words) / len(tokens)) for lang, words in stopwords.items()),
        key=lambda kv: kv[1],
        reverse=True,
    )
    best_lang, best_score = scores[0]
    second_score = scores[1][1] if len(scores) > 1 else 0.0
    if best_score >= 0.08 and (best_score - second_score) >= 0.02:
        return best_lang
    return None


def detect_language(text: str, *, max_words: int = 4000) -> str | None:
    """Detect language from text using script detection and stopword analysis.

    Strategy:
    1. Count letters by script. If >= 30% are in one non-Latin script that
       names a language, return it: Devanagari "hi", Hangul "ko", Greek
       "el", Hebrew "he", Thai "th"; Han/kana "ja" when any kana is
       present, else "zh". Cyrillic is scored by Russian/Ukrainian/Bulgarian
       stopwords; Arabic script returns None (ar/fa/ur look alike here).
    2. Otherwise, tokenize the first max_words lowercase words and score
       every Latin-script language in `_STOPWORDS` by the fraction of
       tokens in its stopword set -- including languages no engine speaks,
       so they are named rather than mistaken for a neighbour.
    3. Return the best language only if:
       - Best score >= 0.08 AND
       - Best score - second-best score >= 0.02 AND
       - Tokenized at least 20 words
    4. Return None for ambiguous or short texts

    Args:
        text: The text to analyze
        max_words: Maximum number of words to analyze (default 4000)

    Returns:
        An ISO 639-1 code ("en", "es", "nl", "ja"...) or None
    """
    if not text:
        return None

    text = text.strip()
    if not text:
        return None

    # Script census over (at most) the first ~20k letters.
    counts: dict[str, int] = {}
    letter_count = 0
    for char in text:
        if not char.isalpha():  # the same as Unicode category L*, but faster
            continue
        letter_count += 1
        script = _script_of(char)
        if script:
            counts[script] = counts.get(script, 0) + 1
        if letter_count >= 20000:
            break

    if letter_count:
        cjk = counts.get("han", 0) + counts.get("kana", 0)
        if cjk / letter_count >= 0.30:
            return "ja" if counts.get("kana", 0) else "zh"
        for script in ("hi", "ko", "el", "he", "th"):
            if counts.get(script, 0) / letter_count >= 0.30:
                return script
        if counts.get("arabic", 0) / letter_count >= 0.30:
            return None
        if counts.get("cyrillic", 0) / letter_count >= 0.30:
            tokens = _first_words(text, max_words)
            if len(tokens) < 20:
                return None
            return _best_by_stopwords(tokens, _CYRILLIC_STOPWORDS)

    # Tokenize: split on whitespace/punctuation, take first max_words
    tokens = _first_words(text, max_words)

    if len(tokens) < 20:
        return None

    return _best_by_stopwords(tokens, _STOPWORDS)


# So close that the wrong one can win on a page of names.
_LOOKALIKES = {frozenset(("no", "da"))}


def label_is_wrong(label: str, found: str) -> bool:
    """Whether a file's own language tag loses from the language its text is
    in. A PDF printed from a browser has the browser's language, and
    converters fill in their user's. Only for a tag `detect_language` could
    have found itself: it takes Afrikaans for Dutch."""
    own, other = label.split("-")[0].lower(), found.split("-")[0].lower()
    known = {*_STOPWORDS, *_CYRILLIC_STOPWORDS, "hi", "ko", "el", "he", "th", "ja", "zh"}
    return own != other and own in known and frozenset((own, other)) not in _LOOKALIKES
