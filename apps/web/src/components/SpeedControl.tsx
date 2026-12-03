import { useEffect, useRef, useState } from "react";
import {
  SPEED_MAX,
  SPEED_MIN,
  SPEED_PRESETS,
  SPEED_STEP,
  clampSpeed,
  formatSpeedValue,
} from "../player/constants";
import { MinusGlyph, PlusGlyph } from "./playerIcons";

/** The player bar's speed control: a "1.25×" button opening a popover with a
 * 0.05-step slider, − / + nudges and the preset chips. */
export function SpeedControl({ speed, onChange }: { speed: number; onChange: (speed: number) => void }) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const set = (v: number) => onChange(clampSpeed(v));
  const atMin = speed <= SPEED_MIN + 1e-9;
  const atMax = speed >= SPEED_MAX - 1e-9;

  return (
    <div className="player-bar-speed-wrap" ref={rootRef}>
      <button
        type="button"
        className="player-bar-speed"
        aria-label="Playback speed"
        title="Playback speed"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        {formatSpeedValue(speed)}×
      </button>
      {open && (
        <div className="player-bar-popover player-bar-speed-popover" role="dialog" aria-label="Playback speed">
          <div className="player-bar-speed-value" aria-live="polite">
            {formatSpeedValue(speed)}×
          </div>
          <div className="player-bar-speed-row">
            <button
              type="button"
              className="player-bar-icon player-bar-speed-nudge"
              aria-label="Slower"
              disabled={atMin}
              onClick={() => set(speed - SPEED_STEP)}
            >
              <MinusGlyph />
            </button>
            <div
              className="player-bar-scrub player-bar-speed-track"
              style={{ "--pct": `${((speed - SPEED_MIN) / (SPEED_MAX - SPEED_MIN)) * 100}%` } as React.CSSProperties}
            >
              <span className="player-bar-fill" aria-hidden="true" />
              <span className="player-bar-knob" aria-hidden="true" />
              <input
                type="range"
                className="player-range player-bar-speed-slider"
                aria-label="Speed"
                aria-valuetext={`${formatSpeedValue(speed)} times`}
                min={SPEED_MIN}
                max={SPEED_MAX}
                step={SPEED_STEP}
                value={speed}
                onChange={(e) => set(Number(e.target.value))}
              />
            </div>
            <button
              type="button"
              className="player-bar-icon player-bar-speed-nudge"
              aria-label="Faster"
              disabled={atMax}
              onClick={() => set(speed + SPEED_STEP)}
            >
              <PlusGlyph />
            </button>
          </div>
          <div className="player-bar-speed-presets">
            {SPEED_PRESETS.map((p) => (
              <button
                key={p}
                type="button"
                className="player-bar-speed-chip"
                aria-pressed={Math.abs(speed - p) < 1e-6}
                onClick={() => set(p)}
              >
                {formatSpeedValue(p)}×
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
