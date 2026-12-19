import { type RefObject, useEffect, useRef } from "react";

const FOCUSABLE =
  'a[href], button:not(:disabled), input:not(:disabled):not([type="radio"]:not(:checked)), select:not(:disabled), textarea:not(:disabled), [tabindex]';

function stops(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>(FOCUSABLE)].filter(
    (el) => el.tabIndex >= 0 && (el.checkVisibility?.() ?? true),
  );
}

/** Keeps the keyboard inside a modal while it is open: focus moves in
 * (to `initial`, else the modal itself), Tab goes round, and closing gives
 * focus back to what had it. The element needs `tabIndex={-1}`. */
export function useModalFocus<T extends HTMLElement>(initial?: string, enabled = true): RefObject<T | null> {
  const ref = useRef<T | null>(null);

  useEffect(() => {
    const root = ref.current;
    if (!enabled || !root) return;
    const opener = document.activeElement;
    const first = initial ? root.querySelector<HTMLElement>(initial) : null;
    (first ?? root).focus();

    function onKeyDown(e: KeyboardEvent): void {
      if (e.key !== "Tab") return;
      const all = stops(root!);
      if (all.length === 0) return;
      const last = all[all.length - 1];
      const at = document.activeElement;
      if (e.shiftKey && (at === all[0] || at === root)) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && at === last) {
        e.preventDefault();
        all[0].focus();
      }
    }
    root.addEventListener("keydown", onKeyDown);
    return () => {
      root.removeEventListener("keydown", onKeyDown);
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
    // Once per opening.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled]);

  return ref;
}
