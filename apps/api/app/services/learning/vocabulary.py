"""The words of the languages being learned (`words` table): which are known,
which are being learned, which are saved with their sentence; and what that
says about a book ("72% of its words are known").

A word is its base form in one language. Marking "hablar" as known marks
"hablaba" too.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter, OrderedDict
from pathlib import Path
from typing import Any

import aiosqlite

from app.atomic_write import write_atomic
from app.config import get_docs_dir
from app.db import Database, Reads
from app.services import bookmarks
from app.services.learning import dictionary, tokens

COUNTS_FILE = "words.json"
_FIELDS = ("surface", "reading", "definition", "note", "document_id", "document_title", "sentence_id", "sentence", "reference")


async def splits(db: Reads, language: str) -> tokens.Splits:
    rows = await db.execute_fetchall("SELECT text, parts_json FROM word_splits WHERE language = ?", (language,))
    return {r["text"]: json.loads(r["parts_json"]) for r in rows}


def as_dict(row: aiosqlite.Row) -> dict[str, Any]:
    out = dict(row)
    out["saved"] = bool(row["saved"])
    return out


async def get(db: Reads, language: str, lemma: str) -> dict[str, Any] | None:
    cur = await db.execute(
        "SELECT * FROM words WHERE language = ? AND lemma = ? AND deleted_at IS NULL", (language, lemma)
    )
    row = await cur.fetchone()
    return as_dict(row) if row is not None else None


async def put(db: Database, language: str, lemma: str, changes: dict[str, Any], updated_at: str | None = None) -> dict[str, Any]:
    """Creates or changes a word. `changes` holds `status`, `saved` and any of
    `_FIELDS`; what it leaves out stays. A write older than the stored one
    (a phone that was offline) changes nothing."""
    now = bookmarks.now_iso()
    # A phone whose clock is ahead would win from every change after it.
    updated = min(updated_at or now, now)
    async with db.transaction() as tx:
        cur = await tx.execute("SELECT * FROM words WHERE language = ? AND lemma = ?", (language, lemma))
        old = await cur.fetchone()
        if old is not None and updated < old["updated_at"]:
            return as_dict(old)
        if old is not None and old["deleted_at"] is not None:
            old = None  # it starts over
        values: dict[str, Any] = {"status": "learning", "saved": 0}
        if old is not None:
            values = {k: old[k] for k in ("status", "saved", *_FIELDS)}
        values.update({k: v for k, v in changes.items() if k in ("status", "saved", *_FIELDS)})
        values["saved"] = int(values["saved"])
        if values.get("document_id"):
            doc = await (await tx.execute("SELECT title FROM documents WHERE id = ?", (values["document_id"],))).fetchone()
            if doc is None:
                values["document_id"] = None
            elif "document_title" not in changes:
                values["document_title"] = doc["title"]
        row = {
            "language": language, "lemma": lemma, **values,
            "created_at": old["created_at"] if old is not None else updated,
            "updated_at": updated, "deleted_at": None, "synced_at": now,
        }
        await tx.execute(
            f"INSERT OR REPLACE INTO words ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values())
        )
        cur = await tx.execute("SELECT * FROM words WHERE language = ? AND lemma = ?", (language, lemma))
        return as_dict(await cur.one())


async def delete(db: Database, language: str, lemma: str, deleted_at: str | None = None) -> bool:
    """Back to a new word."""
    now = bookmarks.now_iso()
    when = min(deleted_at or now, now)
    async with db.transaction() as tx:
        cur = await tx.execute(
            "UPDATE words SET deleted_at = ?, updated_at = ?, synced_at = ? "
            "WHERE language = ? AND lemma = ? AND deleted_at IS NULL AND updated_at <= ?",
            (when, when, now, language, lemma, when),
        )
        return cur.rowcount == 1


async def list_words(
    db: Reads, *, language: str | None = None, saved: bool | None = None, updated_since: str | None = None
) -> list[dict[str, Any]]:
    where, params = [], []
    if language is not None:
        where.append("language = ?")
        params.append(language)
    if saved is not None:
        where.append("saved = ?")
        params.append(int(saved))
    if updated_since is not None:
        where.append("synced_at >= ?")  # deleted ones too: a sync has to see them
        params.append(updated_since)
    else:
        where.append("deleted_at IS NULL")
    rows = await db.execute_fetchall(
        f"SELECT * FROM words WHERE {' AND '.join(where)} ORDER BY created_at DESC, lemma", params
    )
    return [as_dict(r) for r in rows]


async def mark_known(db: Database, language: str, lemmas: list[str]) -> int:
    """Every one of `lemmas` that has no row yet becomes known ("I know the
    rest of this chapter"). Words being learned stay so."""
    now = bookmarks.now_iso()
    async with db.transaction() as tx:
        before = (await (await tx.execute("SELECT count(*) AS n FROM words WHERE deleted_at IS NULL")).one())["n"]
        await tx.executemany(
            "INSERT INTO words (language, lemma, status, created_at, updated_at, synced_at) VALUES (?, ?, 'known', ?, ?, ?) "
            "ON CONFLICT (language, lemma) DO UPDATE SET status = 'known', saved = 0, updated_at = excluded.updated_at, "
            "synced_at = excluded.synced_at, deleted_at = NULL WHERE deleted_at IS NOT NULL",
            [(language, w, now, now, now) for w in dict.fromkeys(lemmas)],
        )
        after = (await (await tx.execute("SELECT count(*) AS n FROM words WHERE deleted_at IS NULL")).one())["n"]
    return after - before


# -- a book's words -----------------------------------------------------------

# (doc, chapter, language, text's mtime, splits) -> the answer of `chapter_words`.
_cache: OrderedDict[tuple, dict[str, Any]] = OrderedDict()
_CACHE_MAX = 64


def _text_stamp(doc_dir: Path) -> int:
    return (doc_dir / "text.json").stat().st_mtime_ns


def chapter_words_sync(doc_id: str, chapter_id: str, language: str, split: tokens.Splits) -> dict[str, Any] | None:
    """The words of one chapter: `lemmas`, and per sentence id a list of
    `[start, end, index into lemmas, reading or null]`, offsets into the
    sentence; a Japanese word with a level or a name has that as a fifth ("N3",
    "name"). None when the book has no such chapter."""
    doc_dir = get_docs_dir() / doc_id
    key = (doc_id, chapter_id, language, _text_stamp(doc_dir), dictionary.stamp(language), json.dumps(split, sort_keys=True))
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    data = json.loads((doc_dir / "text.json").read_text(encoding="utf-8"))
    if not any(c["id"] == chapter_id for c in data["chapters"]):
        return None
    index: dict[str, int] = {}
    sentences: dict[str, list[list[Any]]] = {}
    for block in data["blocks"]:
        if block["chapter_id"] != chapter_id:
            continue
        for s in block["sentences"]:
            text = block["text"][s["char_start"] - block["char_start"] : s["char_end"] - block["char_start"]]
            sentences[s["id"]] = [
                [t.start, t.end, index.setdefault(t.lemma, len(index)), t.reading, *([t.mark] if t.mark else [])]
                for t in tokens.tokenize(text, language, split)
            ]
    out = {"language": language, "lemmas": list(index), "sentences": sentences}
    _cache[key] = out
    while len(_cache) > _CACHE_MAX:
        _cache.popitem(last=False)
    return out


async def chapter_words(db: Reads, doc_id: str, chapter_id: str, language: str) -> dict[str, Any] | None:
    return await asyncio.to_thread(chapter_words_sync, doc_id, chapter_id, language, await splits(db, language))


def counts_sync(doc_id: str, language: str, split: tokens.Splits) -> dict[str, int]:
    """How often each word stands in the book, kept in its folder."""
    doc_dir = get_docs_dir() / doc_id
    made_from = [tokens.VERSION, language, _text_stamp(doc_dir), dictionary.stamp(language), json.dumps(split, sort_keys=True)]
    try:
        saved = json.loads((doc_dir / COUNTS_FILE).read_text(encoding="utf-8"))
        if saved["made_from"] == made_from:
            return saved["counts"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    data = json.loads((doc_dir / "text.json").read_text(encoding="utf-8"))
    counts: Counter[str] = Counter()
    for block in data["blocks"]:
        # Spoken text only: a reference list says nothing about how hard a book is.
        if block["kind"] in ("text", "title", "section-header", "list-item"):
            counts.update(t.lemma for t in tokens.tokenize(block["text"], language, split))
    write_atomic(
        doc_dir / COUNTS_FILE, json.dumps({"made_from": made_from, "counts": counts}, ensure_ascii=False, separators=(",", ":"))
    )
    return dict(counts)


def summary(counts: dict[str, int], status: dict[str, str]) -> dict[str, Any]:
    """`known`: the share of the running text that is known words, which is
    what decides how a page reads; `different`: how many words there are."""
    total = sum(counts.values())
    known = sum(n for w, n in counts.items() if status.get(w) == "known")
    learning = sum(n for w, n in counts.items() if status.get(w) == "learning")
    return {
        "known": round(known / total, 4) if total else 0.0,
        "learning": round(learning / total, 4) if total else 0.0,
        "words": total,
        "different": len(counts),
        "different_known": sum(1 for w in counts if status.get(w) == "known"),
    }


async def books(db: Database) -> dict[str, dict[str, Any]]:
    """`summary` for every book that is learned with."""
    rows = await db.execute_fetchall(
        "SELECT id, COALESCE(language_override, language) AS language FROM documents "
        "WHERE status = 'ready' AND learning = 1 AND deleted_at IS NULL"
    )
    from app.services.doc_language import primary

    out: dict[str, dict[str, Any]] = {}
    for language in {p for r in rows if (p := primary(r["language"]))}:
        ids = [r["id"] for r in rows if primary(r["language"]) == language]
        status = {
            r["lemma"]: r["status"]
            for r in await db.execute_fetchall(
                "SELECT lemma, status FROM words WHERE language = ? AND deleted_at IS NULL", (language,)
            )
        }
        split = await splits(db, language)
        for doc_id in ids:
            try:
                counts = await asyncio.to_thread(counts_sync, doc_id, language, split)
            except (OSError, ValueError):
                continue  # being read again right now
            out[doc_id] = summary(counts, status)
    return out
