import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Chunk, Document, DocumentText } from "../api/types";
import { decodedChunks, useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { play, readTo } from "./playerActions";
import { bookEnded, createPlayerRuntime } from "./playerRuntime";

const s = (id: string, from: number) => ({ id, block_id: "b1", char_start: from, char_end: from + 4 });
const text = {
  chapters: [{ id: "ch1", index: 0, title: "One", block_ids: ["b1"] }],
  blocks: [{ id: "b1", chapter_id: "ch1", kind: "text", char_start: 0, char_end: 12, sentences: [s("s1", 0), s("s2", 4), s("s3", 8)] }],
} as unknown as DocumentText;
const chunks = [
  { id: "c0", index: 0, chapter_id: "ch1", block_id: "b1", sentence_ids: ["s1", "s2"], char_start: 0, char_end: 8 },
  { id: "c1", index: 1, chapter_id: "ch1", block_id: "b1", sentence_ids: ["s3"], char_start: 8, char_end: 12 },
] as unknown as Chunk[];

function setup(state: string) {
  const save = vi.fn(async () => {});
  useReaderStore.setState({
    currentDocId: "d1",
    currentDoc: { id: "d1", status: "ready", speed: 1, engine_id: "kokoro", voice_id: "af_heart" } as unknown as Document,
    chunks,
    text,
    settings: null,
    followingPlayback: false,
    updateDocumentPositionById: save,
  } as never);
  useAudioStore.setState({ docId: "d1", playbackState: state, currentChunkId: "c0", currentSentenceId: "s1" } as never);
  let pos = { chunkId: "c0", offsetS: 0 };
  const rt = createPlayerRuntime();
  rt.engine = {
    getState: () => state,
    currentPosition: () => pos,
    seekToChunk: vi.fn((chunkId: string, offsetS: number) => void (pos = { chunkId, offsetS })),
    play: vi.fn(),
  } as never;
  return { rt, save };
}

describe("readTo", () => {
  beforeEach(() => decodedChunks.clear());

  it("saves a sentence whose audio isn't made yet, without scrolling or a sound", () => {
    const { rt, save } = setup("idle");
    readTo(rt, "s2"); // in the same part as the saved one
    expect(save).toHaveBeenLastCalledWith("d1", { position_sentence_id: "s2", position_offset_s: 0, at_ms: expect.any(Number) }, undefined);
    readTo(rt, "s3");
    expect(save).toHaveBeenLastCalledWith("d1", { position_sentence_id: "s3", position_offset_s: 0, at_ms: expect.any(Number) }, undefined);
    expect(useReaderStore.getState().followingPlayback).toBe(false);
    expect(rt.engine!.play).not.toHaveBeenCalled();
  });

  it("then plays from there, and the text follows the voice", async () => {
    const { rt } = setup("paused");
    readTo(rt, "s3");
    vi.mocked(rt.engine!.seekToChunk).mockClear();
    await play(rt);
    expect(rt.engine!.play).toHaveBeenCalled();
    expect(rt.engine!.seekToChunk).not.toHaveBeenCalled(); // no rewind
    expect(useReaderStore.getState().followingPlayback).toBe(true);
  });

  it("at the end of the book, plays from the place before it and not just the last sentence", async () => {
    const { rt, save } = setup("paused");
    readTo(rt, "s3", true);
    expect(save).toHaveBeenLastCalledWith("d1", { position_sentence_id: "s3", position_offset_s: 0, at_ms: expect.any(Number) }, undefined);
    await play(rt);
    expect(useAudioStore.getState().currentSentenceId).toBe("s1");
    expect(rt.engine!.seekToChunk).toHaveBeenLastCalledWith("c0", 0);
  });

  it("starts over a book that was opened at its end, unless a place was chosen", async () => {
    const { rt } = setup("paused");
    useAudioStore.setState({ currentChunkId: "c1", currentSentenceId: "s3" });
    rt.playFrom = "start";
    await play(rt);
    expect(useAudioStore.getState().currentChunkId).toBe("c0");
    rt.playFrom = "start";
    readTo(rt, "s3");
    await play(rt);
    expect(useAudioStore.getState().currentSentenceId).toBe("s3");
  });

  it("keeps the place, and says so, where the narrator of an audiobook reads nothing more", async () => {
    const { rt } = setup("ended");
    const unread = { ...chunks[1], skipped: true };
    useReaderStore.setState((st) => ({ chunks: [chunks[0], unread], textPartial: false, notice: null, currentDoc: { ...st.currentDoc!, engine_id: "recording" } }));
    useAudioStore.setState({ currentChunkId: "c1", currentSentenceId: "s3" });
    await play(rt);
    expect(rt.engine!.play).not.toHaveBeenCalled();
    expect(rt.engine!.seekToChunk).not.toHaveBeenCalled();
    expect(useAudioStore.getState().currentSentenceId).toBe("s3");
    expect(useReaderStore.getState().notice).toContain("goes no further");
  });

  it("doesn't take the end of a recording of only the first part for the end of the book", async () => {
    const { rt } = setup("ended");
    useReaderStore.setState((st) => ({ chunks: [chunks[0], { ...chunks[1], skipped: true }], textPartial: false, currentDoc: { ...st.currentDoc!, engine_id: "recording" } }));
    expect(bookEnded()).toBe(false); // a third of the text is left
    await play(rt);
    expect(rt.engine!.play).not.toHaveBeenCalled();
    useReaderStore.setState({ chunks: [{ ...chunks[0], char_end: 11 }, { ...chunks[1], char_start: 11, skipped: true }] });
    expect(bookEnded()).toBe(true); // an afterword nobody reads
  });

  it("leaves the voice alone while it reads", () => {
    const { rt, save } = setup("playing");
    readTo(rt, "s3");
    expect(save).not.toHaveBeenCalled();
    expect(useAudioStore.getState().currentSentenceId).toBe("s1");
  });
});
