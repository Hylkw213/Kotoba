"""Adding a book: `samples/outline.epub` has the chapters of `outline.pdf`
after a copyright page."""

from __future__ import annotations

from helpers import assert_words_advance, play, scaled_ms, wait_for_chapter


def test_an_epub_is_read_in_and_plays_from_its_first_chapter(page, uploaded_doc, doc_text, console_errors):
    text = doc_text(uploaded_doc("samples/outline.epub"))
    titles = [c["title"] for c in text["chapters"]]
    assert titles[-3:] == ["Chapter One: The Discovery", "Chapter Two: The Letter", "Chapter Three: The Return"]
    assert len(titles) == 4, "the sample has no front matter any more"

    page.click(".reader-chapters-button")
    page.wait_for_selector(".chapters-menu-item", timeout=scaled_ms(5000))
    assert page.locator(".chapters-menu-item-title").all_inner_texts() == titles
    page.keyboard.press("Escape")

    play(page)
    wait_for_chapter(page, titles[1])
    assert_words_advance(page)
    assert console_errors == []


def test_the_books_own_title_replaces_the_file_name(page, uploaded_doc, api):
    """The file's name stayed until the page was reloaded."""
    title = api(f"/api/docs/{uploaded_doc('samples/outline.epub')}")["title"]
    assert title != "outline"
    page.wait_for_selector(f'.reader-topbar-title:text-is("{title}")', timeout=scaled_ms(5000))
    page.click(".reader-close-button")
    page.evaluate("window.dispatchEvent(new CustomEvent('kotoba:goto-tab', { detail: 'library' }))")
    page.wait_for_selector(f'.library-item-title:text-is("{title}")', timeout=scaled_ms(5000))


def test_a_file_that_is_no_epub_says_so(page, choose_file, tmp_path):
    bad = tmp_path / "not-really.epub"
    bad.write_bytes(b"this is not a zip file, just plain bytes")
    choose_file(bad)
    page.wait_for_selector(".upload-error", timeout=scaled_ms(10_000))
    message = page.inner_text(".upload-error")
    assert "not a valid EPUB" in message
    assert "ApiError" not in message
