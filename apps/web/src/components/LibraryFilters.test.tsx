import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document } from "../api/types";
import type { Shelf } from "../lib/collections";
import { useCollectionsStore } from "../store/collections";
import { LibraryFilters } from "./LibraryFilters";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("../store/reader", () => ({
  useReaderStore: Object.assign(() => undefined, { getState: () => ({ loadLibrary: vi.fn() }) }),
}));

const docs = [
  { id: "a", title: "A", reading_progress: 0.3, collection_ids: ["k0"] },
  { id: "b", title: "B", reading_progress: null, position_sentence_id: null },
] as unknown as Document[];

let box: HTMLDivElement;
let root: Root;
const onChange = vi.fn();
const collections = (n: number) =>
  useCollectionsStore.setState({
    collections: Array.from({ length: n }, (_, i) => ({ id: `k${i}`, name: `Shelf ${i}`, sort_order: i, created_at: "", book_count: 0, document_ids: [] })),
  });
const show = (value: Shelf[] = [], books = docs) => act(() => root.render(<LibraryFilters docs={books} value={value} onChange={onChange} />));
const chips = () => [...box.querySelectorAll<HTMLButtonElement>(".collection-chip")];
const items = () => [...box.querySelectorAll<HTMLButtonElement>('[role="menuitemcheckbox"]')];
const click = (text: string) => act(() => [...box.querySelectorAll("button")].find((b) => b.textContent?.startsWith(text))!.click());

beforeEach(() => {
  onChange.mockClear();
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
  collections(2);
});
afterEach(() => {
  act(() => root.unmount());
  box.remove();
});

describe("LibraryFilters", () => {
  it("shows the statuses with counts, and turns them on next to each other and off", () => {
    show(["in-progress"]);
    expect(chips().map((c) => c.textContent)).toEqual(["In progress1", "Not started1", "Finished0", "Collections", "Prepared0"]);
    click("Not started");
    expect(onChange).toHaveBeenLastCalledWith(["in-progress", "not-started"]);
    click("In progress");
    expect(onChange).toHaveBeenLastCalledWith([]);
  });

  it("has Clear only while something is on", () => {
    show();
    expect(box.querySelector(".filter-clear")).toBeNull();
    show(["finished", "c:k0"]);
    click("Clear");
    expect(onChange).toHaveBeenLastCalledWith([]);
  });

  it("names the collections that are on without growing", () => {
    show(["c:k1"]);
    expect(chips()[3].textContent).toBe("Shelf 1");
    show(["c:k1", "c:k0"]);
    expect(chips()).toHaveLength(5);
    expect(chips()[3].textContent).toBe("Shelf 0 +1");
    expect(chips()[3].getAttribute("aria-label")).toBe("Collections: Shelf 0, Shelf 1");
  });

  it("stays open to choose several", () => {
    show(["c:k0"]);
    click("Shelf 0");
    expect(items().map((i) => [i.textContent, i.getAttribute("aria-checked")])).toEqual([
      ["Shelf 01", "true"],
      ["Shelf 10", "false"],
    ]);
    act(() => items()[1].click());
    expect(onChange).toHaveBeenLastCalledWith(["c:k0", "c:k1"]);
    expect(items()).toHaveLength(2);
  });

  it("searches many; Enter picks the first one found, never Manage", () => {
    collections(20);
    show();
    click("Collections");
    const search = box.querySelector<HTMLInputElement>('input[type="search"]')!;
    const type = (v: string) =>
      act(() => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(search, v);
        search.dispatchEvent(new Event("input", { bubbles: true }));
      });
    const enter = () => act(() => void search.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true })));
    type("nothing");
    enter();
    expect(box.querySelector('[role="dialog"][aria-modal]')).toBeNull();
    type("SHELF 17");
    enter();
    expect(onChange).toHaveBeenCalledWith(["c:k17"]);
  });

  it("opens the Collections dialog, also to make the first one", () => {
    collections(0);
    show([], [docs[1]]);
    click("Collections");
    click("New collection…");
    expect(box.querySelector('[role="dialog"]')!.getAttribute("aria-label")).toBe("Collections");
  });
});
