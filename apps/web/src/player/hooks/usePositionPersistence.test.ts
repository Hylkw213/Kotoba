import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Chunk, DocPositionEvent, DocumentText } from "../../api/types";
import { decodedChunks, useAudioStore } from "../../store/audio";
import { resetOwnPositionWrite, useReaderStore } from "../../store/reader";
import { createPlayerRuntime, type PlayerRuntime } from "../playerRuntime";
import { applyRemotePosition, persistPositionNow } from "./usePositionPersistence";

const chunks = [
  { id: "c1", index: 0, block_id: "b1", sentence_ids: ["s1"] },
  { id: "c2", index: 1, block_id: "b1", sentence_ids: ["s2"] },
] as unknown as Chunk[];

describe("persistPositionNow", () => {
  let rt: PlayerRuntime;
  let save: ReturnType<typeof vi.fn>;
  let original: unknown;

  beforeEach(() => {
    rt = createPlayerRuntime();
    rt.engine = { currentPosition: () => ({ chunkId: "c1", offsetS: 2.5 }) } as never;
    save = vi.fn();
    original = useReaderStore.getState().updateDocumentPositionById;
    useReaderStore.setState({
      chunks,
      currentDoc: { id: "d1" } as never,
      updateDocumentPositionById: save as never,
    });
    useAudioStore.setState({ docId: "d1", currentSentenceId: "s1" });
  });
  afterEach(() => {
    useReaderStore.setState({
      chunks: [],
      currentDoc: null,
      updateDocumentPositionById: original as never,
    });
    useAudioStore.getState().reset();
  });

  it("saves the sentence and engine offset when sentence and engine agree on the chunk", () => {
    persistPositionNow(rt);
    expect(save).toHaveBeenCalledWith("d1", { position_sentence_id: "s1", position_offset_s: 2.5 }, undefined);
  });

  it("saves offset 0 when the sentence is in a different chunk than the engine", () => {
    useAudioStore.setState({ currentSentenceId: "s2" });
    persistPositionNow(rt);
    expect(save).toHaveBeenCalledWith("d1", { position_sentence_id: "s2", position_offset_s: 0 }, undefined);
  });

  it("addresses the write by the given doc id and forwards keepalive", () => {
    persistPositionNow(rt, "d1", { keepalive: true });
    expect(save).toHaveBeenCalledWith("d1", expect.anything(), { keepalive: true });
  });

  it("saves nothing when the audio store belongs to another document", () => {
    persistPositionNow(rt, "other");
    useAudioStore.setState({ docId: "d2" });
    persistPositionNow(rt);
    expect(save).not.toHaveBeenCalled();
  });

  it("saves nothing without an engine, position or sentence", () => {
    useAudioStore.setState({ currentSentenceId: null });
    persistPositionNow(rt);
    rt.engine = null;
    useAudioStore.setState({ currentSentenceId: "s1" });
    persistPositionNow(rt);
    expect(save).not.toHaveBeenCalled();
  });
});

describe("applyRemotePosition", () => {
  const chunks2 = [
    { id: "c1", index: 0, block_id: "b1", sentence_ids: ["s1", "s1b"], char_start: 0 },
    { id: "c2", index: 1, block_id: "b1", sentence_ids: ["s2"], char_start: 100 },
  ] as unknown as Chunk[];
  const text = {
    blocks: [
      {
        id: "b1",
        sentences: [
          { id: "s1", char_start: 0, char_end: 40 },
          { id: "s1b", char_start: 40, char_end: 90 },
          { id: "s2", char_start: 100, char_end: 150 },
        ],
      },
    ],
  } as unknown as DocumentText;
  let rt: PlayerRuntime;
  let seek: ReturnType<typeof vi.fn>;
  const evt = (over: Partial<DocPositionEvent> = {}): DocPositionEvent => ({
    doc_id: "d1",
    position_sentence_id: "s2",
    position_offset_s: 4.2,
    reading_progress: 0.5,
    finished: false,
    last_active_at: null,
    ...over,
  });

  beforeEach(() => {
    rt = createPlayerRuntime();
    seek = vi.fn();
    rt.engine = {
      currentPosition: () => ({ chunkId: "c1", offsetS: 1 }),
      seekToChunk: seek,
    } as never;
    resetOwnPositionWrite();
    useReaderStore.setState({ chunks: chunks2, text, currentDoc: { id: "d1" } as never, currentDocId: "d1" });
    useAudioStore.setState({ docId: "d1", currentSentenceId: "s1", playbackState: "paused" });
  });
  afterEach(() => {
    vi.restoreAllMocks();
    useReaderStore.setState({ chunks: [], text: null, currentDoc: null, currentDocId: null });
    useAudioStore.getState().reset();
  });

  it("re-primes a paused open doc at the event's chunk and in-chunk offset, and seeds the store", () => {
    applyRemotePosition(rt, evt());
    expect(seek).toHaveBeenCalledWith("c2", 4.2);
    const a = useAudioStore.getState();
    expect(a.currentChunkId).toBe("c2");
    expect(a.currentSentenceId).toBe("s2");
  });

  it("ignores the event while actively playing", () => {
    useAudioStore.setState({ playbackState: "playing" });
    applyRemotePosition(rt, evt());
    expect(seek).not.toHaveBeenCalled();
  });

  it("ignores an event for another document", () => {
    applyRemotePosition(rt, evt({ doc_id: "other" }));
    expect(seek).not.toHaveBeenCalled();
  });

  it("ignores events while the chunks aren't loaded", () => {
    useReaderStore.setState({ chunks: [] });
    applyRemotePosition(rt, evt());
    expect(seek).not.toHaveBeenCalled();
  });

  it("ignores the echo of this client's own save", async () => {
    const original = useReaderStore.getState().updateDocumentPositionById;
    useReaderStore.setState({ updateDocumentPositionById: vi.fn() as never });
    // Real implementation records the write; call it with the API stubbed.
    const api = await import("../../api/client");
    vi.spyOn(api, "updateDocumentPosition").mockResolvedValue({ id: "d1" } as never);
    useReaderStore.setState({ updateDocumentPositionById: original });
    await useReaderStore
      .getState()
      .updateDocumentPositionById("d1", { position_sentence_id: "s2", position_offset_s: 0 });
    applyRemotePosition(rt, evt({ position_offset_s: 0 }));
    expect(seek).not.toHaveBeenCalled();
  });

  it("skips a position the engine is already at (within 0.5 s)", () => {
    applyRemotePosition(rt, evt({ position_sentence_id: "s1", position_offset_s: 1.2 }));
    expect(seek).not.toHaveBeenCalled();
  });

  it("falls back to the sentence's start when the offset is 0", () => {
    vi.spyOn(decodedChunks, "get").mockReturnValue({
      words: [
        { w: "a", s: 0, e: 1, char_start: 0, char_end: 5 },
        { w: "b", s: 3.3, e: 4, char_start: 45, char_end: 50 },
      ],
    } as never);
    applyRemotePosition(rt, evt({ position_sentence_id: "s1b", position_offset_s: 0 }));
    expect(seek).toHaveBeenCalledWith("c1", 3.3);
  });
});
