import { useEffect, useRef } from "react";
import { IconVolume, IconVolumeMuted } from "./icons";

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
        onChange={(e) => onChange(Number(e.target.value) / 100)}
      />
    </div>
  );
}
