import { memo, useEffect, useMemo, useRef, useState } from "react";
import { useReaderStore } from "../store/reader";
import { useAudioStore } from "../store/audio";
import { usePlayer } from "../player/PlayerContext";
import type { PlayerApi } from "../player/PlayerContext";
import { SPEED_MIN, SPEED_MAX, SPEED_STEP } from "../player/constants";
import { ExportDialog } from "./ExportDialog";
import { EngineVoicePicker } from "./EngineVoicePicker";
import { availabilityReason, shortReason } from "./engineAvailability";
import {
  IconExport,
  IconNextChapter,
  IconPause,
  IconPlay,
  IconPrevChapter,
  IconRecenter,
  IconSentenceBack,
  IconSentenceForward,
  IconSliders,
  IconVolume,
  IconVolumeMuted,
} from "./icons";
import { CoverThumb } from "./CoverThumb";
import { docCoverUrl } from "../api/client";
import { GPU_MODE_OPTIONS } from "./gpuMode";
import { aheadSeconds, chunkRunsToFractions, chunkWeights, indicesToRuns } from "./bufferLayers";
import type { PlaybackState } from "../store/audio";
import type { Chunk, DocumentSettingsUpdate, GpuMode } from "../api/types";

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

const NO_TEXT_LABEL = "No readable text in this document";

/** "buffering" while the current chunk's audio is already synthesized --
 * the player is loading it, not waiting on the engine. After
 * LONG_BUFFERING_MS it's a stall, not a load. */
const BUFFERING_READY_LABEL = "Buffering…";
const BUFFERING_STALLED_LABEL = "Stalled — audio is ready but playback hasn't resumed";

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

function formatClock(totalSeconds: number): string {
  if (!Number.isFinite(totalSeconds) || totalSeconds < 0) return "--:--";
  const total = Math.floor(totalSeconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) {
    return `${h}:${m.toString().padStart(2, "0")}:${s.toString().padStart(2, "0")}`;
  }
  return `${m}:${s.toString().padStart(2, "0")}`;
}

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
  let unknownChunkEstimateS: number;
  if (knownCount >= 20) {
    // Use average of known chunks
    unknownChunkEstimateS = knownSum / knownCount;
  } else {
    // Fall back to WPM estimate per chunk (or 0 if no chunks)
    unknownChunkEstimateS = chunkCount > 0 ? wpmTotalS / chunkCount : 0;
  }

  // Compute total duration: sum of known + estimate for unknown (all at base speed)
  const unknownCount = durations.length - knownCount;
  const totalAtBaseSpeed = knownSum + unknownCount * unknownChunkEstimateS;
  const totalAtSpeed = totalAtBaseSpeed / effectiveSpeed;

  // Compute elapsed: sum known chunks before current + estimate for unknown + current chunk offset
  let elapsedAtBaseSpeed = 0;

  // Sum known chunks strictly before current
  for (let i = 0; i < chunkIndex && i < durations.length; i++) {
    const dur = durations[i];
    if (dur !== null) {
      elapsedAtBaseSpeed += dur;
    } else {
      elapsedAtBaseSpeed += unknownChunkEstimateS;
    }
  }

  // Add offset within current chunk. `offsetS` is base-speed (media-time)
  // seconds (M10.3), the same units as `durations[]` -- clamp it to the
  // current chunk's own BASE duration and sum it into the base-speed
  // elapsed total before dividing by speed (see this function's docstring).
  let currentChunkDurationS = unknownChunkEstimateS;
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

/** Pure helper behind the player bar's scrubber: which chunk a drop at
 * `fraction` (0-1) of the way through the book lands in. Weighs chunks by
 * the same durations `computeClock` uses for the clock (unknown ones get
 * the average known duration, or equal weight with nothing known), so the
 * thumb position and the "elapsed" readout agree about where a seek goes.
 * Returns -1 for an empty document. */
export function chunkIndexAtFraction(
  fraction: number,
  chunkCount: number,
  durations?: (number | null)[],
): number {
  if (chunkCount <= 0) return -1;
  const f = Math.min(Math.max(Number.isFinite(fraction) ? fraction : 0, 0), 1);
  const weights = chunkWeights(chunkCount, durations);
  const target = f * weights.reduce((a, b) => a + b, 0);
  let acc = 0;
  for (let i = 0; i < chunkCount; i++) {
    acc += weights[i];
    if (acc > target) return i;
  }
  return chunkCount - 1;
}

/** `PlayerApi` extended with the volume control another agent is adding
 * to `player/PlayerContext.tsx` (`PlayerApi.setVolume(v)` /
 * `PlayerApi.volume`, 0-1, driving the master GainNode) — not yet present
 * as of this change, so every access goes through the `"setVolume" in
 * player` runtime guard below rather than assuming the static type. Once
 * that API lands, `PlayerApi` itself should declare these and this local
 * extension/guard can be dropped. */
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

  useEffect(() => {
    if (!settingsLoaded) void loadSettings();
  }, [settingsLoaded, loadSettings]);

  async function handleChange(mode: GpuMode): Promise<void> {
    if (mode === gpuMode || pending) return;
    setPending(mode);
    try {
      await saveSettings({ gpu_mode: mode });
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
    </div>
  );
}

/** Playback settings popover (skip toggles + GPU mode) -- kept out of the
 * bar itself so the bar reads like a music player: transport in the
 * middle, a handful of icon buttons on the right. Closes on outside click
 * or Escape. */
function PlaybackSettings({
  doc,
  pendingSkip,
  onToggleSkip,
}: {
  doc: { [K in SkipField]: boolean };
  pendingSkip: Partial<Record<SkipField, boolean>>;
  onToggleSkip: (field: SkipField, value: boolean) => void;
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    function onPointerDown(e: PointerEvent): void {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    }
    function onKeyDown(e: KeyboardEvent): void {
      if (e.key === "Escape") setOpen(false);
    }
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  return (
    <div className="player-bar-settings" ref={rootRef}>
      <button
        type="button"
        className={`player-bar-icon${open ? " active" : ""}`}
        aria-label="Playback settings"
        aria-expanded={open}
        title="Playback settings"
        onClick={() => setOpen((o) => !o)}
      >
        <IconSliders />
      </button>
      {open && (
        <div className="player-bar-popover" role="dialog" aria-label="Playback settings">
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

export function PlayerBar({ showRecenter = true }: { showRecenter?: boolean } = {}) {
  const player = usePlayer();
  const doc = useReaderStore((s) => s.currentDoc);
  const text = useReaderStore((s) => s.text);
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
  // Where the scrubber thumb is while it's being dragged (0-1), `null`
  // otherwise -- the seek itself only happens on release (see
  // `commitScrub`), so dragging doesn't fire a seek per pixel.
  const [scrubFraction, setScrubFraction] = useState<number | null>(null);

  // Remembers the volume level to restore on unmute — updated whenever the
  // slider moves to a non-zero value, so muting (which drives volume to 0)
  // never loses it. Starts at the current (possibly localStorage-restored)
  // volume, or 1 if that happened to already be 0.
  const lastNonZeroVolumeRef = useRef(volume > 0 ? volume : 1);
  useEffect(() => {
    if (volume > 0) lastNonZeroVolumeRef.current = volume;
  }, [volume]);

  // Apply the current volume to the player on mount and on every change —
  // see `hasVolumeApi`'s docstring for why this goes through a runtime
  // guard instead of a plain `player.setVolume(volume)` call.
  useEffect(() => {
    if (hasVolumeApi(player)) player.setVolume(volume);
  }, [player, volume]);

  function toggleMute(): void {
    if (volume > 0) {
      lastNonZeroVolumeRef.current = volume;
      setStoreVolume(0);
    } else {
      setStoreVolume(lastNonZeroVolumeRef.current || 1);
    }
  }

  // Optimistic overrides for the skip_* checkboxes: set the instant a
  // checkbox is clicked, cleared again once the PATCH settles (on success
  // `currentDoc` already reflects the new value by then; on failure it
  // still holds the old one, so clearing the override *is* the revert —
  // see `toggleSkip` below). Deliberately does NOT feed into any effect
  // dependency array elsewhere (PlayerContext's prefetcher-rebuild effect
  // keys only off engine/voice) — toggling these must never rebuild the
  // Prefetcher/MediaElementEngine or otherwise interrupt playback.
  const [pendingSkip, setPendingSkip] = useState<Partial<Record<SkipField, boolean>>>({});

  const readiness = useAudioStore((s) => s.readiness);
  const failedReason = useAudioStore((s) => s.failedReason);
  const chunkDurationsS = useAudioStore((s) => s.chunkDurationsS);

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
      await updateSettings({ [field]: value } as DocumentSettingsUpdate);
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
    return (
      <div className="player-bar player-bar-placeholder">
        <button className="player-bar-toggle" disabled aria-label="Play">
          <IconPlay />
        </button>
        <span>
          {!doc
            ? "Loading…"
            : hasNoReadableText
              ? NO_TEXT_LABEL
              : doc.status === "extracting"
                ? "Extracting…"
                : "Loading…"}
        </span>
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

  let stateClassName = `player-bar-state state-${playbackState}`;
  let stateTitle: string | undefined;
  let stateNode: React.ReactNode = STATE_LABEL[playbackState];

  // A freshly-opened document that's resuming a saved position starts in
  // `idle` (nothing has been scheduled/primed into an actually-playing
  // engine yet) with a sentence already highlighted from that saved
  // position — "Not started" reads as wrong/stale in that case (playback
  // *has* progressed before, it's just not running right now).
  if (playbackState === "idle" && doc.position_sentence_id) {
    stateNode = "Ready to resume";
  }

  if (currentChunkFailed) {
    stateClassName = "player-bar-state state-failed";
    stateTitle = currentChunkError ?? "Synthesis failed";
    stateNode = (
      <>
        Synthesis failed —{" "}
        <button type="button" className="player-bar-retry" onClick={() => player.retryFailed()}>
          Retry
        </button>
      </>
    );
  } else if (playbackState === "buffering" && currentChunkAudioReady) {
    // The server already has this chunk's audio, so nothing is being
    // synthesized for it -- the player is just loading it. If that drags
    // on, say so plainly instead of blaming synthesis (the observed bug:
    // "Buffering — synthesizing…" for minutes on a chunk that was ready).
    stateNode = longBuffering ? BUFFERING_STALLED_LABEL : BUFFERING_READY_LABEL;
    if (longBuffering) stateTitle = "This audio is already synthesized, but playback hasn't resumed";
  } else if (playbackState === "buffering" && longBuffering && engineUnreachable && currentEngine) {
    const reason = availabilityReason(currentEngine);
    stateTitle = reason ?? undefined;
    stateNode = `Waiting for ${currentEngine.display_name}${reason ? ` — ${shortReason(reason, 80)}` : ""}`;
  }

  const progressFraction = totalEstimateS > 0 ? Math.min(elapsedEstimateS / totalEstimateS, 1) : 0;
  const shownFraction = scrubFraction ?? progressFraction;
  const shownElapsedS = scrubFraction !== null ? scrubFraction * totalEstimateS : elapsedEstimateS;

  function commitScrub(): void {
    if (scrubFraction === null) return;
    const idx = chunkIndexAtFraction(scrubFraction, chunks.length, chunkDurationsS ?? undefined);
    const sentenceId = idx >= 0 ? chunks[idx].sentence_ids[0] : undefined;
    if (sentenceId) player.seekToSentence(sentenceId);
    setScrubFraction(null);
  }

  return (
    <div className="player-bar">
      <div className="player-bar-now">
        <div className="player-bar-cover">
          <CoverThumb src={docCoverUrl(doc.id)} hasCover={doc.has_cover} />
        </div>
        <div className="player-bar-meta">
          <span className="player-bar-chapter" title={currentChapter?.title ?? doc.title}>
            {currentChapter?.title ?? doc.title}
          </span>
          <span className={stateClassName} title={stateTitle}>
            {stateNode}
          </span>
        </div>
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
            <IconPrevChapter />
          </button>
          <button
            type="button"
            className="player-bar-icon"
            aria-label="Back one sentence"
            title="Back one sentence"
            onClick={() => player.seekRelativeSentence(-1)}
          >
            <IconSentenceBack />
          </button>
          <button
            type="button"
            aria-label={isPlaying ? "Pause" : "Play"}
            className="player-bar-toggle"
            onClick={() => player.toggle()}
          >
            {isPlaying ? <IconPause /> : <IconPlay />}
          </button>
          <button
            type="button"
            className="player-bar-icon"
            aria-label="Forward one sentence"
            title="Forward one sentence"
            onClick={() => player.seekRelativeSentence(1)}
          >
            <IconSentenceForward />
          </button>
          <button
            type="button"
            className="player-bar-icon"
            aria-label="Next chapter"
            title="Next chapter"
            onClick={() => player.nextChapter()}
          >
            <IconNextChapter />
          </button>
        </div>
        <div className="player-bar-progress">
          <span className="player-bar-time">{formatClock(shownElapsedS)}</span>
<div className="player-bar-scrub">
          <BufferLayers
            chunks={chunks}
            durations={chunkDurationsS}
            isBlockSkipped={player.isBlockSkipped}
            skipSignature={SKIP_TOGGLES.map(({ field }) => (doc[field] ? 1 : 0)).join("")}
            getBufferedChunkIds={player.getBufferedChunkIds}
            currentChunkIndex={currentChunkIndex}
            offsetS={positionOffsetS}
            speed={doc.speed}
          />
          <input
            type="range"
            className="player-range player-bar-scrubber"
            aria-label="Seek"
            aria-valuetext={`${formatClock(shownElapsedS)} of ${formatClock(totalEstimateS)}`}
            min={0}
            max={1000}
            value={Math.round(shownFraction * 1000)}
            style={{ "--pct": `${shownFraction * 100}%` } as React.CSSProperties}
            onChange={(e) => setScrubFraction(Number(e.target.value) / 1000)}
            onPointerUp={commitScrub}
            onKeyUp={commitScrub}
            onBlur={commitScrub}
          />
          </div>
          <span className="player-bar-time">
            {hasUnknownDurations ? "≈" : ""}
            {formatClock(totalEstimateS)}
          </span>
        </div>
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

        <button
          type="button"
          className="player-bar-voice-picker"
          aria-label="Choose engine and voice"
          title="Choose engine and voice"
          onClick={() => setPickerOpen(true)}
        >
          🎙 {currentEngine ? currentEngine.display_name : "Choose engine"}
          {currentVoice ? ` · ${currentVoice.name}` : ""}
        </button>

        {/* Reading ahead (or browsing another chapter) leaves the voice off
            screen; this brings the view back to it without touching
            playback -- see `PlayerContext.recenter`. Hidden in Listen mode,
            where there's no text to scroll. */}
        {showRecenter && (
          <button
            type="button"
            className="player-bar-icon"
            aria-label="Scroll to the sentence being read"
            title="Scroll to the sentence being read"
            onClick={() => player.recenter()}
          >
            <IconRecenter />
          </button>
        )}

        <PlaybackSettings doc={doc} pendingSkip={pendingSkip} onToggleSkip={(f, v) => void toggleSkip(f, v)} />

        <button
          type="button"
          className="player-bar-icon player-bar-export"
          aria-label="Export audiobook"
          title="Export audiobook"
          onClick={() => setExportOpen(true)}
        >
          <IconExport />
        </button>

        <div className="player-bar-volume">
          <button
            type="button"
            className="player-bar-icon player-bar-mute"
            aria-label={volume === 0 ? "Unmute" : "Mute"}
            onClick={toggleMute}
          >
            {volume === 0 ? <IconVolumeMuted /> : <IconVolume />}
          </button>
          <input
            type="range"
            className="player-range player-bar-volume-slider"
            aria-label="Volume"
            min={0}
            max={100}
            value={Math.round(volume * 100)}
            style={{ "--pct": `${volume * 100}%` } as React.CSSProperties}
            onChange={(e) => setStoreVolume(Number(e.target.value) / 100)}
          />
        </div>
      </div>

      {exportOpen && <ExportDialog onClose={() => setExportOpen(false)} />}
      {pickerOpen && <EngineVoicePicker onClose={() => setPickerOpen(false)} />}
    </div>
  );
}
