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
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite

_log = logging.getLogger(__name__)

FUZZY_MIN_RATIO = 0.85
MAX_RANGE_SENTENCES = 40
MAX_ANCHOR_REPEATS = 20  # see `relocate`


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


def relocate(old: list[Sent], new: list[Sent], sentence_id: str) -> tuple[str, bool] | None:
    """Where the reading position `sentence_id` (an id in `old`) belongs in
    `new`: `(sentence id, same sentence?)`, or None when `old` doesn't have
    that id or `new` is empty.

    `resolve` has only a quote to go by; here both full texts are known, so
    the two are aligned. That tells repeated sentences apart by everything
    around them, and gives a sentence that is gone a place between its old
    neighbours (a position, unlike a bookmark, has to point somewhere)."""
    i = _index(old).get(sentence_id)
    if i is None or not new:
        return None
    a = [s.text for s in old]
    b = [s.text for s in new]
    text = a[i]
    # The usual case, and the only one that finds a passage that moved.
    if a.count(text) == 1 and b.count(text) == 1:
        return new[b.index(text)].id, True
    # Align only what differs: most of a book is the same at both ends.
    lo = 0
    while lo < min(len(a), len(b)) and a[lo] == b[lo]:
        lo += 1
    if i < lo:
        return new[i].id, True
    tail = 0
    while tail < min(len(a), len(b)) - lo and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    if i >= len(a) - tail:
        return new[i - len(a) + len(b)].id, True
    # A line repeated all over the book ("* * *") is matched next to other
    # text but not searched for by itself: that is quadratic.
    counts = Counter(b)
    sm = difflib.SequenceMatcher(
        lambda t: counts[t] > MAX_ANCHOR_REPEATS, a[lo : len(a) - tail], b[lo : len(b) - tail], autojunk=False
    )
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        i1, i2, j1, j2 = i1 + lo, i2 + lo, j1 + lo, j2 + lo
        if not i1 <= i < i2:
            continue
        if tag == "equal":
            return new[j1 + i - i1].id, True
        # Reworded (say, a repaired hyphenation)? Only looked for between the
        # same neighbours, so a short sentence can't match one far away.
        hit = resolve(new[j1:j2], sentence_id=sentence_id, end_sentence_id=None, quote=text, ctx_hash="")
        if hit is not None:
            return new[j1 + hit[0]].id, False
        near = j1 + (i - i1) * (j2 - j1) // (i2 - i1)
        return new[min(near, len(new) - 1)].id, False
    return None


ANCHOR_FILE = "position.json"  # only in a restored book that isn't read again yet


def make_anchor(doc_dir: Path, sentence_id: str) -> bytes | None:
    """What a backup without the book's text keeps of its reading position."""
    found = describe(load_sentences(doc_dir) or [], sentence_id, None)
    if found is None:
        return None
    return json.dumps({"sentence_id": sentence_id, "quote": found[0], "context_hash": found[1]}).encode()


def relocate_by_anchor(doc_dir: Path, new: list[Sent], sentence_id: str) -> tuple[str, bool] | None:
    """`relocate` for a book restored without its old text. None when there is
    no (usable) anchor, it is about another position, or the sentence is gone."""
    try:
        a = json.loads((doc_dir / ANCHOR_FILE).read_text(encoding="utf-8"))
        if a["sentence_id"] != sentence_id:
            return None
        quote = _norm(a["quote"])
        hit = resolve(new, sentence_id=sentence_id, end_sentence_id=None, quote=quote, ctx_hash=str(a["context_hash"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return (new[hit[0]].id, new[hit[0]].text == quote) if hit else None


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
