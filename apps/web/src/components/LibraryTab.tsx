import { useEffect, useState, type ReactNode } from "react";
import * as api from "../api/client";
import { AddAudiobookDialog } from "./AddAudiobookDialog";
import { AddBooksButton, AddBooksDialog, AddBooksStatus } from "./AddBooks";
import { isAudioFile } from "../lib/recording";
import { AddToLearningDialog } from "./AddToLearningDialog";
import type { Document, LibraryStatus } from "../api/types";
import { useReaderStore } from "../store/reader";
import { ContinueRow } from "./ContinueRow";
import { ReadNextRow } from "./ReadNextRow";
import { Library } from "./Library";
import { BannerSlot } from "./bannerSlot";
import { LibraryFilters } from "./LibraryFilters";
import { TidyNotice } from "./TidyLibrary";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import { useCollectionsStore } from "../store/collections";
import {
  activeShelves,
  collectionSelection,
  isCollectionShelf,
  loadStoredShelves,
  matchesShelves,
  storeShelves,
  type Shelf,
  type ShelfContext,
} from "../lib/collections";
import {
  LIBRARY_SORT_LABELS,
  foldKey,
  loadFolded,
  loadStoredSort,
  matchesLibraryQuery,
  sectionsFor,
  storeSort,
  storeFolded,
  type LibrarySort,
} from "../lib/libraryGrouping";
import { coalesce } from "../lib/coalesce";
import { learningNote, referenceStatusText } from "../lib/referenceStatus";
import { getDesktopBridge } from "../lib/desktop";
import { saveLibraryFolder } from "../lib/libraryFolder";
import { isOpening, isVoiceComing, pickFolder, useSetupStore } from "../store/setup";
import { FirstBooks } from "./FirstBooks";
import { useReferences } from "../lib/useReferences";
import { normalizeForSearch } from "../lib/bookSearch";
import { Button, ButtonRow, EmptyState, ErrorText, PageHeader, SearchField, SelectMenu, TextInput } from "../ui";

const sortOption = (k: LibrarySort) => [k, LIBRARY_SORT_LABELS[k]] as const;
const SORT_OPTIONS = [(["recent", "title", "author", "series"] as const).map(sortOption)];
/** With one collection shown: also the order its books were put in. */
const SORT_OPTIONS_COLLECTION = [...SORT_OPTIONS, [sortOption("custom")]];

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
  learning = false,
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
  /** The "Books" page under Languages: only those, with how far their
   * translation is, and new ones are added to learn with. */
  learning?: boolean;
  /** Books dropped on the page: added once, on the language books with their dialog. */
  dropped?: File[] | null;
  onDropped?: () => void;
  /** Reads new books in; `collectionId`: and puts them in there. */
  onAdd?: (files: File[], collectionId: string | null) => void;
}) {
  const settings = useReaderStore((s) => s.settings);
  const loadSettings = useReaderStore((s) => s.loadSettings);
  const saveSettings = useReaderStore((s) => s.saveSettings);
  const loadLibrary = useReaderStore((s) => s.loadLibrary);
  const opening = useSetupStore((s) => isOpening(s.status));
  const settingUpNew = useSetupStore((s) => (isOpening(s.status) || isVoiceComing(s.status)) && !s.status?.library);
  const pickedFolder = useSetupStore((s) => s.folder);
  const documents = useReaderStore((s) => s.documents);
  /** Without a book that was only opened: that one is under Continue. */
  const added = documents.filter((d) => !d.ephemeral && (!learning || d.learning));
  const libraryLoaded = useReaderStore((s) => s.libraryLoaded);
  const findingBooks = useReaderStore((s) => s.findingBooks);
  const generation = useReaderStore((s) => s.generation);
  const synthesisProgress = useReaderStore((s) => s.synthesisProgress);

  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<LibrarySort>(loadStoredSort);
  const [folded, setFolded] = useState(loadFolded);
  const page = learning ? "learning" : "library";
  const [shelves, setShelves] = useState(() => loadStoredShelves(page));
  const show = (on: Shelf[]) => {
    setShelves(on);
    storeShelves(on, page);
  };
  const collections = useCollectionsStore((s) => s.collections);
  const references = useReferences();
  const shownShelves = activeShelves(shelves, collections.map((c) => c.id));
  const shownCollections = shownShelves.filter(isCollectionShelf);
  /** New books, into the collection that is shown (if it is one) or the one
   * that was chosen for them, which is then shown. Any other shelf that is on
   * could hide them ("Finished"), so those go off. */
  const shownCollection = shownCollections.length === 1 ? shownCollections[0].slice(2) : null;
  const addHere = (files: File[], into = shownCollection) => {
    show(into ? [collectionSelection(into)] : []);
    setQuery("");
    onAdd?.(files, into);
  };
  /** The files of an audiobook, maybe with its ebook, not added yet. */
  const [audiobook, setAudiobook] = useState<File[] | null>(null);
  /** The open dialog: which one it is, and the files it started with. */
  const [adding, setAdding] = useState<{ id: number; files?: File[] } | null>(null);
  useEffect(() => {
    if (!dropped) return;
    onDropped?.();
    if (dropped.some(isAudioFile)) setAudiobook(dropped);
    else if (learning) setAdding((a) => ({ id: (a?.id ?? 0) + 1, files: dropped }));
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
    const reload = coalesce(() =>
      Promise.all([useCollectionsStore.getState().load(), useReaderStore.getState().loadLibrary()]),
    );
    const sub = subscribeToEvents(globalEventsUrl(), { "collections.changed": reload });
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
      {audiobook && (
        <AddAudiobookDialog
          chosen={audiobook}
          onAdded={(doc) => {
            show([]);
            setQuery("");
            useReaderStore.getState().setNotice(`Kotoba is listening to “${doc.title}”. You can start in a minute or so.`);
          }}
          onClose={() => setAudiobook(null)}
        />
      )}
    </>
  );
  const pageTitle = learning ? "Language books" : "Library";
  const title = fullPage ? (
    <PageHeader title={pageTitle} />
  ) : null;
  const banner = fullPage ? (
    <BannerSlot />
  ) : null;


  // The dialogs stay in one place: the first book changes which of these is
  // shown, while one may still be adding its audiobook.
  return (
    <>
      {shown()}
      {dialog}
    </>
  );

  function shown(): ReactNode {
    const findingState = (
      <>
        {title}
        {banner}
        <EmptyState role="status">Looking for your books…</EmptyState>
      </>
    );
    // A new user can pick the folder before Kotoba can do something with it.
    if (settingUpNew && !learning && documents.length === 0 && (opening || !settings || !libraryLoaded)) {
      return pickedFolder ? findingState : (
        <>
          {title}
          {banner}
          <FirstBooks onFolder={pickFolder} />
        </>
      );
    }

    if (!settings || (documents.length === 0 && !libraryLoaded)) {
      return (
        <>
          {title}
          {banner}
          <EmptyState role="status">Loading…</EmptyState>
        </>
      );
    }

    if (learning && added.length === 0) {
      return (
        <>
          {title}
          {banner}
          <EmptyState title="No books to learn with yet" action={<Button variant="primary" onClick={learn}>Add book…</Button>}>
            Read a book in a language you are learning with its translation beside it, and click a word to see what it means.
          </EmptyState>
        </>
      );
    }

    if (added.length === 0 && (findingBooks || (!settings.library_folder_path && pickedFolder))) return findingState;

    if (added.length === 0 && !settings.library_folder_path && getDesktopBridge()) {
      return (
        <>
          {title}
          {banner}
          <ContinueRow docs={documents} currentDocId={currentDocId} onSelect={onSelect} />
          <FirstBooks
            onFolder={(folder) => saveLibraryFolder(folder, { saveSettings, loadLibrary })}
            addBook={onAdd && <AddBooksButton onFiles={setChosen} onAudio={setAudiobook} onLearn={learn} />}
          />
          <AddBooksStatus />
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
            <ButtonRow>
              {onAdd && <AddBooksButton primary onFiles={setChosen} onAudio={setAudiobook} onLearn={learn} />}
              {settings.library_folder_path ? (
                <Button disabled={looking} onClick={() => void lookAgain()}>
                  {looking ? "Looking…" : "Look again"}
                </Button>
              ) : onOpenSettings && (
                <Button className="library-tab-open-settings" onClick={onOpenSettings}>
                  Choose a library folder
                </Button>
              )}
            </ButtonRow>
          }
        >
          {settings.library_folder_path
            ? `Put books in ${settings.library_folder_path}, or add one here: PDF, EPUB, MOBI, Word, text or Markdown.`
            : "Add a book here or drop it on this page. With a library folder, every book in it shows up by itself."}
        </EmptyState>
        {lookError && <ErrorText>{lookError}</ErrorText>}
        <AddBooksStatus />
        </>
      );
    }

    const shelfContext: ShelfContext = {
      queuedIds: new Set((generation?.items ?? []).map((i) => i.doc_id)),
      progress: synthesisProgress,
    };

    const add = learning ? <Button onClick={learn}>Add book…</Button> : onAdd && <AddBooksButton onFiles={setChosen} onAudio={setAudiobook} onLearn={learn} />;
    const libraryFolderPath = settings.library_folder_path;
    const ql = normalizeForSearch(query.trim());
    const matches = (d: Document) => matchesShelves(d, shownShelves, shelfContext) && (!ql || matchesLibraryQuery(d, ql));
    /** A search also finds a book that was only opened: it is nowhere below. */
    const openedFound = ql && shownShelves.length === 0 ? documents.filter((d) => d.ephemeral && matches(d)) : [];
    const emptyMessage = ql
      ? `No books${openedFound.length > 0 ? " in your library" : ""} match your search.`
      : shownShelves.length > 0
        ? "No books match these filters."
        : `No books found in ${libraryFolderPath}.`; // only while it doesn't answer: see "No books yet" above

    const narrowed = ql !== "" || shownShelves.length > 0;
    const count = added.filter(matches).length;

    // "My order" is a collection's: the one that is shown. Without it the
    // choice waits.
    const single = collections.find((c) => c.id === shownCollection);
    const shownSort = sort === "custom" && !single ? "recent" : sort;

    const arrangement = (
      <SelectMenu
        className="library-tab-sort"
        label="Sort library"
        prefix="Sort: "
        options={single ? SORT_OPTIONS_COLLECTION : SORT_OPTIONS}
        value={shownSort}
        onChange={(next) => {
          setSort(next);
          storeSort(next);
        }}
      />
    );
    const arrange = (docs: Document[]) => sectionsFor(docs, { sort: shownSort, order: single?.document_ids });
    const reorder =
      shownSort === "custom" && single
        ? (ids: string[]) => void useCollectionsStore.getState().reorderBooks(single.id, ids)
        : undefined;
    const fold = (sections: string[], on: boolean) => {
      const next = new Set(folded);
      for (const s of sections) {
        if (on) next.add(foldKey(shownSort, s));
        else next.delete(foldKey(shownSort, s));
      }
      setFolded(next);
      storeFolded(next);
    };
    const prefix = foldKey(shownSort, "");
    const foldedHere = new Set([...folded].filter((k) => k.startsWith(prefix)).map((k) => k.slice(prefix.length)));

    return (
      <div className="library-panel">
        {fullPage ? (
          <>
          <PageHeader title={pageTitle}>
              {add}
              {arrangement}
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
            {arrangement}
            {add}
          </div>
        )}
        <AddBooksStatus />
        {unreachable ? (
          <ErrorText className="library-tab-sync-error" role="status">
            {unreachable}. Kotoba syncs it again as soon as it answers.
          </ErrorText>
        ) : null}
        {!learning && <TidyNotice />}
        <LibraryFilters
          context={shelfContext}
          docs={added}
          value={shownShelves}
          onChange={show}
        />
        <Library
          currentDocId={currentDocId}
          onSelect={onSelect}
          filter={(d) => !d.ephemeral && (!learning || d.learning) && matches(d)}
          emptyMessage={emptyMessage}
          emptyAction={
            narrowed && (
              <Button
                onClick={() => {
                  show([]);
                  setQuery("");
                }}
              >
                {learning ? "Show all" : "Show all books"}
              </Button>
            )
          }
          header={(selection) => (
            <>
              <ContinueRow
                docs={learning ? added : narrowed ? openedFound : documents}
                currentDocId={currentDocId}
                onSelect={onSelect}
                hidden={narrowed && (learning || openedFound.length === 0)}
                selection={selection}
              />
              <ReadNextRow
                docs={added}
                currentDocId={currentDocId}
                onSelect={onSelect}
                hidden={narrowed}
                selection={selection}
              />
            </>
          )}
          heading={!fullPage ? undefined : narrowed ? `${count} ${count === 1 ? "book" : "books"}` : learning ? undefined : "All books"}
          headingNote={shownSort === "custom" ? "Drag books to change their order." : undefined}
          intro={
            learning && !narrowed
              ? "Books in a language you are learning, with a translation beside the text. Click a word in a book to see what it means."
              : undefined
          }
          arrange={arrange}
          onReorder={reorder}
          // A search shows what it finds, also in a folded section.
          folded={ql ? undefined : foldedHere}
          onFold={ql ? undefined : fold}
          note={
            learning
              ? (d) => {
                  const r = references[d.id];
                  return { lines: learningNote(d.language, r ?? null), title: r ? referenceStatusText(r) : undefined };
                }
              : undefined
          }
        />
      </div>
    );
  }
}

