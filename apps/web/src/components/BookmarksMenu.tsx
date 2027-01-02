/** The Bookmarks button in the reader's top bar (next to Chapters) and its
 * panel: every bookmark of the book in reading order with its quote, note and
 * chapter; click to jump, edit or delete from the row, export all as
 * Markdown. */

import { useMemo } from "react";
import { usePlayer } from "../player/PlayerContext";
import { jumpToBookmark, sayBookmarkFailed } from "../player/bookmarkActions";
import { useBookmarksStore } from "../store/bookmarks";
import { useReaderStore } from "../store/reader";
import { bookmarksToMarkdown, notesFileName, sentenceOrder, sortByPosition } from "../lib/bookmarks";
import { BookmarkListGlyph } from "../ui/icons";
import { Button, EmptyState, IconButton, Popover, RowButton, useDropdown } from "../ui";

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
  const menu = useDropdown<HTMLDivElement>();
  const { open, setOpen } = menu;

  const order = useMemo(() => (text ? sentenceOrder(text) : new Map<string, number>()), [text]);
  const sorted = useMemo(() => sortByPosition(items, order), [items, order]);

  return (
    <div className="chapters-menu bookmarks-menu" ref={menu.wrapRef}>
      <IconButton
        ref={menu.triggerRef}
        className="reader-icon-button reader-bookmarks-button"
        label={`Bookmarks (${items.length})`}
        title="Bookmarks and notes"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={menu.toggle}
      >
        <BookmarkListGlyph />
        {items.length > 0 && <span className="bookmarks-count">{items.length}</span>}
      </IconButton>
      {open && (
        <Popover className="chapters-menu-popover bookmarks-panel" label="Bookmarks" onClose={menu.close}>
          <div className="bookmarks-panel-head">
            <strong>Bookmarks</strong>
            <Button
              size="sm"
              className="bookmarks-export"
              disabled={items.length === 0}
              onClick={() => download(notesFileName(title), bookmarksToMarkdown(title, items, order))}
            >
              Export notes
            </Button>
          </div>
          {sorted.length === 0 && (
            <EmptyState>
              No bookmarks yet. Press B while listening, or right-click a sentence in the text.
            </EmptyState>
          )}
          <ul className="bookmarks-list">
            {sorted.map((b) => (
              <li key={b.id} className={`bookmark-row${b.lost ? " lost" : ""}`}>
                <RowButton
                  className="bookmark-row-main"
                  disabled={b.lost}
                  title={b.lost ? "This passage can't be found after the book was re-extracted" : "Jump to this bookmark"}
                  onClick={() => {
                    jumpToBookmark(player.seekToSentence, b);
                    setOpen(false);
                  }}
                >
                  <span className="bookmark-row-quote" dir="auto">{b.quote}</span>
                  {b.note && <span className="bookmark-row-note" dir="auto">{b.note}</span>}
                  <span className="bookmark-row-meta">
                    {b.lost ? "Can't find this passage" : <bdi>{b.chapter_title ?? ""}</bdi>}
                    {b.lost || b.chapter_title ? " · " : ""}
                    {formatDate(b.created_at)}
                  </span>
                </RowButton>
                <span className="bookmark-row-actions">
                  <Button variant="ghost" size="sm"
                    aria-label="Edit note"
                    title="Edit note"
                    onClick={() => {
                      useBookmarksStore.getState().openEditor({ mode: "edit", id: b.id });
                      setOpen(false);
                    }}
                  >
                    Edit
                  </Button>
                  <Button variant="ghost" size="sm"
                    aria-label="Delete bookmark"
                    title="Delete bookmark"
                    onClick={() => void useBookmarksStore.getState().remove(b.id).catch(() => sayBookmarkFailed("remove"))}
                  >
                    Delete
                  </Button>
                </span>
              </li>
            ))}
          </ul>
        </Popover>
      )}
    </div>
  );
}
