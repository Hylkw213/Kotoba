/** Pure math behind the reader's windowed rendering (see `useBlockWindow.ts`
 * and `TextView.tsx`). Framework-free so it can be unit-tested directly. */

import type { Block } from "../api/types";
import { startsInCjk } from "../lib/language";

/** Layout constants matching `.reader-column` in styles/readerText.css (1.08rem serif,
 * line-height 1.7, ~72ch wide). Only used for the ESTIMATE shown before a
 * block has been mounted and measured; real heights replace them. */
const LINE_PX = 29.4;
const LINE_HEIGHT = 1.65;
const CHAR_PX = 8.3;
const CJK_CHAR_PX = 19;
const BLOCK_MARGIN_PX = 18;
const FALLBACK_COLUMN_PX = 620;

/** A line of a code listing (`.code-block`), which doesn't wrap. */
const CODE_LINE_PX = 21;

/** Estimated rendered height (px, including margins) of one block. */
export function estimateBlockHeight(block: Block, columnWidth: number, textScale = 1, lineHeight = LINE_HEIGHT): number {
  const width = columnWidth > 0 ? columnWidth : FALLBACK_COLUMN_PX;
  if (block.kind === "image") {
    const w = block.width || 0;
    const h = block.height || 0;
    const imgH = w > 0 && h > 0 ? h * Math.min(1, width / w) : 300;
    return imgH + 48;
  }
  if (block.kind === "code") {
    return block.text.split("\n").length * CODE_LINE_PX * textScale + 48;
  }
  const scale = block.kind === "title" ? 1.6 : block.kind === "section-header" ? 1.2 : 1;
  const charPx = startsInCjk(block.text) ? CJK_CHAR_PX : CHAR_PX;
  const charsPerLine = Math.max(10, Math.floor(width / (charPx * scale * textScale)));
  const lines = Math.max(1, Math.ceil(block.text.length / charsPerLine));
  const margin =
    block.kind === "title" ? 24 : block.kind === "section-header" ? 44 : BLOCK_MARGIN_PX;
  // Headings have their own line height, whatever the spacing setting says.
  const linePx = LINE_PX * textScale * (scale === 1 ? lineHeight / LINE_HEIGHT : scale * 0.8);
  return lines * linePx + margin;
}

/** `offsets[i]` = top of block i, `offsets[n]` = total height. */
export function buildOffsets(heights: ArrayLike<number>): Float64Array {
  const offsets = new Float64Array(heights.length + 1);
  for (let i = 0; i < heights.length; i++) offsets[i + 1] = offsets[i] + heights[i];
  return offsets;
}

/** Index of the block containing vertical position `y` (clamped to the
 * valid range). `offsets` must have at least 2 entries (n >= 1). */
export function indexAtOffset(offsets: Float64Array, y: number): number {
  const n = offsets.length - 1;
  if (n <= 0) return 0;
  let lo = 0;
  let hi = n - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (offsets[mid] <= y) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

/** The inclusive block index range intersecting the viewport
 * `[scrollTop, scrollTop + viewportH]` (column-relative) widened by
 * `overscan` px on each side. */
export function visibleRange(
  offsets: Float64Array,
  scrollTop: number,
  viewportH: number,
  overscan: number,
): [number, number] {
  const n = offsets.length - 1;
  if (n <= 0) return [0, -1];
  const first = indexAtOffset(offsets, scrollTop - overscan);
  const last = indexAtOffset(offsets, scrollTop + viewportH + overscan);
  return [first, last];
}

/** Merges the viewport range with individually forced indices (active
 * sentence's block, ...) into sorted, non-overlapping inclusive intervals;
 * adjacent intervals are joined. Everything between intervals is a gap the
 * caller fills with a spacer. */
export function mergeIntervals(
  range: [number, number],
  forced: Array<number | undefined>,
  count: number,
): Array<[number, number]> {
  const list: Array<[number, number]> = [];
  if (count <= 0) return list;
  const clamp = (i: number) => Math.min(count - 1, Math.max(0, i));
  if (range[1] >= range[0]) list.push([clamp(range[0]), clamp(range[1])]);
  for (const f of forced) {
    if (f !== undefined && f >= 0 && f < count) list.push([f, f]);
  }
  list.sort((a, b) => a[0] - b[0]);
  const out: Array<[number, number]> = [];
  for (const iv of list) {
    const last = out[out.length - 1];
    if (last && iv[0] <= last[1] + 1) last[1] = Math.max(last[1], iv[1]);
    else out.push([iv[0], iv[1]]);
  }
  return out;
}
