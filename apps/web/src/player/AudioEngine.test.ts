import { beforeEach, describe, expect, it } from "vitest";
import { AudioEngine } from "./AudioEngine";

/** Hand-written fake AudioContext/AudioBufferSourceNode with a manual
 * clock — `currentTime` only advances when the test calls `advance()`. */
class FakeSourceNode {
  buffer: { duration: number } | null = null;
  onended: (() => void) | null = null;
  startCalls: Array<{ when: number; offset: number }> = [];
  stopped = false;
  connect(): void {}
  start(when = 0, offset = 0): void {
    this.startCalls.push({ when, offset });
  }
  stop(): void {
    this.stopped = true;
  }
  /** Test helper: fire `onended` as if playback reached the end. */
  fireEnded(): void {
    this.onended?.();
  }
}

class FakeAudioContext {
  currentTime = 0;
  state: "running" | "suspended" | "closed" = "running";
  createdSources: FakeSourceNode[] = [];
  destination = {};

  createBufferSource(): FakeSourceNode {
    const node = new FakeSourceNode();
    this.createdSources.push(node);
    return node;
  }
  resume(): Promise<void> {
    this.state = "running";
    return Promise.resolve();
  }
  close(): Promise<void> {
    this.state = "closed";
    return Promise.resolve();
  }
  advance(seconds: number): void {
    this.currentTime += seconds;
  }
}

function fakeBuffer(duration: number) {
  return { duration } as unknown as AudioBuffer;
}

describe("AudioEngine", () => {
  let ctx: FakeAudioContext;
  let engine: AudioEngine;
  let states: string[];

  beforeEach(() => {
    ctx = new FakeAudioContext();
    states = [];
    engine = new AudioEngine({
      ctxFactory: () => ctx as unknown as AudioContext,
      hasMoreAfter: () => false,
    });
    engine.setListener((s) => states.push(s));
  });

  it("creates the AudioContext lazily, only on play()", () => {
    expect(engine.isCtxCreated()).toBe(false);
    engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
    expect(engine.isCtxCreated()).toBe(false); // scheduling alone doesn't create it
    engine.play();
    expect(engine.isCtxCreated()).toBe(true);
  });

  it("schedules chained sources with gap-before applied before each chunk", () => {
    engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
    engine.play();
    // c1 is the seek/resume anchor -> starts at LEAD (0.05), no extra gap.
    expect(ctx.createdSources[0].startCalls).toEqual([{ when: 0.05, offset: 0 }]);

    engine.schedule({ id: "c2" }, fakeBuffer(3), 400); // 400ms gap before c2
    // c2 starts after c1's duration (2s) + its own 400ms gap.
    expect(ctx.createdSources[1].startCalls).toEqual([{ when: 0.05 + 2 + 0.4, offset: 0 }]);

    engine.schedule({ id: "c3" }, fakeBuffer(1), 1000); // 1s gap before a heading
    expect(ctx.createdSources[2].startCalls).toEqual([
      { when: 0.05 + 2 + 0.4 + 3 + 1, offset: 0 },
    ]);
  });

  it("currentPosition() tracks ctx.currentTime within the active chunk", () => {
    engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
    engine.schedule({ id: "c2" }, fakeBuffer(3), 0);
    engine.play(); // c1 starts at 0.05, c2 at 2.05

    ctx.advance(0.05 + 0.5); // 0.5s into c1
    expect(engine.currentPosition()).toEqual({ chunkId: "c1", offsetS: 0.5 });

    ctx.advance(2); // c1 ctxStart 0.05, c2 ctxStart 2.05 -> now 0.5s into c2
    const pos = engine.currentPosition();
    expect(pos?.chunkId).toBe("c2");
    expect(pos?.offsetS).toBeCloseTo(0.5, 5);
  });

  it("pause() stops all sources and remembers {chunkId, offset}; play() resumes with start(0, offset)", () => {
    engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
    engine.schedule({ id: "c2" }, fakeBuffer(3), 0);
    engine.play();
    ctx.advance(0.05 + 1.2); // 1.2s into c1

    engine.pause();
    expect(ctx.createdSources[0].stopped).toBe(true);
    expect(ctx.createdSources[1].stopped).toBe(true);
    expect(states.at(-1)).toBe("paused");

    // Time passes while paused (ctx keeps running in real browsers).
    ctx.advance(5);

    engine.play();
    // A fresh source is created for the resume point, started at the new
    // anchor (currentTime + LEAD) with the remembered in-chunk offset.
    const resumed = ctx.createdSources[2];
    expect(resumed.startCalls).toEqual([{ when: ctx.currentTime + 0.05, offset: 1.2 }]);
    expect(states.at(-1)).toBe("playing");

    // The next chunk chains after the resumed remaining duration (2 - 1.2).
    const c2resumed = ctx.createdSources[3];
    expect(c2resumed.startCalls[0].when).toBeCloseTo(ctx.currentTime + 0.05 + (2 - 1.2), 5);
    expect(c2resumed.startCalls[0].offset).toBe(0);
  });

  it("seekToChunk() clears the queue and waits for the target chunk via onNeedChunk", () => {
    const needed: string[] = [];
    engine = new AudioEngine({
      ctxFactory: () => ctx as unknown as AudioContext,
      hasMoreAfter: () => false,
      onNeedChunk: (id) => needed.push(id),
    });
    engine.setListener((s) => states.push(s));

    engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
    engine.schedule({ id: "c2" }, fakeBuffer(3), 0);
    engine.play();
    ctx.advance(0.05 + 0.5);

    engine.seekToChunk("c9", 0.3);
    // Both previously-scheduled sources are stopped; queue is cleared.
    expect(ctx.createdSources[0].stopped).toBe(true);
    expect(ctx.createdSources[1].stopped).toBe(true);
    expect(needed).toEqual(["c9"]);
    expect(states.at(-1)).toBe("seeking");

    // Nothing plays until the prefetcher delivers c9.
    expect(engine.currentPosition()).toEqual({ chunkId: "c9", offsetS: 0.3 });

    engine.schedule({ id: "c9" }, fakeBuffer(4), 0);
    const seeked = ctx.createdSources.at(-1)!;
    expect(seeked.startCalls).toEqual([{ when: ctx.currentTime + 0.05, offset: 0.3 }]);
    expect(states.at(-1)).toBe("playing");
  });

  it("onended of the last scheduled source -> buffering when more chunks exist, else ended", () => {
    // Case 1: more chunks exist downstream -> buffering.
    let hasMore = true;
    engine = new AudioEngine({
      ctxFactory: () => ctx as unknown as AudioContext,
      hasMoreAfter: () => hasMore,
    });
    engine.setListener((s) => states.push(s));
    engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
    engine.play();
    ctx.createdSources[0].fireEnded();
    expect(states.at(-1)).toBe("buffering");

    // Once the next chunk is scheduled, playback resumes (chained onward).
    engine.schedule({ id: "c2" }, fakeBuffer(1.5), 0);
    expect(states.at(-1)).toBe("playing");

    // Case 2: no more chunks -> ended.
    hasMore = false;
    ctx.createdSources.at(-1)!.fireEnded();
    expect(states.at(-1)).toBe("ended");
  });

  it("ignores a stale onended from a source stopped by an intervening seek", () => {
    const needed: string[] = [];
    engine = new AudioEngine({
      ctxFactory: () => ctx as unknown as AudioContext,
      hasMoreAfter: () => true,
      onNeedChunk: (id) => needed.push(id),
    });
    engine.setListener((s) => states.push(s));
    engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
    engine.play();
    const staleSource = ctx.createdSources[0];
    // Capture the original onended before seekToChunk nulls it out on the
    // node, to simulate a real-world race where a stop()ped source's
    // 'ended' event still fires after the handler was reassigned.
    const staleOnEnded = staleSource.onended;

    engine.seekToChunk("c5", 0);
    states.length = 0;
    staleOnEnded?.(); // fires after stop() in real browsers sometimes
    expect(states).toEqual([]); // no bogus 'ended'/'buffering' transition
  });
});
