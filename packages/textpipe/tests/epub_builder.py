"""Tiny stdlib-only EPUB writer for test fixtures.

Replaces EbookLib's writer in the tests (EbookLib is AGPL and no longer a
dependency). Lays files out the way EbookLib did -- everything under
``EPUB/``, ``nav.xhtml`` first in the spine, an NCX alongside it -- so the
fixtures exercise the same shapes as before, but every knob a reader test
needs (no nav, no NCX, nested TOCs, raw OPF/NCX/nav text, odd hrefs) is an
explicit argument rather than a library default.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

XHTML_TEMPLATE = """<?xml version='1.0' encoding='utf-8'?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="en" xml:lang="en">
<head><title>{title}</title>{head}</head>
<body>{body}</body>
</html>
"""

CONTAINER_XML = """<?xml version="1.0" encoding="utf-8"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
  <rootfiles>
    <rootfile media-type="application/oebps-package+xml" full-path="{opf_path}"/>
  </rootfiles>
</container>
"""


@dataclass
class Doc:
    """A spine content document. ``body`` is wrapped in ``XHTML_TEMPLATE``;
    ``raw`` (bytes or str) is written verbatim instead."""

    id: str
    file_name: str
    body: str = ""
    raw: bytes | str | None = None
    media_type: str = "application/xhtml+xml"
    in_spine: bool = True
    title: str | None = None
    head: str = ""  # extra <head> markup, e.g. a stylesheet <link>

    def content(self) -> bytes:
        if self.raw is not None:
            return self.raw.encode("utf-8") if isinstance(self.raw, str) else self.raw
        title = escape(self.title if self.title is not None else self.id)
        return XHTML_TEMPLATE.format(title=title, head=self.head, body=self.body).encode("utf-8")


@dataclass
class Res:
    """A non-spine manifest item (image, stylesheet, ...)."""

    id: str
    file_name: str
    media_type: str
    content: bytes
    properties: str = ""


@dataclass
class Toc:
    """A TOC entry; ``href`` relative to the OPF directory ("" for a
    heading-only group)."""

    href: str
    title: str
    children: list["Toc"] = field(default_factory=list)


def _nav_list(entries: list[Toc]) -> str:
    items = []
    for e in entries:
        head = f'<a href="{escape(e.href)}">{escape(e.title)}</a>' if e.href else f"<span>{escape(e.title)}</span>"
        sub = f"<ol>{_nav_list(e.children)}</ol>" if e.children else ""
        items.append(f"<li>{head}{sub}</li>")
    return "".join(items)


def nav_xhtml(toc: list[Toc]) -> str:
    return XHTML_TEMPLATE.format(
        title="nav", head="", body=f'<nav epub:type="toc" id="toc"><ol>{_nav_list(toc)}</ol></nav>'
    )


def _ncx_points(entries: list[Toc], counter: list[int]) -> str:
    out = []
    for e in entries:
        counter[0] += 1
        out.append(
            f'<navPoint id="np{counter[0]}"><navLabel><text>{escape(e.title)}</text></navLabel>'
            f'<content src="{escape(e.href)}"/>{_ncx_points(e.children, counter)}</navPoint>'
        )
    return "".join(out)


def toc_ncx(toc: list[Toc]) -> str:
    return (
        "<?xml version='1.0' encoding='utf-8'?>\n"
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
        "<head/><docTitle><text>t</text></docTitle>"
        f"<navMap>{_ncx_points(toc, [0])}</navMap></ncx>"
    )


def write_epub(
    out: Path,
    docs: list[Doc],
    *,
    resources: tuple[Res, ...] | list[Res] = (),
    toc: list[Toc] | tuple[Toc, ...] = (),
    ncx_toc: list[Toc] | tuple[Toc, ...] | None = None,
    title: str = "Test Book",
    language: str = "en",
    authors: tuple[str, ...] | list[str] = ("Test Author",),
    identifier: str = "test-book",
    date: str | None = None,
    cover_meta_id: str | None = None,
    guide: tuple[tuple[str, str], ...] | list[tuple[str, str]] = (),
    nav: bool = True,
    ncx: bool = True,
    opf_dir: str = "EPUB",
    extra_files: dict[str, bytes | str] | None = None,
) -> Path:
    """Write an EPUB3 (or, with ``nav=False``, an EPUB2-shaped) book to
    ``out``. ``toc`` feeds both the nav document and the NCX unless
    ``ncx_toc`` gives the NCX its own entries. ``guide`` is a list of
    ``(type, href)`` pairs written as the OPF's EPUB2 ``<guide>`` block
    (``href`` relative to the OPF directory, same as any manifest item's)."""
    prefix = f"{opf_dir}/" if opf_dir else ""
    manifest: list[str] = []
    spine: list[str] = []
    files: dict[str, bytes | str] = {}

    if nav:
        manifest.append('<item href="nav.xhtml" id="nav" media-type="application/xhtml+xml" properties="nav"/>')
        spine.append('<itemref idref="nav"/>')
        files[prefix + "nav.xhtml"] = nav_xhtml(list(toc))
    if ncx:
        manifest.append('<item href="toc.ncx" id="ncx" media-type="application/x-dtbncx+xml"/>')
        files[prefix + "toc.ncx"] = toc_ncx(list(toc if ncx_toc is None else ncx_toc))
    for r in resources:
        props = f' properties="{r.properties}"' if r.properties else ""
        manifest.append(f'<item href="{escape(r.file_name)}" id="{r.id}" media-type="{r.media_type}"{props}/>')
        files[prefix + r.file_name] = r.content
    for d in docs:
        manifest.append(f'<item href="{escape(d.file_name)}" id="{d.id}" media-type="{d.media_type}"/>')
        if d.in_spine:
            spine.append(f'<itemref idref="{d.id}"/>')
        files[prefix + d.file_name] = d.content()

    meta = [
        f'<dc:identifier id="id">{escape(identifier)}</dc:identifier>',
        f"<dc:title>{escape(title)}</dc:title>",
        f"<dc:language>{escape(language)}</dc:language>",
        *(f"<dc:creator>{escape(a)}</dc:creator>" for a in authors),
    ]
    if date:
        meta.append(f"<dc:date>{escape(date)}</dc:date>")
    if cover_meta_id:
        meta.append(f'<meta name="cover" content="{cover_meta_id}"/>')
    spine_attr = ' toc="ncx"' if ncx else ""
    guide_xml = (
        "<guide>" + "".join(f'<reference type="{escape(t)}" href="{escape(h)}"/>' for t, h in guide) + "</guide>"
        if guide
        else ""
    )
    opf = (
        "<?xml version='1.0' encoding='utf-8'?>\n"
        '<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="id" version="3.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">'
        + "".join(meta)
        + "</metadata><manifest>"
        + "".join(manifest)
        + f"</manifest><spine{spine_attr}>"
        + "".join(spine)
        + "</spine>"
        + guide_xml
        + "</package>"
    )
    files[prefix + "content.opf"] = opf
    files.update(extra_files or {})

    # Fixed entry timestamps, so the same inputs always give the same bytes.
    def entry(name: str, compress: int = zipfile.ZIP_DEFLATED) -> zipfile.ZipInfo:
        info = zipfile.ZipInfo(name, date_time=(2024, 1, 1, 0, 0, 0))
        info.compress_type = compress
        return info

    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr(entry("mimetype", zipfile.ZIP_STORED), "application/epub+zip")
        zf.writestr(entry("META-INF/container.xml"), CONTAINER_XML.format(opf_path=prefix + "content.opf"))
        for name, data in files.items():
            zf.writestr(entry(name), data)
    return out
