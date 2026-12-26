import { expect, it } from "vitest";
import type { ReferenceState } from "../api/learning";
import { learningLine } from "./referenceStatus";

const state = (r: Partial<ReferenceState>) => ({ kind: "edition", status: "ready", language: "en", covered: 0.96, ...r }) as ReferenceState;

it("says on a card what is learned, and with what", () => {
  expect(learningLine("es", state({}))).toBe("Spanish with English");
  expect(learningLine("ja-JP", state({ kind: "translation" }))).toBe("Japanese with machine English");
  expect(learningLine("es", null)).toBe("Spanish, no translation");
  expect(learningLine("es", state({ status: "running", stage: "matching", pct: 40.6 }))).toBe("Spanish, matching 40%");
  expect(learningLine("es", state({ covered: 0.05 }))).toBe("Spanish, only 5% matched");
  expect(learningLine(null, null)).toBe("No translation");
});
