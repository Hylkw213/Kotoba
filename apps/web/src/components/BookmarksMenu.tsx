/** The Bookmarks button in the reader's top bar (next to Chapters) and its
 * panel: every bookmark of the book in reading order with its quote, note and
 * chapter; click to jump, edit or delete from the row, export all as
 * Markdown. */

import { useEffect, useMemo, useRef, useState } from "react";
import { usePlayer } from "../player/PlayerContext";
import { jumpToBookmark } from "../player/bookmarkActions";
import { useBookmarksStore } from "../store/bookmarks";
import { useReaderStore } from "../store/reader";
import { bookmarksToMarkdown, notesFileName, sentenceOrder, sortByPosition } from "../lib/bookmarks";
import { BookmarkListGlyph } from "./BookmarkIcons";

function formatDate(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

function download(name: string, body: string): void {
  const url = URL.createObjectURL(new Blob([body], { type: "text/markdown;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function BookmarksMenu() {
  const player = usePlayer();
  const items = useBookmarksStore((s) => s.items);
  const text = useReaderStore((s) => s.text);
  const title = useReaderStore((s) => s.currentDoc?.title ?? "Book");
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  const order = useMemo(() => (text ? sentenceOrder(text) : new Map<string, number>()), [text]);
  const sorted = useMemo(() => sortByPosition(items, order), [items, order]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey, true);
    };
  }, [open]);

  return (
    <div className="chapters-menu bookmarks-menu" ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        className="reader-icon-button reader-bookmarks-button"
        aria-label={`Bookmarks (${items.length})`}
        title="Bookmarks and notes"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        <BookmarkListGlyph />
        {items.length > 0 && <span className="bookmarks-count">{items.length}</span>}
      </button>
      {open && (
        <div className="chapters-menu-popover bookmarks-panel" role="dialog" aria-label="Bookmarks">
          <div className="bookmarks-panel-head">
            <strong>Bookmarks</strong>
            <button
              type="button"
              className="bookmarks-export"
              disabled={items.length === 0}
              onClick={() => download(notesFileName(title), bookmarksToMarkdown(title, items, order))}
            >
              Export notes
            </button>
          </div>
          {sorted.length === 0 && (
            <p className="bookmarks-empty">
              No bookmarks yet. Press B while listening, or right-click a sentence in the text.
            </p>
          )}
          <ul className="bookmarks-list">
            {sorted.map((b) => (
              <li key={b.id} className={`bookmark-row${b.lost ? " lost" : ""}`}>
                <button
                  type="button"
                  className="bookmark-row-main"
                  disabled={b.lost}
                  title={b.lost ? "This passage can't be found after the book was re-extracted" : "Jump to this bookmark"}
                  onClick={() => {
                    jumpToBookmark(player.seekToSentence, b);
                    setOpen(false);
                  }}
                >
                  <span className="bookmark-row-quote">{b.quote}</span>
                  {b.note && <span className="bookmark-row-note">{b.note}</span>}
                  <span className="bookmark-row-meta">
                    {b.lost ? "Can't find this passage" : (b.chapter_title ?? "")}
                    {!b.lost && b.chapter_title ? " · " : ""}
                    {formatDate(b.created_at)}
                  </span>
                </button>
                <span className="bookmark-row-actions">
                  <button
                    type="button"
                    aria-label="Edit note"
                    title="Edit note"
                    onClick={() => {
                      useBookmarksStore.getState().openEditor({ mode: "edit", id: b.id });
                      setOpen(false);
                    }}
                  >
                    Edit
                  </button>
                  <button
                    type="button"
                    aria-label="Delete bookmark"
                    title="Delete bookmark"
                    onClick={() => void useBookmarksStore.getState().remove(b.id).catch(() => {})}
                  >
                    Delete
                  </button>
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
