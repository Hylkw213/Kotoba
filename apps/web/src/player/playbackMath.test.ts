import { describe, expect, it } from "vitest";
import { mediaPositionStateFor, walkSeekOffset, wholeDocumentPositionState } from "./playbackMath";

describe("walkSeekOffset (+/-N second seek, e.g. Media Session seekbackward/seekforward)", () => {
  // Purely illustrative durations -- `walkSeekOffset` has no opinion on
  // what unit/rate its inputs are in, it just walks chunk boundaries by
  // subtracting whatever `durationS` reports. (Pre-M10.3 the real caller's
  // durations were client-stretched seconds; as of M10.3 they're plain
  // media-time seconds -- see the module docstring. Either way, this
  // function's own contract is unchanged.)
  const DURATIONS: Record<string, number> = {
    c0: 20 / 3, // 6.666...
    c1: 20 / 3,
    c2: 20 / 3,
    c3: 20 / 3,
  };
  const ordered = ["c0", "c1", "c2", "c3"];
  const durationS = (id: string) => DURATIONS[id];

  it("a forward seek that stays within the current chunk", () => {
    const r = walkSeekOffset(ordered, durationS, "c0", 1, 2);
    expect(r).toEqual({ chunkId: "c0", offsetS: 3 });
  });

  it("a forward seek that crosses into the next chunk, using the real duration to find the boundary", () => {
    // +8s from offset 2 in a 6.666...s chunk must cross into the next one
    // (2 + 8 far exceeds 6.666...) -- proves the walk uses the ACTUAL
    // duration, not some other assumption.
    const r = walkSeekOffset(ordered, durationS, "c0", 2, 8);
    expect(r?.chunkId).toBe("c1");
    expect(r?.offsetS).toBeCloseTo(2 + 8 - 20 / 3, 5);
  });

  it("a backward seek that crosses a chunk boundary, using the duration of the chunk walked into", () => {
    const r = walkSeekOffset(ordered, durationS, "c1", 1, -3);
    // -3 from offset 1 in c1 needs 2 more seconds from the end of c0
    // (duration 6.666...s): lands at 6.666... - 2 = 4.666...s.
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
    const partial = (id: string) => (id === "c1" ? undefined : DURATIONS[id]);
    const r = walkSeekOffset(ordered, partial, "c0", 2, 8);
    expect(r?.chunkId).toBe("c1");
    expect(r?.offsetS).toBeCloseTo(2 + 8 - 20 / 3, 5);
  });

  it("never even attempts to cross out of the CURRENT chunk when ITS OWN duration is unknown", () => {
    const partial = (id: string) => (id === "c0" ? undefined : DURATIONS[id]);
    const r = walkSeekOffset(ordered, partial, "c0", 2, 8);
    expect(r).toEqual({ chunkId: "c0", offsetS: 10 }); // 2 + 8, uncapped -- caller's problem, not a wrong-chunk guess
  });

  it("returns null when the starting chunk isn't in the ordered list", () => {
    expect(walkSeekOffset(ordered, durationS, "missing", 0, 5)).toBeNull();
  });
});

describe("mediaPositionStateFor (Media Session position state)", () => {
  it("passes the real playbackRate through (M10.3: nothing is stretched client-side anymore)", () => {
    const state = mediaPositionStateFor(20 / 3, 2, 1.5);
    expect(state).toEqual({ duration: 20 / 3, position: 2, playbackRate: 1.5 });
  });

  it("falls back to 1x for a non-finite or non-positive rate", () => {
    expect(mediaPositionStateFor(10, 2, 0)).toEqual({ duration: 10, position: 2, playbackRate: 1 });
    expect(mediaPositionStateFor(10, 2, NaN)).toEqual({ duration: 10, position: 2, playbackRate: 1 });
    expect(mediaPositionStateFor(10, 2, -1)).toEqual({ duration: 10, position: 2, playbackRate: 1 });
  });

  it("returns null (not a 0/garbage duration) when the chunk's real duration isn't known yet", () => {
    expect(mediaPositionStateFor(undefined, 2, 1)).toBeNull();
    expect(mediaPositionStateFor(0, 2, 1)).toBeNull();
    expect(mediaPositionStateFor(-1, 2, 1)).toBeNull();
  });
});

describe("wholeDocumentPositionState (M9: whole-document duration/position for Media Session)", () => {
  it("sums real per-chunk durations for the elapsed prefix, current-chunk offset, and total", () => {
    const durations = [10, 10, 10, 10];
    const r = wholeDocumentPositionState(durations, 1, 3, 1);
    // 1 full chunk (10s) elapsed before chunk index 1, plus 3s into it.
    expect(r).toEqual({ durationS: 40, positionS: 13 });
  });

  it("divides both duration and position by speed -- offsetS is base-speed (media time) too, as of M10.3", () => {
    const durations = [10, 10, 10, 10];
    const r = wholeDocumentPositionState(durations, 1, 3, 2);
    // Base-speed elapsed prefix (10s) + base-speed 3s offset into the
    // current chunk = 13s of base audio, / 2x = 6.5s wall-clock. Total 40s
    // of base audio becomes 20s wall-clock at 2x. (Pre-M10.3 `offsetS` was
    // already wall-clock and added AFTER dividing the prefix -- that
    // assumption no longer holds now that nothing is stretched
    // client-side; see the module docstring.)
    expect(r).toEqual({ durationS: 20, positionS: 6.5 });
  });

  it("fills unknown (null) chunks with the average of the known ones, both for the total and the elapsed prefix", () => {
    const r = wholeDocumentPositionState([10, null, 10], 2, 1, 1);
    // Unknown chunk (index 1) estimated at the known average (10s), so
    // total = 10+10+10 = 30 and the elapsed prefix (chunks 0-1) = 10+10 = 20.
    expect(r).toEqual({ durationS: 30, positionS: 21 });
  });

  it("returns null (not a guessed number) when NO chunk duration is known yet", () => {
    expect(wholeDocumentPositionState([null, null], 0, 0, 1)).toBeNull();
  });

  it("returns null when durations are missing/empty entirely", () => {
    expect(wholeDocumentPositionState(null, 0, 0, 1)).toBeNull();
    expect(wholeDocumentPositionState(undefined, 0, 0, 1)).toBeNull();
    expect(wholeDocumentPositionState([], 0, 0, 1)).toBeNull();
  });

  it("returns null for a chunk index outside the durations array, rather than guessing", () => {
    expect(wholeDocumentPositionState([10], 5, 0, 1)).toBeNull();
    expect(wholeDocumentPositionState([10], -1, 0, 1)).toBeNull();
  });

  it("clamps an over-large offset to the current chunk's own (base/media-time) duration", () => {
    const r = wholeDocumentPositionState([5], 0, 100, 1);
    expect(r).toEqual({ durationS: 5, positionS: 5 });
  });

  it("clamps a negative offset to 0 rather than reporting a position before the chunk started", () => {
    const r = wholeDocumentPositionState([10], 0, -5, 1);
    expect(r).toEqual({ durationS: 10, positionS: 0 });
  });

  it("treats a non-finite or non-positive speed as 1x, same tolerance as the rest of this module", () => {
    const r = wholeDocumentPositionState([10], 0, 2, 0);
    expect(r).toEqual({ durationS: 10, positionS: 2 });
    expect(wholeDocumentPositionState([10], 0, 2, NaN)).toEqual({ durationS: 10, positionS: 2 });
  });

  it("clamps the offset against the chunk's BASE duration at 2x, not a wall-clock one (M10.3)", () => {
    // Single chunk, 10s of base audio. An offset of 9 is well within the
    // base duration (10), so at 2x it must NOT be clamped at all -- it
    // simply becomes 4.5s of wall-clock position (9 / 2).
    const notClamped = wholeDocumentPositionState([10], 0, 9, 2);
    expect(notClamped).toEqual({ durationS: 5, positionS: 4.5 });

    // An offset of 15 DOES exceed the 10s base duration, so it clamps to
    // 10 (the whole chunk) -- 10 / 2 = 5s wall-clock, which is also the
    // document's total, since this is its only chunk.
    const clamped = wholeDocumentPositionState([10], 0, 15, 2);
    expect(clamped).toEqual({ durationS: 5, positionS: 5 });
  });
});
