import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { SavedWord } from "../api/learning";
import { useReaderStore } from "../store/reader";
import { filterWords, MarkedSentence, WordsTab } from "./WordsTab";

const api = vi.hoisted(() => ({
  listSavedWords: vi.fn(),
  putWord: vi.fn(async () => ({})),
  sayUrl: () => "/say",
  exportUrl: () => "/export",
}));
vi.mock("../api/learning", () => api);
vi.mock("../api/sse", () => ({ globalEventsUrl: () => "/events", subscribeToEvents: () => ({ close() {} }) }));

const word = (over: Partial<SavedWord>): SavedWord =>
  ({
    language: "es", lemma: "perro", surface: "perros", status: "learning", saved: true, reading: null, definition: "dog", note: null,
    sentence_id: "s7", sentence: "Los perros ladran.", reference: "The dogs bark.", document_id: "d1", document_title: "Un libro",
    ...over,
  }) as SavedWord;

describe("WordsTab", () => {
  let root: Root;
  let box: HTMLDivElement;
  beforeEach(() => {
    box = document.createElement("div");
    document.body.appendChild(box);
    root = createRoot(box);
    api.putWord.mockClear();
    useReaderStore.setState({ documents: [{ id: "d1" }] as never });
  });
  afterEach(() => {
    act(() => root.unmount());
    box.remove();
  });
  const show = async (words: SavedWord[], onOpenBook = vi.fn()) => {
    api.listSavedWords.mockResolvedValue(words);
    await act(async () => root.render(<WordsTab header={(t) => <div>{t}</div>} onOpenBook={onOpenBook} />));
    return onOpenBook;
  };

  it("says how to save the first word", async () => {
    await show([]);
    expect(box.textContent).toContain("No saved words yet");
    expect(box.textContent).not.toContain("Export");
  });

  it("shows one language at a time, the sentence with the word marked", async () => {
    await show([word({}), word({ language: "ja", lemma: "犬", surface: "犬", sentence: "犬がいる。" })]);
    const tabs = [...box.querySelectorAll('[role="tab"]')];
    expect(tabs.map((t) => t.textContent)).toEqual([expect.stringContaining("Japanese"), expect.stringContaining("Spanish")]);
    // The language of the newest word.
    expect(box.querySelector(".words-sentence strong")!.textContent).toBe("perros");
    act(() => (tabs[0] as HTMLElement).click());
    expect(box.querySelector(".words-lemma")!.textContent).toBe("犬");
  });

  const search = (text: string) =>
    act(() => {
      const input = box.querySelector("input")!;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, text);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });

  it("says in which language the searched word is", async () => {
    await show([word({}), word({ language: "nl", lemma: "hond", surface: "honden", sentence: "De honden." })]);
    search("honden");
    expect(box.textContent).toContain("No Spanish word found.");
    expect([...box.querySelectorAll('[role="tab"]')].map((t) => t.textContent)).toEqual(["Dutch1", "Spanish0"]);
  });

  it("shows a long list a part at a time, and searches all of it", async () => {
    await show(Array.from({ length: 250 }, (_, i) => word({ lemma: `palabra${i}` })));
    const rows = () => box.querySelectorAll(".words-row").length;
    expect(rows()).toBe(100);
    act(() => [...box.querySelectorAll("button")].find((b) => b.textContent === "Show more")!.click());
    expect(rows()).toBe(200);
    search("palabra249");
    expect(rows()).toBe(1);
  });

  it("changes a status, takes a word off the list and opens its book", async () => {
    const open = await show([word({})]);
    const button = (name: string) => [...box.querySelectorAll<HTMLElement>("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === name)!;
    await act(async () => button("Remove perro from the list").click());
    expect(api.putWord).toHaveBeenCalledWith("es", "perro", { saved: false });
    // Nothing of it is lost: one click brings it back, note and all.
    await act(async () => [...document.querySelectorAll<HTMLElement>("button")].find((b) => b.textContent === "Undo")!.click());
    expect(api.putWord).toHaveBeenLastCalledWith("es", "perro", { saved: true });
    act(() => button("Un libro").click());
    expect(open).toHaveBeenCalledWith("d1", "s7");
  });

  it("cancelling an export stops it", async () => {
    await show([word({})]);
    let signal: AbortSignal | undefined;
    vi.stubGlobal("fetch", (_: string, init: RequestInit) => ((signal = init.signal!), new Promise(() => {})));
    const press = (name: string) => act(async () => [...document.querySelectorAll("button")].find((b) => b.textContent!.startsWith(name))!.click());
    await press("Export…");
    await press("Export 1 word");
    expect(document.body.textContent).toContain("Reading the sentences out loud");
    expect(signal!.aborted).toBe(false);
    await press("Cancel");
    expect(signal!.aborted).toBe(true);
    vi.unstubAllGlobals();
  });

  it("does not offer to open a book that is in the trash", async () => {
    useReaderStore.setState({ documents: [] });
    await show([word({})]);
    expect(box.textContent).toContain("Un libro");
    expect([...box.querySelectorAll("button")].map((b) => b.textContent)).not.toContain("Un libro");
  });
});

describe("the word list's helpers", () => {
  it("searches every field", () => {
    const words = [word({}), word({ lemma: "gato", surface: "gato", definition: "cat", sentence: "El gato.", reference: null })];
    expect(filterWords(words, "es", "CAT").map((w) => w.lemma)).toEqual(["gato"]);
    expect(filterWords(words, "ja", "")).toEqual([]);
  });

  it("finds a word typed without its accents", () => {
    expect(filterWords([word({ lemma: "árbol" })], "es", "ARBOL")).toHaveLength(1);
  });

  it("marks the word itself, not the same letters in another one", () => {
    const parts = (surface: string, sentence: string) => MarkedSentence({ word: word({ surface, sentence }) })!.props.children;
    expect(parts("la", "Hola, la casa.")[0]).toBe("Hola, ");
    expect(parts("犬", "あの犬がいる。")[0]).toBe("あの");
  });

  it("shows a sentence whole when the word isn't literally in it", () => {
    expect(MarkedSentence({ word: word({ surface: "gato" }) })!.props.children).toBe("Los perros ladran.");
  });
});
