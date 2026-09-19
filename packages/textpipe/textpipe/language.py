"""Language detection and normalization for document content.

This module provides two main functions:

1. `normalize_language_tag`: Normalizes language codes from various formats
   (BCP-47, ISO-639-1/2/3, underscores, mixed case) to a canonical form:
   - Lowercase 2-letter base code (e.g., "en", "es")
   - Optional uppercase 2-letter region code after hyphen (e.g., "en-US")
   - Hyphen separator (e.g., "en-US", not "en_US")

2. `detect_language`: Heuristic language detection via stopword analysis.
   Supports English (en), Spanish (es), French (fr), Italian (it),
   Portuguese (pt), and Hindi (hi). Uses character-set detection for
   Hindi (Devanagari) and per-language stopword scoring for others.

Limitations:
- Only detects 6 languages; returns None for all others.
- Short texts (< 20 tokens) cannot be reliably detected.
- Texts with high stopword overlap (e.g., mixed-language passages) may
  fail to meet score confidence thresholds.
"""

from __future__ import annotations

import re
import unicodedata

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
}

# Supported languages for detection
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
        "este", "uno", "le", "ya", "o", "ese", "ha", "sí", "porque", "esta",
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
        "da", "si", "in", "lo", "è", "a", "le", "dei", "dei", "gli",
        "se", "ho", "ha", "sono", "sei", "siamo", "siete", "hanno",
        "mi", "ti", "ci", "vi", "lui", "lei", "loro", "questo", "quello",
        "su", "dal", "dalla", "al", "alla", "così", "anche", "come",
        "più", "meno", "molto", "quanto", "chi", "dove", "quando", "why",
    },
    "pt": {
        "o", "a", "de", "que", "e", "do", "da", "em", "um", "uma",
        "para", "com", "não", "os", "as", "dos", "das", "mais", "por",
        "é", "está", "são", "estão", "sido", "ser", "tem", "tinha",
        "temos", "tenho", "tinha", "tinham", "tenha", "tenham",
        "ele", "ela", "eles", "elas", "eu", "tu", "nós", "vós",
        "meu", "teu", "seu", "nosso", "vosso", "este", "esse", "aquele",
    },
    "hi": {
        # Hindi stopwords using Devanagari script
        "का", "और", "है", "की", "की", "में", "को", "कर", "से", "हैं",
        "यह", "था", "हो", "हूँ", "हूं", "है", "होंगे", "होंगी", "होगा",
        "होगी", "हो", "होता", "होती", "हुआ", "हुई", "हुए", "करना",
        "करे", "करो", "किया", "किए", "करेगा", "करेगी", "करेंगे",
        "नहीं", "ना", "न", "या", "एक", "ऐसे", "जो", "यह", "वह",
        "इस", "उस", "कोई", "कुछ", "जब", "कभी", "जहाँ", "वहाँ",
    },
}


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

    # Validate region code if present
    if region_code:
        if len(region_code) != 2:
            return None
        # Return with uppercase region code
        return f"{lang_code}-{region_code.upper()}"

    return lang_code


def detect_language(text: str, *, max_words: int = 4000) -> str | None:
    """Detect language from text using stopword analysis and script detection.

    Supports: en, es, fr, it, pt, hi

    Strategy:
    1. If >= 30% of letters are Devanagari script, return "hi"
    2. Otherwise, tokenize the first max_words lowercase words
    3. Score each language by the fraction of tokens in its stopword set
    4. Return best language only if:
       - Best score >= 0.08 AND
       - Best score - second-best score >= 0.02 AND
       - Tokenized at least 20 words
    5. Return None for ambiguous or short texts

    Args:
        text: The text to analyze
        max_words: Maximum number of words to analyze (default 4000)

    Returns:
        Language code ("en", "es", "fr", "it", "pt", "hi") or None
    """
    if not text:
        return None

    text = text.strip()
    if not text:
        return None

    # Check for Devanagari script (Hindi indicator)
    devanagari_count = 0
    letter_count = 0
    for char in text:
        if unicodedata.category(char)[0] == 'L':  # Letter category
            letter_count += 1
            # Devanagari Unicode block: U+0900 - U+097F
            if 'ऀ' <= char <= 'ॿ':
                devanagari_count += 1

    if letter_count > 0 and devanagari_count / letter_count >= 0.30:
        return "hi"

    # Tokenize: split on whitespace/punctuation, take first max_words
    tokens = re.findall(r'\b\w+\b', text.lower())[:max_words]

    if len(tokens) < 20:
        return None

    # Score each language
    scores: dict[str, float] = {}
    for lang in _SUPPORTED_LANGS:
        stopwords = _STOPWORDS.get(lang, set())
        if stopwords:
            matches = sum(1 for token in tokens if token in stopwords)
            scores[lang] = matches / len(tokens)
        else:
            scores[lang] = 0.0

    # Sort by score descending
    sorted_langs = sorted(scores.items(), key=lambda x: x[1], reverse=True)

    if not sorted_langs:
        return None

    best_lang, best_score = sorted_langs[0]
    second_score = sorted_langs[1][1] if len(sorted_langs) > 1 else 0.0

    # Apply thresholds
    if best_score >= 0.08 and (best_score - second_score) >= 0.02:
        return best_lang

    return None
