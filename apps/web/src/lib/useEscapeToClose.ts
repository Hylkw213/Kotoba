/** Closes a modal on Escape and marks it open (via `modalState`) for as
 * long as it's mounted — see `modalState.ts` for why that flag exists.
 * Used by `EngineVoicePicker` and `ExportDialog`; mirrors the "latest
 * value ref" pattern `useKeyboardShortcuts`/`PlayerContext` use elsewhere
 * so the listener (attached once, on mount) never sees a stale closure
 * over `onClose`.
 */

import { useEffect, useRef } from "react";
import { closeModal, openModal } from "./modalState";

export function useEscapeToClose(onClose: () => void): void {
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    openModal();
    function onKeyDown(e: KeyboardEvent): void {
      if (e.key === "Escape") {
        e.preventDefault();
        onCloseRef.current();
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      closeModal();
    };
  }, []);
}
