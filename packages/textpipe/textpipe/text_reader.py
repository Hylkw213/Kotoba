"""Reads a plain text file (.txt) as a book.

A text file has no structure, so this looks for what people (and Project
Gutenberg) write: paragraphs separated by blank lines, often with the lines
cut off at a fixed width; headings like "CHAPTER I" or a line in capitals
with extra space above it; ``_italics_``.

Each guess is on the careful side. A missed heading costs a chapter in the
list; a wrong one cuts a chapter in two.
"""

from __future__ import annotations

import re
from html import escape
from pathlib import Path

from . import aozora
from .generated_book import BookFileError, GeneratedBook, read_limited, remove_control_chars
from .language import cjk_chapter, join_lines
from .legacy_encoding import decode_legacy

_NOT_TEXT = "This isn't a text file (it contains binary data)"

# -- decoding ----------------------------------------------------------------


def _is_binary(text: str) -> bool:
    sample = text[:200_000]
    odd = sum(1 for c in sample if (c < " " and c not in "\t\n\r\f\x1a\x1b") or c == "\x7f" or "\x80" <= c <= "\x9f")
    return "\x00" in text or odd > len(sample) * 0.005


def _japanese_share(text: str) -> float:
    """How much of the non-ASCII text is hiragana: about half of Japanese,
    and next to nothing of another encoding read as if it were Japanese."""
    other = [c for c in text[:200_000] if c > "\x7f"]
    return sum(1 for c in other if "\u3041" <= c <= "\u309f") / len(other) if other else 0.0


# The commonest characters of Chinese, in both scripts, and its punctuation:
# a third or more of any text, and hardly any of another encoding read as if
# it were Chinese.
_COMMON_CHINESE = frozenset(
    "，。、：；？！「」『』“”《》…的一是不了人我在有他這这中大來来上國国個个到說说們们為为子和你地出道也時时年得就那要下以生會会"
    "自著着去之過过家學学對对可她里裡後后小麼么心多天而能好都然沒没日於于起還还發发成事只作當当想看文無无開开手曰其者所又"
)


def _chinese_share(text: str) -> float:
    other = [c for c in text[:200_000] if c > "\x7f"]
    return sum(1 for c in other if c in _COMMON_CHINESE) / len(other) if other else 0.0


def _decode_chinese(data: bytes) -> str | None:
    """GBK (its successor GB 18030) or Big5, whichever makes it Chinese."""
    best = (0.12, "")
    for encoding in ("gb18030", "big5hkscs"):
        text = data.decode(encoding, "replace")
        # Some damaged characters don't make it another encoding.
        if text.count("\ufffd") * 100 < len(text):
            best = max(best, (_chinese_share(text), text))
    return best[1] or None


def _decode(data: bytes) -> str:
    for bom, encoding in (
        (b"\xef\xbb\xbf", "utf-8"),
        (b"\xff\xfe\x00\x00", "utf-32-le"),
        (b"\x00\x00\xfe\xff", "utf-32-be"),
        (b"\xff\xfe", "utf-16-le"),
        (b"\xfe\xff", "utf-16-be"),
    ):
        if data.startswith(bom):
            return data[len(bom) :].decode(encoding, "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        # One damaged character doesn't make it another encoding.
        text = data.decode("utf-8", "replace")
        bad = text.count("\ufffd")
        if exc.start > 0 and bad * 20 < sum(1 for c in text if c > "\x7f"):
            return text
    for encoding in ("cp932", "euc_jp"):
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if _japanese_share(text) > 0.2:
            return text
    if (chinese := _decode_chinese(data)) is not None:
        return chinese
    if (legacy := decode_legacy(data)) is not None:
        return legacy
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def decode_text(data: bytes) -> str:
    """The text of ``data``: UTF-8, UTF-16/32 with a byte order mark,
    Shift-JIS/EUC-JP, GBK/Big5, one of ``legacy_encoding``, or else Windows-1252. Raises ``BookFileError`` when it
    isn't text at all."""
    text = _decode(data)
    if _is_binary(text):
        raise BookFileError(_NOT_TEXT)
    return remove_control_chars(text.replace("\r\n", "\n").replace("\r", "\n"))


def check_text_file(path: str | Path) -> None:
    """Raises ``BookFileError`` if ``path`` can't be read as text."""
    decode_text(read_limited(path))


# -- headings ----------------------------------------------------------------

_NUMBER = (
    r"(?:\d{1,3}|[ivxlc]+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    r"fifteen|sixteen|seventeen|eighteen|nineteen|(?:twenty|thirty|forty|fifty)(?:[- ]\w+)?|"
    r"(?:the )?(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|last))"
)
_PARTS = r"part|book|volume|act|teil|buch|band|deel|boek|partie|livre|parte|libro|livro"
_CHAPTERS = (
    r"chapter|letter|canto|scene|section|stave|adventure|lesson|"
    r"kapitel|hoofdstuk|chapitre|cap[ií]tulo|capitolo|rozdzia[lł]|kapitola"
)
_NUMBERED_RE = re.compile(rf"(?P<word>{_PARTS}|{_CHAPTERS})\s+{_NUMBER}\b(?P<rest>.*)", re.IGNORECASE)
_PART_RE = re.compile(rf"(?:{_PARTS})\b", re.IGNORECASE)
_NAMED_RE = re.compile(
    r"(?:(?:table of )?contents|prologue|epilogue|preface|foreword|introduction|afterword|conclusion|"
    r"appendix(?: [a-z0-9]+)?|"
    r"inhalt|inhaltsverzeichnis|prolog|epilog|vorwort|nachwort|einleitung|"
    r"inhoud|inhoudsopgave|proloog|epiloog|voorwoord|nawoord|inleiding|"
    r"table des matières|pr[ée]face|avant-propos|prologue|[ée]pilogue|"
    r"[íi]ndice|pr[óo]logo|ep[íi]logo|pref[áa]cio|prefazione|introducci[óo]n|introdu[çc][ãa]o|introduzione|"
    r"目次|序章|終章|プロローグ|エピローグ|あとがき)[.:]?",
    re.IGNORECASE,
)
_CONTENTS_RE = re.compile(
    r"(?:table of )?contents|inhalt(?:sverzeichnis)?|inhoud(?:sopgave)?|table des matières|[íi]ndice|目次", re.IGNORECASE
)
_BARE_NUMBER_RE = re.compile(r"(?:[IVXLC]+|\d{1,3})\.?")
_UNDERLINE_RE = re.compile(r"\s*(?:={3,}|-{3,}|~{3,})\s*")
_MAX_HEADING_LINE = 80


def _numbered_heading(line: str) -> tuple[bool, bool] | None:
    """For "CHAPTER I. Down the Rabbit-Hole": (is it a part, is it only the
    number). ``None``: not a heading."""
    line = line.strip()
    if len(line) > _MAX_HEADING_LINE:
        return None
    cjk = cjk_chapter(line)
    if cjk:
        return cjk["word"] in "部巻卷编編篇", not (cjk["rest"] or "").strip()
    m = _NUMBERED_RE.fullmatch(line)
    if not m:
        return None
    rest = m["rest"]
    title = rest.strip(" \t.:–—-")
    is_part = bool(_PART_RE.match(m["word"]))
    if not title:
        return is_part, True
    if not rest.lstrip()[0] in ".:–—-" and not title[0].isupper() and not title[0] in "\"'“‘«¿¡":
        return None  # "Part two of the plan was ..."
    if title[-1] in ".,;" and len(title.split()) > 6:
        return None  # a sentence
    return is_part, False


class _Group:
    """Lines without a blank line between them."""

    def __init__(self, lines: list[str], blank_before: int):
        self.lines = lines
        self.blank_before = blank_before

    @property
    def text(self) -> str:
        return " ".join(line.strip() for line in self.lines)


def _groups(text: str) -> list[_Group]:
    groups: list[_Group] = []
    lines: list[str] = []
    blank = gap = 2  # the start of the file counts as space above
    for line in [*text.replace("\f", "\n\n\n").split("\n"), ""]:
        line = line.expandtabs(4).rstrip()
        if line:
            if not lines:
                gap = blank
            lines.append(line)
            blank = 0
            continue
        if lines:
            groups.append(_Group(lines, gap))
            lines = []
        blank += 1
    return groups


def _is_title_line(text: str) -> bool:
    """A short line that could be the title below "CHAPTER I"."""
    return len(text) <= 70 and text[-1] not in ".,;:!?\"'”’。、，；：！？」』" and (text[0].isupper() or text[0].isdigit())


_SMALL_WORDS = frozenset(
    "a an and as at but by for from in into nor of off on or over the to up upon with "
    "de der des die das du e el en et het la las le les los of op und van von y".split()
)
_IN_WHICH_RE = re.compile(r"(?:in which|wherein|containing|concerning|showing)\b", re.IGNORECASE)


def _is_sentence(text: str) -> bool:
    """Is this line below "Chapter 1" the start of the text? It ends as a
    sentence does, and isn't written as a title is: "The Boy Who Lived.",
    "In which a house is built."."""
    end = text.rstrip("\"'”’»)」』 ")[-1:]
    if end in "。！？":
        return True
    words = re.findall(r"[^\W\d_]+(?:['’][^\W\d_]+)*", text)
    return (
        end in ".,;!?…"
        and not _IN_WHICH_RE.match(text)
        and any(w[0].islower() and w not in _SMALL_WORDS for w in words)
    )


def _is_capitals(text: str) -> bool:
    return (
        len(text) <= 60
        and sum(c.isalpha() for c in text) >= 4
        and text.upper() == text
        and text.lower() != text
        and text[-1] not in ".,;:!?\"'”’*]"
        and text != "THE END"
    )


# -- paragraphs --------------------------------------------------------------

_LIST_ITEM_RE = re.compile(r"\s*(?:(?P<bullet>[-*•‣·+])|\d{1,3}[.)])\s+(?=\S)")
_ITALICS_RE = re.compile(r"(?<![\w_])_(?=[^\s_])([^_]{1,1000})(?<=\S)_(?![\w_])")
_ILLUSTRATION_RE = re.compile(r"\[Illustration(?::\s*(?P<caption>.*))?\]", re.IGNORECASE | re.DOTALL)
_FOOTNOTE_RE = re.compile(r"\[Footnote\s*\w*:\s*(?P<text>.*)\]", re.IGNORECASE | re.DOTALL)
_WORD_CHAR_RE = re.compile(r"\w")


def _wrap_width(groups: list[_Group]) -> int | None:
    """The width at which the file's lines were cut off; ``None`` if they
    weren't (a line is a paragraph, or an item of a list).

    Lines were cut off if most that another one follows are so long that its
    first word wouldn't have fitted."""
    lengths = sorted(len(line) for g in groups for line in g.lines)
    if not lengths:
        return None
    width = lengths[int(len(lengths) * 0.95)]
    if width < 30 or width > 200:
        return None
    full = total = 0
    for g in groups:
        for line, following in zip(g.lines, g.lines[1:]):
            total += 1
            full += len(line) + 1 + len(following.split()[0]) > width * 0.85
    return width if total and full >= total * 0.5 else None


# Less text than this below each heading is a list of chapters with a line
# about each.
_MIN_CHAPTER_CHARS = 150


def _split_at_headings(groups: list[_Group]) -> list[_Group]:
    """With a chapter's text directly below its heading, and maybe the next
    chapter directly below that: a group for each, as if there were blank
    lines. A bare "Chapter 1" keeps its text: that can start with a title."""
    width = _wrap_width(groups)

    def cut_off(line: str, following: str) -> bool:
        return width is not None and len(line) + 1 + len(following.split()[0]) > width * 0.85

    out: list[_Group] = []
    for g in groups:
        lines = g.lines
        numbered = [_numbered_heading(line) for line in lines]
        starts: list[int] = []
        for k in range(len(lines) - 2, -1, -1):
            heading, below = numbered[k], lines[k + 1].strip()
            if heading is None or (k and cut_off(lines[k - 1], lines[k]) and lines[k - 1][-1] not in ".!?…\"”’»"):
                continue
            if numbered[k + 1]:
                if heading[0] and starts[:1] == [k + 1]:
                    starts.insert(0, k)  # "Part 2" above "Chapter 5"
            elif not below[0].islower() and not cut_off(lines[k], below):
                starts.insert(0, k)
        ends = [*starts[1:], len(lines)]
        texts = [lines[k + 1 : end] for k, end in zip(starts, ends)]
        if len(starts) > 1 and sum(len(line) for text in texts for line in text) < _MIN_CHAPTER_CHARS * len(starts):
            starts = []
        pieces = [lines[: starts[0]]] if starts else [lines]
        for k, text in zip(starts, texts):
            heading = numbered[k]
            if heading and not heading[1] and any(map(_is_sentence, text)) and (len(text) > 1 or len(text[0]) > 50):
                pieces += [lines[k : k + 1], text]
            else:
                pieces.append([lines[k], *text])
        pieces = [piece for piece in pieces if piece]
        out += [_Group(piece, 1 if n else g.blank_before) for n, piece in enumerate(pieces)]
    return out


def _join(lines: list[str]) -> str:
    out = ""
    for line in lines:
        line = line.strip()
        # "waistcoat-" / "pocket": texts are cut off at hyphens that are
        # there anyway, and at dashes written "--".
        no_space = not out or (out[-1] in "-—" and len(out) > 1 and not out[-2].isspace())
        out += line if no_space else f"\n{line}"
    # Japanese and Chinese have no spaces to lose at a line end.
    return join_lines(out).replace("\n", " ")


def _inline(text: str) -> str:
    return _ITALICS_RE.sub(r"<i>\1</i>", escape(text, quote=False))


class TextBook(GeneratedBook):
    def __init__(self, path: str | Path):
        super().__init__(path)
        text = decode_text(read_limited(path))
        if aozora.is_aozora(text):
            self._read_aozora(aozora.read(text))
            self.finish()
            return
        header, text, license_text = _split_gutenberg(text)
        if header:
            self._read_gutenberg_header(header)
        self._add_notice(header)
        self._read_body(text)
        if license_text:
            self.add_heading(2, "Project Gutenberg License")
            self._add_notice(license_text)
        self.finish()

    def _read_aozora(self, book: aozora.AozoraText) -> None:
        if book.title:
            self.dc["title"] = [book.title]
            self.dc["creator"] = [book.author]
        self.dc["language"] = ["ja"]
        for level, line in book.lines:
            if level:
                self.add_heading(level, escape(line, quote=False))
            else:
                self.add(f"<p>{escape(line, quote=False)}</p>")
        for line in book.source:
            self.add(f'<section epub:type="copyright-page">{escape(line)}</section>')

    def _add_notice(self, text: str) -> None:
        """Legal text: kept, but skipped with the front matter."""
        for g in _groups(text):
            if _WORD_CHAR_RE.search(g.text):
                self.add(f'<section epub:type="copyright-page">{escape(_join(g.lines))}</section>')

    def _read_gutenberg_header(self, header: str) -> None:
        for field, name in (("Title", "title"), ("Author", "creator")):
            m = re.search(rf"^{field}: *(.+(?:\n {{2,}}\S.*)*)", header, re.MULTILINE)
            if m:
                self.dc[name] = [" ".join(m[1].split())]

    # -- the text itself -----------------------------------------------------

    def _read_body(self, text: str) -> None:
        groups = _groups(text)
        wrapped = _wrap_width(groups) is not None
        n_lines = sum(len(g.lines) for g in groups)
        # Paragraphs marked by an indented first line only, in a file that
        # (nearly) has no blank lines.
        indented = wrapped and len(groups) * 50 < n_lines
        groups = _split_at_headings(groups)
        headings = self._find_headings(groups)
        has_parts = any(h[0] == 2 for h in headings.values()) and any(h[0] == 3 for h in headings.values())

        in_contents = False
        skip_until = 0
        for i, g in enumerate(groups):
            if i < skip_until:
                continue
            lines = g.lines
            if i in headings:
                level, n_heading_lines, n_groups = headings[i]
                parts = [" ".join(lines[:n_heading_lines])]
                parts += [x.text for x in groups[i + 1 : i + n_groups]]
                title = " ".join(" ".join(parts).split())
                self.add_heading(level if has_parts else 2, _inline(title))
                in_contents = bool(_CONTENTS_RE.fullmatch(title.rstrip(".:")))
                skip_until = i + n_groups
                lines = lines[n_heading_lines:]
                if n_groups > 1 or not lines:
                    continue
            elif in_contents and g.blank_before >= 2 and len(lines) > 1 and max(map(len, lines)) > 60:
                in_contents = False  # running text: the list is over
            self._add_group(lines, wrapped and not in_contents, indented)

    def _add_group(self, lines: list[str], wrapped: bool, indented: bool) -> None:
        text = _join(lines)
        if not _WORD_CHAR_RE.search(text):
            return  # "* * *"
        m = _ILLUSTRATION_RE.fullmatch(text)
        if m:
            if m["caption"]:
                self.add(f'<p class="caption">{_inline(m["caption"])}</p>')
            return
        m = _FOOTNOTE_RE.fullmatch(text)
        if m:
            self.add(f'<aside epub:type="footnote">{_inline(m["text"])}</aside>')
            return

        is_list = bool(_LIST_ITEM_RE.match(lines[0]))
        paragraphs: list[list[str]] = []
        for n, line in enumerate(lines):
            starts = (
                not wrapped
                or not paragraphs
                or (is_list and _LIST_ITEM_RE.match(line))
                or (indented and line[0].isspace() and not lines[n - 1][0].isspace())
            )
            if starts:
                paragraphs.append([line])
            else:
                paragraphs[-1].append(line)
        for paragraph in paragraphs:
            text = _join(paragraph)
            if not _WORD_CHAR_RE.search(text):
                continue
            item = _LIST_ITEM_RE.match(text)
            if item:
                text = text[item.end() :] if item["bullet"] else text
                self.add(f"<li>{_inline(text)}</li>")
            else:
                self.add(f"<p>{_inline(text)}</p>")

    def _find_headings(self, groups: list[_Group]) -> dict[int, tuple[int, int, int]]:
        """Group index -> (level, how many of its lines, how many groups
        including it). Level 2 for a part or a book without parts, else 3."""
        found: dict[int, tuple[int, int, int]] = {}
        loose: list[int] = []  # capitals or a bare number: less certain
        for i, g in enumerate(groups):
            first = g.lines[0].strip()
            if len(g.lines) == 2 and _UNDERLINE_RE.fullmatch(g.lines[1]) and len(first) <= _MAX_HEADING_LINE:
                found[i] = (3, 1, 1)
                groups[i] = _Group(g.lines[:1], g.blank_before)
                continue
            numbered = _numbered_heading(first)
            if numbered:
                # A list of chapters is a table of contents.
                others = sum(1 for line in g.lines[1:] if _numbered_heading(line))
                if others:
                    continue
                is_part, bare = numbered
                level = 2 if is_part else 3
                if len(g.lines) == 1:
                    follows = groups[i + 1] if i + 1 < len(groups) else None
                    merge = (
                        bare
                        and follows is not None
                        and len(follows.lines) == 1
                        and _is_title_line(follows.text)
                        and not _numbered_heading(follows.text)
                        and not _NAMED_RE.fullmatch(follows.text)
                    )
                    found[i] = (level, 1, 2 if merge else 1)
                elif bare:
                    short = (
                        len(g.lines) <= 3
                        and all(len(x.strip()) <= 70 for x in g.lines)
                        and not _is_sentence(" ".join(x.strip() for x in g.lines[1:]))
                    )
                    found[i] = (level, len(g.lines) if short else 1, 1)
                elif len(g.lines) == 2 and len(g.text) <= 120 and len(g.lines[1].strip()) <= 50:
                    # a title that didn't fit on one line, or the first line of the text
                    second = g.lines[1].strip()
                    found[i] = (level, 1 if _is_sentence(second) and not second[0].islower() else 2, 1)
                continue
            if len(g.lines) > 1:
                continue
            if _NAMED_RE.fullmatch(first):
                found[i] = (3, 1, 1)
            elif g.blank_before >= 2 and (_is_capitals(first) or _BARE_NUMBER_RE.fullmatch(first)):
                loose.append(i)
        if len(loose) >= 2:
            for i in loose:
                found[i] = (3, 1, 1)

        # In a table of contents with blank lines between its entries, each
        # entry looks like a heading: the real one comes later.
        last = {_key(groups[i].text): i for i in found}
        contents = next((i for i in found if _CONTENTS_RE.fullmatch(groups[i].text.rstrip(".:"))), None)
        if contents is not None:
            found = {i: h for i, h in found.items() if i <= contents or last[_key(groups[i].text)] == i}
        merged = {i + 1 for i, h in found.items() if h[2] == 2}
        return {i: h for i, h in sorted(found.items()) if i not in merged}


def _key(text: str) -> str:
    return re.sub(r"\W+", " ", text).strip().casefold()


_GUTENBERG_START_RE = re.compile(r"^\*\*\* ?START OF (?:THE|THIS) PROJECT GUTENBERG EBOOK[^*]*\*\*\*[^\n]*$", re.I | re.M)
_GUTENBERG_END_RE = re.compile(r"^\*\*\* ?END OF (?:THE|THIS) PROJECT GUTENBERG EBOOK[^*]*\*\*\*[^\n]*$", re.I | re.M)


def _split_gutenberg(text: str) -> tuple[str, str, str]:
    """(header, text, license) of a Project Gutenberg file; else ("", text, "")."""
    start = _GUTENBERG_START_RE.search(text)
    if not start:
        return "", text, ""
    end = _GUTENBERG_END_RE.search(text, start.end())
    body = text[start.end() : end.start() if end else len(text)]
    return text[: start.start()], body, text[end.end() :] if end else ""
