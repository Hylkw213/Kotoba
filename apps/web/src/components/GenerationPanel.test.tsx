import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document, GenerationItem, GenerationState, SynthesisProgress } from "../api/types";
import { GenerationPanel, formatDuration } from "./GenerationPanel";

let generation: GenerationState | null = null;
let documents: Document[] = [];
let synthesisProgress: Record<string, SynthesisProgress> = {};
const refreshGeneration = vi.fn();
const enqueueGeneration = vi.fn();
const dequeueGeneration = vi.fn();
const reorderGeneration = vi.fn();
const refreshSynthesisProgress = vi.fn();

// Hand-rolled mock, same reasoning as `Library.test.tsx`'s: the selector
// form (`useReaderStore((s) => ...)`) is all this component uses, so a
// plain function standing in for the real zustand store is enough.
vi.mock("../store/reader", () => {
  function state() {
    return {
      generation,
      documents,
      synthesisProgress,
      refreshGeneration,
      enqueueGeneration,
      dequeueGeneration,
      reorderGeneration,
      refreshSynthesisProgress,
    };
  }
  function useReaderStore(selector: (s: ReturnType<typeof state>) => unknown) {
    return selector(state());
  }
  useReaderStore.getState = state;
  return { useReaderStore };
});

/** Minimal ready `Document`, same field set as `Library.test.tsx`'s
 * `testDoc` -- only this suite's `GeneratedBooksSection` tests need it,
 * everything else here drives off `GenerationItem`/`GenerationState`. */
function testDoc(overrides: Partial<Document> = {}): Document {
  return {
    id: "doc-a",
    title: "Book A",
    filename: "book-a.pdf",
    format: "pdf",
    page_count: 42,
    status: "ready",
    error: null,
    created_at: "2026-09-08T12:00:00Z",
    engine_id: "kokoro",
    voice_id: "af_heart",
    speed: 1,
    skip_captions: false,
    skip_footnotes: false,
    skip_tables: false,
    skip_front_matter: true,
    position_sentence_id: null,
    position_offset_s: 0,
    total_words: null,
    library_book_id: null,
    has_cover: false,
    cover_version: null,
    reading_progress: null,
    last_active_at: null,
    background_synthesis: false,
    audio_mode: "save",
    finished: false,
    deleted_at: null,
    ...overrides,
  };
}

function testProgress(overrides: Partial<SynthesisProgress> = {}): SynthesisProgress {
  return {
    engine_id: "kokoro",
    voice_id: "af_heart",
    total: 100,
    ready: 100,
    degraded: 0,
    failed: 0,
    pending: 0,
    synthesizing: 0,
    fraction: 1,
    per_chapter: [],
    ...overrides,
  };
}

function testItem(overrides: Partial<GenerationItem> = {}): GenerationItem {
  return {
    doc_id: "doc-a",
    title: "Book A",
    position: 0,
    state: "generating",
    engine_id: "kokoro",
    voice_id: "af_heart",
    total: 6941,
    ready: 1203,
    failed: 0,
    fraction: 1203 / 6941,
    remaining: 5738,
    eta_s: 9600,
    ...overrides,
  };
}

function testState(overrides: Partial<GenerationState> = {}): GenerationState {
  return {
    gpu_mode: "full",
    paused: false,
    vram_pressure: false,
    active_doc_id: null,
    playing_doc_id: null,
    items: [],
    playing_item: null,
    rate_chunks_per_s: null,
    remaining_total: 0,
    eta_s: null,
    ...overrides,
  };
}

describe("formatDuration", () => {
  it("shows plain seconds under a minute", () => {
    expect(formatDuration(30)).toBe("30s");
  });

  it("shows minutes only under an hour", () => {
    expect(formatDuration(150)).toBe("3m"); // 150s -> 2.5min, rounds to 3
  });

  it("shows hours and minutes past an hour", () => {
    expect(formatDuration(9600)).toBe("2h 40m"); // matches the spec's own example
  });
});

describe("GenerationPanel", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    generation = null;
    documents = [];
    synthesisProgress = {};
    refreshGeneration.mockClear();
    enqueueGeneration.mockClear();
    dequeueGeneration.mockClear();
    reorderGeneration.mockClear();
    refreshSynthesisProgress.mockClear();
    window.location.hash = "";
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    window.location.hash = "";
  });

  function render(onOpenSettings: () => void = () => {}): void {
    act(() => {
      root.render(<GenerationPanel onOpenSettings={onOpenSettings} />);
    });
  }

  it('shows "Loading…" before the first refreshGeneration resolves', () => {
    render();
    expect(container.textContent).toContain("Loading…");
  });

  it("calls refreshGeneration once on mount", () => {
    generation = testState();
    render();
    expect(refreshGeneration).toHaveBeenCalledTimes(1);
  });

  describe("paused state", () => {
    it('an explicit pause (gpu_mode "paused") shows an Open Settings button', () => {
      generation = testState({ paused: true, gpu_mode: "paused" });
      const onOpenSettings = vi.fn();
      render(onOpenSettings);

      expect(container.textContent).toContain("Generation paused");
      const button = container.querySelector<HTMLButtonElement>(".library-tab-open-settings");
      expect(button).toBeTruthy();
      act(() => button?.click());
      expect(onOpenSettings).toHaveBeenCalledOnce();
    });

    it("VRAM pressure shows the auto-resume message with no action button", () => {
      generation = testState({ paused: true, gpu_mode: "full", vram_pressure: true });
      render();

      expect(container.textContent).toContain("another app is using the GPU");
      expect(container.querySelector(".library-tab-open-settings")).toBeNull();
    });
  });

  describe("global summary line", () => {
    it("summarizes book count, chunks left, and ETA when running with a queue", () => {
      generation = testState({
        items: [testItem(), testItem({ doc_id: "doc-b", position: 1, state: "queued", title: "Book B" })],
        remaining_total: 5800,
        eta_s: 9600,
      });
      render();
      expect(container.querySelector(".generation-status-summary")?.textContent).toBe(
        "2 books · 5,800 chunks left · ~2h 40m",
      );
    });

    it("notes that a playing document jumps the queue", () => {
      generation = testState({ playing_doc_id: "doc-x", items: [testItem()] });
      render();
      expect(container.querySelector(".generation-status-playing")?.textContent).toBe(
        "The book you're listening to is generated first.",
      );
    });

    it("omits the summary line entirely when the queue is empty", () => {
      generation = testState({ items: [] });
      render();
      expect(container.querySelector(".generation-status-summary")).toBeNull();
    });
  });

  describe("Now generating", () => {
    it("shows the title and the exact spec-format progress label", () => {
      generation = testState({ items: [testItem()] });
      render();
      expect(container.querySelector(".generation-now-title")?.textContent).toBe("Book A");
      expect(container.querySelector(".progress-bar-label")?.textContent).toBe(
        "1,203 of 6,941 chunks · about 2h 40m left",
      );
    });

    it("navigates to the document when clicked", () => {
      generation = testState({ items: [testItem()] });
      render();
      act(() => container.querySelector<HTMLButtonElement>(".generation-now")?.click());
      expect(window.location.hash).toBe("#/doc/doc-a");
    });

    it("is absent when nothing in the queue is actively generating", () => {
      // e.g. the scheduler is busy with a playing doc that isn't queued,
      // and (for this test) that playing doc isn't reported via
      // `playing_item` either -- see the dedicated `playing_item` describe
      // block below for the case where it IS.
      generation = testState({
        playing_doc_id: "doc-x",
        items: [testItem({ state: "queued" })],
      });
      render();
      expect(container.querySelector(".generation-now")).toBeNull();
    });
  });

  describe("playing-but-unqueued row (playing_item)", () => {
    it("renders its own row, distinct from the queue, explaining itself", () => {
      generation = testState({
        playing_doc_id: "doc-x",
        playing_item: testItem({ doc_id: "doc-x", title: "Book X", position: -1, remaining: 100 }),
        items: [testItem({ state: "queued" })],
      });
      render();
      // Exactly one "now generating"-style row -- the queued item in
      // `items` is NOT itself generating, so only `playing_item` renders.
      const rows = container.querySelectorAll(".generation-now");
      expect(rows.length).toBe(1);
      expect(rows[0].querySelector(".generation-now-title")?.textContent).toBe("Book X");
      expect(rows[0].querySelector(".generation-now-note")?.textContent).toBe(
        "Generating because you're listening",
      );
    });

    it("can render alongside a genuinely-active queue item (different engines)", () => {
      generation = testState({
        playing_doc_id: "doc-x",
        playing_item: testItem({ doc_id: "doc-x", title: "Book X", position: -1 }),
        items: [testItem({ doc_id: "doc-a", title: "Book A", state: "generating" })],
      });
      render();
      const rows = container.querySelectorAll(".generation-now");
      expect(rows.length).toBe(2);
      const titles = Array.from(rows).map((r) => r.querySelector(".generation-now-title")?.textContent);
      expect(titles).toEqual(["Book A", "Book X"]);
      // Only the playing_item row carries the explanatory note.
      expect(rows[0].querySelector(".generation-now-note")).toBeNull();
      expect(rows[1].querySelector(".generation-now-note")).not.toBeNull();
    });

    it("does not render when playing_item is null even if playing_doc_id is set", () => {
      generation = testState({ playing_doc_id: "doc-x", playing_item: null, items: [] });
      render();
      expect(container.querySelector(".generation-now-note")).toBeNull();
    });
  });

  describe("Queue list", () => {
    function threeItemState(): GenerationState {
      return testState({
        items: [
          testItem({ doc_id: "doc-a", position: 0, state: "generating", title: "Book A" }),
          testItem({ doc_id: "doc-b", position: 1, state: "queued", title: "Book B", remaining: 42 }),
          testItem({ doc_id: "doc-c", position: 2, state: "queued", title: "Book C", remaining: 7 }),
        ],
      });
    }

    it("renders only the queued (non-active) items, with their 1-based position", () => {
      generation = threeItemState();
      render();
      const rows = container.querySelectorAll(".generation-queue-item");
      expect(rows.length).toBe(2);
      expect(rows[0].querySelector(".generation-queue-position")?.textContent).toBe("#2");
      expect(rows[0].querySelector(".generation-queue-title")?.textContent).toBe("Book B");
      expect(rows[0].querySelector(".library-item-progress-label")?.textContent).toBe("42 chunks left");
      expect(rows[1].querySelector(".generation-queue-position")?.textContent).toBe("#3");
    });

    it("navigates to the document when a row is clicked", () => {
      generation = threeItemState();
      render();
      const rows = container.querySelectorAll(".generation-queue-item");
      act(() => rows[0].querySelector<HTMLButtonElement>(".generation-queue-open")?.click());
      expect(window.location.hash).toBe("#/doc/doc-b");
    });

    it('"Generate next" enqueues the row\'s doc at position 0', () => {
      generation = threeItemState();
      render();
      const rows = container.querySelectorAll(".generation-queue-item");
      const button = rows[0].querySelector<HTMLButtonElement>(".generation-queue-btn-next");
      act(() => button?.click());
      expect(enqueueGeneration).toHaveBeenCalledWith("doc-b", 0);
    });

    it("✕ removes the row's doc from the queue", () => {
      generation = threeItemState();
      render();
      const rows = container.querySelectorAll(".generation-queue-item");
      const button = rows[0].querySelector<HTMLButtonElement>(".generation-queue-btn-remove");
      act(() => button?.click());
      expect(dequeueGeneration).toHaveBeenCalledWith("doc-b");
    });

    it("↑ swaps the row with its predecessor in the FULL queue order (including the active item)", () => {
      generation = threeItemState();
      render();
      const rows = container.querySelectorAll(".generation-queue-item");
      const upButton = rows[0].querySelector<HTMLButtonElement>(".generation-queue-btn:not(.generation-queue-btn-next):not(.generation-queue-btn-remove)");
      act(() => upButton?.click());
      expect(reorderGeneration).toHaveBeenCalledWith(["doc-b", "doc-a", "doc-c"]);
    });

    it("↓ swaps the row with its successor", () => {
      generation = threeItemState();
      render();
      const rows = container.querySelectorAll(".generation-queue-item");
      const buttons = rows[0].querySelectorAll<HTMLButtonElement>(".generation-queue-btn");
      // Button order per QueueRow: ↑, ↓, Generate next, ✕.
      act(() => buttons[1].click());
      expect(reorderGeneration).toHaveBeenCalledWith(["doc-a", "doc-c", "doc-b"]);
    });

    it("disables ↑ for the first row and ↓ for the last row", () => {
      generation = threeItemState();
      render();
      const rows = container.querySelectorAll(".generation-queue-item");
      const firstButtons = rows[0].querySelectorAll<HTMLButtonElement>(".generation-queue-btn");
      const lastButtons = rows[1].querySelectorAll<HTMLButtonElement>(".generation-queue-btn");
      // "doc-b" (rows[0]) is NOT first in the full queue (the active
      // "doc-a" is) -- its ↑ is enabled, swapping it into the front.
      expect(firstButtons[0].disabled).toBe(false);
      // "doc-c" (rows[1]) IS last in the full queue -- its ↓ is disabled.
      expect(lastButtons[1].disabled).toBe(true);
    });
  });

  describe("empty state", () => {
    it('shows "Nothing queued" guidance when the queue is empty', () => {
      generation = testState({ items: [] });
      render();
      expect(container.querySelector(".generation-empty")?.textContent).toContain("Nothing queued");
      expect(container.querySelector(".generation-queue-list")).toBeNull();
    });

    it("does not show the empty state once something is queued", () => {
      generation = testState({ items: [testItem()] });
      render();
      expect(container.querySelector(".generation-empty")).toBeNull();
    });
  });

  describe("Generated books section", () => {
    it("lists a ready doc with generated audio, including one at 100%, with its percentage", () => {
      generation = testState({ items: [] });
      documents = [testDoc({ id: "doc-a", title: "Book A" })];
      synthesisProgress = { "doc-a": testProgress({ ready: 5630, degraded: 0, total: 5630, fraction: 1 }) };
      render();

      const heading = container.querySelector(".generation-generated-heading");
      expect(heading?.textContent).toBe("Generated books");
      const rows = container.querySelectorAll(".generation-generated-section .generation-queue-item");
      expect(rows.length).toBe(1);
      expect(rows[0].querySelector(".generation-queue-title")?.textContent).toBe("Book A");
      // 100% is exactly the case that motivated this section (a book whose
      // generation finished and auto-dequeued) -- it must render, not hide
      // the way `Library.tsx`'s download label does at 100%.
      expect(rows[0].querySelector(".library-item-progress-label")?.textContent).toBe("100% generated");
    });

    it("shows the cover thumbnail via the same CoverThumb/docCoverUrl pattern as Library.tsx", () => {
      generation = testState({ items: [] });
      documents = [testDoc({ id: "doc-a", title: "Book A", has_cover: true })];
      synthesisProgress = { "doc-a": testProgress({ ready: 40, degraded: 0, total: 100, fraction: 0.4 }) };
      render();

      const row = container.querySelector(".generation-generated-section .generation-queue-item");
      const img = row?.querySelector<HTMLImageElement>("img.library-item-cover");
      expect(img).toBeTruthy();
      expect(img?.getAttribute("src")).toBe("/api/docs/doc-a/cover");
      expect(row?.querySelector(".library-item-cover-placeholder")).toBeNull();
    });

    it("falls back to the placeholder cover when has_cover is false", () => {
      generation = testState({ items: [] });
      documents = [testDoc({ id: "doc-a", title: "Book A", has_cover: false })];
      synthesisProgress = { "doc-a": testProgress({ ready: 40, degraded: 0, total: 100, fraction: 0.4 }) };
      render();

      const row = container.querySelector(".generation-generated-section .generation-queue-item");
      expect(row?.querySelector("img.library-item-cover")).toBeNull();
      expect(row?.querySelector(".library-item-cover-placeholder")).toBeTruthy();
    });

    it("shows a Generate button on a partially-generated row and calls enqueueGeneration on click", () => {
      generation = testState({ items: [] });
      documents = [testDoc({ id: "doc-a", title: "Book A" })];
      synthesisProgress = { "doc-a": testProgress({ ready: 45, degraded: 0, total: 100, fraction: 0.45 }) };
      render();

      const button = container.querySelector<HTMLButtonElement>(
        ".generation-generated-section .generation-generated-generate-btn",
      );
      expect(button).toBeTruthy();
      expect(button?.getAttribute("aria-label")).toBe("Generate Book A");
      act(() => button?.click());
      // Plain enqueue (appended to the queue), not the position-0 "next"
      // variant -- same call `Library.tsx`'s "Download audiobook" menu item
      // makes, distinct from `QueueRow`'s "Generate next".
      expect(enqueueGeneration).toHaveBeenCalledWith("doc-a");
    });

    it("hides the Generate button once a row is fully generated (nothing left to generate)", () => {
      generation = testState({ items: [] });
      documents = [testDoc({ id: "doc-a", title: "Book A" })];
      synthesisProgress = { "doc-a": testProgress({ ready: 100, degraded: 0, total: 100, fraction: 1 }) };
      render();

      expect(
        container.querySelector(".generation-generated-section .generation-generated-generate-btn"),
      ).toBeNull();
    });

    it("drops a row out of the section once its doc is reflected in generation.items (post-enqueue)", () => {
      // Simulates what happens right after a click on the Generate button
      // above: `enqueueGeneration` (in the real store) synchronously
      // replaces `generation` with the server's response before any poll
      // fires -- see `store/reader.ts`'s `enqueueGeneration`. This checks
      // that the section's existing `activeIds` dedup (built from
      // `generation.items`/`playing_item`) picks that up on the very next
      // render, with no separate removal logic needed.
      documents = [testDoc({ id: "doc-a", title: "Book A" })];
      synthesisProgress = { "doc-a": testProgress({ ready: 45, degraded: 0, total: 100, fraction: 0.45 }) };
      generation = testState({ items: [] });
      render();
      expect(
        container.querySelector(".generation-generated-section .generation-queue-title")?.textContent,
      ).toBe("Book A");

      generation = testState({
        items: [testItem({ doc_id: "doc-a", title: "Book A", state: "queued", fraction: 0.45 })],
      });
      render();

      expect(container.querySelector(".generation-generated-section")).toBeNull();
      // It now has its own row in the queue list instead.
      expect(container.querySelector(".generation-queue-title")?.textContent).toBe("Book A");
    });

    it("renders even when the active queue is empty (independent sections)", () => {
      generation = testState({ items: [] });
      documents = [testDoc({ id: "doc-a", title: "Book A" })];
      synthesisProgress = { "doc-a": testProgress({ ready: 40, degraded: 0, total: 100, fraction: 0.4 }) };
      render();

      // The queue's own empty-state message still shows...
      expect(container.querySelector(".generation-empty")?.textContent).toContain("Nothing queued");
      // ...alongside the generated-books section, not instead of it.
      expect(container.querySelector(".generation-generated-heading")).not.toBeNull();
      expect(container.querySelector(".generation-generated-section .generation-queue-title")?.textContent).toBe(
        "Book A",
      );
    });

    it("excludes a book that's simultaneously in the active queue (no duplicate row)", () => {
      generation = testState({
        items: [testItem({ doc_id: "doc-a", title: "Book A", state: "generating" })],
      });
      documents = [testDoc({ id: "doc-a", title: "Book A" }), testDoc({ id: "doc-b", title: "Book B" })];
      synthesisProgress = {
        "doc-a": testProgress({ ready: 50, total: 100, fraction: 0.5 }),
        "doc-b": testProgress({ ready: 100, total: 100, fraction: 1 }),
      };
      render();

      // "Book A" already has its own row via NowGenerating -- only "Book B"
      // (not in `generation.items`) shows up in the generated-books list.
      const titles = Array.from(
        container.querySelectorAll(".generation-generated-section .generation-queue-title"),
      ).map((el) => el.textContent);
      expect(titles).toEqual(["Book B"]);
    });

    it("excludes the unqueued playing_item too", () => {
      generation = testState({
        playing_doc_id: "doc-x",
        playing_item: testItem({ doc_id: "doc-x", title: "Book X", position: -1 }),
        items: [],
      });
      documents = [testDoc({ id: "doc-x", title: "Book X" })];
      synthesisProgress = { "doc-x": testProgress({ ready: 10, total: 100, fraction: 0.1 }) };
      render();

      expect(container.querySelector(".generation-generated-section")).toBeNull();
    });

    it("does not list a ready doc with zero generated chunks", () => {
      generation = testState({ items: [] });
      documents = [testDoc({ id: "doc-a", title: "Book A" })];
      synthesisProgress = { "doc-a": testProgress({ ready: 0, degraded: 0, total: 100, fraction: 0 }) };
      render();

      expect(container.querySelector(".generation-generated-section")).toBeNull();
    });

    it("sorts most-complete-first", () => {
      generation = testState({ items: [] });
      documents = [
        testDoc({ id: "doc-a", title: "Half Done" }),
        testDoc({ id: "doc-b", title: "Fully Done" }),
      ];
      synthesisProgress = {
        "doc-a": testProgress({ ready: 50, total: 100, fraction: 0.5 }),
        "doc-b": testProgress({ ready: 100, total: 100, fraction: 1 }),
      };
      render();

      const titles = Array.from(
        container.querySelectorAll(".generation-generated-section .generation-queue-title"),
      ).map((el) => el.textContent);
      expect(titles).toEqual(["Fully Done", "Half Done"]);
    });

    it("navigates to the document when a row is clicked", () => {
      generation = testState({ items: [] });
      documents = [testDoc({ id: "doc-a", title: "Book A" })];
      synthesisProgress = { "doc-a": testProgress({ ready: 100, total: 100, fraction: 1 }) };
      render();

      act(() =>
        container
          .querySelector<HTMLButtonElement>(".generation-generated-section .generation-queue-open")
          ?.click(),
      );
      expect(window.location.hash).toBe("#/doc/doc-a");
    });

    it("calls refreshSynthesisProgress on mount for every ready document", () => {
      documents = [
        testDoc({ id: "doc-a", status: "ready" }),
        testDoc({ id: "doc-b", status: "uploaded" }),
      ];
      generation = testState({ items: [] });
      render();

      expect(refreshSynthesisProgress).toHaveBeenCalledWith("doc-a");
      expect(refreshSynthesisProgress).not.toHaveBeenCalledWith("doc-b");
    });
  });

  describe("polling", () => {
    beforeEach(() => {
      vi.useFakeTimers();
      generation = testState();
    });

    afterEach(() => {
      vi.useRealTimers();
    });

    it("polls every 3s while mounted and clears the interval on unmount", () => {
      const clearIntervalSpy = vi.spyOn(window, "clearInterval");
      render();
      expect(refreshGeneration).toHaveBeenCalledTimes(1);

      act(() => {
        vi.advanceTimersByTime(3000);
      });
      expect(refreshGeneration).toHaveBeenCalledTimes(2);

      act(() => {
        vi.advanceTimersByTime(3000);
      });
      expect(refreshGeneration).toHaveBeenCalledTimes(3);

      act(() => root.unmount());
      expect(clearIntervalSpy).toHaveBeenCalled();

      // No further calls once unmounted, even if more time passes.
      act(() => {
        vi.advanceTimersByTime(9000);
      });
      expect(refreshGeneration).toHaveBeenCalledTimes(3);

      clearIntervalSpy.mockRestore();
    });
  });
});
