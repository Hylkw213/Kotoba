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

const sentenceChunkIndex = new WeakMap<Chunk[], Map<string, Chunk>>();

/** The chunk containing `sentenceId`. Backed by a sentence-id -> chunk map
 * built once per `chunks` array (memoised by array reference), so repeated
 * lookups (TextView calls this per rendered sentence) are O(1). If a
 * sentence appears in several chunks the first one wins, as with a linear
 * scan. */
export function chunkForSentence(chunks: Chunk[], sentenceId: string): Chunk | undefined {
  let index = sentenceChunkIndex.get(chunks);
  if (!index) {
    index = new Map();
    for (const c of chunks) {
      for (const id of c.sentence_ids) if (!index.has(id)) index.set(id, c);
    }
    sentenceChunkIndex.set(chunks, index);
  }
  return index.get(sentenceId);
}

/** The sentence that names a place in `chunk`. A long sentence is split over
 * several chunks, and `chunkForSentence` finds the first of them: a place in a
 * later one is named by the first sentence that begins there. When none does
 * (the middle of a very long sentence), `sentenceId` itself. */
export function anchorSentence(chunks: Chunk[], chunk: Chunk, sentenceId: string): string {
  if (!chunk.sentence_ids.includes(sentenceId) || chunkForSentence(chunks, sentenceId)?.id === chunk.id) return sentenceId;
  return chunk.sentence_ids.find((id) => chunkForSentence(chunks, id)?.id === chunk.id) ?? sentenceId;
}

/** The chapter a chunk belongs to (via its `block_id`), or `null` if the
 * chunk/block isn't known. Used to keep `TextView`'s rendered chapter in
 * sync with whatever chunk is actually playing — see
 * `PlayerContext.tsx`'s `syncChapterForChunk`, called both from the
 * Highlighter's natural-playback update and from every explicit seek
 * (click / arrow keys / chapter nav). Without this, playback (or a seek)
 * crossing into a chapter other than the one currently rendered leaves the
 * newly-active sentence with no `[data-sentence-id]` element to highlight
 * — the highlight silently disappears until the user manually switches
 * chapters. */
export function chapterIdForChunk(chunk: Chunk | undefined, blockMap: Map<string, Block>): string | null {
  if (!chunk) return null;
  return blockMap.get(chunk.block_id)?.chapter_id ?? null;
}

/** Every sentence id in the document, in playback order (chunks sorted by
 * `index`; each chunk's own `sentence_ids` is already char-ordered) —
 * used by the ArrowLeft/ArrowRight keyboard shortcuts to step one sentence
 * at a time regardless of chunk boundaries. Does not filter out skipped
 * blocks: stepping through skip-marked sentences is harmless (there's
 * nothing to play there, but nothing breaks either), and keeping it simple
 * avoids the seek target silently jumping past a block the user can still
 * see/toggle back on. */
export function orderedSentenceIds(chunks: Chunk[]): string[] {
  return [...chunks].sort((a, b) => a.index - b.index).flatMap((c) => c.sentence_ids);
}

/** The per-document skip toggles plus the GLOBAL `skip_credits` app setting
 * (`Settings.skip_credits`; absent = on, the default). `unread`: the book is
 * read by a person, who left these parts out. Then the toggles don't count:
 * a footnote that is read aloud is heard. */
export type SkipPrefs = Pick<
  Document,
  "skip_captions" | "skip_footnotes" | "skip_tables" | "skip_front_matter" | "skip_references"
> & { skip_credits?: boolean; unread?: UnreadParts };

export interface UnreadParts {
  chunks: ReadonlySet<string>;
  /** The blocks of which nothing is read. */
  blocks: ReadonlySet<string>;
}

export function unreadParts(chunks: Chunk[]): UnreadParts {
  const unread = chunks.filter((c) => c.skipped);
  const read = new Set(chunks.filter((c) => !c.skipped).map((c) => c.block_id));
  return {
    chunks: new Set(unread.map((c) => c.id)),
    blocks: new Set(unread.map((c) => c.block_id).filter((id) => !read.has(id))),
  };
}

/** A block is skipped when it's marked `skippable` AND the matching
 * skip_* toggle is on (captions/footnotes/tables/front-matter/references — see
 * `Document`). `metadata` (author bylines/affiliations/emails/copyright
 * lines, dedication, copyright page) is gated by its own `skip_front_
 * matter` toggle, matching the API. */
export function isBlockSkipped(
  block: Block | undefined,
  doc: SkipPrefs,
): boolean {
  if (doc.unread) return !!block && doc.unread.blocks.has(block.id);
  if (!block || !block.skippable) return false;
  const byKind: Partial<Record<BoxKind, boolean>> = {
    caption: doc.skip_captions,
    footnote: doc.skip_footnotes,
    metadata: doc.skip_front_matter,
    table: doc.skip_tables,
    reference: doc.skip_references,
    // Global app setting, not a per-document toggle.
    credit: doc.skip_credits ?? true,
  };
  return byKind[block.kind] ?? false;
}

/** Whether playback leaves `chunk`, which is in `block`, out. */
export function isPartSkipped(chunk: Chunk, block: Block | undefined, doc: SkipPrefs): boolean {
  return doc.unread ? doc.unread.chunks.has(chunk.id) : isBlockSkipped(block, doc);
}

/** Offset (seconds, from the start of `chunk`'s audio) of the first word
 * belonging to `sentenceId` — per the plan's click-to-seek spec: "offset =
 * the word `s` of the first word whose sentence matches, else 0". Falls
 * back to 0 when word timings for the chunk aren't decoded yet (the seek
 * still works — `MediaElementEngine.seekToChunk` starts the chunk from 0 while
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
  doc: SkipPrefs,
): Chunk[] {
  return chunks.filter((c) => !isPartSkipped(c, blockMap.get(c.block_id), doc));
}

/** True if a playable chunk exists after `chunkId` in the full ordered chunk
 * list. Finds `chunkId` in the FULL list (not just playable chunks) and
 * checks if any chunk after it is playable. Used by `MediaElementEngine.hasMoreAfter`
 * to handle the case where the currently-playing chunk is skipped (explicitly
 * sought into) but the next playable chunk still exists. Returns false if
 * `chunkId` isn't found or if only skipped chunks follow it. */
export function hasPlayableAfter(
  chunks: Chunk[],
  blockMap: Map<string, Block>,
  doc: SkipPrefs,
  chunkId: string,
): boolean {
  const fullChunks = [...chunks].sort((a, b) => a.index - b.index);
  const idx = fullChunks.findIndex((c) => c.id === chunkId);
  if (idx === -1) return false;
  for (let i = idx + 1; i < fullChunks.length; i++) {
    if (!isPartSkipped(fullChunks[i], blockMap.get(fullChunks[i].block_id), doc)) {
      return true;
    }
  }
  return false;
}
