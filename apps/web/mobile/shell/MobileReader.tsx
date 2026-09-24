/**
 * Phone reader: composes `PlayerProvider` + `TextView` + a compact,
 * phone-width player directly -- bypassing `src/components/Reader.tsx`
 * itself (desktop-coupled: chapter column + `PanelDivider` hardcoded in
 * its JSX -- see the M7 plan's "must respect" #3), while reusing every
 * piece of *logic* it would otherwise duplicate: `usePlayer()` for all
 * transport, `TextView` unmodified for text/highlighting/tap-to-seek,
 * and several of `Reader.tsx`'s own exported pure helpers
 * (`extractionStageLabel`, `synthesisStripLabel`) plus `store/reader.ts`'s
 * `chapterSynthesisStatus`/`chapterSynthesisPercent`.
 *
 * Two couplings from the plan that are load-bearing here:
 *  - the scroll container wrapping `TextView` MUST carry the class
 *    `.reader-column-wrap` (`TextView.tsx:54` locates it by that class
 *    alone for playback auto-follow) -- see the div below.
 *  - `PlayerProvider` is mounted here and ONLY here for this shell;
 *    `MobileApp` never renders this component at the same time as
 *    anything else that could mount a second one.
 *
 * SSE: owns the `chunk.ready` subscription (debounced, same window as
 * `Reader.tsx`'s own private constant, duplicated below since it isn't
 * exported) -- the third of the plan's three subscriptions; `MobileApp`
 * owns the other two (`engine.status`, `extract.*`).
 */

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  chapterSynthesisPercent,
  chapterSynthesisStatus,
  useReaderStore,
} from "../../src/store/reader";
import { useAudioStore, type PlaybackState } from "../../src/store/audio";
import { docEventsUrl, subscribeToEvents } from "../../src/api/sse";
import type { ChapterSynthesisProgress, ChunkReadyEvent, Engine, SynthesisProgress } from "../../src/api/types";
import { TextView } from "../../src/components/TextView";
import { EngineVoicePicker } from "../../src/components/EngineVoicePicker";
import { computeClock } from "../../src/components/PlayerBar";
import { extractionStageLabel, synthesisStripLabel } from "../../src/components/Reader";
import { PlayerProvider, usePlayer } from "../../src/player/PlayerContext";
import { SPEED_MIN, SPEED_MAX, SPEED_STEP } from "../../src/player/constants";
import { useEscapeToClose } from "../../src/lib/useEscapeToClose";
import {
  IconNextChapter,
  IconPause,
  IconPlay,
  IconPrevChapter,
  IconVolume,
  IconVolumeMuted,
} from "../../src/components/icons";

/** Mirrors `Reader.tsx`'s own (unexported) `SYNTHESIS_REFRESH_DEBOUNCE_MS`
 * -- a fast run of `chunk.ready` events shouldn't fire one coverage
 * refetch per chunk. */
const SYNTHESIS_REFRESH_DEBOUNCE_MS = 2000;

/** Mirrors `PlayerBar`'s own (unexported) `STATE_LABEL`/`formatClock`/
 * `speedOptions` -- small pure helpers, not worth threading an export
 * through a file the plan explicitly says to bypass rather than modify. */
const STATE_LABEL: Record<PlaybackState, string> = {
  idle: "Not started",
  loading: "Loading…",
  ready: "Ready",
  playing: "Playing",
  paused: "Paused",
  buffering: "Buffering…",
  seeking: "Seeking…",
  ended: "Finished",
};

function formatClock(totalSeconds: number): string {
  if (!Number.isFinite(totalSeconds) || totalSeconds < 0) return "--:--";
  const total = Math.floor(totalSeconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}:${m.toString().padStart(2, "0")}:${s.toString().padStart(2, "0")}`;
  return `${m}:${s.toString().padStart(2, "0")}`;
}

function speedOptions(): number[] {
  const out: number[] = [];
  for (let s = SPEED_MIN; s <= SPEED_MAX + 1e-9; s += SPEED_STEP) out.push(Math.round(s * 10) / 10);
  return out;
}

function MobileReaderHeader({
  title,
  subtitle,
  onClose,
  onOpenChapters,
}: {
  title: string;
  subtitle?: string;
  onClose: () => void;
  onOpenChapters?: () => void;
}) {
  return (
    <div className="mobile-reader-header">
      <button type="button" className="mobile-icon-button" aria-label="Back to library" onClick={onClose}>
        &#8249;
      </button>
      <div className="mobile-reader-header-titles">
        <span className="mobile-reader-header-book">{title}</span>
        {subtitle && <span className="mobile-reader-header-chapter">{subtitle}</span>}
      </div>
      {onOpenChapters ? (
        <button type="button" className="mobile-icon-button" aria-label="Chapters" onClick={onOpenChapters}>
          &#9776;
        </button>
      ) : (
        <span className="mobile-icon-button-spacer" aria-hidden="true" />
      )}
    </div>
  );
}

/** Thin coverage bar under the header -- the mobile equivalent of
 * `Reader.tsx`'s `SynthesisStrip`, minus the text label (no room for it
 * at phone width); the label still goes on `title` for anyone who long-
 * presses/inspects it. */
function SynthesisStripCompact({
  progress,
  engines,
}: {
  progress: SynthesisProgress | undefined;
  engines: Engine[];
}) {
  const label = synthesisStripLabel(progress, engines);
  if (!label || !progress) return null;
  const pct = Math.min(Math.round(progress.fraction * 100), 100);
  return (
    <div className="mobile-reader-synthesis-strip" title={label}>
      <div className="mobile-reader-synthesis-strip-fill" style={{ width: `${pct}%` }} />
    </div>
  );
}

/** Chapter navigation -- a modal sheet (reuses the app's existing
 * `.modal-overlay`/`.modal` primitives, the same ones `EngineVoicePicker`
 * itself renders into) rather than `Reader.tsx`'s permanent sidebar
 * column, which has nowhere to live at phone width. */
function MobileChapterSheet({
  chapters,
  activeChapterId,
  chapterProgress,
  onClose,
}: {
  chapters: Array<{ id: string; title: string }>;
  activeChapterId: string | undefined;
  chapterProgress: Record<string, ChapterSynthesisProgress>;
  onClose: () => void;
}) {
  const player = usePlayer();
  useEscapeToClose(onClose);
  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal mobile-chapter-sheet" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2>Chapters</h2>
          <button type="button" className="modal-close" aria-label="Close" onClick={onClose}>
            &times;
          </button>
        </div>
        <nav className="mobile-chapter-sheet-list" aria-label="Chapters">
          {chapters.map((ch) => {
            const status = chapterSynthesisStatus(chapterProgress[ch.id]);
            return (
              <button
                key={ch.id}
                type="button"
                className={`mobile-chapter-sheet-item${ch.id === activeChapterId ? " active" : ""}`}
                onClick={() => {
                  player.browseChapter(ch.id);
                  onClose();
                }}
              >
                <span className="mobile-chapter-sheet-item-title">{ch.title}</span>
                {status === "done" && (
                  <span className="mobile-chapter-sheet-badge done" title="Fully generated" aria-label="Fully generated">
                    ✓
                  </span>
                )}
                {status === "partial" && (
                  <span className="mobile-chapter-sheet-badge partial">
                    {chapterSynthesisPercent(chapterProgress[ch.id])}%
                  </span>
                )}
              </button>
            );
          })}
        </nav>
      </div>
    </div>
  );
}

/** Compact transport bar -- reuses `usePlayer()` for every control
 * (never reimplements playback) and `computeClock` (imported straight
 * from `PlayerBar.tsx`, which already exports it as a pure helper) for
 * the elapsed/total clock, but lays the ~9 desktop `PlayerBar` controls
 * out across three narrow rows instead of one wide one, and drops the
 * skip-toggle checkboxes and Export button entirely (available on
 * desktop; not worth the space here). */
function MobileCompactPlayer({ onOpenVoicePicker }: { onOpenVoicePicker: () => void }) {
  const player = usePlayer();
  const doc = useReaderStore((s) => s.currentDoc);
  const text = useReaderStore((s) => s.text);
  const chunks = useReaderStore((s) => s.chunks);
  const currentChapterId = useReaderStore((s) => s.currentChapterId);

  const playbackState = useAudioStore((s) => s.playbackState);
  const currentChunkId = useAudioStore((s) => s.currentChunkId);
  const positionOffsetS = useAudioStore((s) => s.positionOffsetS);
  const chunkDurationsS = useAudioStore((s) => s.chunkDurationsS);
  const readiness = useAudioStore((s) => s.readiness);
  const failedReason = useAudioStore((s) => s.failedReason);
  const volume = useAudioStore((s) => s.volume);
  const setStoreVolume = useAudioStore((s) => s.setVolume);

  const lastNonZeroVolumeRef = useRef(volume > 0 ? volume : 1);
  useEffect(() => {
    if (volume > 0) lastNonZeroVolumeRef.current = volume;
  }, [volume]);

  // Same split PlayerBar.tsx uses: `useAudioStore`'s volume slice is the
  // UI source of truth (the mute button below writes it), applied to the
  // running MediaElementEngine's <audio> element via `player.setVolume`
  // on every change.
  useEffect(() => {
    player.setVolume(volume);
  }, [player, volume]);

  function toggleMute(): void {
    if (volume > 0) {
      lastNonZeroVolumeRef.current = volume;
      setStoreVolume(0);
    } else {
      setStoreVolume(lastNonZeroVolumeRef.current || 1);
    }
  }

  const hasNoReadableText = doc?.status === "ready" && !!text && chunks.length === 0;

  if (!doc || hasNoReadableText || !player.isReady) {
    return (
      <div className="mobile-player mobile-player-loading">
        <button type="button" className="mobile-player-toggle" disabled aria-label="Play">
          <IconPlay />
        </button>
        <span className="mobile-player-loading-text">
          {!doc
            ? "Loading…"
            : hasNoReadableText
              ? "No readable text in this document"
              : doc.status === "extracting"
                ? "Extracting…"
                : "Loading…"}
        </span>
      </div>
    );
  }

  const currentChapter = text?.chapters.find((c) => c.id === currentChapterId) ?? text?.chapters[0];
  const currentChunkIndex = currentChunkId ? chunks.findIndex((c) => c.id === currentChunkId) : -1;

  const { elapsedEstimateS, totalEstimateS, hasUnknownDurations } = computeClock(
    doc.total_words ?? 0,
    doc.speed,
    currentChunkIndex,
    chunks.length,
    positionOffsetS,
    chunkDurationsS ?? undefined,
  );

  const isPlaying = playbackState === "playing";
  const progressPct = totalEstimateS > 0 ? Math.min(100, (elapsedEstimateS / totalEstimateS) * 100) : 0;

  const currentChunkFailed = !!(currentChunkId && readiness[currentChunkId] === "failed");
  const currentChunkError = currentChunkId ? failedReason[currentChunkId] : undefined;

  let stateNode: ReactNode = STATE_LABEL[playbackState];
  if (playbackState === "idle" && doc.position_sentence_id) {
    stateNode = "Ready to resume";
  }
  if (currentChunkFailed) {
    stateNode = (
      <>
        Failed —{" "}
        <button type="button" className="mobile-player-retry" onClick={() => player.retryFailed()} title={currentChunkError}>
          Retry
        </button>
      </>
    );
  }

  return (
    <div className="mobile-player">
      <div className="mobile-player-progress-row">
        <span className="mobile-player-time">{formatClock(elapsedEstimateS)}</span>
        <div className="mobile-player-progress-track">
          <div className="mobile-player-progress-fill" style={{ width: `${progressPct}%` }} />
        </div>
        <span className="mobile-player-time">
          {hasUnknownDurations ? "≈" : ""}
          {formatClock(totalEstimateS)}
        </span>
      </div>

      <div className="mobile-player-transport-row">
        <button
          type="button"
          className="mobile-player-mute"
          aria-label={volume === 0 ? "Unmute" : "Mute"}
          onClick={toggleMute}
        >
          {volume === 0 ? <IconVolumeMuted /> : <IconVolume />}
        </button>
        <button
          type="button"
          aria-label="Previous chapter"
          className="mobile-player-chapter-step"
          onClick={() => player.prevChapter()}
        >
          <IconPrevChapter />
        </button>
        <button
          type="button"
          aria-label={isPlaying ? "Pause" : "Play"}
          className="mobile-player-toggle"
          onClick={() => player.toggle()}
        >
          {isPlaying ? <IconPause /> : <IconPlay />}
        </button>
        <button
          type="button"
          aria-label="Next chapter"
          className="mobile-player-chapter-step"
          onClick={() => player.nextChapter()}
        >
          <IconNextChapter />
        </button>
        <button
          type="button"
          className="mobile-player-voice"
          aria-label="Choose engine and voice"
          onClick={onOpenVoicePicker}
        >
          🎙
        </button>
      </div>

      <div className="mobile-player-status-row">
        <span className="mobile-player-chapter-title">{currentChapter?.title ?? doc.title}</span>
        <span className="mobile-player-state">{stateNode}</span>
        <select
          className="mobile-player-speed"
          aria-label="Playback speed"
          value={doc.speed}
          onChange={(e) => void player.setSpeed(Number(e.target.value))}
        >
          {speedOptions().map((s) => (
            <option key={s} value={s}>
              {s.toFixed(1)}×
            </option>
          ))}
        </select>
      </div>
    </div>
  );
}

/** What to say when a document simply is not available on this device.
 * Offline, an undownloaded book's `/text` and `/chunks` are answered by
 * the service worker with a synthesized 404, so this is the single most
 * likely reason a load failed on a phone -- say that plainly instead of
 * echoing a raw fetch error at someone standing in an aisle. */
function offlineUnavailableMessage(error: string | null): string {
  if (typeof navigator !== "undefined" && navigator.onLine === false) {
    return "You're offline and this book hasn't been downloaded. Connect to the internet, or download it for offline use first.";
  }
  return error ? `Could not open this book: ${error}` : "Could not open this book.";
}

export function MobileReader({ onClose }: { onClose: () => void }) {
  const currentDoc = useReaderStore((s) => s.currentDoc);
  const text = useReaderStore((s) => s.text);
  const chunks = useReaderStore((s) => s.chunks);
  const docLoading = useReaderStore((s) => s.docLoading);
  // `openDocument` sets this and clears `docLoading` when /text or /chunks
  // fail -- which, with the service worker controlling and the radio off,
  // is exactly what an undownloaded book does. Without checking it the
  // reader sits on "Loading..." forever (observed offline in a real
  // browser); a failed load must not be rendered as a pending one.
  const loadError = useReaderStore((s) => s.error);
  const extraction = useReaderStore((s) => s.extraction);
  const currentChapterId = useReaderStore((s) => s.currentChapterId);
  const engines = useReaderStore((s) => s.engines);
  const refreshSynthesisProgress = useReaderStore((s) => s.refreshSynthesisProgress);

  const [chapterSheetOpen, setChapterSheetOpen] = useState(false);
  const [voicePickerOpen, setVoicePickerOpen] = useState(false);

  const docId = currentDoc?.id ?? null;
  const synthesisProgress = useReaderStore((s) => (docId ? s.synthesisProgress[docId] : undefined));

  // Refresh synthesis coverage whenever a different document opens --
  // mirrors Reader.tsx:180-183 ("on open" half of the refresh contract).
  useEffect(() => {
    if (!docId) return;
    void refreshSynthesisProgress(docId);
  }, [docId, refreshSynthesisProgress]);

  // SSE #3 (of the plan's three): debounced chunk.ready -> refresh
  // coverage -- mirrors Reader.tsx:190-205 exactly. `MobileApp` owns the
  // other two (engine.status, extract.*).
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
    return (
      <div className="mobile-reader">
        <MobileReaderHeader title={docLoading ? "Loading…" : "Unavailable"} onClose={onClose} />
        <div className={docLoading ? "reader-empty" : "reader-error"}>
          {docLoading ? "Loading…" : offlineUnavailableMessage(loadError)}
        </div>
      </div>
    );
  }

  if (currentDoc.status === "failed") {
    return (
      <div className="mobile-reader">
        <MobileReaderHeader title={currentDoc.title} onClose={onClose} />
        <div className="reader-error">Extraction failed: {currentDoc.error ?? "unknown error"}</div>
      </div>
    );
  }

  if (currentDoc.status !== "ready" || !text) {
    return (
      <div className="mobile-reader">
        <MobileReaderHeader title={currentDoc.title} onClose={onClose} />
        <div className={!docLoading && loadError ? "reader-error" : "reader-empty"}>
          <div>
            {docLoading
              ? "Loading…"
              : loadError
                ? offlineUnavailableMessage(loadError)
                : "Extracting…"}
          </div>
          {extraction && <div className="extraction-banner">{extractionStageLabel(extraction)}</div>}
        </div>
      </div>
    );
  }

  // A blank/image-only document -- mirrors Reader.tsx:237-248's own guard
  // (chunks.length === 0), same reasoning: no chapters/chunks to render,
  // but the player still needs to mount so its "nothing to play" state
  // shows instead of the bar just never appearing.
  if (chunks.length === 0) {
    return (
      <PlayerProvider>
        <div className="mobile-reader">
          <MobileReaderHeader title={currentDoc.title} onClose={onClose} />
          <div className="reader-empty">No readable text in this document</div>
          <MobileCompactPlayer onOpenVoicePicker={() => setVoicePickerOpen(true)} />
        </div>
        {voicePickerOpen && <EngineVoicePicker onClose={() => setVoicePickerOpen(false)} />}
      </PlayerProvider>
    );
  }

  const chapterId = currentChapterId ?? text.chapters[0]?.id;
  const currentChapter = text.chapters.find((c) => c.id === chapterId);

  return (
    <PlayerProvider>
      <div className="mobile-reader">
        <MobileReaderHeader
          title={currentDoc.title}
          subtitle={currentChapter?.title}
          onClose={onClose}
          onOpenChapters={() => setChapterSheetOpen(true)}
        />
        <SynthesisStripCompact progress={synthesisProgress} engines={engines} />
        {/* MUST carry `.reader-column-wrap` -- TextView.tsx:54 finds its
            scroll container by that class alone (auto-follow silently
            no-ops otherwise). Do not rename; see this file's header
            comment and the M7 plan's "must respect" #1. */}
        <div className="reader-column-wrap mobile-reader-scroll">
          {chapterId && <TextView text={text} chapterId={chapterId} docId={docId ?? undefined} />}
        </div>
        <MobileCompactPlayer onOpenVoicePicker={() => setVoicePickerOpen(true)} />
      </div>
      {chapterSheetOpen && (
        <MobileChapterSheet
          chapters={text.chapters}
          activeChapterId={chapterId}
          chapterProgress={chapterProgress}
          onClose={() => setChapterSheetOpen(false)}
        />
      )}
      {voicePickerOpen && <EngineVoicePicker onClose={() => setVoicePickerOpen(false)} />}
    </PlayerProvider>
  );
}
