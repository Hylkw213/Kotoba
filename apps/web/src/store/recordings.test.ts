/** Audiobooks read by a person: what is skipped, and a book that changes to one while it is open. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api/client";
import type { Block, Chunk, Document, Recording } from "../api/types";
import { hasPlayableAfter, isBlockSkipped, playableChunks, unreadParts } from "../player/textIndex";
import { useReaderStore } from "./reader";
import { useRecordingsStore, voiceNames } from "./recordings";

vi.mock("../api/client");

const chunk = (id: string, block: string, skipped = false) =>
  ({ id, index: +id.slice(1), block_id: block, skipped, text_hash: "h", sentence_ids: [`s${id}`] }) as Chunk;
const recording = (over: Partial<Recording> = {}) =>
  ({ document_id: "A", voice_id: "rec-1", narrator: "Jane Doe", status: "ready", own_text: false, ...over }) as Recording;
const doc = (over: Partial<Document> = {}) => ({ id: "A", title: "A", status: "ready", engine_id: "kokoro", voice_id: "af", ...over }) as Document;
const store = () => useReaderStore.getState();

describe("what a narrator leaves out", () => {
  const chunks = [chunk("c0", "b0", true), chunk("c1", "b1"), chunk("c2", "b1", true), chunk("c3", "b2", true)];
  const blocks = new Map(["b0", "b1", "b2"].map((id) => [id, { id, kind: "footnote", skippable: true } as unknown as Block]));
  const settings = { skip_captions: true, skip_footnotes: true, skip_tables: true, skip_front_matter: true, skip_references: true };

  it("is skipped, and nothing else: a footnote that is read is heard", () => {
    const prefs = { ...settings, unread: unreadParts(chunks) };
    expect(playableChunks(chunks, blocks, prefs).map((c) => c.id)).toEqual(["c1"]);
    expect([...blocks.values()].map((b) => isBlockSkipped(b, prefs))).toEqual([true, false, true]);
    expect(hasPlayableAfter(chunks, blocks, prefs, "c0")).toBe(true);
    expect(hasPlayableAfter(chunks, blocks, prefs, "c1")).toBe(false);
    expect(playableChunks(chunks, blocks, settings)).toEqual([]);
  });
});

describe("a recording that comes in", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useRecordingsStore.setState({ byDoc: {} });
    useReaderStore.setState({
      documents: [doc()],
      currentDocId: "A",
      currentDoc: doc({ position_sentence_id: "s1" }),
      text: { title: "A", blocks: [], chapters: [] } as never,
      chunks: [chunk("c0", "b0"), chunk("c1", "b1")],
      readiness: {},
    });
  });

  it("becomes the voice of the open book, which stays open", async () => {
    vi.mocked(api.getDocument).mockResolvedValue(doc({ engine_id: "recording", voice_id: "rec-1" }));
    vi.mocked(api.getDocumentChunks).mockResolvedValue({ chunks: [chunk("c0", "b0", true), chunk("c1", "b1")], readiness: { c0: "ready", c1: "ready" } } as never);
    await useRecordingsStore.getState().onChanged({ doc_id: "A", recording: recording(), parts_changed: true, voice_changed: true });
    expect(store().currentDoc).toMatchObject({ engine_id: "recording", voice_id: "rec-1", position_sentence_id: "s1" });
    expect(store().chunks.map((c) => c.skipped)).toEqual([true, false]);
    expect(store().readiness).toEqual({ c0: "ready", c1: "ready" });
  });

  it("only notes its progress otherwise", async () => {
    await useRecordingsStore.getState().onChanged({ doc_id: "A", recording: recording({ status: "listening", pct: 5 }), parts_changed: false, voice_changed: false });
    expect(useRecordingsStore.getState().byDoc.A.pct).toBe(5);
    expect(api.getDocument).not.toHaveBeenCalled();
    await useRecordingsStore.getState().onChanged({ doc_id: "A", recording: null, parts_changed: false, voice_changed: false });
    expect(useRecordingsStore.getState().byDoc.A).toBeUndefined();
  });

  it("is caught up with after the event connection was lost", async () => {
    vi.mocked(api.listRecordings).mockResolvedValue([recording()]);
    vi.mocked(api.getDocument).mockResolvedValue(doc({ engine_id: "recording", voice_id: "rec-1" }));
    vi.mocked(api.getDocumentChunks).mockResolvedValue({ chunks: [chunk("c0", "b0", true), chunk("c1", "b1")], readiness: { c1: "ready" } } as never);
    await useRecordingsStore.getState().eventsBack();
    expect(useRecordingsStore.getState().byDoc.A.status).toBe("ready");
    expect(store().currentDoc?.engine_id).toBe("recording");
    expect(store().readiness).toEqual({ c1: "ready" });
    expect(api.getDocumentText).not.toHaveBeenCalled();
  });

  it("gets the text that was written while the connection was lost", async () => {
    useReaderStore.setState({ currentDoc: doc({ engine_id: "recording", voice_id: "rec-1" }) });
    vi.mocked(api.listRecordings).mockResolvedValue([recording({ own_text: true })]);
    vi.mocked(api.getDocument).mockResolvedValue(doc({ engine_id: "recording", voice_id: "rec-1" }));
    vi.mocked(api.getDocumentText).mockResolvedValue({ title: "A", blocks: [], chapters: [] } as never);
    vi.mocked(api.getDocumentChunks).mockResolvedValue({ chunks: [chunk("c0", "b0"), chunk("c1", "b1"), chunk("c2", "b2")], readiness: {} } as never);
    await useRecordingsStore.getState().eventsBack();
    expect(store().chunks).toHaveLength(3);
  });

  it("leaves a book with another voice as it is when the connection is back", async () => {
    vi.mocked(api.listRecordings).mockResolvedValue([]);
    vi.mocked(api.getDocument).mockResolvedValue(doc());
    await useRecordingsStore.getState().eventsBack();
    expect(api.getDocumentChunks).not.toHaveBeenCalled();
  });

  it("grows with its text without closing the book", async () => {
    useReaderStore.setState({ currentDoc: doc({ engine_id: "recording", voice_id: "rec-1" }) });
    vi.mocked(api.getDocument).mockResolvedValue(doc({ engine_id: "recording", voice_id: "rec-1" }));
    vi.mocked(api.getDocumentText).mockResolvedValue({ title: "A", blocks: [], chapters: [] } as never);
    vi.mocked(api.getDocumentChunks).mockResolvedValue({ chunks: [chunk("c0", "b0"), chunk("c1", "b1"), chunk("c2", "b2")], readiness: {} } as never);
    let closed = false;
    const stop = useReaderStore.subscribe((s) => void (closed ||= s.text === null));
    await store().onExtractDone("A");
    stop();
    expect(closed).toBe(false);
    expect(store().chunks).toHaveLength(3);
  });

  it("is called by its narrator", () => {
    useRecordingsStore.setState({ byDoc: { A: recording(), B: recording({ voice_id: "rec-2", narrator: null }) } });
    expect(voiceNames({ engine_id: "recording", voice_id: "rec-1" }, [])).toEqual({ engine: "Audiobook", voice: "Jane Doe" });
    expect(voiceNames({ engine_id: "recording", voice_id: "rec-2" }, []).voice).toBe("Human narrator");
    expect(voiceNames({ engine_id: "gone", voice_id: "x" }, [])).toEqual({ engine: "gone", voice: null });
  });
});
