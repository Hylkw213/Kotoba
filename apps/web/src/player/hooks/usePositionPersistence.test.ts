import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Chunk } from "../../api/types";
import { useAudioStore } from "../../store/audio";
import { useReaderStore } from "../../store/reader";
import { createPlayerRuntime, type PlayerRuntime } from "../playerRuntime";
import { persistPositionNow } from "./usePositionPersistence";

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
