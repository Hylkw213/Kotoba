"""test_skip_toggle_mid_play -- `samples/paper.pdf` has real footnote
blocks (`kind == "footnote"`, `skippable == True`); toggling the
"Footnotes" skip checkbox while playing must mark the containing block
`.skip-active` without interrupting playback (see `TextView.tsx`'s
`BlockView` and `PlayerBar.tsx`'s `SKIP_TOGGLES`). The checkbox selector
below matches on the "Footnotes" substring rather than the exact label, so
it keeps working across label wording tweaks -- note "metadata"/front-matter
blocks are a separate `skip_front_matter` toggle labeled "Front matter",
not covered by this selector."""

from __future__ import annotations

from helpers import playback_state, wait_for_playback_state, poll_until, scaled_ms


def test_skip_toggle_mid_play(page, uploaded_doc, doc_text):
    doc_id = uploaded_doc("samples/paper.pdf", timeout_ms=120_000)
    text = doc_text(doc_id)

    footnote_blocks = [b for b in text["blocks"] if b.get("kind") == "footnote" and b["sentences"]]
    assert footnote_blocks, "paper.pdf has no footnote blocks -- sample fixture assumption changed?"
    block = footnote_blocks[0]
    chapter = next(c for c in text["chapters"] if c["id"] == block["chapter_id"])
    sentence_id = block["sentences"][0]["id"]

    page.click(".player-bar-toggle")
    # Generous: this can run right after the slow engine-switch tests
    # while kokoro contends for GPU/coresident scheduling with whatever
    # they left loaded.
    wait_for_playback_state(page, "playing", timeout_s=30.0)

    page.click(f'.chapter-nav-item:has-text("{chapter["title"]}")')
    page.wait_for_selector(f'[data-sentence-id="{sentence_id}"]', timeout=scaled_ms(5000))

    # The skip toggles live in the player bar's settings popover.
    page.click('button[aria-label="Playback settings"]')
    footnotes_checkbox = page.query_selector('label.player-bar-skip-toggle:has-text("Footnotes") input')
    assert footnotes_checkbox is not None, "Footnotes skip toggle not found"
    footnotes_checkbox.check()

    block_selector = f'p.reader-block:has([data-sentence-id="{sentence_id}"])'
    block_classes = poll_until(
        lambda: page.eval_on_selector(block_selector, "el => el.className"),
        lambda classes: "skip-active" in classes,
        page,
        timeout_s=5.0,
    )
    assert "skip-active" in block_classes, f"footnote block classes did not contain 'skip-active': {block_classes!r}"

    assert playback_state(page) == "playing", "toggling skip mid-play must not interrupt playback"
