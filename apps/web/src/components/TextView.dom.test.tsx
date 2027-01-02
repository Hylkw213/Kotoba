import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Chunk, DocumentText } from "../api/types";
import { useLearningStore } from "../store/learning";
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
const readerState = vi.hoisted(() => ({ currentDoc: null as { language: string } | null, chunks: [] as unknown[], focusMode: false, recenterNonce: 0, chapterNavNonce: 0, setVisibleChapter: (_id: string) => {}, followingPlayback: true, setFollowingPlayback: (on: boolean) => {
    readerState.followingPlayback = on;
  } }));
const player = vi.hoisted(() => ({
  seekToSentence: vi.fn(),
  pause: vi.fn(),
  isBlockSkipped: (_id: string) => false,
  wordsForChunk: (_id: string): unknown[] | undefined => undefined,
}));

vi.mock("../store/audio", () => ({
  useAudioStore: Object.assign((selector: (s: typeof state) => unknown) => selector(state), { getState: () => ({ playbackState: "idle" }) }),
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

let inFrame = false;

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

  it("sets a book in the direction of its language", async () => {
    await render();
    expect(container.querySelector("p")!.dir).toBe("ltr");
    readerState.currentDoc = { language: "he-IL" };
    try {
      await render("c2");
      expect([...container.querySelectorAll("p")].map((p) => p.dir)).toEqual(Array(5).fill("rtl"));
    } finally {
      readerState.currentDoc = null;
    }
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

  it("in a book to learn from, the first click starts reading; after that a click looks the word up and a double-click reads from there", async () => {
    const before = useLearningStore.getState();
    useLearningStore.setState({
      language: "en",
      prefs: { ...before.prefs, lookUp: true },
      words: { c1: { language: "en", lemmas: ["here"], sentences: { "c1-b1-s": [[15, 19, 0, null]] } } } as never,
    });
    await render();
    const el = container.querySelector<HTMLElement>('[data-sentence-id="c1-b1-s"]')!;
    const at = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let last: Node = el;
    while (at.nextNode()) if (at.currentNode.textContent?.includes("here")) last = at.currentNode;
    const doc = document as unknown as { caretPositionFromPoint?: unknown };
    doc.caretPositionFromPoint = () => ({ offsetNode: last, offset: last.textContent!.indexOf("here") + 1 });
    const click = (detail: number) => act(() => void el.dispatchEvent(new MouseEvent("click", { bubbles: true, detail })));
    try {
      click(1);
      expect(useLearningStore.getState().openWord).toBeNull();
      expect(player.seekToSentence).toHaveBeenCalledWith("c1-b1-s", 21 + 16);
      player.seekToSentence.mockClear();
      click(1);
      expect(useLearningStore.getState().openWord?.lemma).toBe("here");
      expect(player.seekToSentence).not.toHaveBeenCalled();
      // The browser has selected the word by then.
      window.getSelection()!.selectAllChildren(el);
      click(2);
      expect(useLearningStore.getState().openWord).toBeNull();
      expect(player.seekToSentence).toHaveBeenCalledWith("c1-b1-s", 21 + 16);
      expect(window.getSelection()!.isCollapsed).toBe(true);
    } finally {
      delete doc.caretPositionFromPoint;
      act(() => useLearningStore.setState(before, true));
    }
  });

  describe("the words of a book to learn from", () => {
    // "Sentence c1-b1 here.": three words, the last one read ひあ.
    const tokens = [[0, 8, 0, null, "N3"], [9, 14, 1, null, "name"], [15, 19, 2, "ひあ", "N5"]];
    const words = { c1: { language: "ja", lemmas: ["sentence", "c1-b1", "here"], sentences: { "c1-b1-s": tokens } } } as never;
    const before = useLearningStore.getState();
    const highlights = new Map<string, Range[]>();
    const doc = document as unknown as { caretPositionFromPoint?: unknown; elementFromPoint?: unknown };
    const sentence = () => container.querySelector<HTMLElement>('[data-sentence-id="c1-b1-s"]')!;
    /** Moves the mouse over the sentence, with the caret before `letter` of `node`. */
    const point = async (node: Node, letter: number) => {
      doc.caretPositionFromPoint = () => ({ offsetNode: node, offset: letter });
      await act(async () => {
        node.parentElement!.dispatchEvent(new MouseEvent("pointerover", { bubbles: true }));
        node.parentElement!.dispatchEvent(new MouseEvent("pointermove", { bubbles: true, clientX: 5, clientY: 5 }));
        await new Promise((done) => requestAnimationFrame(() => done(null)));
      });
    };
    const lit = () => [...highlights].map(([name, ranges]) => [name, ranges.map(String).join()]);

    beforeEach(() => {
      vi.stubGlobal("CSS", { highlights });
      vi.stubGlobal("Highlight", class extends Array<Range> {});
      useLearningStore.setState({
        began: true, language: "ja", words, matches: new Map([["c1-b1-s", [["c1-b1-s"], ["r"], "Translated.", 1] as never]]),
        text: { kind: "edition", language: "en" } as never, prefs: { ...before.prefs, layout: "beside", lookUp: true },
      });
    });
    afterEach(() => {
      highlights.clear();
      vi.unstubAllGlobals();
      delete doc.caretPositionFromPoint;
      act(() => useLearningStore.setState(before, true));
    });

    it("lights up only the word under the mouse, with its reading", async () => {
      await render();
      const ruby = sentence().querySelector("ruby")!;
      await point(ruby.firstChild!, 1);
      expect(lit()).toEqual([["look-up-word", "hereひあ"]]);
      await point(ruby.querySelector("rt")!.firstChild!, 2);
      expect(lit()).toEqual([["look-up-word", "hereひあ"]]);
      expect(container.querySelectorAll(".counterpart")).toHaveLength(0);
      expect(sentence().closest("[data-look-up]")).not.toBeNull();
      // The translation still shows what it belongs to.
      await point(container.querySelector(".reference-sentence")!.firstChild!, 1);
      expect(sentence().classList.contains("counterpart")).toBe(true);
    });

    it("lights up a word the spoken words cut in two", async () => {
      const b = text.blocks[1];
      readerState.chunks = [{ id: "ch1", char_start: b.char_start, char_end: b.char_end, sentence_ids: ["c1-b1-s"] }];
      player.wordsForChunk = () => [
        { word: "Sent", start: 0, end: 1, char_start: 0, char_end: 4 },
        { word: "ence", start: 1, end: 2, char_start: 4, char_end: 8 },
      ];
      Object.assign(state, { currentSentenceId: "c1-b1-s", currentChunkId: "ch1", currentWordIndex: 0 });
      await render();
      const parts = [...sentence().querySelectorAll(".word-level.level-3")];
      expect(parts.map((e) => [e.textContent, e.classList.contains("word-goes-on")])).toEqual([["Sent", false], ["ence", true]]);
      await point(parts[1].firstChild!, 2);
      expect(lit()).toEqual([["look-up-word", "Sentence"]]);
    });

    it("shows that the first click starts reading: the sentence lights up, not the word", async () => {
      useLearningStore.setState({ began: false });
      await render();
      expect(container.querySelector("[data-look-up]")).toBeNull();
      await point(sentence().querySelector("ruby")!.firstChild!, 1);
      expect(highlights.has("look-up-word")).toBe(false);
      act(() => useLearningStore.getState().begin());
      expect(container.querySelector("[data-look-up]")).not.toBeNull();
    });

    it("stays where it is when the words could not be had, and asks for them again", async () => {
      const retryWords = vi.fn();
      const chapter = text.blocks[1].chapter_id;
      useLearningStore.setState({ words: {}, wordsFailed: new Set([chapter]), retryWords });
      await render();
      const first = document.createTreeWalker(sentence(), NodeFilter.SHOW_TEXT).nextNode()!;
      doc.caretPositionFromPoint = () => ({ offsetNode: first, offset: 1 });
      const press = () => act(async () => void sentence().dispatchEvent(new MouseEvent("click", { bubbles: true, detail: 1 })));
      await press();
      expect(retryWords).toHaveBeenCalledOnce();
      expect(player.seekToSentence).not.toHaveBeenCalled();
      // Words that are only on their way: as before.
      useLearningStore.setState({ wordsFailed: new Set() });
      await press();
      expect(player.seekToSentence).toHaveBeenCalled();
    });

    it("reads from the line under the mouse with the button beside it", async () => {
      await render();
      const box = { left: 100, right: 300, top: 10, bottom: 30, width: 200, height: 20 } as DOMRect;
      const rects = Range.prototype.getClientRects;
      Range.prototype.getClientRects = () => [box] as unknown as DOMRectList;
      try {
        const first = document.createTreeWalker(sentence(), NodeFilter.SHOW_TEXT).nextNode()!;
        doc.caretPositionFromPoint = () => ({ offsetNode: first, offset: 0 });
        await act(async () => {
          sentence().dispatchEvent(new MouseEvent("pointermove", { bubbles: true, clientX: 200, clientY: 20 }));
          await new Promise((done) => requestAnimationFrame(() => done(null)));
        });
        const start = container.querySelector<HTMLButtonElement>('[aria-label="Read from this line"]')!;
        expect([start.style.left, start.style.top]).toEqual(["70px", "8px"]);
        act(() => start.click());
        expect(player.seekToSentence).toHaveBeenCalledWith("c1-b1-s", 21);
        expect(container.querySelector('[aria-label="Read from this line"]')).toBeNull();

        // A line of Arabic starts at the right.
        sentence().closest("p")!.style.direction = "rtl";
        await act(async () => {
          sentence().dispatchEvent(new MouseEvent("pointermove", { bubbles: true, clientX: 200, clientY: 20 }));
          await new Promise((done) => requestAnimationFrame(() => done(null)));
        });
        expect(container.querySelector<HTMLButtonElement>('[aria-label="Read from this line"]')!.style.left).toBe("306px");
      } finally {
        Range.prototype.getClientRects = rects;
      }
    });

    it("keeps the sentence's own highlight when a click doesn't look words up", async () => {
      useLearningStore.setState({ prefs: { ...useLearningStore.getState().prefs, lookUp: false } });
      await render();
      expect(container.querySelector("[data-look-up]")).toBeNull();
      await point(sentence().querySelector("ruby")!.firstChild!, 1);
      expect(highlights.has("look-up-word")).toBe(false);
      expect(sentence().classList.contains("counterpart")).toBe(true);
    });

    it("draws the level under a word and colours a name, unless switched off", async () => {
      await render();
      const marked = () => [...sentence().querySelectorAll(".word-level, .word-name")].map((e) => [e.className, e.textContent]);
      expect(marked()).toEqual([["word-level level-3", "Sentence"], ["word-name", "c1-b1"], ["word-level level-1", "hereひあ"]]);
      act(() => useLearningStore.getState().setPrefs({ levels: false }));
      expect(marked()).toEqual([]);
      act(() => useLearningStore.getState().setPrefs({ levels: true }));
      act(() => useLearningStore.setState({ language: "zh" }));
      expect(marked()).toEqual([]);
      window.localStorage.removeItem("reader.learning");
    });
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
      // Runs at once; not the frames it asks for in turn (a place that is held).
      if (!inFrame) {
        inFrame = true;
        (cb as FrameRequestCallback)(0);
        inFrame = false;
      }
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
      toggle: vi.fn(), seekRelativeSentence: vi.fn(), skip: vi.fn(), bookmark: vi.fn(), saySlowly: vi.fn(), prevChapter: vi.fn(), nextChapter: vi.fn(),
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
