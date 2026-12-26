import { describe, expect, it } from "vitest";
import { chunkIndexAtFraction, computeClock } from "./PlayerBar";

describe("computeClock", () => {
  const WORDS_PER_MINUTE = 155;
  const totalWords = 20000;
  const oneXTotalS = (totalWords / WORDS_PER_MINUTE) * 60;

  it("returns the 1x-speed duration at speed 1 with no durations provided", () => {
    const { totalEstimateS } = computeClock(totalWords, 1, -1, 10);
    expect(totalEstimateS).toBeCloseTo(oneXTotalS, 5);
  });

  it("halves the estimate at speed 2 with no durations provided", () => {
    const { totalEstimateS } = computeClock(totalWords, 2, -1, 10);
    expect(totalEstimateS).toBeCloseTo(oneXTotalS / 2, 5);
  });

  it("divides the estimate by 3 at speed 3 with no durations provided", () => {
    const { totalEstimateS } = computeClock(totalWords, 3, -1, 10);
    expect(totalEstimateS).toBeCloseTo(oneXTotalS / 3, 5);
  });

  it("scales elapsed time by speed too, not just the total", () => {
    // Halfway through (chunk 5 of 10) at 1x vs 2x.
    const at1x = computeClock(totalWords, 1, 5, 10);
    const at2x = computeClock(totalWords, 2, 5, 10);
    expect(at1x.elapsedEstimateS).toBeCloseTo(oneXTotalS / 2, 5);
    expect(at2x.elapsedEstimateS).toBeCloseTo(oneXTotalS / 4, 5);
  });

  it("returns zero for both figures when totalWords is zero, regardless of speed", () => {
    const result1 = computeClock(0, 1, 5, 10);
    const result2 = computeClock(0, 2, 5, 10);
    expect(result1.elapsedEstimateS).toBe(0);
    expect(result1.totalEstimateS).toBe(0);
    expect(result2.elapsedEstimateS).toBe(0);
    expect(result2.totalEstimateS).toBe(0);
  });

  it("treats a chunkIndex of -1 (nothing playing yet) as zero elapsed progress", () => {
    const { elapsedEstimateS, totalEstimateS } = computeClock(totalWords, 1, -1, 10);
    expect(elapsedEstimateS).toBe(0);
    expect(totalEstimateS).toBeCloseTo(oneXTotalS, 5);
  });

  it("gives zero elapsed, not NaN, for chunkIndex -1 once durations are known (#287)", () => {
    const clock = computeClock(totalWords, 1, -1, 3, 0, [10, null, 20]);
    expect(clock.elapsedEstimateS).toBe(0);
    expect(Number.isFinite(clock.totalEstimateS)).toBe(true);
    expect(clock.hasUnknownDurations).toBe(true);
  });

  it("falls back to speed 1 for a falsy/invalid speed (0 or NaN)", () => {
    expect(computeClock(totalWords, 0, -1, 10).totalEstimateS).toBeCloseTo(oneXTotalS, 5);
    expect(computeClock(totalWords, Number.NaN, -1, 10).totalEstimateS).toBeCloseTo(oneXTotalS, 5);
  });

  it("treats a zero/negative chunkCount as zero elapsed progress rather than dividing by zero", () => {
    const { elapsedEstimateS } = computeClock(totalWords, 1, 3, 0);
    expect(elapsedEstimateS).toBe(0);
    expect(Number.isFinite(elapsedEstimateS)).toBe(true);
  });

  it("adds positionOffsetS to the elapsed estimate", () => {
    const withoutOffset = computeClock(totalWords, 1, 5, 10);
    const offsetS = 10;
    const withOffset = computeClock(totalWords, 1, 5, 10, offsetS);
    expect(withOffset.elapsedEstimateS).toBeCloseTo(
      withoutOffset.elapsedEstimateS + offsetS,
      5,
    );
    expect(withOffset.totalEstimateS).toBe(withoutOffset.totalEstimateS);
  });

  it("never lets elapsed exceed total, even with large positionOffsetS", () => {
    const { elapsedEstimateS, totalEstimateS } = computeClock(totalWords, 1, 9, 10, 1000);
    expect(elapsedEstimateS).toBeLessThanOrEqual(totalEstimateS);
  });

  it("clamps elapsed to total when offset would exceed it", () => {
    const { elapsedEstimateS, totalEstimateS } = computeClock(totalWords, 1, 9, 10, 1000);
    expect(elapsedEstimateS).toBe(totalEstimateS);
  });

  it("applies positionOffsetS at different speeds", () => {
    const at1x = computeClock(totalWords, 1, 5, 10, 10);
    const at2x = computeClock(totalWords, 2, 5, 10, 10);
    // positionOffsetS is base-speed (media-time) as of M10.3, so at 2x the
    // same 10s offset is only 5s of wall-clock time once summed with the
    // (also base-speed) elapsed prefix and divided by speed.
    expect(at1x.elapsedEstimateS).toBeCloseTo(
      (oneXTotalS / 2) + 10,
      5,
    );
    expect(at2x.elapsedEstimateS).toBeCloseTo(
      (oneXTotalS / 4) + 5,
      5,
    );
  });

  it("uses real chunk durations when all durations are known", () => {
    // 10 chunks with real durations: 5, 6, 5, 6, 8, 7, 6, 5, 7, 6 = 61s total
    const durations = [5, 6, 5, 6, 8, 7, 6, 5, 7, 6];

    // At chunk index 4, elapsed should be sum of chunks 0-3 + offset
    const result = computeClock(
      totalWords,
      1,
      4,
      10,
      2, // 2 seconds into chunk 4
      durations,
    );

    // Sum of chunks 0-3: 5 + 6 + 5 + 6 = 22, + 2 offset = 24
    expect(result.elapsedEstimateS).toBeCloseTo(24, 1);
    expect(result.totalEstimateS).toBeCloseTo(61, 1);
    expect(result.hasUnknownDurations).toBe(false);
  });

  it("reports hasUnknownDurations when some chunks are null", () => {
    const durations = [5, 6, null, 6, 8, null, 6, 5, 7, 6];

    const result = computeClock(
      totalWords,
      1,
      4,
      10,
      0,
      durations,
    );

    expect(result.hasUnknownDurations).toBe(true);
  });

  it("uses average of known durations for unknown chunks when >= 20 known", () => {
    // Create 30 chunks with 20 known (average 5s) and 10 unknown
    const durations: (number | null)[] = Array(30).fill(null);
    for (let i = 0; i < 20; i++) {
      durations[i] = 5;
    }

    const result = computeClock(
      20000,
      1,
      25,
      30,
      0,
      durations,
    );

    // Known: 20 * 5 = 100
    // Unknown: 10 * 5 = 50
    // Total: 150
    expect(result.totalEstimateS).toBeCloseTo(150, 0);
  });

  it("uses WPM estimate for unknown chunks when < 20 known", () => {
    const durations: (number | null)[] = [5, 6, null, 6, 8, null, 6, 5, 7, 6];

    const result = computeClock(
      20000,
      1,
      4,
      10,
      0,
      durations,
    );

    // Only 8 known chunks (< 20), so use WPM estimate
    // WPM estimate per chunk = (20000 / 155) * 60 / 10
    const wpmPerChunk = ((20000 / 155) * 60) / 10;

    // Chunks 0-3: 5 + 6 + unknown(wpm) + 6
    const expectedElapsed = 5 + 6 + wpmPerChunk + 6;
    expect(result.elapsedEstimateS).toBeCloseTo(expectedElapsed, 0);
  });

  it("correctly clamps offset to current chunk duration", () => {
    const durations = [5, 6, 3, 6]; // Chunk 2 is only 3s

    const result = computeClock(
      20000,
      1,
      2,
      4,
      5, // offset is 5, but chunk 2 is only 3
      durations,
    );

    // Elapsed = sum of chunks 0-1 + min(5, 3) = 5 + 6 + 3 = 14
    expect(result.elapsedEstimateS).toBeCloseTo(14, 1);
  });

  it("handles speed correctly with real durations", () => {
    const durations = [5, 6, 8, 6]; // Total 25s at 1x

    const at1x = computeClock(20000, 1, 2, 4, 0, durations);
    const at2x = computeClock(20000, 2, 2, 4, 0, durations);

    // At 2x, everything should be half the 1x time
    expect(at2x.totalEstimateS).toBeCloseTo(at1x.totalEstimateS / 2, 1);
    expect(at2x.elapsedEstimateS).toBeCloseTo(at1x.elapsedEstimateS / 2, 1);
  });

  it("correctly handles offset at speed 2 with real durations (M10.3: offset is base-speed, summed before dividing)", () => {
    // Three chunks of 10s each (30s total at 1x, 15s at 2x)
    const durations = [10, 10, 10];

    // At chunk index 1, with a 3s BASE-speed offset (well within chunk 1's
    // own 10s base duration, so not clamped) at speed 2x:
    // Elapsed before chunk 1 (base) = 10s, + 3s offset = 13s base,
    // / 2x = 6.5s wall-clock. Total at 2x = 30 / 2 = 15s.
    const result = computeClock(20000, 2, 1, 3, 3, durations);

    expect(result.elapsedEstimateS).toBeCloseTo(6.5, 1);
    expect(result.totalEstimateS).toBeCloseTo(15, 1);
  });

  it("clamps offset to the chunk's BASE duration at speed 2, not a wall-clock one (M10.3)", () => {
    // Single chunk of 10s base duration.
    const durations = [10];

    // An offset of 9 is within the 10s base duration -- NOT clamped -- so
    // at 2x it's simply 9 / 2 = 4.5s wall-clock.
    const notClamped = computeClock(20000, 2, 0, 1, 9, durations);
    expect(notClamped.elapsedEstimateS).toBeCloseTo(4.5, 1);
    expect(notClamped.totalEstimateS).toBeCloseTo(5, 1);

    // An offset of 15 DOES exceed the 10s base duration -- clamps to 10,
    // i.e. the whole (only) chunk -- 10 / 2 = 5s wall-clock, equal to the
    // document's total.
    const clamped = computeClock(20000, 2, 0, 1, 15, durations);
    expect(clamped.elapsedEstimateS).toBeCloseTo(5, 1);
    expect(clamped.totalEstimateS).toBeCloseTo(5, 1);
  });
});

describe("chunkIndexAtFraction", () => {
  it("returns -1 for an empty document", () => {
    expect(chunkIndexAtFraction(0.5, 0)).toBe(-1);
  });

  it("splits evenly when no durations are known", () => {
    expect(chunkIndexAtFraction(0, 4)).toBe(0);
    expect(chunkIndexAtFraction(0.3, 4)).toBe(1);
    expect(chunkIndexAtFraction(0.6, 4)).toBe(2);
    expect(chunkIndexAtFraction(1, 4)).toBe(3);
  });

  it("weighs chunks by their known durations", () => {
    // 90s, 10s: 50% of the way through is still inside the long first chunk.
    expect(chunkIndexAtFraction(0.5, 2, [90, 10])).toBe(0);
    expect(chunkIndexAtFraction(0.95, 2, [90, 10])).toBe(1);
  });

  it("gives unknown chunks the average known duration", () => {
    // [10, ?, 10] -> the unknown one counts as 10s: thirds.
    expect(chunkIndexAtFraction(0.5, 3, [10, null, 10])).toBe(1);
  });

  it("clamps out-of-range fractions", () => {
    expect(chunkIndexAtFraction(-1, 3)).toBe(0);
    expect(chunkIndexAtFraction(7, 3)).toBe(2);
    expect(chunkIndexAtFraction(Number.NaN, 3)).toBe(0);
  });
});
