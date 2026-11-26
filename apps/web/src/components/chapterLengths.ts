import { unknownChunkEstimateS } from "./PlayerBar";

/** Full length (seconds, at normal 1x speed, like Audible's chapter list;
 * deliberately not adjusted for the playback speed) per chapter id: the sum of its chunks' real durations, with the
 * clock's own estimate (`unknownChunkEstimateS`) for chunks not generated
 * yet. Chapters with no chunks (or a zero length) are omitted. One pass over
 * the chunks, so cheap for thousands of them. */
export function chapterLengthsS(
  chunks: ReadonlyArray<{ chapter_id: string }>,
  durations: (number | null)[] | null | undefined,
  totalWords: number,
): Record<string, number> {
  const est = unknownChunkEstimateS(totalWords, chunks.length, durations ?? undefined);
  const out: Record<string, number> = {};
  chunks.forEach((c, i) => {
    const d = durations?.[i];
    out[c.chapter_id] = (out[c.chapter_id] ?? 0) + (d != null ? d : est);
  });
  for (const id of Object.keys(out)) if (!(out[id] > 0)) delete out[id];
  return out;
}

/** "<1 min", "12 min", "1 h 05 min". */
export function formatChapterLength(seconds: number): string {
  const mins = Math.round(seconds / 60);
  if (seconds < 60) return "<1 min";
  if (mins < 60) return `${mins} min`;
  return `${Math.floor(mins / 60)} h ${String(mins % 60).padStart(2, "0")} min`;
}
