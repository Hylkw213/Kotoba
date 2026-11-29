import { describe, expect, it } from "vitest";
import {
  SLEEP_PRESET_MINUTES,
  afterSleepTimer,
  endOfChapterTimer,
  extendOnInteraction,
  isSleepActive,
  offSleepTimer,
  tickSleepTimer,
} from "./sleepTimer";

const t0 = Date.UTC(2026, 0, 1, 12);

describe("sleep timer presets", () => {
  it("are [5, 10, 15, 30, 45, 60, 90] minutes", () => {
    expect(SLEEP_PRESET_MINUTES).toEqual([5, 10, 15, 30, 45, 60, 90]);
  });
});

describe("tickSleepTimer", () => {
  it("off does nothing", () => {
    const t = tickSleepTimer(offSleepTimer(), t0, 0);
    expect(t.expired).toBe(false);
    expect(t.remaining).toBeNull();
    expect(t.volume).toBe(1.0);
  });

  it("duration counts down, fades over the last 10 s, then expires", () => {
    const s = afterSleepTimer(15 * 60_000, t0);
    let t = tickSleepTimer(s, t0 + 5 * 60_000, 0);
    expect(t.remaining).toBe(10 * 60_000);
    expect(t.volume).toBe(1.0);
    t = tickSleepTimer(s, t0 + 14 * 60_000 + 55_000, 0);
    expect(t.volume).toBeCloseTo(0.5, 9);
    expect(t.expired).toBe(false);
    t = tickSleepTimer(s, t0 + 15 * 60_000, 0);
    expect(t.expired).toBe(true);
    expect(t.volume).toBe(0);
    expect(t.remaining).toBe(0);
  });

  it("end of chapter scales by speed", () => {
    const s = endOfChapterTimer(100_000);
    let t = tickSleepTimer(s, t0, 40_000, 2.0);
    expect(t.remaining).toBe(30_000);
    t = tickSleepTimer(s, t0, 99_900);
    expect(t.expired).toBe(true);
    expect(t.volume).toBe(0);
  });

  it("isSleepActive tracks the mode", () => {
    expect(isSleepActive(offSleepTimer())).toBe(false);
    expect(isSleepActive(afterSleepTimer(60_000, t0))).toBe(true);
    expect(isSleepActive(endOfChapterTimer(1_000))).toBe(true);
  });
});

describe("extendOnInteraction", () => {
  it("resets a duration timer at the 60 s threshold to the original duration", () => {
    const s = afterSleepTimer(15 * 60_000, t0);
    const at = s.endsAtMs! - 60_000;
    const e = extendOnInteraction(s, at);
    expect(e).not.toBe(s);
    expect(e.endsAtMs).toBe(at + 15 * 60_000);
    expect(tickSleepTimer(e, at, 0)).toEqual({
      remaining: 15 * 60_000,
      volume: 1,
      expired: false,
    });
  });

  it("resets below the threshold", () => {
    const s = afterSleepTimer(5 * 60_000, t0);
    const at = s.endsAtMs! - 10_000; // 10 s left
    expect(extendOnInteraction(s, at).endsAtMs).toBe(at + 5 * 60_000);
  });

  it("leaves a duration timer with more than 60 s left untouched", () => {
    const s = afterSleepTimer(15 * 60_000, t0);
    const at = s.endsAtMs! - 60_001;
    expect(extendOnInteraction(s, at)).toBe(s);
  });

  it("does not touch end-of-chapter or off states", () => {
    const eoc = endOfChapterTimer(100_000);
    expect(extendOnInteraction(eoc, t0)).toBe(eoc);
    const off = offSleepTimer();
    expect(extendOnInteraction(off, t0)).toBe(off);
  });
});
