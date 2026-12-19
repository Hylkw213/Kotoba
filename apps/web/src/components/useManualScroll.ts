import { useEffect, type RefObject } from "react";

const SCROLL_KEYS = new Set(["PageUp", "PageDown", "ArrowUp", "ArrowDown", "Home", "End", " "]);

/** Calls `onManualScroll` when the user scrolls the reader themselves: wheel,
 * touch, or a scrolling key -- the signals that can't be confused with our
 * own scrolling. `onManualScroll` must be stable. */
export function useManualScroll(container: () => HTMLElement | null, onManualScroll: () => void): void {
  useEffect(() => {
    const el = container();
    if (!el) return;
    function onKey(e: KeyboardEvent) {
      if (!SCROLL_KEYS.has(e.key) || e.ctrlKey || e.metaKey || e.altKey) return;
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "BUTTON" || t.isContentEditable)) return;
      onManualScroll();
    }
    function onWheel(e: WheelEvent) {
      if (!e.ctrlKey) onManualScroll(); // with Ctrl it zooms
    }
    el.addEventListener("wheel", onWheel, { passive: true });
    el.addEventListener("touchmove", onManualScroll, { passive: true });
    el.addEventListener("keydown", onKey);
    return () => {
      el.removeEventListener("wheel", onWheel);
      el.removeEventListener("touchmove", onManualScroll);
      el.removeEventListener("keydown", onKey);
    };
    // `container` only looks the element up; it is there for as long as the caller is.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onManualScroll]);
}

export function elementOf(ref: RefObject<HTMLElement | null>): () => HTMLElement | null {
  return () => ref.current;
}
