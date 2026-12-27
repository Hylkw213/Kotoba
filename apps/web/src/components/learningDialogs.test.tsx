/** Language learning (#325): choosing what stands beside a book, and the
 * popup of a clicked word. */
import { shortDefinition } from "./WordMeanings";
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Lookup, Match, ReferenceState } from "../api/learning";
import type { Document } from "../api/types";
import { useLearningStore, type OpenWord } from "../store/learning";
import { useReaderStore } from "../store/reader";
import { EditionDialog } from "./EditionDialog";
import { useLearningBook } from "../lib/useLearningBook";
import { LearningHost } from "./LearningHost";
import { LearningMenu } from "./LearningMenu";
import { WordPopover } from "./WordPopover";

const api = vi.hoisted(() => ({
  getReference: vi.fn(),
  setReference: vi.fn(),
  translateGaps: vi.fn(),
  getReferenceText: vi.fn(() => new Promise(() => {})),
  listLearningModels: vi.fn(),
  lookUp: vi.fn(), findInTranslation: vi.fn(async (_body: object): Promise<unknown> => null),
  putWord: vi.fn(),
  listDictionaries: vi.fn(async (): Promise<object[]> => []),
  installDictionary: vi.fn(async () => []),
  getWordStatus: vi.fn(async () => ({})),
  sayUrl: () => "/say",
}));
vi.mock("../api/learning", () => api);
vi.mock("../api/sse", () => ({ globalEventsUrl: () => "/events", subscribeToEvents: () => ({ close() {} }) }));
const player = vi.hoisted(() => ({ play: vi.fn(), seekToSentence: vi.fn() }));
vi.mock("../player/PlayerContext", () => ({ usePlayer: () => player, usePlayerOptional: () => player }));

let root: Root;
let box: HTMLDivElement;
beforeEach(() => {
  vi.clearAllMocks();
  box = document.createElement("div");
  document.body.appendChild(box);
  root = createRoot(box);
});
afterEach(() => {
  act(() => root.unmount());
  box.remove();
});
const show = (el: ReactElement) => act(async () => root.render(el));
const button = (name: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].find(
    (b) => b.getAttribute("aria-label") === name || b.textContent!.trim() === name,
  )!;
const click = (name: string) => act(async () => button(name).click());

function Book() {
  useLearningBook();
  return null;
}

describe("the learning edition of a book", () => {
  const doc = (id: string, title: string, language: string) => ({ id, title, language, status: "ready" }) as Document;
  const ready = (over: Partial<ReferenceState>): ReferenceState => ({
    document_id: "es", kind: "translation", reference_document_id: null, reference_title: null, language: "en",
    status: "waiting", stage: null, pct: null, done: null, total: null, eta_s: null, error: null, covered: null, ...over,
  });
  beforeEach(() => {
    useReaderStore.setState({
      currentDoc: null,
      documents: [doc("es", "Oliver Twist (es)", "es"), doc("nl", "Oliver Twist", "nl"), doc("fr", "Autre livre", "fr")],
      settings: { languages_read: ["nl", "en"] } as never,
    });
    api.getReference.mockResolvedValue(null);
    api.listLearningModels.mockResolvedValue([
      { id: "matcher", size_mb: 485, license: "Apache-2.0", downloaded: false },
      { id: "translator", size_mb: 3000, license: "Apache-2.0", downloaded: false },
    ]);
  });

  it("offers the books in a language the user reads first, and says what is downloaded", async () => {
    api.setReference.mockResolvedValue(ready({ kind: "edition", reference_document_id: "nl", reference_title: "Oliver Twist" }));
    await show(<EditionDialog docId="es" onClose={() => {}} />);
    await click("From your library…");
    const books = [...document.querySelectorAll<HTMLElement>(".edition-book")];
    expect(books.map((b) => b.textContent)).toEqual([expect.stringContaining("Dutch"), expect.stringContaining("French")]);
    await act(async () => books[0].click());
    expect(document.body.textContent).toContain("485 MB");
    await click("Use this translation");
    expect(api.setReference).toHaveBeenCalledWith("es", { reference_document_id: "nl" });
    expect(document.body.textContent).toContain("Waiting");
  });

  it("offers to translate what the other book lacks, and says what that downloads", async () => {
    const pair = ready({ kind: "edition", reference_document_id: "nl", reference_title: "Oliver Twist", status: "ready", covered: 0.82 });
    api.getReference.mockResolvedValue(pair);
    api.translateGaps.mockResolvedValue({ ...pair, stage: "downloading", pct: 3 });
    await show(<EditionDialog docId="es" onClose={() => {}} />);
    await click("Translate them (3.0 GB download)");
    expect(api.translateGaps).toHaveBeenCalledWith("es");
    expect(document.body.textContent).toContain("Downloading the translator");
  });

  it("translates by machine when there is no edition, and calls it that", async () => {
    api.setReference.mockResolvedValue(ready({ language: "nl" }));
    await show(<EditionDialog docId="es" onClose={() => {}} />);
    await click("Use a machine translation");
    expect(document.body.textContent).toContain("It makes mistakes");
    await click("Use this translation");
    expect(api.setReference).toHaveBeenCalledWith("es", { translate_to: "nl" });
    expect(document.body.textContent).toContain("Machine translation into Dutch");
  });
});

describe("the popup of a word", () => {
  const open: OpenWord = {
    sentenceId: "s1", token: [9, 16, 0, null], surface: "hablaba", lemma: "hablar", chapterId: "c1", at: { x: 10, y: 10 }, wasPlaying: true,
  };
  const found = (over: Partial<Lookup>): Lookup => ({
    language: "es", word: "hablaba", lemma: "hablar", mark: null, form: null, characters: [], parts: [], phrases: [], saved: null, wanted_language: null, wanted_installed: false,
    entries: [{ word: "hablar", reading: null, kind: "verb", meanings: ["to speak (words)", "to talk"], brief: ["to speak", "talk"], short: ["to speak", "to talk"] }],
    dictionary: { language: "en", installed: true, name: "WikDict", size_mb: 10 }, ...over,
  });
  const match: Match = [["s1"], ["r1"], "While he spoke.", 0.9];
  beforeEach(() => {
    useLearningStore.setState({
      docId: "d1", language: "es", statuses: {}, openWord: open, matches: new Map([["s1", match]]),
      text: { kind: "translation", language: "en", reference_document_id: null, chapters: {}, matches: [match] },
    });
    useReaderStore.setState({
      text: { chapters: [], blocks: [{
        id: "b", text: "Mientras hablaba.", char_start: 0, char_end: 17, sentences: [{ id: "s1", char_start: 0, char_end: 17 }],
      }] } as never,
    });
  });

  it("saves the word with its sentence and translation", async () => {
    api.lookUp.mockResolvedValue(found({}));
    api.putWord.mockResolvedValue({ note: null });
    await show(<WordPopover open={open} />);
    expect(document.body.textContent).toContain("In the text: hablaba");
    // A word or two, and no way to more that there isn't.
    expect(document.querySelector(".word-brief")?.textContent).toBe("to speak, talk");
    await click("Save");
    expect(api.putWord).toHaveBeenCalledWith("es", "hablar", {
      saved: true, status: "learning", surface: "hablaba", reading: null, definition: "to speak, talk",
      document_id: "d1", sentence_id: "s1", sentence: "Mientras hablaba.", reference: "While he spoke.",
    });
    expect(button("Saved")).toBeTruthy();
  });

  it("shows every meaning when asked, and the saying the word is part of", async () => {
    const meanings = ["one", "two", "three", "four", "five", "virtuous"];
    api.lookUp.mockResolvedValue(
      found({
        entries: [{ word: "hablar", reading: null, kind: null, meanings, brief: ["one", "two"], short: meanings }],
        phrases: [{ word: "巧言令色", reading: "qiǎo yán lìng sè", kind: null, meanings: ["glib"], brief: ["glib"], short: ["glib"] }],
      }),
    );
    await show(<WordPopover open={open} />);
    expect(document.body.textContent).toMatch(/Here it is part of:巧言令色.*By itself:/);
    expect(document.body.textContent).not.toContain("virtuous");
    await click("All meanings");
    expect(document.body.textContent).toContain("virtuous");
    await click("Fewer meanings");
    expect(document.body.textContent).not.toContain("virtuous");
  });

  it("leaves out names and other words when the text has the word itself", async () => {
    const entry = (word: string, kind: string, said: string) => ({ word, reading: null, kind, meanings: [said], brief: [said], short: [said] });
    api.lookUp.mockResolvedValue(
      found({ entries: [entry("historia", "noun", "history"), entry("historiar", "verb", "to depict"), entry("historia", "adjective", "past"), entry("historia", "name", "a town")] }),
    );
    await show(<WordPopover open={{ ...open, surface: "Historia", lemma: "historia" }} />);
    expect([...document.querySelectorAll(".word-brief")].map((l) => l.textContent)).toEqual(["history", "past"]);
    await click("All meanings");
    expect(document.body.textContent).toContain("to depict");
  });

  it("puts the meaning it has in this sentence first, and saves that one", async () => {
    api.lookUp.mockResolvedValue(found({}));
    api.findInTranslation.mockResolvedValue({ before: "While he ", word: "talked", after: ".", sure: true, meaning: 1 });
    api.putWord.mockResolvedValue({ note: null });
    await show(<WordPopover open={open} />);
    expect(api.findInTranslation.mock.calls[0][0]).toMatchObject({ before: "Mientras ", word: "hablaba", after: ".", meanings: ["to speak (words)", "to talk"] });
    expect(document.querySelector("mark")?.textContent).toBe("talked");
    expect(document.querySelector(".word-brief")?.innerHTML).toBe("<b>to talk</b>, to speak");
    await click("All meanings");
    expect([...document.querySelectorAll(".word-entries ol li")].map((l) => l.textContent)).toEqual(["to talk · here", "to speak (words)"]);
    await click("Save");
    expect(api.putWord.mock.calls[0][2]).toMatchObject({ definition: "to talk, to speak" });
  });

  it("shows a machine's translation as one", async () => {
    api.findInTranslation.mockResolvedValue(null);
    api.lookUp.mockResolvedValue(found({}));
    await show(<WordPopover open={open} />);
    expect(document.body.textContent).not.toContain("Machine translation");
    // Also beside an edition that doesn't have this passage.
    const made: Match = [["s1"], [], "While he spoke.", 1];
    await act(async () => useLearningStore.setState({ matches: new Map([["s1", made]]) }));
    expect(document.body.textContent).toContain("While he spoke. Machine translation");
  });

  it("gets the dictionary that isn't there yet, and says which language it has", async () => {
    api.lookUp.mockResolvedValue(
      found({ entries: [], dictionary: { language: "en", installed: false, name: "WikDict", size_mb: 10 }, wanted_language: "nl" }),
    );
    await show(<WordPopover open={open} />);
    expect(document.body.textContent).toContain("Explained in English: there is no dictionary in Dutch here.");
    expect(api.installDictionary).toHaveBeenCalledWith("es", "en");
    expect(document.body.textContent).toContain("Getting the Spanish–English dictionary");
  });

  it("says so when a word could not be looked up, and tries again", async () => {
    api.lookUp.mockRejectedValueOnce(new Error("Internal Server Error")).mockResolvedValue(found({}));
    await show(<WordPopover open={open} />);
    expect(document.querySelector('[role="alert"]')?.textContent).toBe("Couldn't look this word up.");
    // What the sentence says is known all the same.
    expect(document.body.textContent).toContain("While he spoke.");
    await click("Try again");
    expect(document.querySelector('[role="alert"]')).toBeNull();
    expect(document.querySelector(".word-brief")?.textContent).toContain("to speak");
  });

  it("does not try again by itself when that failed", async () => {
    api.listDictionaries.mockResolvedValueOnce([
      { learning: "es", reading: "en", installed: false, progress: null, error: "The disk is full" },
    ]);
    api.lookUp.mockResolvedValue(found({ entries: [], dictionary: { language: "en", installed: false, name: "WikDict", size_mb: 10 } }));
    api.installDictionary.mockClear();
    await show(<WordPopover open={open} />);
    expect(document.body.textContent).toContain("The disk is full");
    expect(api.installDictionary).not.toHaveBeenCalled();
  });

  it("plays on when closed, and from the word when asked", async () => {
    const sentence = { id: "s1", char_start: 100, char_end: 140 };
    useReaderStore.setState({ text: { chapters: [], blocks: [{ id: "b1", chapter_id: "c1", text: "Mientras hablaba, comía.", char_start: 100, char_end: 140, sentences: [sentence] }] } as never });
    api.lookUp.mockResolvedValue(found({}));
    await show(<WordPopover open={open} />);
    await click("Read from here");
    expect(player.seekToSentence).toHaveBeenCalledWith("s1", 109);
    useReaderStore.setState({ text: null });
    expect(player.play).not.toHaveBeenCalled();
    expect(useLearningStore.getState().openWord).toBeNull();
  });
});

describe("learning per book", () => {
  const open = (doc: Partial<Document>) =>
    useReaderStore.setState({
      currentDocId: "d1",
      currentDoc: { id: "d1", language: "es", learning: false, ...doc } as Document,
      settings: { languages_read: ["en"] } as never,
    });
  const button = () => box.querySelector<HTMLButtonElement>(".learning-button");

  it("is turned on and off in the reader, also in a book in a language that isn't read", async () => {
    useLearningStore.setState({ docId: null, language: null });
    const speaks = { id: "k", voices: [{ id: "v", language: "es" }], languages: ["es"], capabilities: {} };
    useReaderStore.setState({
      engines: [speaks] as never,
      updateDocumentSettingsById: vi.fn(async (_id: string, update: object) => open(update)),
    });
    open({ language: "en" });
    await show(<><Book /><LearningHost /><LearningMenu /></>);
    expect(button()).toBeNull();
    await act(async () => open({}));
    await act(async () => button()!.click());
    expect(document.querySelector("#learning-pause")).toBeNull();
    const toggle = () => act(async () => document.querySelector<HTMLElement>("#learning-on")!.click());
    await toggle();
    expect(useReaderStore.getState().updateDocumentSettingsById).toHaveBeenCalledWith("d1", { learning: true });
    expect(useLearningStore.getState().language).toBe("es");
    expect(document.querySelector("#learning-pause")).not.toBeNull();
    await toggle();
    expect(useLearningStore.getState().language).toBeNull();
    expect(document.querySelector("#learning-pause")).toBeNull();
    useReaderStore.setState({ engines: [] });
  });

  it("is off until the book is in Learning, then has its button in the reader", async () => {
    useLearningStore.setState({ docId: null, language: null });
    open({});
    await show(<><Book /><LearningHost /><LearningMenu /></>);
    expect(useLearningStore.getState().language).toBeNull();
    expect(api.getReference).not.toHaveBeenCalled();
    expect(button()).toBeNull();
    await act(async () => open({ learning: true }));
    expect(useLearningStore.getState().language).toBe("es");
    expect(api.getReference).toHaveBeenCalledWith("d1");
    await act(async () => button()!.click());
    expect(document.querySelector("#learning-pause")).not.toBeNull();
  });

  it("goes by the book also when it is changed with the reader closed", async () => {
    useLearningStore.setState({ docId: null, language: null });
    open({ learning: true });
    await show(<Book />);
    expect(useLearningStore.getState().language).toBe("es");
    await act(async () =>
      useReaderStore.getState().onDocLearning({ doc_id: "d1", learning: false, engine_id: "kokoro", voice_id: "ef_dora" }),
    );
    expect(useLearningStore.getState().language).toBeNull();
    expect(useReaderStore.getState().currentDoc).toMatchObject({ id: "d1", voice_id: "ef_dora" });
  });
});

describe("the meaning saved with a word", () => {
  const entry = (word: string, kind: string, brief: string[]) => ({ word, kind, brief, short: brief, meanings: brief, reading: null }) as never;
  it("says nothing twice, and nothing of another word", () => {
    expect(shortDefinition([entry("cinco", "number", ["five"]), entry("cinco", "noun", ["five"])])).toBe("five");
    expect(shortDefinition([entry("más", "adverb", ["more", "most"]), entry("más", "adjective", ["more", "in addition"])])).toBe("more, most\nin addition");
    expect(shortDefinition([entry("ser", "verb", ["to be"]), entry("era", "noun", ["age"])])).toBe("to be");
    expect(shortDefinition([])).toBeNull();
  });
});
