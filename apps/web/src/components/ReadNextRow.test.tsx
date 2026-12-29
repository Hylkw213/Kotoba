import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Document } from "../api/types";
import { useReadNextStore } from "../store/readNext";
import { ReadNextRow } from "./ReadNextRow";

let list: string[] = [];
let fail = false;
vi.mock("../api/client", async (original) => {
  const answer = async (next: string[]) => {
    if (fail) throw new Error("no");
    list = next;
    return { document_ids: list };
  };
  return {
    ...(await original<object>()),
    getReadNext: async () => ({ document_ids: list }),
    reorderReadNext: (ids: string[]) => answer(ids),
    removeReadNext: (id: string) => answer(list.filter((i) => i !== id)),
    putReadNext: (id: string, at = 99) => answer([...list.slice(0, at), id, ...list.slice(at)]),
  };
});

const docs = ["a", "b", "c"].map((id) => ({ id, title: `Book ${id}`, status: "ready", format: "epub", author: null }) as unknown as Document);
let root: Root;
let box: HTMLDivElement;
beforeEach(() => {
  list = ["c", "a", "b"];
  fail = false;
  useReadNextStore.setState({ ids: list });
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
});
afterEach(() => {
  act(() => root.unmount());
  box.remove();
});
const show = (props: Partial<Parameters<typeof ReadNextRow>[0]> = {}) =>
  act(async () => root.render(<ReadNextRow docs={docs} currentDocId={null} onSelect={() => {}} {...props} />));
const titles = () => [...box.querySelectorAll(".library-item-title")].map((t) => t.textContent);
const choose = async (book: number, item: string) => {
  await act(async () => box.querySelectorAll<HTMLButtonElement>(".library-item-menu-button")[book].click());
  await act(async () => [...document.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')].find((b) => b.textContent === item)!.click());
};

it("shows the books in the order of the list, and moves one from its menu", async () => {
  await show();
  expect(titles()).toEqual(["Book c", "Book a", "Book b"]);
  await choose(2, "Move to the front");
  expect(titles()).toEqual(["Book b", "Book c", "Book a"]);
  expect(list).toEqual(["b", "c", "a"]);
});

it("puts the order back when it couldn't be saved", async () => {
  await show();
  fail = true;
  await choose(0, "Move later");
  expect(titles()).toEqual(["Book c", "Book a", "Book b"]);
});

it("takes a book off, and undoes that in its place", async () => {
  await show();
  await choose(1, "Remove from Read next");
  expect(titles()).toEqual(["Book c", "Book b"]);
  await act(async () => box.querySelector<HTMLButtonElement>(".toast-action")!.click());
  expect(titles()).toEqual(["Book c", "Book a", "Book b"]);
});

it("isn't there without books, or during a search", async () => {
  await show({ hidden: true });
  expect(box.querySelector("section")).toBeNull();
  await show({ docs: [] });
  expect(box.querySelector("section")).toBeNull();
});
