import { describe, expect, it } from "vitest";
import { nextBrowsingState, nextChapterIdForNav, shouldSyncChapterOnPlayback } from "./chapterBrowsing";

describe("nextBrowsingState", () => {
  it("starts browsing when the sidebar click targets a chapter other than the playing one", () => {
    expect(
      nextBrowsingState(false, { type: "sidebarClick", clickedChapterId: "ch3", playingChapterId: "ch1" }),
    ).toBe(true);
  });

  it("does not start browsing when the sidebar click targets the playing chapter itself", () => {
    expect(
      nextBrowsingState(false, { type: "sidebarClick", clickedChapterId: "ch1", playingChapterId: "ch1" }),
    ).toBe(false);
  });

  it("clears browsing when the sidebar click lands back on the playing chapter, even mid-browse", () => {
    expect(
      nextBrowsingState(true, { type: "sidebarClick", clickedChapterId: "ch1", playingChapterId: "ch1" }),
    ).toBe(false);
  });

  it("treats a null playingChapterId (nothing playing yet) as distinct from any real chapter", () => {
    expect(
      nextBrowsingState(false, { type: "sidebarClick", clickedChapterId: "ch1", playingChapterId: null }),
    ).toBe(true);
  });

  it("clears browsing on an explicit seek/chapter-nav", () => {
    expect(nextBrowsingState(true, { type: "explicitNav" })).toBe(false);
  });

  it("clears browsing when playback starts from a stopped state", () => {
    expect(nextBrowsingState(true, { type: "playFromStopped" })).toBe(false);
  });

  it("explicitNav/playFromStopped are no-ops when not browsing", () => {
    expect(nextBrowsingState(false, { type: "explicitNav" })).toBe(false);
    expect(nextBrowsingState(false, { type: "playFromStopped" })).toBe(false);
  });
});

describe("shouldSyncChapterOnPlayback", () => {
  it("allows the sync while not browsing", () => {
    expect(shouldSyncChapterOnPlayback(false)).toBe(true);
  });

  it("suppresses the sync while browsing", () => {
    expect(shouldSyncChapterOnPlayback(true)).toBe(false);
  });
});

describe("nextChapterIdForNav", () => {
  const chapters = [{ id: "ch1" }, { id: "ch2" }, { id: "ch3" }];

  it("steps to the next chapter after the PLAYING chapter, not a browsed one", () => {
    // The exact repro: playing ch1, browsing ch3 (sidebar click while
    // playback continues) -- Shift+ArrowRight must land on ch2 (next
    // after the playing chapter), not run off the end of ch3.
    expect(nextChapterIdForNav(chapters, "ch1", 1)).toBe("ch2");
  });

  it("steps backward the same way", () => {
    expect(nextChapterIdForNav(chapters, "ch3", -1)).toBe("ch2");
  });

  it("is a no-op (returns null) past the last chapter", () => {
    expect(nextChapterIdForNav(chapters, "ch3", 1)).toBeNull();
  });

  it("is a no-op (returns null) before the first chapter", () => {
    expect(nextChapterIdForNav(chapters, "ch1", -1)).toBeNull();
  });

  it("falls back to the first chapter when nothing is playing yet (null playingChapterId)", () => {
    expect(nextChapterIdForNav(chapters, null, 1)).toBe("ch2");
  });

  it("returns null for an empty chapter list", () => {
    expect(nextChapterIdForNav([], null, 1)).toBeNull();
  });

  it("falls back to the first chapter when playingChapterId isn't a known chapter", () => {
    expect(nextChapterIdForNav(chapters, "not-a-real-chapter", 1)).toBe("ch2");
  });
});
