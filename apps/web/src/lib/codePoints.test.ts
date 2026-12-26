import { describe, expect, it } from "vitest";
import type { ChapterWords } from "../api/learning";
import type { Block, Chunk, DocumentText, WordTiming } from "../api/types";
import { chapterWordsInUnits, chunksInUnits, matchesInUnits, textInUnits, wordsInUnits } from "./codePoints";

const len = (s: string) => [...s].length;

/** A block as the api makes it: every offset in code points. */
function block(id: string, start: number, sentences: string[]): Block {
  const text = sentences.join(" ");
  let at = start;
  return {
    id, chapter_id: "c1", kind: "text", page: 0, skippable: false, text,
    char_start: start,
    char_end: start + len(text),
    sentences: sentences.map((s, i) => {
      const from = at;
      at += len(s) + 1;
      return { id: `${id}:s${i}`, block_id: id, char_start: from, char_end: from + len(s) };
    }),
  };
}

function book(...paragraphs: string[][]): DocumentText {
  let at = 0;
  const blocks = paragraphs.map((p, i) => {
    const b = block(`b${i}`, at, p);
    at = b.char_end + 2;
    return b;
  });
  return { title: "T", page_count: 1, chapters: [], blocks };
}

function chunk(b: Block, s: number): Chunk {
  const { id, char_start, char_end } = b.sentences[s];
  return {
    id: `${b.id}:${s}`, index: 0, chapter_id: "c1", block_id: b.id, sentence_ids: [id], char_start, char_end,
    text: [...b.text].slice(char_start - b.char_start, char_end - b.char_start).join(""),
    normalized_text: "", text_hash: "", gap_before_ms: 0, is_heading: false,
  };
}

const PARAGRAPHS = [
  ["Sin emoji."],
  ["😀😀😀", "Hola amigo.", "Veo la 😀 casa grande.", "Ella come pan."],
  ["Otra.", "Más 𠮷 texto.", "Fin."],
];

describe("textInUnits / chunksInUnits (#353)", () => {
  const raw = book(...PARAGRAPHS);
  const text = textInUnits(raw);

  it("cuts every sentence where it stands, also in the blocks after an emoji", () => {
    expect(
      text.blocks.map((b) =>
        b.sentences.map((s) => b.text.slice(s.char_start - b.char_start, s.char_end - b.char_start)),
      ),
    ).toEqual(PARAGRAPHS);
  });

  it("keeps the blocks apart, as long as their text", () => {
    for (const b of text.blocks) expect(b.char_end - b.char_start).toBe(b.text.length);
    expect(text.blocks[2].char_start).toBe(text.blocks[1].char_end + 2);
  });

  it("gives a chunk the range of its sentence", () => {
    const chunks = raw.blocks.flatMap((b) => b.sentences.map((_, i) => chunk(b, i)));
    const sentences = text.blocks.flatMap((b) => b.sentences);
    expect(chunksInUnits(chunks, text).map((c) => [c.char_start, c.char_end])).toEqual(
      sentences.map((s) => [s.char_start, s.char_end]),
    );
  });

  it("moves italics, which count from the start of their block", () => {
    const [b] = book(["😀 Hola amigo."]).blocks;
    const italic = { ...b, emphasis: [{ start: 2, end: 6, style: "italic" as const }] };
    const moved = textInUnits({ ...raw, blocks: [italic] }).blocks[0];
    expect(moved.text.slice(moved.emphasis![0].start, moved.emphasis![0].end)).toBe("Hola");
  });

  it("returns a book without such characters as it is", () => {
    const plain = book(["Hola.", "夏天，一只。"]);
    const chunks = [chunk(plain.blocks[0], 1)];
    expect(textInUnits(plain)).toBe(plain);
    expect(chunksInUnits(chunks, plain)).toBe(chunks);
  });
});

describe("wordsInUnits", () => {
  it("moves the words after an emoji in the chunk", () => {
    const words: WordTiming[] = [{ w: "Hola", s: 0, e: 1, char_start: 2, char_end: 6 }];
    const [w] = wordsInUnits(words, "😀 Hola");
    expect("😀 Hola".slice(w.char_start, w.char_end)).toBe("Hola");
    expect(wordsInUnits(words, "a Hola")).toBe(words);
    expect(wordsInUnits(words, undefined)).toBe(words);
  });
});

describe("the words of a book to learn with", () => {
  it("are the words after an emoji", () => {
    const text = textInUnits(book(["😀 Hola amigo.", "Veo 😀 la casa."], ["Fin."]));
    const words = {
      language: "es",
      lemmas: ["amigo", "casa", "fin"],
      sentences: { "b0:s0": [[7, 12, 0, null]], "b0:s1": [[9, 13, 1, null, "name"]], "b1:s0": [[0, 3, 2, null]] },
    } as ChapterWords;
    const { sentences } = chapterWordsInUnits(words, text);
    const said = text.blocks.flatMap((b) =>
      b.sentences.flatMap((s) => sentences[s.id].map(([from, to]) => b.text.slice(s.char_start - b.char_start + from, s.char_start - b.char_start + to))),
    );
    expect(said).toEqual(["amigo", "casa", "Fin"]);
    expect(sentences["b0:s1"][0][4]).toBe("name");
    expect(chapterWordsInUnits(words, null)).toBe(words);
  });

  it("are matched with the translation's", () => {
    const [[[start, from, to]]] = matchesInUnits([[[2, 6, 11, 1]]], ["😀 casa"], "A 😀 😀 house");
    expect(start).toBe(3);
    expect("A 😀 😀 house".slice(from, to)).toBe("house");
  });
});
