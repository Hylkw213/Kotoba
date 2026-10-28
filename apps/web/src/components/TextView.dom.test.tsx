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
}));
const readerState = vi.hoisted(() => ({ chunks: [] as unknown[], focusMode: false, recenterNonce: 0 }));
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
    readerState.chunks = [];
    readerState.focusMode = false;
    readerState.recenterNonce = 0;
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

  it("renders only the chapter's blocks with one sentence span each", async () => {
    await render("c1");
    expect(container.querySelectorAll("[data-sentence-id]").length).toBe(3);
    await render("c2");
    const ids = [...container.querySelectorAll("[data-sentence-id]")].map((e) => e.getAttribute("data-sentence-id"));
    expect(ids).toEqual(["c2-b0-s", "c2-b1-s"]);
  });

  it("clicking a sentence seeks to it", async () => {
    await render();
    const el = container.querySelector<HTMLElement>('[data-sentence-id="c1-b1-s"]')!;
    act(() => el.click());
    expect(player.seekToSentence).toHaveBeenCalledWith("c1-b1-s");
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
    await render();
    expect(container.querySelectorAll(".word").length).toBe(2);
    expect(container.querySelector(".current-word")?.textContent).toBe("c1-b0");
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

  it("chapter navigation: switching chapter with its first sentence active lands on it", async () => {
    state.currentSentenceId = "c1-b2-s";
    await render("c1");
    scrollSpy.mockClear();
    state.currentSentenceId = "c2-b0-s";
    await render("c2");
    expect(scrolledSentenceIds()).toEqual(["c2-b0-s"]);
    expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ behavior: "auto", block: "center" }));
  });

  it("browsing a chapter with no active sentence in it does not scroll to a sentence", async () => {
    state.currentSentenceId = "c1-b1-s";
    await render("c1");
    scrollSpy.mockClear();
    await render("c2");
    expect(scrollSpy).not.toHaveBeenCalled();
    expect(container.querySelectorAll("[data-sentence-id]").length).toBe(2);
  });

  it("keyboard shortcuts keep working while the view is mounted (document-level)", async () => {
    await render();
    const actions = {
      toggle: vi.fn(), seekRelativeSentence: vi.fn(), prevChapter: vi.fn(), nextChapter: vi.fn(),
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
