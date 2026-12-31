"""Listening to a book: `samples/outline.pdf`, three short chapters."""

from __future__ import annotations

from helpers import (
    assert_words_advance,
    current_sentence_id,
    play,
    playback_state,
    poll_until,
    scaled_ms,
    sentences_of,
    wait_for_chapter,
    wait_for_playback_state,
)


def test_play_highlights_the_words(page, uploaded_doc, console_errors):
    uploaded_doc("samples/outline.pdf")
    play(page)
    assert_words_advance(page, 10)
    # Once it plays it goes on, without waiting for audio.
    states = set()
    for _ in range(25):
        states.add(playback_state(page))
        page.wait_for_timeout(200)
    assert states == {"playing"}
    assert console_errors == []


def test_another_chapter_from_the_menu(page, uploaded_doc, doc_text, console_errors):
    """Choosing a chapter only shows it; clicking a sentence there plays it.
    The highlight used to disappear for good at a chapter's border."""
    text = doc_text(uploaded_doc("samples/outline.pdf"))
    first, _, third = text["chapters"]
    play(page)
    wait_for_chapter(page, first["title"])

    page.click(".reader-chapters-button")
    page.click(f'.chapters-menu-item:has-text("{third["title"]}")')
    target = sentences_of(text, third)[1]
    page.wait_for_selector(f'[data-sentence-id="{target}"]', timeout=scaled_ms(5000))
    assert playback_state(page) == "playing"
    wait_for_chapter(page, first["title"])

    page.click(f'[data-sentence-id="{target}"]')
    landed = poll_until(lambda: current_sentence_id(page), lambda s: s == target, page)
    assert landed == target
    wait_for_chapter(page, third["title"])
    wait_for_playback_state(page, "playing")
    assert_words_advance(page)
    assert console_errors == []


def test_keyboard(page, uploaded_doc, doc_text):
    text = doc_text(uploaded_doc("samples/outline.pdf"))
    first, second, _ = text["chapters"]
    play(page)
    page.evaluate("document.activeElement?.blur()")

    page.keyboard.press("Space")
    wait_for_playback_state(page, "paused")
    page.keyboard.press("Space")
    wait_for_playback_state(page, "playing")

    before = current_sentence_id(page)
    page.keyboard.press("ArrowRight")
    after = poll_until(lambda: current_sentence_id(page), lambda s: s not in (None, before), page)
    assert after not in (None, before)

    wait_for_chapter(page, first["title"])
    page.keyboard.press("Shift+ArrowRight")
    wait_for_chapter(page, second["title"])
    wait_for_playback_state(page, "playing")

    page.keyboard.press("?")
    page.wait_for_selector(".shortcuts-overlay", timeout=scaled_ms(3000))
    page.keyboard.press("Escape")
    page.wait_for_selector(".shortcuts-overlay", state="detached", timeout=scaled_ms(3000))
