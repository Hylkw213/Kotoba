import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document } from "../api/types";
import { arrowState, ContinueRow, selectContinueItems } from "./ContinueRow";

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
    last_active_at: null,
    finished: false,
    deleted_at: null,
    library_book_id: "lb",
    position_sentence_id: null,
    ...over,
  } as Document;
}

describe("selectContinueItems", () => {
  it("keeps only started, unfinished, ready, library, non-trashed docs", () => {
    const docs = [
      doc({ id: "ok" }),
      doc({ id: "none", reading_progress: null }),
      doc({ id: "zero", reading_progress: 0 }),
      doc({ id: "done", reading_progress: 0.995 }),
      doc({ id: "fin", finished: true }),
      doc({ id: "trash", deleted_at: "2026-02-01T00:00:00Z" }),
      doc({ id: "upload", library_book_id: null }),
      doc({ id: "ext", status: "extracting" }),
      doc({ id: "pos", reading_progress: null, position_sentence_id: "s1" }),
    ];
    expect(selectContinueItems(docs).map((d) => d.id).sort()).toEqual(["ok", "pos"]);
  });

  it("orders by last_active_at desc, null ones last by progress desc", () => {
    const docs = [
      doc({ id: "koA", reading_progress: 0.2 }),
      doc({ id: "old", last_active_at: "2026-03-01T00:00:00Z" }),
      doc({ id: "koB", reading_progress: 0.8 }),
      doc({ id: "new", last_active_at: "2026-04-01T00:00:00Z" }),
    ];
    expect(selectContinueItems(docs).map((d) => d.id)).toEqual(["new", "old", "koB", "koA"]);
  });

  it("caps at the limit", () => {
    const docs = Array.from({ length: 15 }, (_, i) => doc({ id: `d${i}` }));
    expect(selectContinueItems(docs, 12)).toHaveLength(12);
    expect(selectContinueItems(docs)).toHaveLength(12);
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
    expect(container.textContent).toContain("Continue listening");
    expect(container.textContent).toContain("today");
    const card = container.querySelector<HTMLButtonElement>("button.continue-row-item")!;
    expect(card.className).toContain("active");
    act(() => card.click());
    expect(onSelect).toHaveBeenCalledWith("a");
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
