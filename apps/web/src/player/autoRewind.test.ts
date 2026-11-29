import { describe, expect, it } from "vitest";
import type { Chunk, Sentence, WordTiming } from "../api/types";
import { applyRewind, rewindFor, rewindForResume, snapToSentenceStart } from "./autoRewind";

describe("rewindFor", () => {
  it.each([
    [0, 0],
    [9_999, 0],
    [10_000, 3000],
    [299_999, 3000],
    [300_000, 10_000],
    [3_599_999, 10_000],
    [3_600_000, 20_000],
    [86_400_000, 20_000],
  ])("paused %i ms -> %i ms", (paused, want) => {
    expect(rewindFor(paused)).toBe(want);
  });
  it("a new session always rewinds 20 s", () => {
    expect(rewindFor(0, { newSession: true })).toBe(20_000);
  });
});

describe("rewindForResume", () => {
  it("maps resume states", () => {
    expect(rewindForResume({ kind: "new" }, 5)).toBe(20_000);
    expect(rewindForResume({ kind: "paused", at: 0 }, 6 * 60_000)).toBe(10_000);
    expect(rewindForResume({ kind: "moved" }, 1e9)).toBe(0);
    expect(rewindForResume({ kind: "playing" }, 1e9)).toBe(0);
  });
});

const dur = (id: string) => ({ a: 10, b: 10, c: 10 })[id as "a"];

describe("applyRewind", () => {
  const base = { orderedChunkIds: ["a", "b", "c"], durationS: dur, chapterStartChunkId: "a" };
  it("rewinds within a chunk", () => {
    expect(applyRewind({ chunkId: "b", offsetS: 7 }, 3, base)).toEqual({ chunkId: "b", offsetS: 4, sentenceId: null });
  });
  it("crosses a chunk boundary", () => {
    expect(applyRewind({ chunkId: "b", offsetS: 2 }, 5, base)).toEqual({ chunkId: "a", offsetS: 7, sentenceId: null });
  });
  it("clamps to the chapter start", () => {
    const deps = { ...base, chapterStartChunkId: "b" };
    expect(applyRewind({ chunkId: "b", offsetS: 2 }, 5, deps)).toEqual({ chunkId: "b", offsetS: 0, sentenceId: null });
    expect(applyRewind({ chunkId: "c", offsetS: 1 }, 20, deps)).toEqual({ chunkId: "b", offsetS: 0, sentenceId: null });
  });
  it("never goes below 0 / does nothing at the very start", () => {
    expect(applyRewind({ chunkId: "a", offsetS: 0 }, 10, base)).toBeNull();
    expect(applyRewind({ chunkId: "a", offsetS: 2 }, 10, base)).toEqual({ chunkId: "a", offsetS: 0, sentenceId: null });
  });
  it("zero rewind is a no-op", () => {
    expect(applyRewind({ chunkId: "b", offsetS: 7 }, 0, base)).toBeNull();
  });
  it("uses the snap callback", () => {
    const snap = () => ({ chunkId: "b", offsetS: 1.5, sentenceId: "s1" });
    expect(applyRewind({ chunkId: "b", offsetS: 7 }, 3, { ...base, snap })).toEqual(snap());
  });
});

describe("snapToSentenceStart", () => {
  // "One two. Three four." as one chunk starting at global offset 100.
  const chunk = { id: "c", char_start: 100, char_end: 120, sentence_ids: ["s0", "s1"] } as Chunk;
  const sm = new Map<string, Sentence>([
    ["s0", { id: "s0", block_id: "b", char_start: 100, char_end: 108 }],
    ["s1", { id: "s1", block_id: "b", char_start: 109, char_end: 120 }],
  ]);
  const words = [
    { w: "One", s: 0, e: 0.5, char_start: 0, char_end: 3 },
    { w: "two.", s: 0.5, e: 1, char_start: 4, char_end: 8 },
    { w: "Three", s: 1.2, e: 1.8, char_start: 9, char_end: 14 },
    { w: "four.", s: 1.8, e: 2.4, char_start: 15, char_end: 20 },
  ] as WordTiming[];
  it("snaps into the sentence's first word", () => {
    expect(snapToSentenceStart(chunk, words, 2.0, sm)).toEqual({ offsetS: 1.2, sentenceId: "s1" });
    expect(snapToSentenceStart(chunk, words, 0.7, sm)).toEqual({ offsetS: 0, sentenceId: "s0" });
  });
  it("leaves the offset alone without timings", () => {
    expect(snapToSentenceStart(chunk, undefined, 2.0, sm)).toEqual({ offsetS: 2.0, sentenceId: null });
  });
});
