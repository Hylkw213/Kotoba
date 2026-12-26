import { describe, expect, it } from "vitest";
import type { Match, WordToken } from "../api/learning";
import type { Block } from "../api/types";
import { byMachine, clipAround, gapStarts, hasLevels, levelStep, matchBySentence, newWords, parallelRows, pieces, readingParts, sizeText, statusOf, tokenAt } from "./learning";

const tokens: WordToken[] = [
  [0, 3, 0, null],
  [4, 9, 1, null],
];

describe("language learning helpers", () => {
  it("cuts a range into words and what is between them", () => {
    expect(pieces(tokens, 0, 10).map((p) => [p.start, p.end, p.token?.[2] ?? null])).toEqual([
      [0, 3, 0],
      [3, 4, null],
      [4, 9, 1],
      [9, 10, null],
    ]);
    // Half a word at the edge of the range (a bold part, say).
    expect(pieces(tokens, 2, 6).map((p) => [p.start, p.end])).toEqual([[2, 3], [3, 4], [4, 6]]);
  });

  it("finds the word under a click, also one just behind it", () => {
    expect(tokenAt(tokens, 5)?.[2]).toBe(1);
    expect(tokenAt(tokens, 3)?.[2]).toBe(0);
    expect(tokenAt(tokens, 10)).toBeNull();
  });

  it("puts a reading above the kanji only", () => {
    expect(readingParts("食べました", "たべました")).toEqual({ before: "", base: "食", reading: "た", after: "べました" });
    expect(readingParts("お茶", "おちゃ")).toEqual({ before: "お", base: "茶", reading: "ちゃ", after: "" });
    expect(readingParts("早上", "zǎoshang")).toEqual({ before: "", base: "早上", reading: "zǎoshang", after: "" });
  });

  it("has levels for Japanese, from easy to hard", () => {
    expect(["ja", "ja-JP", "zh", "es", null].map(hasLevels)).toEqual([true, true, false, false, false]);
    expect(levelStep("N5")).toBe(1);
    expect(levelStep("N1")).toBe(5);
  });

  it("knows no word called constructor", () => {
    const words = { language: "en", lemmas: ["constructor", "dog"], sentences: {} };
    expect(statusOf(words, [0, 1, 0, null], {})).toBe("new");
    expect(newWords(words, { dog: "known" })).toEqual(["constructor"]);
  });

  it("gives every sentence of a match that match", () => {
    const m = [["a", "b"], ["x"], "text", 0.9] as never;
    const by = matchBySentence({ matches: [m] } as never);
    expect(by.get("a")).toBe(m);
    expect(by.get("b")).toBe(m);
  });

  /** Sentences of these lengths, each with a translation of the length next to it. */
  const rowsOf = (lengths: [own: number, theirs: number, continues?: boolean][]) => {
    let at = 0;
    const sentences = lengths.map(([own, , continues], i) => {
      const s = { id: `s${i}`, block_id: "b", char_start: at, char_end: at + own, continues };
      at += own + 1;
      return s;
    });
    const block = { id: "b", char_start: 0, char_end: at, text: "x".repeat(at), sentences } as unknown as Block;
    const matches = lengths.map(([, theirs], i): Match => [[`s${i}`], [], "y".repeat(theirs), 1]);
    return parallelRows(block, matchBySentence({ matches } as never)).map((r) => [r.from, r.to, r.matches.length]);
  };

  it("keeps a paragraph whole while its translation runs along", () => {
    expect(rowsOf([[100, 90], [80, 100], [120, 110]])).toEqual([[0, 3, 3]]);
  });

  it("starts a new row where the columns are a line apart", () => {
    expect(rowsOf([[100, 200], [80, 90], [90, 80]])).toEqual([[0, 1, 1], [1, 3, 2]]);
    // Within a long sentence only when they are further apart.
    expect(rowsOf([[100, 200], [80, 90, true], [90, 80]])).toEqual([[0, 2, 2], [2, 3, 1]]);
    expect(rowsOf([[100, 300], [80, 90, true]])).toEqual([[0, 1, 1], [1, 2, 1]]);
  });

  it("finds the passages the other book doesn't have, per chapter", () => {
    const block = (id: string, chapter_id: string, n: number, kind = "paragraph") =>
      ({ id, chapter_id, kind, sentences: Array.from({ length: n }, (_, i) => ({ id: `${id}-${i}` })) }) as unknown as Block;
    const blocks = [
      block("title", "c0", 1), block("preface", "c0", 5), block("more", "c0", 9),
      block("heading", "c1", 1), block("picture", "c1", 0, "image"), block("poem", "c1", 3), block("in", "c1", 2), block("short", "c1", 3),
      block("last", "c2", 4),
    ];
    const has = (...ids: string[]) => new Map(ids.map((id) => [id, [[id], [], "", 1] as Match]));
    expect([...gapStarts(blocks, has("in-1"))]).toEqual(["title", "heading", "last"]);
    expect([...gapStarts(blocks, has("title-0", "in-0", "last-3"))]).toEqual(["preface", "heading"]);
    // A machine translation doesn't make it one of the book's.
    const machine = new Map([...has("title-0", "in-0", "last-3"), ["poem-0", [["poem-0"], [], "A verse", 1] as Match]]);
    expect([...gapStarts(blocks, machine)]).toEqual(["preface", "heading"]);
    expect([byMachine([["a"], ["b"], "x", 1]), byMachine([["a"], [], "", null])]).toEqual([false, false]);
    expect(gapStarts(blocks, new Map()).size).toBe(0); // nothing matched yet
  });

  it("writes sizes", () => {
    expect([sizeText(0.2), sizeText(485), sizeText(2990)]).toEqual(["1 MB", "485 MB", "3.0 GB"]);
  });
});

describe("clipAround", () => {
  it("cuts a long sentence at words around the one it is about", () => {
    expect(clipAround(" La noche cae. ", 4, 9)).toEqual(["La ", "noche", " cae."]);
    const long = `${"antes ".repeat(20)}noche${" luego".repeat(20)}`;
    const [before, word, after] = clipAround(long, 120, 125);
    expect(word).toBe("noche");
    expect(before).toMatch(/^…(antes )+$/);
    expect(after).toMatch(/^( luego)+…$/);
    expect((before + word + after).length).toBeLessThan(115);
    // Near the start, the room goes to what follows.
    expect(clipAround(long.slice(114), 6, 11)[2].length).toBeGreaterThan(80);
  });
});
