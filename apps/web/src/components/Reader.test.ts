import { describe, expect, it } from "vitest";
import type { Engine, SynthesisProgress } from "../api/types";
import { extractionStageLabel, synthesisStripLabel } from "./Reader";

describe("extractionStageLabel", () => {
  it("maps a known stage to a human label and appends the percentage", () => {
    expect(extractionStageLabel({ stage: "blocks", pct: 42 })).toBe("Extracting text — 42%");
  });

  it("falls back to the raw stage name for an unrecognized stage", () => {
    expect(extractionStageLabel({ stage: "some-future-stage", pct: 10 })).toBe("some-future-stage — 10%");
  });

  it("shows an ellipsis instead of a percentage when pct is null", () => {
    expect(extractionStageLabel({ stage: "ocr", pct: null })).toBe("Running OCR…");
  });
});

function testProgress(overrides: Partial<SynthesisProgress> = {}): SynthesisProgress {
  return {
    engine_id: "kokoro",
    voice_id: "af_heart",
    total: 5361,
    ready: 902,
    degraded: 0,
    failed: 0,
    pending: 4459,
    synthesizing: 0,
    fraction: 902 / 5361,
    per_chapter: [],
    ...overrides,
  };
}

function testEngine(overrides: Partial<Engine> = {}): Engine {
  return {
    id: "kokoro",
    display_name: "Kokoro",
    coresident: true,
    default_voice: "af_heart",
    availability: "ready",
    loaded: true,
    warm: true,
    device: "cuda:0",
    progress: null,
    error: null,
    max_chars: 300,
    supports_speed: true,
    timing_source: "native",
    voice_kind: "preset",
    license: "Apache-2.0",
    voices: [{ id: "af_heart", name: "Isabella" }],
    ...overrides,
  };
}

describe("synthesisStripLabel", () => {
  it("formats counts, percentage, and the resolved engine/voice names", () => {
    expect(synthesisStripLabel(testProgress(), [testEngine()])).toBe(
      "Generated: 902 / 5,361 chunks (17%) · Kokoro · Isabella",
    );
  });

  it("counts degraded chunks as generated", () => {
    const progress = testProgress({ ready: 900, degraded: 2, fraction: 902 / 5361 });
    expect(synthesisStripLabel(progress, [testEngine()])).toContain("Generated: 902 / 5,361");
  });

  it("falls back to just the engine id when the engine isn't in the list", () => {
    expect(synthesisStripLabel(testProgress(), [])).toBe(
      "Generated: 902 / 5,361 chunks (17%)",
    );
  });

  it("returns null when there's no coverage data yet", () => {
    expect(synthesisStripLabel(undefined, [testEngine()])).toBeNull();
  });

  it("returns null for a document with zero chunks", () => {
    expect(synthesisStripLabel(testProgress({ total: 0, ready: 0, fraction: 1 }), [testEngine()])).toBeNull();
  });
});
