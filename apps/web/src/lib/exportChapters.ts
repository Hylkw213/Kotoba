/** The chapter list of the export dialog (#92): what each chapter would add
 * to the file. Follows the api's rules (`compute_export_plan` in
 * `apps/api/app/services/export.py`): nothing before the start of the book's
 * real content, and skipped text only when asked for. */

import { unknownChunkEstimateS } from "../player/clock";
import { RECORDING } from "./recording";
import type { Chunk, Document, DocumentText } from "../api/types";

export interface ExportChapter {
  id: string;
  title: string;
  /** 1-based, counting only the chapters listed here, as in the file name. */
  position: number;
  /** Length at 1.0x: real where audio exists, else estimated. */
  seconds: number;
  /** The part of `seconds` that still has to be generated. */
  missingSeconds: number;
}

/** Chapters with something to read, in book order. */
export function exportChapters(
  text: DocumentText,
  chunks: Chunk[],
  durations: (number | null)[] | null,
  doc: Pick<Document, "start_chapter_id" | "start_sentence_id" | "skip_references" | "total_words"> & Partial<Pick<Document, "engine_id">>,
  opts: { includeSkippable: boolean; skipCredits: boolean },
): ExportChapter[] {
  const blocks = new Map(text.blocks.map((b) => [b.id, b]));
  const estimate = unknownChunkEstimateS(doc.total_words ?? 0, chunks.length, durations ?? undefined);
  const startAt = text.chapters.findIndex((c) => c.id === doc.start_chapter_id);
  const startChunk = doc.start_sentence_id
    ? chunks.find((c) => c.chapter_id === doc.start_chapter_id && c.sentence_ids.includes(doc.start_sentence_id!))
    : undefined;

  const wanted = (chunk: Chunk): boolean => {
    if (startChunk && chunk.chapter_id === startChunk.chapter_id && chunk.index < startChunk.index) return false;
    if (doc.engine_id === RECORDING) return !chunk.skipped; // what the narrator reads
    if (opts.includeSkippable) return true;
    const block = blocks.get(chunk.block_id);
    if (block?.kind === "credit") return !opts.skipCredits;
    if (block?.kind === "reference") return !doc.skip_references;
    return !block?.skippable;
  };

  const lengths = new Map<string, { seconds: number; missingSeconds: number }>();
  chunks.forEach((chunk, i) => {
    if (!wanted(chunk)) return;
    const sum = lengths.get(chunk.chapter_id) ?? { seconds: 0, missingSeconds: 0 };
    const known = durations?.[i];
    sum.seconds += known ?? estimate;
    if (known == null) sum.missingSeconds += estimate;
    lengths.set(chunk.chapter_id, sum);
  });
  return text.chapters
    .filter((c, i) => i >= startAt && lengths.has(c.id))
    .map((c, i) => ({ id: c.id, title: c.title, position: i + 1, ...lengths.get(c.id)! }));
}
