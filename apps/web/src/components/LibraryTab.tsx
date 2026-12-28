import { useEffect, useState } from "react";
import * as api from "../api/client";
import { AddBooksButton, AddBooksDialog, AddBooksStatus } from "./AddBooks";
import { AddToLearningDialog } from "./AddToLearningDialog";
import type { LibraryStatus } from "../api/types";
import { useReaderStore } from "../store/reader";
import { ContinueRow } from "./ContinueRow";
import { Library } from "./Library";
import { BannerSlot } from "./bannerSlot";
import { CollectionChips } from "./CollectionChips";
import { TidyNotice } from "./TidyLibrary";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import { useCollectionsStore } from "../store/collections";
import { activeShelf as shelfShown, loadStoredShelf, matchesShelf, storeShelf, type ShelfContext, type ShelfSelection } from "../lib/collections";
import {
  LIBRARY_SORT_LABELS,
  loadStoredSort,
  matchesLibraryQuery,
  storeSort,
  type LibrarySort,
} from "../lib/libraryGrouping";
import { learningNote, referenceStatusText } from "../lib/referenceStatus";
import { firstFolder } from "../lib/firstFolder";
import { useReferences } from "../lib/useReferences";
import { normalizeForSearch } from "../lib/bookSearch";
import { Button, EmptyState, ErrorText, PageHeader, SearchField, SelectMenu, TextInput } from "../ui";

/** Sorting first, then the ways to group. */
const SORT_OPTIONS = [
  [["recent", `Sort: ${LIBRARY_SORT_LABELS.recent}`]],
  (["title", "author", "series"] as const).map((k) => [k, `Group: ${LIBRARY_SORT_LABELS[k]}`] as const),
] satisfies (readonly (readonly [LibrarySort, string])[])[];

/** "All books" sidebar tab: every book, both the auto-imported contents of
 * the folder configured in Settings (`settings.library_folder_path`) and the
 * uploads (which `App.tsx`'s "Uploads" tab shows by themselves). There is no manual per-book import step anymore
 * (see the old `PROGRESS.md` in git history): saving a library folder path in Settings, and
 * Settings' "Rescan now", both call `POST /api/library/sync`, which pulls
 * in every book under the folder that isn't already a document (the api
 * also syncs once at startup).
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
  dropped,
  onDropped,
  onAdd,
}: {
  currentDocId: string | null;
  onSelect: (docId: string) => void;
  onOpenSettings?: () => void;
  /** The library page (no book open): the title row sits above the content
   * with the search field beside it and the sections get their headings.
   * Otherwise (beside the reader) a compact toolbar. */
  fullPage?: boolean;
  /** Books dropped on the page: added once, on Learning with its dialog. */
  dropped?: File[] | null;
  onDropped?: () => void;
  /** Reads new books in; `collectionId`: and puts them in there. */
  onAdd?: (files: File[], collectionId: string | null) => void;
}) {
  const settings = useReaderStore((s) => s.settings);
  const loadSettings = useReaderStore((s) => s.loadSettings);
  const loadLibrary = useReaderStore((s) => s.loadLibrary);
  const documents = useReaderStore((s) => s.documents);
  /** Without a book that was only opened: that one is under Continue. */
  const added = documents.filter((d) => !d.ephemeral);
  const libraryLoaded = useReaderStore((s) => s.libraryLoaded);
  const findingBooks = useReaderStore((s) => s.findingBooks);
  const generation = useReaderStore((s) => s.generation);
  const synthesisProgress = useReaderStore((s) => s.synthesisProgress);

  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<LibrarySort>(loadStoredSort);
  const [shelf, setShelf] = useState<ShelfSelection>(loadStoredShelf);
  const collections = useCollectionsStore((s) => s.collections);
  const references = useReferences();
  /** New books, into the collection that is shown or the one that was chosen
   * for them, which is then shown. Without one they are on none of the
   * other shelves ("Finished"), so all books are shown then. */
  const shownCollection = shelf?.startsWith("c:") ? shelf.slice(2) : null;
  const addHere = (files: File[], into = shownCollection) => {
    if (into !== shownCollection || !into) {
      const next: ShelfSelection = into ? `c:${into}` : null;
      setShelf(next);
      storeShelf(next);
    }
    setQuery("");
    onAdd?.(files, into);
  };
  /** The open dialog: which one it is, and the files it started with. */
  const [adding, setAdding] = useState<{ id: number; files?: File[] } | null>(null);
  useEffect(() => {
    if (!dropped) return;
    onDropped?.();
    if (shelfShown(shelf, documents, collections.map((c) => c.id)) === "learning") setAdding((a) => ({ id: (a?.id ?? 0) + 1, files: dropped }));
    else addHere(dropped);
  }, [dropped]); // eslint-disable-line react-hooks/exhaustive-deps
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

  // Gone with its last book: back to all books, also when another is added.
  const learningGone = shelf === "learning" && documents.length > 0 && !documents.some((d) => d.learning);
  useEffect(() => {
    if (!learningGone) return;
    setShelf(null);
    storeShelf(null);
  }, [learningGone]);

  /** An empty library folder, looked at again on request. */
  const [looking, setLooking] = useState(false);
  const [lookError, setLookError] = useState<string | null>(null);
  async function lookAgain(): Promise<void> {
    setLooking(true);
    setLookError(null);
    try {
      await api.syncLibrary();
      await loadLibrary();
    } catch (err) {
      setLookError(err instanceof Error ? err.message : String(err));
    } finally {
      setLooking(false);
    }
  }

  const learn = () => setAdding((a) => ({ id: (a?.id ?? 0) + 1 }));
  /** Files just chosen, not added yet. */
  const [chosen, setChosen] = useState<File[] | null>(null);
  const dialog = (
    <>
      {adding && <AddToLearningDialog key={adding.id} files={adding.files} onClose={() => setAdding(null)} />}
      {chosen && <AddBooksDialog chosen={chosen} shown={shownCollection} onAdd={addHere} onOpen={onSelect} onClose={() => setChosen(null)} />}
    </>
  );
  const title = fullPage ? (
    <PageHeader title="Library" />
  ) : null;
  const banner = fullPage ? <BannerSlot /> : null;


  if (!settings || (documents.length === 0 && !libraryLoaded)) {
    return (
      <>
        {title}
        {banner}
        <EmptyState role="status">Loading…</EmptyState>
      </>
    );
  }

  if (added.length === 0 && (findingBooks || (!settings.library_folder_path && firstFolder()))) {
    return (
      <>
        {title}
        {banner}
        <EmptyState role="status">Looking for your books…</EmptyState>
      </>
    );
  }

  if (added.length === 0 && !unreachable) {
    return (
      <>
        {title}
        {banner}
        <ContinueRow docs={documents} currentDocId={currentDocId} onSelect={onSelect} />
      <EmptyState
        title="No books yet"
        action={
          <div className="library-first-actions">
            {onAdd && <AddBooksButton primary onFiles={setChosen} onLearn={learn} />}
            {settings.library_folder_path ? (
              <Button disabled={looking} onClick={() => void lookAgain()}>
                {looking ? "Looking…" : "Look again"}
              </Button>
            ) : onOpenSettings && (
              <Button className="library-tab-open-settings" onClick={onOpenSettings}>
                Choose a library folder
              </Button>
            )}
          </div>
        }
      >
        {settings.library_folder_path
          ? `Put books in ${settings.library_folder_path}, or add one here: PDF, EPUB, MOBI, Word, text or Markdown.`
          : "Add a book here or drop it on this page. With a library folder, every book in it shows up by itself."}
      </EmptyState>
      {lookError && <ErrorText>{lookError}</ErrorText>}
      <AddBooksStatus />
      {dialog}
      </>
    );
  }

  const shelfContext: ShelfContext = {
    queuedIds: new Set((generation?.items ?? []).map((i) => i.doc_id)),
    progress: synthesisProgress,
  };

  const activeShelf = shelfShown(shelf, documents, collections.map((c) => c.id));
  const learning = activeShelf === "learning";
  const add = onAdd && <AddBooksButton onFiles={setChosen} onLearn={learn} />;
  const libraryFolderPath = settings.library_folder_path;
  const ql = normalizeForSearch(query.trim());
  const emptyMessage = ql
    ? "No books match your search."
    : activeShelf
      ? "No books on this shelf."
      : `No books found in ${libraryFolderPath}.`; // only while it doesn't answer: see "No books yet" above

  const sortSelect = (
    <SelectMenu
      className="library-tab-sort"
      label="Sort library"
      options={SORT_OPTIONS}
      value={sort}
      onChange={(next) => {
        setSort(next);
        storeSort(next);
      }}
    />
  );

  return (
    <div className="library-panel">
      {fullPage ? (
        <>
        <PageHeader title="Library">
            {add}
            {sortSelect}
            <SearchField className="library-tab-search" value={query} onChange={setQuery} label="Search library" />
          </PageHeader>
        <BannerSlot />
        </>
      ) : (
        <div className="library-tab-toolbar">
          <TextInput
            className="library-tab-search-input"
            placeholder="Search title…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            aria-label="Search library"
          />
          {sortSelect}
          {add}
        </div>
      )}
      <AddBooksStatus />
      {unreachable ? (
        <ErrorText className="library-tab-sync-error" role="status">
          {unreachable}. Kotoba syncs it again as soon as it answers.
        </ErrorText>
      ) : null}
      <TidyNotice />
      <CollectionChips
        context={shelfContext}
        docs={added}
        value={activeShelf}
        onChange={(sel) => {
          setShelf(sel);
          storeShelf(sel);
        }}
      />
      <Library
        currentDocId={currentDocId}
        onSelect={onSelect}
        filter={(d) => !d.ephemeral && matchesShelf(d, activeShelf, shelfContext) && (!ql || matchesLibraryQuery(d, ql))}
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
        heading={fullPage ? (learning ? "Language learning" : "All books") : undefined}
        intro={
          learning
            ? "Books in a language you are learning, with a translation beside the text. Click a word in a book to see what it means."
            : undefined
        }
        sort={sort}
        note={
          learning
            ? (d) => {
                const r = references[d.id];
                return { lines: learningNote(d.language, r ?? null), title: r ? referenceStatusText(r) : undefined };
              }
            : undefined
        }
      />
      {dialog}
    </div>
  );
}

