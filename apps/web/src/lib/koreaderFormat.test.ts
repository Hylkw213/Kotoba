import { describe, it, expect } from "vitest";
import {
  exportPositionAsJSON,
  exportPositionAsLua,
  importPositionFromJSON,
  importPositionFromLua,
  calculateProgress,
  findPositionInText,
  getPositionFilename,
} from "./koreaderFormat";
import type { DocumentText, Chunk } from "../api/types";

describe("koreaderFormat", () => {
  const mockText = {
    title: "Test Book",
    page_count: 100,
    chapters: [
      { id: "ch1", title: "Chapter 1", index: 0, level: 1, start_page: 0, block_ids: ["block1"] },
      { id: "ch2", title: "Chapter 2", index: 1, level: 1, start_page: 10, block_ids: ["block2"] },
    ],
    blocks: [
      {
        id: "block1",
        chapter_id: "ch1",
        kind: "text" as const,
        page: 0,
        skippable: false,
        text: "First chapter text.",
        char_start: 0,
        char_end: 18,
        sentences: [
          { id: "sent1", block_id: "block1", char_start: 0, char_end: 18 },
        ],
      },
      {
        id: "block2",
        chapter_id: "ch2",
        kind: "text" as const,
        page: 10,
        skippable: false,
        text: "Second chapter text.",
        char_start: 0,
        char_end: 20,
        sentences: [
          { id: "sent2", block_id: "block2", char_start: 0, char_end: 20 },
        ],
      },
    ],
  } as DocumentText;

  const mockChunks: Chunk[] = [];

  describe("findPositionInText", () => {
    it("returns first chapter when no sentence ID provided", () => {
      const result = findPositionInText(mockText, mockChunks, null);
      expect(result).not.toBeNull();
      expect(result?.chapterIndex).toBe(0);
      expect(result?.chapter.id).toBe("ch1");
    });

    it("finds the correct chapter for a sentence ID", () => {
      const result = findPositionInText(mockText, mockChunks, "sent2");
      expect(result).not.toBeNull();
      expect(result?.chapterIndex).toBe(1);
      expect(result?.chapter.id).toBe("ch2");
      expect(result?.sentence?.id).toBe("sent2");
    });

    it("returns null for unknown sentence ID", () => {
      const result = findPositionInText(mockText, mockChunks, "unknown");
      expect(result).toBeNull();
    });
  });

  describe("calculateProgress", () => {
    it("returns base progress for first chapter without sentence", () => {
      const progress = calculateProgress(mockText, 0, undefined);
      expect(progress).toBe(0); // First chapter
    });

    it("returns between 0 and 1 for middle chapters", () => {
      const progress = calculateProgress(mockText, 1, undefined);
      expect(progress).toBeGreaterThan(0);
      expect(progress).toBeLessThanOrEqual(1);
    });

    it("handles empty chapters gracefully", () => {
      const emptyText = { ...mockText, chapters: [] } as DocumentText;
      const progress = calculateProgress(emptyText, 0, undefined);
      expect(progress).toBe(0);
    });
  });

  describe("exportPositionAsJSON", () => {
    it("exports valid KOReader JSON position", () => {
      const position = exportPositionAsJSON(mockText, mockChunks, "Test Book", "sent1", 10);

      expect(position.version).toBe("1.0");
      expect(position.title).toBe("Test Book");
      expect(position.chapter_title).toBe("Chapter 1");
      expect(position.chapter_index).toBe(0);
      expect(position.sentence_id).toBe("sent1");
      expect(position.offset_s).toBe(10);
      expect(position.progress).toBeGreaterThanOrEqual(0);
      expect(position.progress).toBeLessThanOrEqual(1);
      expect(position.timestamp).toMatch(/^\d{4}-\d{2}-\d{2}T/);
    });

    it("exports position for second chapter", () => {
      const position = exportPositionAsJSON(mockText, mockChunks, "Test Book", "sent2", 5);

      expect(position.chapter_index).toBe(1);
      expect(position.chapter_title).toBe("Chapter 2");
      expect(position.sentence_id).toBe("sent2");
    });
  });

  describe("exportPositionAsLua", () => {
    it("exports valid Lua bookmark format", () => {
      const lua = exportPositionAsLua(mockText, mockChunks, "Test Book", "sent1", 10);

      expect(lua).toContain("page = 1"); // 1-based indexing
      expect(lua).toContain('highlighted_text = "Chapter 1"');
      expect(lua).toContain("time =");
      expect(lua).toContain("{");
      expect(lua).toContain("}");
    });

    it("uses 1-based chapter indexing", () => {
      const lua1 = exportPositionAsLua(mockText, mockChunks, "Test Book", "sent1", 0);
      expect(lua1).toContain("page = 1");

      const lua2 = exportPositionAsLua(mockText, mockChunks, "Test Book", "sent2", 0);
      expect(lua2).toContain("page = 2");
    });
  });

  describe("importPositionFromJSON", () => {
    it("imports valid JSON position", () => {
      const json = {
        chapter_index: 0,
        sentence_id: "sent1",
        offset_s: 10,
      };

      const result = importPositionFromJSON(mockText, mockChunks, json);

      expect(result).not.toBeNull();
      expect(result?.sentenceId).toBe("sent1");
      expect(result?.offsetS).toBe(10);
    });

    it("falls back to chapter-based import without sentence ID", () => {
      const json = {
        chapter_index: 1,
        offset_s: 0,
      };

      const result = importPositionFromJSON(mockText, mockChunks, json);

      expect(result).not.toBeNull();
      expect(result?.sentenceId).toBe("sent2"); // First sentence in chapter 2
    });

    it("returns null for invalid JSON", () => {
      const result1 = importPositionFromJSON(mockText, mockChunks, null);
      expect(result1).toBeNull();

      const result2 = importPositionFromJSON(mockText, mockChunks, "invalid");
      expect(result2).toBeNull();
    });
  });

  describe("importPositionFromLua", () => {
    it("parses Lua bookmark format", () => {
      const lua = `{
        page = 1,
        time = "2024-01-01T12:00:00Z",
        highlighted_text = "Chapter 1",
      }`;

      const result = importPositionFromLua(mockText, lua);

      expect(result).not.toBeNull();
      expect(result?.sentenceId).toBe("sent1");
    });

    it("handles 1-based page indexing", () => {
      const lua2 = `{
        page = 2,
        time = "2024-01-01T12:00:00Z",
      }`;

      const result = importPositionFromLua(mockText, lua2);

      expect(result).not.toBeNull();
      expect(result?.sentenceId).toBe("sent2"); // Second chapter
    });

    it("returns null for invalid Lua", () => {
      const result = importPositionFromLua(mockText, "invalid lua");
      expect(result).toBeNull();
    });

    it("clamps page index to valid range", () => {
      const luaOutOfRange = "{ page = 999 }";
      const result = importPositionFromLua(mockText, luaOutOfRange);

      // Should still return something, clamped to last chapter
      expect(result).not.toBeNull();
    });
  });

  describe("getPositionFilename", () => {
    it("generates JSON filename", () => {
      const filename = getPositionFilename("My Book", "json");
      expect(filename).toMatch(/^koreader_my_book_\d{4}-\d{2}-\d{2}\.json$/);
    });

    it("generates Lua filename", () => {
      const filename = getPositionFilename("My Book", "lua");
      expect(filename).toMatch(/^koreader_my_book_\d{4}-\d{2}-\d{2}\.lua$/);
    });

    it("sanitizes special characters in title", () => {
      const filename = getPositionFilename("My Book: A Test! @#$%", "json");
      expect(filename).not.toContain(":");
      expect(filename).not.toContain("@");
      expect(filename).not.toContain("#");
    });
  });
});
