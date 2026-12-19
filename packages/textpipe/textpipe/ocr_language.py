"""Which Tesseract model to OCR a PDF's scanned pages with.

A scan says nothing reliable about its language (a PDF's /Lang is often
just the scanner software's default), so a few pages are sampled: their
native text if they have any, else what the English model makes of them.
That is garbled in another Latin-script language, but its short function
words survive, which is what `language.detect_language` goes by. Other
scripts come out as noise, so Tesseract's own script detection (the `osd`
data, if installed) is asked first.
"""

from __future__ import annotations

import logging

from . import tesseract
from .language import detect_language

_log = logging.getLogger(__name__)

DEFAULT = "eng"
_SAMPLE_PAGES = 4
_MIN_NATIVE_CHARS = 200
_SAMPLE_DPI = 200

# `detect_language` code -> Tesseract model
MODELS = {
    "en": "eng", "de": "deu", "nl": "nld", "fr": "fra", "es": "spa", "it": "ita",
    "pt": "por", "ca": "cat", "gl": "glg", "ro": "ron", "sv": "swe", "da": "dan",
    "no": "nor", "fi": "fin", "pl": "pol", "cs": "ces", "tr": "tur", "sw": "swa",
    "ru": "rus", "uk": "ukr", "bg": "bul", "el": "ell", "he": "heb", "hi": "hin",
    "th": "tha", "ko": "kor", "ja": "jpn", "zh": "chi_sim",
}
# Close relatives, told apart by accents that the English model loses. The
# first one with data installed also stands in for one without.
_RELATIVES = (("spa", "por", "cat", "glg"), ("dan", "nor", "swe"), ("ces", "pol"), ("rus", "ukr", "bul"))
# Script named by `tesseract --psm 0` -> the model to try for it
_SCRIPT_MODELS = {
    "Cyrillic": "rus", "Greek": "ell", "Hebrew": "heb", "Devanagari": "hin",
    "Thai": "tha", "Hangul": "kor", "Korean": "kor", "Japanese": "jpn", "Han": "chi_sim",
}


def installed_model(language: str | None) -> str | None:
    """The Tesseract model for a language the user set, or None (unknown, or
    its data isn't installed), which leaves it to `detect`."""
    model = MODELS.get((language or "").split("-")[0].lower())
    try:
        return model if model in tesseract.languages() else None
    except Exception as exc:
        _log.warning("could not list Tesseract's languages: %s", exc)
        return None


def _sample_order(n: int) -> list[int]:
    """Pages from the middle of the book first: covers, title pages and
    indexes say little about its language."""
    order = [n // 2, n // 4, (3 * n) // 4, n // 3, 0]
    return list(dict.fromkeys(i for i in order if i < n))[:_SAMPLE_PAGES]


def detect(pdf) -> str:
    """The Tesseract model for `pdf` (an open pypdfium2 document): its
    language's if that is installed, else English. Never raises: a broken
    Tesseract is reported by the OCR pass itself."""
    try:
        return _detect(pdf)
    except Exception as exc:
        _log.warning("could not detect the language of the scanned pages, using English: %s", exc)
        return DEFAULT


def _among_relatives(img, model: str, installed: set[str]) -> str:
    """`model`, or the close relative the page turns out to be in when it is
    read again with the family's own models."""
    family = [m for m in next((f for f in _RELATIVES if model in f), ()) if m in installed]
    if not family:
        return model
    again = MODELS.get(detect_language(tesseract.image_to_string(img, "+".join(family))) or "")
    if again in family:
        return again
    return model if model in installed else family[0]


def _by_script(img, installed: set[str]) -> str | None:
    """The model for a page that isn't in Latin script. Only when reading the
    page with it does give text in such a language: the script detection
    alone is too unsure to switch a whole book on."""
    if "osd" not in installed:
        return None
    model = _SCRIPT_MODELS.get(tesseract.script(img) or "")
    if model is None:
        return None
    family = [m for m in next((f for f in _RELATIVES if model in f), (model,)) if m in installed]
    if not family:
        _log.warning("the scanned pages need Tesseract's %r data, which is not installed", model)
        return None
    found = MODELS.get(detect_language(tesseract.image_to_string(img, "+".join(family))) or "")
    return found if found in family else None


def _detect(pdf) -> str:
    installed = tesseract.languages()
    if not installed - {DEFAULT, "osd"}:
        return DEFAULT
    text = ""
    for i in _sample_order(len(pdf)):
        page = pdf[i]
        try:
            tp = page.get_textpage()
            native = tp.get_text_range()
            tp.close()
            img = None
            if len(native.strip()) < _MIN_NATIVE_CHARS:
                img = page.render(scale=_SAMPLE_DPI / 72.0, grayscale=True).to_pil()
        finally:
            page.close()
        if img is not None:
            model = _by_script(img, installed)
            if model is not None:
                return model
            native = tesseract.image_to_string(img, DEFAULT)
        text += "\n" + native
        model = MODELS.get(detect_language(text) or "")
        if model is None:
            continue  # a picture or a nearly empty page: look at another
        if img is not None and model != DEFAULT:
            model = _among_relatives(img, model, installed)
        if model not in installed:
            _log.warning("the scanned pages look like %r, but Tesseract has no data for it; using English", model)
            return DEFAULT
        return model
    return DEFAULT
