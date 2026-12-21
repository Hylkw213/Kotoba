"""Reads a Word document (.docx) as a book, straight from its XML.

Heading styles become chapters; footnotes, captions and tables become the
kinds the skip switches know. Comments, deleted text, headers and footers,
hidden text and Word's own table of contents are left out.

Elements are matched by their local name, as a file saved as "Strict Open
XML" uses other namespaces.
"""

from __future__ import annotations

import logging
import posixpath
import re
import zipfile
import zlib
from html import escape
from pathlib import Path
from typing import Any

from lxml import etree  # pyright: ignore[reportAttributeAccessIssue] -- compiled, ships no types

from .epub_reader import MAX_ENTRY_BYTES, MAX_TOTAL_BYTES, ManifestItem
from .generated_book import BookFileError, GeneratedBook, remove_control_chars

_log = logging.getLogger(__name__)

_NOT_DOCX = "This file is not a valid Word document (.docx)"
_DAMAGED = "This Word document is damaged and can't be read"
_OLD_DOC = "This is an old Word document (.doc). Save it as .docx in Word or LibreOffice first"
_PASSWORD = "This Word document is protected with a password. Save a copy without one first"

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# A .docx with a password is an OLE file around the encrypted document.
_ENCRYPTED_STREAM = "EncryptedPackage".encode("utf-16-le")

_IMAGE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
}
_MAX_STYLE_DEPTH = 20
# NotImplementedError: a damaged header asking for an unknown zip version.
_BAD_ZIP = (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, OSError, UnicodeDecodeError)


def _name(el) -> str:
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def _attr(el, name: str) -> str | None:
    """An attribute by its local name."""
    for key, value in el.attrib.items():
        if key.rsplit("}", 1)[-1] == name:
            return value
    return None


def _child(el, *path: str):
    for name in path:
        if el is None:
            return None
        el = next((c for c in el if _name(c) == name), None)
    return el


def _val(el, *path: str) -> str | None:
    found = _child(el, *path)
    return _attr(found, "val") if found is not None else None


def _switch(props, name: str) -> bool | None:
    """An on/off property such as ``<w:b/>``; ``None`` if it isn't there."""
    el = _child(props, name)
    if el is None:
        return None
    return (_attr(el, "val") or "true").lower() not in ("0", "false", "off", "none")


class _Style:
    def __init__(self, el):
        self.name = (_val(el, "name") or "").lower()
        self.based_on = _val(el, "basedOn")
        self.outline = _val(el, "pPr", "outlineLvl")
        self.is_list = _child(el, "pPr", "numPr") is not None
        self.bold = _switch(_child(el, "rPr"), "b")
        self.italic = _switch(_child(el, "rPr"), "i")


class DocxBook(GeneratedBook):
    def __init__(self, path: str | Path):
        super().__init__(path)
        check_not_ole(path)
        self._bytes_read = 0
        try:
            self._zf = zipfile.ZipFile(self.path)
        except _BAD_ZIP:
            raise BookFileError(_NOT_DOCX) from None
        try:
            self._members = {i.filename.lstrip("/"): i for i in self._zf.infolist()}
            self._load()
        except BaseException:
            self._zf.close()
            raise

    def close(self) -> None:
        self._zf.close()

    # -- the zip file --------------------------------------------------------

    def _read_file(self, name: str) -> bytes | None:
        info = self._members.get(name)
        if info is None:
            return None
        budget = min(MAX_ENTRY_BYTES, MAX_TOTAL_BYTES - self._bytes_read)
        if info.file_size > budget:
            raise BookFileError("This Word document is too large to read")
        try:
            with self._zf.open(info) as f:
                data = f.read(budget + 1)
        except (zipfile.BadZipFile, OSError, EOFError, NotImplementedError, RuntimeError, zlib.error):
            _log.warning("unreadable %r in %s", name, self.path)
            return b""
        if len(data) > budget:
            raise BookFileError("This Word document is too large to read")
        self._bytes_read += len(data)
        return data

    def _read_xml(self, name: str | None):
        data = self._read_file(name) if name else None
        if not data:
            return None
        parser = etree.XMLParser(
            resolve_entities=False, no_network=True, huge_tree=False, remove_comments=True, remove_pis=True
        )
        try:
            return etree.fromstring(data, parser)
        except etree.XMLSyntaxError:
            return None

    def _relations(self, part: str) -> dict[str, tuple[str, str]]:
        """Id -> (type, file) of what ``part`` refers to inside the document."""
        folder, name = posixpath.split(part)
        root = self._read_xml(posixpath.join(folder, "_rels", f"{name}.rels"))
        out: dict[str, tuple[str, str]] = {}
        for el in root if root is not None else ():
            if not isinstance(el.tag, str) or el.get("TargetMode") == "External":
                continue
            target = el.get("Target", "")
            target = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
            out[el.get("Id", "")] = (el.get("Type", "").rsplit("/", 1)[-1], target)
        return out

    # -- loading -------------------------------------------------------------

    def _load(self) -> None:
        package = self._relations("")
        main = next((t for kind, t in package.values() if kind == "officeDocument"), "word/document.xml")
        if main not in self._members:
            raise BookFileError(_NOT_DOCX)
        root = self._read_xml(main)
        if root is None:
            raise BookFileError(_DAMAGED)
        body = _child(root, "body")
        if _name(root) != "document" or body is None:
            raise BookFileError(_NOT_DOCX)  # a spreadsheet or presentation

        self._relations_of_main = self._relations(main)
        files = {kind: target for kind, target in self._relations_of_main.values()}
        styles = self._read_xml(files.get("styles"))
        self._styles = {
            _attr(el, "styleId") or "": _Style(el) for el in (styles if styles is not None else ()) if _name(el) == "style"
        }
        self._default_style = next(
            (
                _attr(el, "styleId") or ""
                for el in (styles if styles is not None else ())
                if _name(el) == "style" and _attr(el, "type") == "paragraph" and _attr(el, "default") in ("1", "true")
            ),
            "",
        )
        self._notes = {
            kind: self._load_notes(files.get(f"{kind}s")) for kind in ("footnote", "endnote")
        }
        self._pending_notes: list[str] = []
        self._endnotes: list[str] = []
        self._images: dict[str, str] = {}
        self._title = ""

        self._blocks(body)
        for note in self._endnotes:
            self.add(note)
        self._load_properties(next((t for kind, t in package.values() if kind == "core-properties"), None))
        self.finish()

    def _load_notes(self, name: str | None) -> dict[str, object]:
        root = self._read_xml(name)
        return {_attr(el, "id") or "": el for el in (root if root is not None else ()) if not _attr(el, "type")}

    def _load_properties(self, name: str | None) -> None:
        root = self._read_xml(name)
        for el in root if root is not None else ():
            text = " ".join(remove_control_chars(el.text or "").split())
            if text and _name(el) in ("title", "creator", "language"):
                self.dc[_name(el)] = [text]
        if self._title:
            self.dc["title"] = [self._title]

    # -- styles --------------------------------------------------------------

    def _style_chain(self, style_id: str | None):
        for _ in range(_MAX_STYLE_DEPTH):
            style = self._styles.get(style_id or "")
            if style is None:
                return
            yield style
            style_id = style.based_on

    def _kind(self, p) -> str:
        """``h1``..``h6``, ``title``, ``caption``, ``li``, ``toc`` or ``p``."""
        props = _child(p, "pPr")
        chain = list(self._style_chain(_val(props, "pStyle") or self._default_style))
        names = [s.name for s in chain]
        if any(re.fullmatch(r"(?:toc \d|toc heading|table of figures)", n) for n in names):
            return "toc"
        outlines = [_val(props, "outlineLvl"), *(s.outline for s in chain)]
        outline = next((o for o in outlines if o is not None), None)
        if outline is None:
            heading = next((m for n in names if (m := re.fullmatch(r"heading (\d)", n))), None)
            outline = str(int(heading[1]) - 1) if heading else None
        if outline is not None and outline.isdigit() and int(outline) < 9:
            return f"h{min(int(outline) + 1, 6)}"
        if "title" in names:
            return "title"
        if "caption" in names:
            return "caption"
        numbering = _child(props, "numPr")
        if numbering is not None:
            return "li" if _val(numbering, "numId") != "0" else "p"
        return "li" if any(s.is_list for s in chain) else "p"

    # -- text ----------------------------------------------------------------

    def _blocks(self, parent) -> None:
        for el in parent:
            name = _name(el)
            if name == "p":
                self._paragraph(el)
            elif name == "tbl":
                self._table(el)
            elif name == "sdt":
                if _val(el, "sdtPr", "docPartObj", "docPartGallery") != "Table of Contents":
                    content = _child(el, "sdtContent")
                    if content is not None:
                        self._blocks(content)
            elif name in ("ins", "moveTo", "customXml", "smartTag"):
                self._blocks(el)
            elif name == "AlternateContent":
                self._blocks(_alternative(el))

    def _flush_notes(self) -> None:
        for note in self._pending_notes:
            self.add(note)
        self._pending_notes = []

    def _paragraph(self, p) -> None:
        kind = self._kind(p)
        if kind == "toc":
            return
        boxes: list = []
        html = self._inline(p, boxes)
        text = re.sub(r"<[^>]*>", "", html).strip()
        if kind == "title" or kind[0] == "h":
            if not text:
                kind = "p"
            elif kind == "title" and self._title:
                kind = "h2"
        if kind == "title":
            self._title = " ".join(_plain(html).split())
            self.add_heading(1, html)
        elif kind[0] == "h":
            self.add_heading(int(kind[1]), html)
        elif kind == "caption":
            self.add(f'<p class="caption">{html}</p>')
        elif html.strip():
            self.add(f"<{kind}>{html}</{kind}>")
        self._flush_notes()
        for box in boxes:  # text boxes are anchored inside a paragraph
            self._blocks(box)

    def _table(self, tbl) -> None:
        rows = []
        for tr in _through_wrappers(tbl, "tr"):
            if _child(tr, "trPr", "del") is not None:
                continue  # a deleted row
            rows.append(list(_through_wrappers(tr, "tc")))
        if sum(len(r) for r in rows) == 1:
            self._blocks(rows[0][0] if rows[0] else next(r[0] for r in rows if r))  # a frame around text
            return
        html = []
        for row in rows:
            cells = []
            for tc in row:
                boxes: list = []
                texts = [self._inline(p, boxes) for p in tc.iter() if _name(p) == "p" and not _is_dropped(p, tc)]
                cells.append(f"<td>{' '.join(t for t in texts if t.strip())}</td>")
            html.append(f"<tr>{''.join(cells)}</tr>")
        if html:
            self.add(f"<table>{''.join(html)}</table>")
        self._flush_notes()

    def _inline(self, parent, boxes: list) -> str:
        out: list[str] = []
        for el in parent:
            name = _name(el)
            if name == "r":
                out.append(self._run(el, boxes))
            elif name in ("hyperlink", "ins", "moveTo", "smartTag", "customXml", "fldSimple", "sdtContent", "dir", "bdo"):
                out.append(self._inline(el, boxes))
            elif name == "sdt":
                content = _child(el, "sdtContent")
                if content is not None:
                    out.append(self._inline(content, boxes))
            elif name == "AlternateContent":
                out.append(self._inline(_alternative(el), boxes))
        return "".join(out)

    def _run(self, run, boxes: list) -> str:
        props = _child(run, "rPr")
        if _switch(props, "vanish"):
            return ""
        html = self._run_content(run, boxes)
        if not html.strip():
            return html
        chain = list(self._style_chain(_val(props, "rStyle")))
        for tag, name, inherited in (("b", "b", "bold"), ("i", "i", "italic")):
            on = _switch(props, name)
            if on is None:
                on = next((v for s in chain if (v := getattr(s, inherited)) is not None), False)
            if on:
                html = f"<{tag}>{html}</{tag}>"
        return html

    def _run_content(self, parent, boxes: list) -> str:
        out: list[str] = []
        for el in parent:
            name = _name(el)
            if name == "t":
                out.append(escape(remove_control_chars(el.text or ""), quote=False))
            elif name in ("tab", "ptab"):
                out.append(" ")
            elif name in ("br", "cr"):
                out.append("<br/>")
            elif name == "noBreakHyphen":
                out.append("-")
            elif name in ("footnoteReference", "endnoteReference"):
                self._note(name.removesuffix("Reference"), _attr(el, "id") or "")
            elif name in ("drawing", "pict", "object"):
                boxes.extend(b for b in el.iter() if _name(b) == "txbxContent" and not _inside(b, "txbxContent", el))
                out.extend(self._image(el))
            elif name == "AlternateContent":
                out.append(self._run_content(_alternative(el), boxes))
        return "".join(out)

    def _note(self, kind: str, note_id: str) -> None:
        # Each note once; popping also stops a note that refers to itself.
        note: Any = self._notes[kind].pop(note_id, None)
        if note is None:
            return
        texts = [self._inline(p, []) for p in note.iter() if _name(p) == "p"]
        html = " ".join(t for t in texts if t.strip())
        if html:
            target = self._pending_notes if kind == "footnote" else self._endnotes
            target.append(f'<aside epub:type="footnote">{html}</aside>')

    def _image(self, el) -> list[str]:
        out = []
        alt = next((_attr(d, "descr") for d in el.iter() if _name(d) == "docPr" and _attr(d, "descr")), "")
        for ref in el.iter():
            if _name(ref) == "blip":
                relation = _attr(ref, "embed")
            elif _name(ref) == "imagedata":
                relation = _attr(ref, "id")
            else:
                continue
            kind, target = self._relations_of_main.get(relation or "", ("", ""))
            media_type = _IMAGE_TYPES.get(posixpath.splitext(target)[1].lower())
            if kind != "image" or media_type is None or target not in self._members:
                continue
            if target not in self._images:
                path = f"image{len(self._images)}{posixpath.splitext(target)[1].lower()}"
                self._images[target] = path
                self.items.append(ManifestItem(path, path, media_type, frozenset()))
            out.append(f'<img src="{self._images[target]}" alt="{escape(remove_control_chars(alt or ""))}"/>')
        return out

    # -- pictures are read when they are needed ------------------------------

    def read(self, item: ManifestItem) -> bytes:
        for target, path in self._images.items():
            if path == item.path:
                return self._read_file(target) or b""
        return super().read(item)


def _plain(html: str) -> str:
    from html import unescape

    return unescape(re.sub(r"<[^>]*>", " ", html))


def _alternative(el):
    """One of the versions Word wrote of the same thing."""
    chosen = _child(el, "Choice")
    if chosen is None:
        chosen = _child(el, "Fallback")
    return chosen if chosen is not None else ()


def _through_wrappers(parent, name: str):
    """The ``name`` children, also those in a content control or marked as
    inserted."""
    for el in parent:
        if _name(el) == name:
            yield el
        elif _name(el) in ("sdt", "sdtContent", "ins", "customXml"):
            yield from _through_wrappers(el, name)


def _inside(el, name: str, stop) -> bool:
    for parent in el.iterancestors():
        if parent is stop:
            return False
        if _name(parent) == name:
            return True
    return False


def _is_dropped(p, stop) -> bool:
    """Paragraphs of a cell that aren't its own text: deleted, or in the
    fallback copy of a text box."""
    return any(_inside(p, name, stop) for name in ("del", "moveFrom", "Fallback"))


def check_not_ole(path: str | Path) -> None:
    with open(path, "rb") as f:
        if f.read(len(_OLE_MAGIC)) != _OLE_MAGIC:
            return
        f.seek(0)
        data = f.read(MAX_ENTRY_BYTES)
    raise BookFileError(_PASSWORD if _ENCRYPTED_STREAM in data else _OLD_DOC)


def check_docx_file(path: str | Path) -> None:
    """Raises ``BookFileError`` if ``path`` isn't a Word document."""
    check_not_ole(path)
    try:
        with zipfile.ZipFile(path) as zf:
            if not any(n.lstrip("/").startswith("word/") for n in zf.namelist()):
                raise BookFileError(_NOT_DOCX)
    except _BAD_ZIP:
        raise BookFileError(_NOT_DOCX) from None
