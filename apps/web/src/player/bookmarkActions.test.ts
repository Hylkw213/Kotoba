import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Bookmark } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useBookmarksStore } from "../store/bookmarks";
import { useReaderStore } from "../store/reader";
import { sentenceBookmark, toggleBookmarkAtCurrentSpot } from "./bookmarkActions";
import type { PlayerRuntime } from "./playerRuntime";

const api = vi.hoisted(() => ({
  createBookmark: vi.fn(),
  deleteBookmark: vi.fn(),
}));
vi.mock("../api/client", () => api);

function bm(id: string, sentence_id: string, end_sentence_id: string | null = null): Bookmark {
  return { id, document_id: "d1", sentence_id, end_sentence_id, offset_s: 0, note: null } as Bookmark;
}

const rt = { engine: { currentPosition: () => ({ chunkId: "k1", offsetS: 1.5 }) } } as unknown as PlayerRuntime;

describe("sentenceBookmark", () => {
  it("finds the bookmark of just that sentence, not a range covering it", () => {
    const items = [bm("r", "s1", "s3"), bm("a", "s2")];
    expect(sentenceBookmark(items, "s2")?.id).toBe("a");
    expect(sentenceBookmark(items, "s1")).toBeNull();
    expect(sentenceBookmark(items, null)).toBeNull();
  });
});

describe("toggleBookmarkAtCurrentSpot", () => {
  beforeEach(() => {
    api.createBookmark.mockReset().mockImplementation(async (_doc: string, body: { sentence_id: string }) => bm("new", body.sentence_id));
    api.deleteBookmark.mockReset().mockResolvedValue(undefined);
    useReaderStore.setState({
      currentDocId: "d1",
      currentDoc: { id: "d1" } as never,
      chunks: [{ id: "k1", sentence_ids: ["s1", "s2"] }] as never,
    });
    useAudioStore.setState({ docId: "d1", currentSentenceId: "s2" });
    useBookmarksStore.setState({ docId: "d1", items: [], addedNonce: 0 });
  });

  it("adds a bookmark when the sentence has none", async () => {
    expect(await toggleBookmarkAtCurrentSpot(rt)).toBe("added");
    expect(api.createBookmark).toHaveBeenCalledWith("d1", expect.objectContaining({ sentence_id: "s2", offset_s: 1.5 }));
    expect(useBookmarksStore.getState().items.map((b) => b.sentence_id)).toEqual(["s2"]);
  });

  it("removes the sentence's bookmark when pressed again", async () => {
    await toggleBookmarkAtCurrentSpot(rt);
    expect(await toggleBookmarkAtCurrentSpot(rt)).toBe("removed");
    expect(api.deleteBookmark).toHaveBeenCalledWith("new");
    expect(useBookmarksStore.getState().items).toEqual([]);
  });

  it("leaves a range that only covers the sentence alone and adds one", async () => {
    useBookmarksStore.setState({ items: [bm("r", "s1", "s2")] });
    expect(await toggleBookmarkAtCurrentSpot(rt)).toBe("added");
    expect(api.deleteBookmark).not.toHaveBeenCalled();
  });

  it("says so when a bookmark can't be saved or removed", async () => {
    useReaderStore.setState({ notice: null });
    api.createBookmark.mockRejectedValueOnce(new Error("gone"));
    expect(await toggleBookmarkAtCurrentSpot(rt)).toBeNull();
    expect(useReaderStore.getState().notice).toBe("Couldn't save the bookmark. Try again.");
    useBookmarksStore.setState({ items: [bm("a", "s2")] });
    api.deleteBookmark.mockRejectedValueOnce(new Error("gone"));
    await toggleBookmarkAtCurrentSpot(rt);
    expect(useReaderStore.getState().notice).toBe("Couldn't remove the bookmark. Try again.");
  });

  it("does nothing when there is no current sentence", async () => {
    useAudioStore.setState({ currentSentenceId: null });
    expect(await toggleBookmarkAtCurrentSpot(rt)).toBeNull();
    expect(api.createBookmark).not.toHaveBeenCalled();
  });
});
