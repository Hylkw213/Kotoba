import { expect, it } from "vitest";
import type { ReferenceState } from "../api/learning";
import { learningLine, learningNote, referenceStatusText, translatedText } from "./referenceStatus";

const state = (r: Partial<ReferenceState>) => ({ kind: "edition", status: "ready", language: "en", covered: 0.96, ...r }) as ReferenceState;

it("says on a card what is learned, and with what", () => {
  expect(learningLine("es", state({}))).toBe("Spanish with English");
  expect(learningLine("ja-JP", state({ kind: "translation" }))).toBe("Japanese with machine English");
  expect(learningLine("es", null)).toBe("Spanish, no translation");
  expect(learningLine("es", state({ status: "running", stage: "matching", pct: 40.6 }))).toBe("Spanish, matching 40%");
  expect(learningLine("es", state({ covered: 0.05 }))).toBe("Spanish, only 5% matched");
  expect(learningLine(null, null)).toBe("No translation");
});

it("shows that a long translation goes on, and how long it still takes", () => {
  const busy = state({ kind: "translation", status: "running", stage: "translating", language: "zh", pct: 0.98, done: 216, total: 21966, eta_s: 16321 });
  expect(learningNote("en", busy)).toEqual(["Translating to Chinese", "0.9%, 4 h 30 min left"]);
  expect(translatedText(busy)).toBe("216 of 21,966 sentences, about 4 h 30 min left");
  expect(referenceStatusText(busy)).toBe("Machine translation into Chinese: 216 of 21,966 sentences, about 4 h 30 min left.");
  expect(learningNote("en", { ...busy, eta_s: null })).toEqual(["Translating to Chinese", "0.9%"]);
  expect(translatedText({ ...busy, eta_s: 20 })).toBe("216 of 21,966 sentences, less than a minute left");
  expect(learningNote("en", { ...busy, status: "waiting", stage: null, pct: null })).toEqual(["English, next in line"]);
  expect(translatedText(state({ stage: "matching" }))).toBeNull();
});
