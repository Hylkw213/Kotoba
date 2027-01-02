/** Adding an audiobook, and what the book says about it. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document, Recording } from "../api/types";
import { useReaderStore } from "../store/reader";
import { useRecordingsStore } from "../store/recordings";
import { AddAudiobookDialog, bookNamedLike } from "./AddAudiobookDialog";
import { RecordingFailed, RecordingNotice } from "./RecordingNotice";
import { RecordingVoice } from "./RecordingVoice";

const api = vi.hoisted(() => ({
  addRecording: vi.fn(),
  listRecordings: vi.fn(async (): Promise<unknown[]> => []),
  removeRecording: vi.fn(async () => {}),
  moveRecording: vi.fn(),
  retryRecording: vi.fn(),
  getDocument: vi.fn(),
  docCoverUrl: () => "/cover",
}));
vi.mock("../api/client", () => api);

const doc = (id: string, title: string, over: Partial<Document> = {}) =>
  ({ id, title, status: "ready", created_at: "", engine_id: "kokoro", ...over }) as Document;
const audio = (name: string) => new File(["x"], name, { type: "audio/mpeg" });
const recording = (over: Partial<Recording> = {}) =>
  ({ document_id: "oz", voice_id: "rec-1", narrator: null, status: "ready", duration_s: 7200, own_text: false, error: null, pct: null, stage: null, match: { parts: 9 }, ...over }) as Recording;

let root: Root;
let box: HTMLDivElement;
const show = (ui: React.ReactNode) => act(async () => root.render(ui));
const button = (text: string) => [...document.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent === text)!;
const click = (text: string) => act(async () => button(text).click());

beforeEach(() => {
  vi.clearAllMocks();
  (globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
  useReaderStore.setState({ documents: [doc("oz", "The Wonderful Wizard of Oz"), doc("emma", "Emma")] });
  useRecordingsStore.setState({ byDoc: {} });
  api.addRecording.mockResolvedValue(doc("oz", "The Wonderful Wizard of Oz"));
});
afterEach(() => {
  act(() => root.unmount());
  box.remove();
});

describe("adding an audiobook", () => {
  it("finds its book by the names of the files, and keeps the files in their order", async () => {
    const onClose = vi.fn();
    const files = [audio("Wonderful Wizard of Oz, The - 10.mp3"), audio("Wonderful Wizard of Oz, The - 9.mp3"), new File(["x"], "notes.txt")];
    await show(<AddAudiobookDialog chosen={files} onClose={onClose} />);
    expect(box.ownerDocument.body.textContent).toContain("One audiobook of 2 files");
    await click("Add audiobook");
    expect(api.addRecording).toHaveBeenCalledWith([files[1], files[0]], "oz", expect.any(AbortSignal));
    expect(onClose).toHaveBeenCalled();
  });

  it("makes a book of it when there is no ebook", async () => {
    await show(<AddAudiobookDialog chosen={[audio("unknown.m4b")]} onClose={() => {}} />);
    await click("Add audiobook");
    expect(api.addRecording).toHaveBeenCalledWith([expect.any(File)], null, expect.any(AbortSignal));
  });

  it("asks before it replaces the audiobook of a book that was here already", async () => {
    useRecordingsStore.setState({ byDoc: { oz: recording() } });
    const upload = vi.fn(async () => doc("oz", "The Wonderful Wizard of Oz"));
    const before = useReaderStore.getState().uploadAndTrack;
    useReaderStore.setState({ uploadAndTrack: upload });
    await show(<AddAudiobookDialog chosen={[audio("a.mp3"), new File(["x"], "cover.jpg"), new File(["x"], "oz.epub")]} onClose={() => {}} />);
    await click("Add audiobook");
    expect(api.addRecording).not.toHaveBeenCalled();
    expect(document.body.textContent).toContain("It replaces the audiobook this book has now.");
    await click("Replace audiobook");
    expect(upload).toHaveBeenCalledTimes(1);
    expect(api.addRecording).toHaveBeenCalledWith([expect.any(File)], "oz", expect.any(AbortSignal));
    useReaderStore.setState({ uploadAndTrack: before });
  });

  it("stops adding when it is cancelled", async () => {
    let signal: AbortSignal | undefined;
    api.addRecording.mockImplementation((...args: unknown[]) => {
      signal = args[2] as AbortSignal;
      return new Promise(() => {});
    });
    const onClose = vi.fn();
    await show(<AddAudiobookDialog chosen={[audio("unknown.mp3")]} onClose={onClose} />);
    await click("Add audiobook");
    expect(signal!.aborted).toBe(false);
    await click("Cancel");
    expect(signal!.aborted).toBe(true);
    expect(onClose).toHaveBeenCalled();
  });

  it("says what it doesn't use, and takes files dropped on it", async () => {
    const aax = new File(["x"], "bought.aax", { type: "audio/vnd.audible.aax" });
    await show(<AddAudiobookDialog chosen={[audio("a.mp3"), aax]} onClose={() => {}} />);
    expect(document.body.textContent).toContain("bought.aax is locked by Audible");
    const drop = Object.assign(new Event("drop", { cancelable: true }), {
      dataTransfer: { types: ["Files"], files: [audio("b.mp3"), new File(["x"], "one.epub"), new File(["x"], "two.epub")] },
    });
    await act(async () => void window.dispatchEvent(drop));
    expect(document.body.textContent).toContain("One audiobook of 2 files");
    expect(document.body.textContent).toContain("one.epub");
    expect(document.body.textContent).toContain("Left out: two.epub.");
  });

  it("keeps the discs of an audiobook apart", async () => {
    const from = (path: string) => Object.defineProperty(audio(path.split("/").at(-1)!), "webkitRelativePath", { value: path });
    const files = ["Oz/Disc 2/01.mp3", "Oz/Disc 10/01.mp3", "Oz/Disc 1/01.mp3", "Oz/Disc 1/02.mp3"].map(from);
    await show(<AddAudiobookDialog chosen={files} onClose={() => {}} />);
    await click("Add audiobook");
    expect(api.addRecording.mock.calls[0][0]).toEqual([files[2], files[3], files[0], files[1]]);
    expect(document.body.textContent).toContain("Disc 2/01.mp3");
  });

  it("says why it couldn't be added, and stays open", async () => {
    api.addRecording.mockRejectedValue(new Error("book.mp3 can't be read."));
    const onClose = vi.fn();
    await show(<AddAudiobookDialog chosen={[audio("book.mp3")]} onClose={onClose} />);
    await click("Add audiobook");
    expect(document.body.textContent).toContain("book.mp3 can't be read.");
    expect(onClose).not.toHaveBeenCalled();
  });

  it("doesn't take a short title for a word in a name", () => {
    expect(bookNamedLike([audio("It was a dark night.mp3")], [doc("it", "It")])).toBeUndefined();
    expect(bookNamedLike([audio("jane_austen-emma_01.mp3")], [doc("emma", "Emma")])?.id).toBe("emma");
  });
});

describe("the audiobook of a book", () => {
  it("is a voice to choose, and can be removed", async () => {
    useRecordingsStore.setState({ byDoc: { oz: recording({ narrator: "Jane Doe" }) } });
    const choose = vi.fn();
    await show(<RecordingVoice docId="oz" selected={false} onChoose={choose} />);
    await act(async () => box.querySelector<HTMLButtonElement>(".voice-row-select")!.click());
    expect(choose).toHaveBeenCalledWith("recording", "rec-1");
    expect(box.textContent).toContain("Jane Doe");
    await click("Remove");
    await act(async () => box.querySelector<HTMLButtonElement>('[data-confirm="yes"]')!.click());
    expect(api.removeRecording).toHaveBeenCalledWith("oz");
  });

  it("can become a book of its own when it is another book", async () => {
    const book = doc("oz", "The Wonderful Wizard of Oz");
    useRecordingsStore.setState({ byDoc: { oz: recording({ status: "failed", error: "It is another book." }) } });
    api.moveRecording.mockResolvedValue(doc("new", "Carol"));
    await show(<RecordingNotice doc={book} />);
    expect(box.textContent).toContain("It is another book.");
    await click("Make it a book of its own");
    expect(api.moveRecording).toHaveBeenCalledWith("oz", null);
    expect(window.location.hash).toBe("#/doc/new");
  });

  it("moves only to a book without one, and says why when it can't", async () => {
    useReaderStore.setState({ documents: [doc("heard", "Heard"), doc("oz", "Oz"), doc("emma", "Emma")] });
    useRecordingsStore.setState({ byDoc: { heard: recording({ own_text: true }), oz: recording() } });
    api.moveRecording.mockRejectedValue(new Error("That book has an audiobook already."));
    await show(<RecordingVoice docId="heard" selected onChoose={() => {}} />);
    await click("I have the ebook…");
    const books = [...document.querySelectorAll<HTMLElement>(".edition-book")];
    expect(books.map((b) => b.textContent)).toEqual([expect.stringContaining("Emma")]);
    await act(async () => (books[0].matches("button") ? books[0] : books[0].querySelector("button"))!.click());
    expect(api.moveRecording).toHaveBeenCalledWith("heard", "emma");
    expect(document.querySelector('[role="dialog"]')!.textContent).toContain("That book has an audiobook already.");
  });

  it("doesn't promise the narrator to who chose another voice", async () => {
    const book = doc("oz", "Oz");
    useRecordingsStore.setState({ byDoc: { oz: recording({ status: "listening", pct: 40, used: false }) } });
    await show(<RecordingNotice doc={book} />);
    expect(box.textContent).toContain("goes on in the narrator's voice by itself");
    await act(async () => useRecordingsStore.setState({ byDoc: { oz: recording({ status: "listening", pct: 40, used: true }) } }));
    expect(box.textContent).not.toContain("by itself");
  });

  it("can be tried again when no text could be made of it", async () => {
    useRecordingsStore.setState({ byDoc: { oz: recording({ status: "failed", own_text: true, error: "No internet connection" }) } });
    api.retryRecording.mockResolvedValue(recording({ status: "waiting" }));
    await show(<RecordingFailed doc={doc("oz", "Oz", { status: "failed" })} />);
    expect(box.textContent).toContain("No internet connection");
    await click("Try again");
    expect(api.retryRecording).toHaveBeenCalledWith("oz");
  });

  it("says nothing once it is ready", async () => {
    useRecordingsStore.setState({ byDoc: { oz: recording() } });
    await show(<RecordingNotice doc={doc("oz", "Oz")} />);
    expect(box.textContent).toBe("");
  });
});
