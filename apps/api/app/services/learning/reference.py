"""The reference text of a book: what stands next to each sentence.

`reference.json` in the learning book's folder, made here in a worker process
(`match_editions`) or from the translations so far (`write_translation`):

    {"version": 1, "kind": "edition" | "translation", "language": "en",
     "reference_document_id": ..., "chapters": {chapter id: {"refs": [...],
     "manual": bool, "covered": 0..1}},
     "matches": [[learning sentence ids, reference sentence ids, text, score]]}

The reference text itself is in it, so a reader (the phone, offline) needs
nothing else. `score` is about 1 for a sure match and lower for a doubtful one;
null for one made by hand. In an edition, a match without reference sentences
is a passage the other book doesn't have: translated by the machine
(`fill_gaps`), or without text as long as it isn't.
"""

from __future__ import annotations

import hashlib
import json
import math
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from textpipe.language import is_cjk
from textpipe.sentence_parts import split_parts

from app.atomic_write import write_atomic
from app.services import bookmarks
from app.services.learning import translate

if TYPE_CHECKING:  # numpy: not at every start of the api
    from app.services.learning import align

VERSION = 1
FILE = "reference.json"
# Languages written without spaces between sentences.
_UNSPACED = {"zh", "ja", "th"}


@dataclass
class Book:
    chapters: list[dict[str, Any]]  # text.json's, in order
    ids: list[str]
    texts: list[str]
    chapter_of: list[int]
    starts: list[bool]  # a paragraph
    continues: list[bool]  # the next part of a long sentence


def load_book(doc_dir: Path) -> Book:
    data = json.loads((doc_dir / "text.json").read_text(encoding="utf-8"))
    chapters = data["chapters"]
    number = {c["id"]: i for i, c in enumerate(chapters)}
    book = Book(chapters, [], [], [], [], [])
    for block in data["blocks"]:
        first = True
        for s in block["sentences"]:
            text = " ".join(block["text"][s["char_start"] - block["char_start"] : s["char_end"] - block["char_start"]].split())
            if text and block["chapter_id"] in number:
                book.ids.append(s["id"])
                book.texts.append(text)
                book.chapter_of.append(number[block["chapter_id"]])
                book.starts.append(first)
                book.continues.append(bool(s.get("continues")))
                first = False
    return book


def join(texts: list[str], language: str) -> str:
    return ("" if language in _UNSPACED else " ").join(texts)


def load(doc_dir: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((doc_dir / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("version") == VERSION else None


def save(doc_dir: Path, data: dict[str, Any]) -> None:
    write_atomic(doc_dir / FILE, json.dumps(data, ensure_ascii=False, separators=(",", ":")))


# -- another edition ----------------------------------------------------------


# Books whose embeddings are kept, the last ones made; about 10 MB each.
MAX_EMBEDDINGS = 20


def _embeddings(book: Book, embedder: Callable[[], Any], cache_dir: Path, report: Callable[[float], None]) -> Any:
    """The book's sentence embeddings, from the cache when its text is the
    same (matching again after a corrected chapter takes seconds)."""
    import numpy as np

    digest = hashlib.sha256("\n".join(book.texts).encode()).hexdigest()[:24]
    path = cache_dir / f"{digest}.npy"
    if path.exists():
        try:
            kept = np.load(path)
            if kept.ndim == 2 and len(kept) == len(book.texts):
                return kept.astype(np.float32)
        except (OSError, ValueError, EOFError):  # cut short: EOFError
            pass
        path.unlink(missing_ok=True)
    vectors = embedder().embed(book.texts, lambda done, total: report(done / max(1, total)))
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.npy")
    np.save(tmp, vectors.astype(np.float16))
    tmp.replace(path)
    kept = sorted(cache_dir.glob("*.npy"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in kept[MAX_EMBEDDINGS:]:
        old.unlink(missing_ok=True)
    return vectors


def _align(va: Any, vb: Any, len_a: Any, len_b: Any, label_a: Any, label_b: Any, new_a: Any, new_b: Any) -> list[align.Match]:
    """`align.align_group` on the sentences that say something, with the
    labels between them put back."""
    import numpy as np

    from app.services.learning import align

    ka, kb = np.flatnonzero(~label_a), np.flatnonzero(~label_b)
    # What follows a label starts something too.
    after_a, after_b = np.append(False, label_a[:-1]), np.append(False, label_b[:-1])
    found = align.align_group(va[ka], vb[kb], len_a[ka], len_b[kb], np.where(after_a, 1.0, new_a)[ka], np.where(after_b, 1.0, new_b)[kb])
    found = align.fill_gaps(found, va[ka], vb[kb], len_a[ka], len_b[kb])
    matches = [align.Match([int(ka[i]) for i in m.learning], [int(kb[j]) for j in m.reference], m.score) for m in found]
    return align.with_labels(matches, list(label_a), list(label_b))


def breaks(book: Book) -> Any:
    """How much of a break stands before each sentence (`align.align_group`)."""
    import numpy as np

    from app.services.learning import align

    return np.array([
        1.0 if first or align.starts_item(text) else align.CONTINUES if part else 0.0
        for first, part, text in zip(book.starts, book.continues, book.texts)
    ])


def match_editions(job: dict[str, Any], report: Callable[..., None]) -> float:
    """In a worker process: matches two books and writes the learning book's
    `reference.json`. Returns the share of its sentences that got a match."""
    import numpy as np

    from app.services.learning import align
    from app.services.learning.embed import Embedder

    doc_dir, language = Path(job["doc_dir"]), job["language"]
    a, b = load_book(doc_dir), load_book(Path(job["reference_dir"]))
    made: list[Any] = []

    def embedder() -> Any:
        if not made:
            made.append(Embedder(Path(job["model_dir"]), pooling="cls"))
        return made[0]

    cache = Path(job["cache_dir"])
    total = max(1, len(a.texts) + len(b.texts))
    va = _embeddings(a, embedder, cache, lambda f: report("matching", int(f * len(a.texts)), total))
    vb = _embeddings(b, embedder, cache, lambda f: report("matching", len(a.texts) + int(f * len(b.texts)), total))
    va, vb = align.centred(va), align.centred(vb)

    links = align.match_chapters(align.anchors(va, vb), a.chapter_of, b.chapter_of, len(a.chapters))
    links = align.fill_chapters(
        links,
        [a.chapter_of.count(i) for i in range(len(a.chapters))],
        [b.chapter_of.count(i) for i in range(len(b.chapters))],
    )
    number = {c["id"]: i for i, c in enumerate(b.chapters)}
    manual: dict[str, list[str]] = job["chapters"]
    for i, ch in enumerate(a.chapters):
        if ch["id"] in manual:
            links[i] = sorted(number[r] for r in manual[ch["id"]] if r in number)

    len_a = np.array([len(t) for t in a.texts], dtype=np.float64)
    len_b = np.array([len(t) for t in b.texts], dtype=np.float64)
    label_a = np.array([align.is_label(t) for t in a.texts], dtype=bool)
    label_b = np.array([align.is_label(t) for t in b.texts], dtype=bool)
    new_a, new_b = breaks(a), breaks(b)
    ch_a, ch_b = np.array(a.chapter_of), np.array(b.chapter_of)
    matches: list[list[Any]] = []
    for ours, theirs in align.chapter_groups(links):
        ia, ib = np.flatnonzero(np.isin(ch_a, ours)), np.flatnonzero(np.isin(ch_b, theirs))
        for m in _align(va[ia], vb[ib], len_a[ia], len_b[ib], label_a[ia], label_b[ib], new_a[ia], new_b[ib]):
            refs = [int(ib[j]) for j in m.reference]
            matches.append([
                [a.ids[ia[i]] for i in m.learning], [b.ids[j] for j in refs],
                join([b.texts[j] for j in refs], language), round(m.score, 2),
            ])
    chapter_of = dict(zip(a.ids, a.chapter_of))
    strangers = unrelated_chapters(matches, chapter_of) - {i for i, ch in enumerate(a.chapters) if ch["id"] in manual}
    if strangers:
        matches = [m for m in matches if chapter_of[m[0][0]] not in strangers]
        for i in strangers:
            links[i] = []
    matches = with_fixes(matches, job["fixes"], a, b, language)
    matched = {s for m in matches for s in m[0]}
    per_chapter = [[0, 0] for _ in a.chapters]
    for sid, ch in zip(a.ids, a.chapter_of):
        per_chapter[ch][0] += sid in matched
        per_chapter[ch][1] += 1
    save(doc_dir, {
        "version": VERSION,
        "kind": "edition",
        "language": language,
        "reference_document_id": job["reference_document_id"],
        "chapters": {
            ch["id"]: {
                "refs": [b.chapters[r]["id"] for r in links[i]],
                "manual": ch["id"] in manual,
                "covered": round(per_chapter[i][0] / per_chapter[i][1], 2) if per_chapter[i][1] else 0.0,
            }
            for i, ch in enumerate(a.chapters)
        },
        "matches": matches,
    })
    return len(matched) / max(1, len(a.ids))


# The average score under which two chapters don't tell the same thing. In five
# pairs of books the real ones are at 0.56 or more, nearly all above 0.75, and
# "The testimony of the errata" beside a life of Cervantes is at 0.36.
SAME_CHAPTER = 0.5


def unrelated_chapters(matches: list[list[Any]], chapter_of: dict[str, int]) -> set[int]:
    """The chapters that were matched with something else: a preface the
    other book lacks, put beside the one it has instead. No match (and a
    machine translation) is better than another text."""
    scores: dict[int, list[float]] = {}
    for left, _, _, score in matches:
        scores.setdefault(chapter_of[left[0]], []).append(score)
    return {ch for ch, s in scores.items() if sum(s) / len(s) < SAME_CHAPTER}


def make_fix(a: Book, b: Book, learning: list[str], reference: list[str]) -> dict[str, Any]:
    """A match made by hand, with the sentences' text to find them by later.
    Raises KeyError for an id that isn't in its book."""
    ta, tb = dict(zip(a.ids, a.texts)), dict(zip(b.ids, b.texts))
    return {"learning": [[i, ta[i]] for i in learning], "reference": [[i, tb[i]] for i in reference]}


def _found(book: Book, wanted: list[list[str]]) -> list[str] | None:
    """The ids the sentences of a fix have now, None when one is gone."""
    texts = dict(zip(book.ids, book.texts))
    if all(texts.get(i) == t for i, t in wanted):
        return [i for i, _ in wanted]
    sentences = [bookmarks.Sent(i, t, None) for i, t in zip(book.ids, book.texts)]
    out = []
    for i, t in wanted:
        hit = bookmarks.resolve(sentences, sentence_id=i, end_sentence_id=None, quote=t, ctx_hash="")
        if hit is None:
            return None
        out.append(sentences[hit[0]].id)
    return out


def with_fixes(matches: list[list[Any]], fixes: list[dict[str, Any]], a: Book, b: Book, language: str) -> list[list[Any]]:
    """The matches with the ones made by hand put in: the sentences a fix
    names leave whatever match they were in."""
    texts = dict(zip(b.ids, b.texts))
    order_a, order_b = {s: n for n, s in enumerate(a.ids)}, {s: n for n, s in enumerate(b.ids)}
    for fix in fixes:
        ours, theirs = _found(a, fix["learning"]), _found(b, fix["reference"])
        if not ours or theirs is None:
            continue
        taken_a, taken_b = set(ours), set(theirs)
        kept = []
        for left, right, text, score in matches:
            if taken_a.isdisjoint(left) and taken_b.isdisjoint(right):
                kept.append([left, right, text, score])
                continue
            left, right = [s for s in left if s not in taken_a], [s for s in right if s not in taken_b]
            if left and right:
                kept.append([left, right, join([texts[s] for s in right], language), score])
        theirs.sort(key=order_b.__getitem__)
        # An empty right side stays in: "this has no counterpart" is a fix too.
        kept.append([sorted(ours, key=order_a.__getitem__), theirs, join([texts[s] for s in theirs], language), None])
        matches = kept
    return sorted(matches, key=lambda m: order_a.get(m[0][0], 0))


# -- a machine translation ----------------------------------------------------


def _whole_sentences(book: Book, start: int = 0, end: int | None = None) -> list[tuple[list[str], list[str], str]]:
    """Each sentence as the ids and texts of its parts, and its whole text.
    Parts are translated together: on its own, "not moved by the wish to
    walk," gets an ending the book doesn't have."""
    out: list[tuple[list[str], list[str]]] = []
    for i in range(start, len(book.ids) if end is None else end):
        if book.continues[i] and out:
            out[-1][0].append(book.ids[i])
            out[-1][1].append(book.texts[i])
        else:
            out.append(([book.ids[i]], [book.texts[i]]))
    return [(ids, texts, ("" if is_cjk(texts[0]) else " ").join(texts)) for ids, texts in out]


# How far a part's length may be off its translation's (the log of their
# ratio) before the sentence is rather shown as a whole.
_MAX_OFF = 0.7


def divide_translation(parts: list[str], translated: str) -> list[tuple[int, int, str]]:
    """The translation of a whole sentence over the parts it was cut into:
    `(first part, end part, text)`. Cut at its own commas, and shared out in
    order by length."""
    whole = [(0, len(parts), translated)]
    if len(parts) == 1:
        return whole
    cuts = split_parts(translated)
    n, m = len(parts), len(cuts)
    ratio = len(translated) / max(1, sum(map(len, parts)))
    # best[i][j]: the cheapest way to share the first j cuts out over the first i parts.
    best: dict[tuple[int, int], tuple[float, list[tuple[int, int, str]]]] = {(0, 0): (0.0, [])}
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            ways = []
            for x, y in [(1, k) for k in range(1, j + 1)] + [(k, 1) for k in range(2, i + 1)]:
                before = best.get((i - x, j - y))
                if before is None:
                    continue
                text = translated[cuts[j - y][0] : cuts[j - 1][1]]
                off = abs(math.log((len(text) + 8) / (sum(map(len, parts[i - x : i])) * ratio + 8)))
                if off <= _MAX_OFF:
                    # A little for each one joined, or all of it in one would win.
                    ways.append((before[0] + off + 0.3 * (x + y - 2), [*before[1], (i - x, i, text)]))
            if ways:
                best[i, j] = min(ways, key=lambda w: w[0])
    return best[n, m][1] if (n, m) in best else whole


def reading_order(book: Book, position: str | None) -> list[str]:
    """The sentences to translate, from where the reader is to the end, then
    the part before that."""
    at = 0
    if position in book.ids:
        chapter = book.chapter_of[book.ids.index(position)]
        at = book.chapter_of.index(chapter)
    return [text for _, _, text in _whole_sentences(book, at) + _whole_sentences(book, 0, at)]


# `fill_gaps` and a correction by hand both read the file and write it back.
WRITING = threading.Lock()


def fill_gaps(doc_dir: Path, language: str, position: str | None = None) -> tuple[list[str], bool]:
    """Puts the machine translations there are so far beside the passages the
    other book doesn't have. Returns the sentences still to translate, from
    where the reader is on, and whether anything changed."""
    with WRITING:
        data = load(doc_dir)
        if data is None or data["kind"] != "edition":
            return [], False
        book = load_book(doc_dir)
        done = translate.load_cache(translate.cache_path(doc_dir, language))
        real = [m for m in data["matches"] if m[1]]
        # "No counterpart", said by hand: translated like the others, and still by hand.
        by_hand = {s for m in data["matches"] if not m[1] and m[3] is None for s in m[0]}
        has = {s for m in real for s in m[0]}
        order = {s: n for n, s in enumerate(book.ids)}
        # The parts of one long sentence go together, as far as none has a match.
        runs: list[list[int]] = []
        for i, sid in enumerate(book.ids):
            if sid in has:
                continue
            last = runs[-1][-1] if runs else -2
            if book.continues[i] and last == i - 1 and (book.ids[last] in by_hand) == (sid in by_hand):
                runs[-1].append(i)
            else:
                runs.append([i])
        made: list[list[Any]] = []
        todo: list[tuple[int, str]] = []
        for run in runs:
            ids, texts = [book.ids[i] for i in run], [book.texts[i] for i in run]
            score = None if ids[0] in by_hand else 1.0
            whole = ("" if is_cjk(texts[0]) else " ").join(texts)
            if translated := done.get(translate.key(whole)):
                made += [[ids[s:e], [], text, score] for s, e, text in divide_translation(texts, translated)]
            else:
                todo.append((run[0], whole))
                if score is None:
                    made.append([ids, [], "", None])
        matches = sorted(real + made, key=lambda m: order.get(m[0][0], 0))
        changed = matches != data["matches"]
        if changed:
            save(doc_dir, {**data, "matches": matches})
    at = 0
    if position in order:
        at = book.chapter_of.index(book.chapter_of[order[position]])
    return [text for i, text in todo if i >= at] + [text for i, text in todo if i < at], changed


def write_translation(doc_dir: Path, language: str) -> float:
    """`reference.json` from what is translated so far."""
    book = load_book(doc_dir)
    done = translate.load_cache(translate.cache_path(doc_dir, language))
    matches = []
    count = 0
    for ids, texts, whole in _whole_sentences(book):
        translated = done.get(translate.key(whole))
        if translated:
            count += len(ids)
            matches += [[ids[s:e], [], text, 1.0] for s, e, text in divide_translation(texts, translated)]
    save(doc_dir, {
        "version": VERSION,
        "kind": "translation",
        "language": language,
        "reference_document_id": None,
        "chapters": {},
        "matches": matches,
    })
    return count / max(1, len(book.ids))
