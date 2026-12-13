"""Human labels for the language codes engines put on their voices.

`Voice.language` is a BCP-47-ish code ("en-US", "nl", "pt-BR"); the voice
picker groups voices under `Voice.language_label`. Kokoro carries its labels
in its own voices.json; the engines added later (Kitten, Zonos, VoxCPM2)
take them from here so the same language reads the same everywhere.
"""

from __future__ import annotations

LABELS: dict[str, str] = {
    "en-US": "American English",
    "en-GB": "British English",
    "en": "English",
    "ar": "Arabic",
    "bg": "Bulgarian",
    "cs": "Czech",
    "da": "Danish",
    "de": "German",
    "el": "Greek",
    "es": "Spanish",
    "fi": "Finnish",
    "fr": "French",
    "he": "Hebrew",
    "hi": "Hindi",
    "hu": "Hungarian",
    "id": "Indonesian",
    "it": "Italian",
    "ja": "Japanese",
    "ko": "Korean",
    "ms": "Malay",
    "nl": "Dutch",
    "no": "Norwegian",
    "pl": "Polish",
    "pt": "Portuguese",
    "pt-BR": "Brazilian Portuguese",
    "ro": "Romanian",
    "ru": "Russian",
    "sk": "Slovak",
    "sv": "Swedish",
    "sw": "Swahili",
    "th": "Thai",
    "tr": "Turkish",
    "uk": "Ukrainian",
    "vi": "Vietnamese",
    "zh": "Chinese",
}


def label(code: str) -> str:
    return LABELS.get(code) or LABELS.get(code.split("-")[0]) or code
