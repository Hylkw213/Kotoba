import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useReaderStore } from "../store/reader";
import { useUploadsStore } from "../store/uploads";
import { Upload } from "./Upload";

let host: HTMLDivElement;
let root: Root;
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  useUploadsStore.setState({ done: 0, total: 0, running: false, run: { added: [], failed: [] } });
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

async function drop(files: File[]): Promise<void> {
  const e = new Event("drop", { bubbles: true, cancelable: true });
  Object.defineProperty(e, "dataTransfer", { value: { types: ["Files"], files } });
  await act(async () => {
    host.querySelector(".upload-drop")!.dispatchEvent(e);
  });
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
  });
}

it("lets the picker choose several files", async () => {
  await act(async () => root.render(<Upload onUploaded={() => {}} />));
  expect(host.querySelector<HTMLInputElement>("#upload-input")!.multiple).toBe(true);
});

it("reads in every file dropped and sums them up, without opening one", async () => {
  const upload = vi.fn(async (f: File) => {
    if (f.name === "bad.epub") throw new Error("not a valid EPUB");
    return { id: f.name } as never;
  });
  useReaderStore.setState({ uploadAndTrack: upload } as never);
  const onUploaded = vi.fn();
  await act(async () => root.render(<Upload onUploaded={onUploaded} />));
  await drop([new File(["a"], "a.epub"), new File(["b"], "b.epub"), new File(["c"], "bad.epub")]);
  expect(upload).toHaveBeenCalledTimes(3);
  expect(onUploaded).not.toHaveBeenCalled();
  expect(host.querySelector(".upload-error")!.textContent).toBe(
    "Added 2 books. 1 file couldn't be read: bad.epub (not a valid EPUB).",
  );
});

it("opens a single book dropped, as before", async () => {
  useReaderStore.setState({ uploadAndTrack: vi.fn(async () => ({ id: "d1" }) as never) } as never);
  const onUploaded = vi.fn();
  await act(async () => root.render(<Upload onUploaded={onUploaded} />));
  await drop([new File(["a"], "a.epub")]);
  expect(onUploaded).toHaveBeenCalledWith("d1");
  expect(host.querySelector(".upload-error, .upload-summary")).toBeNull();
});
