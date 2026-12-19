import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { EditDetailsDialog } from "./EditDetailsDialog";
import { useReaderStore } from "../store/reader";
import * as api from "../api/client";
import type { Document } from "../api/types";

const DOC = { id: "d1", title: "T", language: "en", detected_language: "en", language_override: null } as Document;

const save = vi.fn(async () => {});
const original = useReaderStore.getState();
let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  save.mockClear();
  useReaderStore.setState({ engines: [], updateDocumentDetails: save });
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.restoreAllMocks();
  useReaderStore.setState(original);
});

async function open(doc: Document, onClose = () => {}): Promise<HTMLSelectElement> {
  await act(async () => root.render(<EditDetailsDialog doc={doc} onClose={onClose} />));
  return host.querySelector("select")!;
}

async function choose(select: HTMLSelectElement, value: string): Promise<void> {
  await act(async () => {
    select.value = value;
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

async function pressSave(): Promise<void> {
  await act(async () => host.querySelector<HTMLButtonElement>(".edit-details-save")!.click());
}

it("says which prepared audio changes before saving another language", async () => {
  const impact = vi.spyOn(api, "getLanguageImpact").mockResolvedValue({ changed_chunks: 5, prepared_chunks: 3 });
  const select = await open(DOC);
  expect(select.selectedOptions[0].textContent).toBe("Automatic (detected: English)");

  await choose(select, "nl");
  expect(host.textContent).toContain("3 prepared parts are read differently");
  expect(impact).toHaveBeenCalledWith("d1", "nl");

  await pressSave();
  expect(save).toHaveBeenCalledWith("d1", { language: "nl" });
});

it("goes back to automatic, and sends nothing when the language is unchanged", async () => {
  vi.spyOn(api, "getLanguageImpact").mockResolvedValue({ changed_chunks: 0, prepared_chunks: 0 });
  const onClose = vi.fn();
  const select = await open({ ...DOC, language: "nl", language_override: "nl" }, onClose);
  expect(select.value).toBe("nl");
  await pressSave();
  expect(onClose).toHaveBeenCalled();
  expect(save).not.toHaveBeenCalled();

  await choose(select, "");
  await pressSave();
  expect(save).toHaveBeenCalledWith("d1", { language: null });
});
