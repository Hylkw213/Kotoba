import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { decodedChunks, useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import type { Chunk, Document, Settings } from "../api/types";
import { createPlayerRuntime, NOTHING_READ, type PlayerRuntime } from "./playerRuntime";
import { seekByOffset, skipByInterval } from "./playerActions";
import { skipBackS, skipForwardS } from "./skipIntervals";
import { MediaSessionController, type MediaSessionDeps } from "./mediaSession";

function chunk(id: string, index: number): Chunk {
  return {
    id, index, chapter_id: "ch", block_id: "b1", sentence_ids: [], char_start: 0, char_end: 1,
    text: "", normalized_text: "", text_hash: id, gap_before_ms: 0, is_heading: false,
  } as Chunk;
}
const chunks = [chunk("c0", 0), chunk("c1", 1), chunk("c2", 2)];
const doc = { id: "d1", status: "ready", speed: 1, skip_captions: false, skip_footnotes: false,
  skip_tables: false, skip_front_matter: true, skip_references: false } as unknown as Document;

function fakeRuntime(pos: { chunkId: string; offsetS: number }, state = "playing") {
  const engine = {
    getState: () => state,
    currentPosition: () => ({ ...pos }),
    seekToChunk: vi.fn(),
    play: vi.fn(),
    pause: vi.fn(),
  };
  const rt: PlayerRuntime = createPlayerRuntime();
  rt.engine = engine as never;
  return { rt, engine };
}

describe("skip intervals", () => {
  beforeEach(() => {
    useReaderStore.setState({ currentDocId: "d1", currentDoc: doc, chunks, text: null, readiness: {}, engines: [], settings: null } as never);
    useAudioStore.setState({ playbackState: "playing" } as never);
    decodedChunks.clear();
    decodedChunks.set("c0", { buffer: new ArrayBuffer(0), durationS: 10, timingSource: "native", words: [] } as never);
    decodedChunks.set("c1", { buffer: new ArrayBuffer(0), durationS: 10, timingSource: "native", words: [] } as never);
    // c2 is NOT synthesized/decoded yet.
  });
  afterEach(() => decodedChunks.clear());

  it("defaults to 15 back / 30 forward and ignores invalid values", () => {
    expect(skipBackS(null)).toBe(15);
    expect(skipForwardS(undefined)).toBe(30);
    expect(skipBackS({ skip_back_s: 45 })).toBe(45);
    // 20 is NOT one of the api's allowed values (10/15/30/45/60) -- it can
    // only reach us as stale/legacy data, hence the cast; the runtime guard
    // is what makes this test meaningful.
    expect(
      skipForwardS({ skip_forward_s: 20 } as unknown as Pick<Settings, "skip_forward_s">),
    ).toBe(30);
  });

  it("skipByInterval reads the current setting each call", () => {
    const { rt, engine } = fakeRuntime({ chunkId: "c0", offsetS: 0 });
    useReaderStore.setState({ settings: { skip_forward_s: 10 } as never });
    skipByInterval(rt, 1);
    expect(engine.seekToChunk).toHaveBeenLastCalledWith("c0", 10);
    useReaderStore.setState({ settings: { skip_forward_s: 15 } as never });
    skipByInterval(rt, 1);
    expect(engine.seekToChunk).toHaveBeenLastCalledWith("c1", 5);
  });

  it("skipping back uses skip_back_s across a chunk boundary", () => {
    const { rt, engine } = fakeRuntime({ chunkId: "c1", offsetS: 4 });
    useReaderStore.setState({ settings: { skip_back_s: 10 } as never });
    skipByInterval(rt, -1);
    expect(engine.seekToChunk).toHaveBeenCalledWith("c0", 4);
  });

  it("a skip landing in a chunk that isn't synthesized yet seeks there (buffering) without throwing", () => {
    const { rt, engine } = fakeRuntime({ chunkId: "c1", offsetS: 8 });
    expect(() => seekByOffset(rt, 30)).not.toThrow();
    expect(engine.seekToChunk).toHaveBeenCalledTimes(1);
    expect(engine.seekToChunk.mock.calls[0][0]).toBe("c2");
  });

  it("skipping while paused moves the spot but stays paused", () => {
    const { rt, engine } = fakeRuntime({ chunkId: "c0", offsetS: 2 }, "paused");
    seekByOffset(rt, 12);
    expect(engine.seekToChunk).toHaveBeenCalledWith("c1", 4);
    expect(engine.play).not.toHaveBeenCalled();
    expect(useAudioStore.getState().currentChunkId).toBe("c1");
    expect(useAudioStore.getState().positionOffsetS).toBe(4);
  });

  it("skipping while playing keeps playing without a second play()", () => {
    const { rt, engine } = fakeRuntime({ chunkId: "c0", offsetS: 2 });
    seekByOffset(rt, 12);
    expect(engine.seekToChunk).toHaveBeenCalledWith("c1", 4);
    expect(engine.play).not.toHaveBeenCalled();
  });

  it("falls back to server durations for chunks that are not decoded", () => {
    decodedChunks.clear();
    useAudioStore.setState({ chunkDurationsS: [10, 20, 30] } as never);
    const { rt, engine } = fakeRuntime({ chunkId: "c2", offsetS: 5 });
    seekByOffset(rt, -30); // 5 into c2, 20 across c1, 5 more into c0 (10 long)
    expect(engine.seekToChunk).toHaveBeenCalledWith("c0", 5);
    useAudioStore.setState({ chunkDurationsS: null } as never);
  });

  it("stops at a chunk neither decoded nor server-known", () => {
    decodedChunks.clear();
    useAudioStore.setState({ chunkDurationsS: [10, null, 30] } as never);
    const { rt, engine } = fakeRuntime({ chunkId: "c2", offsetS: 5 });
    seekByOffset(rt, -30);
    expect(engine.seekToChunk).toHaveBeenCalledWith("c1", 0);
    useAudioStore.setState({ chunkDurationsS: null } as never);
  });

  it("counts from what is read when the place is in a part that isn't", () => {
    const unread = (ids: string[]) => useReaderStore.setState({
      currentDoc: { ...doc, engine_id: "recording" }, textPartial: false, notice: null,
      chunks: chunks.map((c) => ({ ...c, skipped: ids.includes(c.id) })),
    } as never);
    unread(["c2"]);
    const end = fakeRuntime({ chunkId: "c2", offsetS: 0 });
    seekByOffset(end.rt, -15);
    expect(end.engine.seekToChunk).toHaveBeenCalledWith("c0", 5);
    seekByOffset(end.rt, 15);
    expect(end.engine.seekToChunk).toHaveBeenCalledTimes(1);
    expect(useReaderStore.getState().notice).toBe(NOTHING_READ);
    unread(["c1"]);
    const middle = fakeRuntime({ chunkId: "c1", offsetS: 0 });
    seekByOffset(middle.rt, 15);
    expect(middle.engine.seekToChunk).toHaveBeenCalledWith("c2", 0);
  });

  it("the media session default offset follows the live per-direction getters", () => {
    let back = 15;
    let fwd = 30;
    const handlers: Record<string, (d: unknown) => void> = {};
    const ms = { playbackState: "none", metadata: null, setActionHandler: (a: string, h: never) => { handlers[a] = h; } };
    const deps: MediaSessionDeps = {
      onPlay: vi.fn(), onPause: vi.fn(), onStop: vi.fn(), onPreviousTrack: vi.fn(), onNextTrack: vi.fn(),
      onSeekBackward: vi.fn(), onSeekForward: vi.fn(),
    };
    new MediaSessionController(deps, {
      navigatorImpl: { mediaSession: ms as never },
      getSeekBackwardS: () => back,
      getSeekForwardS: () => fwd,
    }).attach();
    handlers.seekbackward({});
    handlers.seekforward({});
    expect(deps.onSeekBackward).toHaveBeenLastCalledWith(15);
    expect(deps.onSeekForward).toHaveBeenLastCalledWith(30);
    back = 60; fwd = 10;
    handlers.seekbackward({});
    handlers.seekforward({ seekOffset: 5 });
    expect(deps.onSeekBackward).toHaveBeenLastCalledWith(60);
    expect(deps.onSeekForward).toHaveBeenLastCalledWith(5); // OS-supplied offset wins
  });
});
