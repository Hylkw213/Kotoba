"""Plain text, Markdown and Word files (#89)."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from textpipe.ebook import check_file
from textpipe.metadata import read_metadata
from textpipe.pipeline import run
from textpipe.text_reader import decode_text
from textpipe.types import PipelineOptions

from .docx_builder import note_ref, p, r, report, write_docx


def read(tmp_path, text: str | bytes, name: str = "book.txt", **options):
    path = tmp_path / name
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    return run(path, PipelineOptions(fallback_title="File name", **options))


def chapters(doc) -> list[tuple[int, str]]:
    return [(c.level, c.title) for c in doc.chapters]


def blocks(doc, *kinds: str) -> list[str]:
    return [b.text for b in doc.blocks if not kinds or b.kind in kinds]


def emphasis(doc) -> list[str]:
    return [b.text[e.start : e.end] for b in doc.blocks for e in b.emphasis]


# -- plain text ---------------------------------------------------------------

PROSE = """Alice was beginning to get very tired of sitting by her sister on the
bank, and of having nothing to do: once or twice she had peeped into
the book her sister was reading, but it had no pictures or waistcoat-
pockets in it.

So she was _considering_ in her own mind (as well as she could, for the
hot day made her feel very sleepy and stupid), whether the pleasure of
making a daisy-chain would be worth the trouble.
"""


def test_wrapped_lines_become_paragraphs(tmp_path):
    doc, chunks = read(tmp_path, PROSE.replace("\n", "\r\n"))
    texts = blocks(doc)
    assert len(texts) == 2
    assert "on the bank, and" in texts[0] and "waistcoat-pockets" in texts[0]
    assert emphasis(doc) == ["considering"]
    assert doc.title == "File name"
    assert chunks


def test_lines_that_were_not_cut_off_stay_apart(tmp_path):
    doc, _ = read(tmp_path, "Buy milk\nCall the doctor about Tuesday\nTea\nWater the plants in the garden\n")
    assert len(blocks(doc)) == 4
    long = "This is a paragraph on one very long line. " * 8
    doc, _ = read(tmp_path, f"{long}\n{long}\nShort.\n{long}\n")
    assert len(blocks(doc)) == 4


def test_gutenberg_file(tmp_path):
    text = f"""The Project Gutenberg eBook of Alice

This eBook is for the use of anyone anywhere.

Title: Alice's Adventures
        in Wonderland

Author: Lewis Carroll

*** START OF THE PROJECT GUTENBERG EBOOK ALICE ***

[Illustration]

Contents

 CHAPTER I.     Down the Rabbit-Hole
 CHAPTER II.    The Pool of Tears


CHAPTER I.
Down the Rabbit-Hole


{PROSE}
      *      *      *

CHAPTER II.
The Pool of Tears


{PROSE}

*** END OF THE PROJECT GUTENBERG EBOOK ALICE ***

Updated editions will replace the previous one.
"""
    doc, _ = read(tmp_path, text)
    assert doc.title == "Alice's Adventures in Wonderland"
    assert [t for _, t in chapters(doc)][1:] == [
        "Contents", "CHAPTER I. Down the Rabbit-Hole", "CHAPTER II. The Pool of Tears", "Project Gutenberg License",
    ]
    assert "Updated editions will replace the previous one." in blocks(doc, "metadata")
    assert not any("*" in t or "Illustration" in t for t in blocks(doc, "text"))
    assert read_metadata(tmp_path / "book.txt")["author"] == "Lewis Carroll"


@pytest.mark.parametrize(
    "heading, title",
    [
        ("Chapter 1\n\nThe Beginning", "Chapter 1 The Beginning"),
        ("CHAPTER ONE: The Beginning", "CHAPTER ONE: The Beginning"),
        ("Hoofdstuk 3", "Hoofdstuk 3"),
        ("第三章 始まり", "第三章 始まり"),
        ("第三章\n始まり", "第三章 始まり"),
        ("CHAPTER I.\nThe Arrival in Dublin.", "CHAPTER I. The Arrival in Dublin."),
        ("CHAPTER I.\nIn which the hero leaves\nhis home.", "CHAPTER I. In which the hero leaves his home."),
        ("CHAPTER I: Of the country and\nthe people.", "CHAPTER I: Of the country and the people."),
        ("The Beginning\n=============", "The Beginning"),
        ("Prologue", "Prologue"),
    ],
)
def test_headings(tmp_path, heading, title):
    doc, _ = read(tmp_path, f"{heading}\n\n\n{PROSE}")
    assert [t for _, t in chapters(doc)] == [title]


@pytest.mark.parametrize(
    "title, sentences",
    [
        ("Chapter 1", "\nHe ran.\nShe followed him."),
        ("Chapter 1", "\n“Where is she?”"),
        ("Chapter 1: The House", "\nHe ran."),
        ("第一章", "\n\n2024年の春、彼は東京へ行った。"),
        ("第二章", "\n　　下雨了。\n　　他回家了。"),
    ],
)
def test_the_first_sentences_are_not_part_of_the_heading(tmp_path, title, sentences):
    doc, _ = read(tmp_path, f"{title}{sentences}\n\n{PROSE}")
    assert [t for _, t in chapters(doc)] == [title]
    assert "".join("".join(blocks(doc, "text")).split()).startswith("".join(sentences.split()))


@pytest.mark.parametrize("between", ["\n", "\n\n"])
@pytest.mark.parametrize("heading", ["Chapter {}: The Door", "Chapter {}"])
@pytest.mark.parametrize("wrapped", [True, False])
def test_chapters_with_the_text_directly_below(tmp_path, between, heading, wrapped):
    """Without a blank line below it, "Chapter 1: The Door" was a paragraph."""
    prose = PROSE.replace("\n\n", "\n").strip() if wrapped else "He opened the door.\n“Who is there?”\n" + "Nobody came. " * 12
    headings = [heading.format(n) for n in range(1, 5)]
    doc, _ = read(tmp_path, between.join(f"{h}\n{prose}" for h in headings))
    assert [t for _, t in chapters(doc)] == headings
    assert len("".join(blocks(doc, "text"))) > 4 * 150


def test_two_short_sentences_below_a_chapters_title(tmp_path):
    doc, _ = read(tmp_path, f"Chapter 1\n\n{PROSE}\nChapter 2: The Door\nHe opened it.\nIt creaked.\n\n{PROSE}")
    assert [t for _, t in chapters(doc)] == ["Chapter 1", "Chapter 2: The Door"]


@pytest.mark.parametrize(
    "text",
    [
        # a list of chapters, with a line about each
        "Chapter 1: The Door\nA door is opened.\nChapter 2: The Hall\nIt is dark there.\nChapter 3: The End\nThey go home.",
        "Chapter 1: The Door\nChapter 2: The Hall\nChapter 3: The End",
        # a line of a paragraph
        PROSE.strip() + "\nIt was all in the book that she had brought along, and she found it in\nChapter 3. The Queen of Hearts had\nnever heard of it. " + PROSE,
    ],
)
def test_lines_that_only_name_a_chapter_are_no_headings(tmp_path, text):
    doc, _ = read(tmp_path, f"{PROSE}\n{text}\n\n{PROSE}")
    assert chapters(doc) == [(1, "File name")]


def test_parts_are_above_chapters(tmp_path):
    doc, _ = read(tmp_path, f"PART ONE\n\nCHAPTER 1\n\n{PROSE}\n\nCHAPTER 2\n\n{PROSE}\n\nPART TWO\n\nCHAPTER 3\n\n{PROSE}")
    assert chapters(doc) == [(2, "PART ONE"), (3, "CHAPTER 1"), (3, "CHAPTER 2"), (2, "PART TWO"), (3, "CHAPTER 3")]


def test_sentences_are_not_headings(tmp_path):
    for line in ("Part two of the plan was ready.", "Chapter 3 was the one that she had liked most of all.", "STOP!"):
        doc, _ = read(tmp_path, f"{PROSE}\n\n\n{line}\n\n\n{PROSE}")
        assert chapters(doc) == [(1, "File name")], line


def test_lists_and_names_with_underscores(tmp_path):
    doc, _ = read(tmp_path, "- use the file_name_here option\n- second\n")
    assert blocks(doc, "list-item") == ["use the file_name_here option", "second"]


@pytest.mark.parametrize(
    "text, encoding",
    [
        ("Café “quoted” – één.", "cp1252"),
        ("Café “quoted” – één.", "utf-8-sig"),
        ("Café “quoted” – één.", "utf-16"),
        ("吾輩は猫である。名前はまだ無い。どこで生れたかとんと見当がつかぬ。", "cp932"),
        ("吾輩は猫である。名前はまだ無い。どこで生れたかとんと見当がつかぬ。", "euc_jp"),
    ],
)
def test_encodings(tmp_path, text, encoding):
    doc, _ = read(tmp_path, text.encode(encoding))
    assert " ".join(blocks(doc)) == text


def test_binary_file_is_refused(tmp_path):
    buffer = io.BytesIO()
    Image.effect_noise((64, 64), 90).save(buffer, "PNG")
    with pytest.raises(ValueError, match="isn't a text file"):
        read(tmp_path, buffer.getvalue())
    with pytest.raises(ValueError, match="isn't a text file"):
        check_file(tmp_path / "book.txt")


# -- Markdown -----------------------------------------------------------------

MARKDOWN = """---
author: "Some One"
tags: [a, b]
---
# The guide

Read the [manual](https://example.org/x) *first*.[^1]

## Install

1. Get it
   - from the site

   ```sh
   inside --a-list
   ```
2. [x] Run it

```python
def f(x):
    return x  # SILENT
```

### On Linux

| Distro | Package |
|--------|---------|
| Arch   | kotoba  |

![a picture](x.png) Use `make` <script>alert(1)</script>

## Use

Done.

[^1]: Short.
"""


def test_markdown(tmp_path):
    doc, chunks = read(tmp_path, MARKDOWN, "guide.md")
    assert doc.title == "The guide"
    assert chapters(doc) == [(1, "The guide"), (2, "Install"), (3, "On Linux"), (2, "Use")]
    assert blocks(doc, "text") == ["Read the manual first.", "Use make", "Done."]
    assert blocks(doc, "list-item") == ["Get it", "from the site", "Run it"]
    assert blocks(doc, "footnote") == ["Short."]
    assert len(blocks(doc, "table")) == 1
    assert emphasis(doc) == ["first"]
    assert read_metadata(tmp_path / "guide.md")["author"] == "Some One"

    # Code is shown as it was written, and never read.
    assert blocks(doc, "code") == ["inside --a-list", "def f(x):\n    return x  # SILENT"]
    assert all(not b.sentences and b.skippable for b in doc.blocks if b.kind == "code")
    assert not any("SILENT" in c.text or "--a-list" in c.text for c in chunks)
    text = "\n\n".join(b.text for b in doc.blocks)
    assert all(text[b.char_start : b.char_end] == b.text for b in doc.blocks)


@pytest.mark.parametrize(
    ("front", "title", "author"),
    [
        ("title: Dune: a novel\nauthor: 'Smith, Anna'", "Dune: a novel", "Smith, Anna"),
        ("title: >\n  Long\n  title: part 1\nauthor:\n  - Anna\n  - \"Ben\"", "Long title: part 1", "Anna, Ben"),
        ("title: |-\n  Long\n\n  title\nauthor: [Anna, Ben]\ntags:\n- a", "Long title", "Anna, Ben"),
        ("title: Long\n  title\nauthor:\n- name: Anna\n  email: a@b.c\n- name: Ben", "Long title", "Anna, Ben"),
        ("title:\nauthor:\ndate: 2020", "A heading", None),
    ],
)
def test_front_matter(tmp_path, front, title, author):
    """A title on the lines below was ">"."""
    doc, _ = read(tmp_path, f"---\n{front}\n---\n\n# A heading\n\nSome words are here.\n", "a.md")
    assert doc.title == title
    assert read_metadata(tmp_path / "a.md")["author"] == author


def test_markdown_without_headings(tmp_path):
    doc, _ = read(tmp_path, "Just a note.\nStill the same paragraph.\n", "note.markdown")
    assert chapters(doc) == [(1, "File name")]
    assert blocks(doc) == ["Just a note. Still the same paragraph."]


def test_empty_files(tmp_path):
    for name in ("a.txt", "a.md"):
        assert read(tmp_path, "\n \n", name)[1] == []


# -- Word ---------------------------------------------------------------------


def test_word_document(tmp_path):
    path = report(tmp_path / "report.docx")
    doc, chunks = run(path)
    assert doc.title == "Yearly report"
    assert read_metadata(path)["author"] == "A. Writer"
    assert chapters(doc) == [(1, "Costs"), (2, "Details"), (1, "Income")]
    assert [(b.kind, b.text) for b in doc.blocks if b.kind not in ("title", "section-header", "table")] == [
        ("text", "Tea is very cheap."),
        ("footnote", "In the shop on the corner."),
        ("caption", "Table 1: prices"),
        ("text", "We paid five euros."),
        ("text", "There was none this year."),
        ("footnote", "The year before was better."),
    ]
    assert "Tea" in blocks(doc, "table")[0]
    assert emphasis(doc) == ["very"]


def test_word_skip_switches(tmp_path):
    path = report(tmp_path / "report.docx")

    def spoken(skip: bool) -> str:
        options = PipelineOptions(skip_captions=skip, skip_footnotes=skip, skip_tables=skip)
        return " ".join(c.text for c in run(path, options)[1])

    for text in ("In the shop on the corner.", "Table 1: prices", "Price"):
        assert text in spoken(False)
        assert text not in spoken(True)
    assert "We paid five euros." in spoken(True)


def test_word_odds_and_ends(tmp_path):
    picture = io.BytesIO()
    Image.new("RGB", (200, 200), "red").save(picture, "PNG")
    body = (
        p("My book", style="Titel")
        + p(r("secret", "<w:vanish/>"), "a", "<w:r><w:tab/></w:r>", "b", r("c", '<w:rStyle w:val="Nadruk"/>'))
        + p(r("not bold", '<w:b w:val="0"/>'))
        + p("item", props='<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>')
        + f"<w:tbl><w:tr><w:tc>{p('One cell')}{p('is a frame')}</w:tc></w:tr></w:tbl>"
        + p(
            '<w:r><w:drawing><wp:docPr descr="A red square"/><a:blip r:embed="img"/></w:drawing></w:r>',
            "<w:r><mc:AlternateContent>"
            f"<mc:Choice><w:drawing><w:txbxContent>{p('In a box')}</w:txbxContent></w:drawing></mc:Choice>"
            f"<mc:Fallback><w:pict><w:txbxContent>{p('In a box')}</w:txbxContent></w:pict></mc:Fallback>"
            "</mc:AlternateContent></w:r>",
        )
        + p("loop", note_ref(1))
    )
    path = write_docx(tmp_path / "b.docx", body, footnotes={1: "note"}, title="Document1", image=picture.getvalue())
    doc, _ = run(path, assets_dir=tmp_path / "assets")
    assert doc.title == "My book"
    assert blocks(doc, "text") == ["a bc", "not bold", "One cell", "is a frame", "In a box", "loop"]
    assert blocks(doc, "list-item") == ["item"]
    assert emphasis(doc) == ["c"]
    images = [b for b in doc.blocks if b.kind == "image"]
    assert [i.alt for i in images] == ["A red square"]


def test_strict_open_xml(tmp_path):
    path = write_docx(tmp_path / "s.docx", p("Hi there.", style="Kop1"), namespace="http://purl.oclc.org/ooxml/w/main")
    assert chapters(run(path)[0]) == [(1, "Hi there.")]


def test_word_files_that_cannot_be_read(tmp_path):
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600)
    path = tmp_path / "x.docx"
    for data, message in (
        (ole, r"old Word document \(.doc\)"),
        (ole + "EncryptedPackage".encode("utf-16-le"), "password"),
        (b"plain", "not a valid Word document"),
    ):
        path.write_bytes(data)
        for read_it in (check_file, run):
            with pytest.raises(ValueError, match=message):
                read_it(path)


def test_damaged_zip_header_is_refused(tmp_path):
    path = report(tmp_path / "x.docx")
    data = bytearray(path.read_bytes())
    data[data.index(b"PK\x01\x02") + 6] = 200  # "needs zip version 20.0"
    path.write_bytes(data)
    for read_it in (check_file, run):
        with pytest.raises(ValueError, match="not a valid Word document"):
            read_it(path)


# -- Chinese and Japanese ------------------------------------------------------

CHINESE = "話表美猴王得了姓名，怡然踴躍，對菩提前作禮啟謝。那祖師即命大眾引孫悟空\n出二門外，教他灑掃應對、進退周旋之節。"


@pytest.mark.parametrize(
    ("encoding", "text"),
    [
        ("cp1251", "Все счастливые семьи похожи друг на друга. Он не знал, что делать."),
        ("koi8_r", "Все счастливые семьи похожи друг на друга. Он не знал, что делать."),
        ("cp866", "Глава первая\n\nВсе счастливые семьи похожи друг на друга. Он не знал, что делать."),
        ("cp1253", "Καλημέρα σας. Πού πάτε; Στο σπίτι μου, είπε."),
        ("cp1253", "«Άνοιξε την πόρτα», είπε η Άννα – και δεν ήρθε κανείς απ’ το σπίτι."),
        ("iso8859_7", "Άνοιξε την πόρτα, είπε η Άννα, και δεν ήρθε κανείς από το σπίτι."),
        ("iso8859_7", "Δεν ήρθε κανείς απ’ το σπίτι. ‘Πού πάτε;’ είπε."),
        ("cp1255", "שלום עולם. מה שלומך היום? אני בסדר גמור."),
        ("cp1256", "كان يا ما كان، في قديم الزمان، ملك عظيم."),
        ("cp874", "สวัสดีครับ วันนี้อากาศดีมาก"),
        ("cp949", "안녕하세요. 오늘은 날씨가 좋습니다. 그는 집으로 돌아갔다."),
        ("cp1250", "Było już późno, gdy się obudził. Nie wiedział, że żona wyszła; książka leżała na stole."),
        ("iso8859_2", "Było już późno, gdy się obudził. Nie wiedział, że żona wyszła; książka leżała na stole."),
        ("cp1250", "Egy reggel szörnyű féreggé változva találta magát ágyában. Ő azt mondta, hogy győztek."),
        ("cp1254", "Işık söndü ve çocuklar uyudu. Şimdi her şey sessizdi, ağaçlar bile."),
        ("cp1257", "Vieną rytą pabudęs iš neramių sapnų, jis pamatė, kad lovoje pavirto į šlykštų vabalą."),
        # Windows-1252 still, each with something that others have too
        ("cp1252", "Það var einu sinni kóngur og þau áttu dóttur; hún hét Mjallhvít og var góð, ýmist æðislega."),
        ("cp1252", "It cost £5, then ½ of it at 20° in 3 m³. Søren and Zoë said “no”—in the façade’s señor Müller."),
        ("cp1252", "Això passà després: què és allò? Ningú no ho sabia, però demà ningú no menjarà raïm."),
        ("cp1252", "Hy het gesê dat sy môre sal kom; die reën val oor die hele wêreld. Dié boek is hoër."),
        ("cp1252", "Não há razão para ações tão cruéis, disse o avô à mãe. ¿Dónde está el niño?"),
    ],
)
def test_encodings_from_before_unicode(text, encoding):
    """They were read as Windows-1252, which makes "Ãëàâà" of "Глава"."""
    assert decode_text(text.encode(encoding)) == text


@pytest.mark.parametrize("encoding", ["utf-8", "big5", "gb18030"])
def test_a_chinese_file(tmp_path, encoding):
    text = "\n\n".join(f"第{n}回  悟徹菩提真妙理\n\n{CHINESE}" for n in "一二三")
    doc, _ = read(tmp_path, text.encode(encoding))
    assert [t for _, t in chapters(doc)] == [f"第{n}回 悟徹菩提真妙理" for n in "一二三"]
    assert blocks(doc, "text")[0] == CHINESE.replace("\n", "")
    assert doc.language == "zh"


def test_simplified_chinese_in_gbk(tmp_path):
    doc, _ = read(tmp_path, "他们说这个地方的天气很好，我也想去看看。".encode("gbk"))
    assert blocks(doc) == ["他们说这个地方的天气很好，我也想去看看。"]


def test_korean_lines_keep_their_spaces(tmp_path):
    line = "나는 어제 친구와 함께 도서관에 가서 오래된 책을 많이 읽었다"
    doc, _ = read(tmp_path, f"{line}\n{line}\n{line}")
    assert blocks(doc) == [f"{line} {line} {line}"]


AOZORA = """坊っちゃん
夏目漱石

-------------------------------------------------------
【テキスト中に現れる記号について】

《》：ルビ
（例）坊《ぼ》っちゃん
-------------------------------------------------------

［＃５字下げ］一［＃「一」は中見出し］

　親譲《おやゆず》りの無鉄砲で、ある日の夕方｜折戸《おりど》の蔭にいた。
　おくれんかな［＃「おくれんかな」に傍点］と※［＃「口＋它」、第3水準1-14-88］が※［＃「言＋墟のつくり」、U+8B43、10-1］。
［＃改ページ］
［＃５字下げ］二［＃「二」は中見出し］

　二つ目。

底本：「夏目漱石全集」筑摩書房
入力：だれか
"""


@pytest.mark.parametrize("encoding", ["cp932", "utf-8"])
def test_an_aozora_file(tmp_path, encoding):
    doc, _ = read(tmp_path, AOZORA.encode(encoding))
    assert doc.title == "坊っちゃん" and doc.language == "ja"
    assert read_metadata(tmp_path / "book.txt")["author"] == "夏目漱石"
    assert [t for _, t in chapters(doc)] == ["一", "二"]
    text = blocks(doc, "text")
    assert text[0] == "親譲りの無鉄砲で、ある日の夕方折戸の蔭にいた。"
    assert text[1].startswith("おくれんかなと") and "譃" in text[1] and not set("［※《｜〓") & set(text[1])
    assert text[2] == "二つ目。" and not any("底本" in t for t in text)


def test_a_page_break_in_a_markdown_paragraph(tmp_path):
    """Text converted from a PDF has one at the start of a page (#360)."""
    path = tmp_path / "a.md"
    path.write_text("It was a dark night.\n\fChapter two begins here.\n", encoding="utf-8")
    document, _ = run(path)
    assert [b.text for b in document.blocks] == ["It was a dark night.", "Chapter two begins here."]
