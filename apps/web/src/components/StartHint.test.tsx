import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it } from "vitest";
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
