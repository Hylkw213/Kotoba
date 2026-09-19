import { useEffect, useRef, useState } from "react";
import * as api from "../api/client";
import { ApiError } from "../api/client";
import { useReaderStore } from "../store/reader";
import type { Document, LibraryBook } from "../api/types";
import { CoverThumb } from "./CoverThumb";

const PAGE_SIZE = 100;
const SEARCH_DEBOUNCE_MS = 300;

/** One tile's import lifecycle. `already_imported` from the server seeds a
 * book straight into the "imported" look without ever touching this map
 * (see `isImported` below) -- this only tracks imports that happen DURING
 * this tab session. */
type RowStatus = "idle" | "importing" | "error";

function isImported(book: LibraryBook, justImported: Set<string>): boolean {
  return book.already_imported || justImported.has(book.id);
}

/** "Library" sidebar tab: browses a folder of PDF/EPUB books configured in
 * Settings (`GET /api/library/books` -- a plain recursive filesystem scan,
 * no database) and imports them into the normal document library
 * (`POST /api/library/books/{id}/import`, identical extraction pipeline an
 * upload goes through). This is the full-tab replacement for what used to
 * be a modal dialog (`CalibreImportDialog`, since removed along with the
 * Calibre-specific backend) -- same search/pagination/per-tile import
 * state machine, just laid out as a tab's content instead of an overlay
 * (no close button, no Escape handling, no modal-state participation).
 *
 * Importing a book does NOT navigate away from this tab -- the user may
 * want to import several in one sitting; each tile tracks its own import
 * state independently, and a 409 ("already imported") is treated as
 * success, same as a fresh 201 -- the tile just flips to "Imported" either
 * way.
 */
export function LibraryFolder({ onOpenSettings }: { onOpenSettings?: () => void }) {
  const addDocument = useReaderStore((s) => s.addDocument);

  const [query, setQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [books, setBooks] = useState<LibraryBook[] | null>(null);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState<string | null>(null);

  const [rowStatus, setRowStatus] = useState<Record<string, RowStatus>>({});
  const [rowError, setRowError] = useState<Record<string, string>>({});
  // Books imported (or 409'd) during this tab session -- merged with each
  // book's own `already_imported` in `isImported` above, since a
  // freshly-imported book's entry in `books` still has `already_imported:
  // false` (we don't refetch the list after every import).
  const [justImported, setJustImported] = useState<Set<string>>(new Set());

  // Debounce search input -> `debouncedQuery`. Runs immediately on mount
  // (initial `query`/`debouncedQuery` are both "") so the first page loads
  // without an artificial delay; only actual typing gets debounced.
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedQuery(query), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [query]);

  // `requestIdRef` guards against a slow, now-superseded request (e.g. the
  // very first keystroke's fetch) landing after a later one and clobbering
  // fresher results.
  const requestIdRef = useRef(0);

  async function fetchBooks(q: string, off: number, append: boolean): Promise<void> {
    const id = ++requestIdRef.current;
    setLoading(true);
    try {
      const resp = await api.getLibraryBooks({ q: q || undefined, limit: PAGE_SIZE, offset: off });
      if (requestIdRef.current !== id) return;
      setTotal(resp.total);
      setBooks((prev) => (append ? [...(prev ?? []), ...resp.books] : resp.books));
      setListError(null);
    } catch (err) {
      if (requestIdRef.current !== id) return;
      setListError(err instanceof Error ? err.message : String(err));
      if (!append) setBooks([]);
    } finally {
      if (requestIdRef.current === id) setLoading(false);
    }
  }

  useEffect(() => {
    setOffset(0);
    void fetchBooks(debouncedQuery, 0, false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debouncedQuery]);

  function handleLoadMore(): void {
    const nextOffset = offset + PAGE_SIZE;
    setOffset(nextOffset);
    void fetchBooks(debouncedQuery, nextOffset, true);
  }

  async function handleImport(book: LibraryBook): Promise<void> {
    setRowStatus((s) => ({ ...s, [book.id]: "importing" }));
    setRowError((s) => {
      const next = { ...s };
      delete next[book.id];
      return next;
    });
    try {
      const doc: Document = await api.importLibraryBook(book.id);
      setJustImported((s) => new Set(s).add(book.id));
      setRowStatus((s) => ({ ...s, [book.id]: "idle" }));
      addDocument(doc);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        // Already imported elsewhere -- treat as success, not an error.
        setJustImported((s) => new Set(s).add(book.id));
        setRowStatus((s) => ({ ...s, [book.id]: "idle" }));
        return;
      }
      setRowStatus((s) => ({ ...s, [book.id]: "error" }));
      setRowError((s) => ({ ...s, [book.id]: err instanceof Error ? err.message : String(err) }));
    }
  }

  const showConfigureLink = listError != null;

  return (
    <div className="library-panel">
      <input
        type="text"
        className="libraryfolder-search-input"
        placeholder="Search title…"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        aria-label="Search library folder"
      />

      {showConfigureLink ? (
        <div className="libraryfolder-empty-state">
          <p className="libraryfolder-empty-message">{listError}</p>
          {onOpenSettings && (
            <button type="button" className="libraryfolder-open-settings" onClick={onOpenSettings}>
              Open Settings
            </button>
          )}
        </div>
      ) : books === null ? (
        <p className="libraryfolder-empty-message">Loading…</p>
      ) : books.length === 0 ? (
        <p className="libraryfolder-empty-message">
          {debouncedQuery ? "No books match your search." : "No books found in this folder."}
        </p>
      ) : (
        <div className="library">
          {books.map((book) => (
            <LibraryFolderTile
              key={book.id}
              book={book}
              imported={isImported(book, justImported)}
              status={rowStatus[book.id] ?? "idle"}
              error={rowError[book.id]}
              onImport={() => void handleImport(book)}
            />
          ))}
        </div>
      )}

      {books !== null && !showConfigureLink && total > books.length && (
        <button type="button" className="libraryfolder-load-more" disabled={loading} onClick={handleLoadMore}>
          {loading ? "Loading…" : "Load more"}
        </button>
      )}
    </div>
  );
}

function LibraryFolderTile({
  book,
  imported,
  status,
  error,
  onImport,
}: {
  book: LibraryBook;
  imported: boolean;
  status: RowStatus;
  error: string | undefined;
  onImport: () => void;
}) {
  return (
    <div className="library-item libraryfolder-tile">
      <div className="library-item-cover-wrap">
        <CoverThumb src={api.libraryCoverUrl(book.id)} hasCover={book.has_cover} />
      </div>
      <div className="library-item-info">
        <div className="library-item-row">
          <span className="library-item-title">{book.title}</span>
          <span className="library-item-format-badge">{book.format}</span>
        </div>
        {status === "error" && error && <span className="libraryfolder-row-error">{error}</span>}
        {imported ? (
          <span className="libraryfolder-imported-badge">Imported</span>
        ) : status === "importing" ? (
          <button type="button" className="libraryfolder-import-button" disabled>
            Importing…
          </button>
        ) : (
          <button type="button" className="libraryfolder-import-button" onClick={onImport}>
            {status === "error" ? "Retry" : "Import"}
          </button>
        )}
      </div>
    </div>
  );
}
