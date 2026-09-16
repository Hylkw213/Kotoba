import { describe, expect, it } from "vitest";
import type { Engine } from "../api/types";
import {
  availabilityReason,
  bannerEngines,
  detailedReason,
  gpuHint,
  isEngineSelectable,
  loadingBannerLabel,
  notableEngines,
  shortReason,
} from "./engineAvailability";

function engine(overrides: Partial<Engine> = {}): Engine {
  return {
    id: "chatterbox",
    display_name: "Chatterbox",
    coresident: false,
    default_voice: "",
    availability: "ready",
    loaded: true,
    warm: true,
    device: "cuda:0",
    progress: null,
    error: null,
    max_chars: 300,
    supports_speed: false,
    timing_source: "aligned",
    voice_kind: "reference",
    license: "MIT",
    voices: [],
    ...overrides,
  };
}

describe("availabilityReason", () => {
  it("is null for ready/idle engines", () => {
    expect(availabilityReason(engine({ availability: "ready" }))).toBeNull();
    expect(availabilityReason(engine({ availability: "idle" }))).toBeNull();
  });

  it("surfaces the error for unreachable engines, with a fallback", () => {
    expect(availabilityReason(engine({ availability: "unreachable", error: "connection refused" }))).toBe(
      "connection refused",
    );
    expect(availabilityReason(engine({ availability: "unreachable", error: null }))).toBe(
      "container not reachable",
    );
  });

  it("surfaces the error for error-state engines, with a fallback", () => {
    expect(availabilityReason(engine({ availability: "error", error: "OOM" }))).toBe("OOM");
    expect(availabilityReason(engine({ availability: "error", error: null }))).toBe("failed to load");
  });

  it("renders stage + pct for loading engines", () => {
    expect(
      availabilityReason(engine({ availability: "loading", progress: { stage: "downloading", pct: 45 } })),
    ).toBe("downloading 45%");
    expect(availabilityReason(engine({ availability: "loading", progress: null }))).toBe("loading…");
  });

  it("omits the pct suffix when pct is null", () => {
    expect(
      availabilityReason(engine({ availability: "loading", progress: { stage: "warming", pct: null } })),
    ).toBe("warming");
  });
});

describe("isEngineSelectable", () => {
  it("is false only for unreachable engines", () => {
    expect(isEngineSelectable(engine({ availability: "unreachable" }))).toBe(false);
    expect(isEngineSelectable(engine({ availability: "ready" }))).toBe(true);
    expect(isEngineSelectable(engine({ availability: "loading" }))).toBe(true);
    expect(isEngineSelectable(engine({ availability: "error" }))).toBe(true);
    expect(isEngineSelectable(engine({ availability: "idle" }))).toBe(true);
  });
});

describe("gpuHint", () => {
  it("distinguishes coresident from exclusive engines", () => {
    expect(gpuHint(engine({ coresident: true }))).toMatch(/shares/i);
    expect(gpuHint(engine({ coresident: false }))).toMatch(/whole gpu/i);
  });
});

describe("loadingBannerLabel", () => {
  it("is null for ready/idle engines", () => {
    expect(loadingBannerLabel(engine({ availability: "ready" }))).toBeNull();
    expect(loadingBannerLabel(engine({ availability: "idle" }))).toBeNull();
  });

  it("includes the display name and progress while loading", () => {
    const label = loadingBannerLabel(
      engine({ availability: "loading", display_name: "Chatterbox", progress: { stage: "downloading", pct: 45 } }),
    );
    expect(label).toContain("Chatterbox");
    expect(label).toContain("downloading 45%");
  });

  it("reports unreachable/error engines", () => {
    expect(loadingBannerLabel(engine({ availability: "unreachable", display_name: "Chatterbox" }))).toContain(
      "unreachable",
    );
    expect(
      loadingBannerLabel(engine({ availability: "error", display_name: "Chatterbox", error: "boom" })),
    ).toContain("boom");
  });
});

describe("notableEngines", () => {
  it("keeps only loading/error/unreachable engines, dropping ready/idle", () => {
    const engines = [
      engine({ id: "a", availability: "ready" }),
      engine({ id: "b", availability: "idle" }),
      engine({ id: "c", availability: "loading" }),
      engine({ id: "d", availability: "error" }),
      engine({ id: "e", availability: "unreachable" }),
    ];
    expect(notableEngines(engines).map((e) => e.id)).toEqual(["c", "d", "e"]);
  });

  it("is empty (banner disappears) once everything is ready", () => {
    const engines = [engine({ id: "a", availability: "ready" }), engine({ id: "b", availability: "idle" })];
    expect(notableEngines(engines)).toEqual([]);
  });
});

describe("bannerEngines", () => {
  it("is empty when no document is open (activeEngineId is null)", () => {
    const engines = [engine({ id: "a", availability: "error" }), engine({ id: "b", availability: "loading" })];
    expect(bannerEngines(engines, null)).toEqual([]);
  });

  it("is empty when the active engine is ready/idle", () => {
    const engines = [engine({ id: "a", availability: "ready" }), engine({ id: "b", availability: "idle" })];
    expect(bannerEngines(engines, "a")).toEqual([]);
    expect(bannerEngines(engines, "b")).toEqual([]);
  });

  it("returns the active engine when it's loading/error/unreachable", () => {
    const loading = [engine({ id: "a", availability: "loading" })];
    expect(bannerEngines(loading, "a").map((e) => e.id)).toEqual(["a"]);

    const erroring = [engine({ id: "a", availability: "error" })];
    expect(bannerEngines(erroring, "a").map((e) => e.id)).toEqual(["a"]);

    const unreachable = [engine({ id: "a", availability: "unreachable" })];
    expect(bannerEngines(unreachable, "a").map((e) => e.id)).toEqual(["a"]);
  });

  it("excludes a different, non-active engine even if it's loading/error/unreachable", () => {
    // The actual bug this fixes: a document playing fine on Kokoro must
    // not show TADA's gated-repo 401 error in the banner.
    const engines = [
      engine({ id: "kokoro", availability: "ready" }),
      engine({ id: "tada", availability: "error", error: "401 gated repo" }),
    ];
    expect(bannerEngines(engines, "kokoro")).toEqual([]);
  });
});

describe("detailedReason", () => {
  it("is just the display name when there's no reason to show", () => {
    expect(detailedReason(engine({ availability: "ready" }))).toBe("Chatterbox");
  });

  it("appends the short reason for a notable engine, with no parenthetical when error_detail is absent", () => {
    expect(detailedReason(engine({ availability: "unreachable", error: "engine not reachable", error_detail: null }))).toBe(
      "Chatterbox — engine not reachable",
    );
  });

  it("appends the raw error_detail in parens when it differs from the short reason", () => {
    expect(
      detailedReason(
        engine({
          availability: "unreachable",
          error: "engine not reachable — is the container running?",
          error_detail: "[Errno -3] Temporary failure in name resolution",
        }),
      ),
    ).toBe(
      "Chatterbox — engine not reachable — is the container running? ([Errno -3] Temporary failure in name resolution)",
    );
  });

  it("omits the parenthetical when error_detail is identical to the short reason", () => {
    expect(
      detailedReason(engine({ availability: "error", error: "OOM", error_detail: "OOM" })),
    ).toBe("Chatterbox — OOM");
  });
});

describe("shortReason", () => {
  it("returns the input unchanged when short", () => {
    expect(shortReason("connection refused")).toBe("connection refused");
  });

  it("truncates a long single-line reason to maxChars with a trailing ellipsis", () => {
    const long = "x".repeat(150);
    const result = shortReason(long, 20);
    expect(result.length).toBe(20);
    expect(result.endsWith("…")).toBe(true);
    expect(result).toBe(`${"x".repeat(19)}…`);
  });

  it("truncates a multi-line reason at the first newline regardless of maxChars", () => {
    // Simulates TADA's real error: a multi-line "You are trying to access
    // a gated repo... Request ID..." body -- only the first line belongs
    // in inline UI, no matter how generous maxChars is.
    const reason = "You are trying to access a gated repo.\nRequest ID: abc123\nTraceback (most recent call last):\n...";
    expect(shortReason(reason, 1000)).toBe("You are trying to access a gated repo.");
  });
});
