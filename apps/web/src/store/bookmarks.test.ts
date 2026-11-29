import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Bookmark } from "../api/types";

const api = vi.hoisted(() => ({
  listBookmarks: vi.fn(),
  createBookmark: vi.fn(),
  updateBookmark: vi.fn(),
  deleteBookmark: vi.fn(),
}));
vi.mock("../api/client", () => api);

import { useBookmarksStore } from "./bookmarks";

const bm = (o: Partial<Bookmark> = {}): Bookmark => ({
  id: "1", document_id: "d", sentence_id: "b0:s0", offset_s: 0, end_sentence_id: null, quote: "q",
  chapter_title: null, note: null, lost: false, created_at: "t", updated_at: "t", deleted_at: null, ...o,
});

beforeEach(() => {
  vi.clearAllMocks();
  useBookmarksStore.setState({ docId: null, items: [], editor: null, addedNonce: 0 });
});

describe("bookmarks store", () => {
  it("loads, adds (once per spot), edits and removes", async () => {
    api.listBookmarks.mockResolvedValue([bm()]);
    await useBookmarksStore.getState().load("d");
    expect(useBookmarksStore.getState().items).toHaveLength(1);

    // Same spot again: no request, the existing bookmark comes back.
    const again = await useBookmarksStore.getState().add("d", { sentence_id: "b0:s0" });
    expect(again.id).toBe("1");
    expect(api.createBookmark).not.toHaveBeenCalled();

    api.createBookmark.mockResolvedValue(bm({ id: "2", sentence_id: "b0:s1" }));
    await useBookmarksStore.getState().add("d", { sentence_id: "b0:s1" });
    expect(useBookmarksStore.getState().items.map((b) => b.id)).toEqual(["1", "2"]);
    expect(useBookmarksStore.getState().addedNonce).toBe(1);

    api.updateBookmark.mockResolvedValue(bm({ note: "hi" }));
    await useBookmarksStore.getState().saveNote("1", " hi ");
    expect(api.updateBookmark).toHaveBeenCalledWith("1", { note: "hi" });
    expect(useBookmarksStore.getState().items[0].note).toBe("hi");

    await useBookmarksStore.getState().remove("1");
    expect(useBookmarksStore.getState().items.map((b) => b.id)).toEqual(["2"]);
  });

  it("drops a stale load after switching books", async () => {
    let resolve!: (v: Bookmark[]) => void;
    api.listBookmarks.mockReturnValueOnce(new Promise((r) => (resolve = r)));
    const first = useBookmarksStore.getState().load("a");
    api.listBookmarks.mockResolvedValueOnce([bm({ id: "b1", document_id: "b" })]);
    await useBookmarksStore.getState().load("b");
    resolve([bm({ id: "a1" })]);
    await first;
    expect(useBookmarksStore.getState().items.map((b) => b.id)).toEqual(["b1"]);
  });
});
