/** The geometry of the Pages view (`components/PageView.tsx`): where each
 * page of a PDF goes in one long scroll, and where the sentences are on it.
 * Framework free. Page numbers count from 0, as in the api's positions. */

import type { DocumentText, SentencePositions } from "../api/types";

/** Around the pages, and between them (px). */
export const PAGE_PADDING = 24;
export const PAGE_GAP = 16;

export const MIN_ZOOM = 0.25;
export const MAX_ZOOM = 4;
const ZOOM_STEPS = [0.25, 0.33, 0.5, 0.67, 0.8, 1, 1.25, 1.5, 2, 2.5, 3, 4];

export interface PageBox {
  top: number;
  height: number;
}

export interface PageLayout {
  /** All pages are equally wide: that width. */
  pageWidth: number;
  pages: PageBox[];
  height: number;
}

/** Fit width is `zoom` 1. `sizes` are [width, height] in any unit. */
export function layoutPages(sizes: ReadonlyArray<readonly [number, number]>, viewWidth: number, zoom: number): PageLayout {
  const pageWidth = Math.max(1, Math.round((viewWidth - 2 * PAGE_PADDING) * zoom));
  const pages: PageBox[] = [];
  let top = PAGE_PADDING;
  for (const [w, h] of sizes) {
    const height = Math.max(1, Math.round((pageWidth * h) / (w || 1)));
    pages.push({ top, height });
    top += height + PAGE_GAP;
  }
  return { pageWidth, pages, height: pages.length ? top - PAGE_GAP + PAGE_PADDING : 0 };
}

/** Index of the page at `y`; the gap under a page belongs to it. */
export function pageAt(layout: PageLayout, y: number): number {
  let lo = 0;
  let hi = layout.pages.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (layout.pages[mid].top <= y) lo = mid;
    else hi = mid - 1;
  }
  return Math.max(0, lo);
}

/** First and last page to draw: those on screen and within `margin` px. */
export function pagesNear(layout: PageLayout, scrollTop: number, viewHeight: number, margin: number): [number, number] {
  return [pageAt(layout, scrollTop - margin), pageAt(layout, scrollTop + viewHeight + margin)];
}

/** A spot in the book that survives a new layout: a page and how far down it. */
export interface Spot {
  page: number;
  fraction: number;
}

export function spotAt(layout: PageLayout, y: number): Spot {
  const page = pageAt(layout, y);
  const box = layout.pages[page];
  return { page, fraction: box ? (y - box.top) / box.height : 0 };
}

export function yOfSpot(layout: PageLayout, spot: Spot): number {
  const box = layout.pages[spot.page];
  return box ? box.top + spot.fraction * box.height : 0;
}

export function nextZoom(zoom: number, dir: 1 | -1): number {
  const step =
    dir === 1 ? ZOOM_STEPS.find((z) => z > zoom + 0.001) : [...ZOOM_STEPS].reverse().find((z) => z < zoom - 0.001);
  return step ?? zoom;
}

export function clampZoom(zoom: number): number {
  return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, zoom));
}

/** One rectangle of a sentence, as fractions of its page. */
export interface SentenceRect {
  sentenceId: string;
  x: number;
  y: number;
  w: number;
  h: number;
}

/** The rectangles on each page, in reading order. */
export function rectsByPage(positions: SentencePositions): Map<number, SentenceRect[]> {
  const out = new Map<number, SentenceRect[]>();
  for (const [sentenceId, rects] of Object.entries(positions.sentences)) {
    for (const [page, x0, y0, x1, y1] of rects) {
      const size = positions.pages[page];
      if (!size) continue;
      const [w, h] = size;
      let list = out.get(page);
      if (!list) out.set(page, (list = []));
      list.push({ sentenceId, x: x0 / w, y: y0 / h, w: (x1 - x0) / w, h: (y1 - y0) / h });
    }
  }
  return out;
}

/** Where a sentence starts: its first rectangle, or only its page when the
 * rectangles aren't known. */
export interface SentencePlace {
  page: number;
  rect: SentenceRect | null;
}

export function placeOfSentence(
  text: DocumentText,
  byPage: ReadonlyMap<number, SentenceRect[]>,
  positions: SentencePositions,
  sentenceId: string,
): SentencePlace | null {
  const first = positions.sentences[sentenceId]?.[0];
  if (first) {
    const rect = byPage.get(first[0])?.find((r) => r.sentenceId === sentenceId);
    if (rect) return { page: first[0], rect };
  }
  const block = text.blocks.find((b) => b.sentences.some((s) => s.id === sentenceId));
  return block ? { page: block.page, rect: null } : null;
}

/** The sentence at the top of the screen, when `spot` is there: the first
 * one that isn't above it. */
export function sentenceAtSpot(
  text: DocumentText,
  byPage: ReadonlyMap<number, SentenceRect[]>,
  spot: Spot,
): string | null {
  const here = byPage.get(spot.page)?.find((r) => r.y + r.h > spot.fraction);
  if (here) return here.sentenceId;
  // Nothing (known) on the rest of this page: the next text after it. Without
  // rectangles, the page's own first sentence.
  const from = byPage.has(spot.page) ? spot.page + 1 : spot.page;
  let last: string | null = null;
  for (const b of text.blocks) {
    if (b.sentences.length === 0) continue;
    last = b.sentences[0].id;
    if (b.page >= from) return last;
  }
  return last;
}
