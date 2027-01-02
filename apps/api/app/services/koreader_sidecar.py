"""KOReader `.sdr` sidecar import: picks up the reading position KOReader
itself keeps next to each book in the library folder and turns it into
this app's `documents.position_sentence_id` / `reading_progress`.

KOReader (the reader running on the user's jailbroken Kindle) never syncs
through a server -- it persists per-book state in a sidecar *folder*
beside the book file, named after the book with a `.sdr` extension, and
inside it a plain Lua chunk it later `dofile()`s back:

    Steve Jobs - Isaacson, Walter (29).epub
    Steve Jobs - Isaacson, Walter (29).sdr/
        metadata.epub.lua          <- return { ["percent_finished"] = 0.31,
                                              ["last_xpointer"] = "...", ... }

So copying the Kindle's books folder into the configured library folder
brings every position
along -- this module is what reads them, and is the only place in the app
that looks inside a `.sdr` folder.

Two fields matter:

- `last_xpointer` -- crengine's DOM path to the exact resume spot, e.g.
  `/body/DocFragment[52]/body/p[28]/text().585`: the 52nd spine document,
  its `<body>`'s 28th `<p>` child, that element's first text node, char
  585. Indices are 1-based and count only same-tag siblings; a missing
  `[N]` means `[1]` (see the "Kindle export" research in the old PROGRESS.md, in git history, for the
  crengine source this was checked against). `_resolve_xpointer` walks
  the same path through the stored `source.epub` with lxml to recover the
  *text* at that spot, then finds that text among the textpipe blocks of
  the same spine document (`Block.page` is the 0-based spine index for
  EPUBs) -- matching on text rather than trusting the DOM path byte-for-
  byte, so crengine's whitespace handling / autoboxing quirks can only
  shift the landing spot by a few characters, never to the wrong chapter.
- `percent_finished` -- the fallback when the xpointer can't be resolved
  (a `.azw`/mobi sidecar with a different DOM shape, a path that doesn't
  exist in our parse of the EPUB, a cover `<svg>`/`<img>` with no text):
  mapped proportionally onto the document's global text.

The resolved sentence is snapped forward to the nearest sentence that is
actually in `chunks.json` (skippable front-matter blocks have sentences
but no chunks, and the player can only resume from a chunk).

When it runs: `services/library_sync.py` checks every ready library doc's
sidecar on each sync (startup, "Rescan now", Settings save) and
re-applies it when its mtime changed since last applied
(`documents.koreader_sidecar_mtime`), or when `RESOLVER_VERSION` is newer
than the one that produced the stored position -- so re-copying a
freshly-read Kindle folder over moves the position forward, and a fixed
resolver corrects what the old one got wrong, while an *unchanged*
sidecar never otherwise overwrites a position the user has since moved
inside this app. `services/extraction.py` applies it once more the moment a newly
imported book finishes extracting (a sync imports the file and returns
long before `text.json` exists).
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


from app.config import get_docs_dir
from app.db import Database
from app.services import chunk_store, library_io, library_scan, reading_progress

_log = logging.getLogger(__name__)

# Bump whenever `resolve_position` (or anything it calls) starts mapping a
# sidecar to a different -- better -- sentence than it used to.
#
# `apply_sidecar` normally re-reads a sidecar only when its *mtime* changed,
# so a position moved inside the app isn't dragged back by a sidecar that
# hasn't moved. The side effect is that a fix to the resolver is invisible
# on every book already imported: the sidecar is unchanged, so the wrong
# sentence recorded by the old code stays forever (this is exactly what
# happened to `Steve Jobs`, stuck two chapters early at a block start while
# the current resolver maps the same xpointer to the right sentence). A
# version stamped alongside the mtime (`documents.koreader_resolver_version`)
# makes a bump mean "re-resolve every sidecar once, even unchanged ones".
#
# 1: initial import (schema 9). 2: current.
RESOLVER_VERSION = 2


# --------------------------------------------------------------------------
# Sidecar discovery + the Lua subset KOReader writes
# --------------------------------------------------------------------------


def find_sidecar(book_path: Path) -> Path | None:
    """`book.epub` -> `book.sdr/metadata.epub.lua` if it exists. Falls back
    to any `metadata.*.lua` in the `.sdr` folder (a book KOReader saw under
    another extension -- e.g. the `.azw` copy of an `.epub`)."""
    sdr_dir = book_path.with_suffix(".sdr")
    if not sdr_dir.is_dir():
        return None
    ext = book_path.suffix.lstrip(".").lower()
    exact = sdr_dir / f"metadata.{ext}.lua"
    if exact.is_file():
        return exact
    for candidate in sorted(sdr_dir.glob("metadata.*.lua")):
        if candidate.is_file():
            return candidate
    return None


class LuaParseError(ValueError):
    pass


class _LuaParser:
    r"""Recursive-descent parser for the literal subset KOReader's
    `dump()` emits: `return { ["key"] = value, [1] = value, ... }` with
    strings (`%q`-quoted: `\\`, `\"`, `\n` as backslash-newline, `\r`,
    `\ddd`), numbers, `true`/`false`/`nil`, nested tables, and `--`
    comments. No Lua runtime needed."""

    _NUMBER = re.compile(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
    _NAME = re.compile(r"[A-Za-z_]\w*")

    def __init__(self, text: str) -> None:
        self.s = text
        self.i = 0

    def _skip_ws(self) -> None:
        s = self.s
        n = len(s)
        while self.i < n:
            c = s[self.i]
            if c in " \t\r\n":
                self.i += 1
            elif s.startswith("--", self.i):
                nl = s.find("\n", self.i)
                self.i = n if nl < 0 else nl + 1
            else:
                break

    def _peek(self) -> str:
        self._skip_ws()
        return self.s[self.i] if self.i < len(self.s) else ""

    def _expect(self, ch: str) -> None:
        if self._peek() != ch:
            raise LuaParseError(f"expected {ch!r} at offset {self.i}")
        self.i += 1

    def parse_chunk(self) -> Any:
        self._skip_ws()
        if self.s.startswith("return", self.i):
            self.i += len("return")
        value = self.parse_value()
        self._skip_ws()
        return value

    def parse_value(self) -> Any:
        c = self._peek()
        if c == "{":
            return self._parse_table()
        if c == '"' or c == "'":
            return self._parse_string(c)
        if c == "[" and self.s.startswith("[[", self.i):
            end = self.s.find("]]", self.i + 2)
            if end < 0:
                raise LuaParseError("unterminated long string")
            value = self.s[self.i + 2 : end]
            self.i = end + 2
            return value
        m = self._NUMBER.match(self.s, self.i)
        if m and m.end() > self.i:
            self.i = m.end()
            raw = m.group(0)
            return float(raw) if any(ch in raw for ch in ".eE") else int(raw)
        m = self._NAME.match(self.s, self.i)
        if m:
            self.i = m.end()
            name = m.group(0)
            if name == "true":
                return True
            if name == "false":
                return False
            if name == "nil":
                return None
            # `math.huge`-style / bare identifiers -- not something
            # KOReader writes for the fields we read; keep going.
            if name in ("inf", "nan"):
                return float(name)
            raise LuaParseError(f"unexpected identifier {name!r} at offset {self.i}")
        raise LuaParseError(f"unexpected {c!r} at offset {self.i}")

    def _parse_string(self, quote: str) -> str:
        assert self.s[self.i] == quote
        self.i += 1
        out: list[str] = []
        s = self.s
        n = len(s)
        while self.i < n:
            c = s[self.i]
            if c == quote:
                self.i += 1
                return "".join(out)
            if c == "\\":
                self.i += 1
                if self.i >= n:
                    break
                e = s[self.i]
                if e == "\n":
                    out.append("\n")
                    self.i += 1
                elif e.isdigit():
                    m = re.match(r"\d{1,3}", s[self.i :])
                    assert m is not None
                    out.append(chr(int(m.group(0))))
                    self.i += m.end()
                else:
                    out.append({"n": "\n", "r": "\r", "t": "\t", "a": "\a", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}.get(e, e))
                    self.i += 1
                continue
            out.append(c)
            self.i += 1
        raise LuaParseError("unterminated string")

    def _parse_table(self) -> Any:
        self._expect("{")
        entries: dict[Any, Any] = {}
        positional = 1
        while True:
            c = self._peek()
            if c == "}":
                self.i += 1
                break
            if c == "":
                raise LuaParseError("unterminated table")
            if c == "[" and not self.s.startswith("[[", self.i):
                self.i += 1
                key = self.parse_value()
                self._expect("]")
                self._expect("=")
                entries[key] = self.parse_value()
            else:
                m = self._NAME.match(self.s, self.i)
                save = self.i
                if m:
                    self.i = m.end()
                    if self._peek() == "=":
                        self.i += 1
                        entries[m.group(0)] = self.parse_value()
                    else:
                        self.i = save
                        entries[positional] = self.parse_value()
                        positional += 1
                else:
                    entries[positional] = self.parse_value()
                    positional += 1
            c = self._peek()
            if c in ",;":
                self.i += 1
        # A pure 1..n integer-keyed table is a Lua array: hand it back as a
        # list so callers can treat KOReader's `annotations`/`bookmarks`
        # naturally.
        if entries and all(isinstance(k, int) for k in entries) and sorted(entries) == list(range(1, len(entries) + 1)):
            return [entries[k] for k in range(1, len(entries) + 1)]
        return entries


def parse_lua(text: str) -> Any:
    return _LuaParser(text).parse_chunk()


@dataclass
class SidecarPosition:
    path: Path
    mtime: float
    percent_finished: float | None
    last_xpointer: str | None


def read_sidecar(path: Path) -> SidecarPosition | None:
    """Parses the sidecar's position fields; `None` if the file can't be
    read/parsed (logged) -- a broken sidecar just means "no position"."""
    try:
        stat = path.stat()
        data = parse_lua(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, LuaParseError, RecursionError):
        _log.warning("unreadable KOReader sidecar %s", path, exc_info=True)
        return None
    if not isinstance(data, dict):
        return None
    pct = data.get("percent_finished")
    xp = data.get("last_xpointer")
    return SidecarPosition(
        path=path,
        mtime=stat.st_mtime,
        percent_finished=float(pct) if isinstance(pct, (int, float)) else None,
        last_xpointer=xp if isinstance(xp, str) and xp else None,
    )


# --------------------------------------------------------------------------
# xpointer -> sentence id
# --------------------------------------------------------------------------

_STEP = re.compile(r"^([A-Za-z_][\w.:-]*|text\(\))(?:\[(\d+)\])?$")
_WS = re.compile(r"\s+")


def _norm(s: str) -> str:
    return _WS.sub(" ", s).strip().casefold()


@dataclass
class _XPointer:
    fragment: int  # 1-based spine document index (crengine `DocFragment[N]`)
    steps: list[tuple[str, int]]  # (tag or "text()", 1-based index) below the fragment's <body>
    offset: int


def _parse_xpointer(xp: str) -> _XPointer | None:
    path = xp.strip()
    offset = 0
    m = re.search(r"\.(\d+)$", path)
    if m:
        offset = int(m.group(1))
        path = path[: m.start()]
    parts = [p for p in path.split("/") if p]
    steps: list[tuple[str, int]] = []
    for p in parts:
        sm = _STEP.match(p)
        if not sm:
            return None
        steps.append((sm.group(1), int(sm.group(2)) if sm.group(2) else 1))
    frag_at = next((i for i, (tag, _) in enumerate(steps) if tag == "DocFragment"), None)
    if frag_at is None:
        return None
    fragment = steps[frag_at][1]
    rest = steps[frag_at + 1 :]
    # crengine's per-fragment <body> (it drops <html>/<head>); tolerate a
    # path that has it or not.
    if rest and rest[0][0].lower() == "body":
        rest = rest[1:]
    return _XPointer(fragment=fragment, steps=rest, offset=offset)


def _local_tag(el: Any) -> str:
    tag = el.tag if isinstance(el.tag, str) else ""
    return tag.rsplit("}", 1)[-1].lower()


def _element_children(el: Any) -> list[Any]:
    return [c for c in el if isinstance(c.tag, str)]


def _direct_text_nodes(el: Any) -> list[str]:
    """The element's own text children in order (`el.text` then each
    child's `.tail`), skipping whitespace-only ones -- crengine doesn't
    materialize those between block elements either."""
    nodes: list[str] = []
    if el.text and el.text.strip():
        nodes.append(el.text)
    for c in el:
        if c.tail and c.tail.strip():
            nodes.append(c.tail)
    return nodes


@dataclass
class _Needle:
    after: str  # text starting at the position
    before: str  # text just before it


def _needle_from_xpointer(body: Any, xp: _XPointer) -> _Needle | None:
    """Walks `xp.steps` from the spine document's `<body>`; returns the
    text around the pointed-at spot, or `None` if the path doesn't exist
    in our parse (or points at something with no text, e.g. a cover
    `<svg>` -- the caller then treats it as "start of this document")."""
    el = body
    for tag, index in xp.steps:
        if tag == "text()":
            nodes = _direct_text_nodes(el)
            if index - 1 >= len(nodes):
                return None
            text = nodes[index - 1]
            off = max(0, min(xp.offset, len(text)))
            return _Needle(after=text[off : off + 120], before=text[max(0, off - 120) : off])
        matches = [c for c in _element_children(el) if _local_tag(c) == tag.lower()]
        if index - 1 >= len(matches):
            return None
        el = matches[index - 1]
    # Without comments and scripts, which textpipe leaves out too.
    text = "".join(el.xpath(".//text()[not(ancestor::script or ancestor::style)]"))
    off = max(0, min(xp.offset, len(text)))
    return _Needle(after=text[off : off + 120], before=text[max(0, off - 120) : off])


def _spine_documents(book: Any) -> list[tuple[Any, bool]]:
    """`(item, counted_by_textpipe)` per spine content document of an open
    `textpipe.epub_reader.EpubBook`, in crengine's `DocFragment` order.
    textpipe skips the EPUB3 nav document when numbering `Block.page`;
    crengine doesn't, so both numberings are derived from this one list."""
    from textpipe.epub import spine_content_items

    return [(item, not item.is_nav) for item in spine_content_items(book, include_nav=True)]


def _find_in_blocks(blocks: list[dict[str, Any]], needle: _Needle) -> tuple[dict[str, Any], int] | None:
    """(block, local char index) for the first block whose text contains
    the needle -- tried longest-first so a small crengine/textpipe text
    difference near the spot still matches on a shorter prefix."""
    after = _norm(needle.after)
    before = _norm(needle.before)
    normed = [(b, _norm(b.get("text") or "")) for b in blocks if b.get("text")]
    for length in (80, 40, 20):
        probe = after[:length]
        if len(probe) < 8:
            continue
        for b, text in normed:
            idx = text.find(probe)
            if idx >= 0:
                return b, _norm_index_to_raw(b["text"], idx)
    for length in (80, 40, 20):
        probe = before[-length:]
        if len(probe) < 8:
            continue
        for b, text in normed:
            idx = text.find(probe)
            if idx >= 0:
                return b, _norm_index_to_raw(b["text"], idx + len(probe))
    return None


def _norm_index_to_raw(raw: str, norm_idx: int) -> int:
    """Maps an index into `_norm(raw)` back to an index into `raw`
    (whitespace runs collapse to one char; casefold is length-preserving
    for practical purposes)."""
    n = 0
    i = 0
    in_ws = False
    stripped_lead = True
    while i < len(raw) and n < norm_idx:
        c = raw[i]
        if c.isspace():
            if not in_ws and not stripped_lead:
                n += 1
            in_ws = True
        else:
            in_ws = False
            stripped_lead = False
            n += 1
        i += 1
    # A match at the start of a word lands on the whitespace run before it
    # (collapsed to one char in the normalized text) -- step onto the word
    # so `_sentence_at` doesn't fall back to the previous sentence.
    while i < len(raw) and raw[i].isspace():
        i += 1
    return min(i, len(raw))


def _sentence_at(block: dict[str, Any], global_char: int) -> str | None:
    sentences = block.get("sentences") or []
    if not sentences:
        return None
    for s in sentences:
        if s["char_start"] <= global_char < s["char_end"]:
            return s["id"]
    for s in reversed(sentences):
        if s["char_start"] <= global_char:
            return s["id"]
    return sentences[0]["id"]


def _snap_to_chunked(sentence_id: str, blocks: list[dict[str, Any]], chunked: set[str]) -> str | None:
    """The sentence itself if a chunk contains it, else the next one in
    document order that is (front matter / images have sentences but no
    chunks), else the previous."""
    if sentence_id in chunked:
        return sentence_id
    order = [s["id"] for b in blocks for s in (b.get("sentences") or [])]
    try:
        at = order.index(sentence_id)
    except ValueError:
        return None
    for sid in order[at + 1 :]:
        if sid in chunked:
            return sid
    for sid in reversed(order[:at]):
        if sid in chunked:
            return sid
    return None


def resolve_position(doc_dir: Path, pos: SidecarPosition) -> str | None:
    """Blocking (file I/O + EPUB parse): the `text.json`/`chunks.json`
    sentence id KOReader's position corresponds to, or `None` if the doc
    has no usable text yet or neither the xpointer nor the percentage
    could be mapped."""
    import json

    try:
        text = json.loads((doc_dir / "text.json").read_text(encoding="utf-8"))
        chunks = chunk_store.load_chunks_from_dir_sync(doc_dir)
    except (OSError, ValueError):
        return None
    blocks: list[dict[str, Any]] = text.get("blocks") or []
    if not blocks:
        return None
    chunked = {sid for c in chunks for sid in (c.get("sentence_ids") or [])}

    sentence_id: str | None = None
    if pos.last_xpointer:
        try:
            sentence_id = _resolve_xpointer(doc_dir, pos.last_xpointer, blocks)
        except Exception:
            _log.warning("xpointer resolution failed for %s (%r)", doc_dir.name, pos.last_xpointer, exc_info=True)
            sentence_id = None
    if sentence_id is None and pos.percent_finished is not None:
        sentence_id = _resolve_percent(pos.percent_finished, blocks)
    if sentence_id is None:
        return None
    return _snap_to_chunked(sentence_id, blocks, chunked)


def _resolve_xpointer(doc_dir: Path, xpointer: str, blocks: list[dict[str, Any]]) -> str | None:
    from textpipe.epub_reader import open_epub, parse_html_document

    xp = _parse_xpointer(xpointer)
    if xp is None:
        return None
    epub_path = doc_dir / "source.epub"
    if not epub_path.is_file():
        return None
    with open_epub(epub_path) as book:
        spine = _spine_documents(book)
        if xp.fragment - 1 >= len(spine):
            return None
        item, _ = spine[xp.fragment - 1]
        content = book.read(item)
    # textpipe's 0-based `Block.page` for this same document.
    page = sum(1 for it, counted in spine[: xp.fragment - 1] if counted)

    root = parse_html_document(content)
    body = root.find("body") if _local_tag(root) != "body" else root
    if body is None:
        body = root.find(".//body")
    needle = _needle_from_xpointer(body, xp) if body is not None else None

    same_page = [b for b in blocks if b.get("page") == page]
    if needle is None or (not needle.after.strip() and not needle.before.strip()):
        # No text at the spot (cover <svg>/<img>, an anchor) or a path we
        # can't follow: start of that spine document is the best exact
        # claim we can make. Percent fallback if we can't even place the
        # document.
        for b in same_page:
            if b.get("sentences"):
                return b["sentences"][0]["id"]
        return None

    for candidates in (
        same_page,
        [b for b in blocks if b.get("page") in (page - 1, page + 1)],
        blocks,
    ):
        hit = _find_in_blocks(candidates, needle)
        if hit is not None:
            block, local = hit
            return _sentence_at(block, block["char_start"] + local)
    # The spine document exists but its text didn't match anywhere (e.g.
    # the block was dropped as an image/table): land on its first sentence.
    for b in same_page:
        if b.get("sentences"):
            return b["sentences"][0]["id"]
    return None


def _resolve_percent(percent: float, blocks: list[dict[str, Any]]) -> str | None:
    total = max((b.get("char_end") or 0) for b in blocks)
    if total <= 0:
        return None
    target = int(max(0.0, min(1.0, percent)) * total)
    chosen = None
    for b in blocks:
        if not b.get("sentences"):
            continue
        if b["char_start"] <= target:
            chosen = b
        else:
            break
    if chosen is None:
        chosen = next((b for b in blocks if b.get("sentences")), None)
    if chosen is None:
        return None
    return _sentence_at(chosen, target)


# --------------------------------------------------------------------------
# Applying to `documents`
# --------------------------------------------------------------------------


def _locate_sidecar(library_path: Path, library_book_id: str) -> tuple[Path, float] | None:
    """The book's sidecar and its mtime, if it has one."""
    try:
        book_path = library_scan.resolve_book_path(library_path, library_book_id)
    except library_scan.LibraryScanError:
        # The book has since been removed from the folder -- the doc keeps
        # its position, there's just no sidecar to look at.
        return None
    sidecar_path = find_sidecar(book_path)
    if sidecar_path is None:
        return None
    try:
        return sidecar_path, sidecar_path.stat().st_mtime
    except OSError:
        return None


async def apply_sidecar(
    db: Database,
    doc_id: str,
    library_book_id: str,
    library_path: Path,
    *,
    force: bool = False,
) -> bool:
    """Reads the sidecar for `library_book_id` (if any) and, when it's
    newer than the last one applied to this doc (or the doc has no
    position, or `force`), moves the doc's position to it. Returns True
    if the position was changed. Raises `LibraryUnreachable` when the
    library folder doesn't answer (the calls on it go through
    `services/library_io.py`)."""
    found = await library_io.run(library_path, _locate_sidecar, library_path, library_book_id)
    if found is None:
        return False
    sidecar_path, mtime = found

    cur = await db.execute(
        "SELECT status, position_sentence_id, koreader_sidecar_mtime, koreader_resolver_version "
        "FROM documents WHERE id = ?",
        (doc_id,),
    )
    row = await cur.fetchone()
    if row is None or row["status"] != "ready":
        return False
    applied = row["koreader_sidecar_mtime"]
    stale_resolver = (row["koreader_resolver_version"] or 1) < RESOLVER_VERSION
    if (
        not force
        and not stale_resolver
        and applied is not None
        and abs(applied - mtime) < 1e-6
        and row["position_sentence_id"]
    ):
        return False

    loop = asyncio.get_running_loop()
    pos = await library_io.run(library_path, read_sidecar, sidecar_path)
    if pos is None:
        return False
    doc_dir = get_docs_dir() / doc_id
    if pos.last_xpointer is None and pos.percent_finished is None:
        # Sidecar exists but KOReader never recorded a position (book
        # opened once and closed, say) -- remember we looked, keep ours.
        async with db.transaction() as tx:
            await tx.execute(
                "UPDATE documents SET koreader_sidecar_mtime = ?, koreader_resolver_version = ? WHERE id = ?",
                (mtime, RESOLVER_VERSION, doc_id),
            )
        return False
    sentence_id = await loop.run_in_executor(None, resolve_position, doc_dir, pos)
    if sentence_id is None:
        _log.warning("could not map KOReader position for %s (%s)", doc_id, sidecar_path.name)
        return False
    fraction = reading_progress.fraction_for_sentence(doc_dir, sentence_id)
    async with db.transaction() as tx:
        cur = await tx.execute(
            "UPDATE documents SET position_sentence_id = ?, position_offset_s = 0.0, "
            "reading_progress = ?, koreader_sidecar_mtime = ?, koreader_resolver_version = ? "
            "WHERE id = ? AND status = 'ready' AND position_sentence_id IS ?",
            (sentence_id, fraction, mtime, RESOLVER_VERSION, doc_id, row["position_sentence_id"]),
        )
    if cur.rowcount != 1:
        return False  # read on, or read again, meanwhile: the next sync looks again
    _log.info(
        "applied KOReader position for %s: %s (%.1f%%, xpointer=%r)",
        doc_id,
        sentence_id,
        (fraction or 0) * 100,
        pos.last_xpointer,
    )
    return True


async def apply_all_sidecars(db: Database, library_path: Path) -> int:
    """Every ready library-imported doc: apply its sidecar if changed.
    Returns how many positions moved. A failure on one doc is logged and
    skipped, like everything else in a sync."""
    cur = await db.execute(
        "SELECT id, library_book_id FROM documents WHERE library_book_id IS NOT NULL AND status = 'ready'"
    )
    rows = await cur.fetchall()
    updated = 0
    for row in rows:
        try:
            if await apply_sidecar(db, row["id"], row["library_book_id"], library_path):
                updated += 1
        except library_scan.LibraryUnreachable:
            raise  # the folder, not this book: the sync stops
        except Exception:
            _log.warning("KOReader sidecar import failed for %s", row["id"], exc_info=True)
    return updated
