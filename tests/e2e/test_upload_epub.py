"""EPUB upload end-to-end: `samples/outline.epub` through the real app --
file input -> extraction -> READY -> playback -- same path
`test_playback.py` exercises for `outline.pdf`.

`outline.epub` is EPUB3 twin of `outline.pdf` (see `samples/README.md`):
same three named chapters and paragraph text, plus a `copyright-page`
front-matter spine document ahead of chapter 1 -- so its sidebar shows 4
chapter entries (front matter + 3 real chapters), not 3. This test asserts
on the 3 real chapters by title (mirroring `outline.pdf`'s own three:
"Chapter One: The Discovery", "Chapter Two: The Letter", "Chapter Three:
The Return") rather than a bare total count.

Skipped cleanly (not via the conftest's whole-suite skip, but a plain
`pytest.skip`) if `samples/outline.epub` doesn't exist yet -- lets this
file be added and run before the textpipe side of EPUB support has
necessarily landed a sample file.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers import current_word_text, playback_state, poll_until, wait_for_playback_state, scaled, scaled_ms

REPO_ROOT = Path(__file__).resolve().parents[2]
OUTLINE_EPUB = REPO_ROOT / "samples" / "outline.epub"

EXPECTED_CHAPTER_TITLES = [
    "Chapter One: The Discovery",
    "Chapter Two: The Letter",
    "Chapter Three: The Return",
]


def test_upload_epub_extracts_and_plays(page, uploaded_doc, doc_text, base_url, console_errors):
    if not OUTLINE_EPUB.exists():
        pytest.skip(f"sample file not present yet: {OUTLINE_EPUB}")

    doc_id = uploaded_doc("samples/outline.epub")

    # `format` reaches the UI via the same `/api/docs` payload the sidebar
    # is built from -- checked at the API level here (browser-visible
    # confirmation is the format badge assertion below).
    import json
    import urllib.request

    with urllib.request.urlopen(f"{base_url}/api/docs/{doc_id}", timeout=10) as resp:
        doc = json.loads(resp.read())
    assert doc["format"] == "epub", doc

    # Ground truth for chapter titles/count comes from the API, not a
    # hardcoded assumption -- outline.epub's exact chapter list is pinned
    # by packages/textpipe's own golden tests, not this one.
    text = doc_text(doc_id)
    chapter_titles = [c["title"] for c in text["chapters"]]
    for expected in EXPECTED_CHAPTER_TITLES:
        assert expected in chapter_titles, f"missing chapter {expected!r} in {chapter_titles}"

    # Sidebar shows a nav item for every one of those chapters.
    sidebar_titles = [
        el.inner_text() for el in page.query_selector_all(".chapter-nav-item")
    ]
    for expected in EXPECTED_CHAPTER_TITLES:
        assert any(expected in t for t in sidebar_titles), (
            f"chapter {expected!r} not found in sidebar items {sidebar_titles}"
        )

    # Format badge in the library sidebar (see Library.tsx) reads "EPUB".
    page.wait_for_selector(".library-item-format-badge", timeout=scaled_ms(5000))
    badge_texts = {
        el.inner_text() for el in page.query_selector_all(".library-item-format-badge")
    }
    assert "EPUB" in badge_texts, badge_texts

    page.click(".player-bar-toggle")
    wait_for_playback_state(page, "playing", timeout_s=15.0)

    # Highlight advances through a handful of distinct words, same
    # regression this suite already checks for PDFs (test_playback.py).
    words_seen: list[str] = []
    last_word = None
    import time

    deadline = time.monotonic() + scaled(15.0)
    while time.monotonic() < deadline and len(words_seen) < 5:
        word = current_word_text(page)
        if word and word != last_word:
            words_seen.append(word)
            last_word = word
        page.wait_for_timeout(100)
    assert len(words_seen) >= 5, f"only saw {len(words_seen)} distinct words: {words_seen}"

    assert console_errors == [], f"console errors during epub playback: {console_errors}"


def test_library_row_title_refreshes_without_reload_after_extraction(page, uploaded_doc, base_url):
    """Regression test: the Library sidebar used to keep showing the
    upload filename stem ("outline") as a document's title even after
    extraction finished and `GET /api/docs/{id}` already returned the real
    extracted title -- only a manual page reload picked it up. Fixed in
    `store/reader.ts::onExtractDone`, which now refetches the document on
    `extract.done` instead of only flipping `status`. This test never
    reloads the page, so it only passes if the SSE-driven refresh works."""
    if not OUTLINE_EPUB.exists():
        pytest.skip(f"sample file not present yet: {OUTLINE_EPUB}")

    doc_id = uploaded_doc("samples/outline.epub")

    import json
    import urllib.request

    with urllib.request.urlopen(f"{base_url}/api/docs/{doc_id}", timeout=10) as resp:
        real_title = json.loads(resp.read())["title"]
    assert real_title != "outline", "extraction should have replaced the filename-stem title"

    row_title = poll_until(
        lambda: page.eval_on_selector(".library-item.active .library-item-title", "el => el.textContent"),
        lambda t: t == real_title,
        page,
        timeout_s=3.0,
    )
    assert row_title == real_title, (
        f"library row title never refreshed to the extracted title {real_title!r} "
        f"(still showing {row_title!r}) without a page reload"
    )


def test_upload_invalid_epub_shows_friendly_error_message(page, base_url, tmp_path):
    """Regression test: the upload error banner used to render
    `String(err)` ("ApiError: not a valid EPUB") instead of the API's own
    `detail` message. Fixed in `components/Upload.tsx` via the
    `uploadErrorMessage` helper, which prefers `err.message`."""
    bad_epub = tmp_path / "not-really.epub"
    bad_epub.write_bytes(b"this is not a zip file, just plain bytes")

    page.goto(base_url)
    page.wait_for_selector("#upload-input", state="attached", timeout=scaled_ms(15_000))
    page.set_input_files("#upload-input", str(bad_epub))

    error_el = poll_until(
        lambda: page.query_selector(".upload-error"),
        lambda el: el is not None,
        page,
        timeout_s=5.0,
    )
    assert error_el is not None, "expected an .upload-error element after uploading an invalid EPUB"
    message = error_el.inner_text().strip()
    assert message == "not a valid EPUB", message
    assert not message.startswith("ApiError"), message


def test_epub_skips_front_matter_by_default(page, uploaded_doc, doc_text):
    """`skip_front_matter` defaults true (see `apps/api/app/schema.sql`),
    so playing a freshly uploaded EPUB with front matter (outline.epub's
    copyright-page spine document, block `kind == "metadata"`) must start
    at the real first chapter, not the copyright page -- and the copyright
    page's block, once browsed to, must show `.skip-active` (see
    `TextView.tsx`'s `BlockView`)."""
    if not OUTLINE_EPUB.exists():
        pytest.skip(f"sample file not present yet: {OUTLINE_EPUB}")

    doc_id = uploaded_doc("samples/outline.epub")
    text = doc_text(doc_id)

    metadata_blocks = [b for b in text["blocks"] if b.get("kind") == "metadata" and b["sentences"]]
    assert metadata_blocks, "outline.epub has no metadata (front matter) blocks -- sample fixture assumption changed?"
    front_block = metadata_blocks[0]
    front_chapter = next(c for c in text["chapters"] if c["id"] == front_block["chapter_id"])
    front_sentence_id = front_block["sentences"][0]["id"]

    page.click(".player-bar-toggle")
    wait_for_playback_state(page, "playing", timeout_s=30.0)

    active_chapter = page.eval_on_selector(".chapter-nav-item.active", "el => el.textContent")
    assert "Chapter One" in active_chapter, (
        f"playback should have skipped front matter and started in Chapter One, "
        f"landed in {active_chapter!r} instead"
    )

    page.click(f'.chapter-nav-item:has-text("{front_chapter["title"]}")')
    page.wait_for_selector(f'[data-sentence-id="{front_sentence_id}"]', timeout=scaled_ms(5000))

    block_selector = f'p.reader-block:has([data-sentence-id="{front_sentence_id}"])'
    block_classes = poll_until(
        lambda: page.eval_on_selector(block_selector, "el => el.className"),
        lambda classes: "skip-active" in classes,
        page,
        timeout_s=5.0,
    )
    assert "skip-active" in block_classes, f"front matter block did not show skip-active: {block_classes!r}"

    assert playback_state(page) == "playing", "browsing to front matter must not interrupt playback"
