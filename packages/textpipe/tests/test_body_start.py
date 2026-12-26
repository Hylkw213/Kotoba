"""Tests for textpipe.body_start.find_body_start (skip cover/copyright/...)."""

from __future__ import annotations

from pathlib import Path

from textpipe.body_start import classify_title, find_body_start, is_reading_title
from textpipe.types import Block, Chapter, DocumentText, Sentence

from .epub_builder import Doc, Toc, write_epub

PROSE = (
    "The morning was cold and the river ran high past the mill. "
    "Nobody in the village had seen it so full since the winter of the great flood."
)


def prose(n_sentences: int = 4) -> list[str]:
    return [PROSE] * n_sentences


def make_doc(chapters: list[tuple[str, list[str]]], title: str = "A Book", start_pages: list[int] | None = None) -> DocumentText:
    """chapters: (title, [block text, ...]); one chapter per spine file by default."""
    blocks: list[Block] = []
    chs: list[Chapter] = []
    pos = 0
    for ci, (ct, texts) in enumerate(chapters):
        ids = []
        for ti, t in enumerate(texts):
            bid = f"b{len(blocks)}"
            sent = [Sentence(id=f"{bid}:s0", block_id=bid, char_start=pos, char_end=pos + len(t))] if t.strip() else []
            blocks.append(Block(id=bid, chapter_id=f"ch-{ci}", kind="text", page=ci + 1, text=t, char_start=pos, char_end=pos + len(t), sentences=sent))
            pos += len(t) + 2
            ids.append(bid)
        chs.append(Chapter(id=f"ch-{ci}", index=ci, title=ct, start_page=(start_pages[ci] if start_pages else ci), block_ids=ids))
    return DocumentText(title=title, page_count=len(chs), chapters=chs, blocks=blocks)


def long_body() -> list[str]:
    return prose(60)


# ---- title classifier ------------------------------------------------------


def test_title_classifier_packaging_and_reading():
    for t in ["Cover", "Title Page", "Copyright Page", "Dedication Page", "Epigraph", "Contents", "Table of Contents",
              "List of Illustrations and Maps", "Also by Jared Diamond", "About the Author", "Praise for X",
              "Halftitle Page", "Inhoudsopgave", "Titelseite", "Table des matières", "Dedicatoria", "Welcome", "Front matter"]:
        assert classify_title(t) is not None, t
    # never substring-match inside real chapter titles
    for t in ["The Copyright Wars", "Contents of the Mind", "Cover Your Tracks", "Why Dedication Matters", "Chapter 1", "Prologue"]:
        assert classify_title(t) is None, t
    assert is_reading_title("Prologue") and is_reading_title("F OREWORD") and is_reading_title("Chapter 4: Foo")
    assert is_reading_title("12") and not is_reading_title("Cover")


def test_title_matching_the_book_title_is_a_title_page():
    doc = make_doc([("The Great Voyage", ["The Great Voyage", "A. Writer"]), ("Chapter 1", long_body())], title="The Great Voyage: A Tale")
    bs = find_body_start(doc)
    assert bs and bs.chapter_id == "ch-1" and bs.skipped_chapter_ids == ["ch-0"]


# ---- core scan -------------------------------------------------------------


def test_skips_packaging_and_stops_at_reading_title():
    doc = make_doc([
        ("Cover", []), ("Title Page", ["A Book"]), ("Copyright", ["© 2020 Someone. All rights reserved. ISBN 123"]),
        ("Dedication", ["For Mum"]), ("Contents", ["Prologue", "Chapter 1", "Chapter 2"]),
        ("Prologue", long_body()), ("Chapter 1", long_body()),
    ])
    bs = find_body_start(doc)
    assert bs is not None
    assert bs.chapter_id == "ch-5"
    assert bs.skipped_chapter_ids == ["ch-0", "ch-1", "ch-2", "ch-3", "ch-4"]
    assert bs.block_id == doc.chapters[5].block_ids[0]
    assert bs.sentence_id == f"{bs.block_id}:s0"
    assert "titles" in bs.reason


def test_first_block_and_sentence_ids_are_of_the_start_chapter():
    doc = make_doc([("Cover", ["x y"]), ("Preface", ["", "First real paragraph. Second one."]), ("1", long_body())])
    bs = find_body_start(doc)
    assert bs and bs.chapter_id == "ch-1"
    blk = next(b for b in doc.blocks if b.id == bs.block_id)
    assert blk.text.startswith("First real") and blk.chapter_id == "ch-1"
    assert bs.sentence_id == blk.sentences[0].id


def test_foreword_preface_introduction_are_kept():
    for title in ["Foreword", "Preface", "Introduction", "Prologue", "Part One", "Chapter 1", "Vorwort", "Inleiding"]:
        doc = make_doc([("Cover", []), ("Title Page", ["A Book"]), (title, long_body()), ("Chapter 1", long_body())])
        bs = find_body_start(doc)
        assert bs and bs.chapter_id == "ch-2", title


def test_notes_and_prefaces_are_kept_as_start():
    for title in ["Author's Note", "Authors\u2019 Note", "Editor's Note", "Translator's Note", "Note to Readers",
                  "Notes to the Reader", "A Note on the Anniversary Edition", "Prelude"]:
        doc = make_doc([("Cover", []), ("Copyright Page", ["\u00a9 2020 All rights reserved."]), (title, prose(10)), ("Chapter 1", long_body())])
        bs = find_body_start(doc)
        assert bs and bs.chapter_id == "ch-2", title


def test_reference_front_matter_is_skipped():
    for title in ["Acknowledgments", "Acknowledgements", "Cast of Characters", "Characters", "Dramatis Personae",
                  "Principal Characters", "Who's Who", "Glossary", "Abbreviations", "Timeline", "Chronology", "Key Dates",
                  "Note on Names", "A Note on Spelling", "Sunni, Shia and transliteration of names", "Pronunciation Guide",
                  "List of Maps"]:
        doc = make_doc([("Cover", []), (title, prose(10)), ("Prologue", long_body())])
        bs = find_body_start(doc)
        assert bs and bs.chapter_id == "ch-2" and "ch-1" in bs.skipped_chapter_ids, title


def test_reference_titles_over_their_cap_are_content():
    doc = make_doc([("Cover", []), ("Acknowledgments", prose(200)), ("Prologue", long_body())])
    bs = find_body_start(doc)
    assert bs and bs.chapter_id == "ch-1"


def test_nothing_to_skip_returns_none():
    assert find_body_start(make_doc([("Chapter 1", long_body()), ("Chapter 2", long_body())])) is None
    assert find_body_start(make_doc([("Prologue", long_body())])) is None


def test_no_chapters_or_no_text_returns_none():
    assert find_body_start(DocumentText(title="x", page_count=0)) is None
    assert find_body_start(make_doc([("Cover", []), ("Title Page", [])])) is None


def test_unknown_prose_chapter_stops_the_scan():
    doc = make_doc([("Cover", []), ("Some Strange Title", prose(8)), ("Copyright", ["© 2020 All rights reserved."]), ("Chapter 1", long_body())])
    bs = find_body_start(doc)
    assert bs and bs.chapter_id == "ch-1" and bs.skipped_chapter_ids == ["ch-0"]


def test_overlong_packaging_titles_are_not_trusted():
    # a "Dedication" with 1500 words is mis-titled real content
    doc = make_doc([("Cover", []), ("Title Page", ["A Book"]), ("Dedication", prose(100)), ("Chapter 1", long_body())])
    bs = find_body_start(doc)
    assert bs and bs.chapter_id == "ch-2"


def test_front_matter_chapter_is_packaging_if_small():
    doc = make_doc([("Front matter", ["Praise for it", "A. Author", "All rights reserved"]), ("Contents", ["Chapter 1"]), ("Chapter 1", long_body())])
    bs = find_body_start(doc)
    assert bs and bs.chapter_id == "ch-2"


# ---- content signatures ----------------------------------------------------


def test_untitled_copyright_page_by_content():
    doc = make_doc([
        ("Cover", []),
        ("Imprint Details", ["Copyright © 2019 by A. Author", "All rights reserved. ISBN 978-0-00-000000-0", "Library of Congress Cataloging-in-Publication Data"]),
        ("Chapter 1", long_body()),
    ])
    bs = find_body_start(doc)
    assert bs and bs.chapter_id == "ch-2" and "content" in bs.reason


def test_untitled_contents_page_by_content():
    titles = ["The River", "The Mill", "The Flood", "The Bridge", "The Village"]
    doc = make_doc(
        [("Cover", []), ("Inside", [f"{i + 1}. {t}" for i, t in enumerate(titles)])]
        + [(t, long_body()) for t in titles]
    )
    bs = find_body_start(doc)
    assert bs and bs.chapter_id == "ch-2" and "ch-1" in bs.skipped_chapter_ids


def test_tiny_chapter_without_prose_is_packaging_but_real_prose_is_not():
    doc = make_doc([("Odd Page", ["a logo"]), ("Mystery", prose(2)), ("Chapter 1", long_body())])
    bs = find_body_start(doc)
    assert bs and bs.chapter_id == "ch-1"  # Mystery has real sentences: stop


# ---- caps and fail-safes ---------------------------------------------------


def test_cap_over_20_percent_returns_none():
    doc = make_doc([("Cover", prose(30)), ("Title Page", ["x"]), ("Chapter 1", prose(30))])
    # Cover has 50% of the words: do not skip it.
    assert find_body_start(doc) is None


def test_cover_with_modest_words_is_skipped_under_cap():
    doc = make_doc([("Cover", ["blurb blurb blurb"]), ("Chapter 1", long_body())])
    assert find_body_start(doc) is not None


def test_empty_part_marker_hops_to_next_chapter_with_text():
    doc = make_doc([("Cover", []), ("Part One", []), ("Chapter 1", long_body())])
    bs = find_body_start(doc)
    assert bs and bs.chapter_id == "ch-2" and "ch-1" in bs.skipped_chapter_ids


# ---- epub signals ----------------------------------------------------------


def _epub(tmp_path: Path, types: list[str | None], *, guide=(), nav_landmarks: str | None = None, authors=("Test Author",)) -> Path:
    docs = []
    for i, t in enumerate(types):
        attr = f' epub:type="{t}"' if t else ""
        docs.append(Doc(id=f"d{i}", file_name=f"f{i}.xhtml", body=f"<section{attr}><h1>H{i}</h1><p>{PROSE}</p></section>"))
    toc = [Toc(href=f"f{i}.xhtml", title=f"H{i}") for i in range(len(types))]
    extra = {}
    if nav_landmarks is not None:
        extra["EPUB/nav.xhtml"] = (
            '<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body>'
            '<nav epub:type="toc"><ol><li><a href="f0.xhtml">x</a></li></ol></nav>'
            f'<nav epub:type="landmarks"><ol>{nav_landmarks}</ol></nav></body></html>'
        )
    return write_epub(tmp_path / "b.epub", docs, toc=toc, guide=guide, extra_files=extra, authors=authors)


def test_epub_type_marks_unknown_titles_as_packaging(tmp_path):
    epub = _epub(tmp_path, ["titlepage", "copyright-page", "dedication", "chapter"])
    doc = make_doc([("Zorb", prose(3)), ("Blarg", prose(3)), ("Quux", prose(2)), ("Real Stuff", long_body())])
    # without the EPUB the first unknown prose chapter stops the scan
    assert find_body_start(doc) is None
    bs = find_body_start(doc, epub)
    assert bs and bs.chapter_id == "ch-3" and bs.skipped_chapter_ids == ["ch-0", "ch-1", "ch-2"]
    assert "epub:type" in bs.reason


def test_epub_reading_type_stops_even_with_weird_title(tmp_path):
    epub = _epub(tmp_path, ["cover", "preface", "chapter"])
    doc = make_doc([("Zorb", ["x"]), ("Blarg", prose(3)), ("Real Stuff", long_body())])
    bs = find_body_start(doc, epub)
    assert bs and bs.chapter_id == "ch-1"


def test_epub3_landmarks_bodymatter_is_an_upper_bound(tmp_path):
    lm = '<li><a epub:type="bodymatter" href="f2.xhtml">Start</a></li>'
    epub = _epub(tmp_path, [None, None, None], nav_landmarks=lm)
    # ch-1 "Odd" has only a short unknown snippet... which would be a weak
    # "tiny" skip; the landmark on ch-2 stops the scan there anyway.
    doc = make_doc([("Cover", []), ("Odd", ["short bit"]), ("Zzz", prose(10))])
    bs = find_body_start(doc, epub)
    assert bs and bs.chapter_id == "ch-2"
    assert "landmark bodymatter" in bs.reason


def test_landmark_pointing_at_a_dedication_is_distrusted(tmp_path):
    lm = '<li><a epub:type="bodymatter" href="f1.xhtml">Start</a></li>'
    epub = _epub(tmp_path, [None, None, None], nav_landmarks=lm)
    doc = make_doc([("Cover", []), ("Dedication", ["For X"]), ("Chapter 1", long_body())])
    bs = find_body_start(doc, epub)
    assert bs and bs.chapter_id == "ch-2"


def test_landmark_pointing_at_first_chapter_is_distrusted(tmp_path):
    lm = '<li><a epub:type="bodymatter" href="f0.xhtml">Start</a></li>'
    epub = _epub(tmp_path, [None, None, None], nav_landmarks=lm)
    doc = make_doc([("Cover", []), ("Title Page", ["A Book"]), ("Chapter 1", long_body())])
    bs = find_body_start(doc, epub)
    assert bs and bs.chapter_id == "ch-2"


def test_landmark_behind_30_percent_of_words_is_distrusted(tmp_path):
    lm = '<li><a epub:type="bodymatter" href="f2.xhtml">Start</a></li>'
    epub = _epub(tmp_path, [None, None, None], nav_landmarks=lm)
    # ch-1 is a big unknown-title chapter: scan must stop there, not at the landmark
    doc = make_doc([("Cover", []), ("Qwerty", prose(40)), ("Chapter 2", prose(10))])
    bs = find_body_start(doc, epub)
    assert bs and bs.chapter_id == "ch-1"


def test_epub2_guide_text_reference(tmp_path):
    epub = _epub(tmp_path, [None, None, None], guide=[("text", "f2.xhtml#a")])
    doc = make_doc([("Cover", []), ("Odd", ["short bit"]), ("Zzz", prose(10))])
    bs = find_body_start(doc, epub)
    assert bs and bs.chapter_id == "ch-2" and "guide text" in bs.reason


def test_bad_or_missing_source_degrades_gracefully(tmp_path):
    doc = make_doc([("Cover", []), ("Title Page", ["A Book"]), ("Chapter 1", long_body())])
    bad = tmp_path / "x.epub"
    bad.write_bytes(b"not a zip")
    for src in (None, bad, tmp_path / "missing.epub", tmp_path / "book.pdf"):
        bs = find_body_start(doc, src)
        assert bs and bs.chapter_id == "ch-2"


# ---- generic rescue / author rules ------------------------------------------


def test_over_cap_dedication_with_reading_heading_inside_starts_at_the_heading():
    doc = make_doc([
        ("Cover", []),
        ("Dedication", ["For Jennifer", "Is not the pastness of the past the more profound? A. WRITER", "Preface & Acknowledgements"] + prose(100)),
        ("Introduction", long_body()),
    ])
    bs = find_body_start(doc)
    assert bs is not None
    assert bs.chapter_id == "ch-1" and bs.block_id == doc.chapters[1].block_ids[2]
    assert bs.sentence_id == f"{bs.block_id}:s0"
    assert bs.skipped_chapter_ids == ["ch-0"]


def test_over_cap_dedication_without_heading_keeps_failsafe():
    doc = make_doc([("Cover", []), ("Dedication", ["For Jennifer", "More words here"] + prose(100)), ("Introduction", long_body())])
    bs = find_body_start(doc)
    assert bs and bs.chapter_id == "ch-1" and bs.block_id == doc.chapters[1].block_ids[0]


def test_heading_too_far_into_over_cap_chapter_is_not_used():
    doc = make_doc([("Cover", []), ("Dedication", prose(30) + ["Preface"] + prose(100)), ("Introduction", long_body())])
    bs = find_body_start(doc)
    assert bs and bs.block_id == doc.chapters[1].block_ids[0]


def _toc_book(garbage: bool = True, with_prose: bool = True):
    lines = [f"Chapter number {n}: Some Title {n}  {n * 10}" for n in range(1, 14)]
    blocks = ["Contents"] + lines + ["Tell her we done the best we could,", "but the cards were against us.", "-J.D. MOORE, JUNE 9, 1917"]
    if garbage:
        blocks += ["CROSS SECTION OF SHAFTS", "Rwwibtefaninptooe", "$", "To High Or\u00a9 Mine", "/ // Door otTjtQTlty open but \u25a0' Posed, \"\u00abfa\u00abWr-^ ? cloeod",
                   "Fresh ew forced through ttinch canve L \u2014 < (H ly fan on 3d00 steflon"]
    blocks += ['"There Is a Sign"', "There is a sign that appears to point persistently to a terrible explosion.", "-HOROSCOPE PRINTED IN THE STANDARD, JUNE 5, 1917"]
    if with_prose:
        blocks += prose(200)
    else:
        blocks += [f"Heading {i}" for i in range(2500)]
    return make_doc([("Front Cover", []), ("Table of Contents", blocks), ("Chapter Two", long_body())])


def test_oversized_contents_chapter_starts_at_title_before_first_prose_run():
    doc = _toc_book()
    bs = find_body_start(doc)
    assert bs is not None and bs.chapter_id == "ch-1"
    blk = next(b for b in doc.blocks if b.id == bs.block_id)
    assert blk.text == '"There Is a Sign"'


def test_oversized_contents_chapter_without_prose_keeps_failsafe():
    doc = _toc_book(with_prose=False)
    bs = find_body_start(doc)
    assert bs and bs.chapter_id == "ch-1" and bs.block_id == doc.chapters[1].block_ids[0]


def test_from_the_pages_of_is_packaging_without_epub():
    doc = make_doc([("Cover", []), ("FROM THE PAGES OF THE HISTORY", prose(8)), ("Introduction", long_body())])
    bs = find_body_start(doc)
    assert bs and bs.chapter_id == "ch-2" and "ch-1" in bs.skipped_chapter_ids


def test_author_name_chapter_and_world_of_chapter_are_packaging(tmp_path):
    epub = _epub(tmp_path, [None] * 5, authors=("Thucydides",))
    doc = make_doc([
        ("Cover", []), ("THUCYDIDES", prose(5)), ("THE WORLD OF THUCYDIDES AND THE HISTORY OF THE WAR", prose(8)),
        ("Introduction", long_body()), ("Chapter 1", long_body()),
    ])
    bs = find_body_start(doc, epub)
    assert bs and bs.chapter_id == "ch-3" and bs.skipped_chapter_ids == ["ch-0", "ch-1", "ch-2"]
    # no source -> no author name -> the bio is unknown prose and stops the scan
    bs2 = find_body_start(doc)
    assert bs2 and bs2.chapter_id == "ch-1"


def test_author_name_rule_does_not_hit_real_chapters(tmp_path):
    epub = _epub(tmp_path, [None] * 4, authors=("Thucydides",))
    doc = make_doc([("Cover", []), ("Thucydides and the Plague", prose(20)), ("Introduction", long_body()), ("Chapter 1", long_body())])
    bs = find_body_start(doc, epub)
    assert bs and bs.chapter_id == "ch-1"
    # over its cap, an author-named chapter is real content
    doc2 = make_doc([("Cover", []), ("THUCYDIDES", prose(80)), ("Introduction", long_body()), ("Chapter 1", long_body())])
    bs2 = find_body_start(doc2, epub)
    assert bs2 and bs2.chapter_id == "ch-1"


# ---- Chinese and Japanese --------------------------------------------------


def test_chapters_without_spaces_are_not_empty():
    # Counted by spaces, 13 paragraphs are 13 words: a chapter with nothing in it.
    body = ["親譲りの無鉄砲で小供の時から損ばかりしている。小学校に居る時分学校の二階から飛び降りて一週間ほど腰を抜かした事がある。"] * 13
    assert find_body_start(make_doc([("一", body), ("二", body), ("三", body * 3)])) is None
    assert find_body_start(make_doc([("鉄砲", body), ("赤シャツ", body), ("山嵐", body * 3)])) is None


def test_skips_chinese_and_japanese_packaging():
    body = ["話表美猴王得了姓名，怡然踴躍，對菩提前作禮啟謝。那祖師即命大眾引孫悟空出二門外。"] * 40
    for first in ("封面", "目錄", "目 次", "版权信息", "奥付"):
        bs = find_body_start(make_doc([(first, ["第一回", "第二回"]), ("第一回 靈根育孕", body), ("第二回", body)]))
        assert bs and bs.chapter_id == "ch-1", first
    for title in ("序", "自序", "はじめに", "第三章", "十二", "楔子"):
        assert is_reading_title(title), title
    for title in ("目次", "序盤の海", "一人の男"):
        assert not is_reading_title(title), title
