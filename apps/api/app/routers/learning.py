"""Language learning (#325): a book's reference text, its words, dictionaries,
the word list and its export. The work is in `app/services/learning/`.

Events, on the global topic (and the book's, for its own): `reference.changed`
{doc_id, reference, text_changed}, `words.changed` {language, lemmas} and
`learning.assets` {models?, dictionaries?}.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.config import get_docs_dir
from app.db import Database
from app.json_body import StrictJSONRoute
from app.routers.engines import _on_engine
from app.routers.phone import REMOTE_TOPIC
from app.services import bookmarks, doc_language, later_packages
from app.services.documents import fetch_doc_row
from app.services.events import GLOBAL_TOPIC
from app.services.learning import anki, assets, brief, dictionary, reference, speech, tokens, vocabulary, worker
from app.services.learning.editions import LearningEditions, language_of
from app.text_input import PlainText

router = APIRouter(route_class=StrictJSONRoute, prefix="/api", tags=["learning"])

Code = str  # a primary language subtag


def _editions(request: Request) -> LearningEditions:
    return request.app.state.editions


def _code(value: str) -> Code:
    code = doc_language.primary(value)
    if not code or not code.isalpha() or not code.isascii() or len(code) > 3:
        raise HTTPException(422, f"unknown language {value!r}")
    return code


# -- the reference text of a book ----------------------------------------------


class ReferenceSet(BaseModel):
    """Exactly one: another book, or the language to translate into."""

    reference_document_id: str | None = None
    translate_to: str | None = Field(default=None, max_length=12)


class ChaptersSet(BaseModel):
    # chapter id -> reference chapter ids; [] = has no counterpart; null = automatic
    chapters: dict[str, list[str] | None]


class MatchFix(BaseModel):
    sentence_ids: list[str] = Field(min_length=1, max_length=20)
    reference_sentence_ids: list[str] = Field(max_length=20)  # empty: no counterpart


async def _known_reference(request: Request, doc_id: str) -> dict[str, Any]:
    await fetch_doc_row(request.app.state.db, doc_id)
    state = await _editions(request).state(doc_id)
    if state is None:
        raise HTTPException(404, "this book has no reference edition")
    return state


@router.get("/learning/references")
async def list_references(request: Request) -> list[dict[str, Any]]:
    return await _editions(request).states()


@router.get("/docs/{doc_id}/reference")
async def get_reference(doc_id: str, request: Request) -> dict[str, Any] | None:
    await fetch_doc_row(request.app.state.db, doc_id)
    return await _editions(request).state(doc_id)


@router.put("/docs/{doc_id}/reference")
async def set_reference(doc_id: str, body: ReferenceSet, request: Request) -> dict[str, Any] | None:
    """Pairs a book with another edition, or has it translated. Downloads the
    model that takes when it isn't there yet."""
    db: Database = request.app.state.db
    row = await fetch_doc_row(db, doc_id)
    if (body.reference_document_id is None) == (body.translate_to is None):
        raise HTTPException(422, "give either reference_document_id or translate_to")
    own = language_of(row)
    if body.reference_document_id is not None:
        if body.reference_document_id == doc_id:
            raise HTTPException(422, "a book can't be its own reference edition")
        other = await fetch_doc_row(db, body.reference_document_id)
        language = language_of(other)
        if language is None:
            raise HTTPException(409, "set the language of that book first (Edit details)")
        if language == own:
            raise HTTPException(409, "both books are in the same language")
    else:
        language = _code(body.translate_to or "")
        if language == own:
            raise HTTPException(409, "the book already is in that language")
    await _editions(request).set(doc_id, reference_document_id=body.reference_document_id, language=language)
    return await _editions(request).state(doc_id)


@router.delete("/docs/{doc_id}/reference", status_code=204)
async def remove_reference(doc_id: str, request: Request) -> None:
    await fetch_doc_row(request.app.state.db, doc_id)
    await _editions(request).remove(doc_id)


@router.post("/docs/{doc_id}/reference/retry")
async def retry_reference(doc_id: str, request: Request) -> dict[str, Any] | None:
    await _known_reference(request, doc_id)
    await _editions(request).again(doc_id)
    return await _editions(request).state(doc_id)


@router.post("/docs/{doc_id}/reference/gaps")
async def translate_gaps(doc_id: str, request: Request) -> dict[str, Any] | None:
    """Has the machine translate what the other edition doesn't have. It does
    so by itself when the translator is downloaded already."""
    state = await _known_reference(request, doc_id)
    if state["kind"] != "edition" or state["status"] != "ready":
        raise HTTPException(409, "there is no finished pair to complete")
    await _editions(request).translate_gaps(doc_id)
    return await _editions(request).state(doc_id)


@router.get("/docs/{doc_id}/reference/text")
async def reference_text(doc_id: str, request: Request) -> Response:
    """The reference text itself (`reference.json`, see services/learning/reference.py)."""
    state = await _known_reference(request, doc_id)
    try:
        data = await asyncio.to_thread((get_docs_dir() / doc_id / reference.FILE).read_bytes)
    except FileNotFoundError:
        data = b""
    if not (data.startswith(b"{") and data.endswith(b"}")):
        # Lost or cut short (a power cut, a restored backup): made again.
        if state["status"] == "ready":
            await _editions(request).again(doc_id)
        raise HTTPException(409, "the reference text isn't ready yet")
    return Response(data, media_type="application/json", headers={"Cache-Control": "no-cache"})


@router.put("/docs/{doc_id}/reference/chapters")
async def set_reference_chapters(doc_id: str, body: ChaptersSet, request: Request) -> dict[str, Any] | None:
    state = await _known_reference(request, doc_id)
    if state["kind"] != "edition":
        raise HTTPException(409, "a translation has no chapters to match")

    def ids(doc: str) -> set[str]:
        data = json.loads((get_docs_dir() / doc / "text.json").read_text(encoding="utf-8"))
        return {c["id"] for c in data["chapters"]}

    ours, theirs = await asyncio.to_thread(ids, doc_id), await asyncio.to_thread(ids, state["reference_document_id"])
    if not set(body.chapters) <= ours or not {r for refs in body.chapters.values() for r in refs or []} <= theirs:
        raise HTTPException(422, "unknown chapter")
    await _editions(request).set_chapters(doc_id, body.chapters)
    return await _editions(request).state(doc_id)


@router.post("/docs/{doc_id}/reference/fixes", status_code=204)
async def fix_match(doc_id: str, body: MatchFix, request: Request) -> None:
    """Says by hand which sentences belong together."""
    state = await _known_reference(request, doc_id)
    if state["kind"] != "edition" or state["status"] != "ready":
        raise HTTPException(409, "the two editions aren't matched yet")
    try:
        await _editions(request).fix(doc_id, body.sentence_ids, body.reference_sentence_ids)
    except KeyError as exc:
        raise HTTPException(422, f"unknown sentence {exc.args[0]!r}") from None


# -- words ----------------------------------------------------------------------


class WordUpdate(BaseModel):
    status: Literal["learning", "known"] | None = None
    saved: bool | None = None
    surface: PlainText | None = Field(default=None, max_length=200)
    reading: PlainText | None = Field(default=None, max_length=200)
    definition: PlainText | None = Field(default=None, max_length=4000)
    note: PlainText | None = Field(default=None, max_length=4000)
    document_id: str | None = None
    sentence_id: str | None = Field(default=None, max_length=60)
    sentence: PlainText | None = Field(default=None, max_length=4000)
    reference: PlainText | None = Field(default=None, max_length=4000)
    updated_at: str | None = None


class KnownWords(BaseModel):
    language: str
    lemmas: list[str] = Field(max_length=20_000)


class WordSplit(BaseModel):
    """`parts` joined are the text: one part joins it into a word, more
    split it."""

    language: str
    parts: list[PlainText] = Field(min_length=1, max_length=20)


def _timestamp(value: str | None) -> str | None:
    if value is None:
        return None
    ts = bookmarks.normalize_ts(value)
    if ts is None:
        raise HTTPException(422, "not an ISO timestamp")
    return ts


async def _words_changed(request: Request, language: str, lemmas: list[str]) -> None:
    data = {"language": language, "lemmas": lemmas[:200]}
    await request.app.state.bus.publish(GLOBAL_TOPIC, "words.changed", data)
    await request.app.state.bus.publish(REMOTE_TOPIC, "words.changed", data)


@router.get("/docs/{doc_id}/words")
async def chapter_words(doc_id: str, request: Request, chapter: str = Query(...)) -> dict[str, Any]:
    """A chapter's words with their base forms and readings, and how each
    stands: `status` holds only the ones that aren't new."""
    db: Database = request.app.state.db
    language = language_of(await fetch_doc_row(db, doc_id))
    if language is None:
        raise HTTPException(409, "the book's language isn't known")
    try:
        found = await vocabulary.chapter_words(db, doc_id, chapter, language)
    except FileNotFoundError:
        raise HTTPException(409, "the book isn't ready yet") from None
    if found is None:
        raise HTTPException(404, f"unknown chapter {chapter!r}")
    return found


@router.get("/words/status")
async def word_status(request: Request, language: str) -> dict[str, str]:
    """base form -> learning | known, for every word that isn't new."""
    rows = await request.app.state.db.execute_fetchall(
        "SELECT lemma, status FROM words WHERE language = ? AND deleted_at IS NULL", (_code(language),)
    )
    return {r["lemma"]: r["status"] for r in rows}


@router.get("/words")
async def list_words(
    request: Request, language: str | None = None, saved: bool | None = None, updated_since: str | None = None
) -> list[dict[str, Any]]:
    """The word list; with `updated_since` everything written since (deleted
    words too), for the phone's sync."""
    return await vocabulary.list_words(
        request.app.state.db, language=_code(language) if language else None, saved=saved,
        updated_since=_timestamp(updated_since),
    )


async def _languages_read(db: Database) -> list[str]:
    row = await (await db.execute("SELECT languages_read_json FROM settings WHERE id = 1")).one()
    return json.loads(row["languages_read_json"])


def _describe_dictionary(learning: Code, reading: Code | None) -> dict[str, Any] | None:
    if reading is None:
        return None
    source = dictionary.source_for(learning, reading)
    return {
        "language": reading,
        "installed": dictionary.usable(learning, reading),
        # The small one, until the full one can be had.
        "partial": dictionary.partial(learning, reading),
        "name": source.name if source else None,
        "size_mb": source.size_mb if source else None,
    }


def _explained_in(learning: Code, reads: list[str]) -> str | None:
    """The language to explain words in: an installed dictionary beats a
    better one that isn't there yet."""
    have = [r for r in reads if dictionary.usable(learning, r)]
    into = have[0] if have else dictionary.best_reading_language(learning, reads)
    return "en" if into is None and dictionary.usable(learning, "en") else into


@router.get("/words/lookup")
async def look_up(request: Request, language: str, word: str = Query(min_length=1, max_length=200), lemma: str | None = Query(None, max_length=200),
                  explain_in: str | None = None, reading: str | None = Query(None, max_length=200),
                  before: str = Query("", max_length=60), after: str = Query("", max_length=60)) -> dict[str, Any]:
    """What a word means, in the best of the user's languages that has a
    dictionary (`explain_in` first). `reading` is how it is read here, and
    `before` and `after` what stands around it (Chinese and Japanese)."""
    db: Database = request.app.state.db
    code = _code(language)
    reads = ([_code(explain_in)] if explain_in else []) + await _languages_read(db)
    base = lemma or tokens.lemma(word, code)
    have = [r for r in reads if dictionary.usable(code, r)]
    into = _explained_in(code, reads)

    def as_read(entries: list[dict[str, Any]], how: str | None) -> list[dict[str, Any]]:
        """The entry with this reading first: 令 is lìng before líng."""
        return sorted(entries, key=lambda e: not (how and e["reading"] and dictionary.same_reading(e["reading"], how)))

    def find() -> tuple[str | None, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        if into is None:
            return None, [], [], []
        used, entries = into, []
        # A word the first dictionary lacks may be in another one that's here.
        for used in dict.fromkeys([into, *have]):
            entries = dictionary.look_up(code, used, tokens.candidates(word, base, code), written=word)
            if entries:
                break
        else:
            used = into
        entries.sort(key=brief.is_minor)  # names and letters last
        if code == "zh":
            entries = as_read(entries, reading or tokens.pinyin(word))
        elif code == "ja":
            form, grammar = tokens.japanese_form(before, word, after)
            meant = dictionary.look_up(code, used, [form]) if form else []
            # The same entry under its kanji; or the only one there is.
            same = [e["meanings"] for e in meant]
            entries = as_read(entries, reading if word == base else None)
            if grammar:  # は is no feather there, nor a tooth
                entries = [e for e in entries if re.match("particle|suffix|auxiliary|copula|conjunction", e["kind"] or "")] or entries
            else:
                entries = sorted(entries, key=lambda e: e["meanings"] not in same) or meant
        elif entries and not dictionary.lists_forms(code, used):
            # The word as it stands, too: "visto" is "seen" and from "ver", and
            # a base form can be the wrong one.
            own = dictionary.look_up(code, used, [word, word.lower()])
            entries += [e for e in own if e["word"].lower() != entries[0]["word"].lower()]
        if code == "ja":
            for e in entries:
                _fitting_first(e, word if tokens.has_kanji(word) else form if form and tokens.has_kanji(form) else None, base)
        if entries and code not in tokens.UNSPACED and tokens.in_mid_sentence(before, word, code):
            # Tomás is no "you take".
            if base == word:
                entries = [e for e in entries if e["kind"] != "verb"]
            # But el Rey is the king, also when there are people called Rey.
            called = base == word or not _ARTICLE_BEFORE.search(before)
            entries.sort(key=lambda e: e["kind"] != "name" or not called and brief.is_minor(e))
        if code == "de" and entries:
            entries.sort(key=lambda e: _german_misfit(before, word, e["kind"] or ""))
        around = dictionary.phrases(code, used, before, word, after) if code in tokens.UNSPACED and (before or after) else []
        parts: list[dict[str, Any]] = []
        if not entries and code in tokens.UNSPACED and len(word) > 1 and tokens.has_kanji(word):
            # A word the dictionary doesn't have: what it is made of. Not a name
            # in kana: アリス is no アリ (ant).
            at = 0
            while at < len(word):
                for end in range(len(word), at, -1):
                    hit = dictionary.look_up(code, into, [word[at:end]]) if end - at < len(word) else []
                    if hit:
                        parts += as_read(hit, tokens.pinyin(word[at:end]) if code == "zh" else None)[:1]
                        break
                else:
                    end = at + 1
                at = end
        if not entries and code not in ("zh", "ja"):
            for used in dict.fromkeys([into, *have, "en"]):
                parts = dictionary.halves(code, used, word, tokens.lemma)
                if parts:
                    break
            else:
                used = into
        return used, entries, parts, around

    into, entries, parts, around = await asyncio.to_thread(find)

    def shorten() -> None:
        for some in (entries, parts, around):
            brief.shorten(some, lambda w: dictionary.look_up(code, into, [w]) if into else [])

    await asyncio.to_thread(shorten)
    if into is not None and dictionary.partial(code, into):
        _get_the_rest(request, (code, into))
    shape = await asyncio.to_thread(tokens.shape, before, word, after) if code == "ja" else None
    # An unknown word's parts are explained one by one already.
    characters = await asyncio.to_thread(dictionary.characters, code, into, base) if entries and into and code in tokens.UNSPACED else []
    mark = await asyncio.to_thread(tokens.mark_in, before, word, after, code)
    return {
        "language": code,
        "word": word,
        "lemma": base,
        # "N5" to "N1", "name" or null: Japanese only.
        "mark": mark,
        # Which form of the word this is ("polite, past"): Japanese; other
        # languages have it in `entries[].form`, when their dictionary does.
        "form": shape,
        "characters": characters,
        "entries": entries,
        "parts": parts,
        # Sayings and longer words it is part of in this sentence.
        "phrases": around,
        "saved": await vocabulary.get(db, code, base),
        "dictionary": _describe_dictionary(code, into),
        # Asked for in a language there is no dictionary for (or whose
        # dictionary lacks this word): the app says so.
        "wanted_language": reads[0] if reads and into != reads[0] else None,
        "wanted_installed": bool(reads) and reads[0] in have,
    }


_ARTICLE_BEFORE = re.compile(
    r"(?<!\w)(?:el|la|los|las|un|una|del|al|le|les|une|du|des|au|il|lo|i|gli|uno|o|a|os|as|um|uma|do|da|de|het|een|den|det|en|et|ett)\s+$", re.I
)


def _german_misfit(before: str, word: str, kind: str) -> bool:
    """German says by its capital what is a noun: essen is to eat, das Essen
    the food. At the start of a sentence it says nothing."""
    noun = kind.startswith("noun") or kind == "name"
    if word[:1].islower():
        return noun
    # Sie and Ihr, to be polite, have one too.
    return re.search(r"[^\W\d_][,;]?\s+$", before) is not None and not noun and kind not in ("pron", "det", "pronoun", "determiner")


def _fitting_first(entry: dict[str, Any], written: str | None, base: str) -> None:
    """A Japanese word's meanings that go with how it is written here before
    the others: あける is "to open" as 開ける and "to dawn" as 明ける."""
    senses = entry.get("senses")
    if not written or not senses or len(senses) != len(entry["meanings"]):
        return
    # As in the text it can be a form: 開けて of 開ける.
    also = [w for w in entry.get("also", []) if w in (written, base)] or [w for w in entry.get("also", []) if w[0] == written[0]]
    if not also or len(entry["also"]) < 2:
        return

    def misfit(i: int) -> int:
        only = [*senses[i].get("only", []), *(w for n in senses[i].get("notes", []) if n.startswith("esp. ") for w in entry["also"] if w in n)]
        return 1 if not only else 0 if also[0] in only else 2

    order = sorted(range(len(senses)), key=misfit)
    entry["meanings"] = [entry["meanings"][i] for i in order]
    entry["senses"] = [senses[i] for i in order]


class WordPlace(BaseModel):
    """A word in its sentence, that sentence's translation, and the meanings
    to choose from (as `/words/lookup` gave them)."""

    before: PlainText = Field(max_length=4000)
    word: PlainText = Field(min_length=1, max_length=200)
    after: PlainText = Field(max_length=4000)
    language: str
    translation: PlainText = Field(max_length=4000)
    translation_language: str
    meanings: list[Annotated[str, Field(max_length=2000)]] = Field(default=[], max_length=80)
    meanings_language: str


@router.post("/words/in-sentence")
async def word_in_sentence(body: WordPlace) -> dict[str, Any] | None:
    """Which word of the translation says this one (in `before`, `word` and
    `after`, the whole translation), whether that is `sure`, and which of the
    meanings it is; null when nothing there is likely to."""
    from app.services.learning import in_sentence  # numpy: not at every start of the api

    code, into, explained = _code(body.language), _code(body.translation_language), _code(body.meanings_language)
    # The meanings are in another language than the translation: that one's
    # dictionary can still confirm the match.
    also = (
        await asyncio.to_thread(in_sentence.meanings_in, into, code, body.word, tokens.lemma(body.word, code)) if into != explained else None
    )
    found = await asyncio.to_thread(
        in_sentence.find, body.before + body.word + body.after, len(body.before), len(body.before) + len(body.word),
        code, body.translation, into, body.meanings, explained, also,
    )
    if found is None:
        return None
    start, end = found["start"], found["end"]
    return {
        "before": body.translation[:start], "word": body.translation[start:end], "after": body.translation[end:],
        "sure": found["sure"], "meaning": found["meaning"],
    }


class SentencePair(BaseModel):
    """Sentences and the translation of all of them together."""

    sentences: list[Annotated[PlainText, Field(max_length=4000)]] = Field(min_length=1, max_length=20)
    language: str
    translation: PlainText = Field(max_length=8000)
    translation_language: str


@router.post("/words/matches")
async def word_matches(body: SentencePair, request: Request) -> list[list[list[int]]]:
    """Which words of the sentences are which of the translation: for each
    sentence a list of [start of the word, start and end in the translation,
    1 when sure or 0 when likely]. Words are the ones of `/docs/{id}/words`."""
    from app.services.learning import in_sentence

    code = _code(body.language)
    splits = await vocabulary.splits(request.app.state.db, code)
    return await asyncio.to_thread(in_sentence.match_all, body.sentences, code, body.translation, _code(body.translation_language), splits)


@router.put("/words/{language}/{lemma:path}")
async def put_word(language: str, lemma: str, body: WordUpdate, request: Request) -> dict[str, Any]:
    if len(lemma) > 200:
        raise HTTPException(422, "that is no word")
    changes = {k: getattr(body, k) for k in body.model_fields_set if k != "updated_at"}
    if changes.get("status", "") is None or changes.get("saved", False) is None:
        raise HTTPException(422, "status and saved can't be null")
    code = _code(language)
    word = await vocabulary.put(request.app.state.db, code, lemma, changes, _timestamp(body.updated_at))
    await _words_changed(request, code, [lemma])
    return word


@router.delete("/words/{language}/{lemma:path}", status_code=204)
async def delete_word(language: str, lemma: str, request: Request, deleted_at: str | None = None) -> None:
    code = _code(language)
    if await vocabulary.delete(request.app.state.db, code, lemma, _timestamp(deleted_at)):
        await _words_changed(request, code, [lemma])


@router.post("/words/known")
async def mark_known(body: KnownWords, request: Request) -> dict[str, int]:
    """Marks every new word of `lemmas` as known."""
    code = _code(body.language)
    count = await vocabulary.mark_known(request.app.state.db, code, [w for w in body.lemmas if w and len(w) <= 200])
    await _words_changed(request, code, body.lemmas)
    return {"marked": count}


@router.put("/word-splits", status_code=204)
async def set_word_split(body: WordSplit, request: Request) -> None:
    code = _code(body.language)
    text = "".join(body.parts)
    if not all(body.parts) or len(text) > 60:
        raise HTTPException(422, "that is no word")
    async with request.app.state.db.transaction() as tx:
        await tx.execute("INSERT OR REPLACE INTO word_splits VALUES (?, ?, ?)", (code, text, json.dumps(body.parts, ensure_ascii=False)))
    await _words_changed(request, code, list(body.parts))


@router.get("/learning/books")
async def known_per_book(request: Request) -> dict[str, dict[str, Any]]:
    """How much of each book the user learns with is known words."""
    return await vocabulary.books(request.app.state.db)


# -- hearing it -------------------------------------------------------------------


@router.get("/learning/say")
async def say(request: Request, language: str, text: str = Query(min_length=1, max_length=2000), doc_id: str | None = None) -> Response:
    """A word or sentence out loud, in the book's voice if it speaks the language."""
    db: Database = request.app.state.db
    engines = request.app.state.engines
    code = _code(language)
    doc = await fetch_doc_row(db, doc_id) if doc_id else None
    try:
        engine_id, voice_id = await speech.voice_for(db, engines, code, doc)
    except speech.NoVoice:
        raise HTTPException(409, "no voice on this computer speaks this language") from None
    opus = await _on_engine(engines, engine_id, lambda: speech.clip(engines, engine_id, voice_id, text, code))
    return Response(opus, media_type="audio/ogg", headers={"Cache-Control": "no-cache"})


@router.get("/words/export/{kind}")
async def export_words(kind: Literal["apkg", "csv"], request: Request, language: str, language_name: str = Query(max_length=60), audio: bool = True) -> Response:
    """The saved words of a language as an Anki deck, with each sentence's
    audio, or as a CSV file. A sentence that can't be said is left silent."""
    db: Database = request.app.state.db
    engines = request.app.state.engines
    code = _code(language)
    words = await vocabulary.list_words(db, language=code, saved=True)
    if not words:
        raise HTTPException(409, "there are no saved words in this language")
    if kind == "csv":
        data = await asyncio.to_thread(anki.table, words)
        return Response(data, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="kotoba-words-{code}.csv"'})
    sounds: dict[tuple[str, str], bytes] = {}
    if audio:
        for w in words:
            if not w["sentence"]:
                continue
            if await request.is_disconnected():  # cancelled: the voice is free again
                return Response(status_code=499)
            doc = await (await db.execute("SELECT * FROM documents WHERE id = ?", (w["document_id"],))).fetchone()
            try:
                engine_id, voice_id = await speech.voice_for(db, engines, code, doc)
                opus = await speech.clip(engines, engine_id, voice_id, w["sentence"], code)
                sounds[(code, w["lemma"])] = await speech.to_mp3(opus)
            except speech.NoVoice:
                break
            except Exception as exc:  # noqa: BLE001 -- a deck without some audio beats none
                if not sounds:
                    raise HTTPException(503, f"The sentences couldn't be read out loud ({exc}). Export without audio, or try again.") from exc
    data = await asyncio.to_thread(anki.deck, words, sounds, language_name)
    return Response(data, media_type="application/octet-stream", headers={"Content-Disposition": f'attachment; filename="kotoba-words-{code}.apkg"'})


# -- what is downloaded ------------------------------------------------------------


@router.get("/learning/models")
async def learning_models(request: Request) -> list[dict[str, Any]]:
    return _editions(request).describe_models()


def _model(model_id: str) -> assets.Model:
    if model_id not in assets.MODELS:
        raise HTTPException(404, f"unknown model {model_id!r}")
    return assets.MODELS[model_id]


@router.put("/learning/models/{model_id}")
async def download_model(model_id: str, request: Request) -> list[dict[str, Any]]:
    _editions(request).download(_model(model_id))
    return _editions(request).describe_models()


@router.delete("/learning/models/{model_id}")
async def remove_model(model_id: str, request: Request) -> list[dict[str, Any]]:
    """Cancels its download, or deletes it (409 while a book needs it)."""
    model = _model(model_id)
    editions = _editions(request)
    # A book waiting for the download isn't using the model yet.
    stopped = await editions.cancel_download(model)
    if model in (assets.LISTENER, assets.WRITER):
        busy = any(s["status"] == "listening" and s["own_text"] == (model is assets.WRITER) for s in await request.app.state.recordings.states())
    else:
        kind = "edition" if model is assets.MATCHER else "translation"
        busy = any(
            (s["kind"] == kind and s["status"] == "running") or (model is assets.TRANSLATOR and s["stage"] == "translating")
            for s in await editions.states()
        )
    if not stopped and busy:
        raise HTTPException(409, f"The {model.name.lower()} is working on a book right now.")
    await assets.remove(model)
    return editions.describe_models()


def _dictionaries(request: Request) -> list[dict[str, Any]]:
    busy: dict[tuple[str, str], dict[str, Any]] = request.app.state.dictionary_jobs
    pairs = dict.fromkeys([*dictionary.installed(), *busy])
    out = []
    for learning, reading in pairs:
        source = dictionary.source_for(learning, reading)
        there = dictionary.usable(learning, reading)
        job = busy.get((learning, reading), {})
        out.append({
            "learning": learning, "reading": reading, "name": source.name if source else "",
            "license": source.license if source else "", "installed": there, "partial": dictionary.partial(learning, reading),
            "size_mb": round(dictionary.path(learning, reading).stat().st_size / 1e6, 1) if there else (source.size_mb if source else None),
            "progress": job.get("pct"),
            "error": job.get("error") or (None if there or job else "This version of Kotoba needs it downloaded again"),
        })
    return out


@router.get("/learning/dictionaries")
async def list_dictionaries(request: Request) -> list[dict[str, Any]]:
    return _dictionaries(request)


@router.get("/learning/dictionaries/{learning}")
async def dictionary_for(learning: str, request: Request) -> dict[str, Any] | None:
    """The dictionary a click on a word of this language uses, there or not;
    null when there is none."""
    code = _code(learning)
    return _describe_dictionary(code, _explained_in(code, await _languages_read(request.app.state.db)))


@router.put("/learning/dictionaries/{learning}/{reading}", status_code=202)
async def install_dictionary(learning: str, reading: str, request: Request) -> list[dict[str, Any]]:
    pair = (_code(learning), _code(reading))
    if dictionary.source_for(*pair) is None:
        raise HTTPException(404, "there is no dictionary for these languages")
    _install(request, pair)
    return _dictionaries(request)


# How long after a try the full dictionary is tried again.
_AGAIN_S = 3600.0


def _get_the_rest(request: Request, pair: tuple[str, str]) -> None:
    """The full dictionary, whose site was down when it was asked for."""
    if time.monotonic() - request.app.state.dictionary_tries.get(pair, -_AGAIN_S) >= _AGAIN_S:
        _install(request, pair, quietly=True)


def _install(request: Request, pair: tuple[str, str], quietly: bool = False) -> None:
    """Starts it, unless it is being done. `quietly`: a failure is no news."""
    app = request.app
    jobs = app.state.dictionary_jobs
    if pair in jobs and "error" not in jobs[pair]:
        return
    app.state.dictionary_tries[pair] = time.monotonic()
    jobs[pair] = {"pct": 0.0}

    async def tell(*event: Any) -> None:
        if len(event) == 2 and pair in jobs:
            jobs[pair]["pct"] = round(event[1], 1)
        await app.state.bus.publish(GLOBAL_TOPIC, "learning.assets", {"dictionaries": _dictionaries(request)})

    async def run() -> None:
        try:
            await later_packages.wait()  # the Chinese one is sorted with jieba
            await worker.run(dictionary.install, *pair, str(dictionary.path(*pair)), on_event=tell)
            jobs.pop(pair, None)
        except worker.JobFailed as exc:
            if quietly:
                jobs.pop(pair, None)
            else:
                jobs[pair] = {"error": str(exc)}
        await tell()

    jobs[pair]["task"] = task = asyncio.create_task(run())
    app.state.background_tasks.add(task)
    task.add_done_callback(app.state.background_tasks.discard)


@router.delete("/learning/dictionaries/{learning}/{reading}")
async def remove_dictionary(learning: str, reading: str, request: Request) -> list[dict[str, Any]]:
    """Cancels its download, or deletes it."""
    pair = (_code(learning), _code(reading))
    jobs = request.app.state.dictionary_jobs
    # Stays in `jobs` until it is over: asked for again meanwhile, there would be two.
    if (task := jobs.get(pair, {}).get("task")) is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.to_thread(dictionary.clean_up, *pair)
    jobs.pop(pair, None)
    try:
        await asyncio.to_thread(dictionary.path(*pair).unlink, missing_ok=True)
    except PermissionError:  # Windows: open in another thread
        raise HTTPException(409, "the dictionary is in use; try again in a moment") from None
    return _dictionaries(request)
