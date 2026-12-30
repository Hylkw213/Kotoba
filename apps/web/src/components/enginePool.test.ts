import { describe, expect, it } from "vitest";
import type { EnginePool } from "../api/types";
import { poolStatusLine } from "./enginePool";

const pool = (over: Partial<EnginePool>): EnginePool =>
  ({ desired: 1, running: 1, limit: 24, per_engine_mb: 1000, vram_free_mb: 8000, reserve_mb: 4096, auto_available: true, ...over }) as EnginePool;

describe("poolStatusLine", () => {
  it("names the program the pool makes room for", () => {
    expect(poolStatusLine(pool({ auto_available: false, reason: "busy", busy_with: "eu4" }))).toBe(
      "1 engine while eu4 uses the graphics card",
    );
    expect(poolStatusLine(pool({ auto_available: false, reason: "busy" }))).toBe(
      "1 engine while another program uses the graphics card",
    );
  });

  it("keeps the other lines", () => {
    expect(poolStatusLine(pool({ auto_available: false, reason: "cpu" }))).toBe("1 engine on this computer");
    expect(poolStatusLine(pool({ running: 3 }))).toBe("Now: 3 engines · 2.9 GB of video memory");
    expect(poolStatusLine(pool({ running: 3, reason: "saturated", ceiling: 3 }))).toBe(
      "Now: 3 engines · 2.9 GB of video memory · more wouldn't be faster",
    );
  });

  it("shows the fixed count, including while it starts the engines", () => {
    const fixed = { reason: "fixed", limit_setting: 3, limit: 3 };
    expect(poolStatusLine(pool({ ...fixed, desired: 3, running: 3 }))).toBe("Now: 3 engines");
    expect(poolStatusLine(pool({ ...fixed, desired: 3, running: 1 }))).toBe("Now: 1 engine · starting 3");
    // no book waiting: the fixed mode keeps one engine for playback
    expect(poolStatusLine(pool({ ...fixed, desired: 1, running: 1, auto_available: false }))).toBe("Now: 1 engine");
  });
});

describe("RAM (#247)", () => {
  it("says when memory, not video memory, keeps the pool at its size", () => {
    expect(poolStatusLine(pool({ reason: "low_ram" }))).toBe("1 engine — not enough free memory (RAM) for another");
    expect(poolStatusLine(pool({ running: 2, reason: "low_ram" }))).toBe(
      "Now: 2 engines · 2.0 GB of video memory · more won't fit in memory (RAM)",
    );
  });

  it("says when a set number of engines doesn't fit in video memory", () => {
    expect(poolStatusLine(pool({ running: 2, limit_setting: 3, reason: "low_vram" }))).toBe(
      "Now: 2 engines · 2.0 GB of video memory · more won't fit in video memory",
    );
  });

  it("warns when a set number of engines won't fit in memory", () => {
    const fixed = { reason: "fixed", limit_setting: 6, limit: 6, desired: 6, running: 6 };
    expect(poolStatusLine(pool({ ...fixed, ram_fits: 3, ram_per_engine_mb: 1600 }))).toBe(
      "Now: 6 engines · only 3 fit in memory (RAM), each needs about 1.6 GB",
    );
    expect(poolStatusLine(pool({ ...fixed, ram_fits: 6, ram_per_engine_mb: 1600 }))).toBe("Now: 6 engines");
    expect(poolStatusLine(pool({ ...fixed, ram_fits: null }))).toBe("Now: 6 engines"); // unknown: no warning
  });
});
