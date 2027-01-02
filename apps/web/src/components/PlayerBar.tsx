import { memo, useEffect, useMemo, useRef, useState } from "react";
import { useAsyncAction } from "../lib/useAsyncAction";
import { useReaderStore } from "../store/reader";
import { isVoiceComing, setupPercent, useSetupStore } from "../store/setup";
import { useAudioStore } from "../store/audio";
import { usePlayer } from "../player/PlayerContext";
import { classifyStall } from "../player/stallDiagnosis";
import { isActivePlaybackState, nextPlayableChunkId } from "../player/playerRuntime";
import type { PlayerApi } from "../player/PlayerContext";
import { skipBackS, skipForwardS } from "../player/skipIntervals";
import { SpeedControl } from "./SpeedControl";
import { PaceChoice } from "./PaceChoice";
import { useLearningStore } from "../store/learning";
import { SleepTimerControl } from "./SleepTimerControl";
import { ExportDialog } from "./ExportDialog";
import { BookmarkButton } from "./BookmarkButton";
import { EngineVoicePicker, VOICE_PANEL_ID } from "./EngineVoicePicker";
import { availabilityReason, shortReason } from "./engineAvailability";
import { languageMismatch, languageName, sameLanguage } from "../lib/language";
import { useModelsStore, visibleEngines } from "../store/models";
import {
  ChevronLeftGlyph,
  ExportGlyph,
  MoreGlyph,
  NextChapterGlyph,
  PauseGlyph,
  PlayGlyph,
  PrevChapterGlyph,
  RecenterGlyph,
  SentenceBackGlyph,
  SentenceForwardGlyph,
  TurtleGlyph,
  SkipBackGlyph,
  SkipForwardGlyph,
  SlidersGlyph,
  Spinner,
  VoiceGlyph,
} from "../ui/icons";
import { SeekBar, chunkIndexAtFraction } from "./SeekBar";
import { formatClock } from "../lib/format";
import { VolumeControl } from "./VolumeControl";
import { DevicesButton } from "./DevicesButton";
import { activeDevice, isStale, phoneName, useConnectStore } from "../connect/connectStore";
import { phoneBridge } from "../lib/desktop";
import { useShellActions } from "../shellActions";
import {
  Button,
  Checkbox,
  Cover,
  IconButton,
  Menu,
  MenuItem,
  Popover,
  RowButton,
  Slider,
  TextButton,
  useDropdown,
} from "../ui";
import "../player.css";
import { CoverThumb } from "./CoverThumb";
import { docCoverUrl, postPhoneCommand } from "../api/client";
import { aheadSeconds, chunkRunsToFractions, indicesToRuns } from "./bufferLayers";
import type { PlaybackState } from "../store/audio";
import type { Chunk, DocumentSettingsUpdate, GenerationItem, SynthesisProgress } from "../api/types";
import { isAvailable } from "../lib/voiceModels";
import { RECORDING } from "../lib/recording";
import { useRecording, voiceNames } from "../store/recordings";

/** How long `buffering` has to persist before the bar names the reason
 * instead of the generic label — the doc's active engine reporting
 * `unreachable`/`error`, or a stall on audio that's already ready — long
 * enough that a normal first-chunk synth (a few seconds) never shows it. */
const LONG_BUFFERING_MS = 20_000;

type SkipField =
  | "skip_captions"
  | "skip_footnotes"
  | "skip_tables"
  | "skip_front_matter"
  | "skip_references";

const SKIP_TOGGLES: Array<{ field: SkipField; label: string }> = [
  { field: "skip_captions", label: "Captions" },
  { field: "skip_footnotes", label: "Footnotes" },
  { field: "skip_tables", label: "Tables" },
  // Copyright page / bylines-affiliations / dedication ("metadata" blocks)
  // -- see `player/textIndex.ts`'s `isBlockSkipped`. Defaults on, like
  // references and unlike the other three toggles.
  { field: "skip_front_matter", label: "Front matter" },
  { field: "skip_references", label: "References" },
];

/** Same cadence as the Queue's own poll. */
const GENERATION_POLL_MS = 3000;

/** "Preparing · 3 of 12 chapters" from per-chapter coverage when the
 * server has reported it, else the queue item's own percentage. Only real
 * numbers: nothing is shown until one of the two exists. */
export function makingAudioLabel(item: GenerationItem, progress: SynthesisProgress | undefined): string {
  const chapters = progress?.per_chapter.filter((c) => c.total > 0) ?? [];
  if (chapters.length > 0) {
    const done = chapters.filter((c) => c.ready >= c.total).length;
    return `Preparing \u00b7 ${done} of ${chapters.length} chapters`;
  }
  return `Preparing \u00b7 ${Math.round(item.fraction * 100)}%`;
}

const NO_TEXT_LABEL = "No readable text in this document";

/** "buffering" while the current chunk's audio is already synthesized --
 * the player is loading it, not waiting on the engine. After
 * LONG_BUFFERING_MS it's a stall, not a load. */
const BUFFERING_READY_LABEL = "Buffering…";
const BUFFERING_STALLED_LABEL = "Stalled — audio is ready but playback hasn't resumed";
const BUFFERING_WAITING_LABEL = "Waiting for audio to be made…";

const STATE_LABEL: Record<PlaybackState, string> = {
  idle: "Not started",
  loading: "Loading…",
  ready: "Ready",
  playing: "Playing",
  paused: "Paused",
  buffering: "Buffering — synthesizing…",
  seeking: "Seeking…",
  ended: "Finished",
};

export { chunkIndexAtFraction };

export { computeClock, unknownChunkEstimateS, type ClockEstimate } from "../player/clock";
import { computeClock } from "../player/clock";

/** Narrowing guard kept from before `setVolume` joined `PlayerApi`; it is
 * now always present, so this is a defensive runtime check only. */
interface PlayerApiWithVolume extends PlayerApi {
  setVolume: (v: number) => void;
}

function hasVolumeApi(player: PlayerApi): player is PlayerApiWithVolume {
  return "setVolume" in player && typeof (player as PlayerApiWithVolume).setVolume === "function";
}

/** The single "More playback options" popover: voice (only while the bar is
 * too narrow for its own voice button, see player.css), playback settings
 * (skip toggles, a sub-view), scroll-to-sentence and export.
 * Closes on outside click or Escape; Escape in the sub-view goes back to
 * the menu first. */
function MoreMenu({
  doc,
  readAloud,
  pendingSkip,
  onToggleSkip,
  skipError,
  voiceLabel,
  showRecenter,
  onRecenter,
  onVoice,
  onExport,
}: {
  doc: { [K in SkipField]: boolean };
  /** Read by a person: what they read is heard, whatever it is. */
  readAloud: boolean;
  pendingSkip: Partial<Record<SkipField, boolean>>;
  onToggleSkip: (field: SkipField, value: boolean) => void;
  skipError?: string | null;
  voiceLabel: string;
  showRecenter: boolean;
  onRecenter: () => void;
  onVoice: () => void;
  onExport: () => void;
}) {
  const [view, setView] = useState<"menu" | "settings">("menu");
  const menu = useDropdown<HTMLDivElement>({ onOpenChange: (open) => !open && setView("menu") });
  const { open } = menu;

  function pick(fn: () => void): void {
    menu.close();
    fn();
  }

  return (
    <div className="player-bar-more" ref={menu.wrapRef}>
      <IconButton
        variant="quiet"
        ref={menu.triggerRef}
        className="player-bar-icon"
        active={open}
        label="More playback options"
        title="More playback options"
        {...menu.triggerProps}
      >
        <MoreGlyph />
      </IconButton>
      {open && view === "menu" && (
        <Menu className="player-bar-popover" label="More playback options" onClose={menu.close}>
          <MenuItem
            className="player-bar-menu-voice"
            icon={<VoiceGlyph />}
            trailing={<span className="player-bar-menu-hint" title={voiceLabel}>{voiceLabel}</span>}
            onSelect={() => pick(onVoice)}
          >
            Voice
          </MenuItem>
          {!readAloud && (
            <MenuItem icon={<SlidersGlyph />} onSelect={() => setView("settings")}>
              Playback settings
            </MenuItem>
          )}
          {showRecenter && (
            <MenuItem icon={<RecenterGlyph />} onSelect={() => pick(onRecenter)}>
              Scroll to current sentence
            </MenuItem>
          )}
          <MenuItem icon={<ExportGlyph />} onSelect={() => pick(onExport)}>
            Export audiobook
          </MenuItem>
        </Menu>
      )}
      {open && view === "settings" && (
        <Popover
          className="player-bar-popover player-bar-popover-settings"
          label="Playback settings"
          onClose={() => setView("menu")}
        >
          <MenuItem role="button" className="player-bar-menu-back" icon={<ChevronLeftGlyph />} onSelect={() => setView("menu")}>
            Playback settings
          </MenuItem>
          <fieldset className="player-bar-skip">
            <legend>Skip while reading</legend>
            {SKIP_TOGGLES.map(({ field, label }) => (
              <label key={field} className="player-bar-skip-toggle">
                <Checkbox
                  checked={field in pendingSkip ? !!pendingSkip[field] : doc[field]}
                  onChange={(on) => onToggleSkip(field, on)}
                />
                {label}
              </label>
            ))}
          </fieldset>
          {skipError && <div className="player-bar-skip-error">{skipError}</div>}
        </Popover>
      )}
    </div>
  );
}

/** Poll interval for the "in memory" layer -- the engine has no change
 * notification, and 2 Hz is plenty for a coarse buffer indicator. */
const BUFFER_POLL_MS = 500;

/** YouTube-style buffer layers drawn behind the scrubber's played fill:
 * "generated" (server has audio: the chunk has a known duration for the
 * current engine/voice) and "in memory" (chunk appended to the media
 * element, playable right now). Its own component so the 2 Hz poll
 * re-renders only this, never the whole bar. */
const BufferLayers = memo(function BufferLayers({
  chunks,
  durations,
  isBlockSkipped,
  skipSignature,
  getBufferedChunkIds,
  currentChunkIndex,
  offsetS,
}: {
  chunks: Chunk[];
  durations: (number | null)[] | null;
  isBlockSkipped: (blockId: string) => boolean;
  /** Changes whenever the skip toggles do (isBlockSkipped itself is a new
   * function every render, so it can't be a memo dependency). */
  skipSignature: string;
  getBufferedChunkIds: (() => string[]) | undefined;
  currentChunkIndex: number;
  offsetS: number;
}) {
  const [bufferedKey, setBufferedKey] = useState("");
  useEffect(() => {
    if (!getBufferedChunkIds) return;
    const tick = () => {
      const key = getBufferedChunkIds().join("|");
      setBufferedKey((prev) => (prev === key ? prev : key));
    };
    tick();
    const t = window.setInterval(tick, BUFFER_POLL_MS);
    return () => window.clearInterval(t);
  }, [getBufferedChunkIds]);

  const n = chunks.length;
  const isSkippedRef = useRef(isBlockSkipped);
  isSkippedRef.current = isBlockSkipped;
  const skipped = useMemo(
    () => chunks.map((c) => isSkippedRef.current(c.block_id)),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [chunks, skipSignature],
  );
  const generatedRuns = useMemo(() => {
    const idx: number[] = [];
    durations?.forEach((d, i) => {
      if (d != null) idx.push(i);
    });
    return indicesToRuns(idx, n, skipped);
  }, [durations, n, skipped]);
  const memoryRuns = useMemo(() => {
    const ids = new Set(bufferedKey ? bufferedKey.split("|") : []);
    const idx: number[] = [];
    chunks.forEach((c, i) => {
      if (ids.has(c.id)) idx.push(i);
    });
    return indicesToRuns(idx, n, skipped);
  }, [bufferedKey, chunks, n, skipped]);

  const generated = useMemo(
    () => chunkRunsToFractions(generatedRuns, n, durations ?? undefined),
    [generatedRuns, n, durations],
  );
  const memory = useMemo(
    () => chunkRunsToFractions(memoryRuns, n, durations ?? undefined),
    [memoryRuns, n, durations],
  );

  const memAhead = aheadSeconds(memoryRuns, currentChunkIndex, durations ?? undefined, offsetS);
  const genAhead = aheadSeconds(generatedRuns, currentChunkIndex, durations ?? undefined, offsetS);
  const tip = `In memory: ${formatClock(memAhead)} ahead · Prepared: ${formatClock(genAhead)} ahead`;

  const seg = (cls: string) => ([a, b]: [number, number], i: number) => (
    <div
      key={`${cls}-${i}`}
      className={cls}
      style={{ left: `${a * 100}%`, width: `${Math.max(b - a, 0) * 100}%` }}
    />
  );
  return (
    <div className="player-bar-buffer" aria-hidden="true" title={tip} data-testid="buffer-layers">
      {generated.map(seg("player-bar-buffer-generated"))}
      {memory.map(seg("player-bar-buffer-memory"))}
    </div>
  );
});

export function PlayerBar({
  showRecenter = true,
  onOpenReader,
}: {
  showRecenter?: boolean;
  /** Library view only: makes the cover + title block a button that opens the reader. */
  onOpenReader?: () => void;
} = {}) {
  const player = usePlayer();
  const learning = useLearningStore((s) => s.language !== null && s.docId !== null);
  const recording = useRecording(useReaderStore((s) => s.currentDocId));
  const turtle = useLearningStore((s) => s.turtle?.how ?? null);
  const doc = useReaderStore((s) => s.currentDoc);
  const skipCredits = useReaderStore((s) => s.settings?.skip_credits ?? true);
  const skipBack = useReaderStore((s) => skipBackS(s.settings));
  const skipForward = useReaderStore((s) => skipForwardS(s.settings));
  const text = useReaderStore((s) => s.text);
  const extraction = useReaderStore((s) => s.extraction);
  const openError = useReaderStore((s) => s.openError);
  const openingDoc = useReaderStore((s) =>
    s.currentDocId ? (s.documents.find((d) => d.id === s.currentDocId) ?? null) : null,
  );
  const chunks = useReaderStore((s) => s.chunks);
  const currentChapterId = useReaderStore((s) => s.currentChapterId);
  const engines = useReaderStore((s) => s.engines);
  const models = useModelsStore((s) => s.models);
  const updateSettings = useReaderStore((s) => s.updateSettings);

  const playbackState = useAudioStore((s) => s.playbackState);
  const currentChunkId = useAudioStore((s) => s.currentChunkId);
  const positionOffsetS = useAudioStore((s) => s.positionOffsetS);
  const volume = useAudioStore((s) => s.volume);
  const setStoreVolume = useAudioStore((s) => s.setVolume);

  const [exportOpen, setExportOpen] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const voiceButtonRef = useRef<HTMLButtonElement>(null);
  const closePicker = () => {
    setPickerOpen(false);
    const button = voiceButtonRef.current;
    // On a narrow window the picker was opened from the "…" menu instead.
    const visible = !!button && getComputedStyle(button).display !== "none";
    (visible ? button : document.querySelector<HTMLElement>(".player-bar-more > button"))?.focus();
  };

  // Kotoba Connect: the devices button shows once a phone is (or was) around.
  const phoneReport = useConnectStore((s) => s.phone);
  const phoneRemote = useConnectStore((s) => s.remote);
  const phonePlayedAt = useConnectStore((s) => s.phonePlayedAt);
  const desktopPlayedAt = useConnectStore((s) => s.desktopPlayedAt);
  const phonePlaying = !!phoneReport && phoneReport.state.playing && !isStale(phoneReport, Date.now());
  const showDevices = phoneRemote.connected || !!phoneReport || phoneBridge() != null;

  // Apply the current volume to the player on mount and on every change —
  // see `hasVolumeApi`'s docstring for why this goes through a runtime
  // guard instead of a plain `player.setVolume(volume)` call.
  useEffect(() => {
    if (hasVolumeApi(player)) player.setVolume(volume);
  }, [player, volume]);


  // Optimistic overrides for the skip_* checkboxes: set the instant a
  // checkbox is clicked, cleared again once the PATCH settles (on success
  // `currentDoc` already reflects the new value by then; on failure it
  // still holds the old one, so clearing the override *is* the revert —
  // see `toggleSkip` below). Deliberately does NOT feed into any effect
  // dependency array elsewhere (PlayerContext's prefetcher-rebuild effect
  // keys only off engine/voice) — toggling these must never rebuild the
  // Prefetcher/MediaElementEngine or otherwise interrupt playback.
  const [pendingSkip, setPendingSkip] = useState<Partial<Record<SkipField, boolean>>>({});
  const { run: runSkip, error: skipError } = useAsyncAction();

  const readiness = useAudioStore((s) => s.readiness);
  const failedReason = useAudioStore((s) => s.failedReason);
  const chunkDurationsS = useAudioStore((s) => s.chunkDurationsS);
  const textPartial = useReaderStore((s) => s.textPartial);

  // "Preparing" line: same data the Queue shows -- the doc's entry
  // in the generation queue (or the playing-but-unqueued `playing_item`),
  // plus per-chapter synthesis coverage for the chapter count.
  const docId = doc?.id ?? null;
  const generation = useReaderStore((s) => s.generation);
  const synthesisProgress = useReaderStore((s) => (docId ? s.synthesisProgress[docId] : undefined));
  const refreshGeneration = useReaderStore((s) => s.refreshGeneration);
  const refreshSynthesisProgress = useReaderStore((s) => s.refreshSynthesisProgress);
  const shell = useShellActions();
  const genItem: GenerationItem | undefined = docId
    ? (generation?.items.find((i) => i.doc_id === docId) ??
      (generation?.playing_item?.doc_id === docId ? generation.playing_item : undefined))
    : undefined;
  const makingAudio = !!genItem && genItem.fraction < 1;
  const wantsPoll = !!docId && (makingAudio || playbackState === "playing" || playbackState === "buffering");
  useEffect(() => {
    if (!wantsPoll || !docId) return;
    const tick = () => {
      void refreshGeneration();
      void refreshSynthesisProgress(docId);
    };
    tick();
    const t = window.setInterval(tick, GENERATION_POLL_MS);
    return () => window.clearInterval(t);
  }, [wantsPoll, docId, refreshGeneration, refreshSynthesisProgress]);

  // Tracks how long `playbackState` has continuously been "buffering", so
  // the bar can name the reason (engine unreachable/erroring) once it's
  // been stuck a while instead of forever saying the generic "Buffering —
  // synthesizing…" (see LONG_BUFFERING_MS).
  const setup = useSetupStore((s) => s.status);
  const [bufferingSinceMs, setBufferingSinceMs] = useState<number | null>(null);
  useEffect(() => {
    if (playbackState !== "buffering") {
      setBufferingSinceMs(null);
      return;
    }
    setBufferingSinceMs((prev) => prev ?? Date.now());
  }, [playbackState]);

  const [longBuffering, setLongBuffering] = useState(false);
  useEffect(() => {
    if (bufferingSinceMs === null) {
      setLongBuffering(false);
      return;
    }
    const remaining = LONG_BUFFERING_MS - (Date.now() - bufferingSinceMs);
    if (remaining <= 0) {
      setLongBuffering(true);
      return;
    }
    const timer = window.setTimeout(() => setLongBuffering(true), remaining);
    return () => window.clearTimeout(timer);
  }, [bufferingSinceMs]);

  async function toggleSkip(field: SkipField, value: boolean): Promise<void> {
    setPendingSkip((p) => ({ ...p, [field]: value }));
    try {
      await runSkip(() => updateSettings({ [field]: value } as DocumentSettingsUpdate));
    } finally {
      setPendingSkip((p) => {
        const next = { ...p };
        delete next[field];
        return next;
      });
    }
  }

  // A document that finished extraction with zero chunks (e.g. a blank/
  // image-only PDF that produced no readable text) is `status === "ready"`
  // forever — it will never gain chunks, so `player.isReady` (which
  // requires `chunks.length > 0`) never becomes true either. Without this
  // check the generic "not ready yet" branch below keeps guessing this is
  // still "Loading…", hanging the bar forever instead of explaining there's
  // simply nothing to play.
  const hasNoReadableText = doc?.status === "ready" && !!text && chunks.length === 0;

  if (!doc || hasNoReadableText || !player.isReady) {
    // The book being opened: `currentDoc` is nulled while a document loads,
    // so fall back to its row in the documents list.
    const shown = doc ?? openingDoc;
    const failed = shown?.status === "failed";
    const extracting = !!shown && shown.status !== "ready" && !failed;
    const pct = extraction?.pct ?? shown?.extract_pct ?? null;
    const subText = hasNoReadableText
      ? NO_TEXT_LABEL
      : openError
        ? "Couldn\u2019t load"
        : failed
        ? "Extraction failed"
        : extracting && pct != null
          ? `Preparing text\u2026 ${Math.round(pct)}%`
          : extracting
            ? "Preparing text\u2026"
            : null;
    const busyTitle = shown?.title ?? "document";
    return (
      <div className="player-bar player-bar-placeholder" aria-busy={shown && !failed && !hasNoReadableText && !openError ? true : undefined}>
        <div className="player-bar-left">
          <div className="player-bar-now">
            {shown ? (
              <CoverThumb square size="lg" src={docCoverUrl(shown.id, shown.cover_version)} hasCover={shown.has_cover} />
            ) : (
              <Cover square size="lg" />
            )}
            <div className="player-bar-meta">
              <span className="player-bar-title" dir="auto" title={shown?.title}>
                {shown?.title ?? "Nothing playing"}
              </span>
              {subText ? (
                <span className="player-bar-sub" role="status">
                  {subText}
                </span>
              ) : shown ? (
                <>
                  <span className="skeleton skeleton-line player-bar-sub-skeleton" aria-hidden="true" />
                  <span className="visually-hidden" role="status">
                    {`Loading ${busyTitle}\u2026`}
                  </span>
                </>
              ) : null}
            </div>
          </div>
        </div>
        <div className="player-bar-center">
          <div className="player-bar-transport">
            <IconButton variant="quiet" className="player-bar-icon" disabled label="Previous chapter">
              <PrevChapterGlyph />
            </IconButton>
            <IconButton variant="quiet" className="player-bar-icon" disabled label="Back one sentence">
              <SentenceBackGlyph />
            </IconButton>
            <IconButton variant="quiet" className="player-bar-icon player-bar-skip-btn" disabled label={`Back ${skipBack} seconds`}>
              <SkipBackGlyph seconds={skipBack} />
            </IconButton>
            <IconButton variant="play" size="lg" className="player-bar-toggle" disabled label="Play">
              <PlayGlyph size={16} />
            </IconButton>
            <IconButton variant="quiet" className="player-bar-icon player-bar-skip-btn" disabled label={`Forward ${skipForward} seconds`}>
              <SkipForwardGlyph seconds={skipForward} />
            </IconButton>
            <IconButton variant="quiet" className="player-bar-icon" disabled label="Forward one sentence">
              <SentenceForwardGlyph />
            </IconButton>
            <IconButton variant="quiet" className="player-bar-icon" disabled label="Next chapter">
              <NextChapterGlyph />
            </IconButton>
          </div>
          <div className="player-bar-progress" aria-hidden="true">
            <span className="player-bar-time player-bar-time-elapsed">--:--</span>
            <Slider className="player-bar-scrub" label="Seek" value={0} min={0} max={1} disabled tabIndex={-1} onChange={() => {}} />
            <span className="player-bar-time player-bar-time-remaining">--:--</span>
          </div>
        </div>
        <div className="player-bar-actions player-bar-actions-disabled">
          <Button variant="quiet" className="player-bar-speed" aria-label="Playback speed" disabled>
            {"1.0\u00d7"}
          </Button>
          <IconButton variant="quiet" className="player-bar-icon" disabled label="More playback options">
            <MoreGlyph />
          </IconButton>
          <div inert>
            <VolumeControl volume={volume} onChange={() => {}} />
          </div>
        </div>
      </div>
    );
  }

  const currentChunkIndex = currentChunkId
    ? chunks.findIndex((c) => c.id === currentChunkId)
    : -1;

  // The chapter being read, not the one scrolled to (the text view scrolls
  // through the whole book).
  const voiceChapterId = currentChunkIndex >= 0 ? chunks[currentChunkIndex].chapter_id : currentChapterId;
  const currentChapter = text?.chapters.find((c) => c.id === voiceChapterId) ?? text?.chapters[0];

  // Calculate elapsed time using real chunk durations where available
  const { elapsedEstimateS, totalEstimateS, hasUnknownDurations } = computeClock(
    doc.total_words ?? 0,
    currentChunkIndex,
    chunks.length,
    positionOffsetS,
    chunkDurationsS ?? undefined,
  );

  const isPlaying = playbackState === "playing";
  const currentEngine = engines.find((e) => e.id === doc.engine_id);
  const names = voiceNames(doc, engines);
  const readAloud = doc.engine_id === RECORDING; // by a person

  // The chunk the engine is actually waiting on: if IT failed, "Buffering —
  // synthesizing…" is actively misleading (nothing is happening — see the
  // observed bug: an engine outage 410s the chunk, and the bar was stuck
  // saying "Buffering" forever with no error and no way to retry).
  const currentChunkFailed = !!(currentChunkId && readiness[currentChunkId] === "failed");
  const currentChunkError = currentChunkId ? failedReason[currentChunkId] : undefined;
  const currentChunkStatus = currentChunkId ? readiness[currentChunkId] : undefined;
  const currentChunkAudioReady = currentChunkStatus === "ready" || currentChunkStatus === "degraded";
  const engineUnreachable =
    !!currentEngine && (currentEngine.availability === "unreachable" || currentEngine.availability === "error");

  // The third line under the title: at most one of failed / notice /
  // making-audio, so each state reads differently at a glance.
  let notice: string | null = null;
  let noticeTitle: string | undefined;

  // The chunk at the playhead is the one just played, so it is nearly always
  // "ready" -- that says nothing about why playback is waiting. Classify by
  // the NEXT playable chunk (same logic as the stall watchdog).
  const stall =
    !currentChunkFailed && playbackState === "buffering" && longBuffering && currentChunkId
      ? classifyStall(
          currentChunkId,
          nextPlayableChunkId(currentChunkId),
          readiness,
          new Set(player.getBufferedChunkIds?.() ?? []),
        )
      : null;

  const cardLater = models.find((m) => m.id === doc.engine_id && m.unavailable === "card_later");
  const full = generation?.disk_full ?? null;
  const missingDrive = full?.away?.[doc.id];
  const diskFull = !full?.away || missingDrive ? full : null;
  if (diskFull && !currentChunkFailed && (playbackState === "buffering" || playbackState === "loading")) {
    // Nothing can be saved, so nothing new can play: say why rather than
    // "Waiting for audio to be made" forever (#243). Goes on by itself.
    notice = missingDrive ?? diskFull.message;
    noticeTitle = missingDrive
      ? `${missingDrive} Playback goes on by itself ${diskFull.kind === "full" ? "once there is room" : "after that"}.`
      : diskFull.kind === "not_writable"
        ? diskFull.message
        : "Playback goes on by itself once there is room";
  } else if (cardLater && !currentChunkFailed && !currentChunkAudioReady && (playbackState === "buffering" || playbackState === "loading")) {
    notice = `${cardLater.display_name} waits for your graphics card`;
    noticeTitle = "The card isn\u2019t ready to use yet. Another voice can read this book now.";
  } else if (isVoiceComing(setup) && !currentChunkFailed && !currentChunkAudioReady && (playbackState === "buffering" || playbackState === "loading")) {
    // After an install or an update (ADR 58).
    const pct = setupPercent(setup);
    notice = setup?.phase === "error" ? "The voice couldn\u2019t be downloaded yet" : `The voice is still downloading${pct == null ? "" : `, ${pct}%`}`;
    noticeTitle = "Playback starts by itself once it is there";
  } else if (stall && stall.kind !== "waiting") {
    // The server already has the audio the element needs, so nothing is
    // being synthesized for it -- the player is just loading it. Say so
    // plainly instead of blaming synthesis.
    notice = BUFFERING_STALLED_LABEL;
    noticeTitle = "This audio is already synthesized, but playback hasn't resumed";
  } else if (readAloud && recording && recording.status !== "ready" && ["buffering", "loading", "seeking"].includes(playbackState) && (stall || !currentChunkAudioReady)) {
    notice = recording.error ? "The audiobook couldn\u2019t be read further" : "Kotoba hasn\u2019t listened to this part yet\u2026";
    noticeTitle = recording.error ?? "Playback goes on by itself once this part has been heard";
  } else if (stall && !engineUnreachable) {
    // Generation is behind playback: honest wait, not a player fault.
    notice = BUFFERING_WAITING_LABEL;
    noticeTitle = "The next chunk hasn't been synthesized yet";
  } else if (textPartial && playbackState === "buffering" && currentChunkId && !nextPlayableChunkId(currentChunkId)) {
    notice = "Preparing the rest of the book\u2026";
    noticeTitle = "Playback goes on by itself when the next part is ready";
  } else if (
    !currentChunkFailed &&
    playbackState === "buffering" &&
    longBuffering &&
    engineUnreachable &&
    currentEngine
  ) {
    const reason = availabilityReason(currentEngine);
    noticeTitle = reason ?? undefined;
    notice = `Waiting for ${currentEngine.display_name}${reason ? ` \u2014 ${shortReason(reason, 80)}` : ""}`;
  }

  const isBusy = playbackState === "buffering" || playbackState === "loading" || playbackState === "seeking";
  const busyLabel =
    playbackState === "buffering" && currentChunkAudioReady ? BUFFERING_READY_LABEL : STATE_LABEL[playbackState];
  const voiceLabel = `${readAloud ? names.engine : (currentEngine?.display_name ?? cardLater?.display_name ?? "Choose engine")}${names.voice ? ` \u00b7 ${names.voice}` : ""}`;
  // Lowest priority: only shown when nothing more urgent is. With a voice
  // in the book's language: offer to switch. Without one (a Dutch book, no
  // Dutch voice): say plainly it isn't supported, so poor audio doesn't
  // look like a player fault -- there is nothing to switch to.
  // Only downloaded voice models can read it (ADR 0038); one that speaks
  // the language but isn't downloaded gets a pointer to Prepare instead.
  const mismatch = languageMismatch(doc, visibleEngines(engines, models));
  const modelForLanguage =
    mismatch && !mismatch.hasVoice
      ? models.find(
          (m) => !m.enabled && isAvailable(m) && m.languages.some((l) => sameLanguage(l, mismatch.docLanguage)),
        )
      : undefined;
  const hasStatus = currentChunkFailed || !!notice || (makingAudio && !!genItem) || !!mismatch;
  const chapterLine = currentChapter?.title && currentChapter.title !== doc.title ? currentChapter.title : null;

  return (
    <div className="player-bar" data-state={playbackState}>
      <div
        className={`player-bar-left${hasStatus ? " has-status" : ""}${chapterLine ? " has-sub" : ""}`}
      >
      {(() => {
        const nowContent = (
          <>
            <CoverThumb square size="lg" src={docCoverUrl(doc.id, doc.cover_version)} hasCover={doc.has_cover} />
            <div className="player-bar-meta">
              <span className="player-bar-title" dir="auto" title={doc.title}>
                {doc.title}
              </span>
              {chapterLine && (
                <span className="player-bar-sub" title={chapterLine} dir="auto">
                  {chapterLine}
                </span>
              )}
            </div>
          </>
        );
        return onOpenReader ? (
          <RowButton
            className="player-bar-now player-bar-now-button"
            aria-label="Open in reader"
            onClick={onOpenReader}
          >
            {nowContent}
          </RowButton>
        ) : (
          <div className="player-bar-now">{nowContent}</div>
        );
      })()}

      {/* Bookmarking is about what's being read, so it sits with the book
          (right after it), not among the playback controls. */}
      <BookmarkButton />

      {/* Status line: lives beside (not inside) the open-in-reader button so
          it can be a button of its own. Positioned under the meta by CSS. */}
      {currentChunkFailed ? (
        <div className="player-bar-status state-failed" role="status" title={currentChunkError ?? "Synthesis failed"}>
          <span>Synthesis failed</span>
          <Button variant="link" className="player-bar-retry" onClick={() => player.retryFailed()}>
            Retry
          </Button>
        </div>
      ) : notice ? (
        <div className="player-bar-status state-notice" role="status" title={noticeTitle}>
          <span>{notice}</span>
        </div>
      ) : makingAudio && genItem ? (
        <div className="player-bar-status state-making">
          {shell ? (
            <TextButton truncate muted className="player-bar-making" onClick={() => shell.openQueue()}>
              {makingAudioLabel(genItem, synthesisProgress)}
            </TextButton>
          ) : (
            <span>{makingAudioLabel(genItem, synthesisProgress)}</span>
          )}
        </div>
      ) : mismatch?.hasVoice ? (
        <div
          className="player-bar-status state-notice"
          role="status"
          title={`This book is in ${languageName(mismatch.docLanguage)}; the voice speaks ${mismatch.voiceLabel}`}
        >
          <span>Book is in {languageName(mismatch.docLanguage)}</span>
          <Button variant="link" className="player-bar-retry" onClick={() => setPickerOpen(true)}>
            Change voice
          </Button>
        </div>
      ) : mismatch ? (
        <div
          className="player-bar-status state-notice"
          role="status"
          title={`No voice speaks ${languageName(mismatch.docLanguage)} yet, so this book is read with ${mismatch.voiceLabel} pronunciation`}
        >
          <span>
            {modelForLanguage
              ? `${languageName(mismatch.docLanguage)}: prepare it with ${modelForLanguage.display_name}`
              : `${languageName(mismatch.docLanguage)} isn't supported yet`}
          </span>
        </div>
      ) : null}
      </div>

      <div className="player-bar-center">
        <div className="player-bar-transport">
          <IconButton
            variant="quiet"
            className="player-bar-icon"
            label="Previous chapter"
            title="Previous chapter"
            onClick={() => player.prevChapter()}
          >
            <PrevChapterGlyph />
          </IconButton>
          <IconButton
            variant="quiet"
            className="player-bar-icon"
            label="Back one sentence"
            title="Back one sentence"
            onClick={() => player.seekRelativeSentence(-1)}
          >
            <SentenceBackGlyph />
          </IconButton>
          <IconButton
            variant="quiet"
            className="player-bar-icon player-bar-skip-btn"
            label={`Back ${skipBack} seconds`}
            title={`Back ${skipBack} seconds (J)`}
            onClick={() => player.skip(-1)}
          >
            <SkipBackGlyph seconds={skipBack} />
          </IconButton>
          <IconButton
            variant="play"
            size="lg"
            label={isPlaying ? "Pause" : "Play"}
            aria-busy={isBusy || undefined}
            title={isBusy ? busyLabel : undefined}
            className={`player-bar-toggle${isBusy ? " busy" : ""}`}
            onClick={() => player.toggle()}
          >
            {isBusy ? <Spinner size={18} /> : isPlaying ? <PauseGlyph size={16} /> : <PlayGlyph size={16} />}
          </IconButton>
          <IconButton
            variant="quiet"
            className="player-bar-icon player-bar-skip-btn"
            label={`Forward ${skipForward} seconds`}
            title={`Forward ${skipForward} seconds (L)`}
            onClick={() => player.skip(1)}
          >
            <SkipForwardGlyph seconds={skipForward} />
          </IconButton>
          <IconButton
            variant="quiet"
            className="player-bar-icon"
            label="Forward one sentence"
            title="Forward one sentence"
            onClick={() => player.seekRelativeSentence(1)}
          >
            <SentenceForwardGlyph />
          </IconButton>
          <IconButton
            variant="quiet"
            className="player-bar-icon"
            label="Next chapter"
            title="Next chapter"
            onClick={() => player.nextChapter()}
          >
            <NextChapterGlyph />
          </IconButton>
        </div>
        <SeekBar
          elapsedS={elapsedEstimateS}
          totalS={totalEstimateS}
          hasUnknownDurations={hasUnknownDurations}
          chunks={chunks}
          chunkDurationsS={chunkDurationsS}
          partial={textPartial}
          onSeekSentence={(id) => player.seekToSentence(id)}
          layers={
            <BufferLayers
              chunks={chunks}
              durations={chunkDurationsS}
              isBlockSkipped={player.isBlockSkipped}
              skipSignature={SKIP_TOGGLES.map(({ field }) => (doc[field] ? 1 : 0)).join("") + (skipCredits ? 1 : 0) + doc.engine_id}
              getBufferedChunkIds={player.getBufferedChunkIds}
              currentChunkIndex={currentChunkIndex}
              offsetS={positionOffsetS}
            />
          }
        />
      </div>

      {/* Three groups: how it plays (speed, voice, stop timer), where it
          plays (device, volume), then More, last as overflow menus are. */}
      <div className="player-bar-actions">
        <div className="player-bar-group">
          {learning && (
            <IconButton
              variant="quiet"
              className="player-bar-icon player-bar-turtle"
              label={turtle === "slow" ? "Say it slower still" : "Say this sentence again slowly"}
              title={turtle === "slow" ? "Say it slower still (S)" : "Say this sentence again slowly (S)"}
              aria-pressed={turtle !== null}
              onClick={() => player.saySlowly()}
            >
              <TurtleGlyph />
            </IconButton>
          )}
          <SpeedControl speed={doc.speed} onChange={(v) => void player.setSpeed(v)} above={learning ? <PaceChoice /> : undefined} />
          <Button variant="quiet"
            ref={voiceButtonRef}
            className="player-bar-voice"
            aria-label={`Voice: ${voiceLabel}`}
            title={`Voice: ${voiceLabel}`}
            aria-expanded={pickerOpen}
            aria-controls={pickerOpen ? VOICE_PANEL_ID : undefined}
            onClick={() => (pickerOpen ? closePicker() : setPickerOpen(true))}
          >
            <VoiceGlyph />
            <span className="player-bar-voice-name">{names.voice ?? "Voice"}</span>
          </Button>
          <SleepTimerControl />
        </div>

        <div className="player-bar-group">
          {showDevices && (
            <DevicesButton
              buttonClass="player-bar-icon"
              current={activeDevice({ desktopPlaying: isActivePlaybackState(playbackState), phonePlaying, desktopLoaded: true, desktopPlayedAt, phonePlayedAt })}
              phoneName={phoneName(phoneReport, phoneRemote)}
              phoneConnected={phoneRemote.connected}
              onPickDesktop={() => player.transferHere()}
              onPickPhone={() => player.transferToPhone()}
              playing={isActivePlaybackState(playbackState) || phonePlaying}
              onStopPhone={phoneReport ? () => void postPhoneCommand({ action: "stop" }).catch(() => {}) : undefined}
            />
          )}
          <VolumeControl volume={volume} onChange={setStoreVolume} />
        </div>

        <MoreMenu
          doc={doc}
          readAloud={readAloud}
          pendingSkip={pendingSkip}
          onToggleSkip={(f, v) => void toggleSkip(f, v)}
          skipError={skipError}
          voiceLabel={voiceLabel}
          showRecenter={showRecenter}
          onRecenter={() => player.recenter()}
          onVoice={() => setPickerOpen(true)}
          onExport={() => setExportOpen(true)}
        />
      </div>

      {exportOpen && <ExportDialog onClose={() => setExportOpen(false)} />}
      {pickerOpen && <EngineVoicePicker panel onClose={closePicker} />}
    </div>
  );
}
