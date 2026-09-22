import { describe, expect, it } from "vitest";
import {
  findEntryIndexAtTime,
  inChunkOffset,
  isBuffered,
  planEviction,
  seekTargetTimeS,
  segmentEnd,
  type TimelineEntry,
} from "./mediaTimeline";

/** Three chunks appended back to back, matching how `MediaElementEngine`
 * builds `entries` under 'sequence' mode: always contiguous, no gap
 * between one chunk's end and the next's start (see the module
 * docstring's "gap_before_ms" note -- there's no gap concept here at
 * all). Segment spans: c1 [0,2), c2 [2,5), c3 [5,6). */
function threeChunks(): TimelineEntry[] {
  return [
    { chunkId: "c1", ctxStart: 0, duration: 2 },
    { chunkId: "c2", ctxStart: 2, duration: 3 },
    { chunkId: "c3", ctxStart: 5, duration: 1 },
  ];
}

describe("segmentEnd", () => {
  it("is ctxStart + duration", () => {
    const e: TimelineEntry = { chunkId: "c2", ctxStart: 2, duration: 3 };
    expect(segmentEnd(e)).toBeCloseTo(5);
  });
});

describe("findEntryIndexAtTime", () => {
  it("finds the chunk containing a time inside it", () => {
    const entries = threeChunks();
    expect(findEntryIndexAtTime(entries, 0.5)).toBe(0);
    expect(findEntryIndexAtTime(entries, 3.0)).toBe(1);
    expect(findEntryIndexAtTime(entries, 5.5)).toBe(2);
  });

  it("round-trips across a chunk boundary", () => {
    const entries = threeChunks();
    // Exactly at c1's segmentEnd / c2's ctxStart (2.0): the boundary
    // belongs to whichever entry's own [start,end) contains it -- c1's
    // window is [0,2) (exclusive end), c2's is [2,5) (inclusive start),
    // so 2.0 lands in c2.
    expect(findEntryIndexAtTime(entries, 2.0)).toBe(1);
    // Clearly below the boundary (well outside the start-side epsilon
    // tolerance) is still c1.
    expect(findEntryIndexAtTime(entries, 1.9999)).toBe(0);
  });

  it("returns -1 before the first entry, after the last, and for an empty list", () => {
    const entries = threeChunks();
    expect(findEntryIndexAtTime(entries, -1)).toBe(-1);
    expect(findEntryIndexAtTime(entries, 100)).toBe(-1);
    expect(findEntryIndexAtTime([], 0)).toBe(-1);
  });
});

describe("inChunkOffset / seekTargetTimeS round trip", () => {
  it("round-trips offset -> position -> offset within a chunk", () => {
    const entry = threeChunks()[1]; // c2: ctxStart 2, duration 3
    const offsetS = 1.25;
    const t = seekTargetTimeS(entry, offsetS);
    expect(t).toBeCloseTo(entry.ctxStart + offsetS);
    expect(inChunkOffset(entry, t)).toBeCloseTo(offsetS);
  });

  it("clamps to 0 for a time at or a hair before ctxStart, not negative", () => {
    const entry = threeChunks()[1]; // ctxStart 2
    expect(inChunkOffset(entry, entry.ctxStart)).toBe(0);
    expect(inChunkOffset(entry, entry.ctxStart - 1e-9)).toBe(0);
  });

  it("seekTargetTimeS clamps a negative offset to ctxStart itself", () => {
    const entry = threeChunks()[1];
    expect(seekTargetTimeS(entry, -5)).toBe(entry.ctxStart);
    expect(seekTargetTimeS(entry, 0)).toBe(entry.ctxStart);
  });
});

describe("planEviction", () => {
  it("evicts nothing when the playhead hasn't advanced far enough behind the window", () => {
    const entries = threeChunks(); // segments end at 2, 5, 6
    expect(planEviction(entries, 5.5, 60)).toBeNull();
  });

  it("evicts a single chunk once it's fully behind the retention window", () => {
    const entries = threeChunks();
    // playhead at 10 with a 7s window -> cutoff 3. c1 ends at 2 (<=3,
    // evict), c2 ends at 5 (>3, keep).
    const plan = planEviction(entries, 10, 7);
    expect(plan).toEqual({ dropCount: 1, removeEndS: 2 });
  });

  it("evicts multiple leading chunks in one plan", () => {
    const entries = threeChunks();
    // playhead at 100, huge cutoff -- everything is eligible.
    const plan = planEviction(entries, 100, 1);
    expect(plan).toEqual({ dropCount: 3, removeEndS: 6 });
  });

  it("never evicts the entry actually containing the playhead, however small behindWindowS is", () => {
    const entries = threeChunks();
    // playhead at 3.0 (inside c2, which spans [2,5)) with a 0s window --
    // c1 (ends at 2, <= cutoff 3.0) is eligible, but c2 (contains the
    // playhead) must never be, regardless of window size.
    const plan = planEviction(entries, 3.0, 0);
    expect(plan).toEqual({ dropCount: 1, removeEndS: 2 });
  });

  it("returns null for a negative or non-finite window rather than evicting everything", () => {
    const entries = threeChunks();
    expect(planEviction(entries, 100, -1)).toBeNull();
    expect(planEviction(entries, 100, NaN)).toBeNull();
    expect(planEviction(entries, 100, Infinity)).toBeNull();
  });

  it("returns null for an empty entries list", () => {
    expect(planEviction([], 100, 0)).toBeNull();
  });
});

describe("isBuffered", () => {
  it("reflects whether a chunk currently has a live entry", () => {
    const entries = threeChunks();
    expect(isBuffered(entries, "c2")).toBe(true);
    expect(isBuffered(entries, "c99")).toBe(false);
    expect(isBuffered([], "c1")).toBe(false);
  });
});
