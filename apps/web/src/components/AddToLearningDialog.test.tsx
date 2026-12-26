/** "Add to Learning" (#325): the book, then its translation. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document } from "../api/types";
import { useReaderStore } from "../store/reader";
import { AddToLearningDialog } from "./AddToLearningDialog";
import { booksToLearn } from "./PairForm";

const api = vi.hoisted(() => ({
  getReference: vi.fn(),
  setReference: vi.fn(),
  dictionaryFor: vi.fn(async (): Promise<unknown> => null),
  listDictionaries: vi.fn(async () => []),
  installDictionary: vi.fn(async () => []),
  listLearningModels: vi.fn(async () => []),
}));
vi.mock("../api/learning", () => api);
vi.mock("../api/sse", () => ({ globalEventsUrl: () => "/events", subscribeToEvents: () => ({ close() {} }) }));

const doc = (id: string, language: string | null, over: Partial<Document> = {}) =>
  ({ id, title: `Book ${id}`, language, status: "ready", learning: false, ...over }) as Document;
const engine = { id: "kokoro", name: "Kokoro", available: true, installed: true, voices: [{ id: "v", language: "es" }, { id: "w", language: "en" }] };

let root: Root;
let box: HTMLDivElement;
const update = vi.fn(async () => {});
beforeEach(() => {
  vi.clearAllMocks();
  api.getReference.mockResolvedValue(null);
  api.setReference.mockResolvedValue({ kind: "edition", language: "en", status: "waiting" });
  window.location.hash = "";
  box = document.createElement("div");
  document.body.appendChild(box);
  root = createRoot(box);
  useReaderStore.setState({
    documents: [doc("en", "en"), doc("es", "es"), doc("none", null)],
    engines: [engine] as never,
    settings: { languages_read: ["en"] } as never,
    updateDocumentSettingsById: update,
  });
});
afterEach(() => {
  act(() => root.unmount());
  box.remove();
});
const button = (name: string) => [...document.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent!.trim() === name)!;
const click = (name: string) => act(async () => button(name).click());
const pick = (title: string) =>
  act(async () => [...document.querySelectorAll<HTMLElement>(".edition-book")].find((o) => o.textContent!.includes(title))!.click());
const side = (n: 0 | 1) => document.querySelectorAll<HTMLElement>(".pair-side")[n];
const library = (n: 0 | 1) => act(async () => [...side(n).querySelectorAll("button")].find((b) => b.textContent === "From your library…")!.click());
const file = (name: string) => new File(["x"], name);
const drop = (files: File[], on: Element = document.body) =>
  act(async () => {
    const e = new Event("drop", { bubbles: true, cancelable: true });
    Object.defineProperty(e, "dataTransfer", { value: { types: ["Files"], files } });
    on.dispatchEvent(e);
  });
/** Uploads become books that are being read; `read` finishes one. */
const uploads = () =>
  useReaderStore.setState({
    uploadAndTrack: async (f: File) => {
      const d = doc(f.name, null, { status: "extracting" });
      useReaderStore.setState((s) => ({ documents: [d, ...s.documents] }));
      return d;
    },
  });
const read = (id: string, language: string) =>
  act(async () =>
    useReaderStore.setState((s) => ({ documents: s.documents.map((d) => (d.id === id ? { ...d, status: "ready", language } : d)) })),
  );
const show = (props: Partial<Parameters<typeof AddToLearningDialog>[0]> = {}) =>
  act(async () => root.render(<AddToLearningDialog onClose={() => {}} {...props} />));

describe("adding a book to learn with", () => {
  it("takes both from the library, says how it is going, and opens the book", async () => {
    const close = vi.fn();
    const added = vi.fn();
    await show({ onClose: close, onAdded: added });
    expect(button("Add to Language learning").disabled).toBe(true);
    await library(0);
    await pick("Book es");
    await library(1);
    await pick("Book en");
    api.getReference.mockResolvedValue({ document_id: "es", kind: "edition", language: "en", status: "running", stage: "matching", pct: 40, covered: null });
    await click("Add to Language learning");
    expect(api.setReference).toHaveBeenCalledWith("es", { reference_document_id: "en" });
    expect(update).toHaveBeenCalledWith("es", { learning: true });
    expect(added).toHaveBeenCalled();
    expect(close).not.toHaveBeenCalled();
    expect(document.body.textContent).toContain("Matching the sentences");
    await click("Start reading");
    expect(close).toHaveBeenCalled();
    expect(window.location.hash).toBe("#/doc/es");
  });

  it("sorts out two books dropped at once, whatever their order", async () => {
    uploads();
    await show();
    await drop([file("english.epub"), file("spanish.epub")]);
    expect(side(0).textContent).toContain("english");
    await read("english.epub", "en");
    expect(button("Add to Language learning").disabled).toBe(true);
    await read("spanish.epub", "es");
    expect(side(0).textContent).toContain("spanish");
    expect(side(1).textContent).toContain("english");
    await click("Add to Language learning");
    expect(api.setReference).toHaveBeenCalledWith("spanish.epub", { reference_document_id: "english.epub" });
  });

  it("starts with the books dropped on the page, each uploaded once", async () => {
    uploads();
    await show({ files: [file("a.epub"), file("b.epub")] });
    expect(useReaderStore.getState().documents.map((d) => d.id)).toEqual(["b.epub", "a.epub", "en", "es", "none"]);
  });

  it("puts one book in a language the user reads on the right, but leaves one dropped on a place there", async () => {
    uploads();
    await show();
    await drop([file("english.epub")]);
    await read("english.epub", "en");
    expect(side(1).textContent).toContain("english");
    await click("Choose another");
    await drop([file("other.epub")], side(0).querySelector(".pair-place")!);
    await read("other.epub", "en");
    expect(side(0).textContent).toContain("other");
  });

  it("says what is wrong with a file, and with two books in one language", async () => {
    uploads();
    await show();
    await drop([file("a.xyz")]);
    expect(document.body.textContent).toContain("Only PDF, EPUB");
    await click("Choose another");
    await drop([file("a.epub"), file("b.epub"), file("c.epub")]);
    expect(document.body.textContent).toContain("two files at most");
    await drop([file("a.epub"), file("b.epub")]);
    await read("a.epub", "es");
    await read("b.epub", "es");
    expect(document.body.textContent).toContain("Both are in Spanish");
    expect(button("Add to Language learning").disabled).toBe(true);
  });

  it("translates by machine when there is no second book", async () => {
    await show({ docId: "es" });
    await click("Use a machine translation");
    await click("Add to Language learning");
    expect(api.setReference).toHaveBeenCalledWith("es", { translate_to: "en" });
  });

  it("can do without a translation", async () => {
    await show({ docId: "es" });
    await click("Add without a translation");
    expect(api.setReference).not.toHaveBeenCalled();
    expect(update).toHaveBeenCalledWith("es", { learning: true });
    expect(document.body.textContent).toContain("It has no translation");
  });

  it("keeps the translation a book had before", async () => {
    api.getReference.mockResolvedValue({ document_id: "es", kind: "translation", reference_document_id: null, language: "en", status: "ready", covered: null });
    await show({ docId: "es" });
    await click("Add to Language learning");
    expect(api.setReference).not.toHaveBeenCalled();
    expect(update).toHaveBeenCalledWith("es", { learning: true });
  });

  it("asks the language of a book that has none", async () => {
    const details = vi.fn(async () => {});
    useReaderStore.setState({ updateDocumentDetails: details });
    await show({ docId: "none" });
    expect(document.body.textContent).not.toContain("Add without a translation");
    await act(async () => {
      const select = document.querySelector<HTMLSelectElement>('select[aria-label="Language of Book none"]')!;
      select.value = "es";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(details).toHaveBeenCalledWith("none", { language: "es" });
  });

  it("says so when the two turn out to be different books, and lets another be chosen", async () => {
    await show({ docId: "es" });
    await library(1);
    await pick("Book en");
    api.getReference.mockResolvedValue({ document_id: "es", kind: "edition", reference_title: "Book en", language: "en", status: "ready", covered: 0.2 });
    await click("Add to Language learning");
    expect(document.body.textContent).toContain("don't look like the same book");
    await click("Choose another translation");
    expect(button("Use this translation").disabled).toBe(true);
    expect(side(0).textContent).toContain("Book es");
  });

  it("offers the dictionary the book needs", async () => {
    api.dictionaryFor.mockResolvedValueOnce({ language: "en", installed: false, name: "WikDict", size_mb: 10 });
    await show({ docId: "es" });
    await click("Add without a translation");
    await click("Download");
    expect(api.installDictionary).toHaveBeenCalledWith("es", "en");
  });

  it("remembers the language the user reads when Settings has none", async () => {
    const save = vi.fn(async () => {});
    useReaderStore.setState({ settings: { languages_read: [] } as never, saveSettings: save });
    await show({ docId: "es" });
    await click("Use a machine translation");
    await click("Add to Language learning");
    expect(save).toHaveBeenCalledWith({ languages_read: ["en"] });
  });
});

it("offers books a voice speaks and that aren't in Learning, the unread languages first", () => {
  const docs = [doc("en", "en"), doc("ko", "ko"), doc("es", "es-MX"), doc("in", "es", { learning: true }), doc("busy", "es", { status: "extracting" })];
  expect(booksToLearn(docs, ["en"], new Set(["es", "en"])).map((d) => d.id)).toEqual(["es", "en"]);
});
