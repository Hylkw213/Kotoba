import { afterEach, describe, expect, it, vi } from "vitest";

describe("CrashOnPurpose", () => {
  afterEach(() => window.history.replaceState(null, "", "/"));

  async function load(address: string) {
    window.history.replaceState(null, "", address);
    vi.resetModules();
    return (await import("./crashOnPurpose")).CrashOnPurpose;
  }

  it("crashes at /?crash, once: Reload brings the app back", async () => {
    const Crash = await load("/?crash#/doc/a");
    expect(() => Crash()).toThrow("Test crash");
    expect(window.location.search).toBe("");
    expect(window.location.hash).toBe("#/doc/a");
  });

  it("takes an address copied with the full stop after it", async () => {
    const Crash = await load("/?crash.");
    expect(() => Crash()).toThrow("Test crash");
  });

  it("does nothing otherwise", async () => {
    const Crash = await load("/");
    expect(Crash()).toBeNull();
  });
});
