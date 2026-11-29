import { unknownChunkEstimateS } from "./clock";

/** Where playback is, and where its chapter ends, both in base-speed media
 * seconds from the start of the book (the units `tickSleepTimer` wants once
 * scaled to ms). Uses real chunk durations, the clock's estimate for chunks
 * not generated yet. `chunkIndex < 0` (nothing playing yet) means the first
 * chunk of `fallbackChapterId`. Null when there is no such chunk. */
export function chapterPosition(
  chunks: ReadonlyArray<{ chapter_id: string }>,
  durations: (number | null)[] | null | undefined,
  totalWords: number,
  chunkIndex: number,
  offsetS: number,
  fallbackChapterId: string | null,
): { chapterId: string; positionS: number; endS: number } | null {
  let idx = chunkIndex;
  let offset = offsetS;
  if (idx < 0 || idx >= chunks.length) {
    idx = chunks.findIndex((c) => c.chapter_id === fallbackChapterId);
    offset = 0;
    if (idx < 0) return null;
  }
  const chapterId = chunks[idx].chapter_id;
  const est = unknownChunkEstimateS(
    totalWords,
    chunks.length,
    durations ?? undefined,
  );
  const dur = (i: number) => durations?.[i] ?? est;
  let positionS = offset;
  let endS = 0;
  for (let i = 0; i < chunks.length; i++) {
    if (i < idx) positionS += dur(i);
    endS += dur(i);
    if (
      i >= idx &&
      (i + 1 >= chunks.length || chunks[i + 1].chapter_id !== chapterId)
    )
      break;
  }
  return { chapterId, positionS, endS };
}
