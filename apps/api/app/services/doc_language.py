"""A document's language, and picking a voice that speaks it.

textpipe already works out the language at extraction time
(`textpipe.language`: the EPUB/PDF metadata tag if there is one, else a
stopword guess for en/es/fr/it/pt/hi) and writes it to `text.json`. This
module copies it onto the `documents` row (`documents.language`, so the
library and player can show it without reading text.json) and, on a
book's FIRST extraction, swaps the default voice for one that speaks the
book's language -- a Spanish book shouldn't start out read by an American
English voice.

Languages are compared by primary subtag only ("en-GB" matches "en",
"pt-BR" matches "pt"): an English book read by a British voice is not a
mismatch.

Each chapter has its own `language` in text.json too (a bilingual book's
Spanish chapters say "es" while the book says "en"); the reader shows the
chapters whose language differs from the book's. That is display only:
the book is still read by one voice.

`LANGUAGE_VERSION` marks rows whose language has been worked out (NULL =
not yet; `language` itself stays NULL when it couldn't be detected), so the
startup backfill handles each old document once:
  1: `documents.language` set;
  2: text.json's chapters carry `language` as well;
  3: re-detected with the detector that knows more languages than the
     ones with voices. The older one only knew en/es/fr/it/pt/hi and
     forced other books onto them (Dutch read as French, Catalan as
     Spanish...), so a stored one of those six is replaced when the new
     detector names a language it didn't know.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

import aiosqlite

_log = logging.getLogger(__name__)

LANGUAGE_VERSION = 3

# What the detector before LANGUAGE_VERSION 3 could answer: a stored one of
# these may be a misreading of a language it didn't know.
_OLD_DETECTOR_LANGUAGES = {"en", "es", "fr", "it", "pt", "hi"}



# Codes for a language the voice models call by another code: a Norwegian
# EPUB says "nb"/"nn", every model says "no". Also covers books stored with
# those tags before textpipe mapped them (textpipe.language._LANG_ALIASES).
_ALIASES = {"nb": "no", "nn": "no", "iw": "he"}


def primary(tag: str | None) -> str | None:
    """"pt-BR" -> "pt", "nb-NO" -> "no"; None/"" -> None."""
    if not tag:
        return None
    p = tag.replace("_", "-").split("-")[0].lower() or None
    return _ALIASES.get(p, p) if p else None


def same_language(a: str | None, b: str | None) -> bool:
    return primary(a) is not None and primary(a) == primary(b)


def backfill_text_json(doc_dir: Path, stored_language: str | None, *, has_row_language: bool) -> str | None:
    """Re-detects each chapter's `language` in an older text.json with
    the current detector (rewritten in place, atomically, unless a
    re-extraction replaced the file meanwhile), and returns the language
    the document should have:

    - the one already on its row (`has_row_language`, i.e. it was worked
      out before), else the one its extraction stored in text.json, else
      the one detected now;
    - except that one of the old detector's six languages gives way when
      the current detector names a language the old one didn't know (a
      Dutch book stored as "fr" becomes "nl"). A metadata tag like "en"
      on a mostly-Spanish book stays: both are languages the old detector
      knew, so nothing says the stored one is a misreading.
    """
    from textpipe.pipeline import detect_languages
    from textpipe.types import DocumentText, PipelineOptions

    path = doc_dir / "text.json"
    mtime = path.stat().st_mtime_ns
    data = json.loads(path.read_text(encoding="utf-8"))
    raw_chapters = data.get("chapters") or []

    text = DocumentText.model_validate(data)
    # Only the running text: front matter, notes, captions and tables can
    # be in another language than the chapter (a Latin epigraph...).
    opts = PipelineOptions(skip_captions=True, skip_footnotes=True, skip_tables=True, skip_front_matter=True, skip_references=True)
    detected = detect_languages(text.chapters, text.blocks, opts, None)

    if any(raw.get("language", "absent") != ch.language for raw, ch in zip(raw_chapters, text.chapters)):
        for raw, ch in zip(raw_chapters, text.chapters):
            raw["language"] = ch.language
        tmp = path.with_suffix(".json.lang-tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        if path.stat().st_mtime_ns == mtime:
            os.replace(tmp, path)
        else:  # re-extracted while we worked: its text.json is newer and complete
            tmp.unlink(missing_ok=True)

    if has_row_language:
        language = stored_language
    elif "language" in data:
        language = data["language"]
    else:
        language = detected
    if (
        primary(language) in _OLD_DETECTOR_LANGUAGES
        and detected is not None
        and primary(detected) not in _OLD_DETECTOR_LANGUAGES
    ):
        return detected
    return language


def pick_voice(
    voices: list[dict[str, Any]],
    language: str | None,
    current_voice_id: str | None,
    preferred_voice_id: str | None = None,
) -> str | None:
    """A voice id from `voices` (an engine's voice list) that speaks
    `language`, or None when no switch is needed or possible: the language
    is unknown, the current voice already speaks it, or the engine has no
    voice for it. `preferred_voice_id` (Settings' voice for this language)
    wins when the engine still has it and it speaks the language; otherwise
    an installed preset beats one still to download (a preset downloads on
    first use, so either works), in the engine's catalog order. Blends are
    picked only as the preferred voice, never on their own."""
    if primary(language) is None:
        return None
    current = next((v for v in voices if v.get("id") == current_voice_id), None)
    if current is not None and same_language(current.get("language", "en-US"), language):
        return None
    preferred = next((v for v in voices if v.get("id") == preferred_voice_id), None)
    if preferred is not None and same_language(preferred.get("language", "en-US"), language):
        return preferred["id"]
    matching = [
        v for v in voices if not v.get("blend") and same_language(v.get("language", "en-US"), language)
    ]
    if not matching:
        return None
    installed = [v for v in matching if v.get("installed", True)]
    return (installed or matching)[0]["id"]


async def auto_pick_voice(db: aiosqlite.Connection, engines: Any, doc_id: str, language: str | None) -> str | None:
    """Switches a freshly extracted document to a voice in its language,
    when it is still on the app's default engine and voice (i.e. nobody
    chose one for it). Returns the new voice id, or None if nothing
    changed. Best effort: an engine that can't be asked for its voices
    (not started yet, unreachable) just means no switch. Doesn't commit.

    The document's own engine is asked first. When it has no voice in the
    language (Kokoro and a Dutch book), the voice models that are on are
    asked in catalog order (ADR 0038), and the book moves to the first one
    that has such a voice: engine and voice both change."""
    if engines is None or primary(language) is None:
        return None
    cur = await db.execute(
        "SELECT d.engine_id, d.voice_id, s.default_engine_id, s.default_voice_id, s.preferred_voices_json, "
        "s.enabled_engines_json FROM documents d LEFT JOIN settings s ON s.id = 1 WHERE d.id = ?",
        (doc_id,),
    )
    row = await cur.fetchone()
    if row is None or not row["engine_id"]:
        return None
    if row["default_engine_id"] is not None and (
        row["engine_id"] != row["default_engine_id"] or row["voice_id"] != row["default_voice_id"]
    ):
        return None  # chosen by hand (or the defaults moved on since upload)
    try:
        preferred_all = json.loads(row["preferred_voices_json"] or "{}")
        if not isinstance(preferred_all, dict):
            preferred_all = {}
    except (ValueError, AttributeError):
        preferred_all = {}

    def preferred_for(engine_id: str) -> str | None:
        by_lang = preferred_all.get(engine_id)
        return by_lang.get(primary(language)) if isinstance(by_lang, dict) else None

    try:
        voices = await engines.voices(row["engine_id"])
    except Exception:
        _log.debug("no voices for %s; not picking a voice for %s", row["engine_id"], doc_id, exc_info=True)
        return None  # can't tell whether it speaks the language: leave it
    current = next((v for v in voices if v.get("id") == row["voice_id"]), None)
    if current is not None and same_language(current.get("language", "en-US"), language):
        return None
    voice_id = pick_voice(voices, language, row["voice_id"], preferred_for(row["engine_id"]))
    if voice_id is not None:
        await db.execute("UPDATE documents SET voice_id = ? WHERE id = ?", (voice_id, doc_id))
        _log.info("document %s is in %s: voice %s -> %s", doc_id, language, row["voice_id"], voice_id)
        return voice_id

    # Another engine that is on and speaks the language.
    try:
        enabled = set(json.loads(row["enabled_engines_json"] or "[]"))
    except (ValueError, TypeError, IndexError, KeyError):
        enabled = set()
    for engine_id, cfg in (getattr(engines, "configs", None) or {}).items():
        if engine_id == row["engine_id"] or (getattr(cfg, "optional", False) and engine_id not in enabled):
            continue
        try:
            other = await engines.voices(engine_id)
        except Exception:
            continue
        voice_id = pick_voice(other, language, None, preferred_for(engine_id))
        if voice_id is None:
            continue
        await db.execute("UPDATE documents SET engine_id = ?, voice_id = ? WHERE id = ?", (engine_id, voice_id, doc_id))
        _log.info(
            "document %s is in %s: %s/%s -> %s/%s",
            doc_id, language, row["engine_id"], row["voice_id"], engine_id, voice_id,
        )
        return voice_id
    return None


async def backfill(db: aiosqlite.Connection, docs_dir: Path) -> int:
    """Brings ready documents extracted before `LANGUAGE_VERSION` up to
    date: chapter languages in text.json, and `documents.language` (see
    `backfill_text_json` for when an existing one changes). Never changes
    their voice. Returns the number processed."""
    cur = await db.execute(
        "SELECT id, language, language_version FROM documents WHERE status = 'ready' "
        "AND (language_version IS NULL OR language_version < ?)",
        (LANGUAGE_VERSION,),
    )
    rows = await cur.fetchall()
    done = 0
    for row in rows:
        doc_id = row["id"]
        doc_dir = docs_dir / doc_id
        if not (doc_dir / "text.json").exists():
            continue
        has_row_language = row["language_version"] is not None
        try:
            language = await asyncio.to_thread(
                backfill_text_json, doc_dir, row["language"], has_row_language=has_row_language
            )
        except Exception:
            _log.warning("reading the languages of document %s failed", doc_id, exc_info=True)
            language = row["language"]
        await db.execute(
            "UPDATE documents SET language = ?, language_version = ? WHERE id = ?",
            (language, LANGUAGE_VERSION, doc_id),
        )
        await db.commit()
        done += 1
    return done


async def run_backfill(app) -> None:
    """Lifespan background task: never raises."""
    from app.config import get_docs_dir
    from app.services.events import GLOBAL_TOPIC

    try:
        n = await backfill(app.state.db, get_docs_dir())
        if n:
            _log.info("language backfill: %d document(s)", n)
            await app.state.bus.publish(GLOBAL_TOPIC, "settings.changed", {"reason": "language"})
    except asyncio.CancelledError:
        raise
    except Exception:
        _log.warning("language backfill failed", exc_info=True)
