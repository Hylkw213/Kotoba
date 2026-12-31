"""Search inside a book (#63): find a passage in the text, not just in the
title.

Exercises the in-book search overlay (`apps/web/src/components/BookSearch.tsx`
+ `apps/web/src/lib/bookSearch.ts`) against a real uploaded document:
Ctrl+F opens the panel, typing lists matching sentences with chapter, page
and a quoted match, and jumping lands the reader and the playhead on the
matched sentence (the same mechanism bookmarks use).
"""

from __future__ import annotations

from helpers import current_sentence_id, poll_until, scaled_ms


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


def test_search_in_book(page, uploaded_doc, doc_text, console_errors):
    doc_id = uploaded_doc("samples/outline.pdf")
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


def test_search_no_matches(page, uploaded_doc):
    uploaded_doc("samples/outline.pdf")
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
