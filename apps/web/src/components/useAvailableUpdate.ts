import { useEffect, useState } from "react";
import { getDesktopBridge } from "../lib/desktop";
import { serverState, serverUpdates } from "../lib/server";

/** Settings > Updates says which version to mark (a string, or null), after
 * a check, a skip or a switch there. */
export const UPDATE_MARK_EVENT = "kotoba:update-mark";

/** Desktop and always-on server: the newer version a check found, until it is installed or
 * skipped, for the mark on Settings (the notice goes away by itself). No
 * network use. */
export function useAvailableUpdate(): string | null {
  const [version, setVersion] = useState<string | null>(null);
  useEffect(() => {
    const updates = serverState() ? serverUpdates : getDesktopBridge()?.updates;
    if (!updates) return;
    let known = false; // something newer than get()'s answer came in
    const mark = (v: string | null) => {
      known = true;
      setVersion(v);
    };
    updates
      .get()
      .then(({ available }) => !known && setVersion(available && !available.skipped ? available.version : null))
      .catch(() => {}); // Settings shows the error
    const off = updates.onFound((u) => mark(u.version));
    const onMark = (e: Event) => mark((e as CustomEvent<string | null>).detail);
    window.addEventListener(UPDATE_MARK_EVENT, onMark);
    return () => {
      known = true;
      off();
      window.removeEventListener(UPDATE_MARK_EVENT, onMark);
    };
  }, []);
  return version;
}
