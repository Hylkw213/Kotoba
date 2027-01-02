import { useLearningStore } from "../store/learning";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  useReaderStore,
  type ExtractionProgress,
} from "../store/reader";
import { docEventsUrl, subscribeToEvents } from "../api/sse";
import type {
  ChunkReadyEvent,
} from "../api/types";
import { TextView } from "./TextView";
import { ErrorBoundary } from "./ErrorBoundary";
import { RecenterButton } from "./RecenterButton";
import { useReadingPlace } from "./useReadingPlace";
import { StartHint } from "./StartHint";
import { DamagedTextNotice } from "./DamagedTextNotice";
import { RecordingFailed, RecordingNotice } from "./RecordingNotice";
import { RECORDING, recordingProgress } from "../lib/recording";
import { useRecording } from "../store/recordings";
import { BannerSlot } from "./bannerSlot";
import { KeyboardShortcuts } from "./KeyboardShortcuts";
import { BookmarksHost } from "./BookmarksHost";
import { BookmarksMenu } from "./BookmarksMenu";
import { BookSearch } from "./BookSearch";
import { LearningHost } from "./LearningHost";
import { LearningMenu } from "./LearningMenu";
import { ReadingSettingsMenu } from "./ReadingSettings";
import { usePlayer } from "../player/PlayerContext";
import { CoverThumb } from "./CoverThumb";
import { IconChapters, IconClose, IconCollapse, IconExpand, IconPages, IconTextLines } from "../ui/icons";
import {
  Button,
  EmptyState,
  ErrorText,
  IconButton,
  Menu,
  MenuItem,
  Notice,
  SegmentedControl,
  useDropdown,
} from "../ui";
import { useAudioStore } from "../store/audio";
import { chapterLengthsS, formatChapterLength } from "./chapterLengths";
import { docCoverUrl } from "../api/client";
import { type ListenMode } from "../lib/listenMode";
import { isReadable } from "../lib/readable";
import { loadPdfView, storePdfView, type PdfView } from "../lib/pageViewPrefs";
import { languageName, otherChapterLanguage, primaryLanguage } from "../lib/language";
import { AudioModeButton, AudioModeCaption, useAudioModeToggle, type AudioModeToggle } from "./AudioModeButton";

function ListenModeTabs({ mode, onChange }: { mode: ListenMode; onChange: (mode: ListenMode) => void }) {
  return (
    <SegmentedControl
      kind="tabs"
      className="listen-mode-tabs"
      label="How to listen"
      value={mode}
      options={[
        ["listen", "Listen"],
        [
          "read",
          // One inline span, so the space before "&" survives the flex
          // button. The tail is left out in a narrow window (styles/reader.css), so
          // the header stays one row.
          <span>
            Read<span className="listen-mode-tab-tail"> &amp; Listen</span>
          </span>,
        ],
      ]}
      onChange={onChange}
    />
  );
}

// Only PDFs need it.
const PageView = lazy(() => import("./PageView").then((m) => ({ default: m.PageView })));

/** For a PDF: its text, or its pages as they were printed. A narrow window
 * shows one icon button that switches to the other view instead of the two
 * tabs (styles/reader.css), so the top bar stays one row. */
function PdfViewTabs({ view, onChange }: { view: PdfView; onChange: (view: PdfView) => void }) {
  const other: PdfView = view === "text" ? "pages" : "text";
  return (
    <>
      <SegmentedControl
        kind="tabs"
        className="listen-mode-tabs pdf-view-tabs"
        label="How to show the book"
        value={view}
        options={[
          ["text", "Text"],
          ["pages", "Pages"],
        ]}
        onChange={(v) => v !== view && onChange(v)}
      />
      <IconButton
        className="reader-icon-button pdf-view-toggle"
        label={other === "pages" ? "Show the pages" : "Show the text"}
        title={other === "pages" ? "Show the pages" : "Show the text"}
        onClick={() => onChange(other)}
      >
        {other === "pages" ? <IconPages /> : <IconTextLines />}
      </IconButton>
    </>
  );
}

/** The sentence at the top of the text column: the first one on screen, or
 * with `whole` the first one that starts there. */
function topSentenceOfText(whole = false): string | null {
  const wrap = document.querySelector<HTMLElement>(".reader-column-wrap");
  if (!wrap) return null;
  const top = wrap.getBoundingClientRect().top;
  for (const el of wrap.querySelectorAll<HTMLElement>("[data-sentence-id]")) {
    const box = el.getBoundingClientRect();
    if ((whole ? box.top : box.bottom) > top) return el.dataset.sentenceId ?? null;
  }
  return null;
}

/** The reader's top bar: [nav toggle] book title | Listen / Read & Listen |
 * focus + close. Present in every load state so closing is always possible. */
function ReaderTopBar({
  title,
  leading,
  mode,
  onModeChange,
  onClose,
  chapters,
  audioMode,
  pdfView,
}: {
  title: string;
  /** Per-book audio mode toggle (right of the title); absent while loading. */
  audioMode?: AudioModeToggle | null;
  leading?: ReactNode;
  /** The Chapters button + popover, once the book's text is loaded. */
  chapters?: ReactNode;
  /** The Text / Pages switch of a PDF. */
  pdfView?: ReactNode;
  /** `null` while there is nothing to switch between (loading, failed...). */
  mode: ListenMode | null;
  onModeChange: (mode: ListenMode) => void;
  onClose: () => void;
}) {
  const focusMode = useReaderStore((s) => s.focusMode);
  const setFocusMode = useReaderStore((s) => s.setFocusMode);
  return (
    <header className="reader-topbar">
      <div className="reader-topbar-start">
        {leading}
        <h1 className="reader-topbar-title" dir="auto" title={title}>
          {title}
        </h1>
        {audioMode && <AudioModeButton toggle={audioMode} />}
      </div>
      <div className="reader-topbar-centre">
        {mode && <ListenModeTabs mode={mode} onChange={onModeChange} />}
        {mode === "read" && pdfView}
      </div>
      <div className="reader-topbar-end">
        {chapters}
        <IconButton
          className="reader-icon-button reader-focus-button"
          label={focusMode ? "Leave focus mode" : "Focus mode: hide the sidebar"}
          aria-pressed={focusMode}
          title={focusMode ? "Leave focus mode (Esc)" : "Focus mode (f)"}
          onClick={() => setFocusMode(!focusMode)}
        >
          {focusMode ? <IconCollapse /> : <IconExpand />}
        </IconButton>
        <IconButton
          className="reader-icon-button reader-close-button"
          label="Close document"
          title="Close document"
          onClick={onClose}
        >
          <IconClose />
        </IconButton>
      </div>
    </header>
  );
}

/** Listen mode's now-playing view: big cover, book title, current chapter. */
function ListenView({ docId, title, hasCover, chapterTitle }: {
  docId: string;
  title: string;
  hasCover: boolean;
  chapterTitle: string | undefined;
}) {
  return (
    <div className="listen-view">
      <CoverThumb size="hero" className="listen-view-cover" docId={docId} src={docCoverUrl(docId)} hasCover={hasCover} />
      <div className="listen-view-title" dir="auto">{title}</div>
      {chapterTitle && <div className="listen-view-chapter" dir="auto">{chapterTitle}</div>}
    </div>
  );
}

/** Human labels for `extract.progress`'s `stage` (see `textpipe.pipeline.
 * run`'s `report()` calls) — the raw values are internal pipeline-phase
 * names, not something to show a user as-is. Falls back to the raw stage
 * for anything not in this table, so a future/renamed stage still shows
 * *something* instead of going blank.
 *
 * Note: `pct` here is "how far through this phase" (e.g. blocks assembled
 * / total draft blocks, or chunks built / total blocks) — NOT page
 * progress. The pipeline doesn't report a current/total page count on any
 * event, so a "page 12 / 50" style readout isn't available to show
 * without inventing numbers the backend doesn't send. */
const STAGE_LABEL: Record<string, string> = {
  starting: "Starting",
  extract: "Reading PDF",
  ocr: "Running OCR",
  structure: "Detecting chapters",
  blocks: "Extracting text",
  chunk: "Preparing audio chunks",
};

export function extractionStageLabel(extraction: ExtractionProgress): string {
  const label = STAGE_LABEL[extraction.stage] ?? extraction.stage;
  return extraction.pct != null ? `${label} — ${extraction.pct.toFixed(0)}%` : `${label}…`;
}

/** Debounce window for a `chunk.ready` SSE burst before re-fetching
 * synthesis coverage — matches `PlayerContext`'s own duration-refresh
 * debounce for the same event, so a fast run of chunks landing doesn't
 * fire one request per chunk. */
const SYNTHESIS_REFRESH_DEBOUNCE_MS = 2000;

/** The Chapters button in the top bar and its popover list. A descendant of
 * `PlayerProvider` (mounted in `App.tsx`) so it can call
 * `usePlayer().browseChapter`, which also tracks "the user is browsing a
 * chapter other than the one playing" (see `chapterBrowsing.ts`) instead of
 * just calling `setCurrentChapter`, which natural-playback sync would
 * immediately snap back. */
function ChaptersMenu({
  chapters,
  activeChapterId,
}: {
  chapters: Array<{ id: string; title: string; language?: string | null }>;
  activeChapterId: string | undefined;
}) {
  const player = usePlayer();
  const text = useReaderStore((s) => s.text);
  const chunks = useReaderStore((s) => s.chunks);
  const doc = useReaderStore((s) => s.currentDoc);
  const durations = useAudioStore((s) => s.chunkDurationsS);
  const menu = useDropdown<HTMLDivElement>();
  const open = menu.open;
  // Full length at 1x (not speed-adjusted); only computed while open.
  const lengthsS = useMemo(
    () => (open ? chapterLengthsS(chunks, durations, doc?.total_words ?? 0) : {}),
    [open, chunks, durations, doc?.total_words],
  );
  return (
    <div className="chapters-menu" ref={menu.wrapRef}>
      <IconButton
        ref={menu.triggerRef}
        className="reader-icon-button reader-chapters-button"
        label="Chapters"
        title="Chapters"
        {...menu.triggerProps}
      >
        <IconChapters />
      </IconButton>
      {menu.open && (
        <Menu className="chapters-menu-popover" label="Chapters" onClose={menu.close}>
          {chapters.map((ch) => {
            const lengthS = lengthsS[ch.id];
            // Front matter etc. that the skip settings jump over while playing.
            const ids = text?.chapters.find((c) => c.id === ch.id)?.block_ids ?? [];
            const skipped = ids.length > 0 && ids.every((id) => player.isBlockSkipped(id));
            const current = ch.id === activeChapterId;
            const otherLanguage = doc?.language_override ? null : otherChapterLanguage(ch.language, doc?.language);
            return (
              <MenuItem
                key={ch.id}
                className="chapters-menu-item"
                current={current}
                muted={skipped}
                twoLines
                onSelect={() => {
                  player.browseChapter(ch.id, { follow: true });
                  menu.close(true);
                }}
                title={otherLanguage ? `${ch.title} (${languageName(otherLanguage)})` : ch.title}
                trailing={
                  (otherLanguage || lengthS != null) && (
                    <>
                      {otherLanguage && (
                        <span className="chapters-menu-language" aria-label={`in ${languageName(otherLanguage)}`}>
                          {primaryLanguage(otherLanguage)}
                        </span>
                      )}
                      {lengthS != null && <span className="chapters-menu-length">{formatChapterLength(lengthS)}</span>}
                    </>
                  )
                }
              >
                <span className="chapters-menu-item-title" dir="auto">{ch.title}</span>
              </MenuItem>
            );
          })}
        </Menu>
      )}
    </div>
  );
}

/** Loading view for the reader body, the same in both modes: the book's
 * cover and title with a quiet progress line under them (the extraction
 * stage, when the book is still being prepared). It fades in after a short
 * delay so a quick open goes straight to the book without flashing it. */
function ReaderSkeleton({
  title,
  docId,
  hasCover,
  stage,
}: {
  title: string;
  docId: string | null;
  hasCover: boolean;
  stage?: string | null;
}) {
  const busyLabel = title ? `Loading ${title}\u2026` : "Loading\u2026";
  return (
    <div className="reader" aria-busy="true">
      <span className="visually-hidden" role="status">
        {busyLabel}
      </span>
      <div className="reader-main">
        <div className="reader-loading" aria-hidden="true">
          {docId && (
            <CoverThumb size="hero" className="reader-loading-cover" docId={docId} src={docCoverUrl(docId)} hasCover={hasCover} />
          )}
          {title && <div className="reader-loading-title" dir="auto">{title}</div>}
          <div className="reader-loading-bar" />
          <div className="reader-loading-stage">{stage ?? "Opening\u2026"}</div>
        </div>
      </div>
    </div>
  );
}

/** Shown on a book that was only opened (`Document.ephemeral`): it isn't in
 * the library, and can be added, or forgotten right away. The 30 days are
 * `EPHEMERAL_IDLE_DAYS` in the api's `services/trash.py`. */
function NotAddedBanner({ docId, onClose }: { docId: string; onClose: () => void }) {
  const keepDocument = useReaderStore((s) => s.keepDocument);
  const removeDocument = useReaderStore((s) => s.removeDocument);
  const [error, setError] = useState<string | null>(null);
  const run = (action: () => Promise<void>) => {
    setError(null);
    action().catch((err) => setError(err instanceof Error ? err.message : String(err)));
  };
  return (
    <Notice
      className="listen-only-banner"
      role="status"
      action={
        <>
          <Button size="sm" variant="quiet" title="Your own file stays where it is" onClick={() => run(() => removeDocument(docId).then(onClose))}>
            Forget it
          </Button>
          <Button size="sm" onClick={() => run(() => keepDocument(docId))}>
            Add to library
          </Button>
        </>
      }
    >
      This book isn't in your library. Kotoba keeps your place until you haven't read it for 30 days.
      {error && <ErrorText as="span" className="listen-only-banner-error">{error}</ErrorText>}
    </Notice>
  );
}

export function Reader({
  listenMode,
  onListenModeChange,
  onClose,
  navToggle,
}: {
  listenMode: ListenMode;
  onListenModeChange: (mode: ListenMode) => void;
  onClose: () => void;
  /** The "show navigation" button, rendered at the top bar's start while the nav is hidden. */
  navToggle?: ReactNode;
}) {
  const currentDoc = useReaderStore((s) => s.currentDoc);
  const text = useReaderStore((s) => s.text);
  const chunks = useReaderStore((s) => s.chunks);
  const docLoading = useReaderStore((s) => s.docLoading);
  const openError = useReaderStore((s) => s.openError);
  const openDocument = useReaderStore((s) => s.openDocument);
  const extraction = useReaderStore((s) => s.extraction);
  const textPartial = useReaderStore((s) => s.textPartial);
  const currentChapterId = useReaderStore((s) => s.currentChapterId);
  const refreshSynthesisProgress = useReaderStore((s) => s.refreshSynthesisProgress);

  const documents = useReaderStore((s) => s.documents);
  const currentDocId = useReaderStore((s) => s.currentDocId);
  // `currentDoc` is nulled while a document loads: the library row stands in.
  const opening = currentDoc ?? documents.find((d) => d.id === currentDocId) ?? null;

  const docId = currentDoc?.id ?? null;
  const recording = useRecording(docId);
  const listening = recording?.own_text && !recording.error ? recordingProgress(recording) : null;
  const place = useLearningStore((s) => (s.place?.docId === docId ? s.place.sentenceId : null));

  // Refresh synthesis coverage whenever a different document opens ("on
  // open" — see the Library's own 10s poll for the ongoing/background
  // half of the refresh contract).
  useEffect(() => {
    if (!docId) return;
    void refreshSynthesisProgress(docId);
  }, [docId, refreshSynthesisProgress]);

  // Per-doc SSE: refresh coverage on `chunk.ready`, debounced -- a fast
  // run of chunks landing shouldn't fire one request per chunk. `Library`
  // reads the same `synthesisProgress` store slice, so this single
  // subscription (only while this document is open) keeps both the
  // reader strip/chapter badges AND that doc's library row moving.
  useEffect(() => {
    if (!docId) return;
    let debounceTimer: ReturnType<typeof setTimeout> | null = null;
    const sub = subscribeToEvents(docEventsUrl(docId), {
      "chunk.ready": (_evt: ChunkReadyEvent) => {
        if (debounceTimer) clearTimeout(debounceTimer);
        debounceTimer = setTimeout(() => {
          void refreshSynthesisProgress(docId);
        }, SYNTHESIS_REFRESH_DEBOUNCE_MS);
      },
    });
    return () => {
      sub.close();
      if (debounceTimer) clearTimeout(debounceTimer);
    };
  }, [docId, refreshSynthesisProgress]);

  const audioToggle = useAudioModeToggle(
    currentDoc && currentDoc.status === "ready" && text && currentDoc.engine_id !== RECORDING ? currentDoc.id : null,
    currentDoc?.audio_mode,
  );

  // Text or Pages, remembered per book. `startAt` carries the place over when
  // the reader has scrolled away from the voice; otherwise both views go to
  // the sentence being read by themselves.
  const [pdfView, setPdfView] = useState<{ docId: string | null; view: PdfView; startAt: string | null }>({
    docId: null,
    view: "text",
    startAt: null,
  });
  if (docId && pdfView.docId !== docId) {
    setPdfView({ docId, view: loadPdfView(docId), startAt: null });
  }
  const pageSpotRef = useRef<(() => string | null) | null>(null);
  const player = usePlayer();
  const browseChapter = player.browseChapter;
  const changePdfView = useCallback(
    (view: PdfView) => {
      if (!docId) return;
      const away = !useReaderStore.getState().followingPlayback || !useAudioStore.getState().currentSentenceId;
      const startAt = away ? (view === "text" ? (pageSpotRef.current?.() ?? null) : topSentenceOfText()) : null;
      const chapter = startAt && text?.blocks.find((b) => b.sentences.some((s) => s.id === startAt))?.chapter_id;
      if (chapter && chapter !== useReaderStore.getState().currentChapterId) browseChapter(chapter);
      storePdfView(docId, view);
      setPdfView({ docId, view, startAt });
    },
    [docId, text, browseChapter],
  );
  const isPdf = currentDoc?.format === "pdf";
  const showPages = isPdf && pdfView.view === "pages" && pdfView.docId === docId;
  const topSentence = useCallback(() => (showPages ? (pageSpotRef.current?.() ?? null) : topSentenceOfText(true)), [showPages]);
  useReadingPlace(text, listenMode === "read", topSentence);

  const frame = (mode: ListenMode | null, body: ReactNode, chapters?: ReactNode) => (
    <div className="reader-shell">
      <ReaderTopBar
        chapters={chapters}
        audioMode={audioToggle}
        pdfView={chapters && isPdf && <PdfViewTabs view={pdfView.view} onChange={changePdfView} />}
        title={opening?.title ?? ""}
        leading={navToggle}
        mode={mode}
        onModeChange={onListenModeChange}
        onClose={onClose}
      />
      <div className="reader-banner">
        <BannerSlot />
      </div>
      <AudioModeCaption caption={audioToggle?.caption ?? null} />
      {body}
    </div>
  );

  if (openError && currentDocId && (!currentDoc || !text)) {
    return frame(
      null,
      <EmptyState
        center
        role="alert"
        title="Couldn&apos;t open this book"
        action={
          <>
          <Button variant="primary" className="reader-open-error-primary" onClick={() => void openDocument(currentDocId)}>
            Try again
          </Button>
          <Button className="reader-open-error-secondary" onClick={onClose}>
            Back to library
          </Button>
        </>
        }
      >
        {openError}
      </EmptyState>,
    );
  }

  if (!currentDoc) {
    // In-flight state (a failed open is handled above).
    return frame(
      listenMode,
      <ReaderSkeleton
        title={opening?.title ?? ""}
        docId={opening?.id ?? null}
        hasCover={!!opening?.has_cover}
      />,
    );
  }

  if (currentDoc.status === "failed" && recording?.own_text) return frame(null, <RecordingFailed doc={currentDoc} />);
  if (currentDoc.status === "failed") {
    return frame(null, <EmptyState center role="alert">Extraction failed: {currentDoc.error ?? "unknown error"}</EmptyState>);
  }

  if (!isReadable(currentDoc) || !text) {
    return frame(
      listenMode,
      <ReaderSkeleton
        title={currentDoc.title}
        docId={currentDoc.id}
        hasCover={currentDoc.has_cover}
        stage={
          docLoading ? null : listening ? `${listening}\u2026` : extraction ? extractionStageLabel(extraction) : currentDoc.status === "uploaded" ? "Next in line\u2026" : null
        }
      />,
    );
  }

  // A blank/image-only PDF can finish extraction `ready` with no chapters
  // or chunks at all -- `text.chapters[0]?.id` below would be `undefined`
  // and nothing would render, leaving the reader pane silently empty (and
  // `PlayerBar` stuck on "Loading…" forever, since it never sees chunks).
  // Say so plainly instead.
  if (chunks.length === 0) {
    return frame(null, <EmptyState center>No readable text in this document</EmptyState>);
  }

  const chapterId = currentChapterId ?? text.chapters[0]?.id;

  return (
    <>
      {frame(
        listenMode,
        <div className="reader">
          <div className="reader-main">
            {currentDoc.ephemeral && <NotAddedBanner docId={currentDoc.id} onClose={onClose} />}
            {/* The list's entry is the newer one: it is fetched again once all
                of the text is read. */}
            {(currentDoc.text_damaged || documents.find((d) => d.id === currentDoc.id)?.text_damaged) && (
              <DamagedTextNotice key={currentDoc.id} docId={currentDoc.id} />
            )}
            <RecordingNotice key={`recording-${currentDoc.id}`} doc={currentDoc} />
            {listenMode === "listen" && (
              <ListenView
                docId={currentDoc.id}
                title={currentDoc.title}
                hasCover={currentDoc.has_cover}
                chapterTitle={text.chapters.find((c) => c.id === chapterId)?.title}
              />
            )}
            {/* Either view stays mounted (just hidden) in Listen mode, so
                switching back lands on the highlighted sentence without a
                remount. */}
            {showPages && docId ? (
              <ErrorBoundary key={docId}>
                <Suspense fallback={<div className="reader-column-wrap page-view" hidden={listenMode === "listen"} />}>
                  <PageView
                    text={text}
                    docId={docId}
                    hidden={listenMode === "listen"}
                    startAt={pdfView.startAt ?? place}
                    spotRef={pageSpotRef}
                  />
                </Suspense>
              </ErrorBoundary>
            ) : (
              <div className="reader-column-wrap" hidden={listenMode === "listen"}>
                {chapterId && (
                  <TextView text={text} chapterId={chapterId} docId={docId ?? undefined} startAt={pdfView.startAt ?? place} />
                )}
                {textPartial && (
                  <p className="reader-more-coming" role="status">
                    The rest of this book is still being prepared
                    {extraction?.stage === "blocks" && extraction.pct != null ? ` (${Math.round(extraction.pct)}%)` : ""}. It
                    appears here by itself.
                  </p>
                )}
              </div>
            )}
            {listenMode !== "listen" && !showPages && <StartHint />}
            {listenMode !== "listen" && <RecenterButton text={text} chapterId={chapterId} />}
          </div>
        </div>,
        <>
          <BookmarksMenu />
          <BookSearch />
          <LearningMenu pages={showPages || listenMode === "listen"} />
          {listenMode !== "listen" && <ReadingSettingsMenu pages={showPages} />}
          <ChaptersMenu chapters={text.chapters} activeChapterId={chapterId} />
        </>,
      )}
      <KeyboardShortcuts />
      <BookmarksHost />
      <LearningHost />
    </>
  );
}
