/** A long book opened with its first chapters, and the rest arriving. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api/client";
import { useReaderStore } from "./reader";
import type { Chunk, Document, DocumentText } from "../api/types";

vi.mock("../api/client");

const doc = (over: Partial<Document> = {}) =>
  ({ id: "A", title: "A", status: "extracting", readable: true, position_sentence_id: null, ...over }) as Document;
const textOf = (...chapters: string[]) =>
  ({ title: "A", blocks: [], chapters: chapters.map((id) => ({ id, title: id, block_ids: [] })) }) as unknown as DocumentText;
const chunksOf = (n: number) => Array.from({ length: n }, (_, i) => ({ id: `c${i}`, index: i, text_hash: "h", sentence_ids: [`s${i}`] })) as Chunk[];

function serve(d: Document, text: DocumentText, n: number) {
  vi.mocked(api.getDocument).mockResolvedValue(d);
  vi.mocked(api.getDocumentText).mockResolvedValue(text);
  vi.mocked(api.getDocumentChunks).mockResolvedValue({ chunks: chunksOf(n), readiness: {} } as never);
}
const store = () => useReaderStore.getState();

describe("a book opened early", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    store().closeDocument();
    useReaderStore.setState({ documents: [doc({ readable: false })], textPartial: false });
  });

  it("opens by itself when its first chapters are ready", async () => {
    serve(doc({ readable: false }), textOf("one"), 2);
    await store().openDocument("A");
    expect(store().text).toBeNull();

    serve(doc(), textOf("one"), 2);
    await store().onExtractReadable("A");
    expect(store().text?.chapters).toHaveLength(1);
    expect(store().textPartial).toBe(true);
    expect(store().documents[0].readable).toBe(true);
  });

  it("only updates the library card of a book that isn't open", async () => {
    serve(doc(), textOf("one"), 2);
    await store().onExtractReadable("A");
    expect(store().documents[0].readable).toBe(true);
    expect(store().text).toBeNull();
  });

  it("adds the rest without closing the book or leaving the chapter", async () => {
    serve(doc(), textOf("one", "two"), 2);
    await store().openDocument("A");
    store().setCurrentChapter("two");
    serve(doc({ status: "ready" }), textOf("one", "two", "three"), 9);
    const seen: unknown[] = [];
    const stop = useReaderStore.subscribe((s) => seen.push(s.currentDoc && s.text));
    await store().onExtractDone("A");
    stop();
    expect(seen.every(Boolean)).toBe(true); // never unmounted in between
    expect(store().chunks).toHaveLength(9);
    expect(store().currentChapterId).toBe("two");
    expect(store().textPartial).toBe(false);
  });

  it.each([{ text_hash: "new" }, { sentence_ids: ["s0", "s0b"] }])("opens it anew when it was read in again and its text is another one", async (other) => {
    serve(doc(), textOf("one"), 2);
    await store().openDocument("A");
    serve(doc({ status: "ready" }), textOf("one"), 2);
    vi.mocked(api.getDocumentChunks).mockResolvedValue({ chunks: chunksOf(2).map((c) => ({ ...c, ...other })), readiness: {} } as never);
    let closed = false;
    const stop = useReaderStore.subscribe((s) => void (closed ||= s.text === null));
    await store().onExtractDone("A");
    stop();
    expect(closed).toBe(true);
    expect(store().chunks[0]).toMatchObject(other);
    expect(store().textPartial).toBe(false);
  });

  it("keeps what it has while the rest isn't there, or can't be fetched", async () => {
    serve(doc(), textOf("one"), 2);
    await store().openDocument("A");
    await store().completeText("A");
    expect(store().textPartial).toBe(true);
    vi.mocked(api.getDocument).mockRejectedValue(new Error("offline"));
    await store().onExtractDone("A");
    expect(store().chunks).toHaveLength(2);
    expect(store().textPartial).toBe(true);
  });

  it("shows a failure of the rest", async () => {
    serve(doc(), textOf("one"), 2);
    await store().openDocument("A");
    serve(doc({ status: "failed", readable: false, error: "disk full" }), textOf("one"), 2);
    await store().completeText("A");
    expect(store().currentDoc?.status).toBe("failed");
    expect(store().textPartial).toBe(false);
  });
});
