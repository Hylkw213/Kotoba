import { useEffect, useState } from "react";
import * as api from "../api/client";
import { useReaderStore } from "../store/reader";
import { Library } from "./Library";
import { IconPlay, IconStop } from "./icons";

/** "Library" sidebar tab: the auto-imported contents of the folder
 * configured in Settings (`settings.library_folder_path`) -- every
 * document whose `library_book_id` is set (see `App.tsx`'s "Documents"
 * tab for the inverse). There is no manual per-book import step anymore
 * (see `PROGRESS.md`): saving a library folder path in Settings, and the
 * "Rescan folder" button here, both call `POST /api/library/sync`, which
 * pulls in every PDF/EPUB under the folder that isn't already a document.
 *
 * A folder can hold hundreds of books, so this keeps the old tab's
 * client-side title search (no server round trip -- filters the store's
 * already-loaded `documents`, same as `Library.tsx`'s grid itself).
 */
export function LibraryTab({
  currentDocId,
  onSelect,
  onOpenSettings,
}: {
  currentDocId: string | null;
  onSelect: (docId: string) => void;
  onOpenSettings?: () => void;
}) {
  const settings = useReaderStore((s) => s.settings);
  const loadSettings = useReaderStore((s) => s.loadSettings);
  const loadLibrary = useReaderStore((s) => s.loadLibrary);
  const documents = useReaderStore((s) => s.documents);
  const setLibraryBackgroundSynthesis = useReaderStore((s) => s.setLibraryBackgroundSynthesis);
  // The play/stop toggle flips background synthesis on for every ready
  // library book (the scheduler works through them one after another) or
  // off again. Which icon to show depends on whether any book is
  // currently opted in. Deliberately quiet: no status line on click --
  // the per-card "% generated" bars are the feedback.
  const anyGenerating = documents.some(
    (d) => d.library_book_id != null && d.status === "ready" && d.background_synthesis,
  );
  const [bulkBusy, setBulkBusy] = useState(false);

  const [query, setQuery] = useState("");
  const [syncing, setSyncing] = useState(false);
  const [syncMessage, setSyncMessage] = useState<string | null>(null);
  const [syncError, setSyncError] = useState<string | null>(null);

  useEffect(() => {
    if (!settings) void loadSettings();
  }, [settings, loadSettings]);

  async function handleGenerateAll(enabled: boolean): Promise<void> {
    if (bulkBusy) return;
    setBulkBusy(true);
    setSyncError(null);
    try {
      await setLibraryBackgroundSynthesis(enabled);
    } catch (err) {
      setSyncError(err instanceof Error ? err.message : String(err));
    } finally {
      setBulkBusy(false);
    }
  }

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

  if (!settings) {
    return <p className="library-tab-message">Loading…</p>;
  }

  if (!settings.library_folder_path) {
    return (
      <div className="library-tab-empty-state">
        <p className="library-tab-message">No library folder configured</p>
        {onOpenSettings && (
          <button type="button" className="library-tab-open-settings" onClick={onOpenSettings}>
            Open Settings
          </button>
        )}
      </div>
    );
  }

  const libraryFolderPath = settings.library_folder_path;
  const ql = query.trim().toLowerCase();
  const emptyMessage = ql
    ? "No books match your search."
    : `No books found in ${libraryFolderPath} — add PDF/EPUB files there and Rescan.`;

  return (
    <div className="library-panel">
      <div className="library-tab-toolbar">
        <input
          type="text"
          className="library-tab-search-input"
          placeholder="Search title…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          aria-label="Search library"
        />
        <button
          type="button"
          className="library-tab-rescan"
          disabled={syncing}
          onClick={() => void handleRescan()}
        >
          {syncing ? "Rescanning…" : "Rescan folder"}
        </button>
        <button
          type="button"
          className={`library-tab-generate-all${anyGenerating ? " active" : ""}`}
          disabled={bulkBusy}
          aria-label={anyGenerating ? "Stop generating all books" : "Generate all books"}
          aria-pressed={anyGenerating}
          title={
            anyGenerating
              ? "Stop generating audio for every book"
              : "Generate audio for every book in the background, one after another"
          }
          onClick={() => void handleGenerateAll(!anyGenerating)}
        >
          {anyGenerating ? <IconStop /> : <IconPlay />}
        </button>
      </div>
      {syncError ? (
        <p className="library-tab-sync-error">{syncError}</p>
      ) : syncMessage ? (
        <p className="library-tab-sync-message">{syncMessage}</p>
      ) : null}
      <Library
        currentDocId={currentDocId}
        onSelect={onSelect}
        filter={(d) => d.library_book_id != null && (!ql || d.title.toLowerCase().includes(ql))}
        emptyMessage={emptyMessage}
      />
    </div>
  );
}
