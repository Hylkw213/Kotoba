/** Closes a modal on Escape and marks it open (via `modalState`) for as
 * long as it's mounted — see `modalState.ts` for why that flag exists.
 * Mirrors the "latest
 * value ref" pattern `useKeyboardShortcuts`/`PlayerContext` use elsewhere
 * so the listener (attached once, on mount) never sees a stale closure
 * over `onClose`.
 *
 * `modal: false` is for a panel beside the page (the docked voice picker):
 * it doesn't count as a modal, so the playback shortcuts keep working, and
 * Escape first goes to a modal or a player bar menu opened on top of it.
 *
 * With one modal over another (the voice picker over Settings), Escape
 * closes only the top one.
 *
 * Dialogs get this from `<Modal>` (`ui/molecules/Modal.tsx`); call it
 * yourself only for something that isn't one.
 */

import { useEffect, useRef } from "react";
import { closeModal, isModalOpen, openModal } from "./modalState";

/** The open modals, the top one last. */
const stack: symbol[] = [];

export function useEscapeToClose(
  onClose: () => void,
  { modal = true, enabled = true }: { modal?: boolean; enabled?: boolean } = {},
): void {
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!enabled) return;
    const self = Symbol("modal");
    if (modal) {
      openModal();
      stack.push(self);
    }
    function onKeyDown(e: KeyboardEvent): void {
      if (e.key === "Escape") {
        if (!modal && (isModalOpen() || document.querySelector(".player-bar-popover"))) return;
        // `defaultPrevented`: the modal that was on top has just taken it.
        if (modal && (e.defaultPrevented || stack[stack.length - 1] !== self)) return;
        e.preventDefault();
        onCloseRef.current();
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      if (modal) {
        closeModal();
        stack.splice(stack.indexOf(self), 1);
      }
    };
  }, [modal, enabled]);
}
