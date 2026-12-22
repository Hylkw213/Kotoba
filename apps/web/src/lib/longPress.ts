import { useCallback, useEffect, useRef } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";

/** How long a press has to be held before it counts (ms). */
export const LONG_PRESS_MS = 500;
/** How far the pointer may wander (px) before the press is a drag instead. */
const SLOP_PX = 8;

/**
 * Press and hold on a book card: `bind(cb)` gives the card's pointer
 * handlers, and `cb` runs once the primary button (or a finger) has been
 * held still for {@link LONG_PRESS_MS}. A press that starts on a control
 * inside the card (the ⋯ button, a checkbox, a menu) doesn't count.
 *
 * The click that ends a long press must not also open (or toggle) the book:
 * the card's onClick calls `takeFired()` first and stops when it is true.
 * `fired()` peeks without clearing, for onContextMenu (a long touch also
 * raises one).
 */
export function useLongPress(ms: number = LONG_PRESS_MS) {
  const timer = useRef<number | null>(null);
  const origin = useRef<{ x: number; y: number } | null>(null);
  const firedRef = useRef(false);

  const cancel = useCallback(() => {
    if (timer.current != null) window.clearTimeout(timer.current);
    timer.current = null;
    origin.current = null;
  }, []);

  useEffect(() => cancel, [cancel]);

  const bind = useCallback(
    (onLongPress: () => void) => ({
      onPointerDown: (e: ReactPointerEvent<HTMLElement>) => {
        firedRef.current = false;
        if (e.button !== 0) return;
        const control = (e.target as Element).closest("button, input, a, [role='menu']");
        if (control && control !== e.currentTarget) return;
        cancel();
        origin.current = { x: e.clientX, y: e.clientY };
        timer.current = window.setTimeout(() => {
          timer.current = null;
          origin.current = null;
          firedRef.current = true;
          onLongPress();
        }, ms);
      },
      onPointerMove: (e: ReactPointerEvent<HTMLElement>) => {
        const o = origin.current;
        if (o && Math.hypot(e.clientX - o.x, e.clientY - o.y) > SLOP_PX) cancel();
      },
      onPointerUp: cancel,
      onPointerCancel: cancel,
      onPointerLeave: cancel,
    }),
    [cancel, ms],
  );

  const takeFired = useCallback(() => {
    const f = firedRef.current;
    firedRef.current = false;
    return f;
  }, []);
  const fired = useCallback(() => firedRef.current, []);

  return { bind, takeFired, fired };
}
