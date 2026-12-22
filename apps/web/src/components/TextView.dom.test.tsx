import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Chunk, DocumentText } from "../api/types";
import { attachKeyboardShortcuts } from "../player/keyboardShortcuts";
import { TextView } from "./TextView";

// DOM-level characterisation of TextView: click-to-seek, active-sentence
// class/word highlight, auto-scroll targets, chapter switching, and the
// document-level shortcuts that run while the view is mounted.

const state = vi.hoisted(() => ({
  currentSentenceId: null as string | null,
  currentWordIndex: null as number | null,
  currentChunkId: null as string | null,
}));
const readerState = vi.hoisted(() => ({ chunks: [] as unknown[], focusMode: false, recenterNonce: 0, chapterNavNonce: 0, setVisibleChapter: (_id: string) => {}, followingPlayback: true, setFollowingPlayback: (on: boolean) => {
    readerState.followingPlayback = on;
  } }));
const player = vi.hoisted(() => ({
  seekToSentence: vi.fn(),
  isBlockSkipped: (_id: string) => false,
  wordsForChunk: (_id: string): unknown[] | undefined => undefined,
}));

vi.mock("../store/audio", () => ({
  useAudioStore: (selector: (s: typeof state) => unknown) => selector(state),
}));
vi.mock("../store/reader", () => ({
  useReaderStore: (selector: (s: typeof readerState) => unknown) => selector(readerState),
}));
vi.mock("../player/PlayerContext", () => ({ usePlayer: () => player }));

function makeText(): DocumentText {
  const blocks: DocumentText["blocks"] = [];
  let off = 0;
  for (const [ci, n] of [
    ["c1", 3],
    ["c2", 2],
  ] as const) {
    for (let i = 0; i < n; i++) {
      const id = `${ci}-b${i}`;
      const text = `Sentence ${id} here.`;
      blocks.push({
        id,
        chapter_id: ci,
        kind: "text",
        page: 1,
        skippable: false,
        text,
        char_start: off,
        char_end: off + text.length,
        sentences: [{ id: `${id}-s`, block_id: id, char_start: off, char_end: off + text.length }],
      });
      off += text.length + 1;
    }
  }
  return {
    title: "T",
    page_count: 1,
    chapters: [
      { id: "c1", index: 0, title: "One", level: 1, start_page: 1, block_ids: ["c1-b0", "c1-b1", "c1-b2"] },
      { id: "c2", index: 1, title: "Two", level: 1, start_page: 1, block_ids: ["c2-b0", "c2-b1"] },
    ],
    blocks,
  };
}

describe("TextView DOM behavior", () => {
  let root: Root;
  let container: HTMLDivElement;
  let scrollSpy: ReturnType<typeof vi.fn>;
  let original: typeof HTMLElement.prototype.scrollIntoView;
  const text = makeText();

  const render = (chapterId = "c1") =>
    act(async () => {
      root.render(<TextView text={text} chapterId={chapterId} />);
    });
  const scrolledSentenceIds = () =>
    scrollSpy.mock.contexts.map((el) => (el as HTMLElement).getAttribute("data-sentence-id"));

  beforeEach(() => {
    state.currentSentenceId = null;
    state.currentWordIndex = null;
    state.currentChunkId = null;
    readerState.chunks = [];
    readerState.focusMode = false;
    readerState.recenterNonce = 0;
    readerState.chapterNavNonce = 0;
    readerState.followingPlayback = true;
    player.seekToSentence.mockClear();
    player.wordsForChunk = () => undefined;
    container = document.createElement("div");
    container.className = "reader-column-wrap";
    document.body.appendChild(container);
    root = createRoot(container);
    original = HTMLElement.prototype.scrollIntoView;
    scrollSpy = vi.fn();
    HTMLElement.prototype.scrollIntoView = scrollSpy as unknown as typeof original;
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    HTMLElement.prototype.scrollIntoView = original;
  });

  it("renders the whole book with one sentence span each, and a break where a chapter starts", async () => {
    await render("c1");
    expect(container.querySelectorAll("[data-sentence-id]").length).toBe(5);
    const breaks = container.querySelectorAll(".chapter-break");
    expect(breaks.length).toBe(1);
    expect(breaks[0].nextElementSibling?.querySelector("[data-sentence-id]")?.getAttribute("data-sentence-id")).toBe("c2-b0-s");
    await render("c2");
    expect(container.querySelectorAll("[data-sentence-id]").length).toBe(5);
  });

  it("clicking a sentence seeks to it", async () => {
    await render();
    const el = container.querySelector<HTMLElement>('[data-sentence-id="c1-b1-s"]')!;
    act(() => el.click());
    expect(player.seekToSentence).toHaveBeenCalledWith("c1-b1-s");
  });

  it("clicking a word seeks with the clicked char offset and follows", async () => {
    await render();
    const el = container.querySelector<HTMLElement>('[data-sentence-id="c1-b1-s"]')!;
    const doc = document as unknown as { caretPositionFromPoint?: unknown };
    doc.caretPositionFromPoint = () => ({ offsetNode: el.firstChild, offset: 9 });
    readerState.followingPlayback = false;
    try {
      act(() => el.click());
    } finally {
      delete doc.caretPositionFromPoint;
    }
    // block c1-b1 starts at global offset 21 ("Sentence c1-b0 here." + 1)
    expect(player.seekToSentence).toHaveBeenCalledWith("c1-b1-s", 30);
    expect(readerState.followingPlayback).toBe(true);
  });

  it("ignores a click that ends a text selection", async () => {
    await render();
    const el = container.querySelector<HTMLElement>('[data-sentence-id="c1-b1-s"]')!;
    const range = document.createRange();
    range.selectNodeContents(el);
    window.getSelection()!.addRange(range);
    act(() => el.click());
    window.getSelection()!.removeAllRanges();
    expect(player.seekToSentence).not.toHaveBeenCalled();
  });

  it("gives only the active sentence the current-sentence class, and moves it", async () => {
    state.currentSentenceId = "c1-b0-s";
    await render();
    const cls = () => [...container.querySelectorAll(".current-sentence")].map((e) => e.getAttribute("data-sentence-id"));
    expect(cls()).toEqual(["c1-b0-s"]);
    state.currentSentenceId = "c1-b2-s";
    await render();
    expect(cls()).toEqual(["c1-b2-s"]);
  });

  it("highlights the current word inside the active sentence", async () => {
    const b = text.blocks[0];
    const chunk = {
      id: "ch0", index: 0, chapter_id: "c1", block_id: b.id, sentence_ids: ["c1-b0-s"],
      char_start: b.char_start, char_end: b.char_end, text: b.text, normalized_text: b.text,
      text_hash: "h", gap_before_ms: 0, is_heading: false,
    } as Chunk;
    readerState.chunks = [chunk];
    player.wordsForChunk = () => [
      { w: "Sentence", s: 0, e: 1, char_start: 0, char_end: 8 },
      { w: "c1-b0", s: 1, e: 2, char_start: 9, char_end: 14 },
    ];
    state.currentSentenceId = "c1-b0-s";
    state.currentWordIndex = 1;
    state.currentChunkId = "ch0";
    await render();
    expect(container.querySelectorAll(".word").length).toBe(2);
    expect(container.querySelector(".current-word")?.textContent).toBe("c1-b0");
  });

  it("multi-chunk sentence: highlights the PLAYING chunk's word, not the first chunk's", async () => {
    const b = text.blocks[0]; // "Sentence c1-b0 here." (one sentence)
    const mk = (id: string, i: number, cs: number, ce: number) =>
      ({
        id, index: i, chapter_id: "c1", block_id: b.id, sentence_ids: ["c1-b0-s"],
        char_start: cs, char_end: ce, text: b.text.slice(cs - b.char_start, ce - b.char_start),
        normalized_text: "", text_hash: "h", gap_before_ms: 0, is_heading: false,
      }) as Chunk;
    const k1 = mk("k1", 0, b.char_start, b.char_start + 9); // "Sentence "
    const k2 = mk("k2", 1, b.char_start + 9, b.char_end); // "c1-b0 here."
    readerState.chunks = [k1, k2];
    const words: Record<string, unknown[]> = {
      k1: [{ w: "Sentence", s: 0, e: 1, char_start: 0, char_end: 8 }],
      k2: [
        { w: "c1-b0", s: 0, e: 1, char_start: 0, char_end: 5 },
        { w: "here", s: 1, e: 2, char_start: 6, char_end: 10 },
      ],
    };
    player.wordsForChunk = (id) => words[id];
    state.currentSentenceId = "c1-b0-s";
    state.currentChunkId = "k2";
    state.currentWordIndex = 1;
    await render();
    const cur = container.querySelectorAll(".current-word");
    expect(cur.length).toBe(1);
    expect(cur[0].textContent).toBe("here");
    // Same index in the OTHER chunk must not light up.
    state.currentChunkId = "k1";
    state.currentWordIndex = 0;
    await render();
    expect(container.querySelector(".current-word")?.textContent).toBe("Sentence");
  });

  it("shows a code listing as it is, with nothing to click", async () => {
    const code = makeText();
    code.blocks[1] = { ...code.blocks[1], kind: "code", text: "if x:\n    go()", sentences: [], skippable: true };
    await act(async () => root.render(<TextView text={code} chapterId="c1" />));
    const pre = container.querySelector("pre.code-block");
    expect(pre?.textContent).toBe("if x:\n    go()");
    expect(pre?.querySelector(".sentence")).toBeNull();
  });

  describe("italic and bold", () => {
    // "Sentence c1-b0 here.": "ce c1-" is italic, "c1-b0 here" bold.
    const styled = makeText();
    styled.blocks[0].emphasis = [
      { start: 6, end: 12, style: "italic" },
      { start: 9, end: 19, style: "bold" },
    ];
    const show = () => act(async () => root.render(<TextView text={styled} chapterId="c1" />));
    const texts = (sel: string) => [...container.querySelectorAll(sel)].map((e) => e.textContent);
    const sentence = () => container.querySelector('[data-sentence-id="c1-b0-s"]')!;

    it("marks them up without changing the text", async () => {
      await show();
      expect(texts("em").join("")).toBe("ce c1-");
      expect(texts("strong").join("")).toBe("c1-b0 here");
      expect(sentence().textContent).toBe("Sentence c1-b0 here.");
    });

    it("keeps one highlighted word when a range starts in the middle of it", async () => {
      readerState.chunks = [{ id: "k1", char_start: 0, char_end: 20, sentence_ids: ["c1-b0-s"] }];
      player.wordsForChunk = () => [
        { w: "Sentence", s: 0, e: 1, char_start: 0, char_end: 8 },
        { w: "c1-b0", s: 1, e: 2, char_start: 9, char_end: 14 },
        { w: "here", s: 2, e: 3, char_start: 15, char_end: 19 },
      ];
      Object.assign(state, { currentSentenceId: "c1-b0-s", currentChunkId: "k1", currentWordIndex: 0 });
      await show();
      expect(texts(".current-word")).toEqual(["Sentence"]);
      expect(texts(".current-word em")).toEqual(["ce"]);
      state.currentWordIndex = 1;
      await show();
      expect(texts(".current-word")).toEqual(["c1-b0"]);
      expect(texts(".current-word strong").join("")).toBe("c1-b0");
      expect(sentence().textContent).toBe("Sentence c1-b0 here.");
    });
  });

  it("auto-scrolls the ACTIVE sentence's element into view, following playback", async () => {
    state.currentSentenceId = "c1-b0-s";
    await render();
    expect(scrolledSentenceIds()).toEqual(["c1-b0-s"]);
    state.currentSentenceId = "c1-b1-s";
    await render();
    expect(scrolledSentenceIds()).toEqual(["c1-b0-s", "c1-b1-s"]);
  });

  it("stops following after a touch scroll too", async () => {
    state.currentSentenceId = "c1-b0-s";
    await render();
    scrollSpy.mockClear();
    act(() => void container.dispatchEvent(new Event("touchmove", { bubbles: true })));
    state.currentSentenceId = "c1-b1-s";
    await render();
    expect(scrollSpy).not.toHaveBeenCalled();
  });

  it("follows the voice from one chapter into the next without a chapter switch", async () => {
    state.currentSentenceId = "c1-b2-s";
    await render("c1");
    scrollSpy.mockClear();
    state.currentSentenceId = "c2-b0-s";
    await render("c1");
    expect(scrolledSentenceIds()).toEqual(["c2-b0-s"]);
    expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ block: "center" }));
  });

  it("going to the voice's chapter while following scrolls to the sentence being read", async () => {
    const raf = vi.spyOn(globalThis, "requestAnimationFrame").mockImplementation((cb) => {
      (cb as FrameRequestCallback)(0);
      return 0;
    });
    try {
      state.currentSentenceId = "c2-b1-s";
      await render("c1");
      scrollSpy.mockClear();
      readerState.chapterNavNonce = 1;
      await render("c2");
      expect(scrolledSentenceIds()).toEqual(["c2-b1-s"]);
    } finally {
      raf.mockRestore();
    }
  });

  it("going to another chapter while not following opens it at its first block", async () => {
    state.currentSentenceId = "c1-b1-s";
    await render("c1");
    readerState.followingPlayback = false;
    scrollSpy.mockClear();
    readerState.chapterNavNonce = 1;
    await render("c2");
    const targets = scrollSpy.mock.contexts as HTMLElement[];
    expect(targets.length).toBeGreaterThan(0);
    expect(targets.every((el) => el.getAttribute("data-bi") === "3")).toBe(true);
    expect(scrollSpy).toHaveBeenCalledWith({ block: "start", behavior: "auto" });
  });

  it("a reported chapter change (scrolling) does not scroll anything", async () => {
    state.currentSentenceId = "c1-b1-s";
    await render("c1");
    readerState.followingPlayback = false;
    scrollSpy.mockClear();
    await render("c2"); // chapterNavNonce unchanged: setVisibleChapter
    expect(scrollSpy).not.toHaveBeenCalled();
  });

  it("keyboard shortcuts keep working while the view is mounted (document-level)", async () => {
    await render();
    const actions = {
      toggle: vi.fn(), seekRelativeSentence: vi.fn(), skip: vi.fn(), bookmark: vi.fn(), prevChapter: vi.fn(), nextChapter: vi.fn(),
      getSpeed: () => 1, setSpeed: vi.fn(), toggleHelp: vi.fn(), isHelpOpen: () => false, closeHelp: vi.fn(),
      toggleFocus: vi.fn(), isFocusMode: () => false, exitFocus: vi.fn(), toggleSidebar: vi.fn(),
    };
    const detach = attachKeyboardShortcuts(document, actions);
    const sentence = container.querySelector<HTMLElement>("[data-sentence-id]")!;
    const key = (k: string, init: KeyboardEventInit = {}) =>
      sentence.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true, ...init }));
    key(" ");
    key("ArrowRight");
    key("ArrowLeft");
    key("ArrowRight", { shiftKey: true });
    key("f");
    detach();
    expect(actions.toggle).toHaveBeenCalledTimes(1);
    expect(actions.seekRelativeSentence.mock.calls).toEqual([[1], [-1]]);
    expect(actions.nextChapter).toHaveBeenCalledTimes(1);
    expect(actions.toggleFocus).toHaveBeenCalledTimes(1);
  });
});
