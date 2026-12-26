import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useWindowDrop } from "./useWindowDrop";

function Probe({ onFiles }: { onFiles: (files: File[]) => void }) {
  useWindowDrop(onFiles);
  return <div id="area" onDrop={(e) => e.preventDefault()} />;
}

let host: HTMLDivElement;
let root: Root;
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

function fire(target: EventTarget, type: string, files: File[]): Event {
  const e = new Event(type, { bubbles: true, cancelable: true });
  Object.defineProperty(e, "dataTransfer", { value: { types: ["Files"], files, dropEffect: "none" } });
  target.dispatchEvent(e);
  return e;
}

it("takes files dropped anywhere, and lets a drop area of its own keep its drop", async () => {
  const onFiles = vi.fn();
  await act(async () => root.render(<Probe onFiles={onFiles} />));
  const books = [new File(["a"], "a.epub"), new File(["b"], "b.epub")];
  expect(fire(document.body, "dragover", books).defaultPrevented).toBe(true);
  const e = fire(document.body, "drop", books);
  expect(e.defaultPrevented).toBe(true);
  expect(onFiles).toHaveBeenCalledWith(books);
  onFiles.mockClear();
  fire(host.querySelector("#area")!, "drop", books);
  expect(onFiles).not.toHaveBeenCalled();
});

it("leaves alone a drag that started in the app, like a book's cover (#336)", async () => {
  const onFiles = vi.fn();
  await act(async () => root.render(<Probe onFiles={onFiles} />));
  const cover = [new File(["c"], "cover.jpg")];
  fire(host, "dragstart", cover);
  expect(fire(document.body, "dragover", cover).defaultPrevented).toBe(false);
  fire(document.body, "drop", cover);
  expect(onFiles).not.toHaveBeenCalled();
  fire(host, "dragend", cover);
  fire(document.body, "drop", cover);
  expect(onFiles).toHaveBeenCalledWith(cover);
});

it("gives the files to a dialog over the page while it is up", async () => {
  const page = vi.fn();
  const dialog = vi.fn();
  const books = [new File(["a"], "a.epub")];
  await act(async () => root.render(<Probe onFiles={page} />));
  await act(async () => root.render(<><Probe onFiles={page} /><Probe key="dialog" onFiles={dialog} /></>));
  fire(document.body, "drop", books);
  expect([page.mock.calls.length, dialog.mock.calls.length]).toEqual([0, 1]);
  await act(async () => root.render(<Probe onFiles={page} />));
  fire(document.body, "drop", books);
  expect([page.mock.calls.length, dialog.mock.calls.length]).toEqual([1, 1]);
});
