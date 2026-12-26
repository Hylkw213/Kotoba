"""Saved words for Anki: a deck (.apkg) with the sentence and its audio, or a
CSV file for any other flashcard program.

Ids are derived from the word, so importing a newer export updates the cards
that are there (and keeps their review history) instead of adding them again.
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import re
import tempfile
from pathlib import Path
from typing import Any

_MODEL_ID = 1_732_504_811
_FIELDS = ["Word", "Reading", "Meaning", "Sentence", "Translation", "Note", "Book", "Audio"]
_CSS = """
.card { font-family: sans-serif; font-size: 20px; text-align: center; color: black; background: white; }
.word { font-size: 34px; font-weight: 600; }
.reading, .book { color: #666; font-size: 16px; }
.sentence { margin-top: 24px; } .sentence b { color: #0b63c5; }
.meaning { margin-top: 12px; white-space: pre-line; } .translation { margin-top: 12px; font-style: italic; }
"""
_FRONT = '<div class="word">{{Word}}</div><div class="sentence">{{Sentence}}</div>'
_BACK = (
    '{{FrontSide}}<hr id="answer"><div class="reading">{{Reading}}</div><div class="meaning">{{Meaning}}</div>'
    '<div class="translation">{{Translation}}</div>{{#Note}}<div class="meaning">{{Note}}</div>{{/Note}}'
    '<div class="book">{{Book}}</div>{{Audio}}'
)


def _text(value: str | None) -> str:
    """As HTML, and without Anki's own marks: a book can say "[sound:...]" or
    "[latex]", which Anki would play or run."""
    return html.escape(value or "").replace("[", "&#91;")


def _marked(sentence: str, surface: str | None) -> str:
    """The sentence as HTML with the word in bold."""
    word = re.escape(surface or "")
    # By itself first: "la", not in "Hola".
    if surface and (m := re.search(rf"(?<!\w){word}(?!\w)", sentence) or re.search(word, sentence)):
        s, e = m.span()
        return f"{_text(sentence[:s])}<b>{_text(sentence[s:e])}</b>{_text(sentence[e:])}"
    return _text(sentence)


def deck(words: list[dict[str, Any]], audio: dict[tuple[str, str], bytes], language_name: str) -> bytes:
    """An .apkg. `audio`: MP3 by (language, lemma), for the words that have it."""
    import genanki

    model = genanki.Model(
        _MODEL_ID, "Kotoba word", fields=[{"name": f} for f in _FIELDS],
        templates=[{"name": "Word", "qfmt": _FRONT, "afmt": _BACK}], css=_CSS,
    )
    name = f"Kotoba::{language_name}"
    deck_id = 1 << 30 | int(hashlib.sha1(name.encode()).hexdigest()[:7], 16)
    made = genanki.Deck(deck_id, name)
    with tempfile.TemporaryDirectory(prefix="kotoba-anki-") as tmp:
        media = []
        for w in words:
            key = (w["language"], w["lemma"])
            sound = ""
            if key in audio:
                file = Path(tmp) / f"kotoba-{hashlib.sha1('/'.join(key).encode()).hexdigest()[:16]}.mp3"
                file.write_bytes(audio[key])
                media.append(str(file))
                sound = f"[sound:{file.name}]"
            plain = [w["lemma"], w["reading"], w["definition"]]
            made.add_note(genanki.Note(
                model=model,
                fields=[
                    *(_text(v) for v in plain), _marked(w["sentence"] or "", w["surface"]),
                    *(_text(w[k]) for k in ("reference", "note", "document_title")), sound,
                ],
                guid=genanki.guid_for("kotoba", *key),
            ))
        package = genanki.Package(made)
        package.media_files = media
        out = Path(tmp) / "deck.apkg"
        package.write_to_file(str(out))
        return out.read_bytes()


def table(words: list[dict[str, Any]]) -> bytes:
    """A CSV with a header row, in UTF-8 with a BOM so Excel reads it right."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Word", "Reading", "Meaning", "Sentence", "Translation", "Note", "Book", "Language"])
    for w in words:
        row = [w["lemma"], w["reading"], w["definition"], w["sentence"], w["reference"], w["note"], w["document_title"], w["language"]]
        # A cell that starts like a formula is run by a spreadsheet.
        writer.writerow([f"'{v}" if (v or "")[:1] in ("=", "+", "-", "@", "\t", "\r") else v or "" for v in row])
    return b"\xef\xbb\xbf" + out.getvalue().encode("utf-8")
