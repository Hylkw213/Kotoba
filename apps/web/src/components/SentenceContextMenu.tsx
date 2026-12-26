/** Right-click menu on the reader text: bookmark the sentence under the
 * pointer, or the sentences of the current selection (a range). Used by
 * `TextView`. */

import { useCallback, useEffect, useRef, useState, type MouseEvent as ReactMouseEvent, type ReactNode, type RefObject } from "react";
import { sentenceText } from "../lib/bookmarks";
import { useBookmarksStore } from "../store/bookmarks";
import { usePlayer } from "../player/PlayerContext";
import { useLearningStore } from "../store/learning";
import { useReaderStore } from "../store/reader";
import { Menu, MenuItem, MenuSeparator, useOutsidePress } from "../ui";

interface MenuState {
  x: number;
  y: number;
  sentenceId: string;
  endSentenceId: string | null;
  quote: string;
  /** Every sentence it is about. */
  ids: string[];
  /** An existing bookmark that covers the clicked sentence. */
  existingId: string | null;
}

function sentenceIdOf(node: EventTarget | null): string | null {
  const el = node instanceof Element ? node : node instanceof Node ? node.parentElement : null;
  return el?.closest("[data-sentence-id]")?.getAttribute("data-sentence-id") ?? null;
}

/** Ids of the rendered sentences the (non-collapsed) selection touches, in
 * document order; empty without a selection. */
export function selectedSentenceIds(root: Element | null): string[] {
  const sel = typeof window !== "undefined" ? window.getSelection?.() : null;
  if (!root || !sel || sel.isCollapsed || sel.rangeCount === 0) return [];
  const range = sel.getRangeAt(0);
  const ids: string[] = [];
  root.querySelectorAll("[data-sentence-id]").forEach((el) => {
    if (range.intersectsNode(el)) ids.push(el.getAttribute("data-sentence-id")!);
  });
  return ids;
}

export function useSentenceContextMenu(
  columnRef: RefObject<HTMLElement | null>,
  /** sentence id -> id of a bookmark covering it. */
  bookmarkBySentence: ReadonlyMap<string, string>,
): { onContextMenu: (e: ReactMouseEvent) => void; menu: ReactNode } {
  const player = usePlayer();
  const [state, setState] = useState<MenuState | null>(null);
  const close = useCallback(() => setState(null), []);

  const onContextMenu = useCallback(
    (e: ReactMouseEvent) => {
      const clicked = sentenceIdOf(e.target);
      if (!clicked) return;
      const text = useReaderStore.getState().text;
      if (!text) return;
      e.preventDefault();
      const selected = selectedSentenceIds(columnRef.current);
      // A selection only counts when the click landed inside it.
      const useSelection = selected.length > 0 && selected.includes(clicked);
      const ids = useSelection ? selected : [clicked];
      const first = ids[0];
      const last = ids[ids.length - 1];
      setState({
        x: e.clientX,
        y: e.clientY,
        sentenceId: first,
        ids,
        endSentenceId: last !== first ? last : null,
        quote: ids.map((id) => sentenceText(text, id)).join(" "),
        existingId: ids.length === 1 ? (bookmarkBySentence.get(clicked) ?? null) : null,
      });
    },
    [columnRef, bookmarkBySentence],
  );

  // Escape is the menu's own; a click outside, a scroll or leaving the
  // window closes it too.
  const menuRef = useRef<HTMLDivElement>(null);
  useOutsidePress(menuRef, !!state, close);
  useEffect(() => {
    if (!state) return;
    window.addEventListener("scroll", close, true);
    window.addEventListener("blur", close);
    return () => {
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("blur", close);
    };
  }, [state, close]);

  let menu: ReactNode = null;
  if (state) {
    const learning = useLearningStore.getState();
    const range = state.endSentenceId !== null;
    const run = (fn: () => void | Promise<unknown>) => () => {
      close();
      void Promise.resolve(fn()).catch(() => {});
    };
    const docId = useBookmarksStore.getState().docId;
    menu = (
      <Menu
        ref={menuRef}
        className="sentence-menu"
        label="Bookmark"
        onClose={close}
        style={{ left: Math.min(state.x, window.innerWidth - 220), top: Math.min(state.y, window.innerHeight - 120) }}
      >
        {learning.language && (
          <>
            <MenuItem
              onSelect={run(() => {
                useReaderStore.getState().setFollowingPlayback(true);
                player.seekToSentence(state.sentenceId);
              })}
            >
              Read from here
            </MenuItem>
            <MenuSeparator />
          </>
        )}
        {state.existingId ? (
          <>
            <MenuItem onSelect={run(() => useBookmarksStore.getState().openEditor({ mode: "edit", id: state.existingId! }))}>
              Edit bookmark note…
            </MenuItem>
            <MenuItem onSelect={run(() => useBookmarksStore.getState().remove(state.existingId!))}>
              Remove bookmark
            </MenuItem>
          </>
        ) : (
          <>
            <MenuItem
              onSelect={run(() =>
                docId
                  ? useBookmarksStore.getState().add(docId, { sentence_id: state.sentenceId, end_sentence_id: state.endSentenceId })
                  : undefined,
              )}
            >
              {range ? "Bookmark selection" : "Bookmark"}
            </MenuItem>
            <MenuItem
              onSelect={run(() =>
                useBookmarksStore.getState().openEditor({
                  mode: "new",
                  sentenceId: state.sentenceId,
                  endSentenceId: state.endSentenceId,
                  quote: state.quote,
                }),
              )}
            >
              {range ? "Bookmark selection with note…" : "Bookmark with note…"}
            </MenuItem>
          </>
        )}
        {learning.language && (
          <>
            <MenuSeparator />
            {learning.text?.kind === "edition" && (
              <MenuItem onSelect={run(() => learning.setDialog({ kind: "match", sentenceIds: state.ids.slice(0, 20) }))}>
                Correct the translation…
              </MenuItem>
            )}
            <MenuItem
              onSelect={run(() => {
                learning.setLoop({ start: state.ids[0], end: state.ids[state.ids.length - 1] });
                useReaderStore.getState().setFollowingPlayback(true);
                player.seekToSentence(state.ids[0]);
              })}
            >
              {range ? "Repeat the selection" : "Repeat this sentence"}
            </MenuItem>
            {learning.loop && <MenuItem onSelect={run(() => learning.setLoop(null))}>Stop repeating</MenuItem>}
          </>
        )}
      </Menu>
    );
  }
  return { onContextMenu, menu };
}
