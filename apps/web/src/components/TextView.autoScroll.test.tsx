import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DocumentText } from "../api/types";
import { TextView } from "./TextView";

// `vi.hoisted` so `state` exists before the hoisted `vi.mock` factories run;
// tests mutate it directly and re-render to simulate the audio store
// advancing `currentSentenceId` during playback.
const state = vi.hoisted(() => ({
  currentSentenceId: null as string | null,
  currentWordIndex: null as number | null,
  currentChunkId: null as string | null,
}));
const spoken = vi.hoisted(() => ({ words: undefined as unknown[] | undefined }));
const readerState = vi.hoisted(() => ({ chunks: [] as unknown[], focusMode: false,
  recenterNonce: 0, chapterNavNonce: 0, setVisibleChapter: (_id: string) => {},
  followingPlayback: true,
  setFollowingPlayback: (on: boolean) => {
    readerState.followingPlayback = on;
  },
}));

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
    wordsForChunk: () => spoken.words,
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

let inFrame = false;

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
    readerState.chapterNavNonce = 0;
    readerState.followingPlayback = true;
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

  it("stops following after a manual wheel scroll, and never resumes on its own", async () => {
    state.currentSentenceId = "s1";
    await act(async () => {
      root.render(<TextView text={makeText()} chapterId="c1" />);
    });
    scrollSpy.mockClear();

    act(() => {
      container.dispatchEvent(new Event("wheel", { bubbles: true }));
    });
    expect(readerState.followingPlayback).toBe(false);

    state.currentSentenceId = "s2";
    await act(async () => {
      root.render(<TextView text={makeText()} chapterId="c1" />);
    });
    expect(scrollSpy).not.toHaveBeenCalled();

    // No idle timer any more: a long wait changes nothing.
    await act(async () => {
      vi.advanceTimersByTime(60_000);
    });
    expect(scrollSpy).not.toHaveBeenCalled();
    expect(readerState.followingPlayback).toBe(false);
  });

  it("stops following on scrolling keys, but not on other keys", async () => {
    state.currentSentenceId = "s1";
    await act(async () => {
      root.render(<TextView text={makeText()} chapterId="c1" />);
    });
    act(() => {
      container.dispatchEvent(new KeyboardEvent("keydown", { key: "a", bubbles: true }));
    });
    expect(readerState.followingPlayback).toBe(true);
    act(() => {
      container.dispatchEvent(new KeyboardEvent("keydown", { key: "PageDown", bubbles: true }));
    });
    expect(readerState.followingPlayback).toBe(false);
  });

  it("lands again, following, when another book opens even if the previous one was paused", async () => {
    state.currentSentenceId = "s1";
    await act(async () => {
      root.render(<TextView text={makeText()} chapterId="c1" docId="d1" />);
    });
    act(() => {
      container.dispatchEvent(new Event("wheel", { bubbles: true }));
    });
    scrollSpy.mockClear();

    state.currentSentenceId = "s2";
    await act(async () => {
      root.render(<TextView text={makeText()} chapterId="c1" docId="d2" />);
    });

    expect(readerState.followingPlayback).toBe(true);
    expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ block: "center", behavior: "auto" }));
  });

  it("re-centres on the focus-mode toggle, which reflows the column under the reader", async () => {
    const rafSpy = vi.spyOn(globalThis, "requestAnimationFrame").mockImplementation((cb) => {
      // Runs at once; not the frames it asks for in turn (a place that is held).
      if (!inFrame) {
        inFrame = true;
        (cb as FrameRequestCallback)(0);
        inFrame = false;
      }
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
      // Runs at once; not the frames it asks for in turn (a place that is held).
      if (!inFrame) {
        inFrame = true;
        (cb as FrameRequestCallback)(0);
        inFrame = false;
      }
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

      // Following resumed, so ordinary playback follows again immediately.
      expect(readerState.followingPlayback).toBe(true);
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

  describe("in a sentence taller than the window", () => {
    const rect = (top: number, height: number) => ({ top, bottom: top + height, height, left: 0, right: 0, width: 0 }) as DOMRect;
    /** Where the word being read is; the window shows 0 to 500. */
    let wordTop = 0;
    const target = () => scrollSpy.mock.contexts.at(-1) as HTMLElement;
    const render = () => act(async () => root.render(<TextView text={makeText()} chapterId="c1" />));

    beforeEach(() => {
      readerState.chunks = [{ id: "k1", char_start: 21, char_end: 43 }];
      spoken.words = [
        { char_start: 0, char_end: 6, s: 0, e: 1 },
        { char_start: 7, char_end: 15, s: 1, e: 2 },
      ];
      Object.defineProperty(container, "clientHeight", { value: 500 });
      vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
        if (this.dataset.sentenceId === "s2") return rect(0, 3000);
        return this.classList.contains("current-word") ? rect(wordTop, 20) : rect(0, this === container ? 500 : 20);
      });
    });
    afterEach(() => {
      vi.restoreAllMocks();
      readerState.chunks = [];
      spoken.words = undefined;
      state.currentChunkId = null;
    });

    const open = async () => {
      state.currentSentenceId = "s1";
      await render();
      await act(async () => void vi.advanceTimersByTime(4000)); // landed
      scrollSpy.mockClear();
    };
    const say = (index: number | null, top: number) => {
      Object.assign(state, { currentSentenceId: "s2", currentChunkId: "k1", currentWordIndex: index });
      wordTop = top;
      return render();
    };

    it("goes to the spoken word, not to the middle of the sentence", async () => {
      await open();
      await say(0, 100);
      expect(target().textContent).toBe("Second");
      expect(scrollSpy).toHaveBeenLastCalledWith({ block: "center", behavior: "smooth" });
    });

    it("goes to its start while no word is known", async () => {
      await open();
      await say(null, 0);
      expect(target().dataset.sentenceId).toBe("s2");
      expect(scrollSpy).toHaveBeenLastCalledWith({ block: "start", behavior: "smooth" });
    });

    it("goes along when the word leaves the window, unless the reader scrolled away", async () => {
      await open();
      await say(0, 100);
      scrollSpy.mockClear();
      await say(1, 300);
      expect(scrollSpy).not.toHaveBeenCalled();
      await say(0, 490);
      expect(target().classList.contains("current-word")).toBe(true);
      act(() => void container.dispatchEvent(new Event("wheel", { bubbles: true })));
      scrollSpy.mockClear();
      await say(1, 700);
      expect(scrollSpy).not.toHaveBeenCalled();
    });
  });
});
