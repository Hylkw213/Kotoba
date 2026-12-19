"""Builds small Word files in code, so none has to be committed."""

from __future__ import annotations

import zipfile
from pathlib import Path

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"

STYLES = """
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Kop1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>
  <w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Kop2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="MyHead"><w:name w:val="My head"/><w:basedOn w:val="Kop1"/></w:style>
<w:style w:type="paragraph" w:styleId="Titel"><w:name w:val="Title"/></w:style>
<w:style w:type="paragraph" w:styleId="Bijschrift"><w:name w:val="caption"/></w:style>
<w:style w:type="paragraph" w:styleId="Inhopg1"><w:name w:val="toc 1"/></w:style>
<w:style w:type="character" w:styleId="Nadruk"><w:name w:val="Emphasis"/><w:rPr><w:i/></w:rPr></w:style>
"""


def r(text: str, props: str = "") -> str:
    return f'<w:r><w:rPr>{props}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>'


def p(*content: str, style: str = "", props: str = "") -> str:
    style = f'<w:pStyle w:val="{style}"/>' if style else ""
    runs = "".join(c if c.startswith("<") else r(c) for c in content)
    return f"<w:p><w:pPr>{style}{props}</w:pPr>{runs}</w:p>"


def table(*rows: list[str]) -> str:
    body = "".join("<w:tr>" + "".join(f"<w:tc>{p(c)}</w:tc>" for c in row) + "</w:tr>" for row in rows)
    return f"<w:tbl>{body}</w:tbl>"


def note_ref(n: int, kind: str = "footnote") -> str:
    return f'<w:r><w:{kind}Reference w:id="{n}"/></w:r>'


def write_docx(
    out: Path,
    body: str,
    *,
    footnotes: dict[int, str] | None = None,
    endnotes: dict[int, str] | None = None,
    title: str = "",
    author: str = "",
    image: bytes | None = None,
    namespace: str = W,
) -> Path:
    def notes(kind: str, texts: dict[int, str]) -> str:
        items = "".join(f'<w:{kind} w:id="{n}">{p(text)}</w:{kind}>' for n, text in texts.items())
        return f'<w:{kind}s xmlns:w="{W}"><w:{kind} w:type="separator" w:id="-1">{p("SEPARATOR")}</w:{kind}>{items}</w:{kind}s>'

    def rels(*items: tuple[str, str, str]) -> str:
        inner = "".join(f'<Relationship Id="{i}" Type="{_REL}/{t}" Target="{target}"/>' for i, t, target in items)
        return f'<Relationships xmlns="{_PKG}">{inner}</Relationships>'

    files: dict[str, str | bytes] = {
        "[Content_Types].xml": "<Types/>",
        "_rels/.rels": rels(("r1", "officeDocument", "word/document.xml"), ("r2", "core-properties", "docProps/core.xml")),
        "docProps/core.xml": '<c:coreProperties xmlns:c="c" xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<dc:title>{title}</dc:title><dc:creator>{author}</dc:creator></c:coreProperties>",
        "word/document.xml": f'<w:document xmlns:w="{W}" xmlns:r="{_REL}" xmlns:a="a" xmlns:wp="wp" '
        f'xmlns:mc="mc"><w:body>{body}<w:sectPr/></w:body></w:document>',
        "word/styles.xml": f'<w:styles xmlns:w="{W}">{STYLES}</w:styles>',
        "word/footnotes.xml": notes("footnote", footnotes or {}),
        "word/endnotes.xml": notes("endnote", endnotes or {}),
        "word/header1.xml": f'<w:hdr xmlns:w="{W}">{p("PAGE HEADER")}</w:hdr>',
        "word/comments.xml": f'<w:comments xmlns:w="{W}"><w:comment w:id="0">{p("A COMMENT")}</w:comment></w:comments>',
        "word/_rels/document.xml.rels": rels(
            ("s", "styles", "styles.xml"), ("f", "footnotes", "footnotes.xml"), ("e", "endnotes", "endnotes.xml"),
            ("h", "header", "header1.xml"), ("c", "comments", "comments.xml"), ("img", "image", "media/image1.png"),
        ),
    }
    if image is not None:
        files["word/media/image1.png"] = image
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data.replace(W, namespace) if isinstance(data, str) else data)
    return out


def report(out: Path) -> Path:
    """Headings, a table, notes, captions and tracked changes together."""
    return write_docx(
        out,
        p("Contents", style="Inhopg1")
        + p("Costs 3", style="Inhopg1")
        + p("Costs", style="Kop1")
        + p("Tea is ", r("very", "<w:i/>"), " cheap.", note_ref(1), '<w:r><w:commentReference w:id="0"/></w:r>')
        + p("Table 1: prices", style="Bijschrift")
        + table(["Item", "Price"], ["Tea", "four"])
        + p("Details", style="Kop2")
        + p(
            "We paid ",
            f'<w:del w:id="1"><w:r><w:delText>nine</w:delText></w:r></w:del>',
            f'<w:ins w:id="2">{r("five")}</w:ins>',
            " euros.",
        )
        + p("Income", style="MyHead")
        + p("There was none this year.", note_ref(1, "endnote")),
        footnotes={1: "In the shop on the corner."},
        endnotes={1: "The year before was better."},
        title="Yearly report",
        author="A. Writer",
    )
