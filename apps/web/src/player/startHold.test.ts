import { describe, expect, it } from "vitest";
import { startHoldS } from "./startHold";

const todo = (audioS: number) => ({ audioS, ready: false });
const done = (audioS: number) => ({ audioS, ready: true });

describe("startHoldS", () => {
  it("waits when a short heading is followed by a long paragraph", () => {
    // 18 s of audio takes 18 / (2.5 * 0.85) = 8.5 s to make, the heading lasts 2.
    const hold = startHoldS(2, [todo(18), todo(18)], 1, 2.5);
    expect(hold).toBeGreaterThan(6);
    expect(hold).toBeLessThan(7.5);
  });

  it("doesn't wait when the first part outlasts the making of the next", () => {
    expect(startHoldS(18, [todo(18), todo(18), todo(18), todo(18)], 1, 2.5)).toBe(0);
  });

  it("looks past the next part", () => {
    expect(startHoldS(4, [todo(3), todo(3), todo(20)], 1, 2.5)).toBeGreaterThan(0);
  });

  it("counts finished parts as listening time, not as work", () => {
    expect(startHoldS(2, [done(18), todo(18)], 1, 2.5)).toBe(0);
  });

  it("takes the playback speed into account", () => {
    expect(startHoldS(10, [todo(18)], 1, 2.5)).toBe(0);
    expect(startHoldS(10, [todo(18)], 2, 2.5)).toBeGreaterThan(0);
  });

  it("doesn't wait on a GPU, without a measurement, or at the end of the book", () => {
    expect(startHoldS(2, [todo(18)], 1, 40)).toBe(0);
    expect(startHoldS(2, [todo(18)], 1, null)).toBe(0);
    expect(startHoldS(2, [], 1, 2.5)).toBe(0);
  });

  it("plans one part ahead when the engine is slower than the listener", () => {
    const one = startHoldS(5, [todo(18)], 1, 0.8);
    expect(startHoldS(5, [todo(18), todo(18), todo(18)], 1, 0.8)).toBe(one);
  });
});
