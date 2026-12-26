import { type RefObject, useEffect, useRef } from "react";

/** While `active`, a press anywhere outside `ref` calls `onPress`: how
 * every menu and popover closes on a click beside it. */
export function useOutsidePress(ref: RefObject<HTMLElement | null>, active: boolean, onPress: (e: Event) => void): void {
  const latest = useRef(onPress);
  latest.current = onPress;
  useEffect(() => {
    if (!active) return;
    const onDown = (e: Event) => {
      if (ref.current && !ref.current.contains(e.target as Node)) latest.current(e);
    };
    // Both: a touch or pen gives pointerdown, tests and old code mousedown.
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("mousedown", onDown);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("mousedown", onDown);
    };
  }, [ref, active]);
}
