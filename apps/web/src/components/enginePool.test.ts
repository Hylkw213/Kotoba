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
