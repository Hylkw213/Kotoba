"""Find where a book's real content starts, so playback can skip the
"packaging" pages (cover, title page, copyright, contents, dedication,
epigraph, lists of maps, "also by", praise, ...).

``find_body_start(text, source_path)`` only ever looks at the *leading run*
of chapters and stops at the first chapter that is reading material
(Prologue, Foreword, Preface, Introduction, Part/Chapter N, or simply
anything with real prose that is not positively identified as packaging).
Guiding rule: when in doubt, don't skip -- a false skip loses real content,
a missed skip merely reads a copyright page.

Signals, strongest first, per chapter:

1. chapter-title classifier (a whole-title match against known packaging
   titles in English/Dutch/German/French/Spanish), guarded by a per-type
   word cap (a "Dedication" chapter with 1400 words is not a dedication);
2. per-file ``epub:type`` semantics read from ``source_path`` (only when it
   is an EPUB): ``titlepage``, ``copyright-page``, ``toc``, ``dedication``
   ... mean packaging; ``preface``/``introduction``/``chapter``/... mean
   reading;
3. content signatures (weak): a copyright page, a contents page, a chapter
   with next to no words and no sentence-like prose;
4. publisher markers: the EPUB3 ``landmarks`` ``bodymatter``/``text``/
   ``start`` entry and the EPUB2 ``<guide>`` ``text``/``start``/
   ``bodymatter`` reference are an UPPER BOUND on the start (the scan never
   goes past a trusted one, and weak content signatures are ignored from
   that chapter on). They are distrusted when they point at the first
   chapter, behind 30% of the book's words, or at a chapter that is itself
   recognised as packaging (publishers love to point ``text`` at the cover
   or the dedication).

Hard cap: if more than ~20% of the book's words would be skipped, the
detector gives up (returns ``None`` = start of the book).

Pure and fast: it works on the stored ``DocumentText`` and, optionally,
reads only the OPF/nav and the first few spine documents of the EPUB.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from .ebook import AnyBook, is_ebook, open_book
from .language import cjk_chapter, count_words, is_cjk
from .types import Block, Chapter, DocumentText

_log = logging.getLogger(__name__)

MAX_SKIP_FRACTION = 0.20
LANDMARK_DISTRUST_FRACTION = 0.30
# Scan at most this many leading chapters (front matter is never that long).
MAX_SCAN_CHAPTERS = 40


class BodyStart(BaseModel):
    chapter_id: str  # first chapter to play
    block_id: str  # its first block with readable text
    sentence_id: str | None = None  # that block's first sentence
    skipped_chapter_ids: list[str]
    reason: str  # short human-readable


# --------------------------------------------------------------------------
# Title classifier
# --------------------------------------------------------------------------

# category -> (max words for the title to be trusted, [full-match regexes
# over the normalized title]). Words above the cap mean the chapter is
# mis-titled real content and is NOT treated as packaging.
_PAGE = r"(?:\s+(?:page|image|pages|notice))?"
_TITLE_RULES: dict[str, tuple[int, list[str]]] = {
    "cover": (1500, [
        rf"(?:front\s+)?cover{_PAGE}", r"back\s+cover", r"jacket", r"omslag", r"umschlag",
        r"couverture", r"portada", r"cubierta", r"landing page", r"cover image",
        r"封面", r"表紙", r"書影",
    ]),
    "title": (300, [
        rf"(?:main\s+|series\s+)?title{_PAGE}", rf"half[\s-]?title{_PAGE}", r"title and author",
        r"frontispiece", r"titelpagina", r"titelblad", r"titelseite", r"schmutztitel",
        r"page de titre", r"faux[\s-]titre", r"p[aá]gina de t[ií]tulo", r"portadilla", r"antiportada",
        r"扉", r"扉頁", r"扉页", r"書名頁", r"书名页", r"本扉",
    ]),
    "copyright": (1200, [
        r"copyright(?:\s+(?:page|notice|information|and permissions|permissions|& permissions|and credits|acknowledg(?:e)?ments))?",
        r"imprint", r"legal(?:\s+notice)?", r"colophon", r"publisher'?s? (?:note|information)",
        r"credits", r"permissions", r"rights and permissions", r"colofon", r"impressum",
        r"mentions l[eé]gales", r"cr[eé]ditos", r"derechos de autor", r"copyright page",
        r"版权(?:页|信息|声明)?", r"版權(?:頁|信息|聲明)?", r"著作権(?:表示)?", r"奥付",
    ]),
    "toc": (3500, [
        r"(?:detailed |brief |full |short )?(?:table of )?contents(?: in brief| at a glance| overview)?",
        r"table of contents(?: page)?", r"contents page",
        r"inhoud(?:sopgave)?", r"inhalt(?:sverzeichnis)?", r"table des mati[eè]res", r"sommaire",
        r"[ií]ndice(?: general)?", r"contenido", r"toc", r"目\s*[次录錄]",
    ]),
    "dedication": (250, [
        rf"dedication{_PAGE}", r"dedicated to", r"opdracht", r"widmung", r"d[eé]dicace", r"dedicatoria",
    ]),
    "epigraph": (600, [
        rf"epigraphs?{_PAGE}", r"motto", r"[eé]pigraphe", r"ep[ií]grafe", r"epigraaf",
    ]),
    "praise": (1500, [
        r"praise", r"praise for .*", r"advance praise.*", r"reviews?", r"endorsements?",
        r"what (?:people|critics|readers) (?:are )?say(?:ing)?.*", r"lof voor .*", r"pressestimmen",
        r"critical acclaim", r"acclaim for .*", r"lob f[uü]r .*",
        r"[eé]loges?", r"elogios?",
    ]),
    "excerpts": (3000, [r"from the pages of .*", r"selections from .*", r"in praise of .*"]),
    "about": (1500, [
        r"about the (?:author|authors|book|publisher|series|editor|editors)", r"about this book",
        r"about the author and (?:the )?book", r"the author", r"over de (?:auteur|schrijver|schrijfster)",
        r"[uü]ber den autor", r"[uü]ber die autorin", r"[uü]ber das buch", r"[aà] propos de l'auteur",
        r"sur l'auteur", r"sobre el autor", r"sobre la autora", r"praise and about the author",
        r"about the translator", r"about the type", r"a note about the author",
    ]),
    "also_by": (500, [
        r"also by .*", r"other (?:books|titles|works)(?: by .*)?", r"books by .*", r"by the same author.*",
        r"more (?:books )?by .*", r"also available.*", r"ook van .*", r"van dezelfde auteur.*",
        r"von demselben autor.*", r"du m[eê]me auteur.*", r"del mismo autor.*", r"otros libros de .*",
        r"other books by this author", r"titles by .*", r"works by .*",
    ]),
    "lists": (1800, [
        r"list of (?:illustrations|maps|figures|tables|plates|photographs|photos|images|charts|diagrams|abbreviations|"
        r"illustrations and maps|maps and illustrations|maps and figures|illustrations and figures|"
        r"illustrations and tables|figures and tables|tables and figures|plates and maps|maps and plates|"
        r"abbreviations and acronyms|acronyms|credits|contributors|illustrations, maps, and tables)",
        r"(?:illustrations|maps|plates|figures|tables|photographs|photos|abbreviations|acronyms)",
        r"maps? and (?:illustrations|figures|plates)", r"illustrations and maps",
        r"(?:the )?maps?", r"photo(?:graph)? credits", r"illustration credits", r"picture credits",
        r"lijst van .*", r"abbildungsverzeichnis", r"liste des illustrations", r"[ií]ndice de (?:ilustraciones|mapas)",
        r"list of abbreviations",
    ]),
    "series": (400, [
        r"series page", r"series", r"in this series", r"title page and series",
        r"contributors", r"list of contributors", r"also in this series",
    ]),
    "promo": (400, [
        r"welcome", r"welcome to .*", r"newsletters?", r"sign up.*", r"join our .*", r"keep in touch",
        r"discover more.*", r"get a free .*", r"connect with .*", r"special offer.*", r"free (?:ebook|gift|book).*",
        r"begin reading", r"start reading", r"a note on the e-?book", r"ebook notice", r"e-?book (?:extras|bonus).*",
        r"thank you for (?:downloading|buying|purchasing).*", r"a preview of .*", r"excerpt from .*",
        r"read more.*", r"also by", r"extras", r"bonus .*",
    ]),
    # Reference lists / naming notes: not interesting to start a book at.
    "reference": (2500, [
        r"(?:author'?s? |authors'? |editor'?s? )?acknowledg(?:e)?ments?(?: and .*)?",
        r"(?:the )?(?:cast of characters|characters|dramatis personae|principal characters|main characters|"
        r"who'?s who|list of characters|cast|names|list of names|principal names)",
        r"glossary(?: of .*)?", r"timeline(?: of .*)?", r"chronology(?: of .*)?", r"key dates", r"a chronology of .*",
        r"abbreviations(?: and .*)?", r"list of abbreviations",
        r"(?:a )?notes? on (?:names|spelling|pronunciation|transliteration|place names|terminology|usage|"
        r"names and (?:places|spelling)|spelling and (?:names|pronunciation)|dates|currency|measurements)(?: .*)?",
        r".*\b(?:transliteration|spelling|pronunciation)\b.*",
    ]),
    "front_matter": (2500, [
        r"front\s*matter", r"preliminary pages", r"prelims", r"pages", r"half-?title", r"unnamed", r"untitled",
        r"frontmatter", r"preliminaries",
    ]),
}

_TITLE_RULES_COMPILED: dict[str, tuple[int, list[re.Pattern[str]]]] = {
    cat: (cap, [re.compile(rf"^(?:{p})$") for p in pats]) for cat, (cap, pats) in _TITLE_RULES.items()
}

# Titles that are positively reading material (used for the reason string
# and to let a reading title win over a weak epub:type; the scan stops at
# any non-packaging chapter regardless).
_READING_TITLE_RE = re.compile(
    r"^(?:(?:an?\s+|the\s+|author'?s?\s+|translators?'?s?\s+|editors?'?s?\s+)?"
    r"(?:foreword|forward|preface|introduction|prologue|prelude|proem|overture|preamble|invocation|"
    r"vorwort|einleitung|vorrede|voorwoord|inleiding|proloog|pr[eé]face|avant-propos|pr[oó]logo|prefacio|introducci[oó]n|"
    r"introduction)"
    r"|part|book|volume|section|chapter|kapitel|hoofdstuk|chapitre|cap[ií]tulo|canto)\b.*"
)
_NUMERIC_TITLE_RE = re.compile(r"^(?:\d+|[ivxlcdm]+)(?:[.:)\s].*)?$")

# A bare number, or a preface, prologue or introduction.
_CJK_READING_TITLE_RE = re.compile(
    r"[〇零一二三四五六七八九十百]+|[上中下](?:巻|卷|篇|編|编|部)?|(?:自|原|代)?序(?:[章文言幕曲]|にかえて)?|前言|引言|导言|導言|楔子|引子|緒言|绪言|緒論|绪论|"
    r"はじめに|まえがき|前書き|はしがき|プロローグ"
)

_REFLECT_KEEP_RE = re.compile(
    r"^(?:(?:an? )?(?:author|editor|translator|publisher)(?:'s|s')? (?:note|preface|foreword)|"
    r"authors'? note|notes? (?:to|for) (?:the )?readers?.*|(?:a )?note on the (?:.* edition|text.*|translation.*)|"
    r"note from .*|prefatory note|editors'? note|translators'? note)$"
)


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def normalize_title(title: str) -> str:
    """Lower-cased, accent-folded, whitespace/punctuation-collapsed title
    (apostrophes kept as ``'``)."""
    t = (title or "").replace("\xa0", " ").replace("’", "'").replace("‘", "'")
    t = unicodedata.normalize("NFKC", t).lower().strip()
    t = re.sub(r"[“”\"*_|]+", "", t)
    t = re.sub(r"\s+", " ", t)
    t = t.strip(" .:;,-–—!?")
    return t


def _title_variants(title: str) -> list[str]:
    """The normalized title, plus a de-small-capsed variant ("F OREWORD" ->
    "foreword") and an accent-folded one."""
    base = normalize_title(title)
    out = [base]
    folded = _strip_accents(base)
    if folded != base:
        out.append(folded)
    desmall = re.sub(r"\b([a-z]) (?=[a-z]{2,})", r"\1", base)
    if desmall != base:
        out.append(desmall)
    return out


def classify_title(title: str, doc_title: str = "", authors: list[str] | None = None) -> tuple[str, int] | None:
    """``(category, word_cap)`` if the chapter title is a known packaging
    title, else ``None``."""
    for v in _title_variants(title):
        if not v:
            continue
        if _REFLECT_KEEP_RE.match(v):
            return None
        for cat, (cap, pats) in _TITLE_RULES_COMPILED.items():
            for p in pats:
                if p.match(v):
                    return (cat, cap)
    # EPUB-metadata author: a chapter named just like the author is the
    # about-the-author page; "The World of <author>..." is a chronology/background.
    if authors:
        ct = normalize_title(title)
        for form in _author_forms(authors):
            if ct == form:
                return ("about", 1500)
            if ct.startswith("the world of " + form) and len(ct) <= len(form) + 80:
                return ("reference", 3000)
    # chapter named like the book itself (half-title/title page)
    if doc_title:
        ct = normalize_title(title)
        for dt in _doc_title_forms(doc_title):
            if len(ct) >= 8 and (ct == dt or dt.startswith(ct) or ct.startswith(dt)) and len(dt) >= 8:
                return ("title", 150)
    return None


def _author_forms(authors: list[str]) -> list[str]:
    forms: list[str] = []
    for a in authors:
        n = normalize_title(a)
        if len(n) < 4:
            continue
        forms.append(n)
        if "," in n:  # "Last, First"
            last, _, first = n.partition(",")
            if first.strip():
                forms.append(f"{first.strip()} {last.strip()}")
    return forms


def _doc_title_forms(doc_title: str) -> list[str]:
    full = normalize_title(doc_title)
    forms = [full]
    main = re.split(r"\s*[:–—]\s+|\s+-\s+", doc_title, maxsplit=1)[0]
    m = normalize_title(main)
    if m and m != full:
        forms.append(m)
    return forms


def is_reading_title(title: str) -> bool:
    if cjk_chapter(title) or _CJK_READING_TITLE_RE.fullmatch(title.strip()):
        return True
    for v in _title_variants(title):
        if _READING_TITLE_RE.match(v) or _NUMERIC_TITLE_RE.match(v):
            return True
    return False


# --------------------------------------------------------------------------
# epub:type signals
# --------------------------------------------------------------------------

_PACK_TYPES = frozenset({
    "cover", "titlepage", "halftitlepage", "halftitle", "title", "copyright-page", "imprint", "colophon",
    "toc", "loi", "lot", "lov", "landmarks", "dedication", "epigraph", "frontispiece", "seriespage",
    "other-credits", "contributors", "credits", "adcard", "z3998:adcard", "publisher-address",
    "doc-cover", "doc-tocs", "doc-dedication", "doc-epigraph", "doc-credits", "list-of-illustrations",
    "list-of-tables", "list-of-figures", "list-of-maps",
})
_READ_TYPES = frozenset({
    "prologue", "foreword", "preface", "introduction", "chapter", "part", "volume", "division", "epilogue",
    "afterword", "conclusion", "doc-prologue", "doc-foreword", "doc-preface", "doc-introduction",
    "doc-chapter", "doc-part", "doc-epilogue", "doc-afterword", "doc-conclusion", "z3998:poem", "z3998:fiction",
})
_PACK_CAPS = {"toc": 3500, "loi": 1800, "lot": 1800, "lov": 1800, "cover": 1500, "dedication": 250}
_DEFAULT_PACK_CAP = 1200

_BODY_LANDMARK_TYPES = frozenset({"bodymatter", "text", "start", "beginreading", "other.start", "chapter", "part"})
_GUIDE_TYPES = ("text", "bodymatter", "start", "beginreading", "other.start")


def _types_of(root) -> set[str]:
    body = root.find("body")
    if body is None:
        return set()
    out: set[str] = set(((body.get("epub:type") or "") + " " + (body.get("role") or "")).split())

    def walk(el, depth: int) -> None:
        if depth > 3:
            return
        for ch in el:
            if not isinstance(ch.tag, str) or ch.tag not in ("section", "div", "nav", "article", "aside"):
                continue
            out.update((ch.get("epub:type") or "").split())
            out.update((ch.get("role") or "").split())
            walk(ch, depth + 1)

    walk(body, 0)
    return out


class _EpubInfo:
    """Lazily-read per-spine-file epub:type sets and landmark targets."""

    def __init__(self, path: Path):
        self.ok = False
        self.spine_paths: list[str] = []
        self.landmarks: list[tuple[str, int]] = []  # (label, spine index)
        self.creators: list[str] = []
        self._types: dict[int, set[str]] = {}
        self._book: AnyBook | None = None
        try:
            from .epub import spine_content_items
            from .epub_reader import parse_html_document, resolve_href

            self._parse = parse_html_document
            book = self._book = open_book(path)
            self._items = spine_content_items(book)
            self.spine_paths = [it.path for it in self._items]
            index = {p: i for i, p in enumerate(self.spine_paths)}
            self.creators = [c.strip() for c in book.metadata_values("creator") if c and c.strip()]
            self._load_landmarks(book, index, resolve_href, parse_html_document)
            self.ok = True
        except Exception as exc:  # unreadable EPUB / PDF source: fewer signals, not an error
            _log.debug("body_start: no epub signals from %s (%s)", path, exc)
            self.close()

    def close(self) -> None:
        if self._book is not None:
            try:
                self._book.close()
            except Exception:  # pragma: no cover
                pass
            self._book = None

    def _load_landmarks(self, book: AnyBook, index, resolve_href, parse_html_document) -> None:
        # EPUB3 nav landmarks
        nav = next((it for it in book.items if it.is_nav), None)
        if nav is not None:
            try:
                data = book.read_member(nav.path, limit=16 * 1024 * 1024)
                root = parse_html_document(data) if data else None
            except Exception:
                root = None
            if root is not None:
                for n in root.iter("nav"):
                    if "landmarks" not in (n.get("epub:type") or "").split():
                        continue
                    for a in n.iter("a"):
                        types = set((a.get("epub:type") or "").split())
                        hit = types & _BODY_LANDMARK_TYPES
                        if not hit:
                            continue
                        r = resolve_href(nav.path, a.get("href") or "")
                        if r and r[0] in index:
                            self.landmarks.append((f"landmark {sorted(hit)[0]}", index[r[0]]))
        # EPUB2 guide
        for gt in _GUIDE_TYPES:
            href = book.guide.get(gt)
            if href:
                r = resolve_href(book.opf_path, href)
                if r and r[0] in index:
                    self.landmarks.append((f"guide {gt}", index[r[0]]))

    def types_for(self, spine_index: int) -> set[str]:
        if self._book is None or not self.ok or not (0 <= spine_index < len(self._items)):
            return set()
        if spine_index not in self._types:
            try:
                data = self._book.read(self._items[spine_index])
                root = self._parse(data) if data.strip() else None
                self._types[spine_index] = _types_of(root) if root is not None else set()
            except Exception:
                self._types[spine_index] = set()
        return self._types[spine_index]


# --------------------------------------------------------------------------
# Content signatures
# --------------------------------------------------------------------------

_COPYRIGHT_SIGS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"©", r"\(c\)\s*\d{4}", r"copyright\s*(?:©|\(c\)|\d{4})", r"all rights reserved", r"\bisbn\b",
        r"library of congress", r"published by", r"first published", r"first (?:american |u\.?s\.? |uk )?edition",
        r"printed in", r"cataloging", r"no part of this (?:book|publication|ebook)", r"without (?:the )?(?:prior )?written permission",
        r"catalog(?:ue)? (?:card|record)", r"british library", r"scanning, uploading", r"trademark",
    )
]
_SENTENCE_RE = re.compile(r"\w{2,}[^.!?]*\s\w+[^.!?]*[.!?][\"”’')\]]*$")
_CJK_SENTENCE_RE = re.compile(r"[。．.！？!?][」』）》〉】”’\"]*$")
_TRAILING_PAGE_RE = re.compile(r"[\s.…·\-–—]*\d+\s*$|[\s.…·\-–—]*[ivxlc]+\s*$", re.IGNORECASE)
_LEAD_NUM_RE = re.compile(r"^(?:(?:chapter|part|book|kapitel|hoofdstuk)\s+)?(?:\d+|[ivxlcdm]+)[.:)\s-]+", re.IGNORECASE)


@dataclass
class _Chap:
    chapter: Chapter
    blocks: list[Block]
    words: int
    texts: list[str]  # non-empty text of text-bearing blocks
    readable: Block | None  # first readable block


_UNREADABLE_KINDS = {"image", "metadata", "credit"}


def _readable(b: Block) -> bool:
    return b.kind not in _UNREADABLE_KINDS and bool(b.text.strip())


def _is_prose(text: str) -> bool:
    t = text.strip()
    if is_cjk(t):
        return count_words(t) >= 8 and bool(_CJK_SENTENCE_RE.search(t))
    return len(t.split()) >= 8 and bool(_SENTENCE_RE.search(t))


def _looks_like_copyright(c: _Chap) -> bool:
    if c.words == 0 or c.words > 1200:
        return False
    hits = set()
    for t in c.texts:
        for i, rx in enumerate(_COPYRIGHT_SIGS):
            if rx.search(t):
                hits.add(i)
    return len(hits) >= 2


def _norm_toc_line(s: str) -> str:
    s = normalize_title(s)
    s = _TRAILING_PAGE_RE.sub("", s)
    s = _LEAD_NUM_RE.sub("", s)
    return s.strip(" .:;,-–—")


def _looks_like_contents(c: _Chap, other_titles: set[str]) -> bool:
    lines = [t for t in c.texts]
    if len(lines) < 4 or c.words > 4000:
        return False
    short = [t for t in lines if count_words(t) <= 14 and not re.search(r"[.!?。！？][\"”’']?$", t.strip())]
    if len(short) / len(lines) < 0.8:
        return False
    matched = sum(1 for t in short if (n := _norm_toc_line(t)) and n in other_titles)
    return matched >= 3 and matched / len(short) >= 0.3


# --------------------------------------------------------------------------
# Classification + scan
# --------------------------------------------------------------------------

STRONG = "strong"
WEAK = "weak"


@dataclass
class _Verdict:
    packaging: bool
    strength: str = STRONG
    why: str = ""
    block: Block | None = None  # start inside the chapter at this block
    inner_skipped_words: int = 0


def _build_chaps(text: DocumentText) -> list[_Chap]:
    by_id = {b.id: b for b in text.blocks}
    out: list[_Chap] = []
    for ch in text.chapters:
        blocks = [by_id[i] for i in ch.block_ids if i in by_id]
        texts = [b.text.strip() for b in blocks if b.kind != "image" and b.text.strip()]
        words = sum(count_words(b.text) for b in blocks if b.kind != "image")
        readable = next((b for b in blocks if _readable(b)), None)
        out.append(_Chap(ch, blocks, words, texts, readable))
    return out


_NUMBER_WORDS = "one|two|three|four|five|six|seven|eight|nine|ten|first"
_HEADING_START_RE = re.compile(
    r"^(?:(?:an?\s+|the\s+|author'?s?\s+)?(?:foreword|preface|introduction|prologue|prelude|proem|preamble|"
    r"vorwort|einleitung|voorwoord|inleiding|proloog|pr[eé]face|avant-propos|prefacio|introducci[oó]n)"
    rf"|part\s+(?:{_NUMBER_WORDS}|[ivx]+|\d+)|chapter\s+(?:{_NUMBER_WORDS}|[ivx]+|\d+))\b.*"
    rf"|^(?:{_NUMBER_WORDS})$"
)
RESCUE_MAX_WORDS_BEFORE = 400
RESCUE_MAX_HEADING_WORDS = 12
INNER_SKIP_MAX_WORDS = 1500


def _alpha_ratio(t: str) -> float:
    chars = [ch for ch in t if not ch.isspace()]
    return sum(ch.isalpha() for ch in chars) / len(chars) if chars else 0.0


def _text_blocks(c: _Chap) -> list[Block]:
    return [b for b in c.blocks if b.kind not in ("image", "credit") and b.text.strip()]


def _rescue_inside(c: _Chap, cat: str) -> tuple[Block, int] | None:
    """A packaging-titled chapter that is far over its word cap is
    mis-titled content. Look inside for where the reading material begins:
    (a) a short heading block ("Preface...", "Chapter 1"...) preceded by only
    a little text; (b) for a Contents-titled chapter, the first run of real
    prose, backed up over the few clean short blocks (title/epigraph)
    right before it. Returns ``(start block, words skipped inside)``."""
    blocks = _text_blocks(c)
    before = 0
    for b in blocks:
        n = count_words(b.text)
        if (
            before > 0
            and n <= RESCUE_MAX_HEADING_WORDS
            and before <= RESCUE_MAX_WORDS_BEFORE
            and any(_HEADING_START_RE.match(v) for v in _title_variants(b.text))
        ):
            return b, before
        before += n
        if before > RESCUE_MAX_WORDS_BEFORE:
            break
    if cat != "toc":
        return None
    # (b) first run of >=2 consecutive prose blocks
    pre = 0
    for k in range(len(blocks) - 1):
        a, b2 = blocks[k], blocks[k + 1]
        if _proseish(a.text) and _proseish(b2.text):
            start = k
            for _ in range(3):
                if start == 0:
                    break
                prev = blocks[start - 1]
                if count_words(prev.text) <= 30 and _alpha_ratio(prev.text) >= 0.7 and not _is_prose_garbage(prev.text):
                    start -= 1
                else:
                    break
            skipped_w = sum(count_words(x.text) for x in blocks[:start])
            if skipped_w > INNER_SKIP_MAX_WORDS:
                return None
            return blocks[start], skipped_w
        pre += count_words(a.text)
        if pre > INNER_SKIP_MAX_WORDS + 600:
            break
    return None


def _proseish(t: str) -> bool:
    """A long, mostly-alphabetic, mostly lower-case paragraph (tolerates a
    missing final period from OCR page splits / trailing footnote digits)."""
    if is_cjk(t):
        return count_words(t) >= 25 and _is_prose(t)
    words = t.split()
    if len(words) < 25 or _alpha_ratio(t) < 0.8:
        return False
    lower = sum(1 for w in words if w[:1].islower())
    return lower / len(words) >= 0.6


def _is_prose_garbage(t: str) -> bool:
    """OCR noise: a lone symbol, or a 'word' of mixed junk characters."""
    words = t.split()
    odd = sum(1 for w in words if re.search(r"[^\w\s.,;:'\"“”‘’!?()\-–—]", w))
    return odd / max(len(words), 1) > 0.3


def _classify(
    idx: int,
    chaps: list[_Chap],
    doc_title: str,
    other_titles: set[str],
    epub: _EpubInfo | None,
    file_owner: dict[int, int],
) -> _Verdict:
    c = chaps[idx]
    title = c.chapter.title

    # 1. title classifier (strong), guarded by a word cap
    hit = classify_title(title, doc_title, epub.creators if epub is not None and epub.ok else None)
    if hit is not None:
        cat, cap = hit
        if c.words <= cap:
            return _Verdict(True, STRONG, f"title:{cat}")
        inner = _rescue_inside(c, cat)
        if inner is not None:
            blk, skipped_w = inner
            return _Verdict(False, STRONG, f"title:{cat} over cap, real start inside chapter", blk, skipped_w)
        return _Verdict(False, STRONG, f"title:{cat} but {c.words} words (over cap {cap})")

    # 2. positively-reading title wins over everything weaker
    if _REFLECT_KEEP_RE.match(normalize_title(title)):
        # Note/Timeline/Cast/Glossary/Acknowledgments: kept -- unless it is a bare
        # heading with nothing readable in it.
        if c.words <= 25 and not any(_is_prose(t) for t in c.texts):
            return _Verdict(True, WEAK, "empty heading-only chapter")
        return _Verdict(False, STRONG, "kept front-matter chapter")
    if is_reading_title(title):
        return _Verdict(False, STRONG, "reading title")

    # 3. epub:type of the chapter's own spine file
    if epub is not None and epub.ok:
        sp = c.chapter.start_page
        if file_owner.get(sp) == idx:
            types = epub.types_for(sp)
            pk = types & _PACK_TYPES
            rd = types & _READ_TYPES
            if pk and not rd:
                cap = max(_PACK_CAPS.get(t, _DEFAULT_PACK_CAP) for t in pk)
                if c.words <= cap:
                    return _Verdict(True, STRONG, f"epub:type {sorted(pk)[0]}")
            elif rd and not pk:
                return _Verdict(False, STRONG, f"epub:type {sorted(rd)[0]}")

    # 4. content signatures (weak)
    if _looks_like_copyright(c):
        return _Verdict(True, WEAK, "copyright page content")
    if _looks_like_contents(c, other_titles):
        return _Verdict(True, WEAK, "contents page content")
    if c.words <= 25 and not any(_is_prose(t) for t in c.texts):
        return _Verdict(True, WEAK, "empty/tiny, no prose")
    return _Verdict(False, WEAK, "unknown prose")


def _landmark_chapter(chaps: list[_Chap], spine_index: int) -> int | None:
    """Chapter a spine file belongs to: the first chapter starting there, or
    else the last chapter that starts before it."""
    starts = [(i, c.chapter.start_page) for i, c in enumerate(chaps)]
    for i, sp in starts:
        if sp == spine_index:
            return i
    before = [i for i, sp in starts if sp < spine_index]
    return before[-1] if before else None


def find_body_start(text: DocumentText, source_path: Path | None = None) -> BodyStart | None:
    """See module docstring. ``None`` = nothing to skip, or no confident
    answer (fail-safe: play from the start of the book)."""
    chaps = _build_chaps(text)
    if not chaps:
        return None
    total_words = sum(c.words for c in chaps)
    if total_words <= 0:
        return None

    epub: _EpubInfo | None = None
    if source_path is not None:
        p = Path(source_path)
        if is_ebook(p) and p.exists():
            epub = _EpubInfo(p)
    try:
        return _find(text, chaps, total_words, epub)
    finally:
        if epub is not None:
            epub.close()


def _find(text: DocumentText, chaps: list[_Chap], total_words: int, epub: _EpubInfo | None) -> BodyStart | None:
    other_titles = {_norm_toc_line(c.chapter.title) for c in chaps if c.chapter.title.strip()}
    other_titles.discard("")

    starts_per_file: dict[int, list[int]] = {}
    for i, c in enumerate(chaps):
        starts_per_file.setdefault(c.chapter.start_page, []).append(i)
    file_owner = {sp: v[0] for sp, v in starts_per_file.items() if len(v) == 1}

    # Publisher landmark -> upper bound (only if trusted)
    landmark_idx: int | None = None
    landmark_label = ""
    if epub is not None and epub.ok:
        cands: list[tuple[int, str]] = []
        for label, sp in epub.landmarks:
            li = _landmark_chapter(chaps, sp)
            if li is None or li == 0:
                continue  # points at (or into) the very first chapter: distrust
            before_words = sum(c.words for c in chaps[:li])
            if before_words > LANDMARK_DISTRUST_FRACTION * total_words:
                continue
            v = _classify(li, chaps, text.title, other_titles, epub, file_owner)
            if v.packaging:
                continue  # publisher pointed `text` at a dedication/cover/...: distrust
            cands.append((li, label))
        if cands:
            landmark_idx, landmark_label = min(cands)

    skipped: list[int] = []
    reasons: list[str] = []
    stop = None
    stop_why = ""
    stop_verdict: _Verdict | None = None
    for i in range(min(len(chaps), MAX_SCAN_CHAPTERS)):
        v = _classify(i, chaps, text.title, other_titles, epub, file_owner)
        if landmark_idx is not None and i >= landmark_idx:
            stop, stop_why, stop_verdict = i, f"epub {landmark_label}", v
            break
        if v.packaging:
            skipped.append(i)
            reasons.append(v.why)
            continue
        stop, stop_why, stop_verdict = i, v.why, v
        break
    inner = stop_verdict.block if stop_verdict is not None else None
    if stop is None or not (skipped or inner is not None):
        return None

    # Land on a chapter with readable text (a bare "Part One" marker has none).
    target = stop
    while inner is None and target < len(chaps) and chaps[target].readable is None:
        skipped.append(target)
        target += 1
    if target >= len(chaps):
        return None

    skipped_words = sum(chaps[i].words for i in skipped) + (
        stop_verdict.inner_skipped_words if stop_verdict is not None and inner is not None else 0
    )
    if skipped_words > MAX_SKIP_FRACTION * total_words:
        return None

    chap = chaps[target]
    block = inner if inner is not None else chap.readable
    assert block is not None
    kinds = []
    if any(r.startswith("title") for r in reasons):
        kinds.append("titles")
    if any(r.startswith("epub:type") for r in reasons):
        kinds.append("epub:type")
    if any(not r.startswith(("title", "epub:type")) for r in reasons):
        kinds.append("content")
    reason = "+".join(kinds)
    if stop_why.startswith("epub "):
        reason = f"{stop_why} ({reason})"
    elif landmark_label and target == landmark_idx:
        reason = f"{reason}; {landmark_label} agrees"
    else:
        reason = f"{reason}; stopped at {stop_why}"
    return BodyStart(
        chapter_id=chap.chapter.id,
        block_id=block.id,
        sentence_id=block.sentences[0].id if block.sentences else None,
        skipped_chapter_ids=[chaps[i].chapter.id for i in skipped],
        reason=reason,
    )
