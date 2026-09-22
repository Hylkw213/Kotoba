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

class FakeGainNode {
  gain = { value: 1 };
  connectedTo: unknown[] = [];
  connect(dest: unknown): void {
    this.connectedTo.push(dest);
  }
}

/** Fake `MediaStreamAudioDestinationNode` -- just enough surface
 * (`connect()` target + a `.stream` the test/`AudioEngine.getMediaStream()`
 * can read back) for the M9 routing tests below. */
class FakeMediaStreamDest {
  stream = { id: "fake-media-stream" } as unknown as MediaStream;
}

class FakeAudioContext {
  currentTime = 0;
  state: "running" | "suspended" | "closed" = "running";
  createdSources: FakeSourceNode[] = [];
  createdGains: FakeGainNode[] = [];
  createdMediaStreamDests: FakeMediaStreamDest[] = [];
  destination = {};
  /** M9: whether this fake context supports
   * `createMediaStreamDestination` at all -- real browsers do, but
   * `AudioEngine._ensureCtx()` feature-detects it (some non-standard/old
   * `AudioContext` shim might not), so a test sets this `false` to
   * exercise that fallback. */
  supportsMediaStreamDestination = true;

  createBufferSource(): FakeSourceNode {
    const node = new FakeSourceNode();
    this.createdSources.push(node);
    return node;
  }
  createGain(): FakeGainNode {
    const node = new FakeGainNode();
    this.createdGains.push(node);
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

// `createMediaStreamDestination` is assigned conditionally (rather than
// always present as a class method) so `typeof ctx.createMediaStreamDestination
// === "function"` -- `AudioEngine`'s feature detection -- genuinely reflects
// `supportsMediaStreamDestination`, matching a real shim that simply lacks
// the method rather than one that has it and returns nothing.
Object.defineProperty(FakeAudioContext.prototype, "createMediaStreamDestination", {
  configurable: true,
  get(this: FakeAudioContext) {
    if (!this.supportsMediaStreamDestination) return undefined;
    return () => {
      const node = new FakeMediaStreamDest();
      this.createdMediaStreamDests.push(node);
      return node;
    };
  },
});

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

  it("primeAt() + play() before any chunk is scheduled goes to buffering, then starts once the target chunk arrives", () => {
    // Models the real app's mount-time sequence: `PlayerContext` always
    // calls `primeAt()` before the first `play()`, and no chunk is
    // scheduled yet (the Prefetcher is still fetching/decoding it).
    const needed: string[] = [];
    engine = new AudioEngine({
      ctxFactory: () => ctx as unknown as AudioContext,
      hasMoreAfter: () => false,
      onNeedChunk: (id) => needed.push(id),
    });
    engine.setListener((s) => states.push(s));

    engine.primeAt("c1", 0);
    engine.play();
    expect(engine.isCtxCreated()).toBe(true);
    // `_tryStartPending()` finds no matching entry yet -> asks the caller
    // for it and reports "buffering" (not "loading" -- "loading" is only
    // the *other* cold-start path, when play() runs with no pendingStart
    // AND no entries at all; here pendingStart is already set by primeAt).
    expect(needed).toEqual(["c1"]);
    expect(states.at(-1)).toBe("buffering");

    engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
    expect(states.at(-1)).toBe("playing");
    const started = ctx.createdSources.at(-1)!;
    expect(started.startCalls).toEqual([{ when: ctx.currentTime + 0.05, offset: 0 }]);
  });

  it("seekToChunk() while idle (never played), then schedule(), then play() starts at the seek offset", () => {
    // Reproduces the `seekToSentence`-from-idle mechanism added to
    // `PlayerContext`: a seek while paused/idle should queue up correctly
    // so that an explicit `play()` afterward starts exactly at the sought
    // offset, without needing a prior play() call.
    const needed: string[] = [];
    engine = new AudioEngine({
      ctxFactory: () => ctx as unknown as AudioContext,
      hasMoreAfter: () => false,
      onNeedChunk: (id) => needed.push(id),
    });
    engine.setListener((s) => states.push(s));

    engine.seekToChunk("c5", 1.5); // isPlaying has never been true
    expect(engine.isCtxCreated()).toBe(false); // seeking alone doesn't create the ctx
    expect(needed).toEqual(["c5"]);
    expect(states.at(-1)).toBe("paused");

    engine.schedule({ id: "c5" }, fakeBuffer(4), 0); // queues only -- not playing yet
    expect(states.at(-1)).toBe("paused");

    engine.play();
    expect(states.at(-1)).toBe("playing");
    const started = ctx.createdSources.at(-1)!;
    expect(started.startCalls).toEqual([{ when: ctx.currentTime + 0.05, offset: 1.5 }]);
  });

  it("schedule() ignores a duplicate call for a chunk already in entries", () => {
    engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
    engine.play();
    expect(ctx.createdSources.length).toBe(1);

    // A second schedule() for the same chunk id (e.g. two paths racing to
    // redeliver an already-decoded-but-undelivered chunk) must not push a
    // second source or re-chain the schedule.
    engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
    expect(ctx.createdSources.length).toBe(1);

    engine.schedule({ id: "c2" }, fakeBuffer(3), 0);
    expect(ctx.createdSources.length).toBe(2);
    // c2 chains directly after c1's original (un-duplicated) duration.
    expect(ctx.createdSources[1].startCalls).toEqual([{ when: 0.05 + 2, offset: 0 }]);

    // A genuine re-seek onto the same chunk id clears `entries` first, so
    // the very next schedule() for it is NOT treated as a duplicate.
    engine.seekToChunk("c1", 0.5);
    engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
    expect(ctx.createdSources.length).toBe(3);
  });

  it("setGain() applies to a running context's GainNode, and to a freshly (re)created one", () => {
    engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
    engine.setGain(0.5); // before play() -- ctx doesn't exist yet
    engine.play();
    expect(ctx.createdGains.length).toBe(1);
    expect(ctx.createdGains[0].gain.value).toBe(0.5);

    engine.setGain(0.2); // live update while the context is running
    expect(ctx.createdGains[0].gain.value).toBe(0.2);

    // A destroy()+recreate (doc switch) must carry the last-set gain over
    // to the new context's own GainNode.
    engine.destroy();
    engine.schedule({ id: "c2" }, fakeBuffer(1), 0);
    engine.play();
    expect(ctx.createdGains.length).toBe(2);
    expect(ctx.createdGains[1].gain.value).toBe(0.2);
  });

  describe("output routing", () => {
    // Regression guard: an earlier revision routed the master gain into a
    // `MediaStreamAudioDestinationNode` (for `player/mediaSession.ts` to
    // play through a hidden <audio> element) instead of `ctx.destination`.
    // Firefox grants no media session to a MediaStream-backed element, so
    // that bought nothing and put the app's only audible path through a
    // detour -- see `mediaSession.ts`'s module docstring.
    it("play() connects the master gain straight to ctx.destination", () => {
      engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
      engine.play();
      expect(ctx.createdGains[0].connectedTo).toEqual([ctx.destination]);
    });

    it("a context recreated after destroy() is wired to its own destination", () => {
      engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
      engine.play();
      engine.destroy();

      engine.schedule({ id: "c2" }, fakeBuffer(1), 0);
      engine.play();
      expect(ctx.createdGains[1].connectedTo).toEqual([ctx.destination]);
    });

    it("getMediaStream() is null before the context exists, and stays null on the plain ctx.destination route", () => {
      expect(engine.getMediaStream()).toBeNull();
      engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
      engine.play();
      // No routeThroughMediaStream option was passed -- default false.
      expect(engine.getMediaStream()).toBeNull();
    });

    // M9: Chrome-on-Android suspends the whole AudioContext the instant
    // the screen locks unless real audio flows through a media element --
    // `player/mediaSession.ts`'s `needsMediaStreamRoute()` decides this is
    // needed and `PlayerContext` passes it in as `routeThroughMediaStream`.
    // This is the exact route that earns NO media session on Firefox (see
    // the test above and `mediaSession.ts`'s module docstring) -- the two
    // are mutually exclusive per context, never both at once.
    describe("routeThroughMediaStream: true (M9 -- Chrome-on-Android)", () => {
      it("connects the master gain to a MediaStreamAudioDestinationNode instead of ctx.destination, and getMediaStream() exposes its stream", () => {
        const streamEngine = new AudioEngine({
          ctxFactory: () => ctx as unknown as AudioContext,
          hasMoreAfter: () => false,
          routeThroughMediaStream: true,
        });
        streamEngine.schedule({ id: "c1" }, fakeBuffer(2), 0);
        streamEngine.play();

        expect(ctx.createdMediaStreamDests.length).toBe(1);
        expect(ctx.createdGains[0].connectedTo).toEqual([ctx.createdMediaStreamDests[0]]);
        // NOT also connected to ctx.destination -- a fan-out to both would
        // double-play (audible echo) on any browser where the media
        // element is ALSO genuinely audible.
        expect(ctx.createdGains[0].connectedTo).not.toContain(ctx.destination);
        expect(streamEngine.getMediaStream()).toBe(ctx.createdMediaStreamDests[0].stream);
      });

      it("getMediaStream() reverts to null once the engine is destroyed", () => {
        const streamEngine = new AudioEngine({
          ctxFactory: () => ctx as unknown as AudioContext,
          hasMoreAfter: () => false,
          routeThroughMediaStream: true,
        });
        streamEngine.schedule({ id: "c1" }, fakeBuffer(2), 0);
        streamEngine.play();
        expect(streamEngine.getMediaStream()).not.toBeNull();

        streamEngine.destroy();
        expect(streamEngine.getMediaStream()).toBeNull();
      });

      it("falls back to ctx.destination when the runtime doesn't support createMediaStreamDestination -- never throws", () => {
        ctx.supportsMediaStreamDestination = false;
        const streamEngine = new AudioEngine({
          ctxFactory: () => ctx as unknown as AudioContext,
          hasMoreAfter: () => false,
          routeThroughMediaStream: true,
        });
        expect(() => {
          streamEngine.schedule({ id: "c1" }, fakeBuffer(2), 0);
          streamEngine.play();
        }).not.toThrow();

        expect(ctx.createdMediaStreamDests.length).toBe(0);
        expect(ctx.createdGains[0].connectedTo).toEqual([ctx.destination]);
        expect(streamEngine.getMediaStream()).toBeNull();
      });
    });
  });

  describe("seek generations", () => {
    it("getGeneration() starts at 0 and is bumped by every seekToChunk()", () => {
      expect(engine.getGeneration()).toBe(0);
      engine.seekToChunk("c1", 0);
      expect(engine.getGeneration()).toBe(1);
      engine.seekToChunk("c2", 0);
      expect(engine.getGeneration()).toBe(2);
    });

    it("drops a schedule() call tagged with a stale generation when it doesn't match pendingStart", () => {
      // Reproduces the "switching sections gets stuck, then talks over
      // itself" bug: chunk A's async decode was requested under
      // generation 0 (seekToChunk("cA", ...)), but by the time it's
      // delivered the user has already seeked again to "cB" (generation
      // 1), which is what's actually playing now. cA's late delivery must
      // not chain onto the live schedule.
      const needed: string[] = [];
      engine = new AudioEngine({
        ctxFactory: () => ctx as unknown as AudioContext,
        hasMoreAfter: () => false,
        onNeedChunk: (id) => needed.push(id),
      });
      engine.setListener((s) => states.push(s));

      engine.seekToChunk("cA", 0); // generation -> 1, pendingStart = cA
      const genForA = engine.getGeneration();
      engine.play();

      engine.seekToChunk("cB", 0); // generation -> 2, pendingStart = cB
      engine.schedule({ id: "cB" }, fakeBuffer(2), 0, engine.getGeneration());
      const bSource = ctx.createdSources.at(-1)!;
      expect(bSource.startCalls.length).toBe(1); // cB started normally

      states.length = 0;
      // cA's stale decode finally arrives, tagged with the OLD generation.
      // (cA itself never got a source started -- play() found no matching
      // entry yet and went straight to "buffering" -- so only cB's single
      // source should exist.)
      engine.schedule({ id: "cA" }, fakeBuffer(2), 0, genForA);

      // Nothing new was started for cA, and cB's playback state is
      // undisturbed (no bogus "playing" re-emit from a chain that didn't
      // happen).
      expect(ctx.createdSources.length).toBe(1); // only cB's
      expect(states).toEqual([]);
    });

    it("still accepts a stale-generation delivery when it's exactly the current pendingStart target", () => {
      // A double-seek onto the SAME still-loading chunk (e.g. a double
      // click) must not stall forever: the second seekToChunk() bumps the
      // generation again, but the in-flight fetch from the first seek was
      // already for this exact chunk and is the only thing that will ever
      // arrive for it.
      const needed: string[] = [];
      engine = new AudioEngine({
        ctxFactory: () => ctx as unknown as AudioContext,
        hasMoreAfter: () => false,
        onNeedChunk: (id) => needed.push(id),
      });
      engine.setListener((s) => states.push(s));

      engine.seekToChunk("cA", 0.5); // generation -> 1
      const staleGen = engine.getGeneration();
      engine.play();
      engine.seekToChunk("cA", 0.5); // generation -> 2, same target chunk

      engine.schedule({ id: "cA" }, fakeBuffer(3), 0, staleGen);

      const started = ctx.createdSources.at(-1)!;
      expect(started.startCalls).toEqual([{ when: ctx.currentTime + 0.05, offset: 0.5 }]);
      expect(states.at(-1)).toBe("playing");
    });

    it("a stale delivery that doesn't match pendingStart isn't left polluting entries (no duplicate-guard starvation)", () => {
      // Without dropping the stale delivery *before* pushing into
      // `entries`, chunk A would sit there inertly, and a later legitimate
      // re-delivery of A (e.g. re-seeking back to it) would be silently
      // swallowed by schedule()'s duplicate guard.
      engine.seekToChunk("cA", 0); // generation -> 1
      const staleGen = engine.getGeneration();
      engine.play();
      engine.seekToChunk("cB", 0); // generation -> 2
      engine.schedule({ id: "cB" }, fakeBuffer(1), 0, engine.getGeneration());

      engine.schedule({ id: "cA" }, fakeBuffer(1), 0, staleGen); // dropped, stale
      engine.seekToChunk("cA", 0); // re-seek back onto cA, generation -> 3
      engine.schedule({ id: "cA" }, fakeBuffer(1), 0, engine.getGeneration());

      const started = ctx.createdSources.at(-1)!;
      expect(started.startCalls).toEqual([{ when: ctx.currentTime + 0.05, offset: 0 }]);
      expect(states.at(-1)).toBe("playing");
    });

    it("a schedule() call with no generation argument is never treated as stale (back-compat)", () => {
      engine.seekToChunk("cA", 0);
      engine.play();
      engine.seekToChunk("cB", 0);
      // Omitted generation param -- must still chain normally onto the
      // live schedule once it matches pendingStart.
      engine.schedule({ id: "cB" }, fakeBuffer(1), 0);
      expect(states.at(-1)).toBe("playing");
    });
  });

  it("play() while already actively playing (no pendingStart) is a no-op -- doesn't rebuild the whole schedule from entries[0] over the running sources", () => {
    // Reproduces the "audio plays over itself" bug: a redundant OS
    // media-session "play" action (or any other caller) firing while
    // playback is already steady-state used to be treated as a cold start
    // -- `pendingStart` was null (already playing), so `play()` fell into
    // the "no pendingStart -> start from entries[0]" branch and replayed
    // the ENTIRE document from the very first scheduled chunk while the
    // currently-running sources kept playing untouched (never stopped).
    engine.schedule({ id: "c1" }, fakeBuffer(2), 0);
    engine.schedule({ id: "c2" }, fakeBuffer(3), 0);
    engine.schedule({ id: "c3" }, fakeBuffer(1), 0);
    engine.play(); // starts c1/c2/c3 chained from t=0.05
    expect(ctx.createdSources).toHaveLength(3);
    const originalSources = [...ctx.createdSources];

    ctx.advance(0.05 + 2 + 1.5); // now partway into c2, well past c1

    // A redundant play() call while already playing steady-state.
    engine.play();

    // No new sources should have been created, and none of the original
    // ones stopped -- play() must be a no-op here.
    expect(ctx.createdSources).toHaveLength(3);
    expect(ctx.createdSources).toEqual(originalSources);
    for (const s of ctx.createdSources) expect(s.stopped).toBe(false);
    // Position must be unaffected -- still tracking c2, not rewound to c1.
    expect(engine.currentPosition()?.chunkId).toBe("c2");
  });

  describe("buffering underruns", () => {
    /** Real Web Audio semantics: a source whose `when` is already behind
     * `ctx.currentTime` starts as soon as possible and plays in full, so
     * it finishes `currentTime - when` later than the schedule assumed. */
    const realEnd = (src: FakeSourceNode, scheduledAtNow: number, duration: number) =>
      Math.max(src.startCalls[0].when, scheduledAtNow) + duration;

    it("re-anchors to the clock after a stall instead of chaining onto a start that has already gone by", () => {
      engine = new AudioEngine({
        ctxFactory: () => ctx as unknown as AudioContext,
        hasMoreAfter: () => true,
      });
      engine.schedule({ id: "c1" }, fakeBuffer(10), 0);
      engine.play();
      expect(ctx.createdSources[0].startCalls).toEqual([{ when: 0.05, offset: 0 }]);

      // c1 runs out and the next chunk takes 8s to arrive (slow synthesis).
      ctx.advance(10.05);
      ctx.createdSources[0].fireEnded();
      expect(engine.getState()).toBe("buffering");
      ctx.advance(8);

      engine.schedule({ id: "c2" }, fakeBuffer(10), 0);
      // c2 must be scheduled from *now*, not from the 10.05 the schedule
      // cursor was still sitting on.
      expect(ctx.createdSources[1].startCalls[0].when).toBeCloseTo(18.1, 6);
      const c2End = realEnd(ctx.createdSources[1], 18.05, 10);

      // The chunk after it arrives promptly -- it must land after c2 is
      // really done, not 8s on top of it.
      ctx.advance(1);
      engine.schedule({ id: "c3" }, fakeBuffer(10), 0);
      expect(ctx.createdSources[2].startCalls[0].when).toBeGreaterThanOrEqual(c2End);
    });

    it("keeps the timeline (and so currentPosition) honest about a late-started chunk", () => {
      engine = new AudioEngine({
        ctxFactory: () => ctx as unknown as AudioContext,
        hasMoreAfter: () => true,
      });
      engine.schedule({ id: "c1" }, fakeBuffer(4), 0);
      engine.play();
      ctx.advance(4.05);
      ctx.createdSources[0].fireEnded();
      ctx.advance(6); // stall

      engine.schedule({ id: "c2" }, fakeBuffer(4), 0);
      ctx.advance(1.05); // 1s into c2's real audio
      expect(engine.currentPosition()).toEqual({ chunkId: "c2", offsetS: 1 });
    });

    it("still applies gap_before_ms normally when the schedule is keeping up", () => {
      engine.schedule({ id: "c1" }, fakeBuffer(10), 0);
      engine.play();
      engine.schedule({ id: "c2" }, fakeBuffer(10), 400);
      expect(ctx.createdSources[1].startCalls[0].when).toBeCloseTo(0.05 + 10 + 0.4, 6);
    });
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
