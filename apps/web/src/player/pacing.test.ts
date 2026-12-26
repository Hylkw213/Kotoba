import { describe, expect, it } from "vitest";
import type { WordTiming } from "../api/types";
import { exactTimes, SILENCE_S, stopsIn, waitAt } from "./pacing";

/** Words of 0.3 s, one after another; `gaps`: silence after word n. */
function said(text: string[], gaps: Record<number, number> = {}, lengths: Record<number, number> = {}): WordTiming[] {
  let t = 0;
  let at = 0;
  return text.map((w, i) => {
    const word = { w, s: t, e: t + (lengths[i] ?? 0.3), char_start: at, char_end: at + w.length };
    t = word.e + (gaps[i] ?? 0);
    at = word.char_end + 1;
    return word;
  });
}
const round = (n: number) => Math.round(n * 100) / 100;

describe("stops inside a sentence", () => {
  it("after every word but the last, in the silence when there is one", () => {
    const stops = stopsIn(said(["De", "vos", "liep"], { 0: 0.2 }), "words", "nl");
    expect(stops.map((s) => round(s.at))).toEqual([0.4, 0.8]);
  });

  it("are as long to the ear everywhere, whatever the word or the voice's own pause", () => {
    const words = said(["Un", "extraordinariamente", "largo,", "sí"], { 1: 0.1, 2: 0.3 }, { 1: 1.4 });
    const heard = (rate: number) =>
      stopsIn(words, "words", "es").map((s) => round(waitAt(s, "words", rate) + s.quiet / rate));
    expect(heard(0.75)).toEqual([SILENCE_S.words, SILENCE_S.words, SILENCE_S.words]);
    // What the api measured, not what the word times say.
    expect(stopsIn(words.map((w) => ({ ...w, stop: w.e, quiet: 0.2 })), "words", "es").map((s) => s.quiet)).toEqual([0.2, 0.2, 0.2]);
    // Long enough by itself: no stop on top.
    expect(waitAt({ at: 1, quiet: 0.45 }, "words", 0.75)).toBe(0);
  });

  it("not after a word too short to hear, nor at loose punctuation", () => {
    expect(stopsIn(said(["pan", "y", "agua", "—"], {}, { 1: 0.08 }), "words", "es").map((s) => round(s.at))).toEqual([0.3]);
  });

  it("keeps Japanese and Chinese particles with their word", () => {
    expect(stopsIn(said(["きつね", "は", "庭", "に", "入り", "ました"]), "words", "ja")).toHaveLength(2);
    expect(stopsIn(said(["我", "的", "书"]), "words", "zh-CN")).toHaveLength(1);
  });

  it("stops only where a word of the reader ends", () => {
    const words = said(["すか", "せた", "きつね"]).map((w, i) => ({ ...w, char_start: [0, 2, 5][i], char_end: [2, 4, 8][i] }));
    expect(stopsIn(words, "words", "ja", "すかせた、きつね", new Set([4, 8])).map((s) => round(s.at))).toEqual([0.6]);
  });

  it("stops where the api says, after the last word of what stays together", () => {
    const words = said(["きつね", "は", "庭", "に"]).map((w, i) => ({ ...w, stop: [0.31, 0.62, 0.93, 1.2][i] }));
    expect(stopsIn(words, "words", "ja").map((s) => s.at)).toEqual([0.62]);
  });

  it("groups a few words, at a comma first", () => {
    const words = said(["He", "took", "a", "few", "steps", "back,", "ran,", "and", "jumped"], {});
    const ends = stopsIn(words, "groups", "en").map((s) => words.findIndex((w) => w.s >= s.at));
    expect(ends).toContain(6);
    expect(ends).not.toContain(3); // "a | few"
    expect(ends.length).toBeLessThan(5);
  });

  it("leaves a short sentence whole", () => {
    expect(stopsIn(said(["Dat", "is", "goed"]), "groups", "nl")).toEqual([]);
    expect(stopsIn([], "words", "nl")).toEqual([]);
  });

  it("knows guessed times from real ones", () => {
    expect([exactTimes("native"), exactTimes("aligned"), exactTimes("interpolated"), exactTimes(undefined)]).toEqual([true, true, false, false]);
  });
});
