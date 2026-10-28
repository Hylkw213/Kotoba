/** Mounts the global keyboard-shortcut listener (see
 * `player/keyboardShortcuts.ts` for the key -> action mapping) and renders
 * the "?" help overlay. Rendered inside `<PlayerProvider>` (it needs
 * `usePlayer()`) as a sibling of `PlayerBar`/`TextView` in `Reader.tsx`. */

import { useState } from "react";
import { usePlayer } from "../player/PlayerContext";
import { useReaderStore } from "../store/reader";
import { useKeyboardShortcuts } from "../player/useKeyboardShortcuts";

const SHORTCUT_ROWS: Array<[string, string]> = [
  ["Space", "Play / pause"],
  ["← / →", "Previous / next sentence"],
  ["Shift + ← / →", "Previous / next chapter"],
  ["↑ / ↓", "Speed up / down"],
  ["F", "Toggle focus mode (Esc leaves it)"],
  ["B", "Hide / show the sidebar"],
  ["?", "Toggle this help"],
];

export function KeyboardShortcuts() {
  const player = usePlayer();
  const doc = useReaderStore((s) => s.currentDoc);
  const focusMode = useReaderStore((s) => s.focusMode);
  const setFocusMode = useReaderStore((s) => s.setFocusMode);
  const sidebarCollapsed = useReaderStore((s) => s.sidebarCollapsed);
  const setSidebarCollapsed = useReaderStore((s) => s.setSidebarCollapsed);
  const [helpOpen, setHelpOpen] = useState(false);

  useKeyboardShortcuts(
    {
      toggle: () => player.toggle(),
      seekRelativeSentence: (dir) => player.seekRelativeSentence(dir),
      prevChapter: () => player.prevChapter(),
      nextChapter: () => player.nextChapter(),
      getSpeed: () => doc?.speed ?? 1,
      setSpeed: (speed) => void player.setSpeed(speed),
      toggleHelp: () => setHelpOpen((v) => !v),
      isHelpOpen: () => helpOpen,
      closeHelp: () => setHelpOpen(false),
      toggleFocus: () => setFocusMode(!focusMode),
      isFocusMode: () => focusMode,
      exitFocus: () => setFocusMode(false),
      toggleSidebar: () => setSidebarCollapsed(!sidebarCollapsed),
    },
    !!doc && player.isReady,
  );

  if (!helpOpen) return null;

  return (
    <div className="shortcuts-overlay" role="dialog" aria-label="Keyboard shortcuts">
      <div className="shortcuts-overlay-header">
        <strong>Keyboard shortcuts</strong>
        <button
          type="button"
          aria-label="Close"
          className="shortcuts-overlay-close"
          onClick={() => setHelpOpen(false)}
        >
          ×
        </button>
      </div>
      <dl className="shortcuts-overlay-list">
        {SHORTCUT_ROWS.map(([key, desc]) => (
          <div key={key} className="shortcuts-overlay-row">
            <dt>{key}</dt>
            <dd>{desc}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}
