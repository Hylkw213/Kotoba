import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ getChapterWords: vi.fn() }));
vi.mock("../api/learning", () => api);
import { ApiError } from "../api/client";
import { useLearningStore } from "../store/learning";
import { StartHint } from "./StartHint";

it("says what the first click does, until the book is read or words are asked for", () => {
  const before = useLearningStore.getState();
  const box = document.createElement("div");
  const root = createRoot(box);
  act(() => root.render(<StartHint />));
  expect(box.textContent).toBe("");
  act(() => useLearningStore.setState({ language: "es", began: false }));
  expect(box.textContent).toContain("Click where you want to start listening");
  act(() => box.querySelector("button")!.click());
  expect(useLearningStore.getState().began).toBe(true);
  expect(box.textContent).toBe("");
  act(() => root.unmount());
  useLearningStore.setState(before, true);
});

it("says that words can't be looked up, and asks for them again", async () => {
  vi.useFakeTimers();
  const before = useLearningStore.getState();
  const box = document.createElement("div");
  const root = createRoot(box);
  act(() => root.render(<StartHint />));
  api.getChapterWords.mockRejectedValueOnce(new ApiError(500, "Internal Server Error"));
  useLearningStore.setState({ docId: "d", language: "es", began: true });
  await act(async () => useLearningStore.getState().loadWords("c1"));
  expect(box.textContent).toContain("Words can't be looked up right now");
  let answer = (_: object) => {};
  api.getChapterWords.mockReturnValueOnce(new Promise((ok) => (answer = ok)));
  act(() => box.querySelector("button")!.click());
  // It stays until they are there.
  expect(box.textContent).toContain("Trying…");
  await act(async () => answer({ lemmas: [], sentences: {} }));
  expect(box.textContent).toBe("");
  expect(useLearningStore.getState().words.c1).toBeTruthy();
  act(() => root.unmount());
  useLearningStore.setState(before, true);
  vi.useRealTimers();
});
