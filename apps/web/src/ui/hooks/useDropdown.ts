import { useCallback, useRef, useState } from "react";
import { useOutsidePress } from "./useOutsidePress";

/** Open state for a button that opens a menu or popover beside it. A press
 * outside `wrapRef` (the element holding both) closes it; `close(true)`
 * hands focus back to the button. Spread `triggerProps` on the button. */
export function useDropdown<W extends HTMLElement = HTMLSpanElement, T extends HTMLElement = HTMLButtonElement>({
  onOpenChange,
}: { onOpenChange?: (open: boolean) => void } = {}) {
  const [open, setOpenState] = useState(false);
  const wrapRef = useRef<W>(null);
  const triggerRef = useRef<T>(null);
  const changed = useRef(onOpenChange);
  changed.current = onOpenChange;

  const setOpen = useCallback((next: boolean) => {
    setOpenState(next);
    changed.current?.(next);
  }, []);
  const close = useCallback(
    (refocus = false) => {
      setOpen(false);
      if (refocus) triggerRef.current?.focus();
    },
    [setOpen],
  );

  useOutsidePress(wrapRef, open, () => close(false));

  return {
    open,
    setOpen,
    toggle: () => setOpen(!open),
    close,
    wrapRef,
    triggerRef,
    triggerProps: {
      "aria-haspopup": "menu" as const,
      "aria-expanded": open,
      onClick: () => setOpen(!open),
    },
  };
}
