import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Bookmark } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useBookmarksStore } from "../store/bookmarks";
import { BookmarkButton } from "./BookmarkButton";

const player = { toggleBookmarkHere: vi.fn() };
vi.mock("../player/PlayerContext", () => ({ usePlayer: () => player }));

const mark = { id: "b1", document_id: "d1", sentence_id: "s2", end_sentence_id: null, note: null } as Bookmark;

describe("BookmarkButton", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    player.toggleBookmarkHere.mockReset();
    useAudioStore.setState({ docId: "d1", currentSentenceId: "s1" });
    useBookmarksStore.setState({ docId: "d1", items: [mark], addedNonce: 0 });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => root.render(<BookmarkButton />));
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  const button = () => container.querySelector("button")!;

  it("offers to add a bookmark on a sentence without one", () => {
    expect(button().getAttribute("aria-label")).toBe("Bookmark this sentence");
    expect(button().getAttribute("aria-pressed")).toBe("false");
  });

  it("shows the bookmarked state when playback reaches a bookmarked sentence, and toggles on click", () => {
    act(() => useAudioStore.setState({ currentSentenceId: "s2" }));
    expect(button().getAttribute("aria-label")).toBe("Remove bookmark");
    expect(button().getAttribute("aria-pressed")).toBe("true");
    expect(button().classList.contains("ui-icon-button--active")).toBe(true);
    act(() => button().click());
    expect(player.toggleBookmarkHere).toHaveBeenCalledTimes(1);
  });

  it("goes back to the add state once the bookmark is removed", () => {
    act(() => useAudioStore.setState({ currentSentenceId: "s2" }));
    act(() => useBookmarksStore.setState({ items: [] }));
    expect(button().getAttribute("aria-pressed")).toBe("false");
  });

  it("drops the saved flash at once when the new bookmark is removed again", () => {
    act(() => useAudioStore.setState({ currentSentenceId: "s2" }));
    act(() => useBookmarksStore.setState({ addedNonce: 1 }));
    expect(button().getAttribute("aria-label")).toBe("Bookmark saved");
    act(() => useBookmarksStore.setState({ items: [] }));
    expect(button().getAttribute("aria-label")).toBe("Bookmark this sentence");
    expect(button().classList.contains("ui-icon-button--active")).toBe(false);
  });

  it("ignores bookmarks of another book", () => {
    act(() => useAudioStore.setState({ docId: "d2", currentSentenceId: "s2" }));
    expect(button().getAttribute("aria-pressed")).toBe("false");
  });
});
