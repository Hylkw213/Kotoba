"""`app/services/koreader_sidecar.py` (KOReader `.sdr/metadata.<ext>.lua`
import) and `app/services/reading_progress.py`, plus the library-sync /
extraction / position-write paths that keep `documents.reading_progress`
in step.

The xpointer resolution test runs the real textpipe pipeline over a small
three-chapter EPUB so the spine-index -> `Block.page` mapping is exercised
for real, not against a hand-written text.json. The API-level tests use
the same fake extraction as `test_library.py` plus a percent-only sidecar,
which only needs `text.json` blocks (no EPUB parse).
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import zipfile
from pathlib import Path

import pytest

from app.services import documents as documents_service
from app.services import koreader_sidecar as ks
from app.services import reading_progress
from tests.dbwrite import write

# ---- Lua parser ------------------------------------------------------------

SAMPLE_LUA = r'''-- /mnt/us/books/Some Book.sdr/metadata.epub.lua
return {
    ["annotations"] = {
        [1] = {
            ["chapter"] = "CHAPTER ONE \"Quoted\" title",
            ["datetime"] = "2025-12-14 11:12:12",
            ["page"] = "/body/DocFragment[46]/body/p[32]/text().289",
            ["text"] = "line one\
line two \65\66",
        },
    },
    ["copt_h_page_margins"] = {
        [1] = 10,
        [2] = 10,
    },
    ["doc_props"] = {
        ["authors"] = "Someone",
        ["title"] = "Some Book",
    },
    ["handmade_toc_enabled"] = false,
    ["highlight"] = {},
    ["last_xpointer"] = "/body/DocFragment[52]/body/p[28]/text().585",
    ["percent_finished"] = 0.31396287328491,
    ["doc_pages"] = 268,
    ["stats"] = {
        ["highlights"] = 0,
        ["md5"] = "abc",
    },
    ["tiny"] = 1e-05,
    ["neg"] = -3,
}
'''


def test_parse_lua_sample():
    data = ks.parse_lua(SAMPLE_LUA)
    assert data["last_xpointer"] == "/body/DocFragment[52]/body/p[28]/text().585"
    assert data["percent_finished"] == pytest.approx(0.31396287328491)
    assert data["doc_pages"] == 268
    assert data["handmade_toc_enabled"] is False
    assert data["highlight"] == {}
    assert data["copt_h_page_margins"] == [10, 10]
    assert data["tiny"] == pytest.approx(1e-05)
    assert data["neg"] == -3
    ann = data["annotations"]
    assert isinstance(ann, list) and len(ann) == 1
    assert ann[0]["chapter"] == 'CHAPTER ONE "Quoted" title'
    assert ann[0]["text"] == "line one\nline two AB"


def test_parse_lua_rejects_garbage():
    with pytest.raises(ks.LuaParseError):
        ks.parse_lua("return { ['a'] = ")
    with pytest.raises(ks.LuaParseError):
        ks.parse_lua("return os.execute('rm -rf /')")


def test_read_sidecar_real_shape(tmp_path):
    p = tmp_path / "metadata.epub.lua"
    p.write_text(SAMPLE_LUA, encoding="utf-8")
    pos = ks.read_sidecar(p)
    assert pos is not None
    assert pos.last_xpointer == "/body/DocFragment[52]/body/p[28]/text().585"
    assert pos.percent_finished == pytest.approx(0.31396287328491)
    assert pos.mtime == p.stat().st_mtime


def test_read_sidecar_without_position(tmp_path):
    p = tmp_path / "metadata.epub.lua"
    p.write_text('return {\n    ["doc_props"] = { ["title"] = "x" },\n}\n', encoding="utf-8")
    pos = ks.read_sidecar(p)
    assert pos is not None
    assert pos.last_xpointer is None and pos.percent_finished is None


# ---- sidecar discovery -----------------------------------------------------


def test_find_sidecar_exact_and_fallback(tmp_path):
    book = tmp_path / "Book.epub"
    book.write_bytes(b"")
    assert ks.find_sidecar(book) is None
    sdr = tmp_path / "Book.sdr"
    sdr.mkdir()
    assert ks.find_sidecar(book) is None
    azw = sdr / "metadata.azw.lua"
    azw.write_text("return {}")
    # No exact-extension match -> any metadata.*.lua in the folder.
    assert ks.find_sidecar(book) == azw
    exact = sdr / "metadata.epub.lua"
    exact.write_text("return {}")
    assert ks.find_sidecar(book) == exact


# ---- xpointer grammar ------------------------------------------------------


@pytest.mark.parametrize(
    "xp, fragment, steps, offset",
    [
        ("/body/DocFragment[52]/body/p[28]/text().585", 52, [("p", 28), ("text()", 1)], 585),
        ("/body/DocFragment[39]/body/p[4]/text()[1].0", 39, [("p", 4), ("text()", 1)], 0),
        ("/body/DocFragment[8]/body/div[5]/span/text()[2].785", 8, [("div", 5), ("span", 1), ("text()", 2)], 785),
        ("/body/DocFragment[1]/body/div/svg.0", 1, [("div", 1), ("svg", 1)], 0),
        ("/body/DocFragment[16]/body/a", 16, [("a", 1)], 0),
        ("/body/DocFragment[5]/body/text().4029", 5, [("text()", 1)], 4029),
    ],
)
def test_parse_xpointer(xp, fragment, steps, offset):
    parsed = ks._parse_xpointer(xp)
    assert parsed is not None
    assert parsed.fragment == fragment
    assert parsed.steps == steps
    assert parsed.offset == offset


def test_parse_xpointer_without_docfragment_is_unresolvable():
    # A mobi/azw sidecar -- crengine's DOM for those has no DocFragment.
    assert ks._parse_xpointer("/html/body/body/p[1934]/a/font/font/text().0") is None
    assert ks._parse_xpointer("") is None


# ---- resolution against a real extraction --------------------------------

CHAPTERS = {
    "ch1": (
        "Chapter One",
        [
            "The first chapter opens quietly in a small town by the sea. Nobody expected the storm that came that night.",
            "By morning the harbour was empty. The fishermen stood in silence along the pier, counting boats.",
        ],
    ),
    "ch2": (
        "Chapter Two",
        [
            "Years later the town had changed. New houses climbed the hill and the old pier was gone.",
            "Only the lighthouse remained, painted white every spring by the keeper's daughter. She never missed a year.",
            "This is the sentence KOReader stopped on. It has a distinctive phrase nobody else uses: marmalade telescope.",
        ],
    ),
    "ch3": (
        "Chapter Three",
        [
            "The last chapter is short. It ends where it began, by the sea.",
        ],
    ),
}


def _build_epub(*, nav_in_spine: bool) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
            "</rootfiles></container>",
        )
        manifest = "".join(
            f'<item id="{cid}" href="{cid}.xhtml" media-type="application/xhtml+xml"/>' for cid in CHAPTERS
        )
        manifest += '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        spine = ('<itemref idref="nav"/>' if nav_in_spine else "") + "".join(
            f'<itemref idref="{cid}"/>' for cid in CHAPTERS
        )
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Sidecar Book</dc:title>'
            "<dc:identifier id=\"bookid\">urn:uuid:1</dc:identifier><dc:language>en</dc:language></metadata>"
            f"<manifest>{manifest}</manifest><spine>{spine}</spine></package>",
        )
        zf.writestr(
            "OEBPS/nav.xhtml",
            '<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml" '
            'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>nav</title></head><body>'
            '<nav epub:type="toc"><ol>'
            + "".join(f'<li><a href="{cid}.xhtml">{title}</a></li>' for cid, (title, _) in CHAPTERS.items())
            + "</ol></nav></body></html>",
        )
        for cid, (title, paras) in CHAPTERS.items():
            body = f"<h1>{title}</h1>" + "".join(f"<p>{p}</p>" for p in paras)
            zf.writestr(
                f"OEBPS/{cid}.xhtml",
                '<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                f"<head><title>{title}</title></head><body>{body}</body></html>",
            )
    return buf.getvalue()


def _extract_into(doc_dir: Path, epub_bytes: bytes) -> tuple[dict, list]:
    from textpipe import pipeline
    from textpipe.types import PipelineOptions

    from app.services import audio_rematch
    from app.services.extraction import _write_new_outputs

    doc_dir.mkdir(parents=True, exist_ok=True)
    (doc_dir / "source.epub").write_bytes(epub_bytes)
    doc, chunks = pipeline.run(doc_dir / "source.epub", PipelineOptions())
    _write_new_outputs(doc, chunks, doc_dir)
    audio_rematch.install(doc_dir)
    return json.loads((doc_dir / "text.json").read_text()), json.loads((doc_dir / "chunks.json").read_text())


def _sentence_text(text: dict, sentence_id: str) -> str:
    block = next(b for b in text["blocks"] if b["id"] == sentence_id.split(":")[0])
    s = next(s for s in block["sentences"] if s["id"] == sentence_id)
    return block["text"][s["char_start"] - block["char_start"] : s["char_end"] - block["char_start"]]


@pytest.fixture(scope="module")
def extracted(tmp_path_factory):
    """Both EPUB variants extracted once per module (the pipeline loads a
    sentence-splitter model; not something to repeat per test)."""
    out = {}
    for nav_in_spine in (False, True):
        d = tmp_path_factory.mktemp(f"doc-nav{int(nav_in_spine)}")
        text, chunks = _extract_into(d, _build_epub(nav_in_spine=nav_in_spine))
        out[nav_in_spine] = (d, text, chunks)
    return out


def _pos(xpointer: str | None, percent: float | None = None) -> ks.SidecarPosition:
    return ks.SidecarPosition(path=Path("x"), mtime=0.0, percent_finished=percent, last_xpointer=xpointer)


def test_resolve_xpointer_lands_on_exact_sentence(extracted):
    doc_dir, text, _ = extracted[False]
    # DocFragment[2] = ch2; its <body>'s 3rd <p>; offset 41 is inside the
    # second sentence of that paragraph ("It has a distinctive phrase...").
    sid = ks.resolve_position(doc_dir, _pos("/body/DocFragment[2]/body/p[3]/text().41", 0.0))
    assert sid is not None
    assert "marmalade telescope" in _sentence_text(text, sid)


def test_resolve_xpointer_offset_zero_is_first_sentence(extracted):
    doc_dir, text, _ = extracted[False]
    sid = ks.resolve_position(doc_dir, _pos("/body/DocFragment[2]/body/p[2]/text().0"))
    assert sid is not None
    assert _sentence_text(text, sid).startswith("Only the lighthouse remained")


def test_resolve_xpointer_counts_nav_document_like_crengine(extracted):
    # With the nav doc first in the spine, crengine's DocFragment[3] is
    # ch2 (textpipe's page 1, since it skips the nav when numbering).
    doc_dir, text, _ = extracted[True]
    sid = ks.resolve_position(doc_dir, _pos("/body/DocFragment[3]/body/p[3]/text().41"))
    assert sid is not None
    assert "marmalade telescope" in _sentence_text(text, sid)


def test_resolve_xpointer_heading_element(extracted):
    doc_dir, text, _ = extracted[False]
    sid = ks.resolve_position(doc_dir, _pos("/body/DocFragment[3]/body/h1/text().0"))
    assert sid is not None
    assert _sentence_text(text, sid) == "Chapter Three"


def test_resolve_xpointer_unknown_path_falls_back_to_document_start(extracted):
    doc_dir, text, _ = extracted[False]
    # No <svg> in ch3 (like a cover-page pointer) -> first sentence there.
    sid = ks.resolve_position(doc_dir, _pos("/body/DocFragment[3]/body/div/svg.0", 0.99))
    assert sid is not None
    assert _sentence_text(text, sid) == "Chapter Three"


def test_needle_leaves_out_comments_but_counts_text_around_them():
    from textpipe.epub_reader import parse_html_document

    body = parse_html_document(b"<html><body><p>One<!-- no --> two.<script>no</script></p></body></html>").find("body")

    def needle(steps):
        return ks._needle_from_xpointer(body, ks._XPointer(fragment=1, steps=steps, offset=0))

    assert needle([("p", 1)]).after == "One two."  # as in the book's text
    assert needle([("p", 1), ("text()", 2)]).after == " two."  # a comment splits the text, in KOReader too


def test_resolve_falls_back_to_percent_when_xpointer_unusable(extracted):
    doc_dir, text, _ = extracted[False]
    total = max(b["char_end"] for b in text["blocks"])
    target_block = next(b for b in text["blocks"] if "marmalade" in b["text"])
    pct = (target_block["char_start"] + 5) / total
    sid = ks.resolve_position(doc_dir, _pos("/html/body/body/p[9]/text().0", pct))
    assert sid is not None
    assert _sentence_text(text, sid).startswith("This is the sentence KOReader stopped on")


def test_resolve_percent_one_is_last_sentence(extracted):
    doc_dir, text, _ = extracted[False]
    sid = ks.resolve_position(doc_dir, _pos(None, 1.0))
    assert sid is not None
    assert _sentence_text(text, sid).startswith("It ends where it began")


def test_resolve_nothing_to_go_on(extracted):
    doc_dir, _, _ = extracted[False]
    assert ks.resolve_position(doc_dir, _pos(None, None)) is None


def test_resolved_sentence_is_always_chunked(extracted):
    doc_dir, text, chunks = extracted[False]
    chunked = {sid for c in chunks for sid in c["sentence_ids"]}
    for xp in ("/body/DocFragment[1]/body/h1/text().0", "/body/DocFragment[2]/body/p[1]/text().10"):
        sid = ks.resolve_position(doc_dir, _pos(xp))
        assert sid in chunked


def test_reading_progress_fraction(extracted):
    doc_dir, text, chunks = extracted[False]
    first = chunks[0]["sentence_ids"][0]
    last = chunks[-1]["sentence_ids"][-1]
    assert reading_progress.fraction_for_sentence(doc_dir, first) == 0.0
    last_frac = reading_progress.fraction_for_sentence(doc_dir, last)
    assert last_frac is not None and 0.8 < last_frac < 1.0
    assert reading_progress.fraction_for_sentence(doc_dir, None) == 0.0
    assert reading_progress.fraction_for_sentence(doc_dir, "b999:s0") is None
    assert reading_progress.fraction_for_sentence(doc_dir / "nope", first) is None


# ---- API: sync applies sidecars, position writes keep progress -------------


def _fake_text_json(title: str) -> tuple[dict, list]:
    """Four 100-char blocks / one sentence each, so percent -> sentence is
    trivially predictable: 0.3 -> b1, 0.6 -> b2, ..."""
    blocks = []
    chunks = []
    for i in range(4):
        start = i * 100
        text = f"Block {i} " + "x" * (100 - len(f"Block {i} ") - 1) + "."
        assert len(text) == 100
        blocks.append(
            {
                "id": f"b{i}",
                "chapter_id": "ch-0",
                "kind": "text",
                "page": 0,
                "skippable": False,
                "text": text,
                "char_start": start,
                "char_end": start + 100,
                "sentences": [{"id": f"b{i}:s0", "block_id": f"b{i}", "char_start": start, "char_end": start + 100}],
            }
        )
        chunks.append(
            {
                "id": f"chunk-{i:05d}",
                "index": i,
                "chapter_id": "ch-0",
                "block_id": f"b{i}",
                "sentence_ids": [f"b{i}:s0"],
                "char_start": start,
                "char_end": start + 100,
                "text": text,
                "normalized_text": text,
                "text_hash": f"h{i}",
                "gap_before_ms": 0,
                "is_heading": False,
            }
        )
    return {"title": title, "page_count": 1, "chapters": [], "blocks": blocks}, chunks


async def _fake_run_extraction(*, db, bus, doc_id, doc_dir, source_file_path, opts_dict, engines=None, scheduler=None, keep_text=False):
    doc_dir.mkdir(parents=True, exist_ok=True)
    title = opts_dict.get("fallback_title") or "Untitled"
    text, chunks = _fake_text_json(title)
    (doc_dir / "text.json").write_text(json.dumps(text), encoding="utf-8")
    (doc_dir / "chunks.json").write_text(json.dumps(chunks), encoding="utf-8")
    await write(
        db,
        "UPDATE documents SET status = 'ready', title = ?, page_count = 1, total_words = 40 WHERE id = ?",
        (title, doc_id),
    )


@pytest.fixture
def fake_extraction(monkeypatch):
    monkeypatch.setattr(documents_service, "run_extraction", _fake_run_extraction)


def _sidecar_lua(percent: float) -> str:
    return f'return {{\n    ["percent_finished"] = {percent},\n    ["doc_pages"] = 100,\n}}\n'


def _minimal_epub_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", "<container/>")
    return buf.getvalue()


@pytest.fixture
def library_with_sidecar(tmp_path) -> tuple[Path, Path]:
    root = tmp_path / "lib"
    root.mkdir()
    (root / "Book.epub").write_bytes(_minimal_epub_bytes())
    (root / "Book.sdr").mkdir()
    sidecar = root / "Book.sdr" / "metadata.epub.lua"
    sidecar.write_text(_sidecar_lua(0.31), encoding="utf-8")
    (root / "NoSidecar.epub").write_bytes(_minimal_epub_bytes())
    return root, sidecar


async def _configure(client, monkeypatch, root, tmp_path):
    monkeypatch.setenv("HOST_HOME", str(tmp_path))
    r = await client.put("/api/settings", json={"library_folder_path": str(root)})
    assert r.status_code == 200, r.text


async def _docs_by_book(client) -> dict[str, dict]:
    for _ in range(50):
        docs = (await client.get("/api/docs")).json()
        if docs and all(d["status"] == "ready" for d in docs):
            return {d["library_book_id"]: d for d in docs}
        await asyncio.sleep(0.05)
    raise AssertionError("documents never became ready")


async def _touch(path: Path, seconds: float) -> None:
    st = path.stat()
    os.utime(path, (st.st_atime + seconds, st.st_mtime + seconds))


async def test_sync_applies_sidecar_then_respects_app_position(
    client, monkeypatch, fake_extraction, library_with_sidecar, tmp_path
):
    root, sidecar = library_with_sidecar
    await _configure(client, monkeypatch, root, tmp_path)
    r = await client.post("/api/library/sync")
    assert r.status_code == 200, r.text
    docs = await _docs_by_book(client)
    # The fake extraction bypasses the real one's sidecar hook, so the
    # position lands via a sync's `apply_all_sidecars` -- this one if the
    # fake happened to finish before that step ran, otherwise the next.
    if docs["Book.epub"]["position_sentence_id"] is None:
        assert r.json()["positions_updated"] == 0
        r = await client.post("/api/library/sync")
        assert r.json()["positions_updated"] == 1
        docs = await _docs_by_book(client)
    else:
        assert r.json()["positions_updated"] == 1
    book = docs["Book.epub"]
    assert book["position_sentence_id"] == "b1:s0"  # 31% of 400 chars -> block 1
    assert book["reading_progress"] == pytest.approx(0.25)  # chunk 1 starts at 100/400
    assert docs["NoSidecar.epub"]["position_sentence_id"] is None
    assert docs["NoSidecar.epub"]["reading_progress"] is None

    # Reader moves on inside the app -> progress follows the position...
    r = await client.put(f"/api/docs/{book['id']}/position", json={"position_sentence_id": "b2:s0", "position_offset_s": 1.5})
    assert r.status_code == 200
    assert r.json()["reading_progress"] == pytest.approx(0.5)
    # ...and an unchanged sidecar doesn't drag it back on the next sync.
    r = await client.post("/api/library/sync")
    assert r.json()["positions_updated"] == 0
    docs = await _docs_by_book(client)
    assert docs["Book.epub"]["position_sentence_id"] == "b2:s0"

    # A re-copied (newer) sidecar wins again.
    sidecar.write_text(_sidecar_lua(0.55), encoding="utf-8")
    await _touch(sidecar, 120)
    r = await client.post("/api/library/sync")
    assert r.json()["positions_updated"] == 1
    docs = await _docs_by_book(client)
    assert docs["Book.epub"]["position_sentence_id"] == "b2:s0"
    assert docs["Book.epub"]["reading_progress"] == pytest.approx(0.5)


async def test_resolver_version_bump_reimports_unchanged_sidecar(
    client, monkeypatch, fake_extraction, library_with_sidecar, tmp_path
):
    """A newer `RESOLVER_VERSION` re-applies sidecars that haven't moved --
    the one case where an unchanged sidecar *does* override a position set
    inside the app, so a fixed resolver corrects books imported by the old
    one (see the constant's comment)."""
    root, _ = library_with_sidecar
    await _configure(client, monkeypatch, root, tmp_path)
    await client.post("/api/library/sync")
    docs = await _docs_by_book(client)
    if docs["Book.epub"]["position_sentence_id"] is None:
        await client.post("/api/library/sync")
        docs = await _docs_by_book(client)
    book = docs["Book.epub"]
    assert book["position_sentence_id"] == "b1:s0"

    # Move the position inside the app; an unchanged sidecar leaves it be.
    await client.put(
        f"/api/docs/{book['id']}/position",
        json={"position_sentence_id": "b3:s0", "position_offset_s": 1.5},
    )
    r = await client.post("/api/library/sync")
    assert r.json()["positions_updated"] == 0

    # Same sidecar, newer resolver -> re-imported exactly once.
    monkeypatch.setattr(ks, "RESOLVER_VERSION", ks.RESOLVER_VERSION + 1)
    r = await client.post("/api/library/sync")
    assert r.json()["positions_updated"] == 1
    docs = await _docs_by_book(client)
    assert docs["Book.epub"]["position_sentence_id"] == "b1:s0"
    r = await client.post("/api/library/sync")
    assert r.json()["positions_updated"] == 0


async def test_put_position_clear_resets_progress(client, monkeypatch, fake_extraction, library_with_sidecar, tmp_path):
    root, _ = library_with_sidecar
    await _configure(client, monkeypatch, root, tmp_path)
    await client.post("/api/library/sync")
    docs = await _docs_by_book(client)
    doc_id = docs["NoSidecar.epub"]["id"]
    r = await client.put(f"/api/docs/{doc_id}/position", json={"position_sentence_id": "b2:s0", "position_offset_s": 0})
    assert r.json()["reading_progress"] == pytest.approx(0.5)
    r = await client.put(f"/api/docs/{doc_id}/position", json={"position_sentence_id": None, "position_offset_s": 0})
    assert r.json()["reading_progress"] == 0.0
    # An id that isn't in chunks.json leaves the stored fraction alone
    # rather than lying about it.
    r = await client.put(f"/api/docs/{doc_id}/position", json={"position_sentence_id": "b9:s9", "position_offset_s": 0})
    assert r.json()["position_sentence_id"] == "b9:s9"
    assert r.json()["reading_progress"] == 0.0
