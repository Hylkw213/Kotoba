/** Pure maths for the player bar's buffer layers (YouTube-style "loaded"
 * segments behind the played fill). Everything is expressed in the SAME
 * weighting as `chunkIndexAtFraction` / `computeClock`, so a segment edge
 * lines up with the thumb position and the clock for that chunk. */

/** Per-chunk weight: its known duration, else the average known duration,
 * else 1 (equal weights with nothing known). A length of 0 is known: a part
 * that isn't read (`withoutUnread`) takes no room. Shared with
 * `chunkIndexAtFraction` so the two can never drift apart. */
export function chunkWeights(chunkCount: number, durations?: (number | null)[]): number[] {
  const known = (durations ?? []).filter((d): d is number => d !== null && d > 0);
  const fallback = known.length > 0 ? known.reduce((a, b) => a + b, 0) / known.length : 1;
  const weights: number[] = [];
  for (let i = 0; i < chunkCount; i++) {
    const d = durations?.[i];
    weights.push(d != null && d >= 0 ? d : fallback);
  }
  return weights;
}

/** Inclusive chunk-index range. */
export type ChunkRun = [start: number, end: number];

/** Merges a set of chunk indices into contiguous runs. Skipped chunks
 * (front matter etc.) never create a hole: a skipped chunk counts as
 * "in" when the nearest non-skipped chunk on each side is in (a leading or
 * trailing skipped stretch follows its only non-skipped neighbour). */
export function indicesToRuns(
  indices: Iterable<number>,
  chunkCount: number,
  skipped?: boolean[],
): ChunkRun[] {
  const inSet = new Array<boolean>(chunkCount).fill(false);
  for (const i of indices) if (i >= 0 && i < chunkCount) inSet[i] = true;

  if (skipped) {
    // State of the nearest non-skipped chunk before / after each position.
    const prev = new Array<boolean | null>(chunkCount).fill(null);
    let last: boolean | null = null;
    for (let i = 0; i < chunkCount; i++) {
      prev[i] = last;
      if (!skipped[i]) last = inSet[i];
    }
    const next = new Array<boolean | null>(chunkCount).fill(null);
    last = null;
    for (let i = chunkCount - 1; i >= 0; i--) {
      next[i] = last;
      if (!skipped[i]) last = inSet[i];
    }
    for (let i = 0; i < chunkCount; i++) {
      if (!skipped[i]) continue;
      const a = prev[i];
      const b = next[i];
      inSet[i] = a === null ? b === true : b === null ? a === true : a && b;
    }
  }

  const runs: ChunkRun[] = [];
  let start = -1;
  for (let i = 0; i <= chunkCount; i++) {
    if (i < chunkCount && inSet[i]) {
      if (start < 0) start = i;
    } else if (start >= 0) {
      runs.push([start, i - 1]);
      start = -1;
    }
  }
  return runs;
}

/** Converts chunk runs to [startFraction, endFraction] of the whole book
 * (0-1), using the `chunkIndexAtFraction` weighting. */
export function chunkRunsToFractions(
  runs: ChunkRun[],
  chunkCount: number,
  durations?: (number | null)[],
): Array<[number, number]> {
  if (chunkCount <= 0 || runs.length === 0) return [];
  const weights = chunkWeights(chunkCount, durations);
  const cum = [0];
  for (const w of weights) cum.push(cum[cum.length - 1] + w);
  const total = cum[chunkCount];
  if (total <= 0) return [];
  const out: Array<[number, number]> = [];
  for (const [s, e] of runs) {
    const a = Math.max(0, Math.min(s, chunkCount - 1));
    const b = Math.max(a, Math.min(e, chunkCount - 1));
    out.push([cum[a] / total, cum[b + 1] / total]);
  }
  return out;
}

/** Seconds (base speed) of contiguous coverage ahead of the playhead: from
 * `fromIndex` forward while chunks are in `runs`, counting only known
 * durations and stopping at the first chunk without one (so the tooltip
 * never invents numbers). `offsetS` into the current chunk is subtracted. */
export function aheadSeconds(
  runs: ChunkRun[],
  fromIndex: number,
  durations: (number | null)[] | undefined,
  offsetS = 0,
): number {
  if (fromIndex < 0 || !durations) return 0;
  const run = runs.find(([s, e]) => fromIndex >= s && fromIndex <= e);
  if (!run) return 0;
  let sum = 0;
  for (let i = fromIndex; i <= run[1]; i++) {
    const d = durations[i];
    if (d == null) break;
    sum += d;
  }
  return Math.max(0, sum - Math.max(0, offsetS));
}
