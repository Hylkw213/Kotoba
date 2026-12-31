import { useCallback, useEffect, useRef, useState } from "react";
import type { CSSProperties, PointerEvent as ReactPointerEvent } from "react";

/** How far the pointer has to move (px) before a press is a drag, not a click. */
const START_PX = 5;
/** Dragging this close to the top or bottom of the scroller scrolls it. */
const EDGE_PX = 56;
const MAX_SCROLL_PX = 14;

export interface RowBox {
  top: number;
  height: number;
}
export interface CardBox extends RowBox {
  left: number;
  width: number;
}

/** `list`: rows under each other. `row`: cards next to each other. `grid`:
 * cards in lines. */
export type ReorderLayout = "list" | "row" | "grid";

/** Where row `from` lands after being dragged `dy` px: it passes a
 * neighbour once its leading edge is over that neighbour's middle, or its own
 * middle is over a neighbour that is taller (the Queue's banner). */
export function dropIndex(rows: RowBox[], from: number, dy: number): number {
  const top = rows[from].top + dy;
  const bottom = top + rows[from].height;
  const half = (r: RowBox) => Math.min(r.height, rows[from].height) / 2;
  if (dy < 0) {
    for (let i = 0; i < from; i++) if (top < rows[i].top + rows[i].height - half(rows[i])) return i;
  } else {
    for (let i = rows.length - 1; i > from; i--) if (bottom > rows[i].top + half(rows[i])) return i;
  }
  return from;
}

/** Where card `from` lands in a grid (or a row) after being dragged `dx`, `dy`
 * px: in the place its middle is closest to. */
export function dropPlace(cards: CardBox[], from: number, dx: number, dy: number): number {
  const x = cards[from].left + cards[from].width / 2 + dx;
  const y = cards[from].top + cards[from].height / 2 + dy;
  const distance = (b: CardBox) => Math.hypot(b.left + b.width / 2 - x, b.top + b.height / 2 - y);
  let best = from;
  cards.forEach((b, i) => {
    if (distance(b) < distance(cards[best])) best = i;
  });
  return best;
}

/** The place card `i` makes room to while `from` is held over `to`. */
export function placeOf(i: number, from: number, to: number): number {
  if (i > from && i <= to) return i - 1;
  if (i < from && i >= to) return i + 1;
  return i;
}

export function moveTo<T>(list: T[], from: number, to: number): T[] {
  const next = [...list];
  next.splice(to, 0, ...next.splice(from, 1));
  return next;
}

function scrollerOf(el: HTMLElement, across: boolean): HTMLElement | null {
  for (let p = el.parentElement; p; p = p.parentElement) {
    const style = getComputedStyle(p);
    if (/auto|scroll/.test(across ? style.overflowX : style.overflowY) && (across ? p.scrollWidth > p.clientWidth : p.scrollHeight > p.clientHeight))
      return p;
  }
  return null;
}

/**
 * Reorder a list (or, with `layout`, a row or grid of cards) by dragging a
 * whole row with the mouse: no handle.
 * Spread `rowProps(id)` on each row; `onReorder` gets the new id order when a
 * row is dropped somewhere else. A press without movement stays a click, a
 * press inside `ignore` (a row's menu) never drags, Escape puts the row back,
 * and a list that changes mid-drag ends the drag. Touch keeps scrolling.
 * `disabled`: nothing can be dragged now.
 */
export function useDragReorder(
  ids: string[],
  onReorder: (ids: string[], movedId: string) => void,
  { ignore, layout = "list", disabled = false }: { ignore?: string; layout?: ReorderLayout; disabled?: boolean } = {},
) {
  const rows = useRef(new Map<string, HTMLElement>());
  const [drag, setDrag] = useState<{ id: string; from: number; to: number; dx: number; dy: number; boxes: CardBox[] } | null>(null);
  const latest = useRef({ ids, onReorder });
  latest.current = { ids, onReorder };
  const stop = useRef<(() => void) | null>(null);

  const key = ids.join("\n");
  useEffect(() => () => stop.current?.(), [key, disabled]);

  const onPointerDown = useCallback(
    (id: string, e: ReactPointerEvent<HTMLElement>) => {
      if (e.button !== 0 || e.pointerType === "touch" || stop.current) return;
      if (ignore && (e.target as Element).closest(ignore)) return;
      const startIds = latest.current.ids;
      const from = startIds.indexOf(id);
      const row = e.currentTarget;
      const { pointerId, clientX: x0, clientY: y0 } = e;
      const across = layout === "row";
      let x = x0;
      let y = y0;
      let boxes: CardBox[] | null = null;
      let scroller: HTMLElement | null = null;
      let scroll0 = 0;
      let to = from;
      let frame = 0;

      const update = () => {
        if (!boxes) return;
        const scrolled = scroller ? (across ? scroller.scrollLeft : scroller.scrollTop) - scroll0 : 0;
        const dx = layout === "list" ? 0 : x - x0 + (across ? scrolled : 0);
        const dy = across ? 0 : y - y0 + scrolled;
        to = layout === "list" ? dropIndex(boxes, from, dy) : dropPlace(boxes, from, dx, dy);
        setDrag({ id, from, to, dx, dy, boxes });
      };
      const autoScroll = () => {
        if (scroller) {
          const r = scroller.getBoundingClientRect();
          const [at, start, end] = across ? [x, r.left, r.right] : [y, r.top, r.bottom];
          const over = at < start + EDGE_PX ? at - (start + EDGE_PX) : Math.max(0, at - (end - EDGE_PX));
          if (over !== 0) {
            const side = across ? "scrollLeft" : "scrollTop";
            const before = scroller[side];
            scroller[side] += Math.max(-1, Math.min(1, over / EDGE_PX)) * MAX_SCROLL_PX;
            if (scroller[side] !== before) update();
          }
        }
        frame = requestAnimationFrame(autoScroll);
      };
      const onMove = (ev: PointerEvent) => {
        if (ev.pointerId !== pointerId) return;
        x = ev.clientX;
        y = ev.clientY;
        if (!boxes) {
          if (Math.hypot(x - x0, y - y0) < START_PX) return;
          const found = startIds.map((i) => rows.current.get(i)?.getBoundingClientRect());
          if (found.some((b) => !b)) return end();
          boxes = found.map((b) => ({ top: b!.top, height: b!.height, left: b!.left, width: b!.width }));
          scroller = scrollerOf(row, across);
          scroll0 = (across ? scroller?.scrollLeft : scroller?.scrollTop) ?? 0;
          try {
            row.setPointerCapture?.(pointerId);
          } catch {
            // The pointer is already gone; the window listeners still see the end.
          }
          frame = requestAnimationFrame(autoScroll);
        }
        update();
      };
      const end = () => {
        stop.current = null;
        cancelAnimationFrame(frame);
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        window.removeEventListener("pointercancel", end);
        window.removeEventListener("blur", end);
        window.removeEventListener("keydown", onKey, true);
        setDrag(null);
      };
      const onUp = (ev: PointerEvent) => {
        if (ev.pointerId !== pointerId) return;
        const dragged = boxes != null;
        end();
        if (!dragged) return;
        // The click that ends a drag must not open the book.
        const swallow = (c: MouseEvent) => {
          c.preventDefault();
          c.stopPropagation();
        };
        window.addEventListener("click", swallow, { capture: true, once: true });
        setTimeout(() => window.removeEventListener("click", swallow, true), 0);
        if (to !== from) latest.current.onReorder(moveTo(startIds, from, to), id);
      };
      const onKey = (ev: KeyboardEvent) => {
        if (ev.key !== "Escape" || !boxes) return;
        ev.preventDefault();
        ev.stopPropagation();
        end();
      };
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
      window.addEventListener("pointercancel", end);
      window.addEventListener("blur", end);
      window.addEventListener("keydown", onKey, true);
      stop.current = end;
    },
    [ignore, layout],
  );

  const rowProps = (id: string) => {
    const i = ids.indexOf(id);
    let style: CSSProperties | undefined;
    if (drag?.id === id) style = { transform: drag.dx ? `translate(${drag.dx}px, ${drag.dy}px)` : `translateY(${drag.dy}px)` };
    else if (drag) {
      const to = placeOf(i, drag.from, drag.to);
      const [own, next] = [drag.boxes[i], drag.boxes[to]];
      if (to !== i && layout === "list") style = { transform: `translateY(${(to - i) * drag.boxes[drag.from].height}px)` };
      else if (to !== i) style = { transform: `translate(${next.left - own.left}px, ${next.top - own.top}px)` };
    }
    return {
      ref: (el: HTMLElement | null) => {
        if (el) rows.current.set(id, el);
        else rows.current.delete(id);
      },
      style,
      "data-dragging": drag?.id === id || undefined,
      "data-reordering": drag != null || undefined,
      onPointerDown: (e: ReactPointerEvent<HTMLElement>) => {
        if (!disabled) onPointerDown(id, e);
      },
      // The browser's own drag (a cover image) would take the pointer away.
      onDragStart: (e: { preventDefault: () => void }) => e.preventDefault(),
    };
  };

  // The row whose place the dragged one would take if dropped now.
  const overId = drag && drag.to !== drag.from ? ids[drag.to] : null;
  return { rowProps, dragging: drag != null, overId };
}
