import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DocumentText } from "../api/types";
import { TextView } from "./TextView";
import { useLearningStore } from "../store/learning";
import { useReadingStore } from "../store/reading";
import { buildOffsets, estimateBlockHeight, indexAtOffset, mergeIntervals, visibleRange } from "./virtualWindow";

const state = vi.hoisted(() => ({ currentSentenceId: null as string | null, currentWordIndex: null as number | null }));
const readerState = vi.hoisted(() => ({ chunks: [] as unknown[], focusMode: false, recenterNonce: 0, chapterNavNonce: 0, setVisibleChapter: (_id: string) => {}, followingPlayback: true, setFollowingPlayback: () => {} }));
const player = vi.hoisted(() => ({
  seekToSentence: vi.fn(),
  isBlockSkipped: (_id: string) => false,
  wordsForChunk: (_id: string): unknown[] | undefined => undefined,
}));
vi.mock("../store/audio", () => ({ useAudioStore: (sel: (s: typeof state) => unknown) => sel(state) }));
vi.mock("../store/reader", () => ({ useReaderStore: (sel: (s: typeof readerState) => unknown) => sel(readerState) }));
vi.mock("../player/PlayerContext", () => ({ usePlayer: () => player }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const N = 2000;
function bigText(): DocumentText {
  const blocks: DocumentText["blocks"] = [];
  for (let i = 0; i < N; i++) {
    const text = `Block ${i}.`;
    blocks.push({
      id: `b${i}`, chapter_id: "c1", kind: "text", page: 1, skippable: false, text,
      char_start: i * 20, char_end: i * 20 + text.length,
      sentences: [{ id: `s${i}`, block_id: `b${i}`, char_start: i * 20, char_end: i * 20 + text.length }],
    });
  }
  blocks.push({
    id: "x0", chapter_id: "c2", kind: "text", page: 1, skippable: false, text: "Other.",
    char_start: 99999, char_end: 100005,
    sentences: [{ id: "sx0", block_id: "x0", char_start: 99999, char_end: 100005 }],
  });
  return {
    title: "T", page_count: 1, blocks,
    chapters: [
      { id: "c1", index: 0, title: "1", level: 1, start_page: 1, block_ids: blocks.slice(0, N).map((b) => b.id) },
      { id: "c2", index: 1, title: "2", level: 1, start_page: 1, block_ids: ["x0"] },
    ],
  };
}

describe("virtualWindow helpers", () => {
  it("indexAtOffset / visibleRange / mergeIntervals", () => {
    const off = buildOffsets([10, 10, 10, 10, 10]);
    expect(indexAtOffset(off, -5)).toBe(0);
    expect(indexAtOffset(off, 25)).toBe(2);
    expect(indexAtOffset(off, 9999)).toBe(4);
    expect(visibleRange(off, 20, 10, 0)).toEqual([2, 3]);
    expect(mergeIntervals([0, 1], [4, 2, undefined], 5)).toEqual([[0, 2], [4, 4]]);
    expect(mergeIntervals([0, 1], [2], 5)).toEqual([[0, 2]]);
    expect(mergeIntervals([3, 9], [], 5)).toEqual([[3, 4]]);
  });
  it("estimates grow with text length", () => {
    const mk = (n: number) => ({ kind: "text", text: "a".repeat(n) }) as never;
    expect(estimateBlockHeight(mk(2000), 620)).toBeGreaterThan(estimateBlockHeight(mk(20), 620));
    // Larger text, and more space between the lines (reading settings).
    expect(estimateBlockHeight(mk(2000), 620, 2)).toBeGreaterThan(3 * estimateBlockHeight(mk(2000), 620));
    expect(estimateBlockHeight(mk(2000), 620, 1, 2)).toBeGreaterThan(estimateBlockHeight(mk(2000), 620));
  });
});

const layout = { blockRect: null as null | ((i: number) => DOMRect), pitch: 0 };

describe("TextView windowing", () => {
  let root: Root;
  let container: HTMLDivElement;
  let scrollSpy: ReturnType<typeof vi.fn>;
  let original: typeof HTMLElement.prototype.scrollIntoView;
  const text = bigText();
  const render = (chapterId = "c1") =>
    act(async () => {
      root.render(<TextView text={text} chapterId={chapterId} />);
    });
  const mounted = () =>
    [...container.querySelectorAll("[data-bi]")].map((e) => Number(e.getAttribute("data-bi")));
  const est = estimateBlockHeight(text.blocks[0], 0);

  beforeEach(() => {
    Object.assign(state, { currentSentenceId: null, currentWordIndex: null });
    readerState.focusMode = false;
    readerState.followingPlayback = true;
    readerState.recenterNonce = 0;
    readerState.chapterNavNonce = 0;
    container = document.createElement("div");
    container.className = "reader-column-wrap";
    Object.defineProperty(container, "clientHeight", { configurable: true, value: 800 });
    document.body.appendChild(container);
    root = createRoot(container);
    // jsdom has no layout: emulate the column moving up as the container
    // scrolls (blocks report 0 height = "unmeasured" unless a test overrides).
    layout.blockRect = null;
    layout.pitch = 0;
    // Block extents are measured as the offsetTop delta between consecutive
    // wrappers; jsdom's offsetTop is always 0, so emulate it.
    vi.spyOn(HTMLElement.prototype, "offsetTop", "get").mockImplementation(function (this: HTMLElement) {
      const bi = this.getAttribute("data-bi");
      return bi !== null && layout.pitch > 0 ? Number(bi) * layout.pitch : 0;
    });
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
      if (this.classList?.contains("reader-column")) return new DOMRect(0, -container.scrollTop, 620, 0);
      const bi = this.getAttribute?.("data-bi");
      if (bi !== null && bi !== undefined && layout.blockRect) return layout.blockRect(Number(bi));
      return new DOMRect(0, 0, 620, 0);
    });
    original = HTMLElement.prototype.scrollIntoView;
    scrollSpy = vi.fn();
    HTMLElement.prototype.scrollIntoView = scrollSpy as unknown as typeof original;
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    HTMLElement.prototype.scrollIntoView = original;
    useReadingStore.getState().resetReading();
    vi.restoreAllMocks();
  });

  it("mounts only a small window of a 2000-block chapter, with spacers for the rest", async () => {
    await render();
    const m = mounted();
    expect(m.length).toBeGreaterThan(0);
    expect(m.length).toBeLessThan(80);
    expect(m[0]).toBe(0);
    const column = container.querySelector<HTMLElement>(".reader-column")!;
    const spacerH = [...column.children]
      .filter((c) => !c.hasAttribute("data-bi"))
      .reduce((sum, c) => sum + parseFloat((c as HTMLElement).style.height), 0);
    // The whole book: chapter 2's block follows chapter 1's.
    expect(spacerH).toBeCloseTo((N + 1 - m.length) * est, 0);
  });

  it("always mounts the active block, even far outside the viewport, and scrolls to it", async () => {
    state.currentSentenceId = "s1500";
    await render();
    expect(mounted()).toContain(1500);
    expect(mounted()).toContain(0);
    expect(container.querySelector('[data-sentence-id="s1500"]')).not.toBeNull();
    expect(scrollSpy.mock.contexts.map((e) => (e as HTMLElement).getAttribute("data-sentence-id"))).toEqual(["s1500"]);
  });

  it("keeps the sentence being read in view when the text size changes", async () => {
    state.currentSentenceId = "s1500";
    await render();
    await act(async () => void (await new Promise((r) => setTimeout(r, 400)))); // landed
    scrollSpy.mockClear();
    await act(async () => {
      useReadingStore.getState().setReading({ size: 150 });
      await new Promise((r) => requestAnimationFrame(r));
    });
    expect(scrollSpy.mock.contexts.map((e) => (e as HTMLElement).getAttribute("data-sentence-id"))).toContain("s1500");
    // The place is held for a moment while the layout settles, then let go.
    await act(async () => void (await new Promise((r) => setTimeout(r, 400))));
    scrollSpy.mockClear();
    await act(async () => {
      useReadingStore.getState().setReading({ strength: "strong" });
      await new Promise((r) => requestAnimationFrame(r));
    });
    expect(scrollSpy).not.toHaveBeenCalled();
  });

  it("goes back to the place it landed on when the text above it grows", async () => {
    let top = 500;
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(() => new DOMRect(0, top, 620, 40));
    state.currentSentenceId = "s1500";
    await render();
    scrollSpy.mockClear();
    top = 4000; // readings and a translation came in above it
    await act(async () => void (await new Promise((r) => setTimeout(r, 60))));
    expect(scrollSpy.mock.contexts.map((e) => (e as HTMLElement).getAttribute("data-sentence-id"))).toContain("s1500");
  });

  it("moves the window when the user scrolls", async () => {
    await render();
    await act(async () => {
      container.scrollTop = 1000 * est;
      container.dispatchEvent(new Event("scroll"));
    });
    const m = mounted();
    expect(m).toContain(1000);
    expect(m).not.toContain(0);
    expect(m.length).toBeLessThan(80);
  });

  it("jumps instantly (not smooth) to a target outside the viewport window, smooth when near", async () => {
    state.currentSentenceId = "s0";
    await render();
    scrollSpy.mockClear();
    state.currentSentenceId = "s2";
    await render();
    expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ behavior: "smooth" }));
    scrollSpy.mockClear();
    state.currentSentenceId = "s1800";
    await render();
    expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ behavior: "auto" }));
  });

  it("compensates scrollTop when blocks mounting above the viewport are taller than estimated", async () => {
    // Every mounted wrapper measures 100px (estimate ~47px); those with
    // index < 1000 sit above the scroll container's top edge.
    layout.pitch = 100;
    layout.blockRect = (i) => new DOMRect(0, (i - 1000) * 100, 620, 100);
    await render();
    const before = 1000 * est;
    await act(async () => {
      container.scrollTop = before;
      container.dispatchEvent(new Event("scroll"));
    });
    expect(container.scrollTop).toBeGreaterThan(before + 500);
  });

  it("going to a chapter while not following mounts its first block and scrolls it to the top", async () => {
    await render("c1");
    readerState.followingPlayback = false;
    readerState.chapterNavNonce = 1;
    await render("c2");
    expect(mounted()).toContain(N);
    const target = container.querySelector(`[data-bi="${N}"]`);
    expect(scrollSpy.mock.contexts).toContain(target);
    expect(scrollSpy).toHaveBeenCalledWith({ block: "start", behavior: "auto" });
  });

  it("puts a chapter break where the next chapter starts", async () => {
    state.currentSentenceId = "sx0";
    await render();
    const breaks = container.querySelectorAll(".chapter-break");
    expect(breaks.length).toBe(1);
    expect(breaks[0].closest("[data-bi]")?.getAttribute("data-bi")).toBe(String(N));
  });
});

it("asks for a book's words once the learning store is at that book", async () => {
  const before = useLearningStore.getState();
  const loadWords = vi.fn();
  useLearningStore.setState({ docId: "old", language: "es", loadWords });
  const root = createRoot(document.createElement("div"));
  await act(async () => root.render(<TextView text={bigText()} chapterId="c1" docId="new" />));
  expect(loadWords).not.toHaveBeenCalled();
  await act(async () => useLearningStore.setState({ docId: "new" }));
  expect(loadWords).toHaveBeenCalledWith("c1");
  act(() => root.unmount());
  useLearningStore.setState(before, true);
});
