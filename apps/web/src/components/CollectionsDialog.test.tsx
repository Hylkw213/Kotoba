import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useCollectionsStore } from "../store/collections";
import { CollectionsDialog } from "./CollectionsDialog";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const actions = {
  create: vi.fn(async () => ({}) as never),
  rename: vi.fn(async () => {}),
  remove: vi.fn(async () => {}),
  reorder: vi.fn(async () => {}),
};
const onClose = vi.fn();
let root: Root;
let box: HTMLDivElement;
beforeEach(() => {
  vi.clearAllMocks();
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
  useCollectionsStore.setState({
    ...actions,
    collections: ["Sci-fi", "Fantasy", "Café"].map((name, i) => ({ id: `k${i}`, name, sort_order: i, created_at: "", book_count: i, document_ids: [] })),
  });
  act(() => root.render(<CollectionsDialog onClose={onClose} />));
});
afterEach(() => {
  act(() => root.unmount());
  box.remove();
});

const names = () => [...box.querySelectorAll(".collections-name")].map((n) => n.textContent);
const type = (label: string, value: string) => {
  const input = box.querySelector<HTMLInputElement>(`[aria-label="${label}"]`)!;
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  return input;
};
const submit = (el: HTMLElement) => act(async () => void el.closest("form")!.requestSubmit());
const button = (text: string) => [...box.querySelectorAll<HTMLButtonElement>("li button")].find((b) => b.textContent === text)!;
const choose = (name: string, item: string) => {
  act(() => box.querySelector<HTMLButtonElement>(`[aria-label="Options for ${name}"]`)!.click());
  act(() => [...box.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')].find((b) => b.textContent === item)!.click());
};

describe("CollectionsDialog", () => {
  it("finds one, and has a button that is always there to add one", async () => {
    type("Find a collection", "cafe");
    expect(names()).toEqual(["Café"]);
    type("Find a collection", "Poetry");
    expect(names()).toEqual([]);
    const add = () => act(() => [...box.querySelectorAll("button")].find((b) => b.textContent === "New collection")!.click());
    add();
    // Named after what wasn't found.
    const input = box.querySelector<HTMLInputElement>('[aria-label="New collection name"]')!;
    expect(input.value).toBe("Poetry");
    await submit(type("New collection name", "FANTASY"));
    expect(actions.create).not.toHaveBeenCalled();
    expect(box.textContent).toContain("You already have a collection called “FANTASY”.");
    await submit(type("New collection name", " Poetry "));
    expect(actions.create).toHaveBeenCalledWith("Poetry");
    expect(names()).toHaveLength(3);
  });

  it("renames in the row; Escape leaves only the row", async () => {
    choose("Fantasy", "Rename");
    act(() => void document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true })));
    expect(onClose).not.toHaveBeenCalled();
    expect(names()).toHaveLength(3);
    choose("Fantasy", "Rename");
    await submit(type("Rename Fantasy", "Dragons"));
    expect(actions.rename).toHaveBeenCalledWith("k1", "Dragons");
  });

  it("asks in the row before it deletes", async () => {
    choose("Sci-fi", "Delete");
    expect(actions.remove).not.toHaveBeenCalled();
    expect(box.textContent).toContain("Its books stay.");
    await act(async () => button("Delete").click());
    expect(actions.remove).toHaveBeenCalledWith("k0");
  });

  it("moves from the menu too, but not among search results", () => {
    choose("Café", "Move to top");
    expect(actions.reorder).toHaveBeenCalledWith(["k2", "k0", "k1"]);
    type("Find a collection", "fan");
    act(() => box.querySelector<HTMLButtonElement>('[aria-label="Options for Fantasy"]')!.click());
    expect([...box.querySelectorAll('[role="menuitem"]')].map((i) => i.textContent)).toEqual(["Rename", "Delete"]);
  });
});
