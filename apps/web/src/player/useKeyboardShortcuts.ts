/** React glue for `keyboardShortcuts.ts` — mirrors the "latest value ref"
 * pattern `PlayerContext` uses elsewhere so the listener (attached once per
 * `enabled` toggle) never sees a stale closure over `actions`. */

import { useEffect, useRef } from "react";
import { attachKeyboardShortcuts, type KeyboardShortcutActions } from "./keyboardShortcuts";

export function useKeyboardShortcuts(actions: KeyboardShortcutActions, enabled: boolean): void {
  const actionsRef = useRef(actions);
  actionsRef.current = actions;

  useEffect(() => {
    if (!enabled) return;
    return attachKeyboardShortcuts(document, {
      toggle: () => actionsRef.current.toggle(),
      seekRelativeSentence: (dir) => actionsRef.current.seekRelativeSentence(dir),
      skip: (dir) => actionsRef.current.skip(dir),
      bookmark: () => actionsRef.current.bookmark(),
      saySlowly: () => actionsRef.current.saySlowly(),
      prevChapter: () => actionsRef.current.prevChapter(),
      nextChapter: () => actionsRef.current.nextChapter(),
      getSpeed: () => actionsRef.current.getSpeed(),
      setSpeed: (speed) => actionsRef.current.setSpeed(speed),
      toggleHelp: () => actionsRef.current.toggleHelp(),
      isHelpOpen: () => actionsRef.current.isHelpOpen(),
      closeHelp: () => actionsRef.current.closeHelp(),
      toggleFocus: () => actionsRef.current.toggleFocus(),
      isFocusMode: () => actionsRef.current.isFocusMode(),
      exitFocus: () => actionsRef.current.exitFocus(),
      toggleSidebar: () => actionsRef.current.toggleSidebar(),
    });
  }, [enabled]);
}
