import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document } from "../api/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("../store/reader", () => ({
  useReaderStore: Object.assign(() => undefined, { getState: () => ({ loadLibrary: vi.fn() }) }),
}));

import { useCollectionsStore } from "../store/collections";
import { AddToCollectionDialog } from "./AddToCollectionDialog";

const doc = { id: "d", title: "Book", collection_ids: [] } as unknown as Document;
let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  useCollectionsStore.setState({
    collections: [{ id: "k", name: "Sci-fi", sort_order: 0, created_at: "", book_count: 0, document_ids: [] }],
  });
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const box = () => container.querySelector<HTMLInputElement>('input[type="checkbox"]')!;

describe("AddToCollectionDialog", () => {
  it("flips the checkbox immediately and ignores clicks while in flight", async () => {
    let finish!: () => void;
    const setMember = vi.fn(() => new Promise<void>((res) => (finish = res)));
    useCollectionsStore.setState({ setMember });
    act(() => root.render(<AddToCollectionDialog doc={doc} onClose={() => {}} />));
    expect(box().checked).toBe(false);
    act(() => box().click());
    expect(box().checked).toBe(true); // before the request resolves
    act(() => box().click());
    expect(setMember).toHaveBeenCalledTimes(1);
    await act(async () => finish());
  });

  it("reverts and shows an error when the request fails", async () => {
    const setMember = vi.fn(() => Promise.reject(new Error("boom")));
    useCollectionsStore.setState({ setMember });
    act(() => root.render(<AddToCollectionDialog doc={doc} onClose={() => {}} />));
    await act(async () => box().click());
    expect(box().checked).toBe(false);
    expect(container.querySelector('[role="alert"]')?.textContent).toBe("boom");
  });

  it("makes a new one from a button in view, with the book in it", async () => {
    const setMember = vi.fn(async () => {});
    const create = vi.fn(async () => ({ id: "n", name: "Trip" }) as never);
    useCollectionsStore.setState({ setMember, create });
    act(() => root.render(<AddToCollectionDialog doc={doc} onClose={() => {}} />));
    act(() => [...container.querySelectorAll("button")].find((b) => b.textContent === "New collection")!.click());
    const input = container.querySelector<HTMLInputElement>('[aria-label="New collection name"]')!;
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "Trip");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => input.closest("form")!.requestSubmit());
    expect(create).toHaveBeenCalledWith("Trip");
    expect(setMember).toHaveBeenCalledWith("n", "d", true);
  });
});
