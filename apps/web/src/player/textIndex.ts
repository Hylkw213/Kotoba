/** Pure lookup helpers built once per open document from `text.json` /
 * `chunks.json`, shared by the player controller, `Highlighter`,
 * `Prefetcher`, and `TextView`. See `Highlighter.ts`'s module docstring
 * for the coordinate-space rules these rely on. */

import type { Block, BoxKind, Chunk, Document, DocumentText, Sentence, WordTiming } from "../api/types";
import type { HighlightChunkInfo, SentenceRange } from "./Highlighter";

export function buildSentenceMap(text: DocumentText): Map<string, Sentence> {
  const map = new Map<string, Sentence>();
  for (const block of text.blocks) {
    for (const s of block.sentences) map.set(s.id, s);
  }
  return map;
}

export function buildBlockMap(text: DocumentText): Map<string, Block> {
  const map = new Map<string, Block>();
  for (const block of text.blocks) map.set(block.id, block);
  return map;
}

export function buildChunkInfoMap(chunks: Chunk[]): Map<string, HighlightChunkInfo> {
  const map = new Map<string, HighlightChunkInfo>();
  for (const c of chunks) map.set(c.id, { id: c.id, charStart: c.char_start });
  return map;
}

/** The (global-coordinate) sentence ranges belonging to a chunk, via
 * `chunk.sentence_ids`, sorted by `charStart`. */
export function sentenceRangesForChunk(
  chunk: Chunk,
  sentenceMap: Map<string, Sentence>,
): SentenceRange[] {
  return chunk.sentence_ids
    .map((id) => sentenceMap.get(id))
    .filter((s): s is Sentence => s !== undefined)
    .map((s) => ({ id: s.id, charStart: s.char_start, charEnd: s.char_end }))
    .sort((a, b) => a.charStart - b.charStart);
}

export function chunkForSentence(chunks: Chunk[], sentenceId: string): Chunk | undefined {
  return chunks.find((c) => c.sentence_ids.includes(sentenceId));
}

/** A block is skipped when it's marked `skippable` AND the matching
 * skip_* toggle is on (captions/footnotes/tables — see `Document`). */
export function isBlockSkipped(
  block: Block | undefined,
  doc: Pick<Document, "skip_captions" | "skip_footnotes" | "skip_tables">,
): boolean {
  if (!block || !block.skippable) return false;
  const byKind: Partial<Record<BoxKind, boolean>> = {
    caption: doc.skip_captions,
    footnote: doc.skip_footnotes,
    table: doc.skip_tables,
  };
  return byKind[block.kind] ?? false;
}

/** Offset (seconds, from the start of `chunk`'s audio) of the first word
 * belonging to `sentenceId` — per the plan's click-to-seek spec: "offset =
 * the word `s` of the first word whose sentence matches, else 0". Falls
 * back to 0 when word timings for the chunk aren't decoded yet (the seek
 * still works — `AudioEngine.seekToChunk` starts the chunk from 0 while
 * the exact in-chunk offset is unknown). */
export function offsetForSentenceInChunk(
  chunk: Chunk,
  sentenceRange: SentenceRange,
  words: WordTiming[] | undefined,
): number {
  if (!words || words.length === 0) return 0;
  for (const w of words) {
    const globalStart = chunk.char_start + w.char_start;
    if (globalStart >= sentenceRange.charStart && globalStart < sentenceRange.charEnd) {
      return w.s;
    }
  }
  return 0;
}

/** Ordered, non-skipped chunks — the actual playback order once skip
 * toggles are applied (used for `hasMoreAfter` and chapter navigation). */
export function playableChunks(
  chunks: Chunk[],
  blockMap: Map<string, Block>,
  doc: Pick<Document, "skip_captions" | "skip_footnotes" | "skip_tables">,
): Chunk[] {
  return chunks.filter((c) => !isBlockSkipped(blockMap.get(c.block_id), doc));
}
