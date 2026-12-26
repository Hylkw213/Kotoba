import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document } from "../api/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("../store/reader", () => ({
  useReaderStore: Object.assign(() => undefined, { getState: () => ({ loadLibrary: vi.fn() }) }),
}));

import { useCollectionsStore } from "../store/collections";
import { CollectionChips } from "./CollectionChips";

const docs = [
  { id: "a", title: "A", reading_progress: 0.3, collection_ids: ["k"] },
  { id: "b", title: "B", reading_progress: null, position_sentence_id: null },
] as unknown as Document[];

let container: HTMLDivElement;
let root: Root;
beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  useCollectionsStore.setState({
    collections: [{ id: "k", name: "Sci-fi", sort_order: 0, created_at: "", book_count: 1, document_ids: ["a"] }],
  });
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("CollectionChips", () => {
  it("shows smart shelves and collections with counts and reports clicks", () => {
    const onChange = vi.fn();
    act(() => root.render(<CollectionChips docs={docs} value={null} onChange={onChange} />));
    const chips = [...container.querySelectorAll("button.collection-chip")].map((b) => b.textContent);
    expect(chips).toEqual(["All2", "In progress1", "Finished0", "Not started1", "Prepared0", "Sci-fi1", "Manage"]);
    const sci = [...container.querySelectorAll("button")].find((b) => b.textContent?.startsWith("Sci-fi"))!;
    act(() => sci.click());
    expect(onChange).toHaveBeenCalledWith("c:k");
  });

  it("has Learning by itself, while there is a book to learn with", () => {
    const books = [{ ...docs[0], learning: true }, docs[1]];
    const onChange = vi.fn();
    act(() => root.render(<CollectionChips docs={books} value={null} onChange={onChange} />));
    const learning = [...container.querySelectorAll("button")].find((b) => b.textContent === "Language learning1")!;
    act(() => learning.click());
    expect(onChange).toHaveBeenCalledWith("learning");
  });

  it("clicking the active chip clears the selection", () => {
    const onChange = vi.fn();
    act(() => root.render(<CollectionChips docs={docs} value="c:k" onChange={onChange} />));
    const sci = [...container.querySelectorAll("button")].find((b) => b.textContent?.startsWith("Sci-fi"))!;
    act(() => sci.click());
    expect(onChange).toHaveBeenCalledWith(null);
  });
});
