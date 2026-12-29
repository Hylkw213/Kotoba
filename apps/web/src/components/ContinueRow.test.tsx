import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document } from "../api/types";
import { arrowState } from "./BookRow";
import { ContinueRow, selectContinueItems } from "./ContinueRow";

const NOW = Date.parse("2026-11-21T12:00:00Z");
const daysAgo = (n: number) => new Date(NOW - n * 86400000).toISOString();
const recentNow = () => new Date().toISOString();

function doc(over: Partial<Document>): Document {
  return {
    id: "d",
    title: "Book",
    filename: "book.epub",
    format: "epub",
    page_count: 10,
    status: "ready",
    error: null,
    created_at: "2026-01-01T00:00:00Z",
    has_cover: false,
    reading_progress: 0.5,
    last_active_at: recentNow(),
    finished: false,
    deleted_at: null,
    library_book_id: "lb",
    position_sentence_id: null,
    ...over,
  } as Document;
}

describe("selectContinueItems", () => {
  it("keeps only started, unfinished, ready, non-trashed docs", () => {
    const at = daysAgo(1);
    const docs = [
      doc({ id: "ok", last_active_at: at }),
      doc({ id: "none", reading_progress: null, last_active_at: at }),
      doc({ id: "zero", reading_progress: 0, last_active_at: at }),
      doc({ id: "done", reading_progress: 0.995, last_active_at: at }),
      doc({ id: "fin", finished: true, last_active_at: at }),
      doc({ id: "trash", deleted_at: "2026-02-01T00:00:00Z", last_active_at: at }),
      doc({ id: "upload", library_book_id: null, last_active_at: at }),
      doc({ id: "ext", status: "extracting", last_active_at: at }),
      doc({ id: "pos", reading_progress: null, position_sentence_id: "s1", last_active_at: at }),
    ];
    expect(selectContinueItems(docs, 12, NOW).map((d) => d.id).sort()).toEqual(["ok", "pos", "upload"]);
  });

  it("orders by last_active_at desc", () => {
    const docs = [
      doc({ id: "old", last_active_at: daysAgo(5) }),
      doc({ id: "new", last_active_at: daysAgo(1) }),
      doc({ id: "mid", last_active_at: daysAgo(3) }),
    ];
    expect(selectContinueItems(docs, 12, NOW).map((d) => d.id)).toEqual(["new", "mid", "old"]);
  });

  it("keeps the last four however old, older than two weeks only those, and never one that wasn't touched", () => {
    const docs = [400, 1, 90, 15, 13, 60].map((n) => doc({ id: `d${n}`, last_active_at: daysAgo(n) }));
    docs.push(doc({ id: "null", last_active_at: null }));
    expect(selectContinueItems(docs, 12, NOW).map((d) => d.id)).toEqual(["d1", "d13", "d15", "d60"]);
    const busy = [1, 2, 3, 4, 13, 15].map((n) => doc({ id: `d${n}`, last_active_at: daysAgo(n) }));
    expect(selectContinueItems(busy, 12, NOW).map((d) => d.id)).toEqual(["d1", "d2", "d3", "d4", "d13"]);
  });

  it("has a book that was only opened, started or not", () => {
    const docs = [doc({ id: "d", last_active_at: daysAgo(1) }), doc({ id: "once", ephemeral: true, reading_progress: null, last_active_at: null, created_at: daysAgo(0) })];
    expect(selectContinueItems(docs, 12, NOW).map((d) => d.id)).toEqual(["once", "d"]);
  });

  it("leaves out an opened one that couldn't be read", () => {
    expect(selectContinueItems([doc({ id: "bad", ephemeral: true, status: "failed", last_active_at: daysAgo(0) })], 12, NOW)).toEqual([]);
  });

  it("keeps every one of those until Kotoba forgets it: it is shown nowhere else", () => {
    const docs = [...Array.from({ length: 13 }, (_, i) => doc({ id: `d${i}`, last_active_at: daysAgo(1) })), doc({ id: "once", ephemeral: true, last_active_at: daysAgo(29) })];
    expect(selectContinueItems(docs, 12, NOW).map((d) => d.id).at(-1)).toBe("once");
  });

  it("caps at the limit", () => {
    const docs = Array.from({ length: 15 }, (_, i) => doc({ id: `d${i}` }));
    expect(selectContinueItems(docs, 12)).toHaveLength(12);
    expect(selectContinueItems(docs)).toHaveLength(12);
    expect(selectContinueItems(docs, 3)).toHaveLength(3);
  });
});

describe("ContinueRow", () => {
  let container: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  it("renders nothing when empty or hidden", () => {
    act(() => root.render(<ContinueRow docs={[]} currentDocId={null} onSelect={() => {}} />));
    expect(container.innerHTML).toBe("");
    act(() =>
      root.render(<ContinueRow docs={[doc({ id: "a" })]} currentDocId={null} onSelect={() => {}} hidden />),
    );
    expect(container.innerHTML).toBe("");
  });

  it("calls onSelect on click and highlights the current doc", () => {
    const onSelect = vi.fn();
    act(() =>
      root.render(
        <ContinueRow
          docs={[doc({ id: "a", title: "Alpha", last_active_at: new Date().toISOString() })]}
          currentDocId="a"
          onSelect={onSelect}
        />,
      ),
    );
    expect(container.querySelector("section")?.getAttribute("aria-label")).toBe("Continue listening");
    expect(container.querySelector("h2")?.textContent).toBe("Continue");
    expect(container.textContent).toContain("today");
    // A thin reading bar sits under the cover.
    expect(container.querySelector(".continue-bar")?.getAttribute("role")).toBe("progressbar");
    const card = container.querySelector<HTMLButtonElement>("button.continue-row-item")!;
    expect(card.className).toContain("active");
    act(() => card.click());
    expect(onSelect).toHaveBeenCalledWith("a");
  });

  it("in select mode a click toggles the book and never opens it", () => {
    const onSelect = vi.fn();
    const toggle = vi.fn();
    const start = vi.fn();
    const book = doc({ id: "a", title: "Alpha", last_active_at: new Date().toISOString() });
    const mountWith = (selecting: boolean, selected: boolean) =>
      act(() =>
        root.render(
          <ContinueRow
            docs={[book]}
            currentDocId={null}
            onSelect={onSelect}
            selection={{ selecting, isSelected: () => selected, toggle, start }}
          />,
        ),
      );
    mountWith(true, false);
    const card = () => container.querySelector<HTMLButtonElement>("button.continue-row-item")!;
    expect(card().querySelector(".library-item-check")).not.toBeNull();
    expect(card().getAttribute("aria-pressed")).toBe("false");
    act(() => card().click());
    expect(toggle).toHaveBeenCalledWith(book, false);
    expect(onSelect).not.toHaveBeenCalled();
    mountWith(true, true);
    expect(card().classList.contains("selected")).toBe(true);
    expect(card().querySelector(".library-item-check.ui-cover-check--checked")).not.toBeNull();
    // Outside select mode: no check, a Ctrl-click starts selecting.
    mountWith(false, false);
    expect(card().querySelector(".library-item-check:not(.library-item-check-start)")).toBeNull();
    act(() => void card().dispatchEvent(new MouseEvent("click", { bubbles: true, ctrlKey: true })));
    expect(start).toHaveBeenCalledWith(book);
    expect(onSelect).not.toHaveBeenCalled();
  });
});

describe("ContinueRow edge strips", () => {
  let container: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    for (const k of ["scrollWidth", "clientWidth", "scrollLeft"]) delete (HTMLElement.prototype as any)[k];
  });
  function mockGeometry(scrollLeft: number, scrollWidth = 1000) {
    const defs: [string, number][] = [["scrollWidth", scrollWidth], ["clientWidth", 300], ["scrollLeft", scrollLeft]];
    for (const [k, v] of defs) Object.defineProperty(HTMLElement.prototype, k, { configurable: true, get: () => v });
  }
  const mount = () =>
    act(() => root.render(<ContinueRow docs={[doc({ id: "a" })]} currentDocId={null} onSelect={() => {}} />));
  const btn = (label: string) => container.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`);

  it("renders no strips when nothing overflows", () => {
    mockGeometry(0, 300);
    mount();
    expect(btn("Scroll back")).toBeNull();
    expect(btn("Scroll forward")).toBeNull();
  });
  it("at scrollLeft 0 only the forward strip, inside the viewport", () => {
    mockGeometry(0);
    mount();
    expect(btn("Scroll back")).toBeNull();
    expect(container.querySelector(".continue-row-viewport")!.contains(btn("Scroll forward"))).toBe(true);
    expect(container.querySelector(".continue-row-header")).toBeNull();
  });
  it("at the end only the back strip", () => {
    mockGeometry(700);
    mount();
    expect(btn("Scroll back")).not.toBeNull();
    expect(btn("Scroll forward")).toBeNull();
  });
  it("mid-scroll shows both strips", () => {
    mockGeometry(200);
    mount();
    expect(btn("Scroll back")).not.toBeNull();
    expect(btn("Scroll forward")).not.toBeNull();
  });
});

describe("arrowState", () => {
  it("shows no arrows when nothing overflows", () => {
    expect(arrowState(0, 300, 300)).toEqual({ left: false, right: false });
  });
  it("shows only right at the start, only left at the end, both between", () => {
    expect(arrowState(0, 1000, 300)).toEqual({ left: false, right: true });
    expect(arrowState(700, 1000, 300)).toEqual({ left: true, right: false });
    expect(arrowState(200, 1000, 300)).toEqual({ left: true, right: true });
  });
});
