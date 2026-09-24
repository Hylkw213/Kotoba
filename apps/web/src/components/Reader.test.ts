import { describe, expect, it } from "vitest";
import type { Engine, GenerationItem, SynthesisProgress } from "../api/types";
import { extractionStageLabel, generationButtonState, synthesisStripLabel } from "./Reader";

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

function testGenerationItem(overrides: Partial<GenerationItem> = {}): GenerationItem {
  return {
    doc_id: "doc-a",
    title: "outline",
    position: 1,
    state: "queued",
    engine_id: "kokoro",
    voice_id: "af_heart",
    total: 100,
    ready: 10,
    failed: 0,
    fraction: 0.1,
    remaining: 90,
    eta_s: 120,
    ...overrides,
  };
}

describe("generationButtonState", () => {
  it("reads \"Generate this book\" when the doc isn't queued at all", () => {
    expect(generationButtonState(undefined)).toEqual({ kind: "generate", label: "Generate this book" });
  });

  it('reads "Stop generating" when the doc\'s own state is OBSERVED as "generating"', () => {
    expect(generationButtonState(testGenerationItem({ position: 0, state: "generating" }))).toEqual({
      kind: "stop",
      label: "Stop generating",
    });
  });

  it("reads \"Generate next (#N in queue)\" -- 1-based -- for a book queued behind others", () => {
    expect(generationButtonState(testGenerationItem({ position: 2, state: "queued" }))).toEqual({
      kind: "generate-next",
      label: "Generate next (#3 in queue)",
    });
  });

  it('reads "Generate next", not "Stop generating", for a book at queue position 0 that ISN\'T actually dispatching (e.g. paused)', () => {
    // The bug this fixed: the old code keyed off `position === 0` alone,
    // which would have wrongly claimed "Stop generating" (implying real
    // GPU work is happening) here.
    expect(generationButtonState(testGenerationItem({ position: 0, state: "queued" }))).toEqual({
      kind: "generate-next",
      label: "Generate next (#1 in queue)",
    });
  });

  it('reads "Stop generating" for a book queued BEHIND others whose own state is "generating" (a playing doc jumped the queue)', () => {
    // The other half of the same bug: a queued doc at position > 0 CAN be
    // the one actually generating, because a playing document outranks
    // the queue regardless of its own queue_position (spec point 3).
    expect(generationButtonState(testGenerationItem({ position: 3, state: "generating" }))).toEqual({
      kind: "stop",
      label: "Stop generating",
    });
  });
});
