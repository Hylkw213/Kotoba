import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { later, loadLaterParts } from "./later";

const Hello = ({ name }: { name: string }) => <p>Hello {name}</p>;

function show(node: React.ReactNode) {
  const box = document.createElement("div");
  const root = createRoot(box);
  act(() => root.render(node));
  return { box, close: () => act(() => root.unmount()) };
}

it("shows a part once its code is there, and at once when that came before", async () => {
  const load = vi.fn(async () => Hello);
  const Part = later(load);
  expect(load).not.toHaveBeenCalled();
  const first = show(<Part name="you" />);
  expect(first.box.textContent).toBe("");
  await act(async () => {});
  expect(first.box.textContent).toBe("Hello you");
  const second = show(<Part name="again" />);
  expect(second.box.textContent).toBe("Hello again");
  await loadLaterParts();
  expect(load).toHaveBeenCalledTimes(1);
  first.close();
  second.close();
});

it("tries again the next time when the code didn't load", async () => {
  const error = vi.spyOn(console, "error").mockImplementation(() => {});
  const load = vi.fn(async () => Hello).mockRejectedValueOnce(new Error("gone"));
  const Part = later(load);
  const first = show(<Part name="you" />);
  await act(async () => {});
  expect(first.box.textContent).toBe("");
  first.close();
  const second = show(<Part name="you" />);
  await act(async () => {});
  expect(second.box.textContent).toBe("Hello you");
  second.close();
  error.mockRestore();
});
