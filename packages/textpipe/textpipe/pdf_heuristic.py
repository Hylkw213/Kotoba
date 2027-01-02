"""Permissive-license PDF layout extraction: pypdfium2 + our own heuristics.

The PDF backend behind ``extract.extract_document`` (ADR 0026; design notes
and corpus results in ``packages/textpipe/SPIKE-pdfium-heuristic.md``). Produces the
``RawDocument`` tree -- Page -> Box (``boxclass``/bbox/max_fontsize/
header_level) -> Line -> Span (size/font/flags, bit 0 = superscript) --
without any ML layout model. It replaced PyMuPDF/pymupdf4llm (AGPL), whose
layout-model output the comments below still compare against where the
behaviour was matched deliberately.

Pipeline, per page:

1. **Chars** (pdfium text page, one ctypes round-trip per char): unicode,
   tight glyph box, baseline origin, effective font size (text-object size x
   char-matrix scale), font name/weight (cached per text object). Rotated
   (non-horizontal) chars -- margin stamps such as arXiv's vertical ID -- are
   set aside, never spoken (the layout model dropped those as page-header).
2. **Lines**: pdfium's own generated line breaks, plus a split on a large
   horizontal gap (table cells / column gutters) or a baseline jump that
   isn't a super/subscript. Superscript = clearly smaller than the line's
   dominant size *and* a raised baseline.
3. **Blocks**: consecutive lines merge while they stay in the same column,
   keep a normal line pitch (adaptive: the document's modal body pitch),
   keep size/weight, and don't start a new list item or an indented first
   line.
4. **Figures/tables** from page objects: raster images, clusters of vector
   paths (figures), groups of horizontal rules (booktabs-style tables).
   Text lines inside a figure are absorbed into the picture box (not spoken,
   same as the layout model); tables become empty ``table`` boxes (the
   layout model's table boxes had no text lines either -- their content was
   never spoken by the old path, and still isn't). A table without borders,
   found by its aligned columns of figures, does carry its rows as text: it
   is read in row order unless the book skips tables (`_aligned_tables`).
5. **Classification** with document-level statistics (modal body size):
   page-header/footer (edge band + page number / repetition / small font /
   all caps), caption (``Figure N:``/``Table N:``), footnote (small font in
   the bottom part of the page, marker or rule above), formula (math-font
   share), section-header + header_level (size ratio / bold / short /
   isolated; levels by distinct heading size), list-item (bullet/enumerator).

Scanned pages (too little native text) are OCR'd here with Tesseract via
pytesseract on a pdfium rendering; Tesseract's own block/paragraph/line
grouping becomes boxes, which then go through the same classification.
"""

from __future__ import annotations

import ctypes
import logging
import math
import re
import unicodedata
from array import array
from collections.abc import Iterable
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as R

from . import ocr_language as _ocr_language
from .extract import SUPERSCRIPT_END, SUPERSCRIPT_START, Box, Line, LineExtent, Page, RawDocument, Span
from .layout import is_chapter_heading
from .pdf_info import pdf_author, pdf_title

_log = logging.getLogger(__name__)

# Span.flags bits (the convention downstream code expects; originally
# PyMuPDF's).
FLAG_SUPERSCRIPT = 1
FLAG_ITALIC = 2
FLAG_SERIF = 4
FLAG_MONO = 8
FLAG_BOLD = 16

_SCAN_MIN_CHARS = 50
_SCAN_IMAGE_COVERAGE = 0.8
_LOGO_COVERAGE = 0.05  # a picture too small to have a page's text in it
_OUTLINE_SEGMENTS = 300  # lines and boxes take a few, a word drawn as outlines a hundred
_MIN_PICTURE_DIM = 60.0

_BULLET_RE = re.compile(r"^(?:[•●○◦▪▫■□‣⁃∙·–—-]\s|\(?[a-zA-Z]\)\s|\(?\d{1,3}[.)]\s|\[\d{1,4}\]\s)")
_CAPTION_RE = re.compile(r"^(?:figure|fig\.|table|listing|algorithm|plate|chart)\s*[\dIVXivx]+[a-z]?\s*[:.|]", re.IGNORECASE)
_FOOTNOTE_MARKER_RE = re.compile(r"^(?:[∗*†‡§¶‖#]|\d{1,3}(?=\s*[A-Za-z(“\"']))")
_PAGE_NUM_RE = re.compile(r"^(?:page\s+)?(?:\d{1,4}|[ivxlcdm]{1,7})(?:\s*(?:of|/)\s*\d{1,4})?$|^-\s*\d+\s*-$", re.IGNORECASE)
_MATH_FONT_RE = re.compile(r"^(?:CMMI|CMSY|CMEX|MSAM|MSBM|EUFM|EUSM|RSFS|STIXMath|CambriaMath|LatinModernMath|.*Math)", re.IGNORECASE)
_NUMBERED_CAPS_RE = re.compile(r"^(?:\d{1,2}(?:\.\d{1,2}){0,3}\.?|[IVXL]{1,5}\.|[A-Z]\.)\s+(\S.*)$")
# leaders are dots; a short run of underscores is a blank to fill in
# ("595 U. S. ___ (2022)"), only a long one is a leader
_LEADER_ONLY_RE = re.compile(r"^(?:[.·…‧∙ _]*[.·…‧∙][.·…‧∙ _]*|[_ ]*_{6,}[_ ]*)$")
_TRAILING_LEADER_RE = re.compile(
    # a dot run then a page number; a long dot run alone; or (pdfium's
    # order for some Word TOCs) a page number then dots. A prose ellipsis
    # ("... que toi au monde...") is not a leader.
    r"(?:[.·…‧∙]\s?){4,}\s*(?:\d{1,4}|[ivxlcdm]{1,7})\s*$|_{6,}\s*(?:\d{1,4}|[ivxlcdm]{1,7})\s*$|(?:[.·…‧∙_]\s?){8,}$|^\s*(?:\d{1,4}|[ivxlcdm]{1,7})\s*(?:[.·…‧∙]\s?){3,}$",
    re.IGNORECASE,
)
# a row label run into leader dots, then figures ("2022. . . . . 330,100")
_LEADER_FIGURES_RE = re.compile(r"(?:[.·…‧∙]\s?){4,}\s*[-–−(]?\$?\d")
# a table cell holding a figure: 330,100  11.5  (4.2)  -3%  $12  N  (X)  --
_FIGURE_RE = re.compile(
    r"^[(\[]?[-–−+±]?[$€£¥]?\d[\d,.]*%?[)\]]?[*†‡¹²³⁴⁵]?$|^[-–—]$|^\(?(?:N|NA|X|Z|B|S|D)\)?$"
)
# ... and what else stands in a column of them: .6  2007+2012  ±  3×10
_FIGURE_CELL_RE = re.compile(r"^[-–−+]?\.\d+%?$|^\d[\d.,]*(?:[+/×x±:–-]\d[\d.,]*)+%?$|^±$")
_SECTION_NUMBER_RE = re.compile(r"^(?:\d{1,2}(?:\.\d{1,2}){0,3}|[A-Z](?:\.\d{1,2}){0,3})\.?\s+[A-Z][a-z]")
_EQ_NUMBER_RE = re.compile(r"\(\d{1,3}[a-z]?\)$")
_BOLD_NAME_RE = re.compile(
    # TeX's bold fonts are named by Berry codes: CMBX10, CMB10, CMSSBX10,
    # EC "SFBX1200", "SFSX1440"
    r"bold|black|heavy|semibold|demi|-medi|medium|-bd\b|,bold|^(?:cmbx|cmb\d|cmssbx|cmbxsl|cmbxti|sfbx|sfsx|sfbi|eubx)",
    re.IGNORECASE,
)
_ITALIC_NAME_RE = re.compile(r"italic|oblique|-it\b|-ital", re.IGNORECASE)
_MONO_NAME_RE = re.compile(r"mono|courier|consol|tt\d|sftt|cmtt", re.IGNORECASE)


# --------------------------------------------------------------------------
# intermediate geometry (top-left origin, PDF points)
# --------------------------------------------------------------------------


@dataclass
class _Font:
    name: str
    size: float
    bold: bool
    italic: bool
    serif: bool
    mono: bool
    math: bool


@dataclass
class _Char:
    c: str
    x0: float
    y0: float
    x1: float
    y1: float
    base: float  # baseline y (top-left origin)
    font: _Font
    space_before: bool = False
    sup: bool = False
    in_fig: bool = False  # drawn by a text object inside a figure form XObject
    sub: bool = False
    obj: int = 0  # address of the pdfium text object that drew it


@dataclass
class _Line:
    chars: list[_Char]
    x0: float = 0.0
    y0: float = 0.0
    x1: float = 0.0
    y1: float = 0.0
    base: float = 0.0
    size: float = 0.0
    bold: bool = False
    text: str = ""
    absorbed: bool = False
    par: tuple | None = None  # OCR: Tesseract's paragraph

    @property
    def in_fig(self) -> bool:
        return sum(c.in_fig for c in self.chars) * 2 > len(self.chars)

    def finish(self) -> "_Line":
        cs = self.chars
        sizes = Counter(round(c.font.size, 1) for c in cs if c.c.strip())
        self.size = sizes.most_common(1)[0][0] if sizes else (cs[0].font.size if cs else 0.0)
        normal = [c for c in cs if c.font.size >= self.size * 0.85] or cs
        bases = sorted(c.base for c in normal)
        self.base = bases[len(bases) // 2]
        for c in cs:
            # superscript: clearly smaller than the line's dominant size, its
            # baseline raised by a meaningful fraction of that size -- and
            # not a stacked fraction's numerator (something sits below it)
            c.sup = c.font.size <= self.size * 0.82 and (self.base - c.base) >= self.size * 0.18
            c.sub = c.font.size <= self.size * 0.82 and (c.base - self.base) >= self.size * 0.1
            if c.sup:
                w = max(0.1, c.x1 - c.x0)
                for d in cs:
                    if d is not c and d.base > c.base + 0.3 * self.size and min(c.x1, d.x1) - max(c.x0, d.x0) > 0.5 * w:
                        c.sup = False
                        break
        self.x0 = min(c.x0 for c in cs)
        self.x1 = max(c.x1 for c in cs)
        self.y0 = min(c.y0 for c in cs)
        self.y1 = max(c.y1 for c in cs)
        heavy = sum(len(c.c) for c in cs if c.font.bold and not c.sup)
        total = sum(len(c.c) for c in cs if not c.sup and c.c.strip())
        self.bold = total > 0 and heavy >= 0.6 * total
        self.text = "".join((" " if c.space_before else "") + c.c for c in cs).strip()
        return self

    @property
    def tail_bold(self) -> bool:
        """Is the line's last word set in a bold font?"""
        for c in reversed(self.chars):
            if c.c.isalnum() and not c.sup:
                return c.font.bold
        return self.bold

    @property
    def tail_size(self) -> float:
        """Type size at the line's end (a line opening with a run-in
        heading in small capitals ends in body type)."""
        for c in reversed(self.chars):
            if c.c.isalnum() and not c.sup and not c.sub:
                return c.font.size
        return self.size

    @property
    def head_size(self) -> float:
        for c in self.chars:
            if c.c.isalnum() and not c.sup and not c.sub:
                return c.font.size
        return self.size

    @property
    def math_share(self) -> float:
        n = sum(1 for c in self.chars if c.c.strip())
        m = sum(1 for c in self.chars if c.c.strip() and c.font.math)
        return m / n if n else 0.0


@dataclass
class _Block:
    lines: list[_Line] = field(default_factory=list)
    kind: str = "text"
    level: int = 0
    image_bbox: tuple[float, float, float, float] | None = None
    figures: bool = False  # a table of rows of figures (`_leader_rows`)
    table_text: str = ""  # a table that can be read aloud: its rows, in order

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        if self.image_bbox is not None and not self.lines:
            return self.image_bbox
        bb = (
            min(l.x0 for l in self.lines),
            min(l.y0 for l in self.lines),
            max(l.x1 for l in self.lines),
            max(l.y1 for l in self.lines),
        )
        if self.image_bbox is not None:
            ib = self.image_bbox
            bb = (min(bb[0], ib[0]), min(bb[1], ib[1]), max(bb[2], ib[2]), max(bb[3], ib[3]))
        return bb

    @property
    def text(self) -> str:
        return "\n".join(l.text for l in self.lines)

    @property
    def size(self) -> float:
        c: Counter[float] = Counter()
        for l in self.lines:
            c[l.size] += max(1, len(l.text))
        return c.most_common(1)[0][0] if c else 0.0

    @property
    def bold(self) -> bool:
        return bool(self.lines) and all(l.bold for l in self.lines)


@dataclass
class _PageData:
    index: int
    width: float
    height: float
    lines: list[_Line]
    blocks: list[_Block] = field(default_factory=list)
    images: list[tuple[float, float, float, float]] = field(default_factory=list)
    figures: list[tuple[float, float, float, float]] = field(default_factory=list)
    tables: list[tuple[float, float, float, float]] = field(default_factory=list)
    hrules: list[tuple[float, float, float, float]] = field(default_factory=list)
    ocred: bool = False
    ocr_error: str | None = None
    native_chars: int = 0
    any_chars: int = 0  # native chars in any direction (vertical CJK included)
    form_text: set = field(default_factory=set)  # text-object addresses inside figure forms
    form_figs: list = field(default_factory=list)  # bboxes of figure form XObjects
    frame: tuple | None = None  # user space -> this page's reading frame (affine)
    display_size: tuple = (0.0, 0.0)  # width, height as a viewer shows the page
    region_blocks: list[_Block] = field(default_factory=list)  # pictures and tables
    turn: int = 0  # quarter turn the page was given for reading (Page.turn)


# --------------------------------------------------------------------------
# page frame: user space -> top-left "reading" frame (PDF points)
# --------------------------------------------------------------------------


Affine = tuple[float, float, float, float, float, float]  # x' = a*x + c*y + e, y' = b*x + d*y + f


def _compose(f: Affine, g: Affine) -> Affine:
    """f after g."""
    a1, b1, c1, d1, e1, f1 = f
    a2, b2, c2, d2, e2, f2 = g
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _apply(m: Affine, x: float, y: float) -> tuple[float, float]:
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


def _map_box(m: Affine, l: float, b: float, r: float, t: float) -> tuple[float, float, float, float]:
    pts = [_apply(m, x, y) for x in (l, r) for y in (b, t)]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _display_affine(page) -> tuple[Affine, float, float]:
    """User space -> display space as a viewer shows the page: top-left
    origin, y down, /Rotate and the CropBox origin applied (pdfium's own
    page-to-device mapping, sampled at three points). Returns (affine,
    display width, display height)."""
    w, h = page.get_size()
    scale = 1000
    dx, dy = ctypes.c_int(), ctypes.c_int()

    def dev(x: float, y: float) -> tuple[float, float]:
        R.FPDF_PageToDevice(page.raw, 0, 0, int(round(w * scale)), int(round(h * scale)), 0, ctypes.c_double(x), ctypes.c_double(y), ctypes.byref(dx), ctypes.byref(dy))
        return dx.value / scale, dy.value / scale

    try:
        o = dev(0.0, 0.0)
        px = dev(100.0, 0.0)
        py = dev(0.0, 100.0)
        m = ((px[0] - o[0]) / 100, (px[1] - o[1]) / 100, (py[0] - o[0]) / 100, (py[1] - o[1]) / 100, o[0], o[1])
    except Exception:
        m = (1.0, 0.0, 0.0, -1.0, 0.0, h)
    return m, w, h


def _direction(m: Affine, a: float, b: float) -> int | None:
    """Quarter-turn (0/90/180/270) of a char whose user-space baseline
    direction is (a, b), in frame ``m``; None for a diagonal char."""
    x = m[0] * a + m[2] * b
    y = m[1] * a + m[3] * b
    n = math.hypot(x, y)
    if n <= 0:
        return None
    if abs(y) <= 0.02 * n:
        return 0 if x > 0 else 180
    if abs(x) <= 0.02 * n:
        return 90 if y > 0 else 270
    return None


# --------------------------------------------------------------------------
# 1. chars + 2. lines
# --------------------------------------------------------------------------


def _font_for(obj, tp_raw, i, cache: dict) -> _Font:
    key = ctypes.cast(obj, ctypes.c_void_p).value if obj else None
    f = cache.get(key)
    if f is not None:
        return f
    size = float(R.FPDFText_GetFontSize(tp_raw, i))
    name = ""
    weight = -1
    pdf_flags = 0
    if obj:
        fs = ctypes.c_float()
        if R.FPDFTextObj_GetFontSize(obj, ctypes.byref(fs)):
            size = float(fs.value)
        m = R.FS_MATRIX()
        if R.FPDFPageObj_GetMatrix(obj, ctypes.byref(m)):
            scale = math.sqrt(abs(m.a * m.d - m.b * m.c))
            if scale > 0:
                size *= scale
        font = R.FPDFTextObj_GetFont(obj)
        if font:
            n = R.FPDFFont_GetBaseFontName(font, None, 0)
            if n > 0:
                buf = ctypes.create_string_buffer(n)
                R.FPDFFont_GetBaseFontName(font, buf, n)
                name = buf.value.decode("utf-8", "replace")
            weight = R.FPDFFont_GetWeight(font)
            pdf_flags = R.FPDFFont_GetFlags(font)
    name = re.sub(r"^[A-Z]{6}\+", "", name)  # subset prefix
    bold = (weight >= 600) or bool(_BOLD_NAME_RE.search(name)) or bool(pdf_flags & (1 << 18))
    italic = bool(_ITALIC_NAME_RE.search(name)) or bool(pdf_flags & (1 << 6))
    f = _Font(
        name=name,
        size=round(size, 2),
        bold=bold,
        italic=italic,
        serif=bool(pdf_flags & 2),
        mono=bool(pdf_flags & 1) or bool(_MONO_NAME_RE.search(name)),
        math=bool(_MATH_FONT_RE.match(name)),
    )
    cache[key] = f
    return f


def _read_chars(page):
    """One pass over pdfium's text page: raw per-char data in user space,
    each char's direction in display space."""
    disp, dw, dh = _display_affine(page)
    tp = page.get_textpage()
    items: list = []
    try:
        raw = tp.raw
        n = tp.count_chars()
        l, r, b, t = ctypes.c_double(), ctypes.c_double(), ctypes.c_double(), ctypes.c_double()
        ox, oy = ctypes.c_double(), ctypes.c_double()
        bl, br, bb, bt = ctypes.byref(l), ctypes.byref(r), ctypes.byref(b), ctypes.byref(t)
        bx, by = ctypes.byref(ox), ctypes.byref(oy)
        m = R.FS_MATRIX()
        bm = ctypes.byref(m)
        font_cache: dict = {}
        for i in range(n):
            u = R.FPDFText_GetUnicode(raw, i)
            if u in (10, 13):
                items.append(("\n",))
                continue
            if u in (32, 9, 0xA0) or u == 0:
                items.append((" ",))
                continue
            if 0xD800 <= u <= 0xDFFF or u > 0x10FFFF:  # no character: a wrong font table
                continue
            if (u < 32 and u != 2) or u == 0xFFFD:
                # a glyph with no Unicode mapping (pdfium hands back its
                # code or U+FFFD): nothing a voice can say. 2 is pdfium's
                # own marker for a soft hyphen (handled below).
                continue
            R.FPDFText_GetMatrix(raw, i, bm)
            d = _direction(disp, m.a, m.b)
            R.FPDFText_GetCharBox(raw, i, bl, br, bb, bt)
            R.FPDFText_GetCharOrigin(raw, i, bx, by)
            obj = R.FPDFText_GetTextObject(raw, i)
            font = _font_for(obj, raw, i, font_cache)
            items.append((u, font, d, l.value, b.value, r.value, t.value, ox.value, oy.value, obj))
    finally:
        tp.close()
    return items, disp, dw, dh


def _sideways(items) -> int:
    """The quarter turn (90/180/270) the page's *prose* runs in on screen,
    or 0. Counts only chars on long pdfium lines (>= 25 chars, one
    direction): rotated figure labels, table headers and margin stamps are
    short runs and must not turn a portrait page."""
    long_chars: Counter = Counter()
    run: list = []
    for it in items + [("\n",)]:
        if it[0] == "\n":
            ds = {r[2] for r in run}
            if len(run) >= 25 and len(ds) == 1:
                long_chars[ds.pop()] += len(run)
            run = []
        elif it[0] != " ":
            run.append(it)
    if not long_chars:
        return 0
    top, n = long_chars.most_common(1)[0]
    if top and n >= 200 and n >= 2 * long_chars.get(0, 0):
        return top
    return 0


def _is_cjk(u: int) -> bool:
    return 0x3000 <= u <= 0x30FF or 0x3400 <= u <= 0x9FFF or 0xF900 <= u <= 0xFAFF or 0x20000 <= u <= 0x3FFFF


def _vertical(items, disp) -> bool:
    """True if the page is set vertically (Japanese tategaki): most of its
    CJK chars follow the previous one *downwards* on screen. That holds for
    both ways PDFs draw it, upright glyphs placed below each other and a
    horizontal run turned a quarter, however short the columns are."""
    down = across = 0
    prev = None
    for it in items:
        if len(it) == 1 or not _is_cjk(it[0]):
            prev = None
            continue
        x, y = _apply(disp, it[7], it[8])
        if prev is not None:
            dx, dy = x - prev[0], y - prev[1]
            if dy > 2 * abs(dx):
                down += 1
            elif abs(dx) > 2 * abs(dy):
                across += 1
        prev = (x, y)
    return down >= 8 and down >= 2 * across


def _order_columns(items, frame) -> list:
    """Reading order for upright vertical text: ``items``' runs (pdfium makes
    each column one, but may list them left to right) sorted right to left,
    tier by tier on a page split into an upper and a lower half. ``frame`` is
    the turned page, where a column is a line. Ruby follows its column."""
    runs: list[list] = [[]]
    for it in items:
        if it[0] == "\n":
            runs.append([])
        else:
            runs[-1].append(it)
    geo = []  # (x0, x1, y centre, size, run)
    for run in runs:
        boxes = [(_map_box(frame, *it[3:7]), it[1].size) for it in run if len(it) > 1]
        if boxes:
            ys = sorted((b[1] + b[3]) / 2 for b, _ in boxes)
            geo.append((min(b[0] for b, _ in boxes), max(b[2] for b, _ in boxes), ys[len(ys) // 2], boxes[0][1], run))
    if not geo:
        return items
    sizes: Counter = Counter()
    for g in geo:
        sizes[g[3]] += len(g[4])
    body = sizes.most_common(1)[0][0]

    tiers: list[list] = []
    right = -math.inf
    for g in sorted(geo, key=lambda g: g[0]):
        if g[0] > right + body:  # a band no column crosses
            tiers.append([])
        tiers[-1].append(g)
        right = max(right, g[1])

    out: list = []
    for tier in tiers:
        cols: list[list] = []
        for g in sorted((g for g in tier if g[3] > 0.7 * body), key=lambda g: g[2]):
            if cols and g[2] - cols[-1][0][2] < 0.6 * body:
                cols[-1].append(g)  # pieces of one column
            else:
                cols.append([g])
        for col in cols:
            col.sort(key=lambda g: g[0])
        for g in (g for g in tier if g[3] <= 0.7 * body):
            # ruby sits right of its column, so just above it in the frame
            at = next((c for c in cols if c[0][2] > g[2]), cols[-1] if cols else None)
            if at is None:
                cols.append([g])
            else:
                at.append(g)
        for g in (g for col in cols for g in col):
            out.extend(g[4])
            out.append(("\n",))
    return out


def _unlisted_text_ems(page, seen: set) -> int:
    """Roughly how many chars the page's text objects draw that pdfium's
    text page leaves out: it drops a text object whose bounds have no
    width, which is what a run set sideways (tategaki, a rotated label) in
    a font that isn't embedded becomes when no installed font has its
    glyphs (CJK in a slim container) -- every glyph box is empty. Counted
    as the run's length in ems, so that whether a page has a text layer
    doesn't depend on the fonts installed."""
    total = 0.0

    def visit(raw_obj, depth: int) -> None:
        nonlocal total
        typ = R.FPDFPageObj_GetType(raw_obj)
        if typ == R.FPDF_PAGEOBJ_FORM and depth < 6:
            for i in range(R.FPDFFormObj_CountObjects(raw_obj)):
                visit(R.FPDFFormObj_GetObject(raw_obj, i), depth + 1)
            return
        if typ != R.FPDF_PAGEOBJ_TEXT or ctypes.cast(raw_obj, ctypes.c_void_p).value in seen:
            return
        fs = ctypes.c_float()
        if not R.FPDFTextObj_GetFontSize(raw_obj, ctypes.byref(fs)):
            return
        a, b, c, d, _, _ = _obj_matrix(raw_obj)
        size = fs.value * math.sqrt(abs(a * d - b * c))
        l, bt, r, t = ctypes.c_float(), ctypes.c_float(), ctypes.c_float(), ctypes.c_float()
        if size <= 0 or not R.FPDFPageObj_GetBounds(raw_obj, ctypes.byref(l), ctypes.byref(bt), ctypes.byref(r), ctypes.byref(t)):
            return
        total += max(r.value - l.value, t.value - bt.value) / size

    try:
        for i in range(R.FPDFPage_CountObjects(page.raw)):
            visit(R.FPDFPage_GetObject(page.raw, i), 0)
    except Exception:
        pass
    return int(total)


def _page_lines(page, pd: "_PageData") -> tuple[list[_Line], int, Counter]:
    """Native text layer -> list of _Line in content-stream order, in
    display space (top-left origin, /Rotate and CropBox applied). Sets
    ``pd.frame``/``pd.width``/``pd.height``.

    When the page's prose doesn't run left-to-right on screen (a page
    displayed sideways or upside down), the page's /Rotate is
    adjusted *in memory* so that it does: pdfium orders a text page's
    chars by display-space lines, which interleaves lines of sideways
    text. Chars outside the visible (CropBox) area, or running in another
    direction than the page's text (margin stamps, rotated table
    headers), are set aside, never spoken. Also returns the number of
    chars drawn by each text object (for telling a figure form apart from
    a page-wrapping form)."""
    items, disp, dw, dh = _read_chars(page)
    vertical = _vertical(items, disp)
    # Turned a quarter, columns read top to bottom and right to left become
    # lines read left to right and top to bottom, with ruby above them.
    top = 90 if vertical else _sideways(items)
    upright = vertical and 2 * sum(1 for it in items if len(it) > 1 and it[2] == 0) > sum(1 for it in items if len(it) > 1)
    if top:
        pd.turn = top
        page.set_rotation((page.get_rotation() - top) % 360)
        if upright:
            # Not read again: pdfium has each column as a line now, but on
            # the turned page it would make every char a line of its own.
            disp, dw, dh = _display_affine(page)
            items = _order_columns(items, disp)
        else:
            items, disp, dw, dh = _read_chars(page)
    frame, fw, fh = disp, dw, dh
    pd.frame, pd.width, pd.height = frame, fw, fh
    seen = {ctypes.cast(it[9], ctypes.c_void_p).value for it in items if len(it) > 1 and it[9]}
    pd.any_chars = sum(1 for it in items if len(it) > 1) + _unlisted_text_ems(page, seen)
    pd.display_size = (dw, dh)
    q = 0

    lines: list[_Line] = []
    cur: list[_Char] = []
    pending_space = False
    native = 0
    obj_chars: Counter = Counter()

    def flush():
        nonlocal cur
        if cur:
            lines.append(_Line(cur).finish())
        cur = []

    for it in items:
        if it[0] == "\n":
            flush()
            pending_space = False
            continue
        if it[0] == " ":
            pending_space = True
            continue
        u, font, d, ul, ub, ur, ut, uox, uoy, obj = it
        if d != q and not (upright and d == 90):  # 90: Latin turned in an upright column
            continue  # rotated/vertical relative to the page's text -- never spoken
        x0, y0, x1, y1 = _map_box(frame, ul, ub, ur, ut)
        _, base = _apply(frame, uox, uoy)
        if x1 < -1 or y1 < -1 or x0 > fw + 1 or y0 > fh + 1:
            continue  # outside the CropBox: not visible
        ch = "-" if u in (2, 0xFFFE) else chr(u)
        # an inkless glyph box (pdfium's minimum is 0.001 em): a space-like
        # glyph, or a font that isn't embedded and has no installed
        # substitute with that glyph (CJK in a slim container) -- size it
        # from the font instead, so layout doesn't depend on system fonts
        eps = 0.01 * font.size
        if x1 - x0 <= eps:
            x1 = x0 + font.size * 0.3
        if y1 - y0 <= eps:
            y0, y1 = base - font.size * 0.7, base
        native += 1
        c = _Char(ch, x0, y0, x1, y1, base, font)
        if obj:
            c.obj = ctypes.cast(obj, ctypes.c_void_p).value or 0
            obj_chars[c.obj] += 1
        if cur:
            prev = cur[-1]
            gap = x0 - prev.x1
            size = max(prev.font.size, font.size)
            jump = abs(base - prev.base)
            size_change = abs(font.size - prev.font.size) > 0.15 * size
            if gap > 1.5 * size or gap < -3 * size or (jump > 0.6 * size and not size_change) or jump > 1.2 * size:
                flush()
                c.space_before = pending_space
            elif pending_space:
                # pdfium's own word segmentation (real + generated
                # spaces); glyph-box gaps are unreliable (side bearings)
                c.space_before = True
        pending_space = False
        cur.append(c)
    flush()
    return lines, native, obj_chars  # fragments; merged after figure absorption


# Two letters of a script that can be set with its letters apart.
_SPACED_RE = re.compile(r"[^\W\d_\u0590-\u08ff\u3000-\U0010ffff]{2}$")


def _join_spaced_letters(line: _Line) -> None:
    """Text set with its letters apart (CSS "letter-spacing"): pdfium puts a
    space in some or all of the gaps within a word too ("The qui c k br own").
    Takes those out again: a space between words is wider than what is between
    most letters. Further apart than this, it may be a row of single letters."""
    chars = line.chars
    pairs = [(b.x0 - a.x1, b) for a, b in zip(chars, chars[1:]) if _SPACED_RE.match(a.c + b.c)]
    size = chars[0].font.size
    gaps = sorted(gap for gap, _ in pairs)
    if len(gaps) < 4 or chars[0].font.mono:
        return
    usual = gaps[len(gaps) // 2]
    # Even the closest letters are apart then; in an ordinary sans-serif only most are.
    if gaps[len(gaps) // 10] < 0.14 * size or usual >= 0.28 * size:
        return
    for gap, b in pairs:
        if b.space_before and gap < usual + 0.15 * size:
            b.space_before = False
    line.finish()


def _merge_visual_lines(frags: list[_Line]) -> list[_Line]:
    """Re-join fragments that pdfium (or the gap/baseline split above)
    broke off a single visual line: inline math (stacked fractions, radicals,
    sub/superscripts on their own baseline), an equation number far to the
    right of a display formula. A fragment joins the previous line when it
    overlaps that line's core band (baseline-ascent .. baseline+descent),
    doesn't start left of it, and isn't separated by a column-sized gap."""
    out: list[_Line] = []
    for f in frags:
        if out:
            p = out[-1]
            core_top = p.base - 0.75 * p.size
            core_bot = p.base + 0.2 * p.size
            ov = min(f.y1, core_bot) - max(f.y0, core_top)
            gap = f.x0 - p.x1
            eqnum = bool(_EQ_NUMBER_RE.fullmatch(f.text)) and f.text.startswith("(")
            if (
                ov > max(0.8, 0.15 * (f.y1 - f.y0))
                and f.x0 >= p.x0 - 1
                and (gap <= 1.5 * p.size or eqnum)
            ):
                if f.chars and not f.chars[0].space_before and gap > 0.15 * p.size:
                    f.chars[0].space_before = True
                p.chars.extend(f.chars)
                p.finish()
                continue
        out.append(f)
    for line in out:
        _join_spaced_letters(line)
    return out


# --------------------------------------------------------------------------
# page objects: images, vector figures, table rules
# --------------------------------------------------------------------------


def _invisible_path(raw_obj) -> bool:
    """A path that paints nothing visible: neither filled nor stroked (a
    clip shape), or only filled in white -- Word draws a white rectangle
    behind every line of a shaded/highlighted paragraph."""
    try:
        fill, stroke = ctypes.c_int(), ctypes.c_int()
        if not R.FPDFPath_GetDrawMode(raw_obj, ctypes.byref(fill), ctypes.byref(stroke)):
            return False
        if stroke.value:
            return False
        if not fill.value:
            return True
        r, g, b, a = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
        if not R.FPDFPageObj_GetFillColor(raw_obj, ctypes.byref(r), ctypes.byref(g), ctypes.byref(b), ctypes.byref(a)):
            return False
        return a.value == 0 or min(r.value, g.value, b.value) >= 250
    except Exception:
        return False


def _form_stats(raw_obj, depth: int = 0, texts: list | None = None) -> tuple[int, bool, int]:
    """(vector object count, contains an image, text object count) of a form
    XObject, recursively (nested forms counted by their contents)."""
    n_paths, has_img, n_text = 0, False, 0
    if depth > 6:
        return n_paths, has_img, n_text
    try:
        for i in range(R.FPDFFormObj_CountObjects(raw_obj)):
            sub = R.FPDFFormObj_GetObject(raw_obj, i)
            t = R.FPDFPageObj_GetType(sub)
            if t == R.FPDF_PAGEOBJ_IMAGE:
                has_img = True
            elif t == R.FPDF_PAGEOBJ_TEXT:
                n_text += 1
                if texts is not None:
                    texts.append(ctypes.cast(sub, ctypes.c_void_p).value)
            elif t == R.FPDF_PAGEOBJ_SHADING or (t == R.FPDF_PAGEOBJ_PATH and not _invisible_path(sub)):
                n_paths += 1
            elif t == R.FPDF_PAGEOBJ_FORM:
                a, b, c = _form_stats(sub, depth + 1, texts)
                n_paths += a
                has_img = has_img or b
                n_text += c
    except Exception:
        pass
    return n_paths, has_img, n_text


def _obj_matrix(raw_obj) -> Affine:
    m = R.FS_MATRIX()
    if R.FPDFPageObj_GetMatrix(raw_obj, ctypes.byref(m)):
        return (m.a, m.b, m.c, m.d, m.e, m.f)
    return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _obj_box(raw_obj, m: Affine) -> tuple[float, float, float, float] | None:
    """Visible bounds of a page object (in its parent's space) mapped by
    ``m``: its own bounds cut down to its clip path, if any. An image or
    background placed far larger than the page and clipped to a small
    window has raw bounds tens of thousands of points tall."""
    l, b, r, t = ctypes.c_float(), ctypes.c_float(), ctypes.c_float(), ctypes.c_float()
    if not R.FPDFPageObj_GetBounds(raw_obj, ctypes.byref(l), ctypes.byref(b), ctypes.byref(r), ctypes.byref(t)):
        return None
    box = [l.value, b.value, r.value, t.value]
    try:
        clip = R.FPDFPageObj_GetClipPath(raw_obj)
        if clip:
            x, y = ctypes.c_float(), ctypes.c_float()
            for i in range(R.FPDFClipPath_CountPaths(clip)):
                xs, ys = [], []
                for j in range(R.FPDFClipPath_CountPathSegments(clip, i)):
                    seg = R.FPDFClipPath_GetPathSegment(clip, i, j)
                    if seg and R.FPDFPathSegment_GetPoint(seg, ctypes.byref(x), ctypes.byref(y)):
                        xs.append(x.value)
                        ys.append(y.value)
                if xs:
                    box = [max(box[0], min(xs)), max(box[1], min(ys)), min(box[2], max(xs)), min(box[3], max(ys))]
    except Exception:
        pass
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    return _map_box(m, *box)


def _box4(values: Iterable[float]) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = values
    return x0, y0, x1, y1


def _clip(bb, w: float, h: float):
    if bb is None:
        return None
    x0, y0, x1, y1 = max(0.0, bb[0]), max(0.0, bb[1]), min(w, bb[2]), min(h, bb[3])
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def _form_extent(raw_obj, m: Affine, w: float, h: float, depth: int = 0):
    """Visible extent of a form XObject's drawing in the page frame: the
    union of its children's (clipped) boxes. The form's own bounds are
    unreliable -- an oversized, clipped background path or image can make
    them tens of thousands of points tall."""
    out = None
    if depth > 6:
        return out
    try:
        cm = _compose(m, _obj_matrix(raw_obj))
        for i in range(R.FPDFFormObj_CountObjects(raw_obj)):
            sub = R.FPDFFormObj_GetObject(raw_obj, i)
            t = R.FPDFPageObj_GetType(sub)
            if t == R.FPDF_PAGEOBJ_FORM:
                bb = _form_extent(sub, cm, w, h, depth + 1)
            else:
                bb = _clip(_obj_box(sub, cm), w, h)
                # a page-sized background/clip rectangle says nothing
                # about where the figure is
                if bb is not None and t != R.FPDF_PAGEOBJ_TEXT and (bb[2] - bb[0]) > 0.9 * w and (bb[3] - bb[1]) > 0.9 * h:
                    continue
            if bb is None:
                continue
            out = bb if out is None else (min(out[0], bb[0]), min(out[1], bb[1]), max(out[2], bb[2]), max(out[3], bb[3]))
    except Exception:
        pass
    return out


def _coverage(boxes, w: float, h: float, n: int = 64) -> float:
    """Share of the page covered by the union of ``boxes`` (grid sampled,
    so overlapping images aren't counted twice)."""
    if not boxes or w <= 0 or h <= 0:
        return 0.0
    hit = 0
    for gy in range(n):
        y = (gy + 0.5) * h / n
        for gx in range(n):
            x = (gx + 0.5) * w / n
            for bb in boxes:
                if bb[0] <= x <= bb[2] and bb[1] <= y <= bb[3]:
                    hit += 1
                    break
    return hit / (n * n)


def _underline(rule, lines: list[_Line]) -> bool:
    """A rule hugging the baseline of a text line and no wider than it: a
    hyperlink or emphasis underline, not a table rule (table rules sit
    clearly below a row and span the whole table, not one cell)."""
    ry = (rule[1] + rule[3]) / 2
    for ln in lines:
        if ln.x0 - 2 <= rule[0] and rule[2] <= ln.x1 + 2 and -0.1 * ln.size <= ry - ln.base <= 0.3 * ln.size:
            return True
    return False


def _wider_line_between(lines: list[_Line], x0: float, x1: float, top: float, bottom: float) -> bool:
    """Is there a text line between ``top`` and ``bottom`` that overlaps
    the column x0..x1 but sticks out of it by more than an em, or spans
    it as a line of prose? Table cells stay inside their table and are
    short; running text means the rules above and below belong to two
    separate boxes."""
    for ln in lines:
        if ln.y0 >= top - 1 and ln.y1 <= bottom + 1 and ln.x1 > x0 and ln.x0 < x1:
            if ln.x0 < x0 - ln.size or ln.x1 > x1 + ln.size:
                return True
            # a full-width line of prose (tables as wide as the text
            # column, the paragraph between them just as wide)
            if ln.x1 - ln.x0 >= 0.9 * (x1 - x0) and _prose_line(ln, ln.size):
                return True
    return False


def _page_objects(page, pd: _PageData, obj_chars: Counter | None = None, native: int = 0) -> None:
    """Images, vector figures and table rules, in the page frame (bounds
    mapped from user space and clipped to the visible page). Form XObjects
    are judged as a whole (a figure, e.g. LaTeX's ``\\includegraphics`` of a
    PDF) unless most of the page's text is drawn inside them -- then they
    merely wrap the page content (re-stamped arXiv PDFs, pdfpages, some
    print-to-PDF drivers) and their children are examined instead, as if
    they were top-level objects (mapped through the form's matrix)."""
    width, height = pd.width, pd.height
    obj_chars = obj_chars or Counter()
    paths: list[tuple[tuple[float, float, float, float], int]] = []

    def visit(raw_obj, typ: int, m: Affine, depth: int) -> None:
        if typ not in (R.FPDF_PAGEOBJ_IMAGE, R.FPDF_PAGEOBJ_PATH, R.FPDF_PAGEOBJ_SHADING, R.FPDF_PAGEOBJ_FORM):
            return
        weight = 1
        if typ == R.FPDF_PAGEOBJ_FORM:
            texts: list = []
            n_paths, has_img, n_text = _form_stats(raw_obj, 0, texts)
            form_chars = sum(obj_chars.get(t, 0) for t in texts)
            if depth < 6 and form_chars >= 200 and form_chars >= 0.5 * max(1, native):
                cm = _compose(m, _obj_matrix(raw_obj))
                for i in range(R.FPDFFormObj_CountObjects(raw_obj)):
                    sub = R.FPDFFormObj_GetObject(raw_obj, i)
                    visit(sub, R.FPDFPageObj_GetType(sub), cm, depth + 1)
                return
            if n_paths == 0 and not has_img:
                return  # text-only form: its text is in the text layer
            bbox = _form_extent(raw_obj, m, width, height)
            if bbox is None:
                return
            w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
            if (has_img or n_paths >= 6) and w >= _MIN_PICTURE_DIM / 2 and h >= _MIN_PICTURE_DIM / 2 and w * h < 0.85 * width * height:
                # an embedded graphic (e.g. LaTeX \includegraphics of a PDF):
                # a figure as a whole, its text objects are figure labels
                pd.form_figs.append(bbox)
                pd.form_text.update(texts)
                return
            if has_img:
                typ = R.FPDF_PAGEOBJ_IMAGE
            else:
                weight = n_paths
        else:
            if typ == R.FPDF_PAGEOBJ_PATH and _invisible_path(raw_obj):
                return
            bbox = _clip(_obj_box(raw_obj, m), width, height)
            if bbox is None:
                return
            w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if typ == R.FPDF_PAGEOBJ_IMAGE:
            if w > 2 and h > 2:
                pd.images.append(bbox)
            return
        # full-page backgrounds / frames never make a figure
        if w > 0.9 * width and h > 0.9 * height:
            return
        if h <= 2.5 and w >= 30 and w > 8 * h:
            pd.hrules.append(bbox)
            return
        paths.append((bbox, weight))

    frame = pd.frame
    assert frame is not None  # set before a page's objects are read
    try:
        objs = list(page.get_objects(max_depth=1))
    except Exception:
        objs = []
    for obj in objs:
        try:
            visit(obj.raw, obj.type, frame, 0)
        except Exception:
            continue

    # cluster vector paths into figure regions
    clusters: list[list[float]] = []
    for bb, wt in sorted(paths, key=lambda p: (p[0][1], p[0][0])):
        merged = None
        for cl in clusters:
            if bb[0] <= cl[2] + 8 and bb[2] >= cl[0] - 8 and bb[1] <= cl[3] + 8 and bb[3] >= cl[1] - 8:
                cl[0], cl[1], cl[2], cl[3] = min(cl[0], bb[0]), min(cl[1], bb[1]), max(cl[2], bb[2]), max(cl[3], bb[3])
                cl[4] += wt
                merged = cl
                break
        if merged is None:
            clusters.append([bb[0], bb[1], bb[2], bb[3], wt])
    # re-merge clusters that grew into each other
    changed = True
    while changed:
        changed = False
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                a, c = clusters[i], clusters[j]
                if a[0] <= c[2] + 8 and a[2] >= c[0] - 8 and a[1] <= c[3] + 8 and a[3] >= c[1] - 8:
                    a[0], a[1], a[2], a[3] = min(a[0], c[0]), min(a[1], c[1]), max(a[2], c[2]), max(a[3], c[3])
                    a[4] += c[4]
                    del clusters[j]
                    changed = True
                    break
            if changed:
                break
    for x0, y0, x1, y1, count in clusters:
        if count >= 6 and (x1 - x0) >= _MIN_PICTURE_DIM and (y1 - y0) >= _MIN_PICTURE_DIM / 2:
            pd.figures.append((x0, y0, x1, y1))

    # tables: >= 2 horizontal rules with (nearly) the same horizontal extent,
    # stacked within a plausible table height, with text between them.
    rules = sorted((r for r in pd.hrules if not _underline(r, pd.lines)), key=lambda b: b[1])
    used = set()
    for i, a in enumerate(rules):
        if i in used:
            continue
        group = [a]
        for j in range(i + 1, len(rules)):
            b = rules[j]
            if abs(b[0] - a[0]) < 6 and abs(b[2] - a[2]) < 6 and b[1] - group[-1][3] < 300:
                if _wider_line_between(pd.lines, a[0], a[2], group[-1][3], b[1]):
                    break  # a paragraph wider than the "table" runs between: two boxes
                group.append(b)
                used.add(j)
        if len(group) >= 2:
            pd.tables.append((min(g[0] for g in group), group[0][1], max(g[2] for g in group), group[-1][3]))


# --------------------------------------------------------------------------
# OCR (scanned pages)
# --------------------------------------------------------------------------


def _ocr_page_lines(page, width: float, height: float, lang: str, dpi: int = 300) -> list[_Line]:
    """Tesseract word boxes -> _Lines; returns lines grouped per Tesseract
    paragraph via a ``par`` marker on the first line (see _ocr_blocks)."""
    from textpipe import tesseract

    scale = dpi / 72.0
    img = page.render(scale=scale, grayscale=True).to_pil()
    data = tesseract.image_to_data(img, lang)
    groups: dict[tuple[int, int, int], list[int]] = {}
    order: list[tuple[int, int, int]] = []
    for k in range(len(data["text"])):
        txt = (data["text"][k] or "").strip()
        if not txt or float(data["conf"][k]) < 0:
            continue
        key = (data["block_num"][k], data["par_num"][k], data["line_num"][k])
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(k)
    lines: list[_Line] = []
    for key in order:
        chars: list[_Char] = []
        idx = groups[key]
        hs = sorted(data["height"][k] / scale for k in idx)
        line_h = hs[len(hs) // 2]
        # word box height ~ ascender-to-descender of the line's letters;
        # ~0.75 of the font size is a usable proxy for relative comparisons
        font = _Font("OCR", round(line_h / 0.75, 1), False, False, False, False, False)
        for wi, k in enumerate(idx):
            x0 = data["left"][k] / scale
            y0 = data["top"][k] / scale
            x1 = x0 + data["width"][k] / scale
            y1 = y0 + data["height"][k] / scale
            word = data["text"][k].strip()
            # no space between Chinese/Japanese "words": they aren't written apart
            spaced = wi > 0 and not (_is_cjk(ord(word[0])) and _is_cjk(ord(chars[-1].c[-1])))
            chars.append(_Char(word, x0, y0, x1, y1, y1, font, space_before=spaced))
        ln = _Line(chars).finish()
        for c in chars:
            c.sup = False
        ln.par = key[:2]
        lines.append(ln)
    return lines


# --------------------------------------------------------------------------
# 3. blocks
# --------------------------------------------------------------------------


def _inside(line: _Line, bb, pad: float = 2.0) -> bool:
    cx = (line.x0 + line.x1) / 2
    cy = (line.y0 + line.y1) / 2
    return bb[0] - pad <= cx <= bb[2] + pad and bb[1] - pad <= cy <= bb[3] + pad


def _modal_pitch(pages: list[_PageData], body: float) -> float:
    c: Counter[float] = Counter()
    for pd in pages:
        prev = None
        for ln in pd.lines:
            if prev is not None and abs(ln.size - body) < 0.6 and abs(prev.size - body) < 0.6:
                d = ln.base - prev.base
                if 0.8 * body < d < 2.5 * body:
                    c[round(d * 2) / 2] += 1
            prev = ln
    return c.most_common(1)[0][0] if c else 1.2 * body


def _build_blocks(lines: list[_Line], pitch: float, body: float) -> list[_Block]:
    blocks: list[_Block] = []
    cur: _Block | None = None
    for ln in lines:
        if ln.absorbed or not ln.text:
            continue
        if cur is not None and _continues(cur, ln, pitch, body):
            cur.lines.append(ln)
            continue
        cur = _Block([ln])
        blocks.append(cur)
    return blocks


def _wraps_into(p: _Line, ln: _Line, block_right: float, size: float) -> bool:
    """A line that merely *looks* like a new list item ("34. Right: ...",
    "(b) ...") but continues a paragraph: the previous line runs to the
    block's right edge and breaks mid-sentence (hyphen, lowercase letter,
    comma). Bullet glyphs always start a new item."""
    if ln.text[:1] in "•●○◦▪▫■□‣⁃∙·":
        return False
    long_line = p.x1 - p.x0 >= 15 * size  # a wrapped prose line, not "1. Apples"
    return long_line and p.x1 >= max(block_right, ln.x1) - 1.5 * size and bool(re.search(r"[-a-z,]$", p.text))


def _continues(b: _Block, ln: _Line, pitch: float, body: float) -> bool:
    p = b.lines[-1]
    if ln.par is not None and p.par is not None:
        return ln.par == p.par  # OCR: trust Tesseract's paragraphing
    size = max(p.size, ln.size)
    if abs(p.size - ln.size) > max(0.6, 0.08 * size) and abs(p.tail_size - ln.head_size) > max(0.6, 0.08 * size):
        return False
    centered = abs((ln.x0 + ln.x1) / 2 - (p.x0 + p.x1) / 2) < 0.8 * size
    if p.bold != ln.bold and (len(p.text) < 120 or len(ln.text) < 120):
        # a bold heading line followed by body text starts a new block --
        # except in centered stacks of short lines (an author/affiliation
        # cell on a title page: bold name over plain affiliation/email)
        if not (centered and len(p.text) < 60 and len(ln.text) < 60):
            return False
    bx0, _, bx1, _ = b.bbox
    if ln.x0 > bx1 or ln.x1 < bx0:
        return False
    d = ln.base - p.base
    expected = pitch if abs(size - body) < 0.6 else 1.2 * size
    if d <= 0.3 * size or d > expected * 1.22 + 0.5:
        return False
    if _BULLET_RE.match(ln.text) and not _wraps_into(p, ln, bx1, size):
        return False
    # first-line indent: previous line sits at the block's left margin and
    # this one starts clearly to its right
    left = min(l.x0 for l in b.lines)
    # (needs >= 2 lines so far: a 1-line block followed by an indented line
    # is a hanging indent -- list item, bibliography entry -- not a new
    # paragraph)
    if ln.x0 - left > 0.9 * size and abs(p.x0 - left) < 0.5 * size and not centered and len(b.lines) >= 2:
        return False
    return True


# --------------------------------------------------------------------------
# 5. classification
# --------------------------------------------------------------------------


def _norm_rep(text: str) -> str:
    t = re.sub(r"\d+", "#", text.strip().lower())
    return re.sub(r"\b[ivxlcdm]+\b", "#", t)


def _text_words(b: _Block) -> int:
    """Words of >= 3 letters set entirely in a text (non-math) font."""
    n = 0
    for ln in b.lines:
        word: list[_Char] = []
        for c in (*ln.chars, None):
            if c is not None and c.c.isalpha() and not (word and c.space_before):
                word.append(c)
                continue
            if len(word) >= 3 and not any(w.font.math for w in word):
                n += 1
            word = [c] if c is not None and c.c.isalpha() else []
    return n


_WORDLIKE_RE = re.compile(r"^(?:\d{1,4}[.)]?|[IVXLC]{1,6}\.?|[A-ZÀ-Þ]?[a-zß-ÿ]+(?:['’][a-z]{1,2})?|[A-ZÀ-Þ]+(?:['’][A-Z]{1,2})?)$")
_VOWEL_RE = re.compile(r"[aeiouyäöüéèêàâîôûáíóúAEIOUYÄÖÜÉÈÊÀÂÎÔÛÁÍÓÚ]")


def _ocr_heading_text(text: str, ratio: float) -> bool:
    """Can this OCR'd line be a heading? OCR type size is estimated from
    word boxes and swings +-20% with capitals and descenders: a line only
    a little bigger than the body must be in capitals ("AUTHOR'S NOTE",
    a poem title), and every OCR heading must be made of word-like tokens
    (not "2N BT N VR A" or "WwwhNdNoNoN" read off a smudge or a stamp)."""
    if text[:1] in "\"“”„«»‘'":
        return False  # a line of dialogue
    tokens = [t.strip(".,;:!?'’\"“”()[]-–—*") for t in text.split()]
    tokens = [t for t in tokens if t]
    if not tokens:
        return False

    def wordlike(t: str) -> bool:
        if not _WORDLIKE_RE.match(t):
            return False
        t = re.sub(r"['’]", "", t)
        return not t.isalpha() or len(t) == 1 and t in "AaIiOo" or (len(t) > 1 and bool(_VOWEL_RE.search(t)))

    if sum(wordlike(t) for t in tokens) < 0.8 * len(tokens):
        return False
    letters = [ch for ch in text if ch.isalpha()]
    caps = bool(letters) and sum(ch.isupper() for ch in letters) >= 0.8 * len(letters)
    return caps or ratio >= 1.5


def _place_key(b: _Block, pd: _PageData) -> tuple:
    # (no x: verso and recto pages mirror the running head left/right)
    x0, y0, x1, y1 = b.bbox
    return (_norm_rep(b.text), round(y0 / (0.015 * pd.height)))


def _page_numbers(pages: list[_PageData]) -> set[int]:
    """The ids of the lines at the top and bottom whose number goes up with
    the pages: "12", "The Long Road 12". Not where a page has its number
    somewhere else: a book's short chapters go up with the pages as well."""
    rows: dict[tuple[str, int], dict[int, list[int]]] = defaultdict(lambda: defaultdict(list))
    for i, pd in enumerate(pages):
        edges = [
            b for b in pd.blocks
            if len(b.lines) <= 2 and len(b.text) <= 120
            and (b.bbox[1] <= pd.height * 0.2 or b.bbox[3] >= pd.height * 0.8)
        ]
        numbers = [
            b for b in edges
            if _PAGE_NUM_RE.match(b.text.strip()) and (b.bbox[3] <= pd.height * 0.09 or b.bbox[1] >= pd.height * 0.91)
        ]
        for b in edges:
            if any(n is not b and n.size < b.size for n in numbers):
                continue
            for n in re.findall(r"\d{1,4}", b.text):
                rows[_norm_rep(b.text), int(n) - i][i].append(id(b))
    enough = min(3, max(2, len(pages)))
    return {b for row in rows.values() if len(row) >= enough for ids in row.values() for b in ids}


def _classify(pages: list[_PageData], body: float) -> None:
    n_pages = len(pages)
    # running header/footer candidates: short blocks in the page-edge bands
    top_c: Counter[str] = Counter()
    bot_c: Counter[str] = Counter()
    top_texts: Counter[tuple] = Counter()
    top_heads: Counter[str] = Counter()
    page_numbers = _page_numbers(pages)
    # designed running heads can sit below the edge band (a banner at
    # 11% of the page): the same short text in the same place on at
    # least half the pages
    place_c: Counter[tuple] = Counter()
    for pd in pages:
        for b in pd.blocks:
            x0, y0, x1, y1 = b.bbox
            if len(b.lines) > 2 or len(b.text) > 120:
                continue
            if y0 <= pd.height * 0.2:
                top_texts[b.text.strip(), round(b.size)] += 1
                top_heads[_norm_rep(b.text)] += 1
            if y1 <= pd.height * 0.09:
                top_c[_norm_rep(b.text)] += 1
            elif y0 >= pd.height * 0.91:
                bot_c[_norm_rep(b.text)] += 1
            if y0 <= pd.height * 0.2 or y1 >= pd.height * 0.8:
                place_c[_place_key(b, pd)] += 1

    heading_sizes: Counter[float] = Counter()
    for pd in pages:
        footnote_zone_top: float | None = None
        xs = Counter(round(l.x0) for b in pd.blocks for l in b.lines if abs(l.size - body) < 0.6)
        margin = xs.most_common(1)[0][0] if xs else 0.0
        for bi, b in enumerate(pd.blocks):
            if b.kind != "text":
                continue
            text = b.text.strip()
            x0, y0, x1, y1 = b.bbox
            short = len(b.lines) <= 2 and len(text) <= 120
            size = b.size
            # page header / footer
            in_top = y1 <= pd.height * 0.09
            in_bot = y0 >= pd.height * 0.91
            # (type size on an OCR'd page is a guess)
            heading = (
                short and not pd.ocred and y0 <= pd.height * 0.2
                and is_chapter_heading(text, size, body, top_texts[text, round(size)], id(b) in page_numbers)
            )
            if (
                id(b) in page_numbers and not heading and not pd.ocred
                and (_PAGE_NUM_RE.match(text) or (size >= 1.15 * body and top_heads[_norm_rep(text)] > max(2, 0.3 * n_pages)))
            ):
                b.kind = "page-header" if y0 <= pd.height * 0.2 else "page-footer"
                continue
            if short and not heading and n_pages >= 3 and (y0 <= pd.height * 0.2 or y1 >= pd.height * 0.8) and place_c[_place_key(b, pd)] >= max(3, 0.5 * n_pages):
                b.kind = "page-header" if y0 <= pd.height * 0.2 else "page-footer"
                continue
            if short and not heading and (in_top or in_bot):
                rep = (top_c if in_top else bot_c)[_norm_rep(text)]
                # a running head that changes per section (the chapter or
                # section title in small caps) repeats on fewer pages than
                # the book's title does; at body size or smaller, three
                # pages are enough (real headings are bigger)
                repeated = n_pages >= 3 and (rep >= max(2, 0.3 * n_pages) or (rep >= 3 and size <= body * 1.05))
                small = size < body * 0.9
                # (a caseless script -- CJK -- is its own upper case: caps
                # needs real capitals)
                caps = len(text) > 3 and text.upper() == text and any(ch.isupper() for ch in text)
                if _PAGE_NUM_RE.match(text) or repeated or small or caps:
                    b.kind = "page-header" if in_top else "page-footer"
                    continue
            # caption
            if _CAPTION_RE.match(text):
                b.kind = "caption"
                continue
            # formula: math-font dominated, or an equation-numbered line with math
            # (display formulas are set off from the text margin; a block
            # that starts at the margin is prose with inline math unless
            # it is overwhelmingly math)
            ms = sum(l.math_share * len(l.text) for l in b.lines) / max(1, len(text))
            off_margin = all(l.x0 > margin + 1.5 * body for l in b.lines)
            # an indented sentence with an equation in it (a numbered step,
            # "1. Sample ... using p(z|x) = ...") is prose: display formulas
            # carry only a few words in the text font
            wordy = _text_words(b) >= 6
            if len(b.lines) <= 4 and (
                ms >= 0.6
                or (not wordy and off_margin and (ms >= 0.25 or ("=" in text and ms >= 0.08)))
                or (not wordy and _EQ_NUMBER_RE.search(text) and ms >= 0.1)
            ):
                b.kind = "formula"
                continue
            # footnote: small type in the lower part of the page, starting
            # with a marker (or following a footnote already found)
            first = b.lines[0]
            marker = bool(first.chars and first.chars[0].sup) or bool(_FOOTNOTE_MARKER_RE.match(text))
            rule_above = any(
                r[1] <= y0 and y0 - r[3] < 3 * body and r[2] - r[0] < pd.width * 0.5
                for r in pd.hrules
            )
            if size <= body * 0.9 and y0 >= pd.height * 0.55 and (
                marker or rule_above or (footnote_zone_top is not None and y0 >= footnote_zone_top)
            ):
                b.kind = "footnote"
                footnote_zone_top = y0 if footnote_zone_top is None else min(footnote_zone_top, y0)
                continue
            # heading (OCR'd type size is only an estimate from word-box
            # heights: there a heading must also look like one -- start
            # with a capital or digit, have real letters, and not be a
            # sentence ("Filby became pensive.", "and immortalize them")
            ocr_ok = not pd.ocred or (
                bool(re.match(r"^[\W_]*[A-Z0-9]", text))
                and sum(ch.isalpha() for ch in text) >= 3
                and not (re.search(r"[.!?]$", text) and re.search(r"\b[a-z]{2,}\b", text))
            )
            if short and ocr_ok and not text.endswith((",", ";")):
                ratio = size / body if body else 1.0
                ends_sentence = text.endswith(".") and not re.match(r"^[\dIVX]+(\.\d+)*\.?$", text.split(" ")[0] + "")
                # a bold run-in heading followed by regular text on the same
                # line ("Identity vs. Projection Shortcuts. We have shown") is
                # the start of a paragraph
                run_in = not b.lines[-1].tail_bold
                # the first line of a paragraph, set apart by a drop cap or
                # misread by OCR as bigger type: the paragraph continues in
                # lower case right below it
                nxt = pd.blocks[bi + 1] if bi + 1 < len(pd.blocks) else None
                if (
                    nxt is not None
                    and not re.search(r"[.!?:]$", text)
                    and nxt.text[:1].islower()
                    and len(nxt.text) >= 40  # a paragraph, not a title page's "ou" / "roman"
                    and abs(nxt.size - body) <= 0.15 * body
                    and 0 <= nxt.bbox[1] - y1 <= 1.5 * size
                ):
                    continue
                # a numbered heading in (small) capitals, not bold and at or
                # below body size: "2 ALGORITHM", "2.1 ADAM'S UPDATE RULE"
                # (ICLR, many report styles)
                m = _NUMBERED_CAPS_RE.match(text)
                numbered_caps = (
                    m is not None
                    and len(b.lines) == 1
                    and len(text) <= 80
                    and not pd.ocred
                    and ratio >= 0.7
                    and sum(ch.isalpha() for ch in m.group(1)) >= 4
                    and m.group(1).upper() == m.group(1)
                )
                if pd.ocred and not _ocr_heading_text(text, ratio):
                    pass
                elif ratio >= 1.15 or numbered_caps or (b.bold and not run_in and ratio >= 0.95 and not ends_sentence and len(text) <= 100):
                    b.kind = "section-header"
                    heading_sizes[round(size * 2) / 2] += 1
                    continue
            if _BULLET_RE.match(text):
                b.kind = "list-item"
                continue

    # heading levels: rank distinct heading sizes, biggest first
    ranks = {s: i + 1 for i, s in enumerate(sorted(heading_sizes, reverse=True))}
    for pd in pages:
        for b in pd.blocks:
            if b.kind == "section-header":
                b.level = min(6, ranks.get(round(b.size * 2) / 2, 1))


def _is_equation_piece(b: _Block, column_lefts: list[float], body: float) -> bool:
    """Could this block be a fragment of a display equation (a sum's limits,
    an exponent, "1obj ij")? Only asked of blocks next to a formula."""
    text = b.text.strip()
    if b.kind != "text" or len(b.lines) > 4 or _text_words(b) > 2:
        return False
    if _EQ_NUMBER_RE.fullmatch(text):
        return True
    if all(l.size <= 0.85 * body for l in b.lines):
        return len(text) <= 40  # limits and scripts, set in script size
    share = sum(l.math_share * len(l.text) for l in b.lines) / max(1, len(text))
    if _text_words(b) == 0:
        return share > 0
    # "Var[x]" or "if x > 0" beside a brace, but not "loss function:", a
    # table's "depth #1x1", or "where x > 0" at the text margin
    return _text_words(b) == 1 and share >= 0.2 and all(abs(b.bbox[0] - left) > 1.5 * body for left in column_lefts)


def _join_equation_pieces(pd: _PageData, body: float) -> None:
    """A tall display equation (sums with limits, big brackets) falls apart
    into many small blocks, and most miss the formula thresholds on their
    own. Grow each formula over the fragments that touch it."""
    grown = [b.bbox for b in pd.blocks if b.kind == "formula"]
    if not grown or pd.ocred:
        return
    lefts = [b.bbox[0] for b in pd.blocks if b.kind == "text" and _text_words(b) >= 6]
    pieces = [b for b in pd.blocks if _is_equation_piece(b, lefts, body)]
    while grown:
        x0, y0, x1, y1 = grown.pop()
        rest = []
        for b in pieces:
            bx0, by0, bx1, by1 = b.bbox
            dx = max(bx0 - x1, x0 - bx1, 0.0)
            dy = max(by0 - y1, y0 - by1, 0.0)
            if dx <= 1.5 * body and dy <= 0.5 * body:
                b.kind = "formula"
                grown.append(b.bbox)
            else:
                rest.append(b)
        pieces = rest


# --------------------------------------------------------------------------
# assembly
# --------------------------------------------------------------------------


def _extent(ln: _Line, text: str) -> LineExtent | None:
    """Where each character of ``text`` (made from ``ln``) stands. Spaces and
    superscript markers, which no glyph stands for, take the edge before them."""
    left, right = array("f"), array("f")
    k = 0
    last = ln.x0
    for c in ln.chars:
        step = (c.x1 - c.x0) / len(c.c)  # an OCR "character" is a whole word
        for i, ch in enumerate(c.c):
            while k < len(text) and text[k] != ch and text[k] in (" ", SUPERSCRIPT_START, SUPERSCRIPT_END):
                left.append(last)
                right.append(last)
                k += 1
            if k >= len(text) or text[k] != ch:
                if ch.isspace():
                    continue
                return None
            last = c.x0 + (i + 1) * step
            left.append(c.x0 + i * step)
            right.append(last)
            k += 1
    for _ in range(len(text) - k):
        left.append(last)
        right.append(last)
    # As high as the type, not as the letters in it: "area" and "flag" get
    # the same box. (OCR only knows the boxes of the words.)
    top, bottom = ln.y0, ln.y1
    if ln.chars[0].font.name != "OCR":
        top, bottom = min(top, ln.base - 0.75 * ln.size), max(bottom, ln.base + 0.22 * ln.size)
    return LineExtent(left, right, top, bottom)


def _line_to_line(ln: _Line) -> Line:
    spans: list[Span] = []
    text = ""
    cur_chars: list[_Char] = []

    def flush():
        nonlocal text
        if not cur_chars:
            return
        f = cur_chars[0].font
        sup = cur_chars[0].sup
        st = "".join((" " if (c.space_before and k) else "") + c.c for k, c in enumerate(cur_chars))
        flags = (FLAG_SUPERSCRIPT if sup else 0) | (FLAG_ITALIC if f.italic else 0) | (FLAG_SERIF if f.serif else 0) | (FLAG_MONO if f.mono else 0) | (FLAG_BOLD if f.bold else 0)
        bbox = (min(c.x0 for c in cur_chars), min(c.y0 for c in cur_chars), max(c.x1 for c in cur_chars), max(c.y1 for c in cur_chars))
        spans.append(Span(text=st, size=f.size, font=f.name, flags=flags, bbox=bbox))
        if sup:
            text = text.rstrip() + SUPERSCRIPT_START + st.strip() + SUPERSCRIPT_END
        else:
            if text and cur_chars[0].space_before:
                text += " "
            text += st

    for c in ln.chars:
        if cur_chars and (c.font is not cur_chars[-1].font or c.sup != cur_chars[-1].sup):
            flush()
            cur_chars = []
        cur_chars.append(c)
    flush()
    text = re.sub(r" {2,}", " ", text).strip()
    return Line(text=text, bbox=(ln.x0, ln.y0, ln.x1, ln.y1), spans=spans, max_size=max((s.size for s in spans), default=0.0), extent=_extent(ln, text))


def _ocr_line_to_line(ln: _Line) -> Line:
    return Line(text=ln.text, bbox=(ln.x0, ln.y0, ln.x1, ln.y1), spans=[], max_size=0.0, extent=_extent(ln, ln.text))


def _attach_image(box: Box, page, pd: _PageData) -> None:
    """Embeds a "picture" box as an image: always renders the box's clip
    at 110 dpi (the old PyMuPDF path's
    "extract the single matching XObject's original bytes" branch is not
    ported yet -- PdfImage.extract() can do it)."""
    x0, y0, x1, y1 = box.bbox
    if x1 - x0 < _MIN_PICTURE_DIM or y1 - y0 < _MIN_PICTURE_DIM:
        return
    import io

    from . import images as _images

    ext = "png"
    try:
        scale = 110 / 72.0
        dw, dh = pd.display_size
        crop = (max(0.0, x0), max(0.0, dh - y1), max(0.0, dw - x1), max(0.0, y0))
        pil = page.render(scale=scale, crop=crop).to_pil()
        buf = io.BytesIO()
        pil.save(buf, format="PNG")
        data = buf.getvalue()
    except Exception:
        return
    if not data:
        return
    data, ext, w, h = _images.downscale_if_needed(data, ext)
    if not data:
        return
    box.boxclass = "image"
    box.image_data = data
    box.image_ext = ext
    box.img_width = w or None
    box.img_height = h or None


def _boxes_for_page(pd: _PageData, page, attach_images: bool) -> list[Box]:
    # region blocks (pictures/tables) are placed before the first text block
    # that starts below their top edge, keeping text in stream order.
    out_blocks: list[_Block] = [b for b in pd.blocks]
    regions = pd.region_blocks
    for rb in sorted(regions, key=lambda b: b.bbox[1]):
        pos = len(out_blocks)
        for k, b in enumerate(out_blocks):
            if b.image_bbox is None and b.bbox[1] >= rb.bbox[1] - 1:
                pos = k
                break
        out_blocks.insert(pos, rb)
    boxes: list[Box] = []
    for k, b in enumerate(out_blocks):
        conv = _ocr_line_to_line if pd.ocred else _line_to_line
        lines = [] if b.kind == "table" else [conv(l) for l in b.lines]
        if b.table_text:
            span = Span(text=b.table_text, size=b.size, font="", flags=0, bbox=b.bbox)
            lines = [Line(text=b.table_text, bbox=b.bbox, spans=[span], max_size=b.size)]
        sizes = [l.max_size for l in lines if l.max_size]
        box = Box(
            index=k,
            boxclass=b.kind,
            bbox=_box4(round(v, 3) for v in b.bbox),
            max_fontsize=(round(max(sizes)) if sizes else None),
            header_level=b.level if b.kind == "section-header" else 0,
            lines=lines,
            has_table=b.kind == "table",
        )
        if box.boxclass == "picture" and attach_images and not pd.ocred:
            _attach_image(box, page, pd)
        boxes.append(box)
    return boxes


def _heading_like(ln: _Line, body: float) -> bool:
    return ln.size >= 1.15 * body or (ln.bold and ln.size >= 0.95 * body and len(ln.text) <= 100)


def _drop_line_numbers(pd: _PageData) -> None:
    """Line numbers beside verse or a play (5, 10, 15 ... in either margin)
    aren't read, and don't make the lines they count look like a contents
    page. They say how many lines of text there are from one to the next,
    which page numbers, figures and list numbers don't."""
    lines = [l for l in pd.lines if not l.absorbed and l.text]
    by_edge: dict[tuple[str, int], list[_Line]] = {}
    for l in lines:
        if re.fullmatch(r"\d{1,4}", l.text):
            by_edge.setdefault(("right", round(l.x1 / 3)), []).append(l)
            by_edge.setdefault(("left", round(l.x0 / 3)), []).append(l)
    if not any(len(g) >= 2 for g in by_edge.values()):
        return
    rows = _rows_of(lines)
    row_of = {id(l): i for i, row in enumerate(rows) for l in row}
    dropped: set[int] = set()
    for group in by_edge.values():
        group.sort(key=lambda l: l.base)
        if len(group) < 2 or len({row_of[id(l)] for l in group}) < len(group):
            continue
        steps = {int(b.text) - int(a.text) for a, b in zip(group, group[1:])}
        step = steps.pop()
        if steps or step < 2:
            continue
        # the text the numbers stand beside: the nearest line in their row
        beside = [
            min((l for l in rows[row_of[id(n)]] if l is not n), key=lambda l: max(l.x0 - n.x1, n.x0 - l.x1), default=None)
            for n in group
        ]
        beside = [l for l in beside if l is not None and any(ch.isalpha() for ch in l.text)]
        if len(beside) < len(group):
            continue
        x0, x1 = min(l.x0 for l in beside), max(l.x1 for l in beside)
        counted = [i for i, row in enumerate(rows) if any(l.x0 < x1 and l.x1 > x0 for l in row)]
        at = [counted.index(row_of[id(n)]) for n in group]
        if all(b - a == step for a, b in zip(at, at[1:])):
            dropped |= {id(n) for n in group}
    pd.lines = [l for l in pd.lines if id(l) not in dropped]


def _leader_rows(pd: _PageData) -> None:
    """Table-of-contents style rows -- an entry, a run of leader dots, a
    page number -- become silent ``table`` regions (as the layout model's
    table boxes were): a listener never wants "Preface dot dot dot 12".
    A row is a set of lines sharing a baseline; it counts when its leader
    fragments hold >= 3 dots (or it has two separate leader dots, widely
    spaced), or one of its lines ends (or, as pdfium
    sometimes orders them, starts with a number and ends) in a leader."""
    lines = [ln for ln in pd.lines if not ln.absorbed and ln.text]
    if not lines:
        return
    rows: list[list[_Line]] = []
    for ln in sorted(lines, key=lambda l: l.base):
        if rows and abs(rows[-1][0].base - ln.base) <= 0.4 * max(ln.size, rows[-1][0].size):
            rows[-1].append(ln)
        else:
            rows.append([ln])
    toc: set[int] = set()
    numeric: set[int] = set()
    page_num_rows: list[list[_Line]] = []
    for row in rows:
        leaders = [l for l in row if _LEADER_ONLY_RE.match(l.text)]
        dots = sum(l.text.count(".") + l.text.count("·") + 3 * l.text.count("…") for l in leaders)
        if dots >= 3 or len(leaders) >= 2 or any(_TRAILING_LEADER_RE.search(l.text) or _LEADER_FIGURES_RE.search(l.text) for l in row):
            toc.update(id(l) for l in row)
            continue
        # (leader dots aren't words: a label run into a short leader
        # "Refundable tax credits . . . . . ." then cells of figures)
        tokens = [t for t in " ".join(l.text for l in row).split() if not _LEADER_ONLY_RE.match(t)]
        figures = sum(1 for t in tokens if _FIGURE_RE.match(t))
        short_leader = any(re.search(r"(?:\s[.·…]){2,}\s*$", l.text) for l in row)
        if figures >= 3 and (figures >= 0.6 * len(tokens) or short_leader):
            numeric.update(id(l) for l in row)
            continue
        # a contents entry without leaders: the page number alone, far
        # to the right of the entry
        if len(row) >= 2:
            row_sorted = sorted(row, key=lambda l: l.x0)
            last, prev = row_sorted[-1], row_sorted[-2]
            if _PAGE_NUM_RE.match(last.text) and last.x0 - prev.x1 >= 3 * last.size:
                page_num_rows.append(row)
    # leaderless contents rows count when >= 4 of them share the page
    # numbers' right edge
    by_edge: dict[int, list[list[_Line]]] = {}
    for row in page_num_rows:
        right = max(row, key=lambda l: l.x0)
        by_edge.setdefault(round(right.x1 / 3), []).append(row)
    for edge_rows in by_edge.values():
        if len(edge_rows) >= 4:
            for row in edge_rows:
                toc.update(id(l) for l in row)
    if not toc and not numeric:
        return
    run: list[_Line] = []
    regions = pd.region_blocks

    def close():
        # rows of figures alone (no leaders) need company: one numeric
        # line in prose ("1, 2, 3 and 4") is not a table
        if run and not any(id(l) in toc for l in run) and len({round(l.base) for l in run}) < 2:
            run.clear()
        if run:
            bb = (min(l.x0 for l in run), min(l.y0 for l in run), max(l.x1 for l in run), max(l.y1 for l in run))
            for l in run:
                l.absorbed = True
            figures = not any(id(l) in toc for l in run)
            regions.append(_Block(lines=list(run), kind="table", image_bbox=bb, figures=figures))
            run.clear()

    for ln in lines:  # stream order: an interleaved heading ends a run
        if id(ln) in toc or id(ln) in numeric:
            run.append(ln)
        else:
            close()
    close()
    pd.region_blocks = regions
    pd.lines = [ln for ln in pd.lines if not ln.absorbed]


def _figure_cell(ln: _Line) -> bool:
    """Only figures: "30.4", ".6", "2007+2012", "91.9 ± 0.2"."""
    return len(ln.text) <= 40 and any(ch.isdigit() for ch in ln.text) and all(
        _FIGURE_RE.match(t) or _FIGURE_CELL_RE.match(t) for t in ln.text.split()
    )


def _rows_of(lines: list[_Line]) -> list[list[_Line]]:
    """Lines grouped by baseline, top to bottom, each row left to right."""
    rows: list[list[_Line]] = []
    for ln in sorted(lines, key=lambda l: l.base):
        if rows and abs(rows[-1][0].base - ln.base) <= 0.4 * max(ln.size, rows[-1][0].size):
            rows[-1].append(ln)
        else:
            rows.append([ln])
    return [sorted(row, key=lambda l: l.x0) for row in rows]


def _figure_grids(cells: list[_Line]) -> list[list[_Line]]:
    """Groups of figure cells in >= 2 columns that share >= 3 rows. A
    column is cells with the same left edge, right edge or middle."""
    columns: list[list[_Line]] = []
    for key in (lambda l: l.x1, lambda l: l.x0, lambda l: (l.x0 + l.x1) / 2):
        run: list[_Line] = []
        for ln in sorted(cells, key=key):
            if run and key(ln) - key(run[-1]) > 1.0:
                columns.append(run)
                run = []
            run.append(ln)
        columns.append(run)
    parts: list[list[_Line]] = []
    for col in columns:  # two tables above each other are two columns
        part: list[_Line] = []
        for ln in sorted(col, key=lambda l: l.base):
            if part and ln.base - part[-1].base > 4 * ln.size:
                parts.append(part)
                part = []
            part.append(ln)
        parts.append(part)
    row_of = {id(l): i for i, row in enumerate(_rows_of(cells)) for l in row}
    grids: list[tuple[dict[int, _Line], set[int]]] = []
    for part in parts:
        rows = {row_of[id(l)] for l in part}
        if len(rows) < 3:
            continue
        members = {id(l): l for l in part}
        grids.append((members, rows))
    # join columns that stand side by side
    linked = [False] * len(grids)
    parent = list(range(len(grids)))

    def find(i: int) -> int:
        while parent[i] != i:
            i = parent[i]
        return i

    for i, (a, rows_a) in enumerate(grids):
        for j in range(i):
            b, rows_b = grids[j]
            if a.keys() & b.keys():
                parent[find(i)] = find(j)  # one column, found by two of its edges
            elif len(rows_a & rows_b) >= 3:
                parent[find(i)] = find(j)
                linked[i] = linked[j] = True
    out: dict[int, dict[int, _Line]] = {}
    side_by_side: set[int] = set()
    for i, (members, _) in enumerate(grids):
        out.setdefault(find(i), {}).update(members)
        if linked[i]:
            side_by_side.add(find(i))
    return [list(m.values()) for root, m in out.items() if root in side_by_side]


def _union(lines: list[_Line]) -> tuple[float, float, float, float]:
    return (min(l.x0 for l in lines), min(l.y0 for l in lines), max(l.x1 for l in lines), max(l.y1 for l in lines))


def _beside_grid(table: list[_Line], lines: list[_Line], body: float, side: int) -> list[_Line]:
    """The column of cells next to the table on one side (-1 left, 1 right):
    row labels, or a last column of words. Empty when the nearest lines
    aren't cells: too few rows have one, they don't line up, or they are
    running text (the other text column of the page)."""
    found: list[_Line] = []
    rows = _rows_of(table)
    for row in rows:
        base, size = row[0].base, row[0].size
        edge = row[0].x0 if side < 0 else row[-1].x1
        near = [
            l for l in lines
            if abs(l.base - base) <= 0.4 * max(size, l.size) and (l.x1 <= edge + 1 if side < 0 else l.x0 >= edge - 1)
        ]
        if near:
            found.append(max(near, key=lambda l: l.x1) if side < 0 else min(near, key=lambda l: l.x0))
    # (some row labels are as long as a line of text, but not most of them)
    if len(found) < max(3, 0.5 * len(rows)) or sum(_prose_line(l, body, min_len=30) for l in found) > 0.5 * len(found):
        return []
    for edge_of in (lambda l: l.x0, lambda l: l.x1, lambda l: (l.x0 + l.x1) / 2):
        mode = Counter(round(edge_of(l)) for l in found).most_common(1)[0][0]
        if sum(abs(edge_of(l) - mode) <= 1.5 for l in found) >= 0.6 * len(found):
            return found
    return []


def _header_rows(bb, lines: list[_Line], body: float) -> list[_Line]:
    """Up to four rows right above a table and within its width. The top
    one has >= 2 separate cells: a single one is a caption or a paragraph's
    last line, unless it stands between two rows of a stacked header."""
    out: list[_Line] = []
    pending: list[_Line] = []
    top = bb[1]
    above = [l for l in lines if l.y1 <= top + 1 and l.x0 >= bb[0] - 3 and l.x1 <= bb[2] + 3]
    for row in list(reversed(_rows_of(above)))[:4]:
        size = max(l.size for l in row)
        if top - max(l.y1 for l in row) > 2 * size or any(_CAPTION_RE.match(l.text) for l in row):
            break
        if size >= 1.15 * body or _SECTION_NUMBER_RE.match(row[0].text):
            break  # "H  Results on all tasks": a heading, with a gap after its number
        pending += row
        # (pdfium may give the whole row as one line, with wide gaps in it)
        cells = [c for l in row for c in l.chars if c.c.strip()]
        if any(b.x0 - a.x1 >= 0.8 * size for a, b in zip(cells, cells[1:])):
            out += pending
            pending = []
        elif out and len(row) == 1 and len(row[0].text.split()) <= 3:
            # the top of one column's stacked header ("ELMo +" over
            # "baseline"): over a column, not at the margin or centered
            x0, x1, width = row[0].x0, row[0].x1, bb[2] - bb[0]
            if x0 - bb[0] > 0.2 * width and abs((x0 + x1) - (bb[0] + bb[2])) > 0.2 * width:
                out += pending
                pending = []
        top = min(l.y0 for l in row)
    return out


def _rest_of_table(bb, regions: list[_Block], body: float) -> _Block | None:
    """A ruled region right above or below the table and about as wide: the
    same table, with rules around some of its rows only."""
    for rb in regions:
        if rb.kind != "table" or rb.figures or not rb.lines:
            continue
        x0, y0, x1, y1 = rb.bbox
        overlap = min(x1, bb[2]) - max(x0, bb[0])
        if max(y0 - bb[3], bb[1] - y1) <= 1.5 * body and overlap >= 0.8 * max(x1 - x0, bb[2] - bb[0]):
            return rb
    return None


def _aligned_tables(pd: _PageData, body: float) -> None:
    """Tables without borders whose rows aren't mostly figures (those went
    in `_leader_rows`): a label and two or more columns of figures. Each
    cell is a line of its own and used to be read as a paragraph, or taken
    for a heading. The rows `_leader_rows` did find in such a table join it.
    Header rows go with their table."""
    regions: list[_Block] = pd.region_blocks
    loose = [l for l in pd.lines if not l.absorbed and l.text]
    loose_ids = {id(l) for l in loose}
    taken: set[int] = set()
    found: list[_Block] = []
    pool = loose + [l for r in regions if r.figures for l in r.lines]
    for grid in _figure_grids([l for l in pool if _figure_cell(l)]):
        table = [l for l in grid if id(l) not in taken]
        if not table:
            continue
        for side in (-1, 1):
            for _ in range(8):
                have = {id(l) for l in table} | taken
                more = _beside_grid(table, [l for l in pool if id(l) not in have], body, side)
                if not more:
                    break
                table += more
        # mostly rows of figures: silent, as those are by themselves
        rows = _rows_of(table)
        readable = sum(any(id(l) in loose_ids for l in row) for row in rows) >= 0.5 * len(rows)
        ruled: list[_Line] = []
        left = regions
        while (part := _rest_of_table(_union(table + ruled), left, body)) is not None:
            left = [rb for rb in left if rb is not part]
            ruled += part.lines
        table += ruled
        table += _header_rows(_union(table), [l for l in pool if id(l) not in taken], body)
        bb = _union(table)
        table = ruled + [l for l in pool if id(l) not in taken and _inside(l, bb, pad=1.0)]
        if any(id(l) in loose_ids and _prose_line(l, body) for l in table):
            continue  # figures that happen to line up around running text
        regions = left
        text = " · ".join(l.text for row in _rows_of(table) for l in row) if readable else ""
        taken |= {id(l) for l in table}
        found.append(_Block(lines=table, kind="table", image_bbox=bb, table_text=text))
    for rb in regions:
        rest = [l for l in rb.lines if id(l) not in taken]
        if rb.figures and rest:
            if len(_rows_of(rest)) >= 3:
                head = _header_rows(_union(rest), [l for l in loose if id(l) not in taken], body)
                taken |= {id(l) for l in head}
                rest += head
            found.append(_Block(lines=rest, kind="table", image_bbox=_union(rest), figures=True))
        elif not rb.figures:
            found.append(rb)
    for ln in loose:
        ln.absorbed = ln.absorbed or id(ln) in taken
    pd.region_blocks = found
    pd.lines = [ln for ln in pd.lines if not ln.absorbed]


def _wlen(text: str) -> int:
    """Length in half-width units: a CJK (East Asian wide/fullwidth)
    character takes the room of two Latin letters, so a full line of
    Chinese is as "long" as a full line of English."""
    return len(text) + sum(1 for ch in text if ord(ch) >= 0x1100 and unicodedata.east_asian_width(ch) in ("W", "F"))


def _prose_line(ln: _Line, body: float, min_len: int = 50) -> bool:
    """A full line of running text (not a figure label or a table row):
    >= 50 chars, mostly letters (a wide numeric table's rows are long
    too), at least 0.7x body size (boxed notes are often set a point or
    two smaller than the body). With a lower ``min_len`` (a narrow
    magazine column), the line must also hold >= 5 words."""
    if _wlen(ln.text) < min_len or ln.size < 0.7 * body:
        return False
    if min_len < 50 and len(ln.text.split()) < 5:
        return False
    ink = [ch for ch in ln.text if not ch.isspace()]
    return sum(ch.isalpha() for ch in ink) >= 0.7 * len(ink)


def _beside_another_table(bb, tables) -> bool:
    """Word draws cell borders per cell, so a multi-column table's rules
    group into one region per column: such a column sits right beside
    another ruled region covering the same rows."""
    for o in tables:
        if o is bb:
            continue
        overlap = min(bb[3], o[3]) - max(bb[1], o[1])
        gap = max(o[0] - bb[2], bb[0] - o[2])
        if overlap >= 0.5 * min(bb[3] - bb[1], o[3] - o[1]) and gap <= 12:
            return True
    return False


def _text_box(inner: list[_Line]) -> bool:
    """Ruled lines around a single column of words (a Word layout table
    used as a frame, a boxed outline, pseudo-code between rules): no row
    has a second cell beside the first, and the content is words, not
    figures. A data table has columns -- cells sharing a baseline."""
    rows: list[list[_Line]] = []
    for ln in sorted(inner, key=lambda l: l.base):
        if rows and abs(rows[-1][0].base - ln.base) <= 0.4 * max(ln.size, rows[-1][0].size):
            rows[-1].append(ln)
        else:
            rows.append([ln])
    def cells(r: list[_Line]) -> bool:
        # two cells: separated by a gutter (sub/superscript fragments of
        # inline math sit right next to each other)
        r = sorted(r, key=lambda l: l.x0)
        return any(b.x0 - a.x1 >= 2 * max(a.size, b.size) for a, b in zip(r, r[1:]))

    if len(rows) < 3 or sum(1 for r in rows if cells(r)) > 0.15 * len(rows):
        return False
    ink = [ch for l in inner for ch in l.text if not ch.isspace()]
    return bool(ink) and sum(ch.isalpha() for ch in ink) >= 0.7 * len(ink)


def _region_blocks(pd: _PageData, body: float) -> None:
    regions: list[_Block] = []
    page_area = pd.width * pd.height
    # figure form XObjects: their own text objects are the labels -- exact
    # membership, no geometry guessing (their declared bounds are loose and
    # often overlap the heading above / caption below)
    for bb in pd.form_figs:
        absorbed = [ln for ln in pd.lines if not ln.absorbed and ln.in_fig and _inside(ln, bb, pad=6.0)]
        for ln in absorbed:
            ln.absorbed = True
        regions.append(_Block(lines=absorbed, kind="picture", image_bbox=tuple(bb)))
    pics = [bb for bb in pd.images if (bb[2] - bb[0]) * (bb[3] - bb[1]) < 0.85 * page_area]
    pics += pd.figures
    # merge overlapping picture regions
    merged: list[list[float]] = []
    for bb in sorted(pics, key=lambda b: b[1]):
        for m in merged:
            if bb[0] <= m[2] and bb[2] >= m[0] and bb[1] <= m[3] and bb[3] >= m[1]:
                m[0], m[1], m[2], m[3] = min(m[0], bb[0]), min(m[1], bb[1]), max(m[2], bb[2]), max(m[3], bb[3])
                break
        else:
            merged.append(list(bb))
    for bb in merged:
        if (bb[2] - bb[0]) < 20 or (bb[3] - bb[1]) < 20:
            continue
        absorbed = [
            ln
            for ln in pd.lines
            if not ln.absorbed
            and _inside(ln, bb)
            and not _CAPTION_RE.match(ln.text)
            # a heading sitting on the (often loose) edge of a figure's
            # bounds belongs to the text flow, not the figure
            and not (_heading_like(ln, body) and min(ln.y0 - bb[1], bb[3] - ln.y1) < 2 * ln.size)
        ]
        # A "figure" that would swallow lots of body-size prose is a page
        # decoration (frame, background box, shaded paragraph), not a
        # figure; figure labels are short.
        # (column-width lines count: a dotted column rule or a page frame
        # can cluster around a whole magazine column)
        prose = sum(_wlen(l.text) for l in absorbed if _prose_line(l, body, min_len=25))
        if sum(len(l.text) for l in absorbed) > 1500 or prose >= 300:
            continue
        # a region covering most of the page with plenty of words in it is
        # a page frame (newsletter borders sit just inside the 90% cut
        # for backgrounds), not a figure
        area = (bb[2] - bb[0]) * (bb[3] - bb[1])
        if area >= 0.5 * page_area and sum(len(l.text) for l in absorbed if len(l.text.split()) >= 3) >= 500:
            continue
        for ln in absorbed:
            ln.absorbed = True
        regions.append(_Block(lines=absorbed, kind="picture", image_bbox=_box4(bb)))
    # short labels set just above/below a picture and within its width
    # ("Scaled Dot-Product Attention" over a diagram) are part of the figure
    for rb in regions:
        bb = rb.image_bbox
        assert bb is not None  # these were just made from a figure's box
        for ln in pd.lines:
            if ln.absorbed or _wlen(ln.text) > 60 or _CAPTION_RE.match(ln.text) or _heading_like(ln, body):
                continue
            if ln.x0 < bb[0] - ln.size or ln.x1 > bb[2] + ln.size:
                continue
            gap = max(bb[1] - ln.y1, ln.y0 - bb[3])
            if -1 <= gap <= 2 * ln.size:
                ln.absorbed = True
                rb.lines.append(ln)
    for bb in pd.tables:
        # a caption between two stacked tables' rules is still a caption
        inner = [ln for ln in pd.lines if not ln.absorbed and _inside(ln, bb, pad=1.0) and not _CAPTION_RE.match(ln.text)]
        if not inner:
            continue
        # ruled boxes around paragraphs (a Word layout table, a boxed
        # step-by-step guide) hold prose, which is read; real table cells
        # are short
        prose = sum(_wlen(l.text) for l in inner if _prose_line(l, body))
        if prose >= 300 and prose >= 0.5 * sum(_wlen(l.text) for l in inner):
            continue
        # a ruled cell holding a paragraph (one row of a one-column table
        # of prose cells, split off by its full-width neighbours)
        if prose >= 50 and prose >= 0.75 * sum(_wlen(l.text) for l in inner):
            continue
        if _text_box(inner) and not _beside_another_table(bb, pd.tables):
            continue
        for ln in inner:
            ln.absorbed = True
        regions.append(_Block(lines=inner, kind="table", image_bbox=_box4(bb)))
    pd.region_blocks = regions


_KANA_RE = re.compile(r"^[\u3040-\u30ff\u31f0-\u31ffー・\s]+$")


def _drop_ruby(lines: list[_Line]) -> list[_Line]:
    """Japanese ruby (furigana): a run of small kana set just above a line
    of text, within its extent, glossing the kanji below. It repeats the
    reading, and read aloud it is stray syllables between the lines."""
    out = []
    for ln in lines:
        if _KANA_RE.match(ln.text):
            for m in lines:
                if (
                    m is not ln
                    and m.size >= 1.5 * ln.size
                    and -0.5 * ln.size <= m.y0 - ln.y1 <= 0.8 * ln.size
                    and ln.x0 >= m.x0 - 2
                    and ln.x1 <= m.x1 + 2
                ):
                    break
            else:
                out.append(ln)
            continue
        out.append(ln)
    return out


def _bold_share(pages: list[_PageData], body: float) -> float:
    bold = total = 0
    for pd in pages:
        if pd.ocred:
            continue
        for ln in pd.lines:
            if abs(ln.size - body) < 0.6:
                total += len(ln.text)
                bold += len(ln.text) if ln.bold else 0
    return bold / total if total else 0.0


def _unbold_body(pages: list[_PageData], body: float) -> None:
    """When most body-size text reads as bold, bold carries no heading
    signal. Ghostscript-converted TeX fonts (old arXiv PS->PDF) declare a
    huge StemV, from which pdfium derives a bold weight for every font.
    Trust only the font *name* then; if the body still comes out bold
    (a book set in a font called "...Bold"), drop bold altogether."""
    if _bold_share(pages, body) < 0.6:
        return
    fonts = {id(c.font): c.font for pd in pages if not pd.ocred for ln in pd.lines for c in ln.chars}
    for f in fonts.values():
        f.bold = bool(_BOLD_NAME_RE.search(f.name))
    for pd in pages:
        if not pd.ocred:
            for ln in pd.lines:
                ln.finish()
    if _bold_share(pages, body) >= 0.6:
        for f in fonts.values():
            f.bold = False
        for pd in pages:
            if not pd.ocred:
                for ln in pd.lines:
                    ln.finish()


def _pdf_lang(pdf) -> str | None:
    try:
        n = R.FPDFCatalog_GetLanguage(pdf.raw, None, 0)
        if n <= 2:
            return None
        buf = ctypes.create_string_buffer(n)
        R.FPDFCatalog_GetLanguage(pdf.raw, ctypes.cast(buf, ctypes.POINTER(R.FPDF_WCHAR)), n)
        val = buf.raw[: n - 2].decode("utf-16-le", "replace").strip()
        return val or None
    except Exception:
        return None


def _toc(pdf) -> list[tuple[int, str, int]]:
    out: list[tuple[int, str, int]] = []
    try:
        for bm in pdf.get_toc():
            dest = bm.get_dest()
            idx = dest.get_index() if dest is not None else None
            if idx is None:
                # /A << /S /GoTo /D ... >> bookmarks (no direct /Dest)
                action = R.FPDFBookmark_GetAction(bm.raw)
                if action and R.FPDFAction_GetType(action) == R.PDFACTION_GOTO:
                    raw_dest = R.FPDFAction_GetDest(pdf.raw, action)
                    if raw_dest:
                        i = R.FPDFDest_GetDestPageIndex(pdf.raw, raw_dest)
                        idx = i if i >= 0 else None
            out.append((bm.level + 1, bm.get_title(), (idx + 1) if idx is not None else -1))
    except Exception:
        pass
    return out


def _metadata(pdf) -> dict:
    meta: dict = {}
    try:
        for k, v in (pdf.get_metadata_dict(skip_empty=False) or {}).items():
            key = {"CreationDate": "creationDate", "ModDate": "modDate"}.get(k, k.lower())
            meta[key] = v
    except Exception:
        pass
    raw_title = (meta.get("title") or "").strip()
    meta["title"] = pdf_title(raw_title)
    meta["author"] = pdf_author(meta.get("author"))
    if raw_title and not meta["title"]:
        # A leftover, not a title: the file name says more than a guess from
        # the headings (see `pipeline._guess_title`).
        meta["title_from_headings"] = False
    return meta


def page_image_coverage(page) -> float:
    """Share of ``page`` covered by raster images (union, clipped to the
    visible page; nested form images mapped into page space)."""
    disp, w, h = _display_affine(page)
    pd = _PageData(-1, w, h, [], frame=disp, display_size=(w, h))
    _page_objects(page, pd)
    return _coverage(pd.images, w, h)


def short_page_has_its_text(page, image_coverage: float) -> bool:
    """For a page with a few characters in its text layer: are they all there
    is to read (a slide, a short poem), or is the text in a picture, drawn as
    outlines, or in a font without a table to Unicode?"""
    if image_coverage > _LOGO_COVERAGE:
        return False
    tp = page.get_textpage()
    try:
        codes = [R.FPDFText_GetUnicode(tp.raw, i) for i in range(tp.count_chars())]
        # Not in the font's table: the "character" is its number in the font.
        unmapped = sum(
            1 for i, u in enumerate(codes)
            if u <= 0x10FFFF and chr(u).isalnum() and R.FPDFText_HasUnicodeMapError(tp.raw, i) == 1
        )
        seen = {ctypes.cast(R.FPDFText_GetTextObject(tp.raw, i), ctypes.c_void_p).value for i in range(len(codes))}
    finally:
        tp.close()
    chars = [u for u in codes if u not in (9, 10, 13, 32, 0xA0)]
    readable = sum(1 for u in chars if u <= 0x10FFFF and unicodedata.category(chr(u))[0] in "LMNPS" and u != 0xFFFD)
    # (a bullet from a symbol font often has no character)
    if not any(u <= 0x10FFFF and chr(u).isalnum() for u in chars) or readable - unmapped < 0.8 * len(chars):
        return False
    if _unlisted_text_ems(page, seen):
        return False
    segments = 0
    for obj in page.get_objects(max_depth=6):
        if obj.type == R.FPDF_PAGEOBJ_IMAGE and obj.level > 0:
            return False
        if obj.type == R.FPDF_PAGEOBJ_PATH:
            segments += max(0, R.FPDFPath_CountSegments(obj.raw))
    return segments <= _OUTLINE_SEGMENTS


def get_toc(pdf_path: str | Path) -> list[tuple[int, str, int]]:
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        return _toc(pdf)
    finally:
        pdf.close()


def extract_document(
    pdf_path: str | Path,
    pages: list[int] | None = None,
    use_ocr: bool = True,
    force_ocr: bool = False,
    ocr_language: str | None = None,
) -> RawDocument:
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        page_count = len(pdf)
        indices = pages if pages is not None else list(range(page_count))
        datas: list[_PageData] = []
        for pi in indices:
            page = pdf[pi]
            pd = _PageData(pi, 0.0, 0.0, [])
            pd.lines, pd.native_chars, obj_chars = _page_lines(page, pd)
            _page_objects(page, pd, obj_chars, pd.native_chars)
            if pd.form_text:
                for ln in pd.lines:
                    for c in ln.chars:
                        c.in_fig = c.obj in pd.form_text
            coverage = _coverage(pd.images, pd.width, pd.height)
            # any direction: a page of turned text (tategaki) has a text
            # layer too, and OCR'ing it with the Latin model makes noise
            scanned = coverage > _SCAN_IMAGE_COVERAGE or (
                pd.any_chars < _SCAN_MIN_CHARS and not short_page_has_its_text(page, coverage)
            )
            if (use_ocr and scanned) or force_ocr:
                if ocr_language is None:
                    ocr_language = _ocr_language.detect(pdf)
                try:
                    pd.width, pd.height = pd.display_size
                    pd.lines = _ocr_page_lines(page, pd.width, pd.height, ocr_language)
                    pd.ocred = True
                    pd.images, pd.figures, pd.tables = [], [], []
                except Exception as exc:
                    # keep the native layer; ocr.py retries a page that has
                    # (next to) none, and reports what is wrong if it can't
                    pd.ocr_error = str(exc) or type(exc).__name__
                    _log.warning("OCR failed on page %d: %s", pi + 1, pd.ocr_error)
            # pdfium keeps a page's decoded images for as long as the page
            # is open: a few hundred open scans took 4.5 to 6.8 GB
            page.close()
            datas.append(pd)

        # document statistics
        sizes: Counter[float] = Counter()
        for pd in datas:
            if pd.ocred:
                continue
            for ln in pd.lines:
                sizes[round(ln.size * 2) / 2] += len(ln.text)
        if not sizes:
            for pd in datas:
                for ln in pd.lines:
                    sizes[round(ln.size * 2) / 2] += len(ln.text)
        body = sizes.most_common(1)[0][0] if sizes else 11.0
        _unbold_body(datas, body)

        for pd in datas:
            if not pd.ocred:
                _region_blocks(pd, body)
                pd.lines = _merge_visual_lines([ln for ln in pd.lines if not ln.absorbed])
                pd.lines = _drop_ruby(pd.lines)
                _drop_line_numbers(pd)
                _leader_rows(pd)
                _aligned_tables(pd, body)
            else:
                pd.region_blocks = []
        pitch = _modal_pitch([d for d in datas if not d.ocred], body)
        for pd in datas:
            pd.blocks = _build_blocks(pd.lines, pitch, body)
        _classify(datas, body)
        for pd in datas:
            _join_equation_pieces(pd, body)

        raw_pages: list[Page] = []
        for pd in datas:
            page = pdf[pd.index]
            boxes = _boxes_for_page(pd, page, attach_images=True)
            page.close()
            raw_pages.append(Page(page_number=pd.index, width=pd.width, height=pd.height, boxes=boxes, full_ocred=pd.ocred, ocr_error=pd.ocr_error, turn=pd.turn))

        metadata = _metadata(pdf)
        metadata["format"] = "pdf"
        lang = _pdf_lang(pdf)
        if lang:
            metadata["language"] = lang
        toc = _toc(pdf)
    finally:
        pdf.close()
    return RawDocument(
        page_count=page_count, pages=raw_pages, toc=toc, metadata=metadata,
        ocr_language=ocr_language or _ocr_language.DEFAULT,
    )
