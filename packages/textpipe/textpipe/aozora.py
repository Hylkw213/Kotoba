"""The markup of Aozora Bunko's text files (.txt), Japan's library of books
out of copyright. It writes how a word is read and what the page looked like
in the text itself:

    ある日の夕方｜折戸《おりど》の蔭《かげ》に
    ［＃５字下げ］一［＃「一」は中見出し］
    ※［＃「てへん＋去」、第3水準1-84-70］

https://www.aozora.gr.jp/annotation/
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_NOTE = r"［＃[^］]*］"
_RULE_RE = re.compile(r"-{20,}")
_LEGEND = "テキスト中に現れる記号について"
_HEADING_LEVELS = {"大": 2, "中": 3, "小": 4}
_HEADING_RE = re.compile(r"［＃(?:「[^］]*」は)?(?:同行|窓)?(?P<size>[大中小])見出し］")
_READING_RE = re.compile(r"《[^》\n]*》")
# A character that Shift-JIS doesn't have, described: by its place in the
# larger JIS X 0213, or by its Unicode number.
_CHARACTER_RE = re.compile(r"※［＃[^］]*?(?:U\+(?P<unicode>[0-9A-Fa-f]{4,6})|(?P<plane>[12])-(?P<row>\d{1,2})-(?P<cell>\d{1,2}))[^］]*］")
_UNKNOWN_CHARACTER = "〓"


@dataclass
class AozoraText:
    title: str = ""
    author: str = ""
    # (heading level, 0 for a paragraph; text)
    lines: list[tuple[int, str]] = field(default_factory=list)
    # Which edition it was made from and who typed it.
    source: list[str] = field(default_factory=list)


def is_aozora(text: str) -> bool:
    return _LEGEND in text[:3000] or ("［＃" in text and "《" in text and re.search(r"^底本：", text, re.M) is not None)


def _character(m: re.Match[str]) -> str:
    if m["unicode"]:
        code = int(m["unicode"], 16)
        return chr(code) if code < 0x110000 and not 0xD800 <= code < 0xE000 else _UNKNOWN_CHARACTER
    row, cell = int(m["row"]), int(m["cell"])
    if not (1 <= row <= 94 and 1 <= cell <= 94):
        return _UNKNOWN_CHARACTER
    lead = b"\x8f" if m["plane"] == "2" else b""
    try:
        return (lead + bytes([0xA0 + row, 0xA0 + cell])).decode("euc_jis_2004")
    except UnicodeDecodeError:
        return _UNKNOWN_CHARACTER


def plain(line: str) -> str:
    """The line without its markup."""
    line = _CHARACTER_RE.sub(_character, line)
    line = re.sub(rf"※{_NOTE}", _UNKNOWN_CHARACTER, line)
    line = re.sub(_NOTE, "", line)
    return _READING_RE.sub("", line).replace("｜", "").strip()


def read(text: str) -> AozoraText:
    book = AozoraText()
    lines = text.split("\n")

    # Title, perhaps a second one, and the author; then a blank line.
    start = next((i for i, line in enumerate(lines) if line.strip()), len(lines))
    end = next((i for i in range(start, len(lines)) if not lines[i].strip()), len(lines))
    head = [plain(line) for line in lines[start:end]]
    if 1 < len(head) <= 6 and all(len(line) <= 60 for line in head):
        book.title, book.author = head[0], head[-1]
        lines = lines[end:]

    rules = [i for i, line in enumerate(lines[:80]) if _RULE_RE.fullmatch(line.strip())]
    if len(rules) >= 2 and _LEGEND in "".join(lines[rules[0] : rules[1]]):
        del lines[rules[0] : rules[1] + 1]

    # From the last "底本：" on it is about the file.
    about = next((i for i in range(len(lines) - 1, -1, -1) if re.match(r"底本\s*[：:]", lines[i])), len(lines))
    book.source = [t for t in map(plain, lines[about:]) if t]

    block = 0  # within ［＃ここから中見出し］
    for line in lines[:about]:
        if m := re.search(r"［＃ここから([大中小])見出し］", line):
            block = _HEADING_LEVELS[m[1]]
        m = _HEADING_RE.search(line)
        level = _HEADING_LEVELS[m["size"]] if m else block
        if "［＃ここで" in line and "見出し終わり］" in line:
            block = 0
        if words := plain(line):
            book.lines.append((level, words))
    return book
