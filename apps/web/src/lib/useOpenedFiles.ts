import { useEffect, useRef } from "react";
import { getDesktopBridge } from "./desktop";

/** Desktop only: follows files opened with Kotoba from the file manager,
 * which the desktop shell imports itself (`apps/desktop/src/openfiles.js`).
 * Asks once on mount too, for files handled before this page was listening. */
export function useOpenedFiles(handlers: { onLibraryChanged: () => void; onOpen: (docId: string) => void }): void {
  const latest = useRef(handlers);
  latest.current = handlers;
  useEffect(() => {
    const bridge = getDesktopBridge()?.openedFiles;
    if (!bridge) return;
    let stopped = false;
    const take = async () => {
      if (stopped) return;
      try {
        const { docId, changed } = await bridge.take();
        if (changed) latest.current.onLibraryChanged();
        if (docId) latest.current.onOpen(docId);
      } catch {
        // The window is closing.
      }
    };
    const off = bridge.onChanged(() => void take());
    void take();
    return () => {
      stopped = true;
      off();
    };
  }, []);
}
