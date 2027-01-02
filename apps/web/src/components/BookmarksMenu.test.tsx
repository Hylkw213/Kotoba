import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Bookmark } from "../api/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const readerState = vi.hoisted(() => ({
  text: {
    title: "T", page_count: 1, chapters: [],
    blocks: [{ id: "b0", chapter_id: "c", kind: "text", page: 1, skippable: false, text: "", char_start: 0, char_end: 0,
      sentences: [{ id: "b0:s0" }, { id: "b0:s1" }] }],
  } as unknown,
  currentDoc: { id: "d", title: "My Book" } as unknown,
  setFollowingPlayback: vi.fn(),
}));
vi.mock("../store/reader", () => ({
  useReaderStore: Object.assign((sel: (s: typeof readerState) => unknown) => sel(readerState), { getState: () => readerState }),
}));
const player = vi.hoisted(() => ({ seekToSentence: vi.fn() }));
vi.mock("../player/PlayerContext", () => ({ usePlayer: () => player }));
const api = vi.hoisted(() => ({ deleteBookmark: vi.fn() }));
vi.mock("../api/client", async (orig) => ({ ...(await orig<object>()), ...api }));

import { useBookmarksStore } from "../store/bookmarks";
import { BookmarksMenu } from "./BookmarksMenu";

const bm = (o: Partial<Bookmark>): Bookmark => ({
  id: "1", document_id: "d", sentence_id: "b0:s0", offset_s: 0, end_sentence_id: null, quote: "Quote A.",
  chapter_title: "One", note: "my note", lost: false, created_at: "2026-11-01T10:00:00Z", updated_at: "", deleted_at: null, ...o,
});

describe("BookmarksMenu", () => {
  let root: Root;
  let container: HTMLDivElement;
  beforeEach(() => {
    useBookmarksStore.setState({
      docId: "d", editor: null,
      items: [bm({ id: "2", sentence_id: "b0:s1", quote: "Quote B.", note: null }), bm({})],
    });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.clearAllMocks();
  });

  async function open() {
    await act(async () => root.render(<BookmarksMenu />));
    await act(async () => container.querySelector<HTMLElement>(".reader-bookmarks-button")!.click());
  }

  it("lists bookmarks in book order and jumps on click", async () => {
    await open();
    const quotes = Array.from(container.querySelectorAll(".bookmark-row-quote")).map((e) => e.textContent);
    expect(quotes).toEqual(["Quote A.", "Quote B."]);
    expect(container.querySelector(".bookmark-row-note")?.textContent).toBe("my note");
    await act(async () => container.querySelectorAll<HTMLElement>(".bookmark-row-main")[1].click());
    expect(player.seekToSentence).toHaveBeenCalledWith("b0:s1");
    expect(container.querySelector(".bookmarks-panel")).toBeNull();
  });

  it("puts a quote, a note and a chapter in the direction of their own letters", async () => {
    await open();
    for (const part of [".bookmark-row-quote", ".bookmark-row-note"]) {
      expect(container.querySelector(part)?.getAttribute("dir")).toBe("auto");
    }
    expect(container.querySelector(".bookmark-row-meta bdi")?.textContent).toBe("One");
  });

  it("edits through the note dialog and deletes", async () => {
    api.deleteBookmark.mockResolvedValue(undefined);
    await open();
    await act(async () => container.querySelector<HTMLElement>('[aria-label="Edit note"]')!.click());
    expect(useBookmarksStore.getState().editor).toEqual({ mode: "edit", id: "1" });
    await open();
    await act(async () => container.querySelector<HTMLElement>('[aria-label="Delete bookmark"]')!.click());
    expect(api.deleteBookmark).toHaveBeenCalledWith("1");
    expect(useBookmarksStore.getState().items.map((b) => b.id)).toEqual(["2"]);
  });

  it("exports Markdown as a download", async () => {
    const created: Blob[] = [];
    URL.createObjectURL = vi.fn((b: Blob) => (created.push(b), "blob:x"));
    URL.revokeObjectURL = vi.fn();
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    await open();
    await act(async () => container.querySelector<HTMLElement>(".bookmarks-export")!.click());
    expect(click).toHaveBeenCalled();
    expect(await created[0].text()).toContain("# My Book");
    click.mockRestore();
  });
});
