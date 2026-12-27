import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Prefetcher } from "./Prefetcher";
import { deliverToEngine } from "./hooks/usePrefetch";
import type { Chunk } from "../api/types";
import { MAX_START_HOLD_S, MediaElementEngine, type ChunkTiming, type TimeRangesLike } from "./MediaElementEngine";

/** Hand-written fakes for `<audio>`/`MediaSource`/`SourceBuffer` -- none of
 * these exist (or exist meaningfully) in jsdom. Same spirit as
 * `AudioEngine.test.ts`'s `FakeAudioContext`: a manual, test-driven
 * simulation of the real async append/remove/event lifecycle, not a
 * real implementation. */

type Listener = () => void;

class FakeEventTarget {
  private listeners = new Map<string, Set<Listener>>();

  addEventListener(type: string, cb: Listener, opts?: { once?: boolean }): void {
    if (opts?.once) {
      const wrapped: Listener = () => {
        this.removeEventListener(type, wrapped);
        cb();
      };
      this._add(type, wrapped);
      return;
    }
    this._add(type, cb);
  }

  removeEventListener(type: string, cb: Listener): void {
    this.listeners.get(type)?.delete(cb);
  }

  protected _add(type: string, cb: Listener): void {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type)!.add(cb);
  }

  protected fire(type: string): void {
    for (const cb of [...(this.listeners.get(type) ?? [])]) cb();
  }
}

class FakeTimeRanges implements TimeRangesLike {
  constructor(private ranges: Array<{ start: number; end: number }>) {}
  get length(): number {
    return this.ranges.length;
  }
  start(i: number): number {
    return this.ranges[i].start;
  }
  end(i: number): number {
    return this.ranges[i].end;
  }
}

class FakeSourceBuffer extends FakeEventTarget {
  mode = "segments";
  updating = false;
  appendedCalls: BufferSource[] = [];
  removeCalls: Array<{ start: number; end: number }> = [];
  private end_ = 0;
  private hasData = false;
  /** Spec-faithful parent link: abort() requires "open"; append/remove and
   * a `timestampOffset` write re-open an "ended" MediaSource. */
  parent: FakeMediaSource | null = null;
  abortCalls = 0;
  abortThrows = 0;
  /** Test hook: the next `appendBuffer()` throws this (then clears). */
  throwOnAppend: Error[] = [];
  private tsOffset = 0;

  get timestampOffset(): number {
    return this.tsOffset;
  }
  set timestampOffset(v: number) {
    if (this.updating) throw new Error("InvalidStateError: timestampOffset while updating");
    if (this.parent?.readyState === "ended") this.parent.readyState = "open";
    this.tsOffset = v;
  }

  get buffered(): TimeRangesLike {
    return this.hasData ? new FakeTimeRanges([{ start: 0, end: this.end_ }]) : new FakeTimeRanges([]);
  }

  appendBuffer(data: BufferSource): void {
    if (this.updating) throw new Error("InvalidStateError: appendBuffer while updating");
    const injected = this.throwOnAppend.shift();
    if (injected) throw injected;
    if (this.parent?.readyState === "ended") this.parent.readyState = "open";
    this.updating = true;
    this.appendedCalls.push(data);
  }

  /** Test helper: simulate the browser finishing an `appendBuffer()`
   * having decoded `durationS` seconds of media from it. */
  completeAppend(durationS: number): void {
    this.hasData = true;
    this.end_ += durationS;
    this.updating = false;
    this.fire("updateend");
  }

  remove(start: number, end: number): void {
    if (this.updating) throw new Error("InvalidStateError: remove while updating");
    if (this.parent?.readyState === "ended") this.parent.readyState = "open";
    this.updating = true;
    this.removeCalls.push({ start, end });
  }

  /** Test helper: simulate a `remove()` completing -- drops everything up
   * to the last requested `remove()`'s `end`. */
  completeRemove(): void {
    const last = this.removeCalls[this.removeCalls.length - 1];
    if (last && last.end >= this.end_) {
      this.hasData = false;
      this.end_ = 0;
    }
    this.updating = false;
    this.fire("updateend");
  }

  /** Real `abort()` is synchronous and simply cancels whatever's in
   * flight -- no `updateend` for the aborted op in this fake (the exact
   * cross-browser event semantics there are one of this unit's
   * real-browser-only unknowns, see the engine's `_resetBuffer` comment
   * and the M10.2 report). */
  abort(): void {
    this.abortCalls++;
    if (this.parent && this.parent.readyState !== "open") {
      this.abortThrows++;
      throw new Error("InvalidStateError: abort() unless the MediaSource is open");
    }
    this.updating = false;
  }
}

class FakeMediaSource extends FakeEventTarget {
  readyState: "closed" | "open" | "ended" = "open";
  sourceBuffers: FakeSourceBuffer[] = [];
  endOfStreamCalls = 0;

  addSourceBuffer(_mime: string): FakeSourceBuffer {
    const sb = new FakeSourceBuffer();
    sb.parent = this;
    this.sourceBuffers.push(sb);
    return sb;
  }

  endOfStream(): void {
    this.endOfStreamCalls++;
    this.readyState = "ended";
  }

  /** Test helper: simulate the browser opening the source, for the one
   * test that exercises the deferred (not-yet-open) path. */
  open(): void {
    this.readyState = "open";
    this.fire("sourceopen");
  }
}

class FakeAudioElement extends FakeEventTarget {
  currentTime = 0;
  volume = 1;
  playbackRate = 1;
  src = "";
  paused = true;
  seeking = false;
  buffered: TimeRangesLike = new FakeTimeRanges([]);
  error: unknown = null;
  playCalls = 0;
  pauseCalls = 0;

  play(): Promise<void> {
    this.playCalls++;
    this.paused = false;
    return Promise.resolve();
  }

  pause(): void {
    this.pauseCalls++;
    this.paused = true;
  }

  /** Test helpers to simulate real element events. */
  fireEvent(type: "ended" | "waiting" | "stalled" | "playing" | "timeupdate" | "error"): void {
    this.fire(type);
  }
}

const CHUNK_A = { id: "c1" };
const CHUNK_B = { id: "c2" };
const CHUNK_C = { id: "c3" };

function setup(opts?: {
  hasMoreAfter?: (id: string) => boolean;
  behindWindowS?: number;
  startHoldS?: (target: { chunkId: string }, bufferedS: number, lastChunkId: string) => number;
}) {
  const element = new FakeAudioElement();
  const mediaSource = new FakeMediaSource();
  const states: string[] = [];
  const needed: string[] = [];
  const engine = new MediaElementEngine({
    elementFactory: () => element as unknown as HTMLAudioElement,
    mediaSourceFactory: () => mediaSource as unknown as MediaSource,
    createObjectURL: () => "blob:fake",
    revokeObjectURL: () => {},
    hasMoreAfter: opts?.hasMoreAfter ?? (() => false),
    onNeedChunk: (id) => needed.push(id),
    behindWindowS: opts?.behindWindowS,
    startHoldS: opts?.startHoldS,
  });
  engine.setListener((s) => states.push(s));
  return { element, mediaSource, engine, states, needed };
}

/** Append a chunk and immediately complete it, returning the underlying
 * fake `SourceBuffer` (created lazily on first append). */
function appendAndComplete(
  mediaSource: FakeMediaSource,
  engine: MediaElementEngine,
  chunk: { id: string },
  totalSegmentS: number,
  gapBeforeMs = 0,
  generation?: number,
): FakeSourceBuffer {
  engine.appendChunk(chunk, new ArrayBuffer(8), gapBeforeMs, generation);
  const sb = mediaSource.sourceBuffers[0];
  sb.completeAppend(totalSegmentS);
  return sb;
}

describe("MediaElementEngine", () => {
  describe("lazy creation", () => {
    it("creates the element/MediaSource lazily, on first appendChunk or play()", () => {
      const { engine, element } = setup();
      expect(engine.isElementCreated()).toBe(false);
      engine.play();
      expect(engine.isElementCreated()).toBe(true);
      expect(element.src).toBe("blob:fake");
    });

    it("queues appends made before the MediaSource has actually opened", () => {
      const element = new FakeAudioElement();
      const mediaSource = new FakeMediaSource();
      mediaSource.readyState = "closed"; // not open yet -- real browsers open it async
      const engine = new MediaElementEngine({
        elementFactory: () => element as unknown as HTMLAudioElement,
        mediaSourceFactory: () => mediaSource as unknown as MediaSource,
        createObjectURL: () => "blob:fake",
      });
      engine.appendChunk(CHUNK_A, new ArrayBuffer(8), 0);
      expect(mediaSource.sourceBuffers.length).toBe(0); // no SourceBuffer yet
      mediaSource.open();
      expect(mediaSource.sourceBuffers.length).toBe(1);
      mediaSource.sourceBuffers[0].completeAppend(2);
      expect(engine.getChunkTiming(CHUNK_A.id)).toEqual({ ctxStart: 0, duration: 2 });
    });

    it("sets SourceBuffer.mode to 'sequence'", () => {
      const { engine, mediaSource } = setup();
      engine.appendChunk(CHUNK_A, new ArrayBuffer(8), 0);
      expect(mediaSource.sourceBuffers[0].mode).toBe("sequence");
    });
  });

  describe("a held-back start", () => {
    beforeEach(() => void vi.useFakeTimers());
    afterEach(() => void vi.useRealTimers());

    it("buffers for as long as asked, then starts at the target", () => {
      const { engine, mediaSource, element, states } = setup({ startHoldS: () => 5 });
      engine.primeAt(CHUNK_A.id, 0.5);
      engine.play();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      expect(element.playCalls).toBe(0);
      expect(states.at(-1)).toBe("buffering");
      expect(engine.isHoldingStart()).toBe(true);
      expect(engine.currentPosition()).toEqual({ chunkId: CHUNK_A.id, offsetS: 0.5 });
      vi.advanceTimersByTime(5000);
      expect(element.playCalls).toBe(1);
      expect(element.currentTime).toBe(0.5);
      expect(states.at(-1)).toBe("playing");
      expect(engine.isHoldingStart()).toBe(false);
    });

    it("asks again when the next part lands, with the audio on hand", () => {
      const asked: Array<[number, string]> = [];
      const { engine, mediaSource, element } = setup({
        startHoldS: (_t, bufferedS, last) => {
          asked.push([bufferedS, last]);
          return bufferedS > 5 ? 0 : 10;
        },
      });
      engine.primeAt(CHUNK_A.id, 0.5);
      engine.play();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      appendAndComplete(mediaSource, engine, CHUNK_B, 18);
      expect(asked).toEqual([[1.5, CHUNK_A.id], [19.5, CHUNK_B.id]]);
      expect(element.playCalls).toBe(1);
      expect(element.currentTime).toBe(0.5);
      vi.advanceTimersByTime(20_000);
      expect(element.playCalls).toBe(1);
    });

    it("never waits longer than the cap, however often it asks", () => {
      const { engine, mediaSource, element } = setup({ startHoldS: () => 60 });
      engine.primeAt(CHUNK_A.id, 0);
      engine.play();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      vi.advanceTimersByTime(10_000);
      appendAndComplete(mediaSource, engine, CHUNK_B, 2);
      expect(element.playCalls).toBe(0);
      vi.advanceTimersByTime((MAX_START_HOLD_S - 10) * 1000);
      expect(element.playCalls).toBe(1);
    });

    it("a pause or a seek ends the wait", () => {
      const { engine, mediaSource, element } = setup({ startHoldS: () => 5 });
      engine.primeAt(CHUNK_A.id, 0.5);
      engine.play();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      engine.pause();
      vi.advanceTimersByTime(10_000);
      expect(element.playCalls).toBe(0);
      expect(engine.currentPosition()).toEqual({ chunkId: CHUNK_A.id, offsetS: 0.5 });
      engine.play();
      engine.seekToChunk(CHUNK_B.id, 0);
      vi.advanceTimersByTime(10_000);
      expect(element.playCalls).toBe(0);
    });
  });

  describe("a target whose offset depends on its word timings (voice switch)", () => {
    it("starts at the resolved offset without a blip from the start of the part", () => {
      const { engine, mediaSource, element } = setup();
      engine.primeAt(CHUNK_A.id, 0);
      engine.play();
      const sb = appendAndComplete(mediaSource, engine, CHUNK_A, 4);
      element.currentTime = 2.7;
      const resolveOffsetS = vi.fn(() => 3.1);
      engine.seekToChunk(CHUNK_A.id, 2.7, { force: true, resolveOffsetS });
      expect(element.paused).toBe(true); // silent until the new audio is in place
      expect(engine.currentPosition()).toMatchObject({ chunkId: CHUNK_A.id, offsetS: 2.7 });
      expect(resolveOffsetS).not.toHaveBeenCalled();
      sb.completeRemove();
      appendAndComplete(mediaSource, engine, CHUNK_A, 5, 0, engine.getGeneration());
      expect(element.currentTime).toBe(3.1);
      expect(element.paused).toBe(false);
    });

    it("also when switching while paused, then pressing Play", () => {
      const { engine, mediaSource, element } = setup();
      engine.primeAt(CHUNK_A.id, 0);
      engine.play();
      const sb = appendAndComplete(mediaSource, engine, CHUNK_A, 4);
      engine.pause();
      engine.seekToChunk(CHUNK_A.id, 2.7, { force: true, resolveOffsetS: () => 3.1 });
      sb.completeRemove();
      engine.play();
      appendAndComplete(mediaSource, engine, CHUNK_A, 5, 0, engine.getGeneration());
      expect(element.currentTime).toBe(3.1);
      expect(element.paused).toBe(false);
    });

    it("also when its audio is loaded already", () => {
      const { engine, mediaSource, element } = setup();
      engine.primeAt(CHUNK_A.id, 0);
      engine.play();
      appendAndComplete(mediaSource, engine, CHUNK_A, 4);
      engine.seekToChunk(CHUNK_A.id, 0, { resolveOffsetS: () => 3.1 });
      expect(element.currentTime).toBe(3.1);
    });

    it("keeps the target through a pause before its audio arrives", () => {
      const { engine, mediaSource, element } = setup();
      engine.primeAt(CHUNK_A.id, 0);
      engine.play();
      const sb = appendAndComplete(mediaSource, engine, CHUNK_A, 4);
      engine.seekToChunk(CHUNK_A.id, 2.7, { force: true, resolveOffsetS: () => 3.1 });
      sb.completeRemove();
      engine.pause();
      engine.play();
      appendAndComplete(mediaSource, engine, CHUNK_A, 5, 0, engine.getGeneration());
      expect(element.currentTime).toBe(3.1);
    });
  });

  describe("timeline mapping (integration, through real appendChunk)", () => {
    it("position -> chunk and chunk+offset -> position round-trip across a boundary", () => {
      const { engine, mediaSource, element } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2); // [0,2)
      appendAndComplete(mediaSource, engine, CHUNK_B, 3); // [2,5)

      expect(engine.getChunkTiming(CHUNK_A.id)).toEqual({ ctxStart: 0, duration: 2 });
      expect(engine.getChunkTiming(CHUNK_B.id)).toEqual({ ctxStart: 2, duration: 3 });

      element.currentTime = 0.5;
      expect(engine.currentPosition()).toEqual({ chunkId: CHUNK_A.id, offsetS: 0.5 });

      element.currentTime = 2.0; // exactly at the boundary -> belongs to c2
      expect(engine.currentPosition()).toEqual({ chunkId: CHUNK_B.id, offsetS: 0 });

      element.currentTime = 4.5;
      expect(engine.currentPosition()).toEqual({ chunkId: CHUNK_B.id, offsetS: 2.5 });
    });

    it("getBufferedChunkIds lists exactly the appended chunks, in order", () => {
      const { engine, mediaSource } = setup();
      expect(engine.getBufferedChunkIds()).toEqual([]);
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      appendAndComplete(mediaSource, engine, CHUNK_B, 3);
      expect(engine.getBufferedChunkIds()).toEqual([CHUNK_A.id, CHUNK_B.id]);
      engine.destroy();
      expect(engine.getBufferedChunkIds()).toEqual([]);
    });

    it("getChunkTiming is undefined for a chunk never appended", () => {
      const { engine, mediaSource } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      expect(engine.getChunkTiming(CHUNK_B.id)).toBeUndefined();
    });
  });

  describe("gap_before_ms (NOT currently rendered -- see MediaElementEngine.ts's docstring)", () => {
    // The M10.1 backend remux is a pure `-c:a copy` container change with
    // no silence baked in (this unit's original assumption that it WAS
    // baked in was wrong -- corrected here). So `gapBeforeMs` must be
    // accepted (for API stability) but have ZERO effect on the timeline:
    // `ctxStart`/`duration` come from the whole appended segment, and
    // consecutive chunks butt together with no gap, even when
    // `gapBeforeMs` is nonzero for the second one.

    it("does not affect ctxStart/duration -- the whole segment is the chunk's content", () => {
      const { engine, mediaSource, element } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2, 0); // [0,2)
      // c2 is passed a nonzero gapBeforeMs, but the fake still only
      // reports a 3s segment (nothing extra for "silence", because
      // there isn't any -- the real backend doesn't add it either).
      appendAndComplete(mediaSource, engine, CHUNK_B, 3, 400);

      const timing = engine.getChunkTiming(CHUNK_B.id) as ChunkTiming;
      expect(timing.ctxStart).toBeCloseTo(2); // immediately after c1, no gap
      expect(timing.duration).toBeCloseTo(3);

      element.currentTime = 2.5;
      expect(engine.currentPosition()).toEqual({ chunkId: CHUNK_B.id, offsetS: 0.5 });
    });

    it("a seek to offset 0 lands exactly at ctxStart, unaffected by gapBeforeMs", () => {
      const { engine, mediaSource, element } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2, 0);
      appendAndComplete(mediaSource, engine, CHUNK_B, 3, 400);
      engine.play();
      element.currentTime = 100; // pretend we were elsewhere
      engine.seekToChunk(CHUNK_B.id, 0);
      expect(element.currentTime).toBeCloseTo(2);
    });
  });

  describe("skipped chunks", () => {
    it("are simply absent -- never appended, never on the timeline, and the stream stays contiguous", () => {
      const { engine, mediaSource, element } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2); // [0,2)
      // CHUNK_B is skipped -- never appended at all.
      appendAndComplete(mediaSource, engine, CHUNK_C, 1); // lands right after c1: [2,3)

      expect(engine.getChunkTiming(CHUNK_B.id)).toBeUndefined();
      expect(engine.getChunkTiming(CHUNK_C.id)).toEqual({ ctxStart: 2, duration: 1 });

      element.currentTime = 2.5;
      expect(engine.currentPosition()).toEqual({ chunkId: CHUNK_C.id, offsetS: 0.5 });
    });
  });

  describe("play/pause/state transitions", () => {
    it("play() with nothing appended yet goes to loading, then playing once the first chunk lands", () => {
      const { engine, mediaSource, element, states } = setup();
      engine.play();
      expect(engine.getState()).toBe("loading");
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      expect(engine.getState()).toBe("playing");
      expect(element.currentTime).toBe(0);
      expect(element.playCalls).toBe(1);
      expect(states).toContain("loading");
      expect(states).toContain("playing");
    });

    it("a redundant play() call while already playing is a no-op (doesn't replay from the start)", () => {
      const { engine, mediaSource, element } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      engine.play();
      element.currentTime = 1.5; // played forward
      const playCallsBefore = element.playCalls;
      engine.play();
      expect(element.currentTime).toBe(1.5); // untouched
      expect(element.playCalls).toBe(playCallsBefore); // no second play()
    });

    it("pause() then play() resumes without touching currentTime or re-appending", () => {
      const { engine, mediaSource, element } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      engine.play();
      element.currentTime = 1.2;
      engine.pause();
      expect(element.pauseCalls).toBe(1);
      expect(engine.getState()).toBe("paused");
      expect(engine.currentPosition()).toEqual({ chunkId: CHUNK_A.id, offsetS: 1.2 });

      const appendsBefore = mediaSource.sourceBuffers[0].appendedCalls.length;
      engine.play();
      expect(engine.getState()).toBe("playing");
      expect(element.currentTime).toBe(1.2); // untouched by resume
      expect(mediaSource.sourceBuffers[0].appendedCalls.length).toBe(appendsBefore); // no re-append
    });

    it("native 'waiting' -> buffering, 'playing' -> playing again (underrun auto-recovery)", () => {
      const { engine, mediaSource, element, states } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      engine.play();
      element.fireEvent("waiting");
      expect(engine.getState()).toBe("buffering");
      // More data arrives -- no engine action needed to resume (see the
      // module docstring); the browser just starts playing again on its
      // own once buffered.
      appendAndComplete(mediaSource, engine, CHUNK_B, 3);
      element.fireEvent("playing");
      expect(engine.getState()).toBe("playing");
      expect(states).toEqual(expect.arrayContaining(["playing", "buffering"]));
    });

    it("chaining forward needs no explicit start -- a second append while already playing just becomes available", () => {
      const { engine, mediaSource, element } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      engine.play();
      const sb = mediaSource.sourceBuffers[0];
      const appendsBefore = sb.appendedCalls.length;
      const playCallsBefore = element.playCalls;
      appendAndComplete(mediaSource, engine, CHUNK_B, 3);
      expect(engine.getChunkTiming(CHUNK_B.id)).toEqual({ ctxStart: 2, duration: 3 });
      expect(sb.appendedCalls.length).toBe(appendsBefore + 1); // just the append itself
      expect(element.playCalls).toBe(playCallsBefore); // no extra play()/currentTime poke needed
    });

    it("ends only once hasMoreAfter is false AND the native 'ended' event fires", () => {
      const { engine, mediaSource, element } = setup({ hasMoreAfter: () => false });
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      expect(mediaSource.endOfStreamCalls).toBe(1); // last chunk -> endOfStream() called
      engine.play();
      element.fireEvent("ended");
      expect(engine.getState()).toBe("ended");
    });

    it("does not call endOfStream while more chunks are expected", () => {
      const { engine, mediaSource } = setup({ hasMoreAfter: () => true });
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      expect(mediaSource.endOfStreamCalls).toBe(0);
    });
  });

  describe("seeking", () => {
    it("seeking to a still-buffered chunk is free -- no reset, no onNeedChunk", () => {
      const { engine, mediaSource, element, needed } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      appendAndComplete(mediaSource, engine, CHUNK_B, 3);
      engine.play();
      element.currentTime = 4;

      const sb = mediaSource.sourceBuffers[0];
      const appendsBefore = sb.appendedCalls.length;
      const removesBefore = sb.removeCalls.length;

      engine.seekToChunk(CHUNK_A.id, 0.5);
      expect(element.currentTime).toBeCloseTo(0.5);
      expect(engine.getState()).toBe("playing");
      expect(needed).toEqual([]);
      expect(sb.appendedCalls.length).toBe(appendsBefore);
      expect(sb.removeCalls.length).toBe(removesBefore);
    });

    it("a free seek while paused is remembered: play() starts at the target, not the oldest chunk", () => {
      const { engine, mediaSource, element } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      appendAndComplete(mediaSource, engine, CHUNK_B, 3);
      engine.seekToChunk(CHUNK_B.id, 1);
      expect(engine.currentPosition()).toEqual({ chunkId: CHUNK_B.id, offsetS: 1 });
      engine.play();
      expect(element.currentTime).toBeCloseTo(3);
      expect(engine.getState()).toBe("playing");
    });

    it("plain pause -> play with no seek resumes at the current position", () => {
      const { engine, mediaSource, element } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      appendAndComplete(mediaSource, engine, CHUNK_B, 3);
      engine.play();
      element.currentTime = 3;
      engine.pause();
      engine.play();
      expect(element.currentTime).toBeCloseTo(3);
    });

    it("a free seek does not bump the generation (in-flight deliveries stay valid)", () => {
      const { engine, mediaSource } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      const gen = engine.getGeneration();
      engine.seekToChunk(CHUNK_A.id, 0.5);
      expect(engine.getGeneration()).toBe(gen);
      // A delivery stamped before the seek still lands.
      engine.appendChunk(CHUNK_B, new ArrayBuffer(8), 0, gen);
      mediaSource.sourceBuffers[0].completeAppend(3);
      expect(engine.getChunkTiming(CHUNK_B.id)).toEqual({ ctxStart: 2, duration: 3 });
    });

    it("seekToChunk with force resets even a buffered chunk and re-requests it", () => {
      const { engine, mediaSource, needed } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      const gen = engine.getGeneration();
      engine.seekToChunk(CHUNK_A.id, 0, { force: true });
      expect(engine.getGeneration()).toBe(gen + 1);
      expect(needed).toEqual([CHUNK_A.id]);
      expect(engine.getChunkTiming(CHUNK_A.id)).toBeUndefined();
      // The new voice's delivery for the same chunk id is accepted, not
      // dropped as a duplicate.
      engine.appendChunk(CHUNK_A, new ArrayBuffer(8), 0, gen + 1);
      expect(mediaSource.sourceBuffers[0].appendedCalls.length).toBeGreaterThan(0);
    });

    it("a seek into an EVICTED range resets the buffer and re-appends before playing (the classic MSE bug)", () => {
      const { engine, mediaSource, element, needed } = setup({ behindWindowS: 1 });
      appendAndComplete(mediaSource, engine, CHUNK_A, 2); // [0,2)
      appendAndComplete(mediaSource, engine, CHUNK_B, 3); // [2,5)
      engine.play();

      // Advance into c2 far enough that c1 falls fully behind the
      // retention window and gets evicted (c2 itself must survive: it
      // contains the playhead).
      element.currentTime = 4.5;
      element.fireEvent("timeupdate");
      const sb = mediaSource.sourceBuffers[0];
      expect(sb.removeCalls).toEqual([{ start: 0, end: 2 }]);
      sb.completeRemove();
      expect(engine.getChunkTiming(CHUNK_A.id)).toBeUndefined(); // dropped from bookkeeping
      expect(engine.getChunkTiming(CHUNK_B.id)).toEqual({ ctxStart: 2, duration: 3 }); // untouched

      // Now seek BACK into c1 -- it's evicted, so this must NOT just poke
      // currentTime (there's nothing there to play): it must reset and
      // re-request the chunk, only actually seeking once it's re-appended.
      engine.seekToChunk(CHUNK_A.id, 0.5);
      expect(engine.getState()).toBe("seeking");
      expect(needed).toEqual([CHUNK_A.id]);
      // The reset drops EVERYTHING, including c2 which was still valid --
      // 'sequence' mode can only append at the end, so there's no way to
      // keep c2 in place while rebuilding a fresh sequence at c1.
      expect(engine.getChunkTiming(CHUNK_B.id)).toBeUndefined();
      // Must not have jumped to the (not-yet-real) target position yet.
      expect(element.currentTime).toBe(0);

      // The reset's own `remove()` must complete before a re-append is
      // allowed to proceed -- this is the exact ordering the classic bug
      // gets wrong.
      expect(sb.removeCalls).toEqual([
        { start: 0, end: 2 },
        { start: 0, end: 5 },
      ]);
      sb.completeRemove();

      // Caller re-delivers c1's bytes (from its own cache or a re-fetch --
      // either way, the engine must accept and play it).
      engine.appendChunk(CHUNK_A, new ArrayBuffer(8), 0, engine.getGeneration());
      sb.completeAppend(2);

      expect(engine.getState()).toBe("playing");
      expect(engine.getChunkTiming(CHUNK_A.id)).toEqual({ ctxStart: 0, duration: 2 });
      expect(element.currentTime).toBeCloseTo(0.5);
    });

    it("a seek to a chunk that was never appended at all also resets + re-requests", () => {
      const { engine, mediaSource, element, needed } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      engine.play();
      engine.seekToChunk(CHUNK_C.id, 0);
      expect(needed).toEqual([CHUNK_C.id]);
      expect(engine.getChunkTiming(CHUNK_A.id)).toBeUndefined(); // reset dropped it too
      const sb = mediaSource.sourceBuffers[0];
      // The reset's own remove() must complete before the re-append below
      // is allowed to actually start (see `_resetBuffer`'s docstring).
      expect(sb.removeCalls).toEqual([{ start: 0, end: 2 }]);
      sb.completeRemove();
      engine.appendChunk(CHUNK_C, new ArrayBuffer(8), 0, engine.getGeneration());
      sb.completeAppend(1);
      expect(element.currentTime).toBe(0);
      expect(engine.getState()).toBe("playing");
    });

    it("a seek into a not-yet-synthesized chunk while playing shows a loading state and doesn't throw", () => {
      const { engine, mediaSource } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      engine.play();
      expect(() => engine.seekToChunk(CHUNK_C.id, 0)).not.toThrow();
      expect(["seeking", "buffering"]).toContain(engine.getState());
    });

    it("a reset seek bumps the generation and re-anchors timestampOffset to 0", () => {
      const { engine, mediaSource } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      const genBefore = engine.getGeneration();
      engine.seekToChunk(CHUNK_C.id, 0);
      expect(engine.getGeneration()).toBe(genBefore + 1);
      expect(mediaSource.sourceBuffers[0].timestampOffset).toBe(0);
    });
  });

  describe("sliding window: append-ahead availability and evict-behind", () => {
    it("buffered content ahead of the playhead accumulates as chunks are appended", () => {
      const { engine, mediaSource } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      appendAndComplete(mediaSource, engine, CHUNK_B, 3);
      appendAndComplete(mediaSource, engine, CHUNK_C, 1);
      expect(engine.getChunkTiming(CHUNK_A.id)).toEqual({ ctxStart: 0, duration: 2 });
      expect(engine.getChunkTiming(CHUNK_B.id)).toEqual({ ctxStart: 2, duration: 3 });
      expect(engine.getChunkTiming(CHUNK_C.id)).toEqual({ ctxStart: 5, duration: 1 });
    });

    it("evicts chunks that fall well behind the playhead on timeupdate, and leaves recent ones", () => {
      const { engine, mediaSource, element } = setup({ behindWindowS: 2 });
      appendAndComplete(mediaSource, engine, CHUNK_A, 2); // [0,2)
      appendAndComplete(mediaSource, engine, CHUNK_B, 3); // [2,5)
      appendAndComplete(mediaSource, engine, CHUNK_C, 1); // [5,6)
      engine.play();

      element.currentTime = 5.5; // inside c3; cutoff = 5.5-2 = 3.5 -> only c1 (ends at 2) eligible
      element.fireEvent("timeupdate");
      const sb = mediaSource.sourceBuffers[0];
      expect(sb.removeCalls).toEqual([{ start: 0, end: 2 }]);
      sb.completeRemove();

      expect(engine.getChunkTiming(CHUNK_A.id)).toBeUndefined();
      expect(engine.getChunkTiming(CHUNK_B.id)).toEqual({ ctxStart: 2, duration: 3 }); // untouched
      expect(engine.getChunkTiming(CHUNK_C.id)).toEqual({ ctxStart: 5, duration: 1 }); // untouched
    });

    it("never evicts the chunk currently at the playhead", () => {
      const { engine, mediaSource, element } = setup({ behindWindowS: 0 });
      appendAndComplete(mediaSource, engine, CHUNK_A, 2); // [0,2)
      appendAndComplete(mediaSource, engine, CHUNK_B, 3); // [2,5)
      engine.play();
      element.currentTime = 2.5; // inside c2
      element.fireEvent("timeupdate");
      mediaSource.sourceBuffers[0].completeRemove();
      expect(engine.getChunkTiming(CHUNK_B.id)).toEqual({ ctxStart: 2, duration: 3 });
    });

    it("doesn't enqueue a second eviction while one is still in flight", () => {
      const { engine, mediaSource, element } = setup({ behindWindowS: 0 });
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      appendAndComplete(mediaSource, engine, CHUNK_B, 1);
      engine.play();
      element.currentTime = 3;
      element.fireEvent("timeupdate"); // enqueues+starts a remove, sb.updating = true
      element.fireEvent("timeupdate"); // must not enqueue a second one
      const sb = mediaSource.sourceBuffers[0];
      expect(sb.removeCalls.length).toBe(1);
    });

    it("still ends when played audio is removed after the last chunk is in", () => {
      const { engine, mediaSource, element } = setup({ behindWindowS: 0, hasMoreAfter: (id) => id !== CHUNK_B.id });
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      appendAndComplete(mediaSource, engine, CHUNK_B, 3);
      expect(mediaSource.readyState).toBe("ended");
      engine.play();
      element.currentTime = 3;
      element.fireEvent("timeupdate");
      expect(mediaSource.readyState).toBe("open"); // what `remove()` does in a browser
      mediaSource.sourceBuffers[0].completeRemove();
      expect(mediaSource.readyState).toBe("ended");
    });

    it("doesn't end while the rest is still to come", () => {
      const { engine, mediaSource, element } = setup({ behindWindowS: 0, hasMoreAfter: () => true });
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      appendAndComplete(mediaSource, engine, CHUNK_B, 3);
      engine.play();
      element.currentTime = 3;
      element.fireEvent("timeupdate");
      mediaSource.sourceBuffers[0].completeRemove();
      expect(mediaSource.endOfStreamCalls).toBe(0);
    });

    it("two evictions after each other don't forget audio that is still there", () => {
      const { engine, mediaSource, element } = setup({ behindWindowS: 0, hasMoreAfter: () => true });
      appendAndComplete(mediaSource, engine, CHUNK_A, 2); // [0,2)
      appendAndComplete(mediaSource, engine, CHUNK_B, 2); // [2,4)
      engine.play();
      element.currentTime = 3;
      const sb = mediaSource.sourceBuffers[0];
      engine.appendChunk(CHUNK_C, new ArrayBuffer(8), 0); // under way
      engine.appendChunk({ id: "c4" }, new ArrayBuffer(8), 0); // waits
      element.fireEvent("timeupdate"); // plans to remove c1, after c4
      sb.throwOnAppend.push(Object.assign(new Error("full"), { name: "QuotaExceededError" }));
      sb.completeAppend(1); // c4 doesn't fit: c1 is removed for it first
      sb.completeRemove();
      sb.completeAppend(1);
      sb.completeRemove(); // the one planned before
      expect(engine.getBufferedChunkIds()).toEqual([CHUNK_B.id, CHUNK_C.id, "c4"]);
    });
  });

  describe("duplicate/stale delivery guards", () => {
    it("ignores a duplicate appendChunk for a chunk already appended", () => {
      const { engine, mediaSource } = setup();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      const sb = mediaSource.sourceBuffers[0];
      const before = sb.appendedCalls.length;
      engine.appendChunk(CHUNK_A, new ArrayBuffer(8), 0);
      expect(sb.appendedCalls.length).toBe(before); // not appended again
    });

    it("drops a stale-generation delivery unless it matches the current pendingStart target", () => {
      const { engine, mediaSource } = setup();
      engine.seekToChunk(CHUNK_A.id, 0); // generation -> 1, pendingStart = c1; no element/MediaSource yet
      const staleGen = 0;
      engine.appendChunk(CHUNK_B, new ArrayBuffer(8), 0, staleGen); // stale, doesn't match pending
      expect(mediaSource.sourceBuffers.length).toBe(0); // dropped before even creating the element

      // The pending target itself is accepted even tagged with a stale
      // generation number (see AudioEngine's identical rule).
      engine.appendChunk(CHUNK_A, new ArrayBuffer(8), 0, staleGen);
      mediaSource.sourceBuffers[0].completeAppend(2);
      expect(engine.getChunkTiming(CHUNK_A.id)).toEqual({ ctxStart: 0, duration: 2 });
    });

    it("seekToChunk alone doesn't create the element -- only appendChunk/play() do", () => {
      const { engine } = setup();
      engine.seekToChunk(CHUNK_A.id, 0);
      expect(engine.isElementCreated()).toBe(false);
    });
  });

  describe("primeAt / setGain / now / getGeneration", () => {
    it("primeAt sets the position without appending, fetching, or touching the element", () => {
      const { engine, element } = setup();
      engine.primeAt(CHUNK_A.id, 3.5);
      expect(engine.currentPosition()).toEqual({ chunkId: CHUNK_A.id, offsetS: 3.5 });
      expect(engine.isElementCreated()).toBe(false);
      expect(element.currentTime).toBe(0);
    });

    it("setGain clamps and applies to element.volume, before and after creation", () => {
      const { engine, mediaSource, element } = setup();
      engine.setGain(5); // out of range -> clamps to 1
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      expect(element.volume).toBe(1);
      engine.setGain(0.3);
      expect(element.volume).toBeCloseTo(0.3);
    });

    it("now() reflects element.currentTime, 0 before creation", () => {
      const { engine, element } = setup();
      expect(engine.now()).toBe(0);
      engine.play();
      element.currentTime = 7;
      expect(engine.now()).toBe(7);
    });

    it("setPlaybackRate applies to element.playbackRate, before and after creation (M10.3)", () => {
      const { engine, mediaSource, element } = setup();
      engine.setPlaybackRate(1.5); // before the element exists
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      expect(element.playbackRate).toBe(1.5); // applied on creation
      engine.setPlaybackRate(0.8); // after the element exists
      expect(element.playbackRate).toBeCloseTo(0.8);
    });

    it("setPlaybackRate falls back to 1x for a non-finite or non-positive rate", () => {
      const { engine, mediaSource, element } = setup();
      engine.setPlaybackRate(0);
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      expect(element.playbackRate).toBe(1);
      engine.setPlaybackRate(NaN);
      expect(element.playbackRate).toBe(1);
    });
  });

  describe("gap jumper (hole between buffered ranges)", () => {
    function playingAtHole(holeS: number) {
      const ctx = setup();
      appendAndComplete(ctx.mediaSource, ctx.engine, CHUNK_A, 12.5);
      appendAndComplete(ctx.mediaSource, ctx.engine, CHUNK_B, 16);
      ctx.engine.play();
      ctx.element.buffered = new FakeTimeRanges([
        { start: 0, end: 12.5 },
        { start: 12.5 + holeS, end: 28.5 + holeS },
      ]);
      ctx.element.currentTime = 12.5;
      return ctx;
    }

    it("jumps a 40 ms hole to the start of the next range on waiting", () => {
      const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
      const { engine, element } = playingAtHole(0.04);
      element.fireEvent("waiting");
      expect(element.currentTime).toBeCloseTo(12.541, 3);
      expect(engine.currentPosition()?.chunkId).toBe("c2");
      expect(warn.mock.calls.some((c) => String(c[0]).includes("[kotoba-player] gap jump"))).toBe(true);
      warn.mockRestore();
    });

    it("jumps when the playhead sits in the hole itself (poll, not advancing)", () => {
      vi.useFakeTimers();
      const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
      const { element } = playingAtHole(0.04);
      element.currentTime = 12.52;
      vi.advanceTimersByTime(600);
      expect(element.currentTime).toBeCloseTo(12.541, 3);
      warn.mockRestore();
      vi.useRealTimers();
    });

    it("does not jump a 2 s hole (a missing chunk)", () => {
      const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
      const { element } = playingAtHole(2);
      element.fireEvent("waiting");
      element.fireEvent("stalled");
      expect(element.currentTime).toBe(12.5);
      warn.mockRestore();
    });

    it("does not jump while healthy mid-range, or while seeking", () => {
      const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
      const { element } = playingAtHole(0.04);
      element.currentTime = 10;
      element.fireEvent("waiting");
      expect(element.currentTime).toBe(10);
      element.currentTime = 12.5;
      element.seeking = true;
      element.fireEvent("waiting");
      expect(element.currentTime).toBe(12.5);
      warn.mockRestore();
    });

    it("logs a diagnostic line when waiting for more than 2 s", () => {
      vi.useFakeTimers();
      const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
      const { element } = playingAtHole(2);
      element.fireEvent("waiting");
      vi.advanceTimersByTime(2100);
      const line = String(warn.mock.calls.map((c) => c[0]).find((l) => String(l).includes("waiting")));
      expect(line).toContain("[kotoba-player]");
      expect(line).toContain("buffered=[0.000-12.500, 14.500-30.500]");
      expect(line).toContain("rate=1");
      expect(line).toContain("timeline=");
      warn.mockRestore();
      vi.useRealTimers();
    });
  });

  describe("destroy", () => {
    it("tears down listeners, pauses, clears src, and revokes the object URL", () => {
      const revoked: string[] = [];
      const element = new FakeAudioElement();
      const mediaSource = new FakeMediaSource();
      const engine = new MediaElementEngine({
        elementFactory: () => element as unknown as HTMLAudioElement,
        mediaSourceFactory: () => mediaSource as unknown as MediaSource,
        createObjectURL: () => "blob:fake",
        revokeObjectURL: (u) => revoked.push(u),
      });
      appendAndComplete(mediaSource, engine, CHUNK_A, 2);
      engine.play();
      engine.destroy();
      expect(element.pauseCalls).toBeGreaterThanOrEqual(1);
      expect(element.src).toBe("");
      expect(revoked).toEqual(["blob:fake"]);
      expect(engine.getState()).toBe("idle");
      expect(engine.getChunkTiming(CHUNK_A.id)).toBeUndefined();
    });
  });

  describe("abort() of an in-flight append (stall recovery / seek while a chunk is being appended)", () => {
    it("does not let the aborted append's spurious updateend swallow a queued append", () => {
      const { engine, mediaSource, element } = setup({ hasMoreAfter: () => true });
      engine.primeAt(CHUNK_A.id, 0);
      engine.play();
      appendAndComplete(mediaSource, engine, CHUNK_A, 2); // [0,2)
      element.currentTime = 1.9;
      engine.appendChunk(CHUNK_B, new ArrayBuffer(8), 0); // c2 append now IN FLIGHT
      const sb = mediaSource.sourceBuffers[0];
      expect(sb.updating).toBe(true);
      // Per the MSE spec, abort() on an updating SourceBuffer queues `abort`
      // then `updateend` events -- they arrive AFTER abort() returns.
      let deliverAbortEvents: () => void = () => {};
      sb.abort = () => {
        sb.updating = false;
        deliverAbortEvents = () => (sb as unknown as { fire(t: string): void }).fire("updateend");
      };
      // Watchdog-style recovery: forced re-seek, then the onNeedChunk walk
      // re-delivers the cached chunks synchronously.
      engine.seekToChunk(CHUNK_A.id, 1.9, { force: true });
      engine.appendChunk(CHUNK_A, new ArrayBuffer(8), 0);
      engine.appendChunk(CHUNK_B, new ArrayBuffer(8), 0);
      deliverAbortEvents(); // the spurious updateend of the aborted append
      if (sb.updating) sb.completeRemove(); // the remove() that cleared the old content
      for (let i = 0; i < 4 && sb.updating; i++) sb.completeAppend(2);
      if (sb.updating) sb.completeAppend(2);
      // Every chunk the engine claims to hold must really have been appended,
      // with a real duration (a phantom zero-length entry means a chunk was
      // swallowed: playback skips it or sits waiting forever).
      expect(sb.appendedCalls.length).toBe(engine.getBufferedChunkIds().length + 2 /* the pre-seek c1 + the aborted c2 */);
      for (const id of engine.getBufferedChunkIds()) {
        expect(engine.getChunkTiming(id)!.duration).toBeGreaterThan(0);
      }
    });
  });

  describe("appendBuffer failures", () => {
    const quota = () => Object.assign(new Error("full"), { name: "QuotaExceededError" });

    it("on QuotaExceededError evicts played media and retries the same append", () => {
      const { engine, mediaSource, element } = setup({ hasMoreAfter: () => true, behindWindowS: 1000 });
      appendAndComplete(mediaSource, engine, CHUNK_A, 2); // [0,2)
      appendAndComplete(mediaSource, engine, CHUNK_B, 2); // [2,4)
      element.currentTime = 3; // c1 is entirely behind the playhead
      const sb = mediaSource.sourceBuffers[0];
      sb.throwOnAppend.push(quota());
      engine.appendChunk(CHUNK_C, new ArrayBuffer(8), 0);
      expect(sb.removeCalls).toEqual([{ start: 0, end: 2 }]); // evicted instead of dropping
      sb.completeRemove();
      expect(sb.appendedCalls.length).toBe(3); // c1, c2, then c3 retried
      sb.completeAppend(2);
      expect(engine.getBufferedChunkIds()).toContain("c3");
    });

    it("reports (never silently drops) an append that cannot be recovered", () => {
      const failed: string[] = [];
      const element = new FakeAudioElement();
      const mediaSource = new FakeMediaSource();
      const engine = new MediaElementEngine({
        elementFactory: () => element as unknown as HTMLAudioElement,
        mediaSourceFactory: () => mediaSource as unknown as MediaSource,
        createObjectURL: () => "blob:fake",
        hasMoreAfter: () => true,
        onAppendFailed: (id) => failed.push(id),
      });
      engine.appendChunk(CHUNK_A, new ArrayBuffer(8), 0); // creates the SourceBuffer
      mediaSource.sourceBuffers[0].completeAppend(2);
      mediaSource.sourceBuffers[0].throwOnAppend.push(new Error("EncodingError"));
      engine.appendChunk(CHUNK_B, new ArrayBuffer(8), 0);
      expect(failed).toEqual(["c2"]);
      // Quota with nothing evictable behind the playhead also reports.
      mediaSource.sourceBuffers[0].throwOnAppend.push(quota());
      engine.appendChunk(CHUNK_C, new ArrayBuffer(8), 0);
      expect(failed).toEqual(["c2", "c3"]);
    });
  });

  describe("seek after the last chunk (MediaSource ended)", () => {
    it("does not call abort() on an ended MediaSource, re-opens it, and rebuilds cleanly", () => {
      const { engine, mediaSource, element } = setup({ hasMoreAfter: () => false });
      appendAndComplete(mediaSource, engine, CHUNK_A, 2); // last chunk -> endOfStream()
      expect(mediaSource.readyState).toBe("ended");
      const sb = mediaSource.sourceBuffers[0];
      element.currentTime = 1.5;
      engine.seekToChunk(CHUNK_B.id, 0, { force: true }); // full reset on an ended source
      expect(sb.abortThrows).toBe(0); // no InvalidStateError swallowed
      expect(mediaSource.readyState).toBe("open");
      expect(sb.timestampOffset).toBe(0);
      expect(sb.removeCalls.length).toBe(1);
      sb.completeRemove();
      engine.appendChunk(CHUNK_B, new ArrayBuffer(8), 0);
      sb.completeAppend(3);
      expect(engine.getChunkTiming(CHUNK_B.id)).toEqual({ ctxStart: 0, duration: 3 });
    });
  });

  describe("Prefetcher deliveries in flight across a seek (mid-sentence stall)", () => {
    it("appends the chunks after the seek target even though their fetches began before the seek", async () => {
      const chunks = ["c1", "c2", "c3"].map((id, index) => ({ id, index, block_id: "b", char_start: index * 10, char_end: index * 10 + 10 })) as unknown as Chunk[];
      const { engine, mediaSource } = setup({ hasMoreAfter: () => true });
      const gates = new Map<string, () => void>();
      const fetchImpl = (url: string) =>
        new Promise<Response>((resolve) => {
          const done = () =>
            resolve(
              url.includes(".webm")
                ? new Response(new ArrayBuffer(8), { status: 200 })
                : new Response(JSON.stringify({ words: [], timing_source: "native", duration_s: 1, degraded: false }), { status: 200 }),
            );
          if (url.includes(".webm")) gates.set(url.match(/c\d/)![0], done);
          else done();
        });
      const prefetcher = new Prefetcher({
        docId: "d",
        settings: { e: "k", v: "v", s: "1.0" },
        chunks,
        isChunkSkipped: () => false,
        audioUrl: (_d, id, _s, ext) => `/${id}.${ext}`,
        fetchImpl,
        onDecoded: (id, payload) => deliverToEngine(engine, id, 0, payload),
        onFailed: () => {},
        postPriority: async () => {},
        getGeneration: () => engine.getGeneration(),
        startChunkId: "c1",
      });
      prefetcher.setPlayhead("c1"); // fetches c1..c3 at generation 0
      await vi.waitFor(() => expect(gates.size).toBe(3));
      // A seek (word click) lands on c1 while all three fetches are in flight.
      engine.seekToChunk("c1", 0, { force: true });
      prefetcher.resetDeliveryAnchor("c1");
      for (const id of ["c1", "c2", "c3"]) gates.get(id)!();
      const sb = () => mediaSource.sourceBuffers[0];
      for (let i = 0; i < 20 && engine.getBufferedChunkIds().length < 3; i++) {
        await new Promise((r) => setTimeout(r, 5));
        if (sb()?.updating) sb().completeAppend(1);
      }
      expect(engine.getBufferedChunkIds()).toEqual(["c1", "c2", "c3"]);
    });

    it("does not append a delivery that straddles a voice/settings change (generation moved on, no re-anchor)", async () => {
      const chunks = ["c1", "c2"].map((id, index) => ({ id, index, block_id: "b", char_start: index * 10, char_end: index * 10 + 10 })) as unknown as Chunk[];
      const { engine, mediaSource } = setup({ hasMoreAfter: () => true });
      const gates = new Map<string, () => void>();
      const fetchImpl = (url: string) =>
        new Promise<Response>((resolve) => {
          const done = () =>
            resolve(
              url.includes(".webm")
                ? new Response(new ArrayBuffer(8), { status: 200 })
                : new Response(JSON.stringify({ words: [], timing_source: "native", duration_s: 1, degraded: false }), { status: 200 }),
            );
          if (url.includes(".webm")) gates.set(url.match(/c\d/)![0], done);
          else done();
        });
      const prefetcher = new Prefetcher({
        docId: "d",
        settings: { e: "k", v: "v", s: "1.0" },
        chunks,
        isChunkSkipped: () => false,
        audioUrl: (_d, id, _s, ext) => `/${id}.${ext}`,
        fetchImpl,
        onDecoded: (id, payload) => deliverToEngine(engine, id, 0, payload),
        onFailed: () => {},
        postPriority: async () => {},
        getGeneration: () => engine.getGeneration(),
        startChunkId: "c1",
      });
      prefetcher.setPlayhead("c1");
      await vi.waitFor(() => expect(gates.size).toBe(2));
      // Voice change: the engine is force-reset (generation bump) but this
      // (old) Prefetcher is never re-anchored -- its deliveries are for the
      // OLD voice and must not land in the new timeline.
      engine.seekToChunk("other", 0, { force: true });
      for (const id of ["c1", "c2"]) gates.get(id)!();
      await new Promise((r) => setTimeout(r, 20));
      expect(mediaSource.sourceBuffers[0]?.appendedCalls.length ?? 0).toBe(0);
      expect(engine.getBufferedChunkIds()).toEqual([]);
    });
  });
});
