import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it } from "vitest";
import { DamagedTextNotice } from "./DamagedTextNotice";

function show(docId: string) {
  const box = document.createElement("div");
  const root = createRoot(box);
  act(() => root.render(<DamagedTextNotice docId={docId} />));
  return { box, close: () => act(() => root.unmount()) };
}

it("says the book is a bad scan, and not again once dismissed", () => {
  localStorage.clear();
  const first = show("a");
  expect(first.box.textContent).toContain("looks like a bad scan");
  act(() => first.box.querySelector("button")!.click());
  expect(first.box.textContent).toBe("");
  first.close();

  const again = show("a");
  expect(again.box.textContent).toBe("");
  again.close();
  const other = show("b");
  expect(other.box.textContent).toContain("looks like a bad scan");
  other.close();
});
