import { describe, expect, it } from "vitest";
import type { Chunk, DocumentText } from "../../api/types";
import { previousSentenceId, sentenceText, wordRangeInSentence } from "./useScreenOverlay";

describe("sentenceText", () => {
  const text = {
    blocks: [
      {
        id: "b1",
        text: "One. Two here.",
        char_start: 100,
        char_end: 114,
        sentences: [
          { id: "s1", block_id: "b1", char_start: 100, char_end: 104 },
          { id: "s2", block_id: "b1", char_start: 105, char_end: 114 },
        ],
      },
    ],
  } as unknown as DocumentText;

  it("slices the sentence out of its block using global offsets", () => {
    expect(sentenceText(text, "s2")).toBe("Two here.");
  });
  it("returns empty for unknown/none", () => {
    expect(sentenceText(text, "nope")).toBe("");
    expect(sentenceText(text, null)).toBe("");
    expect(sentenceText(null, "s1")).toBe("");
  });
});

describe("previousSentenceId / wordRangeInSentence", () => {
  const text = {
    blocks: [
      {
        id: "b1",
        text: "One. Two here.",
        char_start: 100,
        char_end: 114,
        sentences: [
          { id: "s1", block_id: "b1", char_start: 100, char_end: 104 },
          { id: "s2", block_id: "b1", char_start: 105, char_end: 114 },
        ],
      },
    ],
  } as unknown as DocumentText;
  const chunks = [{ id: "c1", index: 0, char_start: 100, sentence_ids: ["s1", "s2"] }] as unknown as Chunk[];
  // chunk-relative: "One." 0-4, "Two" 5-8, "here." 9-14
  const words = [
    { char_start: 0, char_end: 4 },
    { char_start: 5, char_end: 8 },
    { char_start: 9, char_end: 14 },
  ];
  const wordsOf = () => words;

  it("finds the previous sentence", () => {
    expect(previousSentenceId(chunks, "s2")).toBe("s1");
    expect(previousSentenceId(chunks, "s1")).toBeNull();
    expect(previousSentenceId(chunks, null)).toBeNull();
  });
  it("maps a chunk-relative word to an offset in the sentence text", () => {
    expect(wordRangeInSentence(text, chunks, "s2", 2, wordsOf)).toEqual({ start: 4, end: 9 });
    expect(wordRangeInSentence(text, chunks, "s2", 1, wordsOf)).toEqual({ start: 0, end: 3 });
  });
  it("is null when unknown or outside the sentence", () => {
    expect(wordRangeInSentence(text, chunks, "s2", null, wordsOf)).toBeNull();
    expect(wordRangeInSentence(text, chunks, "s2", 9, wordsOf)).toBeNull();
    expect(wordRangeInSentence(text, chunks, "s2", 0, wordsOf)).toBeNull();
    expect(wordRangeInSentence(text, chunks, "s2", 1, () => undefined)).toBeNull();
  });
});
