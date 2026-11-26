import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { StallWatchdog } from "./stallWatchdog";

describe("StallWatchdog", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("recovers once after ~4s of buffering when the audio is available", () => {
    const recover = vi.fn();
    const w = new StallWatchdog({ diagnose: () => "next chunk cached", recover });
    w.onState("buffering");
    vi.advanceTimersByTime(3900);
    expect(recover).not.toHaveBeenCalled();
    vi.advanceTimersByTime(200);
    expect(recover).toHaveBeenCalledTimes(1);
    expect(recover).toHaveBeenCalledWith("next chunk cached");
  });

  it("does nothing when the audio is genuinely not ready (still synthesizing)", () => {
    const recover = vi.fn();
    const w = new StallWatchdog({ diagnose: () => null, recover });
    w.onState("buffering");
    vi.advanceTimersByTime(60_000);
    expect(recover).not.toHaveBeenCalled();
  });

  it("cancels when playback resumes before the threshold", () => {
    const recover = vi.fn();
    const w = new StallWatchdog({ diagnose: () => "x", recover });
    w.onState("buffering");
    vi.advanceTimersByTime(2000);
    w.onState("playing");
    vi.advanceTimersByTime(60_000);
    expect(recover).not.toHaveBeenCalled();
  });

  it("backs off (capped at 30s), survives buffering->seeking, and never gives up", () => {
    const recover = vi.fn();
    const w = new StallWatchdog({ diagnose: () => "x", recover });
    w.onState("buffering");
    vi.advanceTimersByTime(4000);
    expect(recover).toHaveBeenCalledTimes(1);
    w.onState("seeking"); // what the recovery itself causes
    w.onState("buffering");
    vi.advanceTimersByTime(7000);
    expect(recover).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(1000); // 8s after the first
    expect(recover).toHaveBeenCalledTimes(2);
    vi.advanceTimersByTime(16_000);
    expect(recover).toHaveBeenCalledTimes(3);
    vi.advanceTimersByTime(30_000); // 4th attempt (capped delay)
    expect(recover).toHaveBeenCalledTimes(4);
    // Long after the old 4-attempt budget: still retrying every <= 30 s.
    vi.advanceTimersByTime(300_000);
    expect(recover.mock.calls.length).toBeGreaterThanOrEqual(4 + 10);
  });

  it("a successful recovery (playing) resets the backoff", () => {
    const recover = vi.fn();
    const w = new StallWatchdog({ diagnose: () => "x", recover });
    w.onState("buffering");
    vi.advanceTimersByTime(4000);
    vi.advanceTimersByTime(8000);
    expect(recover).toHaveBeenCalledTimes(2);
    w.onState("playing");
    w.onState("buffering");
    vi.advanceTimersByTime(4000);
    expect(recover).toHaveBeenCalledTimes(3);
  });

  it("does not leave an orphan timer when recover() itself reports 'seeking' synchronously", () => {
    // The real recovery re-seeks the engine, which reports "seeking" from
    // inside the timer callback. Once playback resumes, nothing may fire.
    const recover = vi.fn();
    const w: StallWatchdog = new StallWatchdog({
      diagnose: () => "x",
      recover: (r) => {
        recover(r);
        w.onState("seeking");
      },
    });
    w.onState("buffering");
    vi.advanceTimersByTime(4100);
    expect(recover).toHaveBeenCalledTimes(1);
    w.onState("playing");
    vi.advanceTimersByTime(120_000);
    expect(recover).toHaveBeenCalledTimes(1);
  });
});
