import { useCallback, useEffect, useRef, useState } from "react";
import { IconClose, IconSearch } from "./icons";
import { usePlayer } from "../player/PlayerContext";
import { useReaderStore } from "../store/reader";
import { isModalOpen } from "../lib/modalState";
import { buildQuote, searchBook, type BookSearchHit, type BookSearchResult } from "../lib/bookSearch";

/** Debounce for re-searching while typing. The search itself is fast once
 * the document's normalized corpus is built (first search pays that
 * one-time cost), so this is about not re-scanning on every keystroke of
 * a long query, not about heavy work. */
const DEBOUNCE_MS = 200;
/** How many hit rows to render at most — a single character matches
 * thousands of sentences; the count line still reports the full total. */
const MAX_ROWS = 200;

/** The reader's search overlay (issue #63): Ctrl+F (or the top-bar
 * button) searches the open book's *text*, not just its title. Hits list
 * chapter, page and a short quote; clicking one (or Enter) moves the
 * playhead to that sentence — the same mechanism bookmarks use to
 * restore position (`setFollowingPlayback` + `seekToSentence`). */
export function BookSearch() {
  const player = usePlayer();
  const text = useReaderStore((s) => s.text);
  const format = useReaderStore((s) => s.currentDoc?.format);

  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<BookSearchResult | null>(null);
  const [active, setActive] = useState(0);

  const triggerRef = useRef<HTMLButtonElement>(null);
  // Wraps the trigger button AND the panel (as in `BookmarksMenu`), so
  // the outside-click handler below treats the button as inside.
  const rootRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const rowRefs = useRef<Array<HTMLButtonElement | null>>([]);

  const ready = text !== null;
  const hits = result?.hits ?? [];
  const total = result?.total ?? 0;

  // Close the panel if the document goes away underneath it.
  useEffect(() => {
    if (!ready && open) {
      setOpen(false);
      setResult(null);
      setQuery("");
    }
  }, [ready, open]);

  // Debounced search. Recomputes on every settled keystroke; the empty
  // query clears results. The previous query's result is dropped the
  // moment the query changes, so an Enter pressed before the new search
  // settles jumps nowhere instead of to an old hit.
  useEffect(() => {
    if (!open || !text) return;
    const q = query.trim();
    if (q.length === 0) {
      setResult(null);
      setBusy(false);
      setActive(0);
      return;
    }
    setBusy(true);
    setResult(null);
    const t = setTimeout(() => {
      setResult(searchBook(text, q, MAX_ROWS));
      setActive(0);
      setBusy(false);
    }, DEBOUNCE_MS);
    return () => clearTimeout(t);
  }, [query, open, text]);

  const close = useCallback(
    (refocusTrigger: boolean) => {
      setOpen(false);
      if (refocusTrigger) triggerRef.current?.focus();
    },
    [],
  );

  const openPanel = useCallback(() => {
    setOpen(true);
    // Focus lands in the input on the next frame (the input mounts now).
    requestAnimationFrame(() => inputRef.current?.focus());
  }, []);

  const toggle = useCallback(() => {
    if (open) close(true);
    else openPanel();
  }, [open, close, openPanel]);

  const focusRow = (i: number) => {
    const row = rowRefs.current[i];
    row?.focus();
    row?.scrollIntoView?.({ block: "nearest" });
  };

  const jumpTo = useCallback(
    (hit: BookSearchHit) => {
      // Same mechanism as jumping to a bookmark: the reader follows the
      // playhead, so it scrolls to the hit's sentence (switching chapter
      // first if the hit is in another one).
      useReaderStore.getState().setFollowingPlayback(true);
      player.seekToSentence(hit.sentenceId);
      close(true);
    },
    [player, close],
  );

  // Ctrl/Cmd+F opens the panel from anywhere in the reader (unless a
  // modal is up or the keypress lands in an editable target).
  useEffect(() => {
    if (!ready) return;
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== "f") return;
      if (isModalOpen()) return;
      const target = e.target as HTMLElement | null;
      if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable)) {
        return;
      }
      e.preventDefault();
      if (!open) openPanel();
      else inputRef.current?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [ready, open, openPanel]);

  // While the panel is open: Escape closes (captured, like ChaptersMenu,
  // so it wins over the reader's global shortcuts), Enter in the
  // input or on a result row jumps to the active hit (Enter on the Close
  // button instead fires the button's own click), the arrows move between rows (ArrowDown from
  // the input drops into the list). The arrows stop propagation so they
  // never reach the player's global shortcut handler, which would read
  // them as a speed change.
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        close(true);
        return;
      }
      if (hits.length === 0) return;
      const onHit =
        e.target === inputRef.current || (e.target instanceof HTMLElement && e.target.closest(".book-search-hit") !== null);
      if (e.key === "ArrowDown") {
        e.preventDefault();
        e.stopPropagation();
        const next = active + 1 >= hits.length ? 0 : active + 1;
        setActive(next);
        focusRow(next);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        e.stopPropagation();
        const next = active - 1 < 0 ? hits.length - 1 : active - 1;
        setActive(next);
        focusRow(next);
      } else if (e.key === "Enter" && onHit) {
        e.preventDefault();
        jumpTo(hits[active]);
      }
    };
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, [open, hits, active, close, jumpTo]);

  // Close on a click outside the component (the trigger button is inside
  // `rootRef`, so clicking it while open just re-toggles via its own
  // onClick, as in `BookmarksMenu`).
  useEffect(() => {
    if (!open) return;
    const onClick = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) close(true);
    };
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, [open, close]);

  const countText = busy
    ? "Searching…"
    : total === 0
      ? `No matches for “${query.trim()}”`
      : `${total} ${total === 1 ? "match" : "matches"}${total > hits.length ? ` — showing the first ${hits.length}` : ""}`;

  return (
    <div className="book-search" ref={rootRef}>
      <button
        ref={triggerRef}
        className="reader-icon-button book-search-button"
        title="Search this book (Ctrl+F)"
        aria-label="Search this book (Ctrl+F)"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={toggle}
      >
        <IconSearch />
      </button>
      {open && (
        <div className="book-search-popover" role="dialog" aria-label="Search this book">
          <div className="book-search-input-row">
            <input
              ref={inputRef}
              type="text"
              className="book-search-input"
              placeholder="Search this book…"
              aria-label="Search this book"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <button className="book-search-close" aria-label="Close search" onClick={() => close(true)}>
              <IconClose />
            </button>
          </div>
          <div className="book-search-body" role={hits.length > 0 ? "listbox" : undefined} aria-label={hits.length > 0 ? "Search results" : undefined}>
            {busy && <div className="book-search-empty">Searching…</div>}
            {!busy && query.trim().length > 0 && hits.length === 0 && (
              <div className="book-search-empty">No matches in this book.</div>
            )}
            {!busy &&
              query.trim().length > 0 &&
              hits.map((hit, i) => {
                const quote = buildQuote(hit.sentenceText, hit.matchStart, hit.matchEnd);
                return (
                  <button
                    key={hit.sentenceId}
                    ref={(el) => {
                      rowRefs.current[i] = el;
                    }}
                    className={`book-search-hit${i === active ? " active" : ""}`}
                    role="option"
                    aria-selected={i === active}
                    onFocus={() => setActive(i)} // a row reached with Tab becomes the one Enter jumps to
                    onClick={() => jumpTo(hit)}
                  >
                    <span className="book-search-hit-meta">
                      <span className="book-search-hit-chapter">{hit.chapterTitle || "Untitled"}</span>
                      <span className="book-search-hit-page">
                        {format === "pdf" ? `p. ${hit.page + 1}` : `Section ${hit.page + 1}`}
                      </span>
                    </span>
                    <span className="book-search-hit-quote">
                      {quote.truncatedBefore && "…"}
                      {quote.before}
                      <mark>{quote.match}</mark>
                      {quote.after}
                      {quote.truncatedAfter && "…"}
                    </span>
                  </button>
                );
              })}
            {!busy && query.trim().length === 0 && (
              <div className="book-search-empty">Type to search this book’s text.</div>
            )}
          </div>
          {query.trim().length > 0 && <div className="book-search-count">{countText}</div>}
        </div>
      )}
    </div>
  );
}
