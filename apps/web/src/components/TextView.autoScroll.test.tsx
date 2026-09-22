import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DocumentText } from "../api/types";
import { RESUME_FOLLOWING_IDLE_MS, TextView } from "./TextView";

// `vi.hoisted` so `state` exists before the hoisted `vi.mock` factories run;
// tests mutate it directly and re-render to simulate the audio store
// advancing `currentSentenceId` during playback.
const state = vi.hoisted(() => ({
  currentSentenceId: null as string | null,
  currentWordIndex: null as number | null,
}));
const readerState = vi.hoisted(() => ({ chunks: [] as unknown[], focusMode: false, recenterNonce: 0 }));

vi.mock("../store/audio", () => ({
  useAudioStore: (selector: (s: typeof state) => unknown) => selector(state),
}));
vi.mock("../store/reader", () => ({
  useReaderStore: (selector: (s: typeof readerState) => unknown) => selector(readerState),
}));
vi.mock("../player/PlayerContext", () => ({
  usePlayer: () => ({
    seekToSentence: vi.fn(),
    isBlockSkipped: () => false,
    wordsForChunk: () => undefined,
  }),
}));

/** Two single-sentence blocks in one chapter — enough to exercise
 * "current sentence changed" without needing real word timings. */
function makeText(): DocumentText {
  return {
    title: "Test",
    page_count: 1,
    chapters: [{ id: "c1", index: 0, title: "Chapter 1", level: 1, start_page: 1, block_ids: ["b1", "b2"] }],
    blocks: [
      {
        id: "b1",
        chapter_id: "c1",
        kind: "text",
        page: 1,
        skippable: false,
        text: "First sentence here.",
        char_start: 0,
        char_end: 21,
        sentences: [{ id: "s1", block_id: "b1", char_start: 0, char_end: 21 }],
      },
      {
        id: "b2",
        chapter_id: "c1",
        kind: "text",
        page: 1,
        skippable: false,
        text: "Second sentence here.",
        char_start: 21,
        char_end: 43,
        sentences: [{ id: "s2", block_id: "b2", char_start: 21, char_end: 43 }],
      },
    ],
  };
}

describe("TextView auto-scroll-to-follow (Spotify synced-lyrics style)", () => {
  let root: Root;
  let container: HTMLDivElement;
  let scrollSpy: ReturnType<typeof vi.fn>;
  let originalScrollIntoView: typeof HTMLElement.prototype.scrollIntoView;

  beforeEach(() => {
    vi.useFakeTimers();
    state.currentSentenceId = null;
    state.currentWordIndex = null;
    readerState.focusMode = false;
    readerState.recenterNonce = 0;
    // TextView locates its scroll container via `document.querySelector(
    // ".reader-column-wrap")` (the real one is a Reader.tsx-owned parent
    // div it doesn't render itself) -- give it one here.
    container = document.createElement("div");
    container.className = "reader-column-wrap";
    document.body.appendChild(container);
    root = createRoot(container);
    // jsdom doesn't implement `scrollIntoView` at all (not even a no-op),
    // so it's stubbed directly rather than spied on.
    originalScrollIntoView = HTMLElement.prototype.scrollIntoView;
    scrollSpy = vi.fn();
    HTMLElement.prototype.scrollIntoView = scrollSpy as unknown as typeof HTMLElement.prototype.scrollIntoView;
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
    HTMLElement.prototype.scrollIntoView = originalScrollIntoView;
    vi.useRealTimers();
  });

  it("lands on the current sentence instantly (behavior: auto) when a chapter opens", async () => {
    state.currentSentenceId = "s1";
    await act(async () => {
      root.render(<TextView text={makeText()} chapterId="c1" />);
    });

    expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ block: "center", behavior: "auto" }));
  });

  it("smooth-scrolls to follow later sentence changes during ordinary playback", async () => {
    state.currentSentenceId = "s1";
    await act(async () => {
      root.render(<TextView text={makeText()} chapterId="c1" />);
    });
    scrollSpy.mockClear();

    state.currentSentenceId = "s2";
    await act(async () => {
      root.render(<TextView text={makeText()} chapterId="c1" />);
    });

    expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ block: "center", behavior: "smooth" }));
  });

  it("stops following after a manual wheel scroll, then catches back up once idle", async () => {
    state.currentSentenceId = "s1";
    await act(async () => {
      root.render(<TextView text={makeText()} chapterId="c1" />);
    });
    scrollSpy.mockClear();

    // The user scrolls the reader themselves.
    act(() => {
      container.dispatchEvent(new Event("wheel", { bubbles: true }));
    });

    // Playback advances to the next sentence while the user is still
    // reading elsewhere -- must NOT fight them by scrolling.
    state.currentSentenceId = "s2";
    await act(async () => {
      root.render(<TextView text={makeText()} chapterId="c1" />);
    });
    expect(scrollSpy).not.toHaveBeenCalled();

    // Once the user has been idle for the resume window, following
    // catches back up to the (still current) sentence on its own.
    await act(async () => {
      vi.advanceTimersByTime(RESUME_FOLLOWING_IDLE_MS + 100);
    });
    expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ block: "center", behavior: "smooth" }));
  });

  it("a fresh wheel scroll before the idle window elapses pushes the resume out further", async () => {
    state.currentSentenceId = "s1";
    await act(async () => {
      root.render(<TextView text={makeText()} chapterId="c1" />);
    });
    act(() => {
      container.dispatchEvent(new Event("wheel", { bubbles: true }));
    });
    scrollSpy.mockClear();

    // Half the idle window elapses, then the user scrolls again.
    await act(async () => {
      vi.advanceTimersByTime(RESUME_FOLLOWING_IDLE_MS / 2);
    });
    act(() => {
      container.dispatchEvent(new Event("wheel", { bubbles: true }));
    });

    // The original timer's deadline has now passed, but the resume
    // should NOT have fired yet -- it was pushed out by the second scroll.
    await act(async () => {
      vi.advanceTimersByTime(RESUME_FOLLOWING_IDLE_MS / 2 + 50);
    });
    expect(scrollSpy).not.toHaveBeenCalled();

    await act(async () => {
      vi.advanceTimersByTime(RESUME_FOLLOWING_IDLE_MS);
    });
    expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ block: "center", behavior: "smooth" }));
  });

  it("resets following on a fresh chapter even if the previous chapter was paused", async () => {
    state.currentSentenceId = "s1";
    await act(async () => {
      root.render(<TextView text={makeText()} chapterId="c1" />);
    });
    act(() => {
      container.dispatchEvent(new Event("wheel", { bubbles: true }));
    });
    scrollSpy.mockClear();

    // A different chapter opens (e.g. the user clicked ahead in the
    // sidebar) -- the new chapter's initial land must not be suppressed
    // by the old chapter's manual-scroll pause.
    const text = makeText();
    text.chapters.push({ id: "c2", index: 1, title: "Chapter 2", level: 1, start_page: 2, block_ids: ["b3"] });
    text.blocks.push({
      id: "b3",
      chapter_id: "c2",
      kind: "text",
      page: 2,
      skippable: false,
      text: "Third sentence here.",
      char_start: 43,
      char_end: 64,
      sentences: [{ id: "s3", block_id: "b3", char_start: 43, char_end: 64 }],
    });
    state.currentSentenceId = "s3";
    await act(async () => {
      root.render(<TextView text={text} chapterId="c2" />);
    });

    expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ block: "center", behavior: "auto" }));
  });

  it("re-centres on the focus-mode toggle, which reflows the column under the reader", async () => {
    const rafSpy = vi.spyOn(globalThis, "requestAnimationFrame").mockImplementation((cb) => {
      (cb as FrameRequestCallback)(0);
      return 0;
    });
    try {
      state.currentSentenceId = "s1";
      await act(async () => {
        root.render(<TextView text={makeText()} chapterId="c1" />);
      });
      scrollSpy.mockClear();

      // The user reads ahead, so ordinary sentence-change follow is paused...
      await act(async () => {
        container.dispatchEvent(new Event("wheel"));
      });
      // ...but toggling focus mode moves the text out from under them, so
      // it must re-centre anyway, and resume following.
      readerState.focusMode = true;
      await act(async () => {
        root.render(<TextView text={makeText()} chapterId="c1" />);
      });

      expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ block: "center", behavior: "auto" }));
    } finally {
      rafSpy.mockRestore();
    }
  });

  it("re-centres on a recenterNonce bump even while a manual scroll has paused following", async () => {
    const rafSpy = vi.spyOn(globalThis, "requestAnimationFrame").mockImplementation((cb) => {
      (cb as FrameRequestCallback)(0);
      return 0;
    });
    try {
      state.currentSentenceId = "s1";
      await act(async () => {
        root.render(<TextView text={makeText()} chapterId="c1" />);
      });

      // The user scrolls away, then presses the player bar's re-centre
      // button (`player.recenter()` -> `requestRecenter()`).
      act(() => {
        container.dispatchEvent(new Event("wheel", { bubbles: true }));
      });
      scrollSpy.mockClear();
      readerState.recenterNonce = 1;
      await act(async () => {
        root.render(<TextView text={makeText()} chapterId="c1" />);
      });
      expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ block: "center", behavior: "smooth" }));

      // Following resumed, so ordinary playback follows again immediately
      // -- without waiting out the rest of the manual-scroll pause.
      scrollSpy.mockClear();
      state.currentSentenceId = "s2";
      await act(async () => {
        root.render(<TextView text={makeText()} chapterId="c1" />);
      });
      expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ block: "center", behavior: "smooth" }));
    } finally {
      rafSpy.mockRestore();
    }
  });
});
