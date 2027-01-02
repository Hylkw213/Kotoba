import { describe, expect, it } from "vitest";
import { aheadSeconds, chunkRunsToFractions, indicesToRuns } from "./bufferLayers";
import { chunkIndexAtFraction } from "./PlayerBar";

describe("indicesToRuns", () => {
  it("merges contiguous indices and keeps gaps", () => {
    expect(indicesToRuns([5, 0, 1, 2, 7, 6], 10)).toEqual([[0, 2], [5, 7]]);
  });
  it("returns nothing for empty input", () => {
    expect(indicesToRuns([], 10)).toEqual([]);
    expect(indicesToRuns([1], 0)).toEqual([]);
  });
  it("ignores out-of-range indices", () => {
    expect(indicesToRuns([-1, 3, 99], 5)).toEqual([[3, 3]]);
  });
  it("bridges a skipped chunk between two covered neighbours", () => {
    const skipped = [false, true, false, false];
    expect(indicesToRuns([0, 2, 3], 4, skipped)).toEqual([[0, 3]]);
  });
  it("does not bridge a skipped chunk when only one side is covered", () => {
    const skipped = [false, true, false];
    expect(indicesToRuns([0], 3, skipped)).toEqual([[0, 0]]);
  });
  it("leading/trailing skipped chunks follow their only neighbour", () => {
    const skipped = [true, true, false, false, true];
    expect(indicesToRuns([2, 3], 5, skipped)).toEqual([[0, 4]]);
    expect(indicesToRuns([], 5, skipped)).toEqual([]);
  });
  it("bridges across a multi-chunk skipped stretch", () => {
    const skipped = [false, true, true, false];
    expect(indicesToRuns([0, 3], 4, skipped)).toEqual([[0, 3]]);
  });
});

describe("chunkRunsToFractions", () => {
  it("returns [] for empty input", () => {
    expect(chunkRunsToFractions([], 5)).toEqual([]);
    expect(chunkRunsToFractions([[0, 1]], 0)).toEqual([]);
  });
  it("uses equal weights with no durations", () => {
    expect(chunkRunsToFractions([[0, 1], [3, 3]], 4)).toEqual([[0, 0.5], [0.75, 1]]);
  });
  it("weights by known durations, unknown get the average", () => {
    // weights 2, 6, (avg 4 for unknown) => total 12
    const f = chunkRunsToFractions([[1, 1], [2, 2]], 3, [2, 6, null]);
    expect(f[0][0]).toBeCloseTo(2 / 12);
    expect(f[0][1]).toBeCloseTo(8 / 12);
    expect(f[1]).toEqual([8 / 12, 1]);
  });
  it("is consistent with chunkIndexAtFraction", () => {
    const durations = [1, 5, null, 2, 8, null];
    const [[a, b]] = chunkRunsToFractions([[3, 4]], 6, durations);
    expect(chunkIndexAtFraction(a + 1e-9, 6, durations)).toBe(3);
    expect(chunkIndexAtFraction(b - 1e-9, 6, durations)).toBe(4);
    expect(chunkIndexAtFraction(b + 1e-9, 6, durations)).toBe(5);
    expect(chunkIndexAtFraction(a - 1e-9, 6, durations)).toBe(2);
  });
});

describe("parts that aren't read", () => {
  it("take no room, and the far end is the last part that is read", () => {
    const durations = [0, 10, 10, 0, 0];
    expect(chunkRunsToFractions([[1, 1]], 5, durations)).toEqual([[0, 0.5]]);
    expect(chunkIndexAtFraction(0, 5, durations)).toBe(1);
    expect(chunkIndexAtFraction(0.6, 5, durations)).toBe(2);
    expect(chunkIndexAtFraction(1, 5, durations)).toBe(2);
    expect(chunkIndexAtFraction(1, 2, [0, 0])).toBe(0);
  });
});

describe("aheadSeconds", () => {
  const d = [2, 3, 4, null, 5];
  it("sums the contiguous known run from the playhead minus the offset", () => {
    expect(aheadSeconds([[0, 4]], 1, d, 1)).toBe(6); // 3+4 then stops at null, minus 1
  });
  it("is 0 when the playhead chunk is not covered", () => {
    expect(aheadSeconds([[2, 4]], 0, d)).toBe(0);
    expect(aheadSeconds([], 0, d)).toBe(0);
    expect(aheadSeconds([[0, 4]], -1, d)).toBe(0);
  });
});
