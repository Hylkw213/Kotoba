/** Utilities for exporting/importing reading positions in KOReader-compatible format.
 *
 * KOReader uses a Lua table format for bookmarks and reading state. We provide
 * JSON export/import as an intermediate format that's easier to work with.
 * The exported format includes chapter info and sentence positioning.
 */

import type { DocumentText, Chunk, Chapter, Sentence } from "../api/types";

/** KOReader-compatible position metadata format (JSON version).
 * Maps our internal sentence/chunk/offset representation to KOReader's
 * chapter/progress model for easy syncing. */
export interface KOReaderPosition {
  version: "1.0";
  title: string;
  timestamp: string;
  /** Chapter title (for human reference) */
  chapter_title: string;
  /** Chapter index (0-based) in the document */
  chapter_index: number;
  /** Progress within the book (0-1): a simple ratio of chapter position */
  progress: number;
  /** Internal details for reverse-mapping: sentence ID for precise positioning */
  sentence_id: string | null;
  /** Offset in seconds within the audio chunk */
  offset_s: number;
}

/** KOReader Lua bookmark format representation.
 * This is what KOReader's metadata.lua file uses internally.
 * We use this as an intermediate format for export. */
export interface KOReaderLuaBookmark {
  page: number; // In KOReader, often the chapter number
  time: string; // ISO timestamp
  highlighted_text?: string; // Chapter/position description
}

/**
 * Find the chapter and sentence position information.
 * Returns chapter index, chapter object, and sentence object if found.
 */
export function findPositionInText(
  text: DocumentText,
  _chunks: Chunk[],
  sentenceId: string | null,
): { chapterIndex: number; chapter: Chapter; sentence?: Sentence } | null {
  if (!sentenceId) {
    // If no specific sentence, return the first chapter
    const chapter = text.chapters[0];
    return chapter ? { chapterIndex: 0, chapter } : null;
  }

  // Find the block containing this sentence
  const block = text.blocks.find((b) => b.sentences.some((s) => s.id === sentenceId));
  if (!block) return null;

  // Find the chapter containing this block
  const chapter = text.chapters.find((c) => c.block_ids.includes(block.id));
  if (!chapter) return null;

  const chapterIndex = text.chapters.indexOf(chapter);
  const sentence = block.sentences.find((s) => s.id === sentenceId);

  return { chapterIndex, chapter, sentence };
}

/**
 * Calculate progress (0-1) based on chapter position.
 * Simple approach: chapter_index / total_chapters as a fraction.
 * More sophisticated: could weight by words/blocks read in the chapter.
 */
export function calculateProgress(
  text: DocumentText,
  chapterIndex: number,
  sentence?: Sentence,
  block?: { char_start: number; char_end: number; id?: string },
): number {
  if (text.chapters.length === 0) return 0;

  const baseProgress = chapterIndex / text.chapters.length;
  if (!sentence || !block) return baseProgress;

  // Refine within-chapter progress: proportion of blocks read in the chapter
  const chapter = text.chapters[chapterIndex];
  const totalBlocksInChapter = chapter.block_ids.length;
  const blockIndexInChapter = block.id ? chapter.block_ids.indexOf(block.id) : 0;

  if (totalBlocksInChapter === 0) return baseProgress;

  const withinChapterProgress = (blockIndexInChapter + 0.5) / totalBlocksInChapter;
  const chapterSize = 1 / text.chapters.length;
  const refinedProgress = baseProgress + withinChapterProgress * chapterSize * 0.9;

  return Math.min(refinedProgress, 1);
}

/**
 * Export current position to KOReader JSON format.
 */
export function exportPositionAsJSON(
  text: DocumentText,
  chunks: Chunk[],
  docTitle: string,
  sentenceId: string | null,
  offsetS: number,
): KOReaderPosition {
  const posInfo = findPositionInText(text, chunks, sentenceId);
  const chapterIndex = posInfo?.chapterIndex ?? 0;
  const chapter = posInfo?.chapter ?? text.chapters[0];
  const sentence = posInfo?.sentence;

  const block = sentence ? text.blocks.find((b) => b.id === sentence.block_id) : undefined;
  const progress = calculateProgress(text, chapterIndex, sentence, block);

  return {
    version: "1.0",
    title: docTitle,
    timestamp: new Date().toISOString(),
    chapter_title: chapter?.title ?? "Unknown",
    chapter_index: chapterIndex,
    progress,
    sentence_id: sentenceId,
    offset_s: offsetS,
  };
}

/**
 * Export current position to KOReader Lua bookmark format (as a string).
 * Returns Lua table syntax that can be parsed/stored in metadata.lua.
 */
export function exportPositionAsLua(
  text: DocumentText,
  _chunks: Chunk[],
  _docTitle: string,
  sentenceId: string | null,
  _offsetS: number,
): string {
  const posInfo = findPositionInText(text, _chunks, sentenceId);
  const chapterIndex = posInfo?.chapterIndex ?? 0;
  const chapter = posInfo?.chapter ?? text.chapters[0];

  const bookmark: KOReaderLuaBookmark = {
    page: chapterIndex + 1, // KOReader uses 1-based chapter indexing
    time: new Date().toISOString(),
    highlighted_text: chapter?.title ?? "Unknown",
  };

  // Format as Lua table
  const lines = [
    "{",
    `  page = ${bookmark.page},`,
    `  time = "${bookmark.time}",`,
    `  highlighted_text = "${bookmark.highlighted_text}",`,
    "}",
  ];

  return lines.join("\n");
}

/**
 * Import a KOReader position from JSON format.
 * Attempts to locate the corresponding sentence in the document.
 */
export function importPositionFromJSON(
  text: DocumentText,
  _chunks: Chunk[],
  data: unknown,
): { sentenceId: string | null; offsetS: number } | null {
  if (!data || typeof data !== "object") return null;

  const pos = data as any;
  const chapterIndex = pos.chapter_index ?? 0;
  const sentenceId = pos.sentence_id ?? null;
  const offsetS = pos.offset_s ?? 0;

  // If we have a sentence ID, try to find it directly
  if (sentenceId) {
    const sentence = text.blocks.flatMap((b) => b.sentences).find((s) => s.id === sentenceId);
    if (sentence) {
      return { sentenceId, offsetS };
    }
  }

  // Otherwise, try to map by chapter index
  const chapter = text.chapters[chapterIndex];
  if (!chapter) return null;

  // Get the first sentence in the chapter
  const firstBlock = text.blocks.find((b) => chapter.block_ids.includes(b.id));
  const firstSentence = firstBlock?.sentences[0];

  if (firstSentence) {
    return { sentenceId: firstSentence.id, offsetS: 0 };
  }

  return null;
}

/**
 * Parse a Lua table bookmark and extract chapter/page info.
 * This is a simple regex-based parser suitable for KOReader's metadata.lua format.
 */
export function importPositionFromLua(
  text: DocumentText,
  luaText: string,
): { sentenceId: string | null; offsetS: number } | null {
  // Extract page number from Lua table
  const pageMatch = luaText.match(/page\s*=\s*(\d+)/);
  if (!pageMatch) return null;

  const page = parseInt(pageMatch[1], 10);
  const chapterIndex = Math.max(0, Math.min(page - 1, text.chapters.length - 1)); // Convert 1-based to 0-based

  const chapter = text.chapters[chapterIndex];
  if (!chapter) return null;

  // Get the first sentence in the target chapter
  const firstBlock = text.blocks.find((b) => chapter.block_ids.includes(b.id));
  const firstSentence = firstBlock?.sentences[0];

  if (firstSentence) {
    return { sentenceId: firstSentence.id, offsetS: 0 };
  }

  return null;
}

/**
 * Create a downloadable JSON file blob from a KOReader position.
 */
export function createPositionJsonBlob(position: KOReaderPosition): Blob {
  const json = JSON.stringify(position, null, 2);
  return new Blob([json], { type: "application/json" });
}

/**
 * Create a downloadable Lua file blob from KOReader position.
 */
export function createPositionLuaBlob(luaText: string): Blob {
  return new Blob([luaText], { type: "text/plain" });
}

/**
 * Generate a download filename for a KOReader position.
 */
export function getPositionFilename(docTitle: string, format: "json" | "lua"): string {
  const sanitized = docTitle.replace(/[^a-z0-9]+/gi, "_").toLowerCase();
  const timestamp = new Date().toISOString().split("T")[0];
  const ext = format === "lua" ? "lua" : "json";
  return `koreader_${sanitized}_${timestamp}.${ext}`;
}
