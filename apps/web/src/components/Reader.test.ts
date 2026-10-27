import { describe, expect, it } from "vitest";
import { extractionStageLabel } from "./Reader";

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
