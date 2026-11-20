import { useEffect, useRef } from "react";
import { VolumeGlyph, VolumeMutedGlyph } from "./playerIcons";

/** Mute button + volume slider, extracted from the player bar.
 * Muting drives the volume to 0 and unmuting restores the last non-zero
 * level (or 1). `onChange` receives 0-1. */
export function VolumeControl({
  volume,
  onChange,
  className,
}: {
  volume: number;
  onChange: (v: number) => void;
  className?: string;
}): React.ReactElement {
  const lastNonZeroRef = useRef(volume > 0 ? volume : 1);
  useEffect(() => {
    if (volume > 0) lastNonZeroRef.current = volume;
  }, [volume]);

  function toggleMute(): void {
    if (volume > 0) {
      lastNonZeroRef.current = volume;
      onChange(0);
    } else {
      onChange(lastNonZeroRef.current || 1);
    }
  }

  return (
    <div className={className ? `player-bar-volume ${className}` : "player-bar-volume"}>
      <button
        type="button"
        className="player-bar-icon player-bar-mute"
        aria-label={volume === 0 ? "Unmute" : "Mute"}
        onClick={toggleMute}
      >
        {volume === 0 ? <VolumeMutedGlyph /> : <VolumeGlyph />}
      </button>
      <div
        className="player-bar-scrub player-bar-volume-track"
        style={{ "--pct": `${volume * 100}%` } as React.CSSProperties}
      >
        <span className="player-bar-fill" aria-hidden="true" />
        <span className="player-bar-knob" aria-hidden="true" />
        <input
          type="range"
          className="player-range player-bar-volume-slider"
          aria-label="Volume"
          min={0}
          max={100}
          value={Math.round(volume * 100)}
          onChange={(e) => onChange(Number(e.target.value) / 100)}
        />
      </div>
    </div>
  );
}
