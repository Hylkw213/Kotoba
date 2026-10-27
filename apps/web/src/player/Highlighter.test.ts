import { afterEach, describe, expect, it, vi } from "vitest";
import {
  binarySearchWord,
  computeHighlight,
  findSentenceForGlobalOffset,
  Highlighter,
  type SentenceRange,
} from "./Highlighter";
import type { WordTiming } from "../api/types";

function word(w: string, s: number, e: number, char_start: number, char_end: number): WordTiming {
  return { w, s, e, char_start, char_end };
}

describe("binarySearchWord", () => {
  const words = [word("The", 0, 0.3, 0, 3), word("quick", 0.3, 0.7, 4, 9), word("fox", 0.7, 1.1, 10, 13)];

  it("returns -1 before the first word", () => {
    expect(binarySearchWord(words, -0.1)).toBe(-1);
  });

  it("finds the word whose start time is <= t", () => {
    expect(binarySearchWord(words, 0)).toBe(0);
    expect(binarySearchWord(words, 0.5)).toBe(1);
    expect(binarySearchWord(words, 0.7)).toBe(2);
    expect(binarySearchWord(words, 10)).toBe(2); // past the end -> last word
  });

  it("returns -1 for an empty word list", () => {
    expect(binarySearchWord([], 1)).toBe(-1);
  });
});

describe("findSentenceForGlobalOffset", () => {
  const sentences: SentenceRange[] = [
    { id: "s1", charStart: 0, charEnd: 20 },
    { id: "s2", charStart: 20, charEnd: 45 },
    { id: "s3", charStart: 45, charEnd: 60 },
  ];

  it("finds the sentence containing the offset", () => {
    expect(findSentenceForGlobalOffset(sentences, 5)).toBe("s1");
    expect(findSentenceForGlobalOffset(sentences, 20)).toBe("s2"); // boundary is inclusive on start
    expect(findSentenceForGlobalOffset(sentences, 44)).toBe("s2");
    expect(findSentenceForGlobalOffset(sentences, 59)).toBe("s3");
  });

  it("returns null outside all ranges", () => {
    expect(findSentenceForGlobalOffset(sentences, 60)).toBeNull();
    expect(findSentenceForGlobalOffset(sentences, -1)).toBeNull();
  });
});

describe("computeHighlight", () => {
  // chunk.char_start = 100 (global offset of this chunk's text); word
  // char_start/char_end are chunk-relative per the M3 contract.
  const chunk = { id: "c1", charStart: 100 };
  const sentenceRanges: SentenceRange[] = [
    { id: "s1", charStart: 100, charEnd: 130 }, // "The quick fox jumps."
    { id: "s2", charStart: 130, charEnd: 160 }, // next sentence
  ];
  const words: WordTiming[] = [
    word("The", 0, 0.3, 0, 3),
    word("quick", 0.3, 0.7, 4, 9),
    word("fox", 0.7, 1.0, 10, 13), // still within s1 (global 110-113)
    word("jumps", 1.0, 1.4, 14, 19),
    word("Next", 1.5, 1.9, 30, 34), // global 130-134 -> s2
  ];

  it("maps a word offset to its (global) sentence via chunk.charStart + word.char_start", () => {
    const result = computeHighlight({
      chunk,
      offsetS: 0.8,
      words,
      timingSource: "native",
      sentenceRanges,
      chunkDurationS: 2,
    });
    expect(result.wordIndex).toBe(2); // "fox"
    expect(result.sentenceId).toBe("s1");
  });

  it("crosses into the next sentence once the word's global offset moves past it", () => {
    const result = computeHighlight({
      chunk,
      offsetS: 1.6,
      words,
      timingSource: "native",
      sentenceRanges,
      chunkDurationS: 2,
    });
    expect(result.wordIndex).toBe(4); // "Next"
    expect(result.sentenceId).toBe("s2");
  });

  it("falls back to sentence-level interpolation when timing_source is 'none'", () => {
    const result = computeHighlight({
      chunk,
      offsetS: 1, // half of a 2s chunk
      words: [],
      timingSource: "none",
      sentenceRanges, // s1 len 30, s2 len 30 -> halfway lands right at the boundary
      chunkDurationS: 2,
    });
    expect(result.wordIndex).toBeNull();
    expect(["s1", "s2"]).toContain(result.sentenceId);
  });

  it("falls back to sentence-level interpolation when words is empty even with a timing_source", () => {
    const result = computeHighlight({
      chunk,
      offsetS: 0.1,
      words: [],
      timingSource: "aligned",
      sentenceRanges,
      chunkDurationS: 2,
    });
    expect(result.wordIndex).toBeNull();
    expect(result.sentenceId).toBe("s1"); // near the start
  });
});

afterEach(() => {
  vi.useRealTimers();
});

describe("Highlighter", () => {
  it("throttles onUpdate to when (sentenceId, wordIndex) actually changes", () => {
    const updates: Array<[string, string | null, number | null]> = [];
    const chunkInfo = { id: "c1", charStart: 0 };
    const sentenceRanges: SentenceRange[] = [{ id: "s1", charStart: 0, charEnd: 20 }];
    const words: WordTiming[] = [word("Hi", 0, 1, 0, 2), word("there", 1, 2, 3, 8)];

    let offsetS = 0;
    const highlighter = new Highlighter({
      engine: {
        currentPosition: () => ({ chunkId: "c1", offsetS }),
        getChunkTiming: () => ({ ctxStart: 0, duration: 2 }),
      },
      getChunkInfo: () => chunkInfo,
      getWordTimings: () => words,
      getTimingSource: () => "native",
      getSentenceRanges: () => sentenceRanges,
      onUpdate: (chunkId, result) => updates.push([chunkId, result.sentenceId, result.wordIndex]),
    });

    highlighter.tick(); // word 0
    offsetS = 0.5;
    highlighter.tick(); // still word 0 -> no new update
    offsetS = 1.2;
    highlighter.tick(); // word 1 -> update

    expect(updates).toEqual([
      ["c1", "s1", 0],
      ["c1", "s1", 1],
    ]);
  });

  it("does nothing when the engine has no current position", () => {
    const updates: unknown[] = [];
    const highlighter = new Highlighter({
      engine: { currentPosition: () => null, getChunkTiming: () => undefined },
      getChunkInfo: () => undefined,
      getWordTimings: () => undefined,
      getTimingSource: () => undefined,
      getSentenceRanges: () => [],
      onUpdate: (...args) => updates.push(args),
    });
    highlighter.tick();
    expect(updates).toEqual([]);
  });

  it("keeps ticking when requestAnimationFrame never fires (hidden/occluded window)", () => {
    // Chromium stops rAF entirely for a hidden or occluded window, but the
    // audio keeps playing. The playhead updates that drive the Prefetcher's
    // priority requests and the saved reading position ride on this tick,
    // so it must not depend on rAF alone -- otherwise gpu_mode="balanced"
    // never hears about the playhead moving and never refills.
    vi.useFakeTimers();
    const updates: string[] = [];
    let chunkId = "c1";
    const highlighter = new Highlighter({
      engine: {
        currentPosition: () => ({ chunkId, offsetS: 0.5 }),
        getChunkTiming: () => ({ ctxStart: 0, duration: 2 }),
      },
      getChunkInfo: (id) => ({ id, charStart: 0 }),
      getWordTimings: () => [word("Hi", 0, 1, 0, 2)],
      getTimingSource: () => "native",
      getSentenceRanges: () => [{ id: "s1", charStart: 0, charEnd: 20 }],
      onUpdate: (id) => updates.push(id),
      raf: () => 1, // a rAF that never calls back
      caf: () => {},
    });
    highlighter.start();
    vi.advanceTimersByTime(1500);
    chunkId = "c2";
    vi.advanceTimersByTime(1500);
    highlighter.stop();
    expect(updates).toContain("c1");
    expect(updates).toContain("c2");
    const n = updates.length;
    vi.advanceTimersByTime(5000);
    expect(updates.length).toBe(n); // stop() also stops the fallback timer
  });
});
