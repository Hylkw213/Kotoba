import { describe, expect, it } from "vitest";
import { mediaPositionStateFor, rescaleSeekOffsetS, walkSeekOffset } from "./playbackMath";

describe("rescaleSeekOffsetS (M8.3: speed-only settings change resumes in place)", () => {
  it("scales an offset from the old rate's stretched-time units to the new rate's", () => {
    // 4s into a chunk at 1.0x is the same point in the original audio as
    // 4 * (1.0 / 1.5) = 2.666...s into that chunk once it's re-stretched
    // to 1.5x (faster playback -> the same underlying audio passes in
    // less wall-clock time).
    expect(rescaleSeekOffsetS(4, 1.0, 1.5)).toBeCloseTo(2.6666667, 5);
  });

  it("going from a faster to a slower rate scales the offset UP", () => {
    // 3s into a chunk already stretched to 2.0x corresponds to 6s once
    // re-stretched back down to 1.0x.
    expect(rescaleSeekOffsetS(3, 2.0, 1.0)).toBeCloseTo(6, 5);
  });

  it("same rate is a no-op", () => {
    expect(rescaleSeekOffsetS(5, 1.5, 1.5)).toBe(5);
  });

  it("degrades to 0 (chunk start) for a non-finite or non-positive rate, rather than propagating garbage", () => {
    expect(rescaleSeekOffsetS(5, 0, 1.5)).toBe(0);
    expect(rescaleSeekOffsetS(5, 1.5, 0)).toBe(0);
    expect(rescaleSeekOffsetS(5, NaN, 1.5)).toBe(0);
    expect(rescaleSeekOffsetS(5, 1.5, Infinity)).toBe(0);
  });
});

describe("walkSeekOffset (+/-N second seek, e.g. Media Session seekbackward/seekforward)", () => {
  // Durations deliberately chosen to be the STRETCHED (post-1.5x) values a
  // real doc would have after M8's Prefetcher scaling -- 10s of original
  // audio per chunk becomes 6.666...s at 1.5x.
  const STRETCHED_DURATIONS: Record<string, number> = {
    c0: 20 / 3, // 6.666...
    c1: 20 / 3,
    c2: 20 / 3,
    c3: 20 / 3,
  };
  const ordered = ["c0", "c1", "c2", "c3"];
  const durationS = (id: string) => STRETCHED_DURATIONS[id];

  it("a forward seek that stays within the current (stretched-duration) chunk", () => {
    const r = walkSeekOffset(ordered, durationS, "c0", 1, 2);
    expect(r).toEqual({ chunkId: "c0", offsetS: 3 });
  });

  it("a forward seek that crosses into the next chunk, using the STRETCHED duration to find the boundary", () => {
    // At 1.0x this +8s from offset 2 in c0 (duration 10s at 1.0x) would
    // stay inside c0 (2 + 8 = 10, right at the edge). At 1.5x, c0's real
    // duration is only 6.666...s, so the same +8s must cross into c1 --
    // proves the walk is using the ACTUAL (stretched) duration, not a
    // stale 1.0x assumption.
    const r = walkSeekOffset(ordered, durationS, "c0", 2, 8);
    expect(r?.chunkId).toBe("c1");
    expect(r?.offsetS).toBeCloseTo(2 + 8 - 20 / 3, 5);
  });

  it("a backward seek that crosses a chunk boundary, using the STRETCHED duration of the chunk walked into", () => {
    const r = walkSeekOffset(ordered, durationS, "c1", 1, -3);
    // -3 from offset 1 in c1 needs 2 more seconds from the end of c0
    // (stretched duration 6.666...s): lands at 6.666... - 2 = 4.666...s.
    expect(r?.chunkId).toBe("c0");
    expect(r?.offsetS).toBeCloseTo(20 / 3 - 2, 5);
  });

  it("clamps to 0 at the very start of the document", () => {
    const r = walkSeekOffset(ordered, durationS, "c0", 1, -10);
    expect(r).toEqual({ chunkId: "c0", offsetS: 0 });
  });

  it("crosses into a chunk using known durations, but never chains PAST one whose duration is unknown", () => {
    // c0's duration is known, so the walk correctly crosses out of it; c1's
    // duration is unknown, so the walk stops there (landing inside c1)
    // rather than guessing whether it should also cross into c2/c3.
    const partial = (id: string) => (id === "c1" ? undefined : STRETCHED_DURATIONS[id]);
    const r = walkSeekOffset(ordered, partial, "c0", 2, 8);
    expect(r?.chunkId).toBe("c1");
    expect(r?.offsetS).toBeCloseTo(2 + 8 - 20 / 3, 5);
  });

  it("never even attempts to cross out of the CURRENT chunk when ITS OWN duration is unknown", () => {
    const partial = (id: string) => (id === "c0" ? undefined : STRETCHED_DURATIONS[id]);
    const r = walkSeekOffset(ordered, partial, "c0", 2, 8);
    expect(r).toEqual({ chunkId: "c0", offsetS: 10 }); // 2 + 8, uncapped -- caller's problem, not a wrong-chunk guess
  });

  it("returns null when the starting chunk isn't in the ordered list", () => {
    expect(walkSeekOffset(ordered, durationS, "missing", 0, 5)).toBeNull();
  });
});

describe("mediaPositionStateFor (Media Session position state)", () => {
  it("always reports playbackRate 1, regardless of the document's configured speed -- the audio is already stretched", () => {
    const state = mediaPositionStateFor(20 / 3, 2);
    expect(state).toEqual({ duration: 20 / 3, position: 2, playbackRate: 1 });
  });

  it("returns null (not a 0/garbage duration) when the chunk's real duration isn't known yet", () => {
    expect(mediaPositionStateFor(undefined, 2)).toBeNull();
    expect(mediaPositionStateFor(0, 2)).toBeNull();
    expect(mediaPositionStateFor(-1, 2)).toBeNull();
  });
});
