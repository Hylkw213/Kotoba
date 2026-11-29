/** Right-click menu on the reader text: bookmark the sentence under the
 * pointer, or the sentences of the current selection (a range). Used by
 * `TextView`. */

import { useCallback, useEffect, useState, type MouseEvent as ReactMouseEvent, type ReactNode, type RefObject } from "react";
import { sentenceText } from "../lib/bookmarks";
import { useBookmarksStore } from "../store/bookmarks";
import { useReaderStore } from "../store/reader";

interface MenuState {
  x: number;
  y: number;
  sentenceId: string;
  endSentenceId: string | null;
  quote: string;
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
        endSentenceId: last !== first ? last : null,
        quote: ids.map((id) => sentenceText(text, id)).join(" "),
        existingId: ids.length === 1 ? (bookmarkBySentence.get(clicked) ?? null) : null,
      });
    },
    [columnRef, bookmarkBySentence],
  );

  useEffect(() => {
    if (!state) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    const onDown = (e: MouseEvent) => {
      if (!(e.target instanceof Element) || !e.target.closest(".sentence-menu")) close();
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onDown);
    window.addEventListener("scroll", close, true);
    window.addEventListener("blur", close);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("blur", close);
    };
  }, [state, close]);

  let menu: ReactNode = null;
  if (state) {
    const range = state.endSentenceId !== null;
    const run = (fn: () => void | Promise<unknown>) => () => {
      close();
      void Promise.resolve(fn()).catch(() => {});
    };
    const docId = useBookmarksStore.getState().docId;
    menu = (
      <div
        className="sentence-menu"
        role="menu"
        style={{ left: Math.min(state.x, window.innerWidth - 220), top: Math.min(state.y, window.innerHeight - 120) }}
      >
        {state.existingId ? (
          <>
            <button
              type="button"
              role="menuitem"
              onClick={run(() => useBookmarksStore.getState().openEditor({ mode: "edit", id: state.existingId! }))}
            >
              Edit bookmark note…
            </button>
            <button type="button" role="menuitem" onClick={run(() => useBookmarksStore.getState().remove(state.existingId!))}>
              Remove bookmark
            </button>
          </>
        ) : (
          <>
            <button
              type="button"
              role="menuitem"
              onClick={run(() =>
                docId
                  ? useBookmarksStore.getState().add(docId, { sentence_id: state.sentenceId, end_sentence_id: state.endSentenceId })
                  : undefined,
              )}
            >
              {range ? "Bookmark selection" : "Bookmark"}
            </button>
            <button
              type="button"
              role="menuitem"
              onClick={run(() =>
                useBookmarksStore.getState().openEditor({
                  mode: "new",
                  sentenceId: state.sentenceId,
                  endSentenceId: state.endSentenceId,
                  quote: state.quote,
                }),
              )}
            >
              {range ? "Bookmark selection with note…" : "Bookmark with note…"}
            </button>
          </>
        )}
      </div>
    );
  }
  return { onContextMenu, menu };
}
