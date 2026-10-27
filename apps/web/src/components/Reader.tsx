import { useEffect, useMemo, useRef, useState } from "react";
import {
  chapterSynthesisPercent,
  chapterSynthesisStatus,
  useReaderStore,
  type ExtractionProgress,
} from "../store/reader";
import { docEventsUrl, subscribeToEvents } from "../api/sse";
import type {
  ChapterSynthesisProgress,
  ChunkReadyEvent,
} from "../api/types";
import { TextView } from "./TextView";
import { PlayerBar } from "./PlayerBar";
import { KeyboardShortcuts } from "./KeyboardShortcuts";
import { PlayerProvider, usePlayer } from "../player/PlayerContext";
import { PanelDivider } from "./PanelDivider";
import { CHAPTER_NAV_SIZE, CHAPTER_NAV_WIDTH_KEY, loadStoredWidth, storeWidth } from "../lib/panelResize";
import { CoverThumb } from "./CoverThumb";
import { IconCheck } from "./icons";
import { docCoverUrl } from "../api/client";

/** "Listen" (cover art, like an audiobook app's now-playing screen) vs
 * "Read & Listen" (the text with the sentence being read highlighted) --
 * a per-viewer preference, remembered across documents and reloads. */
export type ListenMode = "listen" | "read";

const LISTEN_MODE_KEY = "reader.listenMode";

export function loadListenMode(): ListenMode {
  try {
    return localStorage.getItem(LISTEN_MODE_KEY) === "listen" ? "listen" : "read";
  } catch {
    return "read";
  }
}

function storeListenMode(mode: ListenMode): void {
  try {
    localStorage.setItem(LISTEN_MODE_KEY, mode);
  } catch {
    // Private mode / blocked storage: the choice just won't survive a reload.
  }
}

function ListenModeTabs({ mode, onChange }: { mode: ListenMode; onChange: (mode: ListenMode) => void }) {
  return (
    <div className="listen-mode-tabs" role="tablist" aria-label="How to listen">
      {(
        [
          ["listen", "Listen"],
          ["read", "Read & Listen"],
        ] as const
      ).map(([value, label]) => (
        <button
          key={value}
          type="button"
          role="tab"
          aria-selected={mode === value}
          className={`listen-mode-tab${mode === value ? " active" : ""}`}
          onClick={() => onChange(value)}
        >
          {label}
        </button>
      ))}
    </div>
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
      <div className="listen-view-cover">
        <CoverThumb src={docCoverUrl(docId)} hasCover={hasCover} />
      </div>
      <div className="listen-view-title">{title}</div>
      {chapterTitle && <div className="listen-view-chapter">{chapterTitle}</div>}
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

/** The chapter sidebar — a child of `PlayerProvider` (not `Reader` itself)
 * so it can call `usePlayer().browseChapter`, which additionally tracks
 * "the user is browsing a chapter other than the one playing" (see
 * `chapterBrowsing.ts`) instead of just calling `setCurrentChapter`
 * directly, which would leave nothing to stop natural-playback sync from
 * immediately snapping the view back to the playing chapter. */
function ChapterNav({
  chapters,
  activeChapterId,
  chapterProgress,
}: {
  chapters: Array<{ id: string; title: string }>;
  activeChapterId: string | undefined;
  /** Per-chapter synthesis coverage, keyed by chapter id -- absent for a
   * chapter with no coverage data yet (treated as "none", see
   * `chapterSynthesisStatus`). */
  chapterProgress: Record<string, ChapterSynthesisProgress>;
}) {
  const player = usePlayer();
  return (
    <nav className="chapter-nav" aria-label="Chapters">
      <div className="chapter-nav-header">Chapters</div>
      {chapters.map((ch) => {
        const status = chapterSynthesisStatus(chapterProgress[ch.id]);
        return (
          <button
            key={ch.id}
            className={`chapter-nav-item${ch.id === activeChapterId ? " active" : ""}`}
            onClick={() => player.browseChapter(ch.id)}
            title={ch.title}
          >
            <span className="chapter-nav-item-title">{ch.title}</span>
            {/* Meta column: generation status (no per-chapter duration is
                available from the API). Empty when not generated. */}
            {status === "done" && (
              <span
                className="chapter-nav-badge chapter-nav-badge-done"
                title="Fully generated"
                aria-label="Fully generated"
              >
                <IconCheck />
              </span>
            )}
            {status === "partial" && (
              <span
                className="chapter-nav-badge chapter-nav-badge-partial"
                title={`${chapterSynthesisPercent(chapterProgress[ch.id])}% generated`}
              >
                {chapterSynthesisPercent(chapterProgress[ch.id])}%
              </span>
            )}
          </button>
        );
      })}
    </nav>
  );
}

/** Shown on a "listen only" document (`Document.ephemeral`): says it will
 * be deleted on close, and offers the way out -- "Keep this book" turns it
 * into a normal document (one-way, see `DocumentSettingsUpdate.ephemeral`). */
function ListenOnlyBanner() {
  const updateSettings = useReaderStore((s) => s.updateSettings);
  const [error, setError] = useState<string | null>(null);
  return (
    <div className="listen-only-banner" role="status">
      <span>Listen only — this book is deleted when you close it.</span>
      <button
        type="button"
        onClick={() => {
          setError(null);
          updateSettings({ ephemeral: false }).catch((err) => setError(String(err)));
        }}
      >
        Keep this book
      </button>
      {error && <span className="listen-only-banner-error">{error}</span>}
    </div>
  );
}

export function Reader() {
  const currentDoc = useReaderStore((s) => s.currentDoc);
  const text = useReaderStore((s) => s.text);
  const chunks = useReaderStore((s) => s.chunks);
  const docLoading = useReaderStore((s) => s.docLoading);
  const extraction = useReaderStore((s) => s.extraction);
  const currentChapterId = useReaderStore((s) => s.currentChapterId);
  const focusMode = useReaderStore((s) => s.focusMode);
  const refreshSynthesisProgress = useReaderStore((s) => s.refreshSynthesisProgress);
  const [listenMode, setListenMode] = useState<ListenMode>(loadListenMode);

  // Resizable chapter-nav column — same localStorage persistence as the
  // app sidebar (see lib/panelResize.ts and the App.tsx comment on the
  // `flex: 0 1 <width>px` trick).
  const readerRef = useRef<HTMLDivElement>(null);
  const chapterRef = useRef<HTMLDivElement>(null);
  const [chapterNavWidth, setChapterNavWidth] = useState(() =>
    loadStoredWidth(CHAPTER_NAV_WIDTH_KEY, CHAPTER_NAV_SIZE),
  );

  const docId = currentDoc?.id ?? null;
  const synthesisProgress = useReaderStore((s) => (docId ? s.synthesisProgress[docId] : undefined));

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

  const chapterProgress = useMemo(() => {
    const map: Record<string, ChapterSynthesisProgress> = {};
    for (const c of synthesisProgress?.per_chapter ?? []) map[c.chapter_id] = c;
    return map;
  }, [synthesisProgress]);

  if (!currentDoc) {
    return <div className="reader-empty">Loading…</div>;
  }

  if (currentDoc.status === "failed") {
    return <div className="reader-error">Extraction failed: {currentDoc.error ?? "unknown error"}</div>;
  }

  if (currentDoc.status !== "ready" || !text) {
    return (
      <div className="reader-empty">
        <div>
          <div>{docLoading ? "Loading…" : "Extracting…"}</div>
          {extraction && <div className="extraction-banner">{extractionStageLabel(extraction)}</div>}
        </div>
      </div>
    );
  }

  // A blank/image-only PDF can finish extraction `ready` with no chapters
  // or chunks at all -- `text.chapters[0]?.id` below would be `undefined`
  // and nothing would render, leaving the reader pane silently empty (and
  // `PlayerBar` stuck on "Loading…" forever, since it never sees chunks).
  // Say so plainly instead.
  if (chunks.length === 0) {
    return (
      <PlayerProvider>
        <div className="reader">
          <div className="reader-main">
            <div className="reader-empty">No readable text in this document</div>
            <PlayerBar />
          </div>
        </div>
      </PlayerProvider>
    );
  }

  const chapterId = currentChapterId ?? text.chapters[0]?.id;

  return (
    <PlayerProvider>
      <div className="reader" ref={readerRef}>
        {/* Focus mode (store.focusMode, `f`): no chapter column or
            divider -- App.tsx drops the library sidebar likewise. */}
        {!focusMode && (
        <div
          ref={chapterRef}
          style={{
            display: "flex",
            flexDirection: "column",
            flex: `0 1 ${chapterNavWidth}px`,
            minWidth: 0,
          }}
        >
          <ChapterNav chapters={text.chapters} activeChapterId={chapterId} chapterProgress={chapterProgress} />
        </div>
        )}
        {!focusMode && (
          <PanelDivider
            panelRef={chapterRef}
            containerRef={readerRef}
            size={CHAPTER_NAV_SIZE}
            onResize={setChapterNavWidth}
            onDragEnd={(px) => storeWidth(CHAPTER_NAV_WIDTH_KEY, px)}
          />
        )}
        <div className="reader-main">
          {currentDoc.ephemeral && <ListenOnlyBanner />}
          <ListenModeTabs
            mode={listenMode}
            onChange={(mode) => {
              setListenMode(mode);
              storeListenMode(mode);
            }}
          />
          {listenMode === "listen" && (
            <ListenView
              docId={currentDoc.id}
              title={currentDoc.title}
              hasCover={currentDoc.has_cover}
              chapterTitle={text.chapters.find((c) => c.id === chapterId)?.title}
            />
          )}
          {/* Stays mounted (just hidden) in Listen mode, so switching back
              lands on the highlighted sentence without a remount. */}
          <div className="reader-column-wrap" hidden={listenMode === "listen"}>
            {chapterId && <TextView text={text} chapterId={chapterId} docId={docId ?? undefined} />}
          </div>
          <PlayerBar showRecenter={listenMode === "read"} />
        </div>
      </div>
      <KeyboardShortcuts />
    </PlayerProvider>
  );
}
