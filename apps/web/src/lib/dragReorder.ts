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

/** Where row `from` lands after being dragged `dy` px: it passes a
 * neighbour once its leading edge is over that neighbour's middle. */
export function dropIndex(rows: RowBox[], from: number, dy: number): number {
  const top = rows[from].top + dy;
  const bottom = top + rows[from].height;
  const middle = (r: RowBox) => r.top + r.height / 2;
  if (dy < 0) {
    for (let i = 0; i < from; i++) if (top < middle(rows[i])) return i;
  } else {
    for (let i = rows.length - 1; i > from; i--) if (bottom > middle(rows[i])) return i;
  }
  return from;
}

export function moveTo<T>(list: T[], from: number, to: number): T[] {
  const next = [...list];
  next.splice(to, 0, ...next.splice(from, 1));
  return next;
}

function scrollerOf(el: HTMLElement): HTMLElement | null {
  for (let p = el.parentElement; p; p = p.parentElement) {
    if (/auto|scroll/.test(getComputedStyle(p).overflowY) && p.scrollHeight > p.clientHeight) return p;
  }
  return null;
}

/**
 * Reorder a vertical list by dragging a whole row with the mouse: no handle.
 * Spread `rowProps(id)` on each row; `onReorder` gets the new id order when a
 * row is dropped somewhere else. A press without movement stays a click, a
 * press inside `ignore` (a row's menu) never drags, Escape puts the row back,
 * and a list that changes mid-drag ends the drag. Touch keeps scrolling.
 */
export function useDragReorder(
  ids: string[],
  onReorder: (ids: string[], movedId: string) => void,
  { ignore }: { ignore?: string } = {},
) {
  const rows = useRef(new Map<string, HTMLElement>());
  const [drag, setDrag] = useState<{ id: string; from: number; to: number; dy: number; step: number } | null>(null);
  const latest = useRef({ ids, onReorder });
  latest.current = { ids, onReorder };
  const stop = useRef<(() => void) | null>(null);

  const key = ids.join("\n");
  useEffect(() => () => stop.current?.(), [key]);

  const onPointerDown = useCallback(
    (id: string, e: ReactPointerEvent<HTMLElement>) => {
      if (e.button !== 0 || e.pointerType === "touch" || stop.current) return;
      if (ignore && (e.target as Element).closest(ignore)) return;
      const startIds = latest.current.ids;
      const from = startIds.indexOf(id);
      const row = e.currentTarget;
      const { pointerId, clientX: x0, clientY: y0 } = e;
      let y = y0;
      let boxes: RowBox[] | null = null;
      let scroller: HTMLElement | null = null;
      let scroll0 = 0;
      let to = from;
      let frame = 0;

      const update = () => {
        if (!boxes) return;
        const dy = y - y0 + (scroller ? scroller.scrollTop - scroll0 : 0);
        to = dropIndex(boxes, from, dy);
        setDrag({ id, from, to, dy, step: boxes[from].height });
      };
      const autoScroll = () => {
        if (scroller) {
          const r = scroller.getBoundingClientRect();
          const over = y < r.top + EDGE_PX ? y - (r.top + EDGE_PX) : Math.max(0, y - (r.bottom - EDGE_PX));
          if (over !== 0) {
            const before = scroller.scrollTop;
            scroller.scrollTop += Math.max(-1, Math.min(1, over / EDGE_PX)) * MAX_SCROLL_PX;
            if (scroller.scrollTop !== before) update();
          }
        }
        frame = requestAnimationFrame(autoScroll);
      };
      const onMove = (ev: PointerEvent) => {
        if (ev.pointerId !== pointerId) return;
        y = ev.clientY;
        if (!boxes) {
          if (Math.hypot(ev.clientX - x0, y - y0) < START_PX) return;
          const found = startIds.map((i) => rows.current.get(i)?.getBoundingClientRect());
          if (found.some((b) => !b)) return end();
          boxes = found.map((b) => ({ top: b!.top, height: b!.height }));
          scroller = scrollerOf(row);
          scroll0 = scroller?.scrollTop ?? 0;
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
    [ignore],
  );

  const rowProps = (id: string) => {
    const i = ids.indexOf(id);
    let style: CSSProperties | undefined;
    if (drag?.id === id) style = { transform: `translateY(${drag.dy}px)` };
    else if (drag && i > drag.from && i <= drag.to) style = { transform: `translateY(${-drag.step}px)` };
    else if (drag && i < drag.from && i >= drag.to) style = { transform: `translateY(${drag.step}px)` };
    return {
      ref: (el: HTMLElement | null) => {
        if (el) rows.current.set(id, el);
        else rows.current.delete(id);
      },
      style,
      "data-dragging": drag?.id === id || undefined,
      onPointerDown: (e: ReactPointerEvent<HTMLElement>) => onPointerDown(id, e),
      // The browser's own drag (a cover image) would take the pointer away.
      onDragStart: (e: { preventDefault: () => void }) => e.preventDefault(),
    };
  };

  return { rowProps, dragging: drag != null };
}
