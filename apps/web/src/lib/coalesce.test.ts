import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { coalesce } from "./coalesce";

describe("coalesce", () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => void vi.useRealTimers());

  it("runs once for a burst, and again for what came meanwhile, never two at a time", async () => {
    let finish = () => {};
    const run = vi.fn(() => new Promise<void>((r) => (finish = r)));
    const call = coalesce(run, 100);
    for (let i = 0; i < 50; i++) call();
    await vi.advanceTimersByTimeAsync(100);
    expect(run).toHaveBeenCalledTimes(1);
    call(); // while it runs: that answer may be too old
    call();
    await vi.advanceTimersByTimeAsync(1000);
    expect(run).toHaveBeenCalledTimes(1);
    finish();
    await vi.advanceTimersByTimeAsync(100);
    expect(run).toHaveBeenCalledTimes(2);
    finish();
    await vi.advanceTimersByTimeAsync(1000);
    expect(run).toHaveBeenCalledTimes(2);
  });

  it("goes on after a failure", async () => {
    const run = vi.fn(() => Promise.reject(new Error("offline")));
    const call = coalesce(run, 100);
    call();
    await vi.advanceTimersByTimeAsync(200);
    call();
    await vi.advanceTimersByTimeAsync(200);
    expect(run).toHaveBeenCalledTimes(2);
  });
});
