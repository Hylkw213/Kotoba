import { describe, expect, it } from "vitest";
import type { Chunk } from "../api/types";
import { defaultStartChunk } from "./playerRuntime";

function chunk(index: number, sentence: string): Chunk {
  return {
    id: `c${index}`, index, chapter_id: "ch", block_id: `b${index}`, sentence_ids: [sentence],
    char_start: 0, char_end: 1, text: "x", normalized_text: "x", text_hash: "h",
    gap_before_ms: 0, is_heading: false,
  };
}
const chunks = [chunk(0, "s0"), chunk(1, "s1"), chunk(2, "s2")];
const prefs = { skip_captions: false, skip_footnotes: false, skip_tables: false, skip_front_matter: false, skip_references: false };

describe("defaultStartChunk", () => {
  it("starts at the chunk holding start_sentence_id", () => {
    expect(defaultStartChunk(chunks, new Map(), { ...prefs, start_sentence_id: "s2" })?.id).toBe("c2");
  });
  it("falls back to the first playable chunk when null or unresolvable", () => {
    expect(defaultStartChunk(chunks, new Map(), { ...prefs, start_sentence_id: null })?.id).toBe("c0");
    expect(defaultStartChunk(chunks, new Map(), { ...prefs, start_sentence_id: "nope" })?.id).toBe("c0");
    expect(defaultStartChunk(chunks, new Map(), prefs)?.id).toBe("c0");
  });
});
