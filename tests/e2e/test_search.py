"""Search inside a book (#63): find a passage in the text, not just in the
title.

Exercises the in-book search overlay (`apps/web/src/components/BookSearch.tsx`
+ `apps/web/src/lib/bookSearch.ts`) against a real uploaded document:
Ctrl+F opens the panel, typing lists matching sentences with chapter, page
and a quoted match, and jumping lands the reader and the playhead on the
matched sentence (the same mechanism bookmarks use).

Uploads the sample through the app's real `#upload-input` on the Uploads
tab (same path a human would use) -- self-contained rather than through
the shared `uploaded_doc` fixture, which still assumes the pre-rework
default tab.
"""

from __future__ import annotations

import time
import urllib.error

import pytest

from conftest import REPO_ROOT, _api_delete, _api_get
from helpers import current_sentence_id, poll_until, scaled, scaled_ms

SAMPLE = "samples/outline.pdf"


@pytest.fixture
def uploaded_doc_selfcontained(page, base_url):
    """Uploads the sample PDF through the UI and yields the doc id.

    Switches to the Uploads tab via the app's `kotoba:goto-tab` event
    (the same mechanism the library's toast "View" button uses), uploads
    through `#upload-input`, waits for extraction to reach READY, and
    deletes the doc via the API at teardown.
    """
    created: list[str] = []

    def _upload() -> str:
        pdf_path = REPO_ROOT / SAMPLE
        assert pdf_path.exists(), f"missing sample: {SAMPLE}"

        page.goto(base_url)
        page.wait_for_timeout(scaled_ms(1000))
        page.evaluate(
            "window.dispatchEvent(new CustomEvent('kotoba:goto-tab', { detail: 'documents' }))"
        )
        page.wait_for_selector("#upload-input", state="attached", timeout=scaled_ms(15_000))
        page.set_input_files("#upload-input", str(pdf_path))

        page.wait_for_function(
            "() => window.location.hash.startsWith('#/doc/')", timeout=scaled_ms(15_000)
        )
        doc_id = page.evaluate("window.location.hash").replace("#/doc/", "")
        created.append(doc_id)

        page.wait_for_function(
            "() => !!document.querySelector('.player-bar-toggle') || "
            "!!document.querySelector('.reader-error')",
            timeout=scaled_ms(120_000),
        )
        error_el = page.query_selector(".reader-error")
        if error_el:
            raise AssertionError(f"extraction failed for {SAMPLE}: {error_el.inner_text()}")

        # The reader shell appears off the streaming text before the API
        # marks the doc "ready", so wait for the authoritative status
        # before handing the id out (a /text fetch this early is a 409).
        deadline = time.monotonic() + scaled(120.0)
        status = None
        while time.monotonic() < deadline:
            try:
                status = _api_get(f"/api/docs/{doc_id}").get("status")
            except urllib.error.HTTPError:
                status = None
            if status == "ready":
                return doc_id
            if status == "failed":
                raise AssertionError(f"extraction failed for {SAMPLE}")
            time.sleep(0.5)
        raise TimeoutError(f"doc {doc_id} never reached ready (last: {status!r})")

    yield _upload

    for doc_id in created:
        _api_delete(f"/api/docs/{doc_id}")


def _late_unique_word(text: dict) -> tuple[str, str, int]:
    """Returns `(word, sentence_id, page)` for a word that occurs in exactly
    one sentence, taken from the last page it can be. Late on purpose:
    offsets count from the start of the document, so a search that treats
    them as offsets into the block only works in the first block."""
    sentences = []
    for block in text["blocks"]:
        for sent in block.get("sentences") or []:
            # Offsets are document-relative; `block["text"]` starts at the
            # block's own `char_start`.
            base = block["char_start"]
            sentences.append(
                (sent["id"], block["page"], block["text"][sent["char_start"] - base : sent["char_end"] - base])
            )
    for sentence_id, page_index, sentence_text in reversed(sentences):
        if page_index == 0:
            continue
        for word in sentence_text.split():
            word = word.strip(".,;:!?\"'()[]")
            if len(word) < 6 or not word.isascii() or not word.isalpha():
                continue
            if sum(word.lower() in t.lower() for _, _, t in sentences) == 1:
                return word, sentence_id, page_index
    raise AssertionError("no suitable sentence found in sample document")


def test_search_in_book(page, uploaded_doc_selfcontained, doc_text, console_errors):
    doc_id = uploaded_doc_selfcontained()
    text = doc_text(doc_id)
    word, expected_sentence, page_index = _late_unique_word(text)

    # Move focus off any focused element so Ctrl+F reaches the window
    # handler (the panel ignores it inside editable targets).
    page.evaluate("document.activeElement && document.activeElement.blur()")

    # Ctrl+F opens the in-book search panel.
    page.keyboard.press("Control+f")
    page.wait_for_selector(".book-search-popover", timeout=scaled_ms(3000))

    # Typing the word lists the matching sentences, with a match count.
    page.fill(".book-search-input", word)
    page.wait_for_selector(".book-search-hit", timeout=scaled_ms(10_000))
    count = page.eval_on_selector(".book-search-count", "el => el.textContent")
    assert count == "1 match", f"unexpected count line: {count!r}"

    # Each hit carries its chapter, page and a quoted match marked in place.
    first = page.query_selector(".book-search-hit")
    assert first.query_selector("mark").inner_text().lower() == word.lower()
    assert first.query_selector(".book-search-hit-chapter") is not None
    # `page` counts from 0 in the text, from 1 on screen.
    assert first.query_selector(".book-search-hit-page").inner_text() == f"p. {page_index + 1}"

    # Enter jumps to the active (first) hit: the playhead lands on that
    # sentence and the reader mounts/scrolls to it.
    page.keyboard.press("Enter")
    sentence_id = poll_until(
        lambda: current_sentence_id(page),
        lambda v: v == expected_sentence,
        page,
        timeout_s=10.0,
    )
    assert sentence_id == expected_sentence, (
        f"jump landed on sentence {sentence_id!r}, expected {expected_sentence!r}"
    )
    # The matched sentence is actually in the DOM now (windowed rendering
    # only mounts blocks near the playhead -- this proves it moved).
    assert page.query_selector(f'.current-sentence[data-sentence-id="{expected_sentence}"]')

    # Escape closes the panel again.
    page.keyboard.press("Escape")
    page.wait_for_selector(".book-search-popover", state="detached", timeout=scaled_ms(3000))

    assert not console_errors, console_errors


def test_search_no_matches(page, uploaded_doc_selfcontained):
    uploaded_doc_selfcontained()
    page.evaluate("document.activeElement && document.activeElement.blur()")

    page.keyboard.press("Control+f")
    page.wait_for_selector(".book-search-popover", timeout=scaled_ms(3000))

    # A long random string occurs nowhere in the document.
    page.fill(".book-search-input", "zxqvwquarkzz9")
    page.wait_for_selector(".book-search-empty", timeout=scaled_ms(5000))
    assert page.query_selector(".book-search-hit") is None
    # The count line reads "Searching…" while the debounce is pending.
    count = poll_until(
        lambda: page.eval_on_selector(".book-search-count", "el => el.textContent"),
        lambda v: "searching" not in v.lower(),
        page,
        timeout_s=5.0,
    )
    assert "no matches" in count.lower(), count

    # An Enter with no hits must not move the playhead (the reader may
    # already sit on the first sentence from the open -- compare, don't
    # assume None).
    before = current_sentence_id(page)
    page.keyboard.press("Enter")
    page.wait_for_timeout(500)
    assert current_sentence_id(page) == before
