"""The text of a recording that came without a book: what the recognizer
heard, as a Markdown file that is read in like any other.

It is made while the rest is still being listened to, and longer each time.
What is there already never changes: a paragraph depends only on the words in
it, and the last one waits until it is complete.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

# A reader pauses this long between paragraphs, and after some sentences.
PARAGRAPH_PAUSE_MS = 900
MIN_PARAGRAPH = 220  # characters; a shorter one goes on through such a pause
MAX_PARAGRAPH = 900  # from here on the next sentence end will do

_END = re.compile(r"[.!?\u2026\u3002\uff01\uff1f][\"'\u201d\u2019\u300d\u300f)\]]*$")
# What Markdown would take for more than a letter.
_MARKS = re.compile(r"([\\`*_{}\[\]<>#|~&])")
_LINE_START = re.compile(r"^(\d+)([.)])|^([-+=:])")


def _escape(text: str) -> str:
    text = _MARKS.sub(r"\\\1", text)
    return _LINE_START.sub(lambda m: f"{m[1]}\\{m[2]}" if m[1] else f"\\{m[3]}", text)


def paragraphs(words: Sequence[Sequence[Any]], *, complete: bool) -> list[str]:
    out: list[str] = []
    text = ""
    for i, (word, _s, e) in enumerate(words):
        text += word
        size = len(text.strip())
        if not _END.search(text):
            continue
        last = i + 1 == len(words)
        pause = 0 if last else words[i + 1][1] - e
        if size >= MAX_PARAGRAPH or (size >= MIN_PARAGRAPH and pause >= PARAGRAPH_PAUSE_MS):
            out.append(" ".join(text.split()))
            text = ""
    if complete and text.strip():
        out.append(" ".join(text.split()))
    return out


def _quoted(text: str) -> str:
    return " ".join(text.replace('"', "'").split())


def markdown(
    words: Sequence[Sequence[Any]], chapters: Sequence[tuple[float, str]], *, title: str, author: str,
    language: str, heard_s: float, complete: bool,
) -> tuple[str, int]:
    """The file, and how many words are in it. `chapters`: `(start in
    seconds, title)`, the first at 0. `heard_s`: how far was listened."""
    head = ["---", f'title: "{_quoted(title)}"']
    if author:
        head.append(f'author: "{_quoted(author)}"')
    head += [f"language: {language}", "---", ""]
    body: list[str] = []
    count = 0
    starts = [max(0.0, s) * 1000 for s, _ in chapters] or [0.0]
    names = [t for _, t in chapters] or [""]
    at = 0
    for i, name in enumerate(names):
        end = starts[i + 1] if i + 1 < len(starts) else float("inf")
        begin = at
        # A word belongs to the chapter its middle is in.
        while at < len(words) and (words[at][1] + words[at][2]) / 2 < end:
            at += 1
        done = complete or end <= heard_s * 1000
        found = paragraphs(words[begin:at], complete=done)
        if found:
            name = " ".join(name.split())
            if name or len(names) > 1:
                body += [f"## {_escape(name or f'{i + 1}')}", ""]
            for p in found:
                body += [_escape(p), ""]
                count += len(p.split())
        if not done:
            break
    return "\n".join([*head, *body]), count
