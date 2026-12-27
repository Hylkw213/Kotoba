import { describe, expect, it } from "vitest";
import type { Block, BoxKind, DocumentText, Sentence } from "../api/types";
import { buildQuote, normalizeForSearch, searchBook } from "./bookSearch";

/** Builds a block whose `text` is the direct concatenation of its
 * sentences. Offsets start at 0 here; `placeInDocument` shifts them. */
function makeBlock(id: string, chapterId: string, page: number, sentenceTexts: string[], kind: BoxKind = "text"): Block {
  const sentences: Sentence[] = [];
  let offset = 0;
  for (const t of sentenceTexts) {
    sentences.push({ id: `${id}-s${sentences.length}`, block_id: id, char_start: offset, char_end: offset + t.length });
    offset += t.length;
  }
  const text = sentenceTexts.join("");
  return {
    id,
    chapter_id: chapterId,
    kind,
    page,
    skippable: false,
    text,
    char_start: 0,
    char_end: text.length,
    sentences,
  };
}

/** Lays blocks out one after another, as textpipe does: block and sentence
 * offsets count from the start of the DOCUMENT, not of their own block. */
function placeInDocument(blocks: Block[]): Block[] {
  let base = 0;
  return blocks.map((b) => {
    const placed = {
      ...b,
      char_start: base,
      char_end: base + b.text.length,
      sentences: b.sentences.map((s) => ({ ...s, char_start: base + s.char_start, char_end: base + s.char_end })),
    };
    base = placed.char_end + 1;
    return placed;
  });
}

function makeText(): DocumentText {
  const blocks = placeInDocument([
    // Chapter 1: one sentence matching a lowercase query in Title Case,
    // and one with accented text.
    makeBlock("b1", "c1", 1, ["Kotoba plays the words."]),
    makeBlock("b2", "c1", 1, ["The café was quiet.", "The cafe hummed."]),
    // An image block with no sentences must be skipped, not crash.
    {
      id: "b-img",
      chapter_id: "c1",
      kind: "image",
      page: 2,
      skippable: false,
      text: "",
      char_start: 0,
      char_end: 0,
      sentences: [],
      image_path: "images/x.jpg",
    } as Block,
    // Chapter 2: the query appears twice in one sentence (one hit) and
    // in two different sentences (two hits, document order).
    makeBlock("b3", "c2", 6, ["Kotoba and kotoba, twice.", "Nothing here."]),
    makeBlock("b4", "c2", 7, ["A second Kotoba line.", "Kotoba again at the end."]),
  ]);
  return {
    title: "Test Book",
    page_count: 12,
    chapters: [
      { id: "c1", index: 0, title: "One", level: 1, start_page: 1, block_ids: ["b1", "b2", "b-img"] },
      { id: "c2", index: 1, title: "Deux", level: 1, start_page: 6, block_ids: ["b3", "b4"] },
    ],
    blocks,
  } as DocumentText;
}

describe("normalizeForSearch", () => {
  it("case-folds and strips accents", () => {
    expect(normalizeForSearch("RÉSUMÉ")).toBe("resume");
    expect(normalizeForSearch("Naïve Café")).toBe("naive cafe");
  });

  // #283: the same letters as the phone's `foldForSearch`.
  it("folds letters NFD leaves whole, as the phone does", () => {
    expect(normalizeForSearch("Straße STRASSE")).toBe("strasse strasse");
    expect(normalizeForSearch("Æsop Œuvre Ørsted Łódź Đorđe Iı")).toBe("aesop oeuvre orsted lodz dorde ii");
  });

  it("keeps the letters of Japanese and Korean whole", () => {
    const text = { ...makeText(), blocks: placeInDocument([makeBlock("b1", "c1", 1, ["私はがくせいです。", "각하가 왔다."])]) } as DocumentText;
    expect(searchBook(text, "か").total).toBe(0);
    expect(searchBook(text, "각하").total).toBe(1);
    expect(searchBook(text, "하ᄀ").total).toBe(0);
    const { hits } = searchBook(text, "がくせい".normalize("NFD"));
    expect(hits[0].sentenceText.slice(hits[0].matchStart, hits[0].matchEnd)).toBe("がくせい");
  });

  it("finds a folded letter and highlights the original", () => {
    const text = {
      ...makeText(),
      blocks: placeInDocument([makeBlock("b1", "c1", 1, ["Vor dem Haus. ", "Die Straße war leer."])]),
    } as DocumentText;
    const { hits } = searchBook(text, "STRASSE");
    expect(hits).toHaveLength(1);
    expect(hits[0].sentenceText.slice(hits[0].matchStart, hits[0].matchEnd)).toBe("Straße");
  });
});

describe("searchBook", () => {
  it("matches case-insensitively", () => {
    const { hits } = searchBook(makeText(), "KOTOba");
    expect(hits.map((h) => h.sentenceId)).toEqual(["b1-s0", "b3-s0", "b4-s0", "b4-s1"]);
  });

  it("matches accent-insensitively in both directions", () => {
    // "CAFÉ" and "cafe" normalize to the same query, so both match the
    // accented AND the plain sentence.
    const accentedQuery = searchBook(makeText(), "CAFÉ");
    expect(accentedQuery.hits.map((h) => h.sentenceId)).toEqual(["b2-s0", "b2-s1"]);
    const plainQuery = searchBook(makeText(), "cafe");
    expect(plainQuery.hits.map((h) => h.sentenceId)).toEqual(["b2-s0", "b2-s1"]);
  });

  it("reports one hit per sentence, at its first match", () => {
    const { hits, total } = searchBook(makeText(), "kotoba");
    expect(total).toBe(4);
    const twice = hits.find((h) => h.sentenceId === "b3-s0")!;
    expect(twice.sentenceText).toBe("Kotoba and kotoba, twice.");
    expect(twice.sentenceText.slice(twice.matchStart, twice.matchEnd)).toBe("Kotoba");
  });

  it("keeps document order and chapter/page context", () => {
    const { hits } = searchBook(makeText(), "kotoba");
    expect(hits.map((h) => [h.sentenceId, h.chapterTitle, h.page])).toEqual([
      ["b1-s0", "One", 1],
      ["b3-s0", "Deux", 6],
      ["b4-s0", "Deux", 7],
      ["b4-s1", "Deux", 7],
    ]);
  });

  it("points the match span at the original casing and accenting", () => {
    const { hits } = searchBook(makeText(), "cafe");
    const first = hits.find((h) => h.sentenceId === "b2-s0")!;
    expect(first.sentenceText.slice(first.matchStart, first.matchEnd)).toBe("café");
    const second = hits.find((h) => h.sentenceId === "b2-s1")!;
    expect(second.sentenceText.slice(second.matchStart, second.matchEnd)).toBe("cafe");
  });

  it("finds text in every block, with the sentence's own text", () => {
    const text = makeText();
    for (const [query, id, sentence] of [
      ["plays", "b1-s0", "Kotoba plays the words."],
      ["quiet", "b2-s0", "The café was quiet."],
      ["hummed", "b2-s1", "The cafe hummed."],
      ["nothing", "b3-s1", "Nothing here."],
      ["again", "b4-s1", "Kotoba again at the end."],
    ]) {
      const { hits } = searchBook(text, query);
      expect(hits.map((h) => [h.sentenceId, h.sentenceText]), query).toEqual([[id, sentence]]);
    }
  });

  it("treats straight and curly apostrophes as the same", () => {
    const text = { ...makeText(), blocks: [makeBlock("b1", "c1", 0, ["I don\u2019t know.", "I don't care."])] };
    expect(searchBook(text, "don't").total).toBe(2);
    expect(searchBook(text, "don\u2019t").total).toBe(2);
  });

  it("matches multi-word phrases", () => {
    const { total } = searchBook(makeText(), "the cafe");
    expect(total).toBe(2);
  });

  it("returns nothing for empty or whitespace-only queries", () => {
    expect(searchBook(makeText(), "")).toEqual({ hits: [], total: 0 });
    expect(searchBook(makeText(), "   ")).toEqual({ hits: [], total: 0 });
  });

  it("returns nothing when the query occurs nowhere", () => {
    expect(searchBook(makeText(), "zebra")).toEqual({ hits: [], total: 0 });
  });

  it("caps the hits but reports the full total", () => {
    const { hits, total } = searchBook(makeText(), "kotoba", 2);
    expect(hits).toHaveLength(2);
    expect(total).toBe(4);
  });
});

describe("buildQuote", () => {
  it("keeps a short sentence whole, with no truncation flags", () => {
    const q = buildQuote("The café was quiet.", 4, 8);
    expect(q).toEqual({ before: "The ", match: "café", after: " was quiet.", truncatedBefore: false, truncatedAfter: false });
  });

  it("trims to word boundaries and flags truncation on a long sentence", () => {
    const text = "abcdefghij ".repeat(20).trim(); // 220 chars, space-separated 10-letter words
    const matchStart = 100;
    const matchEnd = 110;
    const q = buildQuote(text, matchStart, matchEnd);
    expect(q.match).toBe(text.slice(100, 110));
    expect(q.truncatedBefore).toBe(true);
    expect(q.truncatedAfter).toBe(true);
    // The before-part is the text right before the match, starting at a
    // whole word...
    expect(q.before).not.toBe("");
    expect(text.slice(0, matchStart).endsWith(q.before)).toBe(true);
    expect(text[matchStart - q.before.length - 1]).toBe(" ");
    // ...and the after-part ends right after a whole word (space or end).
    const afterEnd = matchEnd + q.after.length;
    expect(afterEnd === text.length || /\s/.test(text[afterEnd])).toBe(true);
    // 40/60-char windows, extended at most one word past (10-letter words).
    expect(q.before.length).toBeLessThanOrEqual(40 + 10);
    expect(q.after.length).toBeGreaterThanOrEqual(60);
    expect(q.after.length).toBeLessThanOrEqual(60 + 9);
  });

  it("does not cut a long word in half at the boundary", () => {
    const text = "word " + "x".repeat(80) + " tail";
    // Match right after the 80-x word: the 40-char before-window starts
    // inside that word, so the quote has the whole word or none of it.
    const q = buildQuote(text, 86, 90);
    expect(q.truncatedBefore).toBe(true);
    expect(text.slice(0, 86).endsWith(q.before)).toBe(true);
    expect(text[86 - q.before.length - 1]).toBe(" ");
  });

  it("quotes the words next to the match, not the start of the sentence", () => {
    const text =
      "It was the best of times, it was the worst of times, it was the age of wisdom, and there stood the old lighthouse.";
    const start = text.indexOf("lighthouse");
    const q = buildQuote(text, start, start + "lighthouse".length);
    expect(q.truncatedBefore).toBe(true);
    expect(q.before.endsWith("there stood the old ")).toBe(true);
  });
});
