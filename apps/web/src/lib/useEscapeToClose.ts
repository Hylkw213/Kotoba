/** Closes a modal on Escape and marks it open (via `modalState`) for as
 * long as it's mounted — see `modalState.ts` for why that flag exists.
 * Used by `EngineVoicePicker` and `ExportDialog`; mirrors the "latest
 * value ref" pattern `useKeyboardShortcuts`/`PlayerContext` use elsewhere
 * so the listener (attached once, on mount) never sees a stale closure
 * over `onClose`.
 *
 * `modal: false` is for a panel beside the page (the docked voice picker):
 * it doesn't count as a modal, so the playback shortcuts keep working, and
 * Escape first goes to a modal or a player bar menu opened on top of it.
 */

import { useEffect, useRef } from "react";
import { closeModal, isModalOpen, openModal } from "./modalState";

export function useEscapeToClose(onClose: () => void, { modal = true }: { modal?: boolean } = {}): void {
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (modal) openModal();
    function onKeyDown(e: KeyboardEvent): void {
      if (e.key === "Escape") {
        if (!modal && (isModalOpen() || document.querySelector(".player-bar-popover"))) return;
        e.preventDefault();
        onCloseRef.current();
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      if (modal) closeModal();
    };
  }, [modal]);
}
