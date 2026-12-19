import { describe, expect, it } from "vitest";
import type { Block, Chunk } from "../api/types";
import { chapterIdForChunk, chunkForSentence, hasPlayableAfter, isBlockSkipped } from "./textIndex";

function block(id: string, chapterId: string): Block {
  return {
    id,
    chapter_id: chapterId,
    kind: "text",
    skippable: false,
    char_start: 0,
    char_end: 10,
    text: "hello",
    sentences: [],
  } as unknown as Block;
}

function chunk(id: string, blockId: string): Chunk {
  return {
    id,
    index: 0,
    block_id: blockId,
    char_start: 0,
    char_end: 10,
    sentence_ids: [],
    gap_before_ms: 0,
  } as unknown as Chunk;
}

describe("isBlockSkipped", () => {
  function makeBlock(kind: Block["kind"], skippable: boolean): Block {
    return {
      id: "b1",
      chapter_id: "ch-1",
      kind,
      skippable,
      char_start: 0,
      char_end: 10,
      text: "hello",
      sentences: [],
    } as unknown as Block;
  }

  const doc = { skip_captions: false, skip_footnotes: false, skip_tables: false, skip_front_matter: false, skip_references: false };

  it("returns false for an undefined block", () => {
    expect(isBlockSkipped(undefined, doc)).toBe(false);
  });

  it("returns false for a non-skippable block regardless of toggles", () => {
    expect(isBlockSkipped(makeBlock("footnote", false), { ...doc, skip_footnotes: true })).toBe(false);
  });

  it("skips 'credit' blocks by the global skip_credits setting (default on), not doc toggles", () => {
    const credit = makeBlock("credit", true);
    expect(isBlockSkipped(credit, doc)).toBe(true);
    expect(isBlockSkipped(credit, { ...doc, skip_credits: true })).toBe(true);
    expect(isBlockSkipped(credit, { ...doc, skip_credits: false })).toBe(false);
    expect(isBlockSkipped(credit, { ...doc, skip_captions: false, skip_credits: undefined })).toBe(true);
  });

  it("gates 'metadata' (front matter) by its own skip_front_matter toggle, not skip_footnotes", () => {
    const metadataBlock = makeBlock("metadata", true);
    expect(isBlockSkipped(metadataBlock, { ...doc, skip_front_matter: false })).toBe(false);
    expect(isBlockSkipped(metadataBlock, { ...doc, skip_front_matter: true })).toBe(true);
    // Not gated by the other toggles.
    expect(
      isBlockSkipped(metadataBlock, { ...doc, skip_captions: true, skip_tables: true, skip_footnotes: true }),
    ).toBe(false);
  });

  it("still gates 'footnote' by skip_footnotes", () => {
    const footnoteBlock = makeBlock("footnote", true);
    expect(isBlockSkipped(footnoteBlock, { ...doc, skip_footnotes: false })).toBe(false);
    expect(isBlockSkipped(footnoteBlock, { ...doc, skip_footnotes: true })).toBe(true);
    // Not gated by skip_front_matter.
    expect(isBlockSkipped(footnoteBlock, { ...doc, skip_front_matter: true })).toBe(false);
  });

  it("gates 'reference' by skip_references alone", () => {
    const entry = makeBlock("reference", true);
    expect(isBlockSkipped(entry, { ...doc, skip_references: true })).toBe(true);
    expect(isBlockSkipped(entry, { ...doc, skip_footnotes: true, skip_front_matter: true })).toBe(false);
  });

  it("gates 'caption'/'table' by their own toggles, not skip_footnotes/skip_front_matter", () => {
    expect(isBlockSkipped(makeBlock("caption", true), { ...doc, skip_captions: true })).toBe(true);
    expect(isBlockSkipped(makeBlock("table", true), { ...doc, skip_tables: true })).toBe(true);
    expect(isBlockSkipped(makeBlock("caption", true), { ...doc, skip_footnotes: true })).toBe(false);
    expect(isBlockSkipped(makeBlock("caption", true), { ...doc, skip_front_matter: true })).toBe(false);
  });
});

describe("chapterIdForChunk", () => {
  it("resolves the chapter via the chunk's block", () => {
    const blockMap = new Map([["b1", block("b1", "ch-1")]]);
    expect(chapterIdForChunk(chunk("c1", "b1"), blockMap)).toBe("ch-1");
  });

  it("returns null for an undefined chunk (e.g. a stale/unknown chunk id)", () => {
    const blockMap = new Map([["b1", block("b1", "ch-1")]]);
    expect(chapterIdForChunk(undefined, blockMap)).toBeNull();
  });

  it("returns null when the chunk's block isn't in the map", () => {
    const blockMap = new Map<string, Block>();
    expect(chapterIdForChunk(chunk("c1", "b1"), blockMap)).toBeNull();
  });
});

describe("hasPlayableAfter", () => {
  function skippableBlock(id: string, chapterId: string): Block {
    return {
      id,
      chapter_id: chapterId,
      kind: "caption",
      skippable: true,
      char_start: 0,
      char_end: 10,
      text: "hello",
      sentences: [],
    } as unknown as Block;
  }

  function chunkWithIndex(id: string, blockId: string, index: number): Chunk {
    return {
      id,
      index,
      block_id: blockId,
      char_start: 0,
      char_end: 10,
      sentence_ids: [],
      gap_before_ms: 0,
    } as unknown as Chunk;
  }

  it("returns true when current chunk is skipped and a playable chunk follows", () => {
    const chunks = [
      chunkWithIndex("c1", "b1", 0),
      chunkWithIndex("c2", "b2", 1), // skipped
      chunkWithIndex("c3", "b3", 2),
    ];
    const blockMap = new Map([
      ["b1", block("b1", "ch-1")],
      ["b2", skippableBlock("b2", "ch-1")],
      ["b3", block("b3", "ch-1")],
    ]);
    const doc = { skip_captions: true, skip_footnotes: false, skip_tables: false, skip_front_matter: false, skip_references: false };
    expect(hasPlayableAfter(chunks, blockMap, doc, "c2")).toBe(true);
  });

  it("returns false when current chunk is skipped and only skipped chunks follow", () => {
    const chunks = [
      chunkWithIndex("c1", "b1", 0),
      chunkWithIndex("c2", "b2", 1), // skipped
      chunkWithIndex("c3", "b3", 2), // skipped
    ];
    const blockMap = new Map([
      ["b1", block("b1", "ch-1")],
      ["b2", skippableBlock("b2", "ch-1")],
      ["b3", skippableBlock("b3", "ch-1")],
    ]);
    const doc = { skip_captions: true, skip_footnotes: false, skip_tables: false, skip_front_matter: false, skip_references: false };
    expect(hasPlayableAfter(chunks, blockMap, doc, "c2")).toBe(false);
  });

  it("returns false for the last playable chunk", () => {
    const chunks = [
      chunkWithIndex("c1", "b1", 0),
      chunkWithIndex("c2", "b2", 1),
      chunkWithIndex("c3", "b3", 2), // skipped, no playable after
    ];
    const blockMap = new Map([
      ["b1", block("b1", "ch-1")],
      ["b2", block("b2", "ch-1")],
      ["b3", skippableBlock("b3", "ch-1")],
    ]);
    const doc = { skip_captions: true, skip_footnotes: false, skip_tables: false, skip_front_matter: false, skip_references: false };
    expect(hasPlayableAfter(chunks, blockMap, doc, "c2")).toBe(false);
  });

  it("returns false for an unknown chunk id", () => {
    const chunks = [
      chunkWithIndex("c1", "b1", 0),
      chunkWithIndex("c2", "b2", 1),
    ];
    const blockMap = new Map([
      ["b1", block("b1", "ch-1")],
      ["b2", block("b2", "ch-1")],
    ]);
    const doc = { skip_captions: false, skip_footnotes: false, skip_tables: false, skip_front_matter: false, skip_references: false };
    expect(hasPlayableAfter(chunks, blockMap, doc, "c99")).toBe(false);
  });

  it("returns true for a normal middle chunk with playable chunks after", () => {
    const chunks = [
      chunkWithIndex("c1", "b1", 0),
      chunkWithIndex("c2", "b2", 1),
      chunkWithIndex("c3", "b3", 2),
    ];
    const blockMap = new Map([
      ["b1", block("b1", "ch-1")],
      ["b2", block("b2", "ch-1")],
      ["b3", block("b3", "ch-1")],
    ]);
    const doc = { skip_captions: false, skip_footnotes: false, skip_tables: false, skip_front_matter: false, skip_references: false };
    expect(hasPlayableAfter(chunks, blockMap, doc, "c2")).toBe(true);
  });
});

describe("chunkForSentence", () => {
  const withSentences = (id: string, ids: string[]): Chunk =>
    ({ ...chunk(id, "b1"), sentence_ids: ids }) as Chunk;

  it("finds the chunk containing a sentence, or undefined", () => {
    const chunks = [withSentences("c0", ["s0", "s1"]), withSentences("c1", ["s2"])];
    expect(chunkForSentence(chunks, "s1")?.id).toBe("c0");
    expect(chunkForSentence(chunks, "s2")?.id).toBe("c1");
    expect(chunkForSentence(chunks, "nope")).toBeUndefined();
    expect(chunkForSentence([], "s0")).toBeUndefined();
  });

  it("returns the first chunk when a sentence id is listed twice", () => {
    const chunks = [withSentences("c0", ["s0"]), withSentences("c1", ["s0"])];
    expect(chunkForSentence(chunks, "s0")?.id).toBe("c0");
  });

  it("builds its index once per chunks array, and a new array gets a fresh index", () => {
    let reads = 0;
    const counted = withSentences("c0", []);
    Object.defineProperty(counted, "sentence_ids", {
      get() {
        reads++;
        return ["s0"];
      },
    });
    const chunks = [counted];
    chunkForSentence(chunks, "s0");
    chunkForSentence(chunks, "s0");
    chunkForSentence(chunks, "x");
    expect(reads).toBe(1);
    expect(chunkForSentence([withSentences("c9", ["s0"])], "s0")?.id).toBe("c9");
  });
});
