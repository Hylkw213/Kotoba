import { describe, expect, it } from "vitest";
import { sentenceEndS, stepsAfter, type ListeningPrefs } from "./learnerListening";

const off: ListeningPrefs = { pauseAfter: null, repeat: 1, bilingual: false };
const none = { hasTranslation: true, loop: null };

describe("what happens after a sentence", () => {
  it("nothing, with everything off", () => {
    expect(stepsAfter("s1", 1, 3, off, none)).toEqual([]);
  });

  it("pauses, for a time or for as long as the sentence and a breath", () => {
    expect(stepsAfter("s1", 1, 3, { ...off, pauseAfter: 2 }, none)).toEqual([{ kind: "pause", seconds: 2 }]);
    expect(stepsAfter("s1", 1, 3, { ...off, pauseAfter: "length" }, none)).toEqual([{ kind: "pause", seconds: 3.5 }]);
  });

  it("says a sentence as often as asked", () => {
    const twice = { ...off, repeat: 2 };
    expect(stepsAfter("s1", 1, 3, twice, none)).toEqual([{ kind: "seek", sentenceId: "s1" }]);
    expect(stepsAfter("s1", 2, 3, twice, none)).toEqual([]);
  });

  it("reads the translation once, before the repeats", () => {
    const both = { ...off, repeat: 2, bilingual: true };
    expect(stepsAfter("s1", 1, 3, both, none).map((s) => s.kind)).toEqual(["seek", "say"]);
    expect(stepsAfter("s1", 2, 3, both, none)).toEqual([]);
    expect(stepsAfter("s1", 1, 3, { ...off, bilingual: true }, { ...none, hasTranslation: false })).toEqual([]);
  });

  it("goes back to the start of the loop at its end, after the repeats", () => {
    const loop = { start: "s1", end: "s3" };
    expect(stepsAfter("s2", 1, 3, off, { ...none, loop })).toEqual([]);
    expect(stepsAfter("s3", 1, 3, off, { ...none, loop })).toEqual([{ kind: "seek", sentenceId: "s1" }]);
    expect(stepsAfter("s3", 1, 3, { ...off, repeat: 2 }, { ...none, loop })).toEqual([{ kind: "seek", sentenceId: "s3" }]);
  });

  it("waits for Play last, with the place to go on from set already", () => {
    expect(stepsAfter("s1", 1, 3, { ...off, repeat: 2, pauseAfter: "wait" }, none).map((s) => s.kind)).toEqual(["seek", "wait"]);
  });
});

describe("where a sentence ends in the audio", () => {
  const ranges = [
    { id: "a", charStart: 100, charEnd: 110 },
    { id: "b", charStart: 111, charEnd: 131 },
  ];
  const chunk = { charStart: 100, charEnd: 131 };

  it("where the next one's first word starts", () => {
    const words = [{ s: 0, char_start: 0 }, { s: 1.4, char_start: 11 }] as never;
    expect(sentenceEndS(ranges[0], ranges, chunk, words, 5)).toBe(1.4);
    expect(sentenceEndS(ranges[1], ranges, chunk, words, 5)).toBe(5);
  });

  it("by its share of the text without word timings", () => {
    expect(sentenceEndS(ranges[0], ranges, chunk, undefined, 6)).toBeCloseTo(2);
  });

  it("not in this chunk when it goes on in the next", () => {
    expect(sentenceEndS({ ...ranges[1], charEnd: 200 }, ranges, chunk, undefined, 6)).toBeNull();
  });
});
