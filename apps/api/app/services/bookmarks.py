"""Bookmarks and notes (`bookmarks` table, schema v24).

A bookmark anchors on a sentence id (`b<block>:s<n>`), optionally a range
(`end_sentence_id`), and carries the quote it was made on. Sentence ids are
*positional*: a re-extract renumbers everything after a changed block, so
`reanchor` re-resolves every bookmark after the new `text.json` is written
(called from `extraction._run_extraction_admitted`, next to the reading
position's reconciliation):

1. the same id, if its text (range: joined text) still equals `quote`;
2. otherwise search the new text for `quote`, nearest to the old id (block
   number, then sentence number), the next-sentence `context_hash` breaking
   ties;
3. otherwise fuzzy-match a single sentence (`difflib`, ratio >= 0.85);
4. otherwise keep the bookmark untouched and set `lost = 1` ("can't find
   this passage") rather than dropping it.

Timestamps are canonical UTC ISO strings (`now_iso`), so the `updated_at`
comparison phone sync relies on is a plain string comparison.
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite

_log = logging.getLogger(__name__)

FUZZY_MIN_RATIO = 0.85
MAX_RANGE_SENTENCES = 40


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def normalize_ts(value: str | None) -> str | None:
    """Parse any ISO timestamp (`Z` or offset; naive = UTC) into the
    canonical `now_iso` form; None for unparseable input."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _norm(text: str) -> str:
    return " ".join(text.split())


def context_hash(quote: str, next_sentence: str | None) -> str:
    return hashlib.sha1(f"{_norm(quote)}\n{_norm(next_sentence or '')}".encode()).hexdigest()


@dataclass
class Sent:
    id: str
    text: str
    chapter_title: str | None


def load_sentences(doc_dir: Path) -> list[Sent] | None:
    """Every sentence of `doc_dir/text.json` in reading order, or None when
    the file is missing/unreadable."""
    try:
        data = json.loads((doc_dir / "text.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    chapter_titles = {c["id"]: c.get("title") for c in data.get("chapters", [])}
    out: list[Sent] = []
    for block in data.get("blocks", []):
        base = block.get("char_start", 0)
        text = block.get("text", "")
        for s in block.get("sentences", []):
            piece = _norm(text[s["char_start"] - base : s["char_end"] - base])
            if piece:
                out.append(Sent(s["id"], piece, chapter_titles.get(block.get("chapter_id"))))
    return out


def _index(sentences: list[Sent]) -> dict[str, int]:
    return {s.id: i for i, s in enumerate(sentences)}


def span_quote(sentences: list[Sent], start: int, end: int) -> str:
    return " ".join(s.text for s in sentences[start : end + 1])


def describe(
    sentences: list[Sent], sentence_id: str, end_sentence_id: str | None
) -> tuple[str, str, str | None] | None:
    """`(quote, context_hash, chapter_title)` for an anchor, or None if the
    id (or range end) isn't in `sentences`."""
    idx = _index(sentences)
    i = idx.get(sentence_id)
    if i is None:
        return None
    j = idx.get(end_sentence_id, i) if end_sentence_id else i
    if j < i or j - i >= MAX_RANGE_SENTENCES:
        j = i
    quote = span_quote(sentences, i, j)
    nxt = sentences[j + 1].text if j + 1 < len(sentences) else None
    return quote, context_hash(quote, nxt), sentences[i].chapter_title


def _id_key(sentence_id: str) -> tuple[int, int]:
    m = re.fullmatch(r"b(\d+):s(\d+)", sentence_id)
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def _span_matches(sentences: list[Sent], i: int, quote: str) -> int | None:
    """End index j if sentences[i..j] joined equals `quote`."""
    acc = ""
    for j in range(i, min(len(sentences), i + MAX_RANGE_SENTENCES)):
        acc = sentences[j].text if j == i else f"{acc} {sentences[j].text}"
        if acc == quote:
            return j
        if not quote.startswith(acc):
            return None
    return None


def resolve(
    sentences: list[Sent],
    *,
    sentence_id: str,
    end_sentence_id: str | None,
    quote: str,
    ctx_hash: str,
) -> tuple[int, int] | None:
    """New `(start, end)` indexes in `sentences` for a stored anchor, or None
    when the passage can't be found (see the module docstring)."""
    quote = _norm(quote)
    if not quote or not sentences:
        return None
    idx = _index(sentences)
    # 1. same id, same text
    i = idx.get(sentence_id)
    if i is not None:
        j = _span_matches(sentences, i, quote)
        if j is not None:
            return i, j
    # 2. exact text elsewhere, nearest to the old position; context breaks ties
    old = _id_key(sentence_id)
    first = quote.split(" ", 1)[0]
    found: list[tuple[int, int, int]] = []
    for k, s in enumerate(sentences):
        if not s.text.startswith(first) or not quote.startswith(s.text):
            continue
        j = _span_matches(sentences, k, quote)
        if j is not None:
            found.append((k, j, 0))
    if found:
        def rank(c: tuple[int, int, int]) -> tuple[int, int, int]:
            k, j, _ = c
            nxt = sentences[j + 1].text if j + 1 < len(sentences) else None
            ctx_miss = 0 if context_hash(quote, nxt) == ctx_hash else 1
            bk = _id_key(sentences[k].id)
            return (ctx_miss, abs(bk[0] - old[0]), abs(bk[1] - old[1]))

        k, j, _ = min(found, key=rank)
        return k, j
    # 3. fuzzy, single sentences only
    if end_sentence_id is None or end_sentence_id == sentence_id:
        best: tuple[float, int] | None = None
        for k, s in enumerate(sentences):
            if abs(len(s.text) - len(quote)) > max(10, len(quote) * 0.3):
                continue
            sm = difflib.SequenceMatcher(None, quote, s.text, autojunk=False)
            if sm.real_quick_ratio() < FUZZY_MIN_RATIO or sm.quick_ratio() < FUZZY_MIN_RATIO:
                continue
            r = sm.ratio()
            if r >= FUZZY_MIN_RATIO:
                bk = _id_key(s.id)
                score = r - 0.001 * (abs(bk[0] - old[0]) + abs(bk[1] - old[1])) / 100
                if best is None or score > best[0]:
                    best = (score, k)
        if best is not None:
            return best[1], best[1]
    return None


async def reanchor(db: aiosqlite.Connection, doc_id: str, doc_dir: Path) -> int:
    """Re-resolve every live bookmark of `doc_id` against the doc's
    (freshly written) `text.json`. Returns how many rows changed. Does not
    commit (the caller's transaction does)."""
    cur = await db.execute(
        "SELECT * FROM bookmarks WHERE document_id = ? AND deleted_at IS NULL", (doc_id,)
    )
    rows = await cur.fetchall()
    if not rows:
        return 0
    sentences = await asyncio.to_thread(load_sentences, doc_dir)
    if sentences is None:
        return 0
    changed = 0
    now = now_iso()
    for row in rows:
        hit = resolve(
            sentences,
            sentence_id=row["sentence_id"],
            end_sentence_id=row["end_sentence_id"],
            quote=row["quote"],
            ctx_hash=row["context_hash"],
        )
        if hit is None:
            if not row["lost"]:
                await db.execute(
                    "UPDATE bookmarks SET lost = 1, updated_at = ?, synced_at = ? WHERE id = ?",
                    (now, now, row["id"]),
                )
                changed += 1
            continue
        i, j = hit
        new_id = sentences[i].id
        new_end = sentences[j].id if j > i else None
        nxt = sentences[j + 1].text if j + 1 < len(sentences) else None
        quote = span_quote(sentences, i, j)
        new_hash = context_hash(quote, nxt)
        if (
            new_id == row["sentence_id"]
            and new_end == row["end_sentence_id"]
            and not row["lost"]
            and new_hash == row["context_hash"]
            and quote == row["quote"]
        ):
            continue
        # A fuzzy match is a reworded sentence: the old offset (seconds into
        # the old sentence) may point past the new one, so restart it.
        offset_s = row["offset_s"] if quote == row["quote"] else 0.0
        await db.execute(
            "UPDATE bookmarks SET sentence_id = ?, end_sentence_id = ?, quote = ?, context_hash = ?, "
            "chapter_title = ?, offset_s = ?, lost = 0, updated_at = ?, synced_at = ? WHERE id = ?",
            (new_id, new_end, quote, new_hash, sentences[i].chapter_title, offset_s, now, now, row["id"]),
        )
        changed += 1
    return changed
