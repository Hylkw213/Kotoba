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

The user can correct the language in "Edit details"
(`documents.language_override`, NULL = automatic). It then goes for the
whole book, chapters included, wherever the detected one is used. English
text is normalized differently (numbers spelled out...), so `set_override`
also updates the stored chunks; only the ones whose spoken text changes
lose their audio.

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
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any


from app.atomic_write import temp_beside, write_atomic
from app.config import card_later_engines
from app.db import Database, Transaction
from app.models import LanguageImpact
from app.services import audio_locations, audio_store, book_checks, chunk_store, mixed_voices, pronunciation, shutdown, unsettled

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
        with temp_beside(path) as tmp:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            # Not if it was re-extracted while we worked: that text.json is newer and complete.
            if path.stat().st_mtime_ns == mtime:
                os.replace(tmp, path)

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
    first use, so either works), in the engine's catalog order. Voices
    the user made are picked only as the preferred voice, never on their own."""
    if primary(language) is None:
        return None
    current = next((v for v in voices if v.get("id") == current_voice_id), None)
    if current is not None and same_language(current.get("language", "en-US"), language):
        return None
    preferred = next((v for v in voices if v.get("id") == preferred_voice_id), None)
    if preferred is not None and same_language(preferred.get("language", "en-US"), language):
        return preferred["id"]
    matching = [
        v
        for v in voices
        if not v.get("blend") and not v.get("made") and same_language(v.get("language", "en-US"), language)
    ]
    if not matching:
        return None
    installed = [v for v in matching if v.get("installed", True)]
    return (installed or matching)[0]["id"]


def effective(row: Any) -> str | None:
    """A `documents` row's language: the user's choice, else the detected one."""
    return row["language_override"] or row["language"]


def _retag(doc_dir: Path, override: str | None, detected: str | None) -> tuple[list[dict[str, Any]], set[str]]:
    """The book's chunks as they are with `override` (None = automatic: each
    chapter's own language, else `detected`, as textpipe does), and the ids
    of those whose spoken text differs from now. Reads only."""
    from textpipe.normalize import normalize

    chunks = [dict(c) for c in chunk_store.load_chunks_from_dir_sync(doc_dir)]
    by_chapter: dict[str, str | None] = {}
    if override is None:
        text = json.loads((doc_dir / "text.json").read_text(encoding="utf-8"))
        by_chapter = {ch["id"]: ch.get("language") for ch in text.get("chapters") or []}
    changed: set[str] = set()
    for c in chunks:
        old, new = c.get("language"), override or by_chapter.get(c["chapter_id"]) or detected
        c["language"] = new
        # Compared with today's normalizer on both sides: a chunk stored by an
        # older one must not lose its audio over an unrelated difference.
        now = normalize(c["text"], new).text
        if now != normalize(c["text"], old).text:
            c["normalized_text"] = now
            c["text_hash"] = pronunciation.chunk_hash(now)
            changed.add(c["id"])
    return chunks, changed


async def impact(row: Any, doc_dir: Path, override: str | None) -> LanguageImpact:
    """What `set_override` would do to the book's audio."""
    try:
        _, changed = await asyncio.to_thread(_retag, doc_dir, override, row["language"])
        chunks = await asyncio.to_thread(chunk_store.load_chunks_from_dir_sync, doc_dir)
    except FileNotFoundError:  # not extracted yet
        return LanguageImpact(changed_chunks=0, prepared_chunks=0)
    prepared = 0
    if changed and row["engine_id"] and row["voice_id"]:
        files = await audio_store.file_status_map(
            [c for c in chunks if c["id"] in changed], row["id"], row["engine_id"], row["voice_id"], audio_store.BASE_SPEED
        )
        prepared = sum(s == "ready" for s in files.values())
    return LanguageImpact(changed_chunks=len(changed), prepared_chunks=prepared)


_locks: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}


def lock(doc_id: str) -> asyncio.Lock:
    """Held while a book's language changes, and while an extraction begins and
    takes the language it reads in: in between it would take the old one."""
    loop = asyncio.get_running_loop()
    held = _locks.get(doc_id)
    if held is None or held[0] is not loop:
        held = _locks[doc_id] = (loop, asyncio.Lock())
    return held[1]


class BeingRead(Exception):
    """The book is being extracted, so its language can't change now."""


def change_note(doc_dir: Path) -> Path:
    """There from before a book's text gets another language until the book says
    so too: from which choice to which, and whether parts are spoken differently
    (`unsettled` can be done before this is). Kotoba can be killed in between, and then
    the next start finishes it (`finish_changes`)."""
    return doc_dir / ".language-change"


def _read_note(doc_dir: Path) -> dict[str, Any]:
    try:
        note = json.loads(change_note(doc_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return note if isinstance(note, dict) else {}


async def set_override(db: Database, doc_dir: Path, doc_id: str, override: str | None) -> bool | None:
    """Stores the user's choice (None = automatic) and brings the chunks in
    step. Returns whether any part is now spoken differently; its audio no
    longer matches its `text_hash`, so it is made again when needed. Also when
    that was by an earlier try that failed halfway (`unsettled`). None when the
    book already had this language: only known here, after any other change."""
    async with lock(doc_id):
        # Also when Kotoba closes, or whoever asked is gone: not halfway.
        return await mixed_voices.finish(_set_override(db, doc_dir, doc_id, override))


async def _set_override(db: Database, doc_dir: Path, doc_id: str, override: str | None) -> bool | None:
    cur = await db.execute("SELECT language, language_override, status FROM documents WHERE id = ?", (doc_id,))
    row = await cur.fetchone()
    if row is None:  # deleted meanwhile
        return None
    being_read = row["status"] == "extracting"
    note = change_note(doc_dir)
    halfway = note.exists() or unsettled.marker(doc_dir).exists()  # an earlier change
    if row["language_override"] == override and (being_read or not halfway):
        return None
    if being_read:
        raise BeingRead(doc_id)
    detected = row["language"]
    noted = _read_note(doc_dir)
    changed_before = bool(noted.get("changed"))

    @contextmanager
    def replacing(path: Path, before: list[int], changed: set[str]) -> Iterator[None]:
        # The lock: not halfway through giving a part another voice.
        with chunk_store.unless_changed(path, before, audio_store.AUDIO_DELETE_LOCK):
            if changed:
                unsettled.mark(doc_dir, sorted(changed))
            yield

    def put(chunks: list[dict[str, Any]], before: list[int], changed: set[str]) -> None:
        write_atomic(note, json.dumps({
            "from": row["language_override"], "to": override, "changed": changed_before or bool(changed),
        }))
        try:
            chunk_store.write_dir_sync(doc_dir, chunks, lock=replacing(doc_dir / "chunks.json", before, changed))
        except Exception:  # still the old text: nothing to finish, except an earlier one
            if noted:
                write_atomic(note, json.dumps(noted))
            else:
                note.unlink(missing_ok=True)
            raise

    def write() -> set[str]:
        path = doc_dir / "chunks.json"
        while True:
            try:
                before = chunk_store.stamp(path)
                chunks, changed = _retag(doc_dir, override, detected)
                put(chunks, before, changed)
                return changed.union(unsettled.parts(doc_dir))
            except FileNotFoundError:  # not extracted yet: the extraction uses it
                return set()
            except chunk_store.ChangedMeanwhile:
                continue  # its text was brought up to date (`startup_repairs`): not back to the old

    from app.services import generation

    changed = await asyncio.to_thread(write)
    async with db.transaction() as tx:
        await tx.execute("UPDATE documents SET language_override = ? WHERE id = ?", (override, doc_id))
        await tx.executemany(
            "DELETE FROM chunk_audio WHERE doc_id = ? AND chunk_id = ?", [(doc_id, c) for c in sorted(changed)]
        )
        if (changed or changed_before) and await _is_downloaded(tx, doc_id):
            # Its changed parts are made again. Stored at once with the
            # language: after a kill in between nothing would tell.
            await generation.revoice_tx(tx, doc_id)
    try:
        note.unlink(missing_ok=True)
    except OSError:  # it was stored, so the next start only removes it
        _log.warning("couldn't remove %s", note, exc_info=True)
    if changed:
        await unsettled.settle(db, doc_id, doc_dir)
    else:
        await mixed_voices.settle_doc(db, doc_id)
    return bool(changed) or changed_before


async def _is_downloaded(db: Database | Transaction, doc_id: str) -> bool:
    row = await (await db.execute("SELECT audio_mode FROM documents WHERE id = ?", (doc_id,))).fetchone()
    return row is not None and row["audio_mode"] == "full"


async def follow_change(app: Any, doc_id: str, changed: bool | None) -> None:
    """What comes after `set_override`, which returned `changed`."""
    from app.services import generation

    if changed is None:
        return
    if changed:
        # Not from the chunks it read before (#226).
        app.state.scheduler.text_changed(doc_id)
        if await _is_downloaded(app.state.db, doc_id):
            await generation.after_revoice(app, doc_id, True)
        app.state.recordings.text_changed(doc_id)
    await app.state.editions.language_changed(doc_id)


async def _finish_change(db: Database, doc_dir: Path, doc_id: str) -> bool | None:
    note = change_note(doc_dir)
    async with lock(doc_id):
        asked = _read_note(doc_dir)
        if "from" not in asked or "to" not in asked:  # changed again just now, or damaged
            note.unlink(missing_ok=True)
            return None
        rows = list(await db.execute_fetchall(
            "SELECT language_override FROM documents WHERE id = ? AND deleted_at IS NULL", (doc_id,)
        ))
        if not rows:
            return None  # in the trash: once it is back
        if rows[0]["language_override"] != asked["from"]:  # stored, or chosen differently since
            note.unlink(missing_ok=True)
            return None
        return await mixed_voices.finish(_set_override(db, doc_dir, doc_id, asked["to"]))


async def finish_changes(app: Any, docs_dir: Path) -> None:
    """Finishes the language changes that Kotoba was killed in. At the start."""
    for note in await asyncio.to_thread(lambda: list(docs_dir.glob("*/.language-change"))):
        doc_id = note.parent.name
        try:
            await follow_change(app, doc_id, await _finish_change(app.state.db, note.parent, doc_id))
        except BeingRead:
            pass  # the next start
        except Exception:
            _log.warning("finishing the language change of document %s failed", doc_id, exc_info=True)


@dataclass(frozen=True)
class VoiceChoice:
    """A document's new voice, and the one it replaces."""

    old_engine_id: str
    old_voice_id: str | None
    engine_id: str
    voice_id: str


async def store_voice(tx: Transaction, doc_id: str, choice: VoiceChoice) -> bool:
    """Switches the document to `choice`, unless it got another voice since
    that was made (the user picked one while the engines were asked)."""
    cur = await tx.execute(
        "UPDATE documents SET engine_id = ?, voice_id = ? WHERE id = ? AND engine_id = ? AND voice_id IS ?",
        (choice.engine_id, choice.voice_id, doc_id, choice.old_engine_id, choice.old_voice_id),
    )
    return cur.rowcount == 1


def _model_downloaded(cfg: Any) -> bool:
    from app.services.voice_models import is_downloaded

    return is_downloaded(cfg)


async def choose_voice(db: Database, engines: Any, doc_id: str, language: str | None) -> VoiceChoice | None:
    """A voice in the language of a freshly extracted document, when it is
    still on the app's default engine and voice (i.e. nobody chose one for
    it); None to leave it as it is. Best effort: an engine that can't be
    asked for its voices (not started yet, unreachable) just means no
    switch. Asks the engines over HTTP, so never inside a transaction:
    `store_voice` applies the answer.

    A voice the user chose for the language in Settings (`preferred_voices`,
    on any engine that can take the book) wins, the default voice's own language
    included. Otherwise the document's own engine is asked first. When it
    has no voice in the language (Kokoro and a Dutch book), the voice
    models that are downloaded are asked in catalog order (ADR 0038), and the book
    moves to the first one that has such a voice: engine and voice both
    change."""
    if engines is None or primary(language) is None:
        return None
    cur = await db.execute(
        "SELECT d.engine_id, d.voice_id, s.default_engine_id, s.default_voice_id, s.preferred_voices_json "
        "FROM documents d LEFT JOIN settings s ON s.id = 1 WHERE d.id = ?",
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

    configs = getattr(engines, "configs", None) or {}

    def is_on(engine_id: str) -> bool:
        """Can take the book: Kokoro, or a voice model that is downloaded
        (its engine starts when the book is prepared)."""
        cfg = configs.get(engine_id)
        return engine_id == row["engine_id"] or cfg is None or not getattr(cfg, "optional", False) or _model_downloaded(cfg)

    # The voice chosen for this language, the document's own engine first
    # (Settings keeps one per language, but older settings may have more).
    for engine_id in sorted(preferred_all, key=lambda e: e != row["engine_id"]):
        wanted = preferred_for(engine_id)
        if not wanted or not is_on(engine_id):
            continue
        if later := card_later_engines().get(engine_id):
            # It can't be asked, but it was when this voice was chosen.
            if _model_downloaded(later):
                if engine_id == row["engine_id"] and wanted == row["voice_id"]:
                    return None
                return VoiceChoice(row["engine_id"], row["voice_id"], engine_id, wanted)
            continue
        try:
            listed = await engines.voices(engine_id)
        except Exception:
            continue
        voice = next((v for v in listed if v.get("id") == wanted), None)
        if voice is None or not same_language(voice.get("language", "en-US"), language):
            continue
        if engine_id == row["engine_id"] and wanted == row["voice_id"]:
            return None
        _log.info(
            "document %s is in %s: %s/%s -> %s/%s (chosen for the language)",
            doc_id, language, row["engine_id"], row["voice_id"], engine_id, wanted,
        )
        return VoiceChoice(row["engine_id"], row["voice_id"], engine_id, wanted)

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
        _log.info("document %s is in %s: voice %s -> %s", doc_id, language, row["voice_id"], voice_id)
        return VoiceChoice(row["engine_id"], row["voice_id"], row["engine_id"], voice_id)

    # Another engine that is on and speaks the language.
    for engine_id in configs:
        if engine_id == row["engine_id"] or not is_on(engine_id):
            continue
        try:
            other = await engines.voices(engine_id)
        except Exception:
            continue
        voice_id = pick_voice(other, language, None, preferred_for(engine_id))
        if voice_id is None:
            continue
        _log.info(
            "document %s is in %s: %s/%s -> %s/%s",
            doc_id, language, row["engine_id"], row["voice_id"], engine_id, voice_id,
        )
        return VoiceChoice(row["engine_id"], row["voice_id"], engine_id, voice_id)
    return None


async def fit_voices(app: Any) -> int:
    """A voice in their own language for the books that were added before any
    voice here spoke it: a voice model was downloaded since, or said for the
    first time which voices it has. Only books nobody chose a voice for
    (`choose_voice`), and not a downloaded one, which would be made again.
    Returns how many changed."""
    db: Database = app.state.db
    cur = await db.execute(
        "SELECT id, language, language_override FROM documents WHERE status = 'ready' AND deleted_at IS NULL "
        "AND audio_mode IS NOT 'full'"
    )
    changed = 0
    for row in await cur.fetchall():
        if audio_locations.away(row["id"]):
            continue
        choice = await choose_voice(db, app.state.engines, row["id"], effective(row))
        if choice is None:
            continue
        async with mixed_voices.lock(app):
            async with db.transaction() as tx:
                stored = await store_voice(tx, row["id"], choice)
            if stored and choice.old_engine_id and choice.old_voice_id:
                old, new = (choice.old_engine_id, choice.old_voice_id), (choice.engine_id, choice.voice_id)
                at = await (await db.execute("SELECT position_sentence_id FROM documents WHERE id = ?", (row["id"],))).fetchone()
                await mixed_voices.change_voice(
                    app, row["id"], old, new, chunk_id=None, sentence_id=at["position_sentence_id"] if at else None
                )
        changed += stored
    return changed


async def run_fit_voices(app: Any) -> None:
    """In the background, when a model's voices become known: never raises."""
    from app.services.events import GLOBAL_TOPIC

    try:
        if n := await fit_voices(app):
            _log.info("%d book(s) got a voice in their own language", n)
            await app.state.bus.publish(GLOBAL_TOPIC, "settings.changed", {"reason": "language"})
    except Exception:
        _log.warning("choosing voices for the books' languages failed", exc_info=True)


@book_checks.with_worker
async def backfill(db: Database, docs_dir: Path) -> int:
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
            language = await book_checks.run(
                partial(backfill_text_json, doc_dir, row["language"], has_row_language=has_row_language)
            )
        except Exception as exc:
            if shutdown.is_shutting_down():
                break  # its worker was stopped along with us: the next start reads it
            if isinstance(exc, book_checks.NoAnswer):
                _log.warning("the worker reading the languages of document %s is gone; the next start reads them", doc_id)
                continue
            _log.warning("reading the languages of document %s failed", doc_id, exc_info=True)
            language = row["language"]
        async with db.transaction() as tx:
            await tx.execute(
                "UPDATE documents SET language = ?, language_version = ? WHERE id = ?",
                (language, LANGUAGE_VERSION, doc_id),
            )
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


async def being_learned(db: Database) -> list[str]:
    """The languages of the books in Learning (#325), primary subtags."""
    rows = await db.execute_fetchall(
        "SELECT DISTINCT COALESCE(language_override, language) AS language FROM documents "
        "WHERE learning = 1 AND deleted_at IS NULL"
    )
    return sorted({p for r in rows if (p := primary(r["language"]))})
