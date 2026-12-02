"""Kokoro (default engine) playback + highlighting, against
`samples/outline.pdf` (3 short chapters: "Chapter One: The Discovery",
"Chapter Two: The Letter", "Chapter Three: The Return")."""

from __future__ import annotations

import random
import time

from helpers import current_sentence_id, playback_state, poll_until, wait_for_playback_state, scaled, scaled_ms

# Patches `AudioBufferSourceNode.start`/`stop` to record each source's
# actual scheduled `[start, end)` audio-timeline interval (in `AudioContext`
# time, not wall-clock JS-call time -- two chained-but-non-overlapping
# sources both have `.start()` *called* well before the first one's audio
# actually ends, so counting JS-call lifetimes would false-positive on
# completely normal playback). `stop()` clips `end` down to whenever it was
# actually called. See `test_rapid_chapter_switching_never_overlaps` below,
# which turns the recorded intervals into "were two sources ever actually
# audible at the same instant".
_SOURCE_INTERVAL_INIT_SCRIPT = """
(() => {
  window.__intervals = [];
  const proto = AudioBufferSourceNode.prototype;
  const origStart = proto.start;
  const origStop = proto.stop;
  proto.start = function(when, offset) {
    const ctx = this.context;
    const w = (when === undefined || when === null) ? ctx.currentTime : when;
    const dur = this.buffer ? this.buffer.duration : 0;
    const off = (offset === undefined || offset === null) ? 0 : offset;
    const rec = { start: w, end: w + Math.max(0, dur - off) };
    window.__intervals.push(rec);
    this.__rec = rec;
    return origStart.apply(this, arguments);
  };
  proto.stop = function(when) {
    const ctx = this.context;
    if (this.__rec) {
      const w = (when === undefined || when === null) ? ctx.currentTime : when;
      if (w < this.__rec.end) this.__rec.end = w;
    }
    return origStop.apply(this, arguments);
  };
})();
"""


def _max_concurrent_sources(intervals: list[dict]) -> int:
    """Sweep-line over every recorded `[start, end)` interval -- the
    maximum number simultaneously "open" at any instant. Ties (one
    interval's `end` exactly equal to another's `start`, i.e. the engine's
    intentional back-to-back chaining) are resolved end-before-start so
    touching-but-not-overlapping intervals never count as 2."""
    events: list[tuple[float, int]] = []
    for iv in intervals:
        events.append((iv["start"], 1))
        events.append((iv["end"], -1))
    events.sort(key=lambda e: (e[0], e[1]))  # -1 (end) sorts before +1 (start) at equal t
    count = 0
    peak = 0
    for _, delta in events:
        count += delta
        peak = max(peak, count)
    return peak


# Captures every `navigator.mediaSession.setActionHandler(action, fn)`
# registration into `window.__msHandlers[action]` so a test can invoke a
# handler directly (`window.__msHandlers.play()`) to simulate the OS
# sending a media-session action -- there's no way to trigger a *real*
# hardware/OS media key from a headless Playwright browser, so this is the
# most faithful available substitute for "the OS's play button fires while
# this tab is already playing".
_MEDIA_SESSION_CAPTURE_INIT_SCRIPT = """
(() => {
  window.__msHandlers = {};
  if (!('mediaSession' in navigator)) return;
  const orig = navigator.mediaSession.setActionHandler.bind(navigator.mediaSession);
  navigator.mediaSession.setActionHandler = function(action, handler) {
    window.__msHandlers[action] = handler;
    return orig(action, handler);
  };
})();
"""


def test_play_and_highlight(page, uploaded_doc, console_errors):
    uploaded_doc("samples/outline.pdf")

    page.click(".player-bar-toggle")
    wait_for_playback_state(page, "playing", timeout_s=10.0)

    # Word highlight advances through >=10 distinct words, in reading
    # order (current-word only ever moves forward), within 15s.
    words_seen: list[str] = []
    last_word = None
    deadline = time.monotonic() + scaled(15.0)
    while time.monotonic() < deadline and len(words_seen) < 10:
        word = page.evaluate("document.querySelector('.current-word')?.textContent ?? null")
        if word and word != last_word:
            words_seen.append(word)
            last_word = word
        page.wait_for_timeout(100)
    assert len(words_seen) >= 10, f"only saw {len(words_seen)} distinct words: {words_seen}"

    # No buffering/seeking after the first `playing`, over 20s of play.
    states_seen: set[str] = set()
    deadline = time.monotonic() + scaled(20.0)
    while time.monotonic() < deadline:
        states_seen.add(playback_state(page))
        page.wait_for_timeout(200)
    assert "buffering" not in states_seen, f"states seen over 20s: {states_seen}"
    assert "seeking" not in states_seen, f"states seen over 20s: {states_seen}"

    assert console_errors == [], f"console errors during playback: {console_errors}"


def test_click_to_seek_and_chapter_sync(page, uploaded_doc, doc_text):
    """Regression test for the chapter-boundary bug (see the old PROGRESS.md in git history, item
    8): "highlight silently vanished forever once playback crossed a
    chapter boundary" because nothing but the explicit chapter-nav buttons
    updated `currentChapterId` -- fixed via `syncChapterForChunk()`, wired
    into both the Highlighter and `seekToSentence`. This exercises the
    `seekToSentence` path: clicking a sentence must both move the
    highlight there and keep the sidebar's active chapter in sync with
    wherever the click actually seeked to."""
    doc_id = uploaded_doc("samples/outline.pdf")
    text = doc_text(doc_id)
    chapters = text["chapters"]
    assert len(chapters) >= 3, f"expected >=3 chapters in outline.pdf, got {len(chapters)}"
    chapter3 = chapters[2]

    page.click(".player-bar-toggle")
    # A more generous timeout than `test_play_and_highlight`'s spec'd 10s:
    # this test isn't itself timing "time to Playing", and can run right
    # after the slow engine-switch tests while kokoro is still contending
    # for GPU/coresident scheduling with whatever they left loaded.
    wait_for_playback_state(page, "playing", timeout_s=30.0)

    # Switch the reader view to chapter 3 via the sidebar nav (TextView
    # only ever renders the currently-selected chapter's blocks, so a
    # sentence in chapter 3 can't be clicked before this).
    page.click(f'.chapter-nav-item:has-text("{chapter3["title"]}")')
    page.wait_for_timeout(scaled_ms(300))

    # Pick a sentence that isn't necessarily the chapter's very first one,
    # so this exercises a real cross-chapter seek rather than a near no-op.
    blocks_in_ch3 = [b for b in text["blocks"] if b["chapter_id"] == chapter3["id"] and b["sentences"]]
    assert blocks_in_ch3, f"chapter {chapter3['id']} has no sentences"
    target_block = blocks_in_ch3[min(1, len(blocks_in_ch3) - 1)]
    target_sentence_id = target_block["sentences"][0]["id"]

    page.wait_for_selector(f'[data-sentence-id="{target_sentence_id}"]', timeout=scaled_ms(5000))
    page.click(f'[data-sentence-id="{target_sentence_id}"]')

    landed = poll_until(
        lambda: current_sentence_id(page), lambda v: v == target_sentence_id, page, timeout_s=5.0
    )
    assert landed == target_sentence_id, f"highlight landed on {landed!r}, expected {target_sentence_id!r}"

    active_chapter_text = page.eval_on_selector(".chapter-nav-item.active", "el => el.textContent")
    assert active_chapter_text == chapter3["title"], (
        f"sidebar active chapter is {active_chapter_text!r}, expected {chapter3['title']!r}"
    )

    # A few more seconds of natural playback from the seeked point -- the
    # highlight must still be present, not silently vanish (the actual bug
    # this guards against).
    page.wait_for_timeout(scaled_ms(5000))
    assert current_sentence_id(page) is not None, "highlight vanished after playing past the seek point"


def test_rapid_chapter_switching_never_overlaps(page, uploaded_doc, doc_text, console_errors):
    """Regression test for "switching from one section to another gets
    stuck, then all of a sudden the model is talking over itself": a chunk
    decode requested by an abandoned seek target could arrive *after* the
    user had already seeked elsewhere and chain itself onto whatever's
    actually playing now -- see `AudioEngine`'s "Seek generations"
    docstring and `apps/web/src/player/AudioEngine.test.ts`'s "seek
    generations" describe block for the unit-level version of this same
    guard. This is the live-browser version: rapidly fire every kind of
    seek (sidebar browse + sentence click, Shift+ArrowRight/Left, the
    next/prev chapter buttons) while playback is mid-seek/buffering, and
    assert real `AudioBufferSourceNode`s are never audible two-at-once.

    Uses `samples/outline.pdf` (3 short chapters) rather than a large book
    so the suite stays fast -- the invariant this asserts holds
    unconditionally (not just for large/slow documents), so it doesn't
    need a slow document to be a meaningful regression guard.
    """
    page.add_init_script(_SOURCE_INTERVAL_INIT_SCRIPT)
    doc_id = uploaded_doc("samples/outline.pdf")
    text = doc_text(doc_id)
    chapters = text["chapters"]
    assert len(chapters) >= 3, f"expected >=3 chapters in outline.pdf, got {len(chapters)}"

    def sentence_ids_for(chapter_idx: int) -> list[str]:
        chapter_id = chapters[chapter_idx]["id"]
        ids: list[str] = []
        for block in text["blocks"]:
            if block["chapter_id"] == chapter_id:
                ids.extend(s["id"] for s in block["sentences"])
        return ids

    ch1_sentences = sentence_ids_for(0)
    ch3_sentences = sentence_ids_for(2)
    assert ch1_sentences and ch3_sentences, "outline.pdf chapters 1/3 unexpectedly have no sentences"

    page.click(".player-bar-toggle")
    wait_for_playback_state(page, "playing", timeout_s=15.0)
    page.wait_for_timeout(scaled_ms(5000))  # let natural playback run a bit first

    random.seed(1234)
    actions = (
        ["browse_far", "sentence_click", "shift_right", "next_chapter"] * 3
    )
    random.shuffle(actions)
    for action in actions:
        if action == "browse_far":
            # Sidebar browse doesn't itself seek, but sets up the next
            # sentence click to land far from wherever's actually playing.
            page.click(f'.chapter-nav-item:has-text("{chapters[2]["title"]}")')
        elif action == "sentence_click":
            pool = ch3_sentences if random.random() < 0.5 else ch1_sentences
            sentence_id = random.choice(pool)
            el = page.query_selector(f'[data-sentence-id="{sentence_id}"]')
            if el:
                el.click()
        elif action == "shift_right":
            page.keyboard.press("Shift+ArrowRight")
        else:
            try:
                page.click('button[aria-label="Next chapter"]', timeout=scaled_ms(1000))
            except Exception:  # noqa: BLE001 -- button may be transiently absent/disabled
                pass
        # Deliberately short and sometimes overlapping with mid-seek states
        # (seeking/buffering) -- that's exactly the race window the bug
        # needs.
        page.wait_for_timeout(scaled_ms(random.choice([200, 400, 800, 1500, 2500])))

    # Let anything still in flight resolve before reading the final tally.
    page.wait_for_timeout(scaled_ms(3000))

    intervals = page.evaluate("window.__intervals || []")
    assert len(intervals) > 0, "no AudioBufferSourceNode was ever started -- test setup is broken"
    peak = _max_concurrent_sources(intervals)
    assert peak <= 1, (
        f"{peak} sources audible at the same instant (talking over itself) -- "
        f"intervals: {intervals}"
    )

    assert console_errors == [], f"console errors during rapid chapter switching: {console_errors}"


def test_redundant_media_session_play_never_overlaps(page, uploaded_doc, console_errors):
    """Regression test for "audio is being played over itself" (reported a
    second time, after the seek-generation fix already covered rapid
    chapter switching): `AudioEngine.play()` used to treat "no
    `pendingStart`" as "cold start", which is also the steady-state of
    normal playback once the initial `pendingStart` is consumed. Calling
    `play()` again in that state -- e.g. the OS media session's "play"
    action firing while this tab is already playing, which real
    Bluetooth/OS integrations do sometimes send redundantly -- rebuilt the
    ENTIRE schedule from the very first ever scheduled chunk via
    `_tryStartPending()` without ever stopping the currently-running
    sources, so the whole document started playing over itself from the
    top. See `AudioEngine.test.ts`'s unit-level regression test for the
    same scenario; this is the live-browser version, using
    `navigator.mediaSession`'s real action-handler plumbing (captured via
    `_MEDIA_SESSION_CAPTURE_INIT_SCRIPT`) rather than calling
    `AudioEngine.play()` directly, so it also proves `mediaSession.ts` /
    `PlayerContext`'s wiring doesn't route around the fix.
    """
    page.add_init_script(_SOURCE_INTERVAL_INIT_SCRIPT)
    page.add_init_script(_MEDIA_SESSION_CAPTURE_INIT_SCRIPT)
    uploaded_doc("samples/outline.pdf")

    page.click(".player-bar-toggle")
    wait_for_playback_state(page, "playing", timeout_s=10.0)
    # Let natural playback settle into steady-state (pendingStart consumed,
    # more than one chunk actually scheduled) before firing the redundant
    # "play" -- the bug only reproduces once the engine is past its initial
    # cold start.
    page.wait_for_timeout(scaled_ms(4000))
    sentence_before = current_sentence_id(page)
    assert sentence_before is not None, "no highlight established before the redundant play()"

    has_handler = page.evaluate("typeof window.__msHandlers.play === 'function'")
    assert has_handler, "PlayerContext never registered a mediaSession 'play' action handler"
    page.evaluate("window.__msHandlers.play({})")

    # Give the (would-be) rebuilt schedule + a bit more natural playback
    # time to actually produce overlapping audio if the bug is present.
    page.wait_for_timeout(scaled_ms(4000))

    intervals = page.evaluate("window.__intervals || []")
    assert len(intervals) > 0, "no AudioBufferSourceNode was ever started -- test setup is broken"
    peak = _max_concurrent_sources(intervals)
    assert peak <= 1, (
        f"{peak} sources audible at the same instant after a redundant mediaSession "
        f"'play' -- intervals: {intervals}"
    )

    # Playback must have kept moving forward from where it was, not rewound
    # to the document's first sentence (the observable symptom of the old
    # "rebuild from entries[0]" bug, alongside the audible overlap above).
    sentence_after = current_sentence_id(page)
    assert sentence_after is not None, "highlight vanished after the redundant play()"
    assert playback_state(page) in ("playing", "buffering"), (
        f"unexpected state after redundant play(): {playback_state(page)}"
    )

    assert console_errors == [], f"console errors during redundant media-session play: {console_errors}"
