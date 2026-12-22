import { useEffect, useState } from "react";
import * as api from "../api/client";
import type { LibraryStatus } from "../api/types";
import { useReaderStore } from "../store/reader";
import { ContinueRow } from "./ContinueRow";
import { Library } from "./Library";
import { BannerSlot } from "./bannerSlot";
import { SearchField } from "./SearchField";
import { CollectionChips } from "./CollectionChips";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import { useCollectionsStore } from "../store/collections";
import { loadStoredShelf, matchesShelf, storeShelf, type ShelfContext, type ShelfSelection } from "../lib/collections";
import {
  LIBRARY_SORT_LABELS,
  loadStoredSort,
  matchesLibraryQuery,
  storeSort,
  type LibrarySort,
} from "../lib/libraryGrouping";
import { normalizeForSearch } from "../lib/bookSearch";

/** "Library" sidebar tab: the auto-imported contents of the folder
 * configured in Settings (`settings.library_folder_path`) -- every
 * document whose `library_book_id` is set (see `App.tsx`'s "Documents"
 * tab for the inverse). There is no manual per-book import step anymore
 * (see the old `PROGRESS.md` in git history): saving a library folder path in Settings, and the
 * "Rescan folder" button here, both call `POST /api/library/sync`, which
 * pulls in every book under the folder that isn't already a document.
 *
 * A folder can hold hundreds of books, so this keeps the old tab's
 * client-side title search (no server round trip -- filters the store's
 * already-loaded `documents`, same as `Library.tsx`'s grid itself).
 */
export function LibraryTab({
  currentDocId,
  onSelect,
  onOpenSettings,
  fullPage = false,
}: {
  currentDocId: string | null;
  onSelect: (docId: string) => void;
  onOpenSettings?: () => void;
  /** The library page (no book open): the title row sits above the content
   * with the search field beside it and the sections get their headings.
   * Otherwise (beside the reader) a compact toolbar. */
  fullPage?: boolean;
}) {
  const settings = useReaderStore((s) => s.settings);
  const loadSettings = useReaderStore((s) => s.loadSettings);
  const loadLibrary = useReaderStore((s) => s.loadLibrary);
  const documents = useReaderStore((s) => s.documents);
  const generation = useReaderStore((s) => s.generation);
  const synthesisProgress = useReaderStore((s) => s.synthesisProgress);

  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<LibrarySort>(loadStoredSort);
  const [shelf, setShelf] = useState<ShelfSelection>(loadStoredShelf);
  const collections = useCollectionsStore((s) => s.collections);
  const [selecting, setSelecting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [syncMessage, setSyncMessage] = useState<string | null>(null);
  const [syncError, setSyncError] = useState<string | null>(null);
  // Set while the library folder doesn't answer (a network share that hangs
  // or dropped); the api syncs it again by itself once it does (#251).
  const [unreachable, setUnreachable] = useState<string | null>(null);

  useEffect(() => {
    if (!settings) void loadSettings();
  }, [settings, loadSettings]);

  // Collections are edited here and on this device only, but the event
  // keeps a second window honest.
  useEffect(() => {
    void useCollectionsStore.getState().load();
    const sub = subscribeToEvents(globalEventsUrl(), {
      "collections.changed": () => {
        void useCollectionsStore.getState().load();
        void useReaderStore.getState().loadLibrary();
      },
    });
    return () => sub.close();
  }, []);

  useEffect(() => {
    const show = (status: LibraryStatus) =>
      setUnreachable(status.reachable ? null : (status.detail ?? "The library folder isn't answering"));
    const sub = subscribeToEvents(globalEventsUrl(), {
      "library.status": (status: LibraryStatus) => {
        show(status);
        // The sync that got through has imported what was new meanwhile.
        if (status.reachable) void loadLibrary();
      },
    });
    api.getLibraryStatus().then(show, () => {});
    return () => sub.close();
  }, [loadLibrary]);

  async function handleRescan(): Promise<void> {
    if (syncing) return;
    setSyncing(true);
    setSyncError(null);
    setSyncMessage(null);
    try {
      const result = await api.syncLibrary();
      await loadLibrary();
      setSyncMessage(
        result.imported > 0
          ? `Imported ${result.imported} new book${result.imported === 1 ? "" : "s"}`
          : "Up to date",
      );
    } catch (err) {
      setSyncError(err instanceof Error ? err.message : String(err));
    } finally {
      setSyncing(false);
    }
  }

  const title = fullPage ? (
    <div className="page-header">
      <h1 className="page-title">Library</h1>
    </div>
  ) : null;
  const banner = fullPage ? <BannerSlot /> : null;


  if (!settings) {
    return (
      <>
        {title}
        {banner}
        <p className="library-tab-message">Loading…</p>
      </>
    );
  }

  if (!settings.library_folder_path) {
    return (
      <>
        {title}
        {banner}
      <div className="library-tab-empty-state">
        <p className="library-tab-message">No library folder configured</p>
        {onOpenSettings && (
          <button type="button" className="library-tab-open-settings" onClick={onOpenSettings}>
            Open Settings
          </button>
        )}
      </div>
      </>
    );
  }

  const shelfContext: ShelfContext = {
    queuedIds: new Set((generation?.items ?? []).map((i) => i.doc_id)),
    progress: synthesisProgress,
  };

  // A selected collection that no longer exists (deleted) shows everything.
  const activeShelf: ShelfSelection =
    shelf?.startsWith("c:") && !collections.some((c) => `c:${c.id}` === shelf) ? null : shelf;
  const libraryFolderPath = settings.library_folder_path;
  const ql = normalizeForSearch(query.trim());
  const emptyMessage = ql
    ? "No books match your search."
    : activeShelf
      ? "No books on this shelf."
      : `No books found in ${libraryFolderPath} — add books there (PDF, EPUB, MOBI, Word, text or Markdown) and Rescan.`;

  const sortSelect = (
    <select
      className="library-tab-sort"
      aria-label="Sort library"
      value={sort}
      onChange={(e) => {
        const next = e.target.value as LibrarySort;
        setSort(next);
        storeSort(next);
      }}
    >
      {(Object.keys(LIBRARY_SORT_LABELS) as LibrarySort[]).map((k) => (
        <option key={k} value={k}>
          {k === "recent" ? "Sort: " : "Group: "}
          {LIBRARY_SORT_LABELS[k]}
        </option>
      ))}
    </select>
  );

  const rescan = (
    <button
      type="button"
      className="library-tab-rescan"
      disabled={syncing}
      onClick={() => void handleRescan()}
    >
      {syncing ? "Rescanning…" : "Rescan folder"}
    </button>
  );

  const selectButton = (
    <button
      type="button"
      className="library-tab-select"
      aria-pressed={selecting}
      onClick={() => setSelecting(!selecting)}
    >
      {selecting ? "Done" : "Select"}
    </button>
  );

  return (
    <div className="library-panel">
      {fullPage ? (
        <>
        <div className="page-header">
          <h1 className="page-title">Library</h1>
          <div className="page-header-tools">
            {sortSelect}
            {selectButton}
            {rescan}
            <SearchField value={query} onChange={setQuery} label="Search library" />
          </div>
        </div>
        <BannerSlot />
        </>
      ) : (
        <div className="library-tab-toolbar">
          <input
            type="text"
            className="library-tab-search-input"
            placeholder="Search title…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            aria-label="Search library"
          />
          {sortSelect}
          {selectButton}
          {rescan}
        </div>
      )}
      {unreachable ? (
        <p className="library-tab-sync-error" role="status">
          {unreachable}. Kotoba syncs it again as soon as it answers.
        </p>
      ) : syncError ? (
        <p className="library-tab-sync-error">{syncError}</p>
      ) : syncMessage ? (
        <p className="library-tab-sync-message">{syncMessage}</p>
      ) : null}
      <CollectionChips
        context={shelfContext}
        docs={documents.filter((d) => d.library_book_id != null)}
        value={activeShelf}
        onChange={(sel) => {
          setShelf(sel);
          storeShelf(sel);
        }}
      />
      <Library
        currentDocId={currentDocId}
        onSelect={onSelect}
        filter={(d) => d.library_book_id != null && matchesShelf(d, activeShelf, shelfContext) && (!ql || matchesLibraryQuery(d, ql))}
        emptyMessage={emptyMessage}
        header={(selection) => (
          <ContinueRow
            docs={documents}
            currentDocId={currentDocId}
            onSelect={onSelect}
            hidden={ql !== "" || activeShelf != null}
            selection={selection}
          />
        )}
        heading={fullPage ? "All books" : undefined}
        sort={sort}
        selecting={selecting}
        onSelectingChange={setSelecting}
      />
    </div>
  );
}

