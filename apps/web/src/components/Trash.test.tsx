// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import * as api from "../api/client";
import type { Document } from "../api/types";
import { useReaderStore } from "../store/reader";
import { Trash } from "./Trash";

let root: Root;
let container: HTMLDivElement;
let trash: Document[];
const doc = (id: string, library_book_id: string | null = null) =>
  ({ id, title: `Book ${id}`, library_book_id, deleted_at: new Date().toISOString(), has_cover: false, cover_version: null }) as Document;
const button = (label: string) => container.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`)!;
const answer = (yes: "yes" | "no") => container.querySelector<HTMLButtonElement>(`[data-confirm="${yes}"]`)!;

const ask = (label: string) => {
  act(() => button(label).click());
  act(() => void vi.advanceTimersByTime(500));
};

beforeEach(async () => {
  vi.useFakeTimers();
  trash = [doc("a"), doc("b", "b.epub")];
  vi.spyOn(api, "listTrash").mockImplementation(async () => trash);
  useReaderStore.setState({ trash: [], trashLoading: false });
  container = document.body.appendChild(document.createElement("div"));
  root = createRoot(container);
  await act(async () => root.render(<Trash />));
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it("asks before it deletes a book forever", async () => {
  const del = vi.spyOn(api, "deleteForever").mockImplementation(async (id) => {
    trash = trash.filter((d) => d.id !== id);
    return "b.epub";
  });
  ask("Delete Book a forever");
  expect(container.textContent).toContain("This can't be undone.");
  act(() => answer("no").click());
  expect(del).not.toHaveBeenCalled();
  ask("Delete Book b forever");
  expect(container.textContent).toContain("Its file in your library folder is deleted too.");
  await act(async () => answer("yes").click());
  expect(del.mock.calls).toEqual([["b"]]);
  expect(useReaderStore.getState().notice).toContain("couldn't delete its file “b.epub”");
  expect(container.querySelectorAll(".trash-item")).toHaveLength(1);
});

it("says so when that, or restoring, doesn't work", async () => {
  vi.spyOn(api, "deleteForever").mockRejectedValue(new api.ApiError(500, "disk"));
  ask("Delete Book a forever");
  await act(async () => answer("yes").click());
  expect(container.textContent).toContain("Couldn't delete it. Try again.");
  vi.spyOn(api, "restoreDocument").mockRejectedValue(new api.ApiError(500, "disk"));
  await act(async () => button("Restore Book a").click());
  expect(container.textContent).toContain("Couldn't restore it. Try again.");
  expect(container.querySelectorAll(".trash-item")).toHaveLength(2);
});

it("takes a book that is gone already off the page, whatever an older answer says", async () => {
  vi.spyOn(api, "deleteForever").mockRejectedValue(new api.ApiError(404, "gone"));
  let late!: (d: Document[]) => void;
  vi.mocked(api.listTrash).mockImplementationOnce(() => new Promise((r) => (late = r)));
  void useReaderStore.getState().loadTrash();
  const before = trash;
  trash = [trash[1]];
  ask("Delete Book a forever");
  await act(async () => answer("yes").click());
  await act(async () => late(before));
  expect(container.querySelectorAll(".trash-item")).toHaveLength(1);
});

it("doesn't take the second click of a double click for the answer", async () => {
  const del = vi.spyOn(api, "deleteForever").mockResolvedValue(null);
  act(() => button("Delete Book a forever").click());
  await act(async () => answer("yes").click());
  expect(del).not.toHaveBeenCalled();
});
