import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from "react";
import type { Block } from "../api/types";
import { buildOffsets, estimateBlockHeight, mergeIntervals, visibleRange } from "./virtualWindow";

/** Attribute the block wrappers carry so the hook can map DOM -> block index. */
export const BLOCK_INDEX_ATTR = "data-bi";

const OVERSCAN_VIEWPORTS = 1.5;
/** Max measure-driven re-renders per animation frame (see the guard below). */
const MAX_BUMPS_PER_FRAME = 8;

export interface BlockWindow {
  /** Sorted, non-overlapping inclusive block-index intervals to mount. */
  intervals: Array<[number, number]>;
  /** `offsets[i]` = top of block i (model), `offsets[n]` = total height. */
  offsets: Float64Array;
  /** Collapsed top margin (px) of block `idx`, to subtract from the spacer in
   * front of it. */
  leadFor: (idx: number) => number;
  /** Whether block `idx` is inside the viewport window (not merely forced). */
  inViewportWindow: (idx: number) => boolean;
}

function scroller(column: HTMLElement | null): HTMLElement | null {
  return column?.closest<HTMLElement>(".reader-column-wrap") ?? null;
}

/** Hand-written windowing for the reader column. Blocks are laid out as
 * `spacer / mounted blocks / spacer / ...`; heights are ESTIMATED until a
 * block has been mounted, then MEASURED and remembered (by block id).
 * When a block above the viewport turns out taller/shorter than the model
 * assumed, `scrollTop` is shifted by the difference so the text under the
 * reader's eyes doesn't move (the column opts out of the browser's own
 * scroll anchoring for this reason, see TextView).
 *
 * `forced` indices (the active sentence's block) are always mounted, so
 * highlighting and scroll-to-active always have a DOM target; that target
 * sits at its modelled offset, so scrolling to it first mounts it and then
 * lands (approximately, corrected as neighbours get measured). */
export function useBlockWindow(
  blocks: Block[],
  forced: Array<number | undefined>,
  columnRef: RefObject<HTMLElement | null>,
  chapterId: string,
  activeInChapter: boolean,
  /** The reading settings' effect on heights; a new `key` drops every
   * measured height, since all the text is laid out again. */
  layout: { key: string; textScale: number; lineHeight: number },
): BlockWindow {
  const heightsRef = useRef(new Map<string, number>());
  const leadsRef = useRef(new Map<string, number>());
  const widthRef = useRef(0);
  const layoutKeyRef = useRef(layout.key);
  if (layoutKeyRef.current !== layout.key) {
    layoutKeyRef.current = layout.key;
    heightsRef.current.clear();
    leadsRef.current.clear();
  }
  const [version, setVersion] = useState(0);
  const [tick, setTick] = useState(0);
  const bumpsRef = useRef(0);
  const pendingBumpRef = useRef(false);
  const bumpRafRef = useRef<number | null>(null);
  useEffect(
    () => () => {
      if (bumpRafRef.current !== null && typeof cancelAnimationFrame !== "undefined") {
        cancelAnimationFrame(bumpRafRef.current);
      }
      // Reset so a StrictMode remount (or any re-run) can schedule frames again.
      bumpRafRef.current = null;
      bumpsRef.current = 0;
      pendingBumpRef.current = false;
    },
    [],
  );

  const offsets = useMemo(
    () =>
      buildOffsets(
        blocks.map((b) => heightsRef.current.get(b.id) ?? estimateBlockHeight(b, widthRef.current, layout.textScale, layout.lineHeight)),
      ),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [blocks, version, layout.key],
  );
  const offsetsRef = useRef(offsets);
  offsetsRef.current = offsets;

  const [range, setRange] = useState<[number, number]>(() => {
    const vh = typeof window !== "undefined" ? window.innerHeight || 800 : 800;
    return visibleRange(offsets, 0, vh, vh * OVERSCAN_VIEWPORTS);
  });
  const rangeRef = useRef(range);
  rangeRef.current = range;

  const intervals = useMemo(
    () => mergeIntervals(range, forced, blocks.length),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [range, blocks.length, ...forced],
  );
  const intervalsKey = intervals.map((iv) => iv.join("-")).join(",");

  const computeRange = useCallback((): [number, number] | null => {
    const column = columnRef.current;
    const sc = scroller(column);
    if (!column || !sc) return null;
    const vh = sc.clientHeight || window.innerHeight || 800;
    const colTop = column.getBoundingClientRect().top - sc.getBoundingClientRect().top + sc.scrollTop;
    return visibleRange(offsetsRef.current, sc.scrollTop - colTop, vh, vh * OVERSCAN_VIEWPORTS);
  }, [columnRef]);

  const updateRange = useCallback(() => {
    const r = computeRange();
    if (!r) return;
    setRange((prev) => (prev[0] === r[0] && prev[1] === r[1] ? prev : r));
  }, [computeRange]);

  const lastChapterRef = useRef<string | null>(null);

  // After every change to what is mounted: reset scroll on chapter switch,
  // measure the mounted blocks, compensate scrollTop for anything that
  // resized above the viewport, and re-derive the window.
  useLayoutEffect(() => {
    const column = columnRef.current;
    const sc = scroller(column);
    if (lastChapterRef.current !== chapterId) {
      const hadChapter = lastChapterRef.current !== null;
      lastChapterRef.current = chapterId;
      // Browsing to another chapter: start at its first block. (When the
      // active sentence is in it, TextView's land effect scrolls there.)
      if (hadChapter && !activeInChapter && sc) sc.scrollTop = 0;
    }
    if (column) {
      const w = column.clientWidth || column.getBoundingClientRect().width;
      if (w > 0) widthRef.current = w;
      const scTop = sc ? sc.getBoundingClientRect().top : 0;
      let delta = 0;
      let changed = false;
      for (const child of Array.from(column.children) as HTMLElement[]) {
        const raw = child.getAttribute(BLOCK_INDEX_ATTR);
        if (raw === null) continue;
        const idx = Number(raw);
        const block = blocks[idx];
        if (!block) continue;
        // Collapsed top margin of the block's first child: it sits ABOVE
        // the wrapper, so when this block follows a spacer (nothing to
        // collapse with) the spacer is shortened by it, see `leadFor`.
        const first = child.firstElementChild;
        const lead = first ? parseFloat(getComputedStyle(first).marginTop) || 0 : 0;
        if (Math.abs((leadsRef.current.get(block.id) ?? 0) - lead) > 0.5) {
          leadsRef.current.set(block.id, lead);
          changed = true;
        }
        // Extent = distance to the next wrapper's top, which includes the
        // margin collapsed between them. Against a spacer the figure
        // would depend on who the neighbour is, so those are skipped
        // (they get measured once they have a block neighbour).
        const next = child.nextElementSibling as HTMLElement | null;
        let pitch = 0;
        // Sub-pixel geometry on purpose: offsetTop/scrollHeight round to
        // integers while spacers are fractional, so the rounded pitch would
        // flip by 1px as the mounted range shifts and never settle.
        // (The column's bottom edge covers what scrollHeight did: its
        // padding-bottom.)
        const top = child.getBoundingClientRect().top;
        if (next?.hasAttribute(BLOCK_INDEX_ATTR)) pitch = next.getBoundingClientRect().top - top;
        else if (!next && idx === blocks.length - 1) pitch = column.getBoundingClientRect().bottom - top;
        if (!(pitch > 0)) continue; // not adjacent / hidden / not laid out (jsdom)
        const model = offsets[idx + 1] - offsets[idx];
        if (Math.abs(pitch - model) <= 0.5) continue;
        heightsRef.current.set(block.id, pitch);
        changed = true;
        if (child.getBoundingClientRect().bottom <= scTop) delta += pitch - model;
      }
      if (delta !== 0 && sc) sc.scrollTop += delta;
      if (changed) {
        // Convergence guard: a measure pass that keeps invalidating itself
        // must not reach React's 50-nested-updates limit. Past the cap, the
        // heights are still recorded (used on the next real render) but no
        // further re-render is requested until the next animation frame, where
        // one pending bump is flushed.
        const suppressed = bumpsRef.current >= MAX_BUMPS_PER_FRAME;
        if (suppressed) pendingBumpRef.current = true;
        else bumpsRef.current++;
        // Always have a frame pending: it resets the counter and flushes a
        // suppressed bump outside the nested-update chain (at worst one
        // re-render per frame if the measurements never settle).
        if (bumpRafRef.current === null && typeof requestAnimationFrame !== "undefined") {
          bumpRafRef.current = requestAnimationFrame(() => {
            bumpRafRef.current = null;
            bumpsRef.current = 0;
            if (pendingBumpRef.current) {
              pendingBumpRef.current = false;
              setVersion((v) => v + 1);
            }
          });
        }
        if (!suppressed) setVersion((v) => v + 1);
      }
    }
    updateRange();
  }, [blocks, offsets, intervalsKey, tick, chapterId, activeInChapter, columnRef, updateRange]);

  // Scrolling moves the window.
  const hasColumn = blocks.length > 0;
  useEffect(() => {
    const sc = scroller(columnRef.current);
    if (!sc) return;
    sc.addEventListener("scroll", updateRange, { passive: true });
    return () => sc.removeEventListener("scroll", updateRange);
  }, [hasColumn, columnRef, updateRange]);

  // Late size changes (column reflow on focus mode/resize, images loading,
  // fonts) re-run the measure above.
  useEffect(() => {
    const column = columnRef.current;
    if (!column || typeof ResizeObserver === "undefined") return;
    let first = true;
    const ro = new ResizeObserver(() => {
      if (first) {
        first = false; // initial observe notification, nothing changed
        return;
      }
      setTick((t) => t + 1);
    });
    ro.observe(column);
    for (const child of Array.from(column.children)) {
      if (child.hasAttribute(BLOCK_INDEX_ATTR)) ro.observe(child);
    }
    return () => ro.disconnect();
  }, [intervalsKey, columnRef]);

  const inViewportWindow = useCallback(
    (idx: number) => idx >= rangeRef.current[0] && idx <= rangeRef.current[1],
    [],
  );

  const leadFor = useCallback(
    (idx: number) => (blocks[idx] ? (leadsRef.current.get(blocks[idx].id) ?? 0) : 0),
    [blocks],
  );

  return { intervals, offsets, inViewportWindow, leadFor };
}
