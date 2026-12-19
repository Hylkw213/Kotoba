import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../../api/client";
import { decodedChunks, useAudioStore } from "../../store/audio";
import { useReaderStore } from "../../store/reader";
import {
  cancelChunkDurationsRefresh,
  ensurePrefetcherForSettings,
  DURATIONS_REFRESH_DEBOUNCE_MS,
  scheduleChunkDurationsRefresh,
} from "./usePrefetch";

vi.mock("../Prefetcher", () => ({
  Prefetcher: class {
    setPlayhead() {}
    destroy() {}
    onEvicted() {}
  },
}));

const doc = (id: string) => ({ id, engine_id: "kokoro", voice_id: "v" }) as never;

describe("chunk durations refresh", () => {
  let spy: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    vi.useFakeTimers();
    spy = vi.spyOn(api, "getChunkDurations");
    useReaderStore.setState({ currentDoc: doc("d1") });
    useAudioStore.getState().setChunkDurations(null);
  });
  afterEach(() => {
    cancelChunkDurationsRefresh();
    spy.mockRestore();
    vi.useRealTimers();
    useReaderStore.setState({ currentDoc: null });
    useAudioStore.getState().reset();
  });

  it("refetches once after the debounce", async () => {
    spy.mockResolvedValue({ durations: [1, null] } as never);
    scheduleChunkDurationsRefresh(doc("d1"));
    expect(spy).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(DURATIONS_REFRESH_DEBOUNCE_MS);
    expect(spy).toHaveBeenCalledTimes(1);
    expect(useAudioStore.getState().chunkDurationsS).toEqual([1, null]);
  });

  it("collapses a burst of events into one request", async () => {
    spy.mockResolvedValue({ durations: [1] } as never);
    for (let i = 0; i < 5; i++) {
      scheduleChunkDurationsRefresh(doc("d1"));
      await vi.advanceTimersByTimeAsync(100);
    }
    await vi.advanceTimersByTimeAsync(DURATIONS_REFRESH_DEBOUNCE_MS);
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it("ignores a response for a document that is no longer current", async () => {
    let resolve!: (v: unknown) => void;
    spy.mockReturnValue(new Promise((r) => (resolve = r)) as never);
    scheduleChunkDurationsRefresh(doc("d1"));
    await vi.advanceTimersByTimeAsync(DURATIONS_REFRESH_DEBOUNCE_MS);
    useReaderStore.setState({ currentDoc: doc("d2") });
    resolve({ durations: [9] });
    await vi.advanceTimersByTimeAsync(0);
    expect(useAudioStore.getState().chunkDurationsS).toBeNull();
  });

  it("an older in-flight response cannot clobber a newer one", async () => {
    const resolvers: ((v: unknown) => void)[] = [];
    spy.mockImplementation((() => new Promise((r) => resolvers.push(r))) as never);
    scheduleChunkDurationsRefresh(doc("d1"));
    await vi.advanceTimersByTimeAsync(DURATIONS_REFRESH_DEBOUNCE_MS);
    scheduleChunkDurationsRefresh(doc("d1"));
    await vi.advanceTimersByTimeAsync(DURATIONS_REFRESH_DEBOUNCE_MS);
    resolvers[1]({ durations: [2] });
    await vi.advanceTimersByTimeAsync(0);
    resolvers[0]({ durations: [1, 1] });
    await vi.advanceTimersByTimeAsync(0);
    expect(useAudioStore.getState().chunkDurationsS).toEqual([2]);
  });
});

describe("ensurePrefetcherForSettings", () => {
  const words = [
    { w: "One", s: 0.1, e: 0.4, char_start: 0, char_end: 3 },
    { w: "Two", s: 1.2, e: 1.5, char_start: 5, char_end: 8 },
    { w: "Three", s: 2.6, e: 3.0, char_start: 10, char_end: 15 },
  ];
  const sentences = [
    { id: "s1", text: "One.", char_start: 100, char_end: 104 },
    { id: "s2", text: "Two.", char_start: 105, char_end: 109 },
    { id: "s3", text: "Three.", char_start: 110, char_end: 116 },
  ];

  beforeEach(() => {
    useReaderStore.setState({
      chunks: [
        {
          id: "c5", index: 5, block_id: "b1", sentence_ids: ["s1", "s2", "s3"],
          char_start: 100, char_end: 116, text: "One. Two. Three.",
        },
      ] as never,
      text: { blocks: [{ id: "b1", kind: "text", sentences }] } as never,
    });
  });
  afterEach(() => {
    useReaderStore.setState({ chunks: [], text: null });
    useAudioStore.getState().reset();
    decodedChunks.clear();
  });

  function switchVoice(spokenSentenceId: string | null, engineId = "kokoro") {
    useAudioStore.getState().setPosition("c5", spokenSentenceId, null, 2.7);
    const engine = {
      currentPosition: () => ({ chunkId: "c5", offsetS: 2.7 }),
      seekToChunk: vi.fn(),
      getGeneration: () => 0,
    };
    const rt = { lastSettingsKey: "kokoro|old", engine, prefetcher: null, lastPlayheadChunk: null } as never;
    ensurePrefetcherForSettings(rt, { id: "d1", engine_id: engineId, voice_id: "new", speed: 1 } as never);
    expect(engine.seekToChunk).toHaveBeenCalledWith("c5", 2.7, {
      force: true,
      resolveOffsetS: expect.any(Function),
    });
    return engine.seekToChunk.mock.calls[0][2].resolveOffsetS as () => number;
  }
  const arrive = (w: typeof words) =>
    decodedChunks.set("c5", { buffer: new ArrayBuffer(0), words: w, timingSource: "native", durationS: 4 });

  it("a live voice switch continues at the sentence being spoken, by the new voice's timings", () => {
    const resolve = switchVoice("s3");
    arrive(words);
    expect(resolve()).toBe(2.6);
  });

  it("does so between voice models too", () => {
    const resolve = switchVoice("s2", "kitten");
    arrive(words);
    expect(resolve()).toBe(1.2);
  });

  it("starts the part over in its first sentence, or when the new voice has no timings", () => {
    let resolve = switchVoice("s1");
    arrive(words);
    expect(resolve()).toBe(0);
    resolve = switchVoice("s3");
    arrive([]);
    expect(resolve()).toBe(0);
  });
});
