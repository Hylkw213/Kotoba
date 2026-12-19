import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Block, BoxKind, DocumentText, Sentence } from "../api/types";
import { useReaderStore } from "../store/reader";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const seekToSentence = vi.hoisted(() => vi.fn());
vi.mock("../player/PlayerContext", () => ({
  usePlayer: () => ({ seekToSentence }),
}));

import { BookSearch } from "./BookSearch";

/** Same shape as the lib test: block text is the concatenation of its
 * sentences, so char offsets stay correct. */
function makeBlock(id: string, chapterId: string, page: number, sentenceTexts: string[]): Block {
  const sentences: Sentence[] = [];
  let offset = 0;
  for (const t of sentenceTexts) {
    sentences.push({ id: `${id}-s${sentences.length}`, block_id: id, char_start: offset, char_end: offset + t.length });
    offset += t.length;
  }
  const text = sentenceTexts.join("");
  return {
    id,
    chapter_id: chapterId,
    kind: "text" as BoxKind,
    page,
    skippable: false,
    text,
    char_start: 0,
    char_end: text.length,
    sentences,
  };
}

const text: DocumentText = {
  title: "Test Book",
  page_count: 12,
  chapters: [
    { id: "c1", index: 0, title: "One", level: 1, start_page: 1, block_ids: ["b1", "b2"] },
    { id: "c2", index: 1, title: "Deux", level: 1, start_page: 6, block_ids: ["b3"] },
  ],
  blocks: [
    makeBlock("b1", "c1", 1, ["Kotoba plays the words."]),
    makeBlock("b2", "c1", 1, ["The café was quiet.", "The cafe hummed."]),
    makeBlock("b3", "c2", 6, ["Kotoba and kotoba, twice."]),
  ],
} as DocumentText;

describe("BookSearch", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    seekToSentence.mockClear();
    useReaderStore.setState({ text, followingPlayback: false });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => {
      root.render(<BookSearch />);
    });
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.useRealTimers();
  });

  function trigger() {
    return container.querySelector<HTMLButtonElement>(".book-search-button")!;
  }

  function openPanel() {
    vi.useFakeTimers();
    act(() => trigger().click());
    act(() => vi.advanceTimersByTime(16)); // focus lands via requestAnimationFrame
  }

  function type(value: string) {
    const input = container.querySelector<HTMLInputElement>(".book-search-input")!;
    act(() => {
      const set = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!;
      set.call(input, value);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    act(() => vi.advanceTimersByTime(200)); // debounce
  }

  /** Presses a key on whatever has focus, like a real keydown. */
  function press(key: string, init: KeyboardEventInit = {}) {
    const target = (document.activeElement ?? document.body) as HTMLElement;
    act(() => {
      target.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, ...init }));
    });
  }

  it("shows a top-bar button; clicking opens the panel and focuses the input", () => {
    const btn = trigger();
    expect(container.querySelector(".book-search-popover")).toBeNull();
    openPanel();
    expect(btn.getAttribute("aria-expanded")).toBe("true");
    expect(container.querySelector(".book-search-popover")).not.toBeNull();
    expect(document.activeElement).toBe(container.querySelector(".book-search-input"));
    // Empty query: a hint, no results, no count line.
    expect(container.querySelector(".book-search-empty")?.textContent).toContain("Type to search");
    expect(container.querySelector(".book-search-count")).toBeNull();
  });

  it("lists hits with chapter, page and a quoted match, and the match count", () => {
    openPanel();
    type("cafe");
    const rows = Array.from(container.querySelectorAll<HTMLElement>(".book-search-hit"));
    expect(rows).toHaveLength(2);
    const [first, second] = rows;
    expect(first.querySelector(".book-search-hit-chapter")?.textContent).toBe("One");
    expect(first.querySelector(".book-search-hit-page")?.textContent).toBe("p. 1");
    // The quote keeps the original accenting and marks the match.
    expect(first.querySelector("mark")?.textContent).toBe("café");
    expect(first.querySelector(".book-search-hit-quote")!.textContent).toBe("The café was quiet.");
    expect(second.querySelector(".book-search-hit-chapter")?.textContent).toBe("One");
    expect(second.querySelector("mark")?.textContent).toBe("cafe");
    expect(container.querySelector(".book-search-count")?.textContent).toBe("2 matches");
  });

  it("matches case- and accent-insensitively", () => {
    openPanel();
    type("CAFÉ");
    // Accent-insensitive both ways: matches the accented and the plain
    // sentence alike.
    const rows = Array.from(container.querySelectorAll(".book-search-hit"));
    expect(rows.map((r) => r.querySelector("mark")?.textContent)).toEqual(["café", "cafe"]);
    expect(rows[0].querySelector(".book-search-hit-chapter")?.textContent).toBe("One");
    type("KOTOba");
    const rows2 = Array.from(container.querySelectorAll<HTMLElement>(".book-search-hit"));
    // One per matching sentence, in document order (b3 matches twice).
    expect(rows2.map((r) => r.querySelector("mark")?.textContent)).toEqual(["Kotoba", "Kotoba"]);
  });

  it("clicking a hit moves the playhead there (bookmark mechanism) and closes", () => {
    openPanel();
    type("kotoba");
    const rows = Array.from(container.querySelectorAll<HTMLElement>(".book-search-hit"));
    expect(rows).toHaveLength(2);
    act(() => rows[1].click());
    expect(seekToSentence).toHaveBeenCalledWith("b3-s0");
    expect(useReaderStore.getState().followingPlayback).toBe(true);
    expect(container.querySelector(".book-search-popover")).toBeNull();
    expect(document.activeElement).toBe(trigger());
  });

  it("arrow keys move between hits (wrapping) and Enter jumps to the active one", () => {
    openPanel();
    type("kotoba");
    const rows = Array.from(container.querySelectorAll<HTMLElement>(".book-search-hit"));
    // The first hit is active from the start; the arrows move from there.
    expect(document.activeElement).toBe(container.querySelector(".book-search-input"));
    press("ArrowDown");
    expect(document.activeElement).toBe(rows[1]);
    press("ArrowDown");
    expect(document.activeElement).toBe(rows[0]); // wraps
    press("ArrowUp");
    expect(document.activeElement).toBe(rows[1]); // wraps the other way
    press("Enter");
    expect(seekToSentence).toHaveBeenCalledWith("b3-s0");
    expect(container.querySelector(".book-search-popover")).toBeNull();
  });

  it("Escape closes the panel; Ctrl+F reopens it", () => {
    openPanel();
    press("Escape");
    expect(container.querySelector(".book-search-popover")).toBeNull();
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "f", ctrlKey: true, bubbles: true }));
    });
    act(() => vi.advanceTimersByTime(16));
    expect(container.querySelector(".book-search-popover")).not.toBeNull();
  });

  it("says so when nothing matches", () => {
    openPanel();
    type("zebra");
    expect(container.querySelector(".book-search-empty")?.textContent).toContain("No matches");
    expect(container.querySelector(".book-search-hit")).toBeNull();
    expect(container.querySelector(".book-search-count")?.textContent).toBe("No matches for “zebra”");
  });

  it("ignores Ctrl+F while typing in the input (the browser owns that there)", () => {
    openPanel();
    type("kotoba");
    // Focus is in the input; a Ctrl+F there must not re-focus/open-again.
    act(() => {
      (document.activeElement as HTMLElement).dispatchEvent(
        new KeyboardEvent("keydown", { key: "f", ctrlKey: true, bubbles: true }),
      );
    });
    expect(container.querySelector(".book-search-popover")).not.toBeNull();
    expect(document.activeElement).toBe(container.querySelector(".book-search-input"));
  });
});
