import { beforeEach, describe, expect, it, vi } from "vitest";
import { loadStoredScreenOverlay, storeScreenOverlay, subscribeScreenOverlay } from "./screenOverlay";

describe("screenOverlay preference", () => {
  beforeEach(() => window.localStorage.clear());

  it("defaults to off and round-trips", () => {
    expect(loadStoredScreenOverlay()).toBe(false);
    storeScreenOverlay(true);
    expect(loadStoredScreenOverlay()).toBe(true);
  });

  it("notifies subscribers until unsubscribed", () => {
    const l = vi.fn();
    const off = subscribeScreenOverlay(l);
    storeScreenOverlay(true);
    off();
    storeScreenOverlay(false);
    expect(l).toHaveBeenCalledTimes(1);
  });
});
