/** Book-wide media-time (base speed, ms) <-> chunk positions, using the same
 * durations and estimates as the player bar's clock (`player/clock.ts`), so a
 * position reported to the phone and a seek received from it agree. */

import type { Chunk, Document } from "../api/types";
import { unknownChunkEstimateS } from "../player/clock";

/** Seconds (base speed) each chunk lasts, unknown ones estimated. */
function chunkLengthsS(doc: Document, chunks: Chunk[], durations: (number | null)[] | null): number[] {
  const est = unknownChunkEstimateS(doc.total_words ?? 0, chunks.length, durations ?? undefined);
  return chunks.map((_, i) => durations?.[i] ?? est);
}

/** The chunk and offset at `ms` of media time (clamped to the book). */
export function locateMediaMs(
  doc: Document,
  chunks: Chunk[],
  durations: (number | null)[] | null,
  ms: number,
): { chunkId: string; offsetS: number } | null {
  if (chunks.length === 0) return null;
  const lens = chunkLengthsS(doc, chunks, durations);
  let remaining = Math.max(0, ms) / 1000;
  for (let i = 0; i < chunks.length; i++) {
    const len = lens[i];
    if (remaining < len || i === chunks.length - 1) {
      // Stay a hair inside the chunk so a seek to "the very end" is playable.
      return { chunkId: chunks[i].id, offsetS: Math.max(0, Math.min(remaining, Math.max(len - 0.05, 0))) };
    }
    remaining -= len;
  }
  return null;
}
