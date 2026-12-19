/** Wiring of auto-rewind into `play()`/`pause()`/seeks (`playerActions.ts`)
 * with a fake engine and a fake clock. */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { decodedChunks, useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import type { Chunk, Document, DocumentText } from "../api/types";
import { createPlayerRuntime, type PlayerRuntime } from "./playerRuntime";
import { pause, play, seekToChunkOffset, seekToSentence, toggle } from "./playerActions";

const text = {
  title: "d",
  page_count: 1,
  chapters: [{ id: "ch", index: 0, title: "One", level: 1, start_page: 0, block_ids: ["b1"] }],
  blocks: [
    {
      id: "b1",
      chapter_id: "ch",
      kind: "text",
      page: 0,
      skippable: false,
      text: "",
      char_start: 0,
      char_end: 124,
      sentences: [
        { id: "s0", block_id: "b1", char_start: 0, char_end: 4 },
        { id: "s1", block_id: "b1", char_start: 5, char_end: 9 },
        { id: "s2", block_id: "b1", char_start: 100, char_end: 111 },
        { id: "s3", block_id: "b1", char_start: 112, char_end: 124 },
      ],
    },
  ],
} as unknown as DocumentText;

function chunk(id: string, index: number, start: number, end: number, sentence_ids: string[]): Chunk {
  return {
    id,
    index,
    chapter_id: "ch",
    block_id: "b1",
    sentence_ids,
    char_start: start,
    char_end: end,
    text: "",
    normalized_text: "",
    text_hash: id,
    gap_before_ms: 0,
    is_heading: false,
  };
}
const chunks = [chunk("c0", 0, 0, 9, ["s0", "s1"]), chunk("c1", 1, 100, 124, ["s2", "s3"])];
const doc = {
  id: "d1",
  status: "ready",
  engine_id: "kokoro",
  voice_id: "af_heart",
  speed: 1,
  skip_captions: false,
  skip_footnotes: false,
  skip_tables: false,
  skip_front_matter: true,
  skip_references: true,
  start_sentence_id: null,
} as unknown as Document;

const buf = new ArrayBuffer(0);
function cache(id: string, durationS: number, words: Array<[string, number, number, number]>): void {
  decodedChunks.set(id, {
    buffer: buf,
    durationS,
    timingSource: "native",
    words: words.map(([w, s, cs, ce]) => ({ w, s, e: s + 1, char_start: cs, char_end: ce })),
  } as never);
}

function fakeRuntime(pos: { chunkId: string; offsetS: number }) {
  let state = "paused";
  const engine = {
    getState: () => state,
    currentPosition: () => ({ ...pos }),
    seekToChunk: vi.fn((chunkId: string, offsetS: number) => {
      pos = { chunkId, offsetS };
    }),
    play: vi.fn(() => {
      state = "playing";
    }),
    pause: vi.fn(() => {
      state = "paused";
    }),
  };
  const rt: PlayerRuntime = createPlayerRuntime();
  rt.engine = engine as never;
  return { rt, engine, setPos: (p: typeof pos) => (pos = p) };
}

const MIN = 60_000;

describe("auto-rewind wiring", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T12:00:00Z"));
    useReaderStore.setState({
      currentDocId: "d1",
      currentDoc: doc,
      text,
      chunks,
      readiness: {},
      engines: [],
      settings: { auto_rewind: true } as never,
    });
    useAudioStore.setState({ playbackState: "paused" } as never);
    decodedChunks.clear();
    cache("c0", 6, [
      ["One.", 0, 0, 4],
      ["Two.", 3, 5, 9],
    ]);
    cache("c1", 10, [
      ["Alpha", 0, 0, 5],
      ["beta.", 1, 6, 11],
      ["Gamma", 5, 12, 17],
      ["delta.", 6.5, 18, 24],
    ]);
  });
  afterEach(() => {
    vi.useRealTimers();
    decodedChunks.clear();
  });

  function pauseAfterPlaying(rt: PlayerRuntime, engine: { play: () => void }): void {
    engine.play(); // the engine is "playing"
    pause(rt);
  }

  it("rewinds 10 s after a 6 minute pause, snapped to the sentence start", async () => {
    const { rt, engine } = fakeRuntime({ chunkId: "c1", offsetS: 8 });
    pauseAfterPlaying(rt, engine);
    vi.advanceTimersByTime(6 * MIN);
    await play(rt);
    // 8 - 10 = -2 -> c0 at 4 s -> sentence "Two." starts at 3 s.
    expect(engine.seekToChunk).toHaveBeenCalledTimes(1);
    expect(engine.seekToChunk).toHaveBeenCalledWith("c0", 3);
    expect(useAudioStore.getState().currentSentenceId).toBe("s1");
    // The seek happens before play, so nothing audible starts at the old spot.
    expect(engine.seekToChunk.mock.invocationCallOrder[0]).toBeLessThan(engine.play.mock.invocationCallOrder.at(-1)!);
  });

  it("rewinds 3 s after a 30 s pause (snapped within the chunk)", async () => {
    const { rt, engine } = fakeRuntime({ chunkId: "c1", offsetS: 9 });
    pauseAfterPlaying(rt, engine);
    vi.advanceTimersByTime(30_000);
    await play(rt);
    // 9 - 3 = 6 s is inside "Gamma delta." which starts at 5 s.
    expect(engine.seekToChunk).toHaveBeenCalledWith("c1", 5);
  });

  it("does not rewind after a short pause", async () => {
    const { rt, engine } = fakeRuntime({ chunkId: "c1", offsetS: 8 });
    pauseAfterPlaying(rt, engine);
    vi.advanceTimersByTime(5000);
    await play(rt);
    expect(engine.seekToChunk).not.toHaveBeenCalled();
    expect(engine.play).toHaveBeenCalled();
  });

  it("a seek while paused cancels the rewind", async () => {
    const { rt, engine } = fakeRuntime({ chunkId: "c1", offsetS: 8 });
    pauseAfterPlaying(rt, engine);
    vi.advanceTimersByTime(6 * MIN);
    seekToChunkOffset(rt, "c1", 6);
    engine.seekToChunk.mockClear();
    await play(rt);
    expect(engine.seekToChunk).not.toHaveBeenCalled();
  });

  it("a sentence seek while paused (keepPaused) cancels the rewind", async () => {
    const { rt, engine } = fakeRuntime({ chunkId: "c1", offsetS: 8 });
    pauseAfterPlaying(rt, engine);
    vi.advanceTimersByTime(6 * MIN);
    seekToSentence(rt, "s3", undefined, { keepPaused: true });
    engine.seekToChunk.mockClear();
    toggle(rt);
    await Promise.resolve();
    expect(engine.seekToChunk).not.toHaveBeenCalled();
  });

  it("a new session rewinds 20 s, but never before the chapter start", async () => {
    const { rt, engine } = fakeRuntime({ chunkId: "c1", offsetS: 2 });
    await play(rt);
    expect(engine.seekToChunk).toHaveBeenCalledWith("c0", 0);
  });

  it("a new session at the very start of the book does not rewind", async () => {
    const { rt, engine } = fakeRuntime({ chunkId: "c0", offsetS: 0 });
    await play(rt);
    expect(engine.seekToChunk).not.toHaveBeenCalled();
  });

  it("does nothing when the setting is off", async () => {
    useReaderStore.setState({ settings: { auto_rewind: false } as never });
    const { rt, engine } = fakeRuntime({ chunkId: "c1", offsetS: 8 });
    pauseAfterPlaying(rt, engine);
    vi.advanceTimersByTime(2 * 60 * MIN);
    await play(rt);
    expect(engine.seekToChunk).not.toHaveBeenCalled();
  });

  it("scales the rewind by playback speed (media seconds)", async () => {
    useReaderStore.setState({ currentDoc: { ...doc, speed: 2 } as Document });
    const { rt, engine } = fakeRuntime({ chunkId: "c1", offsetS: 9 });
    pauseAfterPlaying(rt, engine);
    vi.advanceTimersByTime(30_000); // 3 s wall = 6 media s -> 3 s, inside the first sentence (starts at 0)
    await play(rt);
    expect(engine.seekToChunk).toHaveBeenCalledWith("c1", 0);
  });
});
