import { beforeEach, describe, expect, it } from "vitest";
import { useReaderStore } from "../store/reader";
import type { Chunk, Document, DocumentText } from "../api/types";
import { getSkipState, isChunkSkipped } from "./playerRuntime";

// One front-matter block (skippable, kind "metadata") and one body block.
const sent = (id: string, block: string) => ({ id, block_id: block, char_start: 0, char_end: 4 });
const text = {
  title: "d",
  page_count: 1,
  chapters: [{ id: "ch1", index: 0, title: "One", level: 1, start_page: 0, block_ids: ["front", "body"] }],
  blocks: [
    { id: "front", chapter_id: "ch1", kind: "metadata", page: 0, skippable: true, text: "", char_start: 0, char_end: 4, sentences: [sent("s0", "front")] },
    { id: "body", chapter_id: "ch1", kind: "text", page: 0, skippable: false, text: "", char_start: 4, char_end: 8, sentences: [sent("s1", "body")] },
  ],
} as unknown as DocumentText;
const mk = (id: string, index: number, block: string): Chunk =>
  ({ id, index, chapter_id: "ch1", block_id: block, sentence_ids: [`${id}-s`], char_start: index * 4, char_end: index * 4 + 4,
    text: "abcd", normalized_text: "abcd", text_hash: id, gap_before_ms: 0, is_heading: false }) as Chunk;
const front = mk("c0", 0, "front");
const body = mk("c1", 1, "body");
const docFor = (id: string, skipFront: boolean) =>
  ({ id, status: "ready", speed: 1, skip_captions: false, skip_footnotes: false, skip_tables: false,
    skip_front_matter: skipFront, skip_references: false }) as unknown as Document;

function open(id: string, skipFront = true) {
  useReaderStore.setState({ currentDocId: id, currentDoc: docFor(id, skipFront), text, chunks: [front, body], settings: null } as never);
}

describe("skip state while a document reloads", () => {
  beforeEach(() => open("d1"));

  it("skips front matter for an open document", () => {
    expect(isChunkSkipped(front)).toBe(true);
    expect(isChunkSkipped(body)).toBe(false);
  });

  it("keeps the last known skip set while the same document's doc or text is briefly null", () => {
    expect(isChunkSkipped(front)).toBe(true); // records the complete state
    useReaderStore.setState({ currentDoc: null } as never); // re-open in progress
    expect(isChunkSkipped(front)).toBe(true);
    useReaderStore.setState({ currentDoc: docFor("d1", true), text: null } as never); // text refreshing
    expect(isChunkSkipped(front)).toBe(true);
  });

  it("follows a real change to the skip toggles", () => {
    expect(isChunkSkipped(front)).toBe(true);
    useReaderStore.setState({ currentDoc: docFor("d1", false) } as never);
    expect(isChunkSkipped(front)).toBe(false);
  });

  it("does not carry one document's skip set over to another", () => {
    expect(isChunkSkipped(front)).toBe(true);
    useReaderStore.setState({ currentDocId: "d2", currentDoc: null, text: null } as never);
    expect(isChunkSkipped(front)).toBe(false); // d2 not loaded yet: nothing known
    useReaderStore.setState({ currentDocId: null } as never);
    expect(getSkipState()).toBeNull();
  });
});
