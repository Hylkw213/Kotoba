import { useEffect, useRef, useState } from "react";
import { VolumeGlyph, VolumeMutedGlyph } from "./playerIcons";
import { IconButton, Slider } from "../ui";

/** Mute button + volume slider, extracted from the player bar.
 * Muting drives the volume to 0 and unmuting restores the last non-zero
 * level (or 1). `onChange` receives 0-1.
 *
 * In a wide bar the slider sits inline. In a narrow one (player.css) it
 * becomes a vertical popover above the speaker, up for louder, opened by
 * hovering the control or by keyboard focus. `is-dragging` keeps it open
 * while a drag strays outside it. */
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

  const [dragging, setDragging] = useState(false);
  useEffect(() => {
    if (!dragging) return;
    const stop = () => setDragging(false);
    window.addEventListener("pointerup", stop);
    window.addEventListener("pointercancel", stop);
    return () => {
      window.removeEventListener("pointerup", stop);
      window.removeEventListener("pointercancel", stop);
    };
  }, [dragging]);

  function toggleMute(): void {
    if (volume > 0) {
      lastNonZeroRef.current = volume;
      onChange(0);
    } else {
      onChange(lastNonZeroRef.current || 1);
    }
  }

  return (
    <div
      className={["player-bar-volume", className, dragging && "is-dragging"].filter(Boolean).join(" ")}
    >
      <IconButton
        variant="quiet"
        className="player-bar-icon player-bar-mute"
        label={volume === 0 ? "Unmute" : "Mute"}
        onClick={toggleMute}
      >
        {volume === 0 ? <VolumeMutedGlyph /> : <VolumeGlyph />}
      </IconButton>
      <div className="player-bar-volume-pop">
        <Slider
          className="player-bar-volume-track"
          label="Volume"
          min={0}
          max={100}
          value={Math.round(volume * 100)}
          onChange={(v) => onChange(v / 100)}
          onPointerDown={() => setDragging(true)}
        />
      </div>
    </div>
  );
}
