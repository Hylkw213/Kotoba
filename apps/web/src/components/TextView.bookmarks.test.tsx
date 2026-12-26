import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Bookmark, DocumentText } from "../api/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const text: DocumentText = {
  title: "T",
  page_count: 1,
  chapters: [{ id: "c1", index: 0, title: "One", level: 1, start_page: 1, block_ids: ["b0"] }],
  blocks: [
    {
      id: "b0", chapter_id: "c1", kind: "text", page: 1, skippable: false,
      text: "First one. Second one. Third one.", char_start: 0, char_end: 33,
      sentences: [
        { id: "b0:s0", block_id: "b0", char_start: 0, char_end: 10 },
        { id: "b0:s1", block_id: "b0", char_start: 11, char_end: 22 },
        { id: "b0:s2", block_id: "b0", char_start: 23, char_end: 33 },
      ],
    },
  ],
};

const readerState = vi.hoisted(() => ({
  chunks: [] as unknown[], focusMode: false, recenterNonce: 0, chapterNavNonce: 0, setVisibleChapter: (_id: string) => {}, followingPlayback: true,
  setFollowingPlayback: vi.fn(), text: null as unknown,
}));
vi.mock("../store/audio", () => ({
  useAudioStore: (sel: (s: unknown) => unknown) => sel({ currentSentenceId: null, currentWordIndex: null, currentChunkId: null }),
}));
vi.mock("../store/reader", () => ({
  useReaderStore: Object.assign((sel: (s: typeof readerState) => unknown) => sel(readerState), { getState: () => readerState }),
}));
vi.mock("../player/PlayerContext", () => ({
  usePlayer: () => ({ seekToSentence: vi.fn(), isBlockSkipped: () => false, wordsForChunk: () => undefined }),
}));
const api = vi.hoisted(() => ({ createBookmark: vi.fn(), listBookmarks: vi.fn(), updateBookmark: vi.fn(), deleteBookmark: vi.fn() }));
vi.mock("../api/client", async (orig) => ({ ...(await orig<object>()), ...api }));

import { useLearningStore } from "../store/learning";
import { useBookmarksStore } from "../store/bookmarks";
import { TextView } from "./TextView";

const bm = (o: Partial<Bookmark>): Bookmark => ({
  id: "bm1", document_id: "d", sentence_id: "b0:s1", offset_s: 0, end_sentence_id: null, quote: "Second one.",
  chapter_title: "One", note: null, lost: false, created_at: "t", updated_at: "t", deleted_at: null, ...o,
});

describe("TextView bookmarks", () => {
  let root: Root;
  let container: HTMLDivElement;
  beforeEach(() => {
    readerState.text = text;
    useBookmarksStore.setState({ docId: "d", items: [], editor: null, addedNonce: 0 });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    Element.prototype.scrollIntoView = vi.fn();
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.clearAllMocks();
  });
  const render = () => act(async () => root.render(<TextView text={text} chapterId="c1" />));

  it("marks bookmarked sentences (a range covers all of it) with one marker that opens the note", async () => {
    useBookmarksStore.setState({ items: [bm({ end_sentence_id: "b0:s2" })] });
    await render();
    const marked = Array.from(container.querySelectorAll(".sentence.bookmarked")).map((e) => e.getAttribute("data-sentence-id"));
    expect(marked).toEqual(["b0:s1", "b0:s2"]);
    const markers = container.querySelectorAll<HTMLButtonElement>(".bookmark-marker");
    expect(markers).toHaveLength(1);
    await act(async () => markers[0].click());
    expect(useBookmarksStore.getState().editor).toEqual({ mode: "edit", id: "bm1" });
  });

  it("right-click offers Bookmark and Bookmark with note", async () => {
    api.createBookmark.mockResolvedValue(bm({ id: "new", sentence_id: "b0:s0" }));
    await render();
    const first = container.querySelector<HTMLElement>('[data-sentence-id="b0:s0"]')!;
    await act(async () => {
      first.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 10, clientY: 10 }));
    });
    const items = Array.from(container.querySelectorAll<HTMLElement>(".sentence-menu button")).map((b) => b.textContent);
    expect(items).toEqual(["Bookmark", "Bookmark with note…"]);
    await act(async () => container.querySelector<HTMLElement>(".sentence-menu button")!.click());
    // The store spells out the api's defaults: offset_s 0, and null for
    // end_sentence_id and note on the api.
    expect(api.createBookmark).toHaveBeenCalledWith("d", {
      sentence_id: "b0:s0",
      end_sentence_id: null,
      offset_s: 0,
      note: null,
    });
    expect(container.querySelector(".sentence-menu")).toBeNull();
    await act(async () => useBookmarksStore.setState({ items: [] }));

    await act(async () => {
      first.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true }));
    });
    await act(async () => container.querySelectorAll<HTMLElement>(".sentence-menu button")[1].click());
    expect(useBookmarksStore.getState().editor).toEqual({
      mode: "new", sentenceId: "b0:s0", endSentenceId: null, quote: "First one.",
    });
  });

  it("right-click on an already bookmarked sentence offers edit and remove", async () => {
    useBookmarksStore.setState({ items: [bm({})] });
    await render();
    const second = container.querySelector<HTMLElement>('[data-sentence-id="b0:s1"]')!;
    await act(async () => {
      second.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true }));
    });
    const items = Array.from(container.querySelectorAll<HTMLElement>(".sentence-menu button")).map((b) => b.textContent);
    expect(items).toEqual(["Edit bookmark note…", "Remove bookmark"]);
  });

  it("repeats a sentence of a learning book, and follows the voice again", async () => {
    const before = useLearningStore.getState();
    useLearningStore.setState({ language: "es" });
    await render();
    const second = container.querySelector<HTMLElement>('[data-sentence-id="b0:s1"]')!;
    await act(async () => {
      second.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true }));
    });
    const repeat = [...container.querySelectorAll<HTMLElement>(".sentence-menu button")].find((b) => b.textContent === "Repeat this sentence")!;
    await act(async () => repeat.click());
    expect(useLearningStore.getState().loop).toEqual({ start: "b0:s1", end: "b0:s1" });
    expect(readerState.setFollowingPlayback).toHaveBeenCalledWith(true);
    act(() => useLearningStore.setState(before, true));
  });
});
