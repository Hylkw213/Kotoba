import { useState } from "react";
import { chunkWeights } from "./bufferLayers";
import type { Chunk } from "../api/types";

export function formatClock(totalSeconds: number): string {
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

/** The book-wide seek bar with its elapsed/total labels, extracted from the
 * full player bar. Dragging only moves the thumb; the seek
 * happens on release (`commitScrub`), so scrubbing doesn't fire a seek per
 * pixel. `layers` renders behind the input (PlayerBar's buffer bars). */
export function SeekBar({
  elapsedS,
  totalS,
  hasUnknownDurations,
  chunks,
  chunkDurationsS,
  onSeekSentence,
  layers,
  className,
  partial = false,
}: {
  elapsedS: number;
  totalS: number;
  hasUnknownDurations: boolean;
  chunks: Chunk[];
  chunkDurationsS: (number | null)[] | null;
  onSeekSentence: (sentenceId: string) => void;
  layers?: React.ReactNode;
  className?: string;
  /** Only the start of the book is here yet: what remains isn't known. */
  partial?: boolean;
}): React.ReactElement {
  // Where the scrubber thumb is while it's being dragged (0-1), `null` otherwise.
  const [scrubFraction, setScrubFraction] = useState<number | null>(null);
  // Never NaN: React warns about a NaN `value`, and the thumb would vanish.
  const progressFraction = totalS > 0 && Number.isFinite(elapsedS) ? Math.min(Math.max(elapsedS / totalS, 0), 1) : 0;
  const shownFraction = scrubFraction ?? progressFraction;
  const shownElapsedS = scrubFraction !== null ? scrubFraction * totalS : elapsedS;

  function commitScrub(): void {
    if (scrubFraction === null) return;
    const idx = chunkIndexAtFraction(scrubFraction, chunks.length, chunkDurationsS ?? undefined);
    const sentenceId = idx >= 0 ? chunks[idx].sentence_ids[0] : undefined;
    if (sentenceId) onSeekSentence(sentenceId);
    setScrubFraction(null);
  }

  return (
    <div className={className ? `player-bar-progress ${className}` : "player-bar-progress"}>
      <span className="player-bar-time player-bar-time-elapsed">{formatClock(shownElapsedS)}</span>
      <div
        className={`player-bar-scrub${scrubFraction !== null ? " dragging" : ""}`}
        style={{ "--pct": `${shownFraction * 100}%` } as React.CSSProperties}
      >
        {layers}
        <span className="player-bar-fill" aria-hidden="true" />
        <span className="player-bar-knob" aria-hidden="true" />
        <input
          type="range"
          className="player-range player-bar-scrubber"
          aria-label="Seek"
          aria-valuetext={`${formatClock(shownElapsedS)} of ${formatClock(totalS)}`}
          min={0}
          max={1000}
          value={Math.round(shownFraction * 1000)}
          onChange={(e) => setScrubFraction(Number(e.target.value) / 1000)}
          onPointerUp={commitScrub}
          onKeyUp={commitScrub}
          onBlur={commitScrub}
        />
      </div>
      <span
        className="player-bar-time player-bar-time-remaining"
        title={partial ? "The rest of the book is still being prepared" : hasUnknownDurations ? "Estimated — some sentence durations aren't known yet" : undefined}
      >
        {partial ? "--:--" : `-${formatClock(Math.max(totalS - shownElapsedS, 0))}`}
      </span>
    </div>
  );
}
