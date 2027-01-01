import { describe, expect, it } from "vitest";
import { chunkIndexAtFraction, computeClock } from "./PlayerBar";

describe("computeClock", () => {
  const WORDS_PER_MINUTE = 155;
  const totalWords = 20000;
  const oneXTotalS = (totalWords / WORDS_PER_MINUTE) * 60;

  it("returns the normal-speed duration with no durations provided", () => {
    const { totalEstimateS } = computeClock(totalWords, -1, 10);
    expect(totalEstimateS).toBeCloseTo(oneXTotalS, 5);
  });

  it("returns zero for both figures when totalWords is zero", () => {
    const { elapsedEstimateS, totalEstimateS } = computeClock(0, 5, 10);
    expect(elapsedEstimateS).toBe(0);
    expect(totalEstimateS).toBe(0);
  });

  it("treats a chunkIndex of -1 (nothing playing yet) as zero elapsed progress", () => {
    const { elapsedEstimateS, totalEstimateS } = computeClock(totalWords, -1, 10);
    expect(elapsedEstimateS).toBe(0);
    expect(totalEstimateS).toBeCloseTo(oneXTotalS, 5);
  });

  it("gives zero elapsed, not NaN, for chunkIndex -1 once durations are known (#287)", () => {
    const clock = computeClock(totalWords, -1, 3, 0, [10, null, 20]);
    expect(clock.elapsedEstimateS).toBe(0);
    expect(Number.isFinite(clock.totalEstimateS)).toBe(true);
    expect(clock.hasUnknownDurations).toBe(true);
  });

  it("treats a zero/negative chunkCount as zero elapsed progress rather than dividing by zero", () => {
    const { elapsedEstimateS } = computeClock(totalWords, 3, 0);
    expect(elapsedEstimateS).toBe(0);
    expect(Number.isFinite(elapsedEstimateS)).toBe(true);
  });

  it("adds positionOffsetS to the elapsed estimate", () => {
    const withoutOffset = computeClock(totalWords, 5, 10);
    const offsetS = 10;
    const withOffset = computeClock(totalWords, 5, 10, offsetS);
    expect(withOffset.elapsedEstimateS).toBeCloseTo(
      withoutOffset.elapsedEstimateS + offsetS,
      5,
    );
    expect(withOffset.totalEstimateS).toBe(withoutOffset.totalEstimateS);
  });

  it("never lets elapsed exceed total, even with large positionOffsetS", () => {
    const { elapsedEstimateS, totalEstimateS } = computeClock(totalWords, 9, 10, 1000);
    expect(elapsedEstimateS).toBeLessThanOrEqual(totalEstimateS);
  });

  it("clamps elapsed to total when offset would exceed it", () => {
    const { elapsedEstimateS, totalEstimateS } = computeClock(totalWords, 9, 10, 1000);
    expect(elapsedEstimateS).toBe(totalEstimateS);
  });

  it("uses real chunk durations when all durations are known", () => {
    // 10 chunks with real durations: 5, 6, 5, 6, 8, 7, 6, 5, 7, 6 = 61s total
    const durations = [5, 6, 5, 6, 8, 7, 6, 5, 7, 6];

    // At chunk index 4, elapsed should be sum of chunks 0-3 + offset
    const result = computeClock(
      totalWords,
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
      2,
      4,
      5, // offset is 5, but chunk 2 is only 3
      durations,
    );

    // Elapsed = sum of chunks 0-1 + min(5, 3) = 5 + 6 + 3 = 14
    expect(result.elapsedEstimateS).toBeCloseTo(14, 1);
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
