/** Cross-tab lock: pause THIS tab the instant another tab starts playing
 * (see `lib/tabLock.ts`) -- without it, opening the reader in a second tab
 * and pressing play lets two engines run at once, each wired straight to
 * the speakers. Mount-once and doc-independent: a single tab-wide lock
 * covers every doc this tab opens. */

import { useEffect } from "react";
import { TabLock } from "../../lib/tabLock";
import { pause } from "../playerActions";
import { getDoc, type PlayerRuntime } from "../playerRuntime";

export function useTabLock(rt: PlayerRuntime): void {
  useEffect(() => {
    const lock = new TabLock({
      onForcePause: (docId) => {
        if (getDoc()?.id === docId) pause(rt);
      },
    });
    rt.tabLock = lock;
    return () => {
      lock.destroy();
      rt.tabLock = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
}
