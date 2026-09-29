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
  Engine,
  GenerationItem,
  SynthesisProgress,
} from "../api/types";
import { TextView } from "./TextView";
import { PlayerBar } from "./PlayerBar";
import { KeyboardShortcuts } from "./KeyboardShortcuts";
import { PlayerProvider, usePlayer } from "../player/PlayerContext";
import { PanelDivider } from "./PanelDivider";
import { CHAPTER_NAV_SIZE, CHAPTER_NAV_WIDTH_KEY, loadStoredWidth, storeWidth } from "../lib/panelResize";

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

function formatCount(n: number): string {
  return n.toLocaleString("en-US");
}

/** The chapter sidebar's "how much of this book is generated" strip label
 * -- `null` when there's nothing to show (no coverage data yet, or a doc
 * with zero chunks). Pure so it's testable without rendering the
 * component tree (which needs a `PlayerProvider`/`usePlayer` context this
 * file's existing tests don't set up). */
export function synthesisStripLabel(
  progress: SynthesisProgress | undefined,
  engines: Engine[],
): string | null {
  if (!progress || progress.total === 0) return null;
  const generated = progress.ready + progress.degraded;
  const pct = Math.round(progress.fraction * 100);
  const parts = [`Generated: ${formatCount(generated)} / ${formatCount(progress.total)} chunks (${pct}%)`];
  const engine = engines.find((e) => e.id === progress.engine_id);
  if (engine) {
    const voice = engine.voices.find((v) => v.id === progress.voice_id);
    parts.push(voice ? `${engine.display_name} · ${voice.name}` : engine.display_name);
  }
  return parts.join(" · ");
}

/** Which of the Reader's three generate-button states `item` (this doc's
 * own entry in the queue, if any) maps to, and the label to show -- pure so
 * it's testable without rendering the component tree (same reasoning as
 * `synthesisStripLabel` above: this file's tests don't set up the
 * `PlayerProvider`/`usePlayer` context a full render needs). Mirrors the
 * library card's ⋯ menu three states (`Library.tsx`) exactly, just
 * condensed to one button's label instead of a menu's worth of items --
 * see `GenerationButton` below for why there's no fourth "remove from
 * queue" state here. */
export type GenerationButtonState =
  | { kind: "generate"; label: "Generate this book" }
  | { kind: "generate-next"; label: string }
  | { kind: "stop"; label: "Stop generating" };

export function generationButtonState(item: GenerationItem | undefined): GenerationButtonState {
  if (!item) return { kind: "generate", label: "Generate this book" };
  // `state`, not `position === 0` -- `state` is OBSERVED by the backend
  // (`Scheduler.active_doc_ids()`, see `GenerationItem`'s docstring in
  // api/types.ts), so a book queued at the front but not actually being
  // dispatched (paused, or a playing book elsewhere is hogging the engine)
  // correctly still offers "Generate next" rather than falsely claiming
  // "Stop generating" for work that isn't happening.
  if (item.state === "generating") return { kind: "stop", label: "Stop generating" };
  return { kind: "generate-next", label: `Generate next (#${item.position + 1} in queue)` };
}

/** The Reader's own generation entry point -- the same three states as the
 * library card's ⋯ menu action (`Library.tsx`), condensed to a single
 * button since there's no room here for a whole menu: not queued at all
 * ("Generate this book"), queued behind others ("Generate next (#N in
 * queue)" -- bumps it to the front, same as the library card's "Generate
 * next"), or the front of the queue ("Stop generating"). Deliberately no
 * separate "remove from queue" action here -- the library card's menu
 * covers that; this is the fast path for the book already open. */
function GenerationButton({
  item,
  onGenerate,
  onGenerateNext,
  onStop,
}: {
  item: GenerationItem | undefined;
  onGenerate: () => void;
  onGenerateNext: () => void;
  onStop: () => void;
}) {
  const state = generationButtonState(item);
  const onClick = state.kind === "generate" ? onGenerate : state.kind === "stop" ? onStop : onGenerateNext;
  return (
    <button
      type="button"
      className={`reader-generate-button${state.kind === "stop" ? " reader-generate-button-active" : ""}`}
      onClick={onClick}
    >
      {state.label}
    </button>
  );
}

/** Compact synthesis-coverage strip at the top of the chapter sidebar --
 * see `synthesisStripLabel` for when it renders nothing. The generate
 * button sits beside its label rather than replacing it, so "how much is
 * done" and "what happens if I click this" are both visible at once. */
function SynthesisStrip({
  progress,
  engines,
  generationItem,
  onGenerate,
  onGenerateNext,
  onStopGenerating,
}: {
  progress: SynthesisProgress | undefined;
  engines: Engine[];
  generationItem: GenerationItem | undefined;
  onGenerate: () => void;
  onGenerateNext: () => void;
  onStopGenerating: () => void;
}) {
  const label = synthesisStripLabel(progress, engines);
  if (!label || !progress) return null;
  const pct = Math.min(Math.round(progress.fraction * 100), 100);
  return (
    <div className="reader-synthesis-strip">
      <div className="reader-synthesis-strip-row">
        <div className="reader-synthesis-strip-label">{label}</div>
        {/* Nothing left to generate once it's fully covered -- same "hide
            once 100%" rule the library card's own generate action follows. */}
        {progress.fraction < 1 && (
          <GenerationButton
            item={generationItem}
            onGenerate={onGenerate}
            onGenerateNext={onGenerateNext}
            onStop={onStopGenerating}
          />
        )}
      </div>
      <div className="reader-synthesis-strip-track">
        <div className="reader-synthesis-strip-fill" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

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
      {chapters.map((ch) => {
        const status = chapterSynthesisStatus(chapterProgress[ch.id]);
        return (
          <button
            key={ch.id}
            className={`chapter-nav-item${ch.id === activeChapterId ? " active" : ""}`}
            onClick={() => player.browseChapter(ch.id)}
          >
            <span className="chapter-nav-item-title">{ch.title}</span>
            {status === "done" && (
              <span
                className="chapter-nav-badge chapter-nav-badge-done"
                title="Fully generated"
                aria-label="Fully generated"
              >
                ✓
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
  const engines = useReaderStore((s) => s.engines);
  const refreshSynthesisProgress = useReaderStore((s) => s.refreshSynthesisProgress);
  const generation = useReaderStore((s) => s.generation);
  const enqueueGeneration = useReaderStore((s) => s.enqueueGeneration);
  const dequeueGeneration = useReaderStore((s) => s.dequeueGeneration);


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
          <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column" }}>
            <div className="reader-empty">No readable text in this document</div>
            <PlayerBar />
          </div>
        </div>
      </PlayerProvider>
    );
  }

  const chapterId = currentChapterId ?? text.chapters[0]?.id;
  const generationItem = generation?.items.find((i) => i.doc_id === currentDoc.id);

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
          <SynthesisStrip
            progress={synthesisProgress}
            engines={engines}
            generationItem={generationItem}
            onGenerate={() => void enqueueGeneration(currentDoc.id)}
            onGenerateNext={() => void enqueueGeneration(currentDoc.id, 0)}
            onStopGenerating={() => void dequeueGeneration(currentDoc.id)}
          />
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
        <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column" }}>
          {currentDoc.ephemeral && <ListenOnlyBanner />}
          <div className="reader-column-wrap">
            {chapterId && <TextView text={text} chapterId={chapterId} docId={docId ?? undefined} />}
          </div>
          <PlayerBar />
        </div>
      </div>
      <KeyboardShortcuts />
    </PlayerProvider>
  );
}
