"""Reads a Markdown file (.md, .markdown) as a book: CommonMark plus tables,
strikethrough and footnotes, with markdown-it-py.

Headings become chapters, a link is read as its text, and code blocks are
shown but not read. Pictures are left out: only the one file is imported.
"""

from __future__ import annotations

import re
from html import escape
from pathlib import Path
from typing import cast

from lxml import etree  # pyright: ignore[reportAttributeAccessIssue] -- compiled, ships no types
from lxml import html as lxml_html
from markdown_it import MarkdownIt

from .generated_book import CODE_CLASS, GeneratedBook, read_limited
from .text_reader import decode_text

_FRONT_MATTER_RE = re.compile(r"\A---[ \t]*\n(.*?)\n(?:---|\.\.\.)[ \t]*(?:\n|\Z)", re.DOTALL)
_FRONT_MATTER_FIELD_RE = re.compile(r"^(title|author|lang|language):[ \t]*(\S.*)$", re.IGNORECASE | re.MULTILINE)
_FOOTNOTE_REF_RE = re.compile(r"\[\^[^\]\s]+\](?!:)")
_FOOTNOTE_RE = re.compile(r"\[\^[^\]\s]+\]:\s*")
_SHORT_FOOTNOTE_RE = re.compile(r"^( {0,3}\[\^[^\]\s]+\]):(?=\s)", re.MULTILINE)
_TASK_RE = re.compile(r"\s*\[[ xX]\]\s+")

_BLOCKS = ("p", "ul", "ol", "pre", "table", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6")


def _code_block(self, tokens, idx, options, env) -> str:
    return f'<pre class="{CODE_CLASS}">{escape(tokens[idx].content)}</pre>\n'


def _parser() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])
    md.add_render_rule("fence", _code_block)
    md.add_render_rule("code_block", _code_block)
    md.add_render_rule("image", lambda self, tokens, idx, options, env: "")
    return md


class MarkdownBook(GeneratedBook):
    def __init__(self, path: str | Path):
        super().__init__(path)
        text = decode_text(read_limited(path)).replace("\f", "\n\n")  # a page break; not allowed in XML
        front = _FRONT_MATTER_RE.match(text)
        if front:
            text = text[front.end() :]
            for name, value in _FRONT_MATTER_FIELD_RE.findall(front[1]):
                key = {"title": "title", "author": "creator"}.get(name.lower(), "language")
                self.dc[key] = [value.strip().strip("\"'")]

        # "[^1]: Smith." would be taken for the address of a link.
        text = _SHORT_FOOTNOTE_RE.sub(r"\1&#58;", text)
        body = lxml_html.fromstring(f"<html><body>{_parser().render(text)}</body></html>").find("body")
        if body is not None:
            self._read_body(body)
        self.finish()

    def _read_body(self, body) -> None:
        etree.strip_elements(body, "script", "style", with_tail=False)
        _unnest_list_items(body)
        _mark_footnotes(body)
        titles = body.findall("h1")
        if len(titles) == 1 and "title" not in self.dc:
            title = " ".join(titles[0].text_content().split())
            if title:
                self.dc["title"] = [title]
        if body.text and body.text.strip():
            self.add(f"<p>{escape(body.text)}</p>")
        for el in body:
            tail, el.tail = el.tail, None
            html = cast(str, lxml_html.tostring(el, encoding="unicode"))
            if el.tag in ("h1", "h2"):
                self.add_heading(int(el.tag[1]), html[len("<h1>") : -len("</h1>")])
            else:
                self.add(html)
            if tail and tail.strip():
                self.add(f"<p>{escape(tail)}</p>")


def _unnest_list_items(body) -> None:
    """Moves what is inside a list item but isn't its first paragraph (a list
    in a list, code, more paragraphs) to behind it. The item is one block of
    text, which would run them all together."""
    for li in reversed(list(body.iter("li"))):
        first = li.text
        if first and (m := _TASK_RE.match(first)):
            li.text = first[m.end() :]
        kept_first = bool((li.text or "").strip())
        at = li
        for child in list(li):
            if child.tag not in _BLOCKS:
                kept_first = True
                continue
            if child.tag == "p" and not kept_first:
                kept_first = True
                if child.text and (m := _TASK_RE.match(child.text)):
                    child.text = child.text[m.end() :]
                continue
            child.tail = None
            at.addnext(child)
            at = child


def _mark_footnotes(body) -> None:
    """``[^1]`` in the text is dropped; a paragraph ``[^1]: ...`` is a note."""
    for p in body.iter("p"):
        m = _FOOTNOTE_RE.match(p.text or "")
        if m:
            p.text = p.text[m.end() :]
            p.tag = "aside"
            p.set("epub:type", "footnote")
    for el in body.iter():
        if not isinstance(el.tag, str) or el.tag in ("pre", "code"):
            if el.tail:
                el.tail = _FOOTNOTE_REF_RE.sub("", el.tail)
            continue
        if el.text:
            el.text = _FOOTNOTE_REF_RE.sub("", el.text)
        if el.tail:
            el.tail = _FOOTNOTE_REF_RE.sub("", el.tail)
