import { memo, useEffect, useMemo, useRef, useState } from "react";
import { useAsyncAction } from "../lib/useAsyncAction";
import { useReaderStore } from "../store/reader";
import { useAudioStore } from "../store/audio";
import { usePlayer } from "../player/PlayerContext";
import { classifyStall } from "../player/stallDiagnosis";
import { nextPlayableChunkId } from "../player/playerRuntime";
import type { PlayerApi } from "../player/PlayerContext";
import { SPEED_MIN, SPEED_MAX, SPEED_STEP } from "../player/constants";
import { ExportDialog } from "./ExportDialog";
import { EngineVoicePicker } from "./EngineVoicePicker";
import { availabilityReason, shortReason } from "./engineAvailability";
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
  SlidersGlyph,
  Spinner,
  VoiceGlyph,
} from "./playerIcons";
import { SeekBar, formatClock, chunkIndexAtFraction } from "./SeekBar";
import { VolumeControl } from "./VolumeControl";
import { useShellActions } from "../shellActions";
import "../player.css";
import { CoverThumb } from "./CoverThumb";
import { docCoverUrl } from "../api/client";
import { GPU_MODE_OPTIONS } from "./gpuMode";
import { aheadSeconds, chunkRunsToFractions, indicesToRuns } from "./bufferLayers";
import type { PlaybackState } from "../store/audio";
import type { Chunk, DocumentSettingsUpdate, GpuMode, GenerationItem, SynthesisProgress } from "../api/types";

const WORDS_PER_MINUTE = 155;

/** How long `buffering` has to persist before the bar names the reason
 * instead of the generic label — the doc's active engine reporting
 * `unreachable`/`error`, or a stall on audio that's already ready — long
 * enough that a normal first-chunk synth (a few seconds) never shows it. */
const LONG_BUFFERING_MS = 20_000;

type SkipField = "skip_captions" | "skip_footnotes" | "skip_tables" | "skip_front_matter";

const SKIP_TOGGLES: Array<{ field: SkipField; label: string }> = [
  { field: "skip_captions", label: "Captions" },
  { field: "skip_footnotes", label: "Footnotes" },
  { field: "skip_tables", label: "Tables" },
  // Copyright page / bylines-affiliations / dedication ("metadata" blocks)
  // -- see `player/textIndex.ts`'s `isBlockSkipped`. Defaults on (see
  // `Document.skip_front_matter`), unlike the other three toggles.
  { field: "skip_front_matter", label: "Front matter" },
];

/** Same cadence as GenerationPanel's own poll. */
const GENERATION_POLL_MS = 3000;

/** "Making audio · 3 of 12 chapters" from per-chapter coverage when the
 * server has reported it, else the queue item's own percentage. Only real
 * numbers: nothing is shown until one of the two exists. */
export function makingAudioLabel(item: GenerationItem, progress: SynthesisProgress | undefined): string {
  const chapters = progress?.per_chapter.filter((c) => c.total > 0) ?? [];
  if (chapters.length > 0) {
    const done = chapters.filter((c) => c.ready >= c.total).length;
    return `Making audio \u00b7 ${done} of ${chapters.length} chapters`;
  }
  return `Making audio \u00b7 ${Math.round(item.fraction * 100)}%`;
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

function speedOptions(): number[] {
  const out: number[] = [];
  for (let s = SPEED_MIN; s <= SPEED_MAX + 1e-9; s += SPEED_STEP) {
    out.push(Math.round(s * 10) / 10);
  }
  return out;
}

export { chunkIndexAtFraction };

export interface ClockEstimate {
  elapsedEstimateS: number;
  totalEstimateS: number;
  hasUnknownDurations: boolean;
}

/** Pure helper behind the player bar's "elapsed / total" clock. Uses real
 * chunk durations where available, falls back to WPM estimate for unknown
 * chunks. Computes wall-clock times by dividing by speed.
 *
 * If durations are provided, they're assumed to be at base speed (1.0x).
 * When fewer than 20 chunks have known durations, falls back to 155 WPM for
 * unknown chunks; otherwise uses the average known-chunk duration to infer
 * an appropriate pace for unknown chunks.
 *
 * `offsetS` (M10.3): BASE-SPEED/media-time seconds into the current chunk
 * -- the same units as `durations[]`, NOT already-wall-clock. This changed
 * with the cutover to `MediaElementEngine`: `currentTime` (what
 * `useAudioStore().positionOffsetS`, this function's real caller, is fed
 * from) advances in *media* time, unscaled by `element.playbackRate` --
 * see that file's module docstring. Pre-M10.3 the same field held
 * already-client-stretched (wall-clock) seconds, because `Prefetcher` used
 * to re-stretch each buffer to the real target rate before decode. So the
 * offset is summed into the base-speed elapsed total BEFORE dividing by
 * speed, and clamped against the current chunk's own BASE duration, not a
 * wall-clock one.
 *
 * Returns `hasUnknownDurations: true` if any chunk in the range [0, chunkIndex)
 * is unknown, or if there are chunks after the current one that are still
 * unknown — this signals the UI to show an "≈" indicator. */
/** Base-speed seconds `computeClock` assumes for a chunk with no known
 * duration: the average known duration once 20+ are known, else the 155 WPM
 * share of the whole document. Exported so per-chapter lengths (chapters
 * menu) use the identical estimate. */
export function unknownChunkEstimateS(
  totalWords: number,
  chunkCount: number,
  durations?: (number | null)[],
): number {
  const wpmTotalS = totalWords > 0 ? (totalWords / WORDS_PER_MINUTE) * 60 : 0;
  const perChunkWpm = chunkCount > 0 ? wpmTotalS / chunkCount : 0;
  if (!durations || durations.length === 0) return perChunkWpm;
  let knownCount = 0;
  let knownSum = 0;
  for (const d of durations) {
    if (d !== null) {
      knownCount++;
      knownSum += d;
    }
  }
  return knownCount >= 20 ? knownSum / knownCount : perChunkWpm;
}

export function computeClock(
  totalWords: number,
  speed: number,
  chunkIndex: number,
  chunkCount: number,
  offsetS: number = 0,
  durations?: (number | null)[],
): ClockEstimate {
  const effectiveSpeed = speed > 0 ? speed : 1;

  // Compute the WPM-based fallback estimate (for the entire doc at base speed)
  const wpmTotalS = totalWords > 0 ? (totalWords / WORDS_PER_MINUTE) * 60 : 0;

  // Determine if we should use real durations
  if (!durations || durations.length === 0 || chunkCount <= 0) {
    // No duration data at all, or invalid chunk count — pure WPM estimate
    const totalAtSpeed = wpmTotalS / effectiveSpeed;
    if (chunkCount <= 0 || chunkIndex < 0) {
      return {
        elapsedEstimateS: 0,
        totalEstimateS: totalAtSpeed,
        hasUnknownDurations: true,
      };
    }
    // Estimate per chunk at base speed. `offsetS` is base-speed too (M10.3)
    // -- sum it with the base-speed elapsed prefix, THEN divide by speed.
    const perChunkBase = wpmTotalS / chunkCount;
    const clampedOffsetBase = Math.min(Math.max(offsetS, 0), perChunkBase);
    const elapsedAtSpeed = (perChunkBase * chunkIndex + clampedOffsetBase) / effectiveSpeed;
    return {
      elapsedEstimateS: Math.min(elapsedAtSpeed, totalAtSpeed),
      totalEstimateS: totalAtSpeed,
      hasUnknownDurations: true,
    };
  }

  // Count known durations
  const knownCount = durations.filter((d) => d !== null).length;

  // Compute the sum of known durations (at base speed 1.0x)
  let knownSum = 0;
  for (const d of durations) {
    if (d !== null) knownSum += d;
  }

  // Estimate the average pace for unknown chunks
  const unknownEstS = unknownChunkEstimateS(totalWords, chunkCount, durations);

  // Compute total duration: sum of known + estimate for unknown (all at base speed)
  const unknownCount = durations.length - knownCount;
  const totalAtBaseSpeed = knownSum + unknownCount * unknownEstS;
  const totalAtSpeed = totalAtBaseSpeed / effectiveSpeed;

  // Compute elapsed: sum known chunks before current + estimate for unknown + current chunk offset
  let elapsedAtBaseSpeed = 0;

  // Sum known chunks strictly before current
  for (let i = 0; i < chunkIndex && i < durations.length; i++) {
    const dur = durations[i];
    if (dur !== null) {
      elapsedAtBaseSpeed += dur;
    } else {
      elapsedAtBaseSpeed += unknownEstS;
    }
  }

  // Add offset within current chunk. `offsetS` is base-speed (media-time)
  // seconds (M10.3), the same units as `durations[]` -- clamp it to the
  // current chunk's own BASE duration and sum it into the base-speed
  // elapsed total before dividing by speed (see this function's docstring).
  let currentChunkDurationS = unknownEstS;
  if (chunkIndex < durations.length && durations[chunkIndex] !== null) {
    currentChunkDurationS = durations[chunkIndex];
  }
  const clampedOffsetBase = Math.min(Math.max(offsetS, 0), currentChunkDurationS);
  const elapsedAtSpeed = Math.min((elapsedAtBaseSpeed + clampedOffsetBase) / effectiveSpeed, totalAtSpeed);

  // Check if there are unknown durations in the relevant range
  const hasUnknownBefore = durations.slice(0, chunkIndex).some((d) => d === null);
  const hasUnknownAfter = durations.slice(chunkIndex + 1).some((d) => d === null);
  const hasUnknownCurrent = chunkIndex < durations.length && durations[chunkIndex] === null;

  return {
    elapsedEstimateS: elapsedAtSpeed,
    totalEstimateS: totalAtSpeed,
    hasUnknownDurations: hasUnknownBefore || hasUnknownCurrent || hasUnknownAfter,
  };
}


/** Narrowing guard kept from before `setVolume` joined `PlayerApi`; it is
 * now always present, so this is a defensive runtime check only. */
interface PlayerApiWithVolume extends PlayerApi {
  setVolume: (v: number) => void;
}

function hasVolumeApi(player: PlayerApi): player is PlayerApiWithVolume {
  return "setVolume" in player && typeof (player as PlayerApiWithVolume).setVolume === "function";
}

/** Compact "Full · Balanced · Paused" segmented control -- the player-bar
 * counterpart to `SettingsDialog.tsx`'s GPU section (same `GPU_MODE_
 * OPTIONS` labels/tooltips, same `PUT /api/settings` write via the
 * shared `useReaderStore` `settings`/`saveSettings` slice, so the two
 * stay in sync automatically: `saveSettings` replaces the store's
 * `settings` object, and every component reading it via `useReaderStore`
 * re-renders, no reload or extra plumbing needed). Kept as its own
 * component (rather than inlined in `PlayerBar`) so its `pending`/mount
 * effect don't add noise to the already-large parent. */
export function GpuModeControl() {
  const gpuMode = useReaderStore((s) => s.settings?.gpu_mode ?? "balanced");
  const settingsLoaded = useReaderStore((s) => s.settings !== null);
  const loadSettings = useReaderStore((s) => s.loadSettings);
  const saveSettings = useReaderStore((s) => s.saveSettings);
  const [pending, setPending] = useState<GpuMode | null>(null);
  const { run, error } = useAsyncAction();

  useEffect(() => {
    if (!settingsLoaded) void loadSettings();
  }, [settingsLoaded, loadSettings]);

  async function handleChange(mode: GpuMode): Promise<void> {
    if (mode === gpuMode || pending) return;
    setPending(mode);
    try {
      await run(() => saveSettings({ gpu_mode: mode }));
    } finally {
      setPending(null);
    }
  }

  return (
    <div className="player-bar-gpu-mode" role="radiogroup" aria-label="GPU mode">
      {GPU_MODE_OPTIONS.map((opt) => (
        <button
          key={opt.value}
          type="button"
          role="radio"
          aria-checked={gpuMode === opt.value}
          className={`player-bar-gpu-pill gpu-mode-${opt.value}${gpuMode === opt.value ? " active" : ""}`}
          title={opt.description}
          disabled={pending !== null}
          onClick={() => void handleChange(opt.value)}
        >
          {opt.label}
        </button>
      ))}
      {error && <div className="settings-error">{error}</div>}
    </div>
  );
}

/** The single "More playback options" popover: voice, playback settings
 * (skip toggles + GPU mode, a sub-view), scroll-to-sentence and export.
 * Closes on outside click or Escape; Escape in the sub-view goes back to
 * the menu first. */
function MoreMenu({
  doc,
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
  pendingSkip: Partial<Record<SkipField, boolean>>;
  onToggleSkip: (field: SkipField, value: boolean) => void;
  skipError?: string | null;
  voiceLabel: string;
  showRecenter: boolean;
  onRecenter: () => void;
  onVoice: () => void;
  onExport: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [view, setView] = useState<"menu" | "settings">("menu");
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  function close(): void {
    setOpen(false);
    setView("menu");
  }

  useEffect(() => {
    if (!open) return;
    function onPointerDown(e: PointerEvent): void {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) close();
    }
    function onKeyDown(e: KeyboardEvent): void {
      if (e.key !== "Escape") return;
      if (view === "settings") setView("menu");
      else {
        close();
        triggerRef.current?.focus();
      }
    }
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open, view]);

  function pick(fn: () => void): void {
    close();
    fn();
  }

  return (
    <div className="player-bar-more" ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        className={`player-bar-icon${open ? " active" : ""}`}
        aria-label="More playback options"
        aria-haspopup="menu"
        aria-expanded={open}
        title="More playback options"
        onClick={() => (open ? close() : setOpen(true))}
      >
        <MoreGlyph />
      </button>
      {open && view === "menu" && (
        <div className="player-bar-popover" role="menu" aria-label="More playback options">
          <button type="button" role="menuitem" className="player-bar-menu-item" onClick={() => pick(onVoice)}>
            <VoiceGlyph />
            <span className="player-bar-menu-label">Voice</span>
            <span className="player-bar-menu-hint" title={voiceLabel}>
              {voiceLabel}
            </span>
          </button>
          <button type="button" role="menuitem" className="player-bar-menu-item" onClick={() => setView("settings")}>
            <SlidersGlyph />
            <span className="player-bar-menu-label">Playback settings</span>
          </button>
          {showRecenter && (
            <button type="button" role="menuitem" className="player-bar-menu-item" onClick={() => pick(onRecenter)}>
              <RecenterGlyph />
              <span className="player-bar-menu-label">Scroll to current sentence</span>
            </button>
          )}
          <button type="button" role="menuitem" className="player-bar-menu-item" onClick={() => pick(onExport)}>
            <ExportGlyph />
            <span className="player-bar-menu-label">Export audiobook</span>
          </button>
        </div>
      )}
      {open && view === "settings" && (
        <div className="player-bar-popover player-bar-popover-settings" role="dialog" aria-label="Playback settings">
          <button type="button" className="player-bar-menu-item player-bar-menu-back" onClick={() => setView("menu")}>
            <ChevronLeftGlyph />
            <span className="player-bar-menu-label">Playback settings</span>
          </button>
          <fieldset className="player-bar-skip">
            <legend>Skip while reading</legend>
            {SKIP_TOGGLES.map(({ field, label }) => (
              <label key={field} className="player-bar-skip-toggle">
                <input
                  type="checkbox"
                  checked={field in pendingSkip ? !!pendingSkip[field] : doc[field]}
                  onChange={(e) => onToggleSkip(field, e.target.checked)}
                />
                {label}
              </label>
            ))}
          </fieldset>
          {skipError && <div className="settings-error">{skipError}</div>}
          <div className="player-bar-popover-section">
            <div className="player-bar-popover-heading">GPU</div>
            <GpuModeControl />
          </div>
        </div>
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
  speed,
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
  speed: number;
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

  const sp = speed > 0 ? speed : 1;
  const memAhead = aheadSeconds(memoryRuns, currentChunkIndex, durations ?? undefined, offsetS) / sp;
  const genAhead = aheadSeconds(generatedRuns, currentChunkIndex, durations ?? undefined, offsetS) / sp;
  const tip = `In memory: ${formatClock(memAhead)} ahead · Generated: ${formatClock(genAhead)} ahead`;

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
  const doc = useReaderStore((s) => s.currentDoc);
  const skipCredits = useReaderStore((s) => s.settings?.skip_credits ?? true);
  const text = useReaderStore((s) => s.text);
  const extraction = useReaderStore((s) => s.extraction);
  const openError = useReaderStore((s) => s.openError);
  const openingDoc = useReaderStore((s) =>
    s.currentDocId ? (s.documents.find((d) => d.id === s.currentDocId) ?? null) : null,
  );
  const chunks = useReaderStore((s) => s.chunks);
  const currentChapterId = useReaderStore((s) => s.currentChapterId);
  const engines = useReaderStore((s) => s.engines);
  const updateSettings = useReaderStore((s) => s.updateSettings);

  const playbackState = useAudioStore((s) => s.playbackState);
  const currentChunkId = useAudioStore((s) => s.currentChunkId);
  const positionOffsetS = useAudioStore((s) => s.positionOffsetS);
  const volume = useAudioStore((s) => s.volume);
  const setStoreVolume = useAudioStore((s) => s.setVolume);

  const [exportOpen, setExportOpen] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);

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

  // "Making audio" line: same data GenerationPanel shows -- the doc's entry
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
            <div className="player-bar-cover">
              {shown ? (
                <CoverThumb src={docCoverUrl(shown.id, shown.cover_version)} hasCover={shown.has_cover} />
              ) : (
                <div className="library-item-cover library-item-cover-placeholder" aria-hidden="true" />
              )}
            </div>
            <div className="player-bar-meta">
              <span className="player-bar-title" title={shown?.title}>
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
            <button type="button" className="player-bar-icon" disabled aria-label="Previous chapter">
              <PrevChapterGlyph />
            </button>
            <button type="button" className="player-bar-icon" disabled aria-label="Back one sentence">
              <SentenceBackGlyph />
            </button>
            <button type="button" className="player-bar-toggle" disabled aria-label="Play">
              <PlayGlyph size={16} />
            </button>
            <button type="button" className="player-bar-icon" disabled aria-label="Forward one sentence">
              <SentenceForwardGlyph />
            </button>
            <button type="button" className="player-bar-icon" disabled aria-label="Next chapter">
              <NextChapterGlyph />
            </button>
          </div>
          <div className="player-bar-progress" aria-hidden="true">
            <span className="player-bar-time player-bar-time-elapsed">--:--</span>
            <div className="player-bar-scrub" />
            <span className="player-bar-time player-bar-time-remaining">--:--</span>
          </div>
        </div>
        <div className="player-bar-actions player-bar-actions-disabled">
          <select className="player-bar-speed" aria-label="Playback speed" disabled value={1}>
            <option value={1}>{"1.0\u00d7"}</option>
          </select>
          <button type="button" className="player-bar-icon" disabled aria-label="More playback options">
            <MoreGlyph />
          </button>
          <div inert>
            <VolumeControl volume={volume} onChange={() => {}} />
          </div>
        </div>
      </div>
    );
  }

  const currentChapter = text?.chapters.find((c) => c.id === currentChapterId) ?? text?.chapters[0];

  const currentChunkIndex = currentChunkId
    ? chunks.findIndex((c) => c.id === currentChunkId)
    : -1;

  // Calculate elapsed time using real chunk durations where available
  const { elapsedEstimateS, totalEstimateS, hasUnknownDurations } = computeClock(
    doc.total_words ?? 0,
    doc.speed,
    currentChunkIndex,
    chunks.length,
    positionOffsetS,
    chunkDurationsS ?? undefined,
  );

  const isPlaying = playbackState === "playing";
  const currentEngine = engines.find((e) => e.id === doc.engine_id);
  const currentVoice = currentEngine?.voices.find((v) => v.id === doc.voice_id);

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

  if (stall && stall.kind !== "waiting") {
    // The server already has the audio the element needs, so nothing is
    // being synthesized for it -- the player is just loading it. Say so
    // plainly instead of blaming synthesis.
    notice = BUFFERING_STALLED_LABEL;
    noticeTitle = "This audio is already synthesized, but playback hasn't resumed";
  } else if (stall && !engineUnreachable) {
    // Generation is behind playback: honest wait, not a player fault.
    notice = BUFFERING_WAITING_LABEL;
    noticeTitle = "The next chunk hasn't been synthesized yet";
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
  const voiceLabel = `${currentEngine ? currentEngine.display_name : "Choose engine"}${currentVoice ? ` \u00b7 ${currentVoice.name}` : ""}`;
  const hasStatus = currentChunkFailed || !!notice || (makingAudio && !!genItem);
  const chapterLine = currentChapter?.title && currentChapter.title !== doc.title ? currentChapter.title : null;

  return (
    <div className="player-bar" data-state={playbackState}>
      <div
        className={`player-bar-left${hasStatus ? " has-status" : ""}${chapterLine ? " has-sub" : ""}`}
      >
      {(() => {
        const nowContent = (
          <>
            <div className="player-bar-cover">
              <CoverThumb src={docCoverUrl(doc.id, doc.cover_version)} hasCover={doc.has_cover} />
            </div>
            <div className="player-bar-meta">
              <span className="player-bar-title" title={doc.title}>
                {doc.title}
              </span>
              {chapterLine && (
                <span className="player-bar-sub" title={chapterLine}>
                  {chapterLine}
                </span>
              )}
            </div>
          </>
        );
        return onOpenReader ? (
          <button
            type="button"
            className="player-bar-now player-bar-now-button"
            aria-label="Open in reader"
            onClick={onOpenReader}
          >
            {nowContent}
          </button>
        ) : (
          <div className="player-bar-now">{nowContent}</div>
        );
      })()}

      {/* Status line: lives beside (not inside) the open-in-reader button so
          it can be a button of its own. Positioned under the meta by CSS. */}
      {currentChunkFailed ? (
        <div className="player-bar-status state-failed" role="status" title={currentChunkError ?? "Synthesis failed"}>
          <span>Synthesis failed</span>
          <button type="button" className="player-bar-retry" onClick={() => player.retryFailed()}>
            Retry
          </button>
        </div>
      ) : notice ? (
        <div className="player-bar-status state-notice" role="status" title={noticeTitle}>
          <span>{notice}</span>
        </div>
      ) : makingAudio && genItem ? (
        <div className="player-bar-status state-making">
          {shell ? (
            <button type="button" className="player-bar-making" onClick={() => shell.openGeneration()}>
              {makingAudioLabel(genItem, synthesisProgress)}
            </button>
          ) : (
            <span>{makingAudioLabel(genItem, synthesisProgress)}</span>
          )}
        </div>
      ) : null}
      </div>

      <div className="player-bar-center">
        <div className="player-bar-transport">
          <button
            type="button"
            className="player-bar-icon"
            aria-label="Previous chapter"
            title="Previous chapter"
            onClick={() => player.prevChapter()}
          >
            <PrevChapterGlyph />
          </button>
          <button
            type="button"
            className="player-bar-icon"
            aria-label="Back one sentence"
            title="Back one sentence"
            onClick={() => player.seekRelativeSentence(-1)}
          >
            <SentenceBackGlyph />
          </button>
          <button
            type="button"
            aria-label={isPlaying ? "Pause" : "Play"}
            aria-busy={isBusy || undefined}
            title={isBusy ? busyLabel : undefined}
            className={`player-bar-toggle${isBusy ? " busy" : ""}`}
            onClick={() => player.toggle()}
          >
            {isBusy ? <Spinner size={18} /> : isPlaying ? <PauseGlyph size={16} /> : <PlayGlyph size={16} />}
          </button>
          <button
            type="button"
            className="player-bar-icon"
            aria-label="Forward one sentence"
            title="Forward one sentence"
            onClick={() => player.seekRelativeSentence(1)}
          >
            <SentenceForwardGlyph />
          </button>
          <button
            type="button"
            className="player-bar-icon"
            aria-label="Next chapter"
            title="Next chapter"
            onClick={() => player.nextChapter()}
          >
            <NextChapterGlyph />
          </button>
        </div>
        <SeekBar
          elapsedS={elapsedEstimateS}
          totalS={totalEstimateS}
          hasUnknownDurations={hasUnknownDurations}
          chunks={chunks}
          chunkDurationsS={chunkDurationsS}
          onSeekSentence={(id) => player.seekToSentence(id)}
          layers={
            <BufferLayers
              chunks={chunks}
              durations={chunkDurationsS}
              isBlockSkipped={player.isBlockSkipped}
              skipSignature={SKIP_TOGGLES.map(({ field }) => (doc[field] ? 1 : 0)).join("") + (skipCredits ? 1 : 0)}
              getBufferedChunkIds={player.getBufferedChunkIds}
              currentChunkIndex={currentChunkIndex}
              offsetS={positionOffsetS}
              speed={doc.speed}
            />
          }
        />
      </div>

      <div className="player-bar-actions">
        <select
          className="player-bar-speed"
          aria-label="Playback speed"
          title="Playback speed"
          value={doc.speed}
          onChange={(e) => void player.setSpeed(Number(e.target.value))}
        >
          {speedOptions().map((s) => (
            <option key={s} value={s}>
              {s.toFixed(1)}×
            </option>
          ))}
        </select>

        <MoreMenu
          doc={doc}
          pendingSkip={pendingSkip}
          onToggleSkip={(f, v) => void toggleSkip(f, v)}
          skipError={skipError}
          voiceLabel={voiceLabel}
          showRecenter={showRecenter}
          onRecenter={() => player.recenter()}
          onVoice={() => setPickerOpen(true)}
          onExport={() => setExportOpen(true)}
        />

        <VolumeControl volume={volume} onChange={setStoreVolume} />
      </div>

      {exportOpen && <ExportDialog onClose={() => setExportOpen(false)} />}
      {pickerOpen && <EngineVoicePicker onClose={() => setPickerOpen(false)} />}
    </div>
  );
}
