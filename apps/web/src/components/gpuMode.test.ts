import { describe, expect, it } from "vitest";
import { GPU_MODE_OPTIONS, gpuModeOption } from "./gpuMode";
import type { GpuMode } from "../api/types";

describe("GPU_MODE_OPTIONS", () => {
  it("lists exactly full, balanced, paused in that order", () => {
    expect(GPU_MODE_OPTIONS.map((o) => o.value)).toEqual(["full", "balanced", "paused"]);
  });

  it("every option has a non-empty label and a one-line description", () => {
    for (const opt of GPU_MODE_OPTIONS) {
      expect(opt.label.length).toBeGreaterThan(0);
      expect(opt.description.length).toBeGreaterThan(0);
      expect(opt.description).not.toContain("\n");
    }
  });

  it("mentions the buffer in the balanced description and 'no synthesis' in the paused one", () => {
    expect(gpuModeOption("balanced").description.toLowerCase()).toContain("15 minutes");
    expect(gpuModeOption("paused").description.toLowerCase()).toContain("no synthesis");
  });
});

describe("gpuModeOption", () => {
  it("returns the matching option for each known mode", () => {
    expect(gpuModeOption("full").label).toBe("Full");
    expect(gpuModeOption("balanced").label).toBe("Balanced");
    expect(gpuModeOption("paused").label).toBe("Paused");
  });

  it("falls back to the default ('balanced') for an unrecognized value", () => {
    // Simulates a future wire value this build doesn't know about yet --
    // must not throw or return undefined.
    expect(gpuModeOption("turbo" as unknown as GpuMode).value).toBe("balanced");
  });
});
