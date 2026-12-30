import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it } from "vitest";
import { useFirstBooks } from "./firstBooks";

it("draws a window full of books first, all of them after that, and all at once from then on", async () => {
  const seen: number[] = [];
  function Probe() {
    seen.push(useFirstBooks());
    return null;
  }
  const root = createRoot(document.createElement("div"));
  act(() => root.render(<Probe />));
  expect(seen).toEqual([Math.ceil(window.innerWidth / 120) * Math.ceil(window.innerHeight / 200)]);
  await act(() => new Promise((r) => setTimeout(r, 60)));
  expect(seen.at(-1)).toBe(Infinity);
  seen.length = 0;
  act(() => root.render(<Probe key="again" />));
  expect(seen).toEqual([Infinity]);
  act(() => root.unmount());
});
