"""test_keyboard_shortcuts -- see `player/keyboardShortcuts.ts` for the
key -> action bindings this exercises, and `KeyboardShortcuts.tsx` for the
help overlay."""

from __future__ import annotations

from helpers import current_sentence_id, playback_state, poll_until, wait_for_playback_state, scaled_ms


def test_keyboard_shortcuts(page, uploaded_doc):
    uploaded_doc("samples/outline.pdf")

    page.click(".player-bar-toggle")
    # Generous: this can run right after the slow engine-switch tests
    # while kokoro contends for GPU/coresident scheduling with whatever
    # they left loaded.
    wait_for_playback_state(page, "playing", timeout_s=30.0)

    # Move focus off the play button so shortcuts aren't swallowed as an
    # editable-target keydown (see `isEditableTarget` -- not actually a
    # risk for a <button>, but matches how a real user's focus would be).
    page.evaluate("document.activeElement && document.activeElement.blur()")

    # Space pauses, Space again resumes.
    page.keyboard.press("Space")
    wait_for_playback_state(page, "paused", timeout_s=5.0)
    page.keyboard.press("Space")
    wait_for_playback_state(page, "playing", timeout_s=5.0)

    # ArrowRight moves to the next sentence.
    before_sentence = current_sentence_id(page)
    page.keyboard.press("ArrowRight")
    after_sentence = poll_until(
        lambda: current_sentence_id(page),
        lambda v: v is not None and v != before_sentence,
        page,
        timeout_s=5.0,
    )
    assert after_sentence is not None and after_sentence != before_sentence, (
        f"sentence did not change on ArrowRight: {before_sentence!r} -> {after_sentence!r}"
    )

    # Shift+ArrowRight changes chapter.
    before_chapter = page.eval_on_selector(".player-bar-chapter", "el => el.textContent")
    page.keyboard.press("Shift+ArrowRight")
    after_chapter = poll_until(
        lambda: page.eval_on_selector(".player-bar-chapter", "el => el.textContent"),
        lambda v: v != before_chapter,
        page,
        timeout_s=5.0,
    )
    assert after_chapter != before_chapter, "chapter did not change on Shift+ArrowRight"

    # ArrowUp bumps the speed select by 0.1.
    before_speed = float(page.eval_on_selector("select", "el => el.value"))
    page.keyboard.press("ArrowUp")
    after_speed = poll_until(
        lambda: float(page.eval_on_selector("select", "el => el.value")),
        lambda v: abs(v - before_speed) > 1e-6,
        page,
        timeout_s=5.0,
    )
    assert round(after_speed - before_speed, 1) == 0.1, (before_speed, after_speed)

    # "?" opens the help overlay, Escape closes it.
    page.keyboard.press("?")
    page.wait_for_selector(".shortcuts-overlay", timeout=scaled_ms(3000))
    page.keyboard.press("Escape")
    page.wait_for_selector(".shortcuts-overlay", state="detached", timeout=scaled_ms(3000))


def test_shift_arrow_after_sidebar_browse_navigates_from_playing_chapter(page, uploaded_doc, doc_text):
    """Regression test: chapter nav (Shift+Arrow) used to be relative to
    `currentChapterId`, which the sidebar's "browse" click also sets (see
    `chapterBrowsing.ts`) -- so browsing to chapter 3 (the LAST chapter)
    while chapter 1 actually played, then pressing Shift+ArrowRight, ran
    `nextChapterIdForNav` off the end of the document (chapter 3 has no
    "next") and landed on nothing: state went from Playing to Paused, with
    no current sentence, and the sidebar stayed on chapter 3.

    Fixed by making chapter nav relative to the chapter that's actually
    PLAYING (chapter 1 here) rather than the browsed one -- so
    Shift+ArrowRight from this exact setup must move to chapter 2 (the real
    next chapter after the one playing), keep playing, and update the
    sidebar to chapter 2."""
    doc_id = uploaded_doc("samples/outline.pdf")
    text = doc_text(doc_id)
    chapters = text["chapters"]
    assert len(chapters) >= 3, f"expected >=3 chapters in outline.pdf, got {len(chapters)}"
    chapter1, chapter2, chapter3 = chapters[0], chapters[1], chapters[2]

    page.click(".player-bar-toggle")
    wait_for_playback_state(page, "playing", timeout_s=30.0)

    # Confirm playback is actually in chapter 1 before browsing away.
    active = page.eval_on_selector(".chapter-nav-item.active", "el => el.textContent")
    assert active == chapter1["title"], f"expected playback to start in chapter 1, sidebar shows {active!r}"

    # Browse to chapter 3 (the sidebar click) -- playback keeps going in
    # chapter 1 underneath; only the sidebar/reader view moves.
    page.click(f'.chapter-nav-item:has-text("{chapter3["title"]}")')
    page.wait_for_timeout(300)
    browsed = page.eval_on_selector(".chapter-nav-item.active", "el => el.textContent")
    assert browsed == chapter3["title"], f"sidebar did not switch to chapter 3, shows {browsed!r}"
    assert playback_state(page) == "playing", "browsing the sidebar must not affect playback"

    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.keyboard.press("Shift+ArrowRight")

    # Must land on chapter 2 (next after the PLAYING chapter 1) -- not
    # chapter 3 + 1 (past the end, the old relative-to-browsed-chapter bug).
    after_chapter = poll_until(
        lambda: page.eval_on_selector(".chapter-nav-item.active", "el => el.textContent"),
        lambda v: v == chapter2["title"],
        page,
        timeout_s=5.0,
    )
    assert after_chapter == chapter2["title"], (
        f"sidebar shows {after_chapter!r} after Shift+ArrowRight, expected chapter 2 {chapter2['title']!r}"
    )

    # Playback must still be running -- the bug paused it with no current
    # sentence instead. The seek itself passes through a brief transient
    # state (e.g. "seeking") before settling back to "playing", so poll for
    # that rather than asserting on the immediate state -- if it landed on
    # "paused" (the bug) instead, this times out and fails.
    wait_for_playback_state(page, "playing", timeout_s=5.0)
    sentence_id = current_sentence_id(page)
    assert sentence_id is not None, "no current sentence after Shift+ArrowRight"

    blocks_in_ch2 = [b for b in text["blocks"] if b["chapter_id"] == chapter2["id"] and b["sentences"]]
    assert blocks_in_ch2, f"chapter {chapter2['id']} has no sentences"
    expected_first_sentence_id = blocks_in_ch2[0]["sentences"][0]["id"]
    assert sentence_id == expected_first_sentence_id, (
        f"landed on sentence {sentence_id!r}, expected chapter 2's first sentence "
        f"{expected_first_sentence_id!r}"
    )
