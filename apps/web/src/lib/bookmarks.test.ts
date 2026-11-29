import { describe, expect, it } from "vitest";
import type { Bookmark, DocumentText } from "../api/types";
import { bookmarksToMarkdown, coveredSentenceIds, notesFileName, sentenceOrder, sentenceText, sortByPosition } from "./bookmarks";

function block(id: string, text: string, start: number, sentences: [number, number][]) {
  return {
    id, chapter_id: "c", kind: "text" as const, page: 1, skippable: false, text,
    char_start: start, char_end: start + text.length,
    sentences: sentences.map(([a, b], i) => ({ id: `${id}:s${i}`, block_id: id, char_start: start + a, char_end: start + b })),
  };
}
const TEXT: DocumentText = {
  title: "T", page_count: 1,
  chapters: [{ id: "c", index: 0, title: "One", level: 1, start_page: 1, block_ids: ["b0", "b1"] }],
  blocks: [block("b0", "Aa one. Bb two.", 0, [[0, 7], [8, 15]]), block("b1", "Cc three.", 17, [[0, 9]])],
};
const bm = (o: Partial<Bookmark>): Bookmark => ({
  id: "x", document_id: "d", sentence_id: "b0:s0", offset_s: 0, end_sentence_id: null, quote: "Aa one.",
  chapter_title: "One", note: null, lost: false, created_at: "2026-11-01T00:00:00Z", updated_at: "", deleted_at: null, ...o,
});

describe("bookmark helpers", () => {
  const order = sentenceOrder(TEXT);
  it("orders by position, lost last", () => {
    const a = bm({ id: "a", sentence_id: "b1:s0" });
    const b = bm({ id: "b", sentence_id: "b0:s1" });
    const c = bm({ id: "c", sentence_id: "b0:s0", lost: true });
    expect(sortByPosition([a, b, c], order).map((x) => x.id)).toEqual(["b", "a", "c"]);
  });
  it("reads a sentence's text with block-relative offsets", () => {
    expect(sentenceText(TEXT, "b1:s0")).toBe("Cc three.");
    expect(sentenceText(TEXT, "b0:s1")).toBe("Bb two.");
    expect(sentenceText(TEXT, "nope")).toBe("");
  });
  it("covers a range's sentences", () => {
    expect(coveredSentenceIds(bm({ end_sentence_id: "b1:s0" }), TEXT, order)).toEqual(["b0:s0", "b0:s1", "b1:s0"]);
    expect(coveredSentenceIds(bm({}), TEXT, order)).toEqual(["b0:s0"]);
    expect(coveredSentenceIds(bm({ end_sentence_id: "gone" }), TEXT, order)).toEqual(["b0:s0"]);
  });
  it("exports Markdown grouped by chapter", () => {
    const md = bookmarksToMarkdown("My Book", [
      bm({ id: "2", sentence_id: "b1:s0", quote: "Cc three.", note: "good one" }),
      bm({ id: "1", sentence_id: "b0:s0" }),
      bm({ id: "3", sentence_id: "b0:s1", quote: "Bb two.", lost: true, chapter_title: null }),
    ], order);
    expect(md).toBe(
      "# My Book\n\n## One\n\n> Aa one.\n\n> Cc three.\n\ngood one\n\n## Passages not found\n\n> Bb two.\n\n_(This passage could not be found after the book was re-extracted.)_\n",
    );
  });
  it("keeps a lost bookmark inside its chapter without repeating the heading", () => {
    const md = bookmarksToMarkdown("B", [
      bm({ id: "1", sentence_id: "b0:s0" }),
      bm({ id: "2", sentence_id: "b0:s1", quote: "Lost.", lost: true }),
      bm({ id: "3", sentence_id: "b1:s0", quote: "Cc three.", chapter_title: "Two" }),
    ], order);
    expect(md.match(/## One/g)).toHaveLength(1);
    expect(md.indexOf("> Lost.")).toBeLessThan(md.indexOf("## Two"));
    expect(md).not.toContain("Passages not found");
  });
  it("makes a safe file name", () => {
    expect(notesFileName('A/B: "C"')).toBe("A B C - notes.md");
    expect(notesFileName("")).toBe("Book - notes.md");
  });
});
