import {
  CoverCheck,
  EmptyState,
  Hint,
  IconButton,
  Menu,
  MenuItem,
  MenuSeparator,
  ProgressBar,
  ProgressRing,
  SectionTitle,
  TextButton,
  useOutsidePress,
} from "../ui";
import { useFirstBooks } from "../lib/firstBooks";
import { prefetchCovers } from "../lib/coverCache";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { useReaderStore } from "../store/reader";
import { useRecordingsStore, voiceNames } from "../store/recordings";
import { RECORDING, recordingProgress } from "../lib/recording";
import * as api from "../api/client";
import type { Document, Engine, GenerationItem, GenerationState, Recording, SynthesisProgress } from "../api/types";
import { formatRelativeDate } from "../lib/relativeDate";
import { languageName, primaryLanguage } from "../lib/language";
import { isReadable } from "../lib/readable";
import { CoverThumb } from "./CoverThumb";
import { EditDetailsDialog } from "./EditDetailsDialog";
import { AddToCollectionDialog } from "./AddToCollectionDialog";
import { AddBooksToCollectionDialog } from "./AddBooksToCollectionDialog";
import { SelectionBar } from "./SelectionBar";
import { MoveMenuItems } from "./MoveMenuItems";
import { OrderedCards } from "./OrderedCards";
import { TRASH_RETENTION_DAYS } from "../lib/trash";
import { Toast, type ToastMessage } from "./Toast";
import { canPrepareRest, isFinished } from "../lib/collections";
import { PrepareDialog } from "./PrepareDialog";
import { knownText, useBookWords } from "../lib/useBookWords";
import { AddToLearningDialog } from "./AddToLearningDialog";
import { EditionDialog } from "./EditionDialog";
import { useModelsStore } from "../store/models";
import { sectionsFor, seriesLabel, type LibrarySection } from "../lib/libraryGrouping";
import { useAudioStore } from "../store/audio";
import { moveTo } from "../lib/dragReorder";
import { useLongPress } from "../lib/longPress";
import { useReadNextStore } from "../store/readNext";
import {
  IconCheck,
  IconClose,
  IconEdit,
  IconFolder,
  IconTranslation,
  IconEllipsis,
  IconMoveUp,
  IconNavBooks,
  IconPauseMini,
  IconPlayMini,
  IconRefresh,
  IconStopMini,
  IconUndo,
} from "../ui/icons";

/** Looks up `docId`'s entry in the generation queue, or `undefined` when
 * it isn't queued -- the single source of truth for both the cover badge
 * and the ⋯ menu's queue-aware generate action below. Keys off
 * `state === "generating"`, NOT `position === 0` (an earlier version of
 * this badge did, and got it wrong): `state` is OBSERVED by the backend
 * (`Scheduler.active_doc_ids()`, see `GenerationItem`'s docstring in
 * api/types.ts), so a queued-but-NOT-dispatched book at position 0 (e.g.
 * while paused, or while some other, playing book is hogging the engine)
 * correctly still reads "queued" instead of falsely claiming to be
 * generating. */
function generationQueueItem(generation: GenerationState | null, docId: string): GenerationItem | undefined {
  return generation?.items.find((i) => i.doc_id === docId);
}

/** Its text is being read, or waits for that. */
function isPending(doc: Document): boolean {
  return doc.status === "uploaded" || doc.status === "extracting";
}

/** One-line label for an extracting card's current stage, per the spec's
 * examples ("Reading file", "Splitting sentences 45%", "Preparing
 * chunks") -- a percent is only shown for `blocks` (sentence-splitting),
 * the one stage that actually ticks fine-grained (~98% of a book's
 * extraction time, see `textpipe.pipeline.run`); every other stage goes
 * 0 -> 100 almost instantly, so a percent there would only flicker. */
function extractionStageLabel(stage: string | null | undefined, pct: number | null | undefined): string {
  switch (stage) {
    case "extract":
      return "Reading file";
    case "ocr":
      return "Running OCR";
    case "structure":
      return "Finding structure";
    case "blocks":
      return pct != null ? `Splitting sentences ${Math.round(pct)}%` : "Splitting sentences";
    case "chunk":
      return "Preparing chunks";
    case "listening":
      return "Listening to the start";
    case "starting":
    default:
      return "Starting";
  }
}

/** The line under the title of the open book while its text is being read:
 * the stage (with a bar once there's a percent), or that it's next (opening a book moves it to the front). */
function ExtractionStatus({ doc }: { doc: Document }) {
  if (doc.status === "extracting") {
    const label = isReadable(doc)
      ? `You can start reading${doc.extract_pct != null ? ` \u00b7 rest ${Math.round(doc.extract_pct)}%` : ""}`
      : extractionStageLabel(doc.extract_stage, doc.extract_pct);
    return (
      <div className="library-item-progress library-item-progress-extraction" title={label}>
        {doc.extract_pct != null && (
          <ProgressBar className="library-item-progress-track" value={doc.extract_pct} />
        )}
        <span className="library-item-progress-label">{label}</span>
      </div>
    );
  }
  if (doc.status === "uploaded") {
    return (
      <div className="library-item-progress library-item-progress-waiting">
        <span className="library-item-progress-label">Next in line</span>
      </div>
    );
  }
  return null;
}

/** How often (while at least one document is still <100% generated) the
 * library re-polls `GET /docs/{id}/synthesis` for every open/ready doc.
 * `Reader.tsx` covers the currently-open doc more promptly via a debounced
 * `chunk.ready` SSE refresh; this interval is the fallback for documents
 * that AREN'T open (no SSE subscription for those) and a floor for the
 * open one. */
const SYNTHESIS_POLL_INTERVAL_MS = 10_000;

/** A library item's detail text — page count, relative upload date, and
 * (once set) the active engine/voice. It lives in the card's tooltip (the
 * visible line under the title stays one short line), so documents that
 * share a filename stem (three PDFs all literally named "outline") are still
 * distinguishable by hovering. */
function libraryItemMeta(doc: Document, engines: Engine[]): string {
  const parts: string[] = [];
  if (isPending(doc)) parts.push("getting ready");
  if (doc.page_count != null) {
    const unit = doc.format === "pdf" ? "page" : "section";
    parts.push(doc.page_count === 1 ? `1 ${unit}` : `${doc.page_count} ${unit}s`);
  }
  if (doc.language) parts.push(languageName(doc.language));
  parts.push(`uploaded ${formatRelativeDate(doc.created_at)}`);
  const { engine, voice } = voiceNames(doc, engines);
  if (engine) parts.push(voice ? `${engine} · ${voice}` : engine);
  return parts.join(" · ");
}

/** "N% read": the saved reading position as a fraction of the text --
 * `Document.reading_progress`, maintained by the API (and seeded from a
 * KOReader `.sdr` sidecar for library books copied off a Kindle). Hidden
 * while there's nothing to say (never opened / not computable); reads
 * "finished" at 100% -- or whenever `finished` is explicitly set (the
 * hamburger menu's "Mark as finished", independent of the real position). */
export function ReadingProgressBar({ fraction, finished }: { fraction: number | null; finished: boolean }) {
  if (finished) {
    return (
      <div className="library-item-progress library-item-progress-reading" title="Finished">
        <ProgressBar className="library-item-progress-track" value={100} />
        <span className="library-item-progress-label">finished</span>
      </div>
    );
  }
  if (fraction === null || fraction <= 0) return null;
  const pct = Math.min(100, Math.round(fraction * 100));
  return (
    <div className="library-item-progress library-item-progress-reading" title={`${pct}% read`}>
      <ProgressBar className="library-item-progress-track" value={pct} />
      <span className="library-item-progress-label">{pct >= 100 ? "finished" : `${pct}% read`}</span>
    </div>
  );
}

/** One-line reading status for a grid card: "Finished" or "N% read";
 * nothing while there's no position to report. */
function readingLabel(doc: Document): string | null {
  if (doc.finished) return "Finished";
  if (doc.reading_progress == null || doc.reading_progress <= 0) return null;
  const pct = Math.min(100, Math.round(doc.reading_progress * 100));
  return pct >= 100 ? "Finished" : `${pct}% read`;
}

/** Whether the user opted this book into preparing the whole book ("Prepare"): it holds a generation-queue slot, or carries the persisted
 * `background_synthesis` flag (which outlives the queue slot once the book
 * finishes). Audio that merely exists because the book was listened to
 * never counts -- a card says nothing about generation for those. */
function isPrepareOptIn(doc: Document, queueItem: GenerationItem | undefined): boolean {
  return queueItem != null || doc.background_synthesis;
}

/** What the prepare indicator shows for an opted-in book: `pct` 0-100,
 * `done` at 100%, and for an unfinished one `label` -- "Up next" while it
 * waits behind another book, "Paused" while the queue is held (VRAM
 * pressure) and it isn't read on the CPU meanwhile, else "Preparing N%". `null` when there's no
 * coverage data yet (or a doc with no chunks) so nothing flickers. */
function prepareState(
  progress: SynthesisProgress | undefined,
  queueItem: GenerationItem | undefined,
  paused: boolean,
  /** Only the rest was asked for ("From where you are"): the queue counts
   * that part, `progress` the whole book. */
  restOnly: boolean,
): { pct: number; done: boolean; label: string; title: string } | null {
  if (!progress || progress.total === 0) return null;
  // Out of the queue by itself: the rest is done.
  if (restOnly && !queueItem) return { pct: 100, done: true, label: "Prepared", title: "Prepared from where you were" };
  const { fraction, total, ready: generated } =
    restOnly && queueItem ? queueItem : { ...progress, ready: progress.ready + progress.degraded };
  const pct = Math.min(100, Math.round(fraction * 100));
  const title = `${generated.toLocaleString("en-US")} / ${total.toLocaleString("en-US")} chunks prepared`;
  if (pct >= 100) return { pct: 100, done: true, label: "Prepared", title };
  const label =
    queueItem?.state === "failed"
      ? "Couldn't finish"
      : queueItem != null && paused && queueItem.state !== "generating"
      ? "Paused"
      : queueItem?.state === "queued"
        ? `Up next · #${queueItem.position + 1}`
        : `Preparing ${pct}%`;
  return { pct, done: false, label, title };
}

/** Small progress ring in the cover's bottom-left corner while this book's
 * audio is being prepared (the queue's own `fraction`, the same
 * number the Queue page shows). */
function MakingRing({ pct }: { pct: number }) {
  const shown = Math.max(0, Math.min(100, Math.round(pct)));
  return (
    <span className="making-ring" role="img" aria-label={`Preparing, ${shown}%`}>
      <ProgressRing fraction={shown / 100} />
    </span>
  );
}

/** Round play/pause badge on the cover of the book that is loaded in the
 * player (bottom-right). Decorative state only: the whole card still opens
 * the book. Renders nothing for any other book. */
export function NowPlayingBadge({ docId }: { docId: string }) {
  const loadedId = useReaderStore((s) => s.currentDocId);
  const playing = useAudioStore((s) => s.playbackState === "playing" || s.playbackState === "buffering");
  if (loadedId !== docId) return null;
  return (
    <span className="now-playing-badge" role="img" aria-label={playing ? "Playing" : "Paused"}>
      {playing ? <IconPauseMini /> : <IconPlayMini />}
    </span>
  );
}

/** What is happening to the audiobook of a book, or that it can't be used. */
function RecordingStatus({ recording }: { recording: Recording }) {
  if (recording.error) {
    return (
      <span className="library-item-meta library-item-meta-failed" title={recording.error}>
        Audiobook can&apos;t be used
      </span>
    );
  }
  return <span className="library-item-meta library-item-download">{recordingProgress(recording)}</span>;
}

/** The single muted line under a card's title: what needs attention first
 * (a failure, the open book's extraction, an active preparation), then reading position, then
 * "Prepared", and the file format as the quiet fallback. */
function cardMeta(
  doc: Document,
  prepared: ReturnType<typeof prepareState>,
  isOpen: boolean,
  recording: Recording | undefined,
) {
  if (recording && recording.status !== "ready") return <RecordingStatus recording={recording} />;
  // Others look like any book: one line above the grid speaks for them all.
  if (isOpen && isPending(doc)) return <ExtractionStatus doc={doc} />;
  if (doc.status === "failed") {
    return <span className="library-item-meta library-item-meta-failed">Extraction failed</span>;
  }
  if (prepared && !prepared.done) {
    return (
      <span className="library-item-meta library-item-download" title={prepared.title}>
        {prepared.label}
      </span>
    );
  }
  const reading = readingLabel(doc);
  if (reading) return <span className="library-item-meta library-item-reading">{reading}</span>;
  if (prepared?.done) {
    return (
      <span className="library-item-meta library-item-download done" title={prepared.title}>
        {prepared.label}
      </span>
    );
  }
  return <span className="library-item-meta">{recording?.own_text ? "Audiobook" : doc.format.toUpperCase()}</span>;
}

/** Keeps a card menu inside the library pane: it opens right-aligned to the
 * ⋯ button, so on the leftmost column it flips to left-aligned instead of
 * sliding under the sidebar. */
function alignMenuDropdown(el: HTMLDivElement | null): void {
  if (!el) return;
  const pane = el.closest(".library-view") ?? el.closest(".library");
  const bound = pane ? pane.getBoundingClientRect().left : 0;
  if (el.getBoundingClientRect().left < bound) {
    el.style.right = "auto";
    el.style.left = "0";
  }
}

/** What `Library` hands a function `header` (the Continue row), so cards
 * outside the grid take part in the same selection. */
export type HeaderSelection = {
  selecting: boolean;
  isSelected: (docId: string) => boolean;
  /** A click in select mode (shift extends the range, in grid order). */
  toggle: (doc: Document, shift: boolean) => void;
  /** Ctrl/Cmd-click outside select mode: start selecting with this book. */
  start: (doc: Document) => void;
};

const NONE_FOLDED: ReadonlySet<string> = new Set();

export function Library({
  currentDocId,
  onSelect,
  filter,
  emptyAction,
  emptyMessage = "No documents yet — upload a book or document to get started.",
  header,
  heading,
  headingNote,
  intro,
  arrange = sectionsFor,
  folded = NONE_FOLDED,
  onFold,
  onReorder,
  note,
  uploads = false,
  selecting: selectingProp,
  onSelectingChange,
}: {
  currentDocId: string | null;
  onSelect: (docId: string) => void;
  /** Restricts the grid to documents matching this predicate -- e.g. the
   * "Documents" sidebar tab (`App.tsx`) passes `(d) => d.library_book_id
   * == null` and the "Library" tab (`LibraryTab.tsx`) passes the inverse
   * plus its own search filter. Omit to show every document. */
  filter?: (doc: Document) => boolean;
  /** Shown instead of the grid when there's nothing to display, after
   * `filter`. Defaults to the "Documents" tab's own empty-state text. */
  emptyMessage?: string;
  /** The way out of it (a button). */
  emptyAction?: ReactNode;
  /** Optional node rendered inside the scrolling grid container, spanning
   * every column above the cards (the Library tab's "Continue listening"
   * row), so it scrolls away with the grid. Not shown with the empty state.
   * A function gets the selection, so its cards can be selected too. */
  header?: ReactNode | ((selection: HeaderSelection) => ReactNode);
  /** A section heading ("All books") rendered above the cards, after
   * `header`, spanning every column. */
  heading?: string;
  /** A quiet line beside the `heading`. */
  headingNote?: string;
  /** Instead of a `heading`: a line that says what these books are. */
  intro?: string;
  /** Puts the books in order, under headers when they are grouped
   * (`sectionsFor`). Without it: the API's newest-first order. */
  arrange?: (docs: Document[]) => LibrarySection[];
  /** The keys of the sections that are folded, and what folds (or unfolds)
   * some. */
  folded?: ReadonlySet<string>;
  onFold?: (sections: string[], fold: boolean) => void;
  /** The user puts the books in order (dragged, or from a book's menu):
   * saves a new one. */
  onReorder?: (docIds: string[]) => void;
  /** More lines under a book (the Learning collection: its translation,
   * with how many of its words are known). */
  note?: (doc: Document) => { lines: string[]; title?: string };
  /** The Uploads page: its books can be moved to All books (the library folder). */
  uploads?: boolean;
  /** Selection mode (multi-select + bulk actions). Controlled when both
   * props are given; otherwise the grid keeps the state itself (the
   * Library page does: a book is pressed, held or Ctrl/Shift-clicked). Either way the window event
   * `kotoba:select-books` turns it on. */
  selecting?: boolean;
  onSelectingChange?: (selecting: boolean) => void;
}) {
  const allDocuments = useReaderStore((s) => s.documents);
  const documents = filter ? allDocuments.filter(filter) : allDocuments;
  const engines = useReaderStore((s) => s.engines);
  const recordings = useRecordingsStore((s) => s.byDoc);
  const synthesisProgress = useReaderStore((s) => s.synthesisProgress);
  const refreshSynthesisProgress = useReaderStore((s) => s.refreshSynthesisProgress);
  const removeDocument = useReaderStore((s) => s.removeDocument);
  const reextractDocument = useReaderStore((s) => s.reextractDocument);
  const updateDocumentSettingsById = useReaderStore((s) => s.updateDocumentSettingsById);
  const moveToLibrary = useReaderStore((s) => s.moveToLibrary);
  const setNotice = useReaderStore((s) => s.setNotice);
  const generation = useReaderStore((s) => s.generation);
  const enqueueGeneration = useReaderStore((s) => s.enqueueGeneration);
  const dequeueGeneration = useReaderStore((s) => s.dequeueGeneration);
  const enqueueGenerationBatch = useReaderStore((s) => s.enqueueGenerationBatch);
  const readNext = useReadNextStore((s) => s.ids);

  // ---- Selection mode ----
  const [selectingLocal, setSelectingLocal] = useState(false);
  const selecting = selectingProp ?? selectingLocal;
  const setSelecting = useCallback(
    (next: boolean) => {
      setSelectingLocal(next);
      onSelectingChange?.(next);
    },
    [onSelectingChange],
  );
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [confirmingLarge, setConfirmingLarge] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [bulkCollecting, setBulkCollecting] = useState(false);
  // The selection bar's Prepare opens the Prepare dialog for these books
  // when there is a model or voice to choose (as the card menu's does).
  const [preparingSelection, setPreparingSelection] = useState<Document[] | null>(null);
  const [toast, setToast] = useState<ToastMessage | null>(null);
  const anchorIdRef = useRef<string | null>(null);
  const closeToast = useCallback(() => setToast(null), []);

  // Grid order (what you see, section by section). Only ready books can be
  // selected: nothing else can be prepared.
  const sections = arrange(documents);
  const isFolded = (sec: LibrarySection) => sec.heading != null && folded.has(sec.key);
  const shownDocs = sections.filter((sec) => !isFolded(sec)).flatMap((sec) => sec.docs);
  const orderedReady = shownDocs.filter((d) => d.status === "ready");
  const orderedReadyRef = useRef(orderedReady);
  orderedReadyRef.current = orderedReady;
  // The selection is always intersected with what's visible, so a filter or
  // chip change, or folding a section, can't leave hidden books selected.
  const visibleIds = new Set(orderedReady.map((d) => d.id));
  const selectedList = orderedReady.filter((d) => selectedIds.has(d.id));
  // Fully prepared = the audio is complete. Queued books are not prepared yet,
  // but Prepare skips them (already in line).
  const isPreparedDoc = (d: Document) => (synthesisProgress[d.id]?.fraction ?? 0) >= 1;
  const isQueuedDoc = (d: Document) => generationQueueItem(generation, d.id) != null;
  const toPrepare = selectedList.filter((d) => !isPreparedDoc(d) && !isQueuedDoc(d));

  function exitSelection(): void {
    setSelecting(false);
    setSelectedIds(new Set());
    setConfirmingLarge(false);
    setConfirmingDelete(false);
    setBulkCollecting(false);
    setPreparingSelection(null);
    anchorIdRef.current = null;
  }
  const exitSelectionRef = useRef(exitSelection);
  exitSelectionRef.current = exitSelection;
  const stateRef = useRef({ confirmingLarge, confirmingDelete, bulkCollecting, preparingSelection });
  stateRef.current = { confirmingLarge, confirmingDelete, bulkCollecting, preparingSelection };

  // Leaving the grid (unmount) isn't "exit": only the toolbar/Done/Escape are.
  useEffect(() => {
    function onEnter(): void {
      setSelecting(true);
    }
    window.addEventListener("kotoba:select-books", onEnter);
    return () => window.removeEventListener("kotoba:select-books", onEnter);
  }, [setSelecting]);

  // A mode turned off from outside (toolbar button) clears the selection.
  useEffect(() => {
    if (!selecting) {
      setSelectedIds((s) => (s.size ? new Set() : s));
      setConfirmingLarge(false);
      setConfirmingDelete(false);
      anchorIdRef.current = null;
    }
  }, [selecting]);

  // Every selected book left this page by itself (moved to the folder, deleted
  // in another window): nothing to go on with. Books only hidden by a search
  // stay selected.
  const selectionGone =
    selecting && selectedIds.size > 0 && !allDocuments.some((d) => selectedIds.has(d.id) && !(uploads && d.library_book_id != null));
  useEffect(() => {
    if (selectionGone) exitSelectionRef.current();
  }, [selectionGone]);

  useEffect(() => {
    if (!selecting) return;
    function onKey(e: KeyboardEvent): void {
      if (e.key === "Escape") {
        const st = stateRef.current;
        if (st.bulkCollecting || st.preparingSelection) return; // the dialog handles its own Escape
        if (st.confirmingLarge) setConfirmingLarge(false);
        else if (st.confirmingDelete) setConfirmingDelete(false);
        else exitSelectionRef.current();
        return;
      }
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "a") {
        const t = e.target as HTMLElement | null;
        if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable)) {
          if (!(t instanceof HTMLInputElement && t.type === "checkbox")) return;
        }
        e.preventDefault();
        setSelectedIds(new Set(orderedReadyRef.current.map((d) => d.id)));
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selecting]);

  function toggleDoc(doc: Document, shift: boolean): void {
    if (doc.status !== "ready") return;
    const order = orderedReady;
    const anchor = anchorIdRef.current;
    // Unticking the last book ends selecting: there is no Done button (#337).
    const current = [...selectedIds].filter((id) => visibleIds.has(id));
    const ranged = shift && anchor != null && order.some((d) => d.id === anchor);
    if (!ranged && current.length === 1 && current[0] === doc.id) {
      exitSelection();
      return;
    }
    setSelectedIds((prev) => {
      const next = new Set([...prev].filter((id) => visibleIds.has(id)));
      const ai = shift && anchor ? order.findIndex((d) => d.id === anchor) : -1;
      if (ai >= 0) {
        const bi = order.findIndex((d) => d.id === doc.id);
        const [lo, hi] = ai < bi ? [ai, bi] : [bi, ai];
        for (let i = lo; i <= hi; i++) next.add(order[i].id);
      } else if (next.has(doc.id)) next.delete(doc.id);
      else next.add(doc.id);
      return next;
    });
    anchorIdRef.current = doc.id;
  }

  // Press and hold a book to start selecting with it (#337).
  const longPress = useLongPress();

  /** Ctrl/Cmd/Shift-click, a hold, the cover circle (or ⋯ > Select) outside
   * select mode: turn it on with this book selected. */
  function startSelecting(doc: Document): void {
    setOpenMenuCard(null);
    setSelecting(true);
    if (doc.status !== "ready") return;
    setSelectedIds(new Set([doc.id]));
    anchorIdRef.current = doc.id;
  }

  /** "Select all" / "Clear" for a heading: the ready books in `docs`. */
  function toggleGroup(docs: Document[]): void {
    const ids = docs.filter((d) => d.status === "ready").map((d) => d.id);
    // "Clear" that leaves nothing ticked ends selecting, as unticking does.
    const current = [...selectedIds].filter((id) => visibleIds.has(id));
    if (ids.length > 0 && ids.every((id) => selectedIds.has(id)) && current.every((id) => ids.includes(id))) {
      exitSelection();
      return;
    }
    setSelectedIds((prev) => {
      const next = new Set([...prev].filter((id) => visibleIds.has(id)));
      if (ids.every((id) => next.has(id))) ids.forEach((id) => next.delete(id));
      else ids.forEach((id) => next.add(id));
      return next;
    });
  }

  function groupButton(docs: Document[], label: string) {
    const ready = docs.filter((d) => d.status === "ready");
    if (ready.length === 0) return null;
    const all = ready.every((d) => selectedIds.has(d.id));
    return (
      <TextButton muted size="md"
        className="library-select-group"
        aria-label={`${all ? "Clear selection in" : "Select all in"} ${label}`}
        onClick={() => toggleGroup(docs)}
      >
        {all ? "Clear" : "Select all"}
      </TextButton>
    );
  }

  /** Does what a card's menu asks, and says so when that fails: as the app's
   * own notice, so it replaces one about a bookmark or the speed. */
  async function orSay(action: () => Promise<unknown>, failed: string | ((err: unknown) => string)): Promise<void> {
    try {
      await action();
    } catch (err) {
      setNotice(typeof failed === "string" ? failed : failed(err));
    }
  }

  const LARGE_PREPARE = 20;
  async function runPrepare(): Promise<void> {
    const ids = toPrepare.map((d) => d.id);
    if (ids.length === 0) return;
    setConfirmingLarge(false);
    try {
      await enqueueGenerationBatch(ids, null);
    } catch {
      setToast({ text: "Couldn't add those books to the queue. Try again." });
      return;
    }
    exitSelection();
    preparedToast(ids.length);
  }
  function preparedToast(n: number): void {
    setToast({
      text: `Preparing ${n === 1 ? "1 book" : `${n} books`}`,
      action: {
        label: "View queue",
        onClick: () => window.dispatchEvent(new CustomEvent("kotoba:goto-tab", { detail: "queue" })),
      },
    });
  }
  function requestPrepare(): void {
    // The dialog shows how many books it prepares: no separate confirm.
    if (hasPrepareChoice || toPrepare.some(canPrepareRest)) {
      if (toPrepare.length > 0) setPreparingSelection(toPrepare);
      return;
    }
    if (toPrepare.length > LARGE_PREPARE) setConfirmingLarge(true);
    else void runPrepare();
  }

  /** The cards leave Uploads by themselves once their files are in the folder.
   * Said as the app's own notice: this page may be empty by then, and a
   * failure (`library.not_placed`) replaces it. */
  async function moveToAllBooks(ids: string[]): Promise<boolean> {
    // First: a failure can come in before the last answer does.
    setNotice(`Moving ${ids.length === 1 ? "1 book" : `${ids.length} books`} to All books`);
    try {
      for (const id of ids) await moveToLibrary(id);
    } catch (err) {
      setNotice(
        err instanceof api.ApiError && err.status === 409
          ? "Choose a library folder in Settings first."
          : `Couldn't move ${ids.length === 1 ? "that book" : "those books"} to All books. Try again.`,
      );
      return false;
    }
    return true;
  }

  async function markSelectedFinished(): Promise<void> {
    const ids = selectedList.map((d) => d.id);
    try {
      for (const id of ids) await updateDocumentSettingsById(id, { finished: true });
    } catch {
      setToast({ text: "Couldn't mark those books as finished. Try again." });
      return;
    }
    exitSelection();
    setToast({ text: `${ids.length === 1 ? "1 book" : `${ids.length} books`} marked as finished` });
  }

  /** At the end of Read next, with the way to have it (or them) first. */
  async function addToReadNext(docs: Document[]): Promise<void> {
    const store = useReadNextStore.getState();
    const others = readNext.some((id) => !docs.some((d) => d.id === id));
    for (const d of docs) if (!(await store.put(d.id))) return;
    if (selecting) exitSelection();
    const firstFirst = async () => {
      for (const [i, d] of docs.entries()) if (!(await store.put(d.id, i))) return;
    };
    setToast({
      text: docs.length === 1 ? `Added “${docs[0].title}” to Read next` : `Added ${docs.length} books to Read next`,
      action: others ? { label: "Put first", onClick: () => void firstFirst() } : undefined,
    });
  }

  /** What the bar asks before Delete: which books, and that Trash keeps them a while. */
  function deleteQuestion(): string {
    const one = selectedList.length === 1;
    const what = one ? `"${selectedList[0].title}"` : `${selectedList.length} books`;
    const files = selectedList.some((d) => d.library_book_id)
      ? `, including ${one ? "the file" : "files"} in your library folder`
      : "";
    return `Move ${what} to Trash? You can restore ${one ? "it" : "them"} for ${TRASH_RETENTION_DAYS} days. After that ${one ? "it is" : "they are"} deleted for good${files}.`;
  }

  async function deleteSelected(): Promise<void> {
    const ids = selectedList.map((d) => d.id);
    setConfirmingDelete(false);
    let done = 0;
    try {
      for (const id of ids) {
        await removeDocument(id);
        done++;
      }
    } catch {
      // The ones not deleted stay selected, to try again.
      setToast({ text: done === 0 ? "Couldn't delete. Try again." : `Deleted ${done} of ${ids.length} books. Try again for the rest.` });
      return;
    }
    exitSelection();
    setToast({ text: `${ids.length === 1 ? "1 book" : `${ids.length} books`} moved to Trash` });
  }

  // Warm the decoded-cover cache for the whole list so covers show at once.
  useEffect(() => {
    const urls = documents
      .filter((d) => d.has_cover && d.cover_version != null)
      .map((d) => api.docCoverUrl(d.id, d.cover_version));
    if (urls.length) void prefetchCovers(urls);
  }, [documents]);

  // Per-card hamburger menu (prepare/re-extract/mark finished/delete) --
  // at most one open at a time, closed on an outside click or Escape.
  /** The card whose menu is open. */
  const [openMenuCard, setOpenMenuCard] = useState<string | null>(null);
  // "Prepare" (⋯ menu and selection bar) opens the Prepare dialog whenever
  // there is something to choose there: another voice model (ADR 0038) or
  // another voice, or how much of a book in progress. Only with one model of
  // one voice does a book not started yet queue at once.
  const [preparingDocId, setPreparingDocId] = useState<string | null>(null);
  const hasOtherModel = useModelsStore((s) => s.models.some((m) => m.optional));
  const hasPrepareChoice = hasOtherModel || engines.some((e) => e.voices.length > 1);
  const [editingDocId, setEditingDocId] = useState<string | null>(null);
  const firstBooks = useFirstBooks();
  const [learningDocId, setLearningDocId] = useState<string | null>(null);
  const [pairingDocId, setPairingDocId] = useState<string | null>(null);
  const bookWords = useBookWords();
  const [collectingDocId, setCollectingDocId] = useState<string | null>(null);
  const openMenuRef = useRef<HTMLDivElement | null>(null);
  useOutsidePress(openMenuRef, openMenuCard != null, () => setOpenMenuCard(null));

  // Refresh synthesis coverage whenever the set of ready documents changes
  // (initial load, upload, delete, extraction finishing) -- the "on open"
  // half of the refresh contract. Keyed on ids+statuses rather than the
  // `documents` array reference so an unrelated store update (e.g. a
  // settings PATCH touching one doc) doesn't re-issue a request for every
  // other document too -- one request per doc per meaningful change.
  // Also the books prepared whole that `filter` leaves out: the Prepared
  // filter only lets a book through once its coverage is known.
  const readyDocsKey = allDocuments
    .filter((d) => d.status === "ready" && (d.audio_mode === "full" || !filter || filter(d)))
    .map((d) => d.id)
    .join(",");
  useEffect(() => {
    if (!readyDocsKey) return;
    // A few at a time: opening a book mustn't wait for a whole library.
    const waiting = readyDocsKey.split(",");
    let stopped = false;
    const next = async () => {
      for (let id = waiting.shift(); id && !stopped; id = waiting.shift()) {
        while (useReaderStore.getState().docLoading) await new Promise((r) => setTimeout(r, 100));
        await refreshSynthesisProgress(id);
      }
    };
    for (let i = 0; i < 6; i++) void next();
    return () => {
      stopped = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [readyDocsKey]);

  // Fallback poll: every 10s, the books audio is being made for (the one that
  // plays, and what is queued). Not every book without all of its audio: for
  // someone who only reads that is the whole library, over and over.
  useEffect(() => {
    const interval = setInterval(() => {
      const state = useReaderStore.getState();
      for (const doc of state.documents) {
        if (doc.status !== "ready") continue;
        const fraction = state.synthesisProgress[doc.id]?.fraction ?? 0;
        const making = doc.background_synthesis || doc.id === state.currentDocId || state.generation?.items.some((i) => i.doc_id === doc.id);
        if (making && fraction < 1) void state.refreshSynthesisProgress(doc.id);
      }
    }, SYNTHESIS_POLL_INTERVAL_MS);
    return () => clearInterval(interval);
  }, []);

  const headerNode =
    typeof header === "function"
      ? header({
          selecting,
          isSelected: (id) => selectedIds.has(id),
          toggle: toggleDoc,
          start: startSelecting,
        })
      : header;

  if (documents.length === 0) {
    return (
      <>
        {headerNode && (
          <div className="library">
            <div className="library-header">{headerNode}</div>
          </div>
        )}
        <EmptyState action={emptyAction}>{emptyMessage}</EmptyState>
        {/* "1 book moved to Trash", when that was the last one here. */}
        <Toast toast={toast} onClose={closeToast} />
      </>
    );
  }

  // With many groups: folded, their names are the overview.
  const allFolded = sections.every(isFolded);
  const foldAll = onFold && sections.length > 1 && (
    <TextButton muted className="library-select-group" onClick={() => onFold(sections.map((sec) => sec.key), !allFolded)}>
      {allFolded ? "Expand all" : "Collapse all"}
    </TextButton>
  );

  // One line for the whole library, gone once every book is ready.
  const importable = allDocuments.filter((d) => d.status !== "failed");
  const readyCount = importable.filter((d) => d.status === "ready").length;

  let left = firstBooks;
  const drawn = (docs: Document[]) => {
    const some = left < docs.length ? docs.slice(0, left) : docs;
    left -= some.length;
    return some;
  };

  return (
    <>
      {readyCount < importable.length && (
        <div className="library-summary">
          Getting your books ready · {readyCount} of {importable.length}
        </div>
      )}
      <div className="library">
      {headerNode && <div className="library-header">{headerNode}</div>}
      {(heading || intro) && (
        <div className="library-select-head library-heading">
          {heading ? (
            <SectionTitle as="h2" size="lg" className="library-select-title">
              {heading}
            </SectionTitle>
          ) : (
            <Hint size="md" className="library-intro">
              {intro}
            </Hint>
          )}
          {heading && headingNote && !selecting && <Hint className="library-heading-note">{headingNote}</Hint>}
          {selecting ? groupButton(shownDocs, heading ?? "all") : foldAll}
        </div>
      )}
      {sections.flatMap((section) => [
        ...(section.heading != null
          ? [
              <div key={`h:${section.key}`} className={`library-select-head library-section-head${isFolded(section) ? " folded" : ""}`}>
                <SectionTitle
                  size="md"
                  className="library-section-heading"
                  data-section={section.heading}
                  count={section.docs.length}
                  folded={isFolded(section)}
                  onToggle={onFold && (() => onFold([section.key], !isFolded(section)))}
                >
                  {section.heading}
                </SectionTitle>
                {selecting && !isFolded(section) && groupButton(section.docs, section.heading)}
              </div>,
            ]
          : []),
        ...(isFolded(section) ? [] : [section.docs.map((d) => d.id)]).map((ids) => {
        const reorder = selecting ? undefined : onReorder;
        const docs = drawn(section.docs);
        return (
        <OrderedCards key={`cards:${section.key}`} ids={ids} onReorder={reorder}>
        {(dragProps) => docs.map((doc) => {
        const card = `${section.key}/${doc.id}`;
        const queueItem = generationQueueItem(generation, doc.id);
        const prepared =
          doc.status === "ready" && isPrepareOptIn(doc, queueItem)
            ? prepareState(synthesisProgress[doc.id], queueItem, generation?.paused ?? false, !!doc.prepare_from_sentence_id)
            : null;
        const drag = dragProps(doc.id);
        const hold = longPress.bind(() => {
          if (selecting) toggleDoc(doc, false);
          else startSelecting(doc);
        });
        const at = ids.indexOf(doc.id);
        return (
        <div
          key={card}
          className={`library-item library-card${doc.id === currentDocId ? " active" : ""}${selecting ? " selecting" : ""}${selecting && selectedIds.has(doc.id) ? " selected" : ""}`}
          data-doc-id={doc.id}
          tabIndex={selecting ? -1 : 0}
          {...drag}
          {...hold}
          onPointerDown={(e) => {
            hold.onPointerDown(e);
            drag.onPointerDown?.(e);
          }}
          // Shift-click selects books, not the page's text.
          onMouseDown={(e) => {
            if (e.shiftKey) e.preventDefault();
          }}
          onClick={(e) => {
            // The click that ends a press and hold doesn't open the book.
            if (longPress.takeFired()) return;
            if (selecting) toggleDoc(doc, e.shiftKey);
            else if (e.ctrlKey || e.metaKey || e.shiftKey) startSelecting(doc);
            else onSelect(doc.id);
          }}
          // Right-click (or the Menu key) opens the same menu as the ⋯ button.
          onContextMenu={(e) => {
            // A long touch raises contextmenu too: it already started selecting.
            if (longPress.fired()) {
              e.preventDefault();
              return;
            }
            if (selecting) return;
            e.preventDefault();
            setOpenMenuCard(card);
          }}
          onKeyDown={(e) => {
            if (!selecting && e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) {
              e.preventDefault();
              onSelect(doc.id);
            }
          }}
          title={doc.error ?? `${doc.title}${doc.author ? ` — ${doc.author}` : ""}\n${libraryItemMeta(doc, engines)}`}
        >
          <CoverThumb
            src={api.docCoverUrl(doc.id, doc.cover_version)}
            hasCover={doc.has_cover}
            title={doc.title}
            lift={!selecting}
            selected={selecting && selectedIds.has(doc.id)}
          >
            {doc.status === "failed" && <span className="cover-status failed">failed</span>}
            {/* Queue-aware: `generation` is the source of truth for where a
                book actually stands (see `api/types.ts`'s `GenerationItem`);
                it's `null` only for the brief window before `App.tsx`'s
                mount-time `refreshGeneration()` resolves. Only a book that is
                being worked on right now gets the ring; one still waiting
                says so in a chip. */}
            {doc.status === "ready" && queueItem?.state === "generating" && (
              <MakingRing pct={prepared?.pct ?? queueItem.fraction * 100} />
            )}
            {doc.status === "ready" && queueItem != null && queueItem.state === "queued" && (
              <span className="cover-status queued">Up next · #{queueItem.position + 1}</span>
            )}
            <NowPlayingBadge docId={doc.id} />
            {!selecting && doc.status === "ready" && (
              // Shown on hover/focus: one click starts selecting with this book.
              <CoverCheck
                as="button"
                className="library-item-check library-item-check-start"
                aria-label={`Select ${doc.title}`}
                onClick={(e) => {
                  e.stopPropagation();
                  startSelecting(doc);
                }}
              />
            )}
            {selecting && (
              <CoverCheck
                as="checkbox"
                className="library-item-check"
                aria-label={`Select ${doc.title}`}
                checked={selectedIds.has(doc.id) && doc.status === "ready"}
                disabled={doc.status !== "ready"}
                onChange={() => {}}
              />
            )}
          </CoverThumb>
          {!selecting && (
          <div
            className="library-item-menu"
            ref={card === openMenuCard ? openMenuRef : undefined}
          >
            <IconButton
              variant="overlay"
              size="sm"
              className="library-item-menu-button"
              label={`More options for ${doc.title}`}
              aria-haspopup="true"
              aria-expanded={card === openMenuCard}
              onClick={(e) => {
                e.stopPropagation();
                setOpenMenuCard(card === openMenuCard ? null : card);
              }}
            >
              <IconEllipsis />
            </IconButton>
            {card === openMenuCard && (
              <Menu
                className="library-item-menu-dropdown"
                label={`Options for ${doc.title}`}
                ref={alignMenuDropdown}
                onClick={(e) => e.stopPropagation()}
                onClose={(refocus) => {
                  setOpenMenuCard(null);
                  if (refocus) openMenuRef.current?.querySelector<HTMLButtonElement>(".library-item-menu-button")?.focus();
                }}
              >
                {/* Whole-book background synthesis is opt-in per book: nothing
                    is generated by merely opening a book, only while it plays
                    -- or once it's queued. Three states, keyed off the same
                    `queueItem` the badge above uses: not queued at all,
                    queued but not actually dispatching (`state ===
                    "queued"`, two actions: jump the queue, or leave it), and
                    actually generating right now (`state === "generating"`,
                    one action: stop). */}
                {doc.status === "ready" && queueItem == null && (doc.prepare_from_sentence_id
                  ? doc.background_synthesis || doc.prepared_at
                  : (synthesisProgress[doc.id]?.fraction ?? 0) >= 1 && doc.background_synthesis) && (
                  <MenuItem
                    data-action="dequeue"
                    title="Clear the Prepared mark (the audio is kept)"
                    onClick={() => {
                      setOpenMenuCard(null);
                      void orSay(() => dequeueGeneration(doc.id), `Couldn't remove “${doc.title}” from Prepared. Try again.`);
                    }}
                    icon={<IconClose />}
                  >
                    Remove from Prepared
                  </MenuItem>
                )}
                {doc.status === "ready" && doc.engine_id !== RECORDING && (synthesisProgress[doc.id]?.fraction ?? 0) < 1 && (
                  queueItem == null ? (
                    <MenuItem
                      data-action="generate"
                      title="Prepare this book's full audio"
                      onClick={() => {
                        setOpenMenuCard(null);
                        if (hasPrepareChoice || canPrepareRest(doc)) setPreparingDocId(doc.id);
                        else void orSay(() => enqueueGeneration(doc.id), `Couldn't add “${doc.title}” to the queue. Try again.`);
                      }}
                      icon={<IconPlayMini />}
                    >
                      Prepare
                    </MenuItem>
                  ) : queueItem.state === "generating" ? (
                    <MenuItem
                      data-action="generate"
                      title="Remove this book from the queue (audio prepared so far is kept)"
                      onClick={() => {
                        setOpenMenuCard(null);
                        void orSay(() => dequeueGeneration(doc.id), `Couldn't remove “${doc.title}” from the queue. Try again.`);
                      }}
                      icon={<IconStopMini />}
                    >
                      Remove from queue
                    </MenuItem>
                  ) : (
                    <>
                      <MenuItem
                        data-action="generate-next"
                        title="Move this book to the front of the queue"
                        onClick={() => {
                          setOpenMenuCard(null);
                          void orSay(() => enqueueGeneration(doc.id, 0), `Couldn't move “${doc.title}” in the queue. Try again.`);
                        }}
                        icon={<IconMoveUp />}
                      >
                        Prepare next
                      </MenuItem>
                      <MenuItem
                        data-action="dequeue"
                        title="Remove this book from the queue (audio prepared so far is kept)"
                        onClick={() => {
                          setOpenMenuCard(null);
                          void orSay(() => dequeueGeneration(doc.id), `Couldn't remove “${doc.title}” from the queue. Try again.`);
                        }}
                        icon={<IconClose />}
                      >
                        Remove from queue
                      </MenuItem>
                    </>
                  )
                )}
                <MenuItem
                  data-action="select"
                  title="Select books to prepare, collect or mark several at once (or Ctrl-click a book)"
                  onClick={() => startSelecting(doc)}
                  icon={<IconCheck />}
                >
                  Select
                </MenuItem>
                <MenuItem
                  data-action="edit-details"
                  onClick={() => {
                    setOpenMenuCard(null);
                    setEditingDocId(doc.id);
                  }}
                  icon={<IconEdit />}
                >
                  Edit details
                </MenuItem>
                {doc.status === "ready" && !doc.learning && (
                  <MenuItem
                    data-action="learning"
                    title="Learn its language: with a translation, looking up words and listening modes"
                    onClick={() => {
                      setOpenMenuCard(null);
                      setLearningDocId(doc.id);
                    }}
                    icon={<IconTranslation />}
                  >
                    Add to Languages…
                  </MenuItem>
                )}
                {doc.status === "ready" && doc.learning && (
                  <>
                    <MenuItem
                      data-action="learning-translation"
                      title="Another edition or a machine translation, beside the text"
                      onClick={() => {
                        setOpenMenuCard(null);
                        setPairingDocId(doc.id);
                      }}
                      icon={<IconTranslation />}
                    >
                      Translation…
                    </MenuItem>
                    <MenuItem
                      data-action="learning-remove"
                      title="The book, its translation and your words are kept"
                      onClick={() => {
                        setOpenMenuCard(null);
                        void orSay(
                          () => updateDocumentSettingsById(doc.id, { learning: false }),
                          `Couldn't remove “${doc.title}” from Languages. Try again.`,
                        );
                      }}
                      icon={<IconUndo />}
                    >
                      Remove from Languages
                    </MenuItem>
                  </>
                )}
                {uploads && doc.status === "ready" && doc.library_book_id == null && (
                  <MenuItem
                    data-action="move-to-library"
                    title="Put this book in your library folder, with your other books"
                    onClick={() => {
                      setOpenMenuCard(null);
                      void moveToAllBooks([doc.id]);
                    }}
                    icon={<IconMoveUp />}
                  >
                    Move to All books
                  </MenuItem>
                )}
                {doc.status === "ready" && (
                  <MenuItem
                    data-action="read-next"
                    onClick={() => {
                      setOpenMenuCard(null);
                      if (readNext.includes(doc.id)) void useReadNextStore.getState().remove(doc.id);
                      else void addToReadNext([doc]);
                    }}
                    icon={<IconNavBooks />}
                  >
                    {readNext.includes(doc.id) ? "Remove from Read next" : "Add to Read next"}
                  </MenuItem>
                )}
                <MenuItem
                  data-action="add-to-collection"
                  onClick={() => {
                    setOpenMenuCard(null);
                    setCollectingDocId(doc.id);
                  }}
                  icon={<IconFolder />}
                >
                  Add to collection…
                </MenuItem>
                {reorder && ids.length > 1 && (
                  <>
                    <MenuSeparator />
                    <MoveMenuItems
                      cards
                      at={at}
                      count={ids.length}
                      onMove={(to) => {
                        setOpenMenuCard(null);
                        reorder(moveTo(ids, at, to));
                      }}
                    />
                    <MenuSeparator />
                  </>
                )}
                <MenuItem
                  data-action="reextract"
                  disabled={doc.status === "extracting"}
                  onClick={() => {
                    setOpenMenuCard(null);
                    if (
                      confirm(
                        "Re-run text extraction? Chapters and text will be rebuilt; audio for unchanged text is kept.",
                      )
                    ) {
                      void orSay(
                        () => reextractDocument(doc.id),
                        (err) =>
                          err instanceof api.ApiError && err.status === 404
                            ? `Kotoba no longer has the file of “${doc.title}”, so it can't extract its text again.`
                            : `Couldn't extract the text of “${doc.title}” again. Try again.`,
                      );
                    }
                  }}
                  icon={<IconRefresh />}
                >
                  Re-extract text
                </MenuItem>
                {/* Independent of reading_progress: doesn't touch the saved
                    position, so it survives resuming playback later -- see
                    ReadingProgressBar / Document.finished. */}
                {doc.status === "ready" && (
                  <MenuItem
                    data-action="finished"
                    onClick={() => {
                      setOpenMenuCard(null);
                      void orSay(
                        () => updateDocumentSettingsById(doc.id, { finished: !isFinished(doc) }),
                        `Couldn't mark “${doc.title}” as ${isFinished(doc) ? "unfinished" : "finished"}. Try again.`,
                      );
                    }}
                    icon={isFinished(doc) ? <IconUndo /> : <IconCheck />}
                  >
                    {isFinished(doc) ? "Mark as unfinished" : "Mark as finished"}
                  </MenuItem>
                )}
                <MenuSeparator />
                {/* Soft delete: moves the doc to the Trash tab (see
                    `Trash.tsx`), undoable there for 7 days. A
                    library-imported doc also tells the API to ignore that
                    file on future rescans immediately -- the way to get
                    rid of a book that doesn't work, e.g. a DRM-protected
                    EPUB -- and, once the 7 days are up, the source file
                    itself is removed from the library folder for good. */}
                <MenuItem
                  danger
                  data-action="delete"
                  onClick={() => {
                    setOpenMenuCard(null);
                    const note = doc.library_book_id
                      ? " Moved to Trash. The file stays in your library folder; it's permanently deleted (and won't be reimported) after 7 days unless you restore it from the Trash tab."
                      : " Moved to Trash. Permanently deleted after 7 days unless you restore it from the Trash tab.";
                    if (confirm(`Delete "${doc.title}"?${note}`)) {
                      removeDocument(doc.id).catch(() => setToast({ text: `Couldn't delete “${doc.title}”. Try again.` }));
                    }
                  }}
                  icon={<IconClose />}
                >
                  Delete
                </MenuItem>
              </Menu>
            )}
          </div>
          )}
          <div className="library-item-info">
            <span className="library-item-title" dir="auto">{doc.title}</span>
            {seriesLabel(doc) && <span className="library-item-series">{seriesLabel(doc)}</span>}
            {cardMeta(doc, prepared, doc.id === currentDocId, recordings[doc.id])}
            {note?.(doc).lines.map((line, i) => (
              <span key={i} className="library-item-series" title={note(doc).title}>
                {line}
              </span>
            ))}
            {!note && doc.learning && (
              <span className="library-item-series">{doc.language ? `Learning ${languageName(primaryLanguage(doc.language)!)}` : "Language book"}</span>
            )}
            {note && bookWords[doc.id] && (
              <span
                className="library-item-series"
                title={`${bookWords[doc.id].different_known} of ${bookWords[doc.id].different} different words`}
              >
                {knownText(bookWords[doc.id])}
              </span>
            )}
          </div>
        </div>
        );
        })}
        </OrderedCards>
        );
        }),
      ])}
      </div>
      {selecting && (
        <SelectionBar
          selected={selectedList.length}
          skipped={selectedList.length - toPrepare.length}
          preparable={toPrepare.length}
          confirmCount={toPrepare.length}
          confirming={confirmingLarge}
          onPrepare={requestPrepare}
          onConfirm={() => void runPrepare()}
          onCancelConfirm={() => setConfirmingLarge(false)}
          onAddToCollection={() => setBulkCollecting(true)}
          onReadNext={() => void addToReadNext(selectedList)}
          onMarkFinished={() => void markSelectedFinished()}
          onDelete={() => setConfirmingDelete(true)}
          deleteQuestion={confirmingDelete && selectedList.length > 0 ? deleteQuestion() : null}
          onConfirmDelete={() => void deleteSelected()}
          onCancelDelete={() => setConfirmingDelete(false)}
          onMoveToAllBooks={
            uploads
              ? () => void moveToAllBooks(selectedList.map((d) => d.id)).then((ok) => ok && exitSelection())
              : undefined
          }
        />
      )}
      {bulkCollecting && (
        <AddBooksToCollectionDialog
          docIds={selectedList.map((d) => d.id)}
          onClose={() => setBulkCollecting(false)}
          onDone={(name) => {
            const n = selectedList.length;
            exitSelection();
            setToast({ text: `${n === 1 ? "1 book" : `${n} books`} added to ${name}` });
          }}
        />
      )}
      {preparingSelection && (
        <PrepareDialog
          docs={preparingSelection}
          onClose={() => setPreparingSelection(null)}
          onPrepared={() => {
            const n = preparingSelection.length;
            exitSelection();
            preparedToast(n);
          }}
        />
      )}
      <Toast toast={toast} onClose={closeToast} />
      {preparingDocId && allDocuments.find((d) => d.id === preparingDocId) && (
        <PrepareDialog
          doc={allDocuments.find((d) => d.id === preparingDocId)!}
          onClose={() => setPreparingDocId(null)}
          onPrepared={() => setToast({ text: "Preparing 1 book" })}
        />
      )}
      {editingDocId != null && documents.find((d) => d.id === editingDocId) && (
        <EditDetailsDialog
          doc={documents.find((d) => d.id === editingDocId)!}
          onClose={() => setEditingDocId(null)}
        />
      )}
      {learningDocId != null && (
        <AddToLearningDialog
          docId={learningDocId}
          onClose={() => setLearningDocId(null)}
        />
      )}
      {pairingDocId != null && <EditionDialog docId={pairingDocId} onClose={() => setPairingDocId(null)} />}
      {collectingDocId != null && allDocuments.find((d) => d.id === collectingDocId) && (
        <AddToCollectionDialog
          doc={allDocuments.find((d) => d.id === collectingDocId)!}
          onClose={() => setCollectingDocId(null)}
        />
      )}
    </>
  );
}
