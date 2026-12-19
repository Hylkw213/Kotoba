"""Italic and bold in EPUBs (textpipe.emphasis, #85)."""

from __future__ import annotations

import pytest

from textpipe import clean
from textpipe.emphasis import BOLD, ITALIC, Stylesheet, ranges, respace
from textpipe.pipeline import run
from textpipe.types import DocumentText

from .epub_builder import Doc, Res, write_epub


def extract(tmp_path, body: str, *, head: str = "", css: str | None = None):
    resources = [Res("css", "style.css", "text/css", css.encode())] if css is not None else []
    if css is not None:
        head += '<link rel="stylesheet" type="text/css" href="style.css"/>'
    path = write_epub(tmp_path / "book.epub", [Doc("c1", "c1.xhtml", body, head=head)], resources=resources)
    return run(path)


def marked(document: DocumentText) -> list[tuple[str, str]]:
    return [(b.text[e.start : e.end], e.style) for b in document.blocks for e in b.emphasis]


def test_tags(tmp_path):
    doc, _ = extract(
        tmp_path,
        "<p>There was nothing so <i>very</i> remarkable in <em>that</em>; <b>bold</b>, <strong>strong</strong>.</p>",
    )
    assert marked(doc) == [("very", "italic"), ("that", "italic"), ("bold", "bold"), ("strong", "bold")]


def test_both_at_once_and_across_several_elements(tmp_path):
    doc, _ = extract(tmp_path, "<p>A <i>long <b>and</b></i> <i>winding</i> road.</p>")
    assert marked(doc) == [("long and winding", "italic"), ("and", "bold")]


def test_spoken_text_and_hashes_do_not_change(tmp_path):
    body = "<h1>One</h1><p>So <i>very</i>\n  odd<a href='#n1'><sup>1</sup></a> , she <b>said</b>.</p><p><i>All</i> of it.</p>"
    styled, styled_chunks = extract(tmp_path, body)
    for tag in ("i", "b"):
        body = body.replace(f"<{tag}>", "<span>").replace(f"</{tag}>", "</span>")
    plain, plain_chunks = extract(tmp_path, body)
    assert marked(styled) and not marked(plain)
    assert [b.text for b in styled.blocks] == [b.text for b in plain.blocks]
    assert [c.model_dump() for c in styled_chunks] == [c.model_dump() for c in plain_chunks]
    assert ("very", "italic") in marked(styled) and ("said", "bold") in marked(styled)


def test_inline_styles_and_stylesheet_classes(tmp_path):
    css = """@charset "utf-8"; /* i { font-style: normal } */
    @media print { .plain { font-style: italic } }
    .calibre3, .other { font-style: italic }
    span.heavy { font-weight: 700 }
    p .nested { font-style: italic }
    .quote { font-style: italic }
    em.upright { font-style: normal !important }"""
    doc, _ = extract(
        tmp_path,
        '<p>a <span class="x calibre3">class</span> b <span class="heavy">weight</span> c '
        '<span class="plain">media</span> d <span class="nested">combinator</span> e '
        '<em class="upright">upright</em> f <span style="font-style:italic">inline</span></p>'
        '<blockquote class="quote"><p>A letter, with <em style="font-style: normal">one</em> word upright.</p></blockquote>',
        css=css,
    )
    assert marked(doc) == [
        ("class", "italic"), ("weight", "bold"), ("inline", "italic"),
        ("A letter, with", "italic"), ("word upright.", "italic"),
    ]


def test_style_element_and_missing_stylesheet(tmp_path):
    head = '<link rel="stylesheet" href="gone.css"/><style>.it { font: italic 1em "Foo Bold" }</style>'
    doc, _ = extract(tmp_path, '<p>See <span class="it">this</span>.</p>', head=head)
    assert marked(doc) == [("this", "italic")]


def test_heading_is_not_marked_bold(tmp_path):
    doc, _ = extract(tmp_path, "<h1><b>The <i>Beagle</i></b></h1><p>Text.</p>")
    assert marked(doc) == [("Beagle", "italic")]


def test_text_directly_in_a_container(tmp_path):
    doc, _ = extract(tmp_path, "<div>Bare <i>inline</i> text<p>A <b>paragraph</b>.</p>and <i>more</i></div>")
    assert marked(doc) == [("inline", "italic"), ("paragraph", "bold"), ("more", "italic")]


def test_ranges_follow_the_cleaning(tmp_path):
    doc, _ = extract(
        tmp_path,
        "<p>The \ufb01rst [12] re\u00adsult (Smith, 2020) in <i>Na\u00adture</i> https://x.org/a and <i>e\u0301t\u00e9</i> "
        "and <i>\ufb01sh</i> [3].</p>",
    )
    assert marked(doc) == [("Nature", "italic"), ("\u00e9t\u00e9", "italic"), ("fish", "italic")]


def test_range_that_is_cleaned_away_is_dropped(tmp_path):
    doc, _ = extract(tmp_path, "<p>Shown before <i>[12]</i> and <i>after</i>.</p>")
    assert marked(doc) == [("after", "italic")]


def test_old_text_json_still_loads(tmp_path):
    doc, _ = extract(tmp_path, "<p>Some <i>text</i>.</p>")
    data = doc.model_dump()
    for block in data["blocks"]:
        del block["emphasis"]
    assert marked(DocumentText.model_validate(data)) == []


@pytest.mark.parametrize(
    "line",
    [
        "plain",
        "  two   spaces\tand a tab ",
        "\ufb01 \u2460 \u00bd \u1e9b\u0323 \uff76\uff9e",
        "Hangul \u1112\u1161\u11ab",
        "a [1] b (Doe et al., 1999) c https://a.b/c. d [2, 3]",
    ],
)
def test_move_ranges_is_exact_or_empty(line):
    cleaned = clean.clean_box_text([line])
    moved = clean.move_ranges(line, cleaned, [(0, len(line), "italic")])
    assert moved in ([(0, len(cleaned), "italic")], [])


def test_unfinished_css_is_harmless():
    for css in ("i {", "/* i { font-style: normal }", "@media x { i { } ", "}}}{", ".a.b..c{font-style:italic}", "*{font-style:italic}"):
        Stylesheet([css])
    Stylesheet(["/*" * 200_000])  # must not take forever


def test_respace_and_ranges():
    raw = " a  bc d "
    styles = bytes([0, ITALIC, 0, 0, ITALIC, ITALIC, 0, BOLD, 0])
    out = respace(raw, styles, "a bc d")
    assert ranges(out) == [(0, 4, "italic"), (5, 6, "bold")]
    assert ranges(None) == []
