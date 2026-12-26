import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { DropArea } from "./DropArea";

let box: HTMLDivElement;
let root: Root;
beforeEach(() => {
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
});
afterEach(() => {
  act(() => root.unmount());
  box.remove();
});

function fire(type: string, files: File[] = [], relatedTarget: Element | null = null): Event {
  const e = new Event(type, { bubbles: true, cancelable: true });
  Object.defineProperty(e, "dataTransfer", { value: { types: ["Files"], files } });
  Object.defineProperty(e, "relatedTarget", { value: relatedTarget });
  act(() => void box.querySelector(".ui-drop-area")!.dispatchEvent(e));
  return e;
}
const lit = () => box.querySelector(".ui-drop-area--over") !== null;

it("lights up under a drag, also over what is in it, and takes the files", () => {
  const onFiles = vi.fn();
  act(() => root.render(<DropArea onFiles={onFiles}><span>here</span></DropArea>));
  fire("dragover");
  expect(lit()).toBe(true);
  // React's own leave events: `dragleave` onto a child.
  fire("dragleave", [], box.querySelector("span"));
  expect(lit()).toBe(true);
  fire("dragleave", [], document.body);
  expect(lit()).toBe(false);
  fire("dragover");
  const book = new File(["a"], "a.epub");
  expect(fire("drop", [book]).defaultPrevented).toBe(true);
  expect(onFiles).toHaveBeenCalledWith([book]);
  expect(lit()).toBe(false);
});

it("does nothing with a drop without files", () => {
  const onFiles = vi.fn();
  act(() => root.render(<DropArea onFiles={onFiles}>here</DropArea>));
  fire("drop");
  expect(onFiles).not.toHaveBeenCalled();
});
