import type { ReactNode } from "react";
import {
  SPEED_MAX,
  SPEED_MIN,
  SPEED_PRESETS,
  SPEED_STEP,
  clampSpeed,
  formatSpeedValue,
} from "../player/constants";
import { Button, IconButton, Popover, SegmentedControl, Slider, useDropdown } from "../ui";
import { MinusGlyph, PlusGlyph } from "../ui/icons";

/** The player bar's speed control: a "1.25×" button opening a popover with a
 * 0.05-step slider, − / + nudges and the preset chips. `above`: what
 * a book in Learning has over them, its pace. */
export function SpeedControl({ speed, onChange, above }: { speed: number; onChange: (speed: number) => void; above?: ReactNode }) {
  const menu = useDropdown<HTMLDivElement>();
  const { open } = menu;

  const set = (v: number) => onChange(clampSpeed(v));
  const atMin = speed <= SPEED_MIN + 1e-9;
  const atMax = speed >= SPEED_MAX - 1e-9;

  return (
    <div className="player-bar-speed-wrap" ref={menu.wrapRef}>
      <Button variant="quiet"
        ref={menu.triggerRef}
        className="player-bar-speed"
        aria-label="Playback speed"
        title="Playback speed"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={menu.toggle}
      >
        {formatSpeedValue(speed)}×
      </Button>
      {open && (
        <Popover className="player-bar-popover player-bar-speed-popover" label="Playback speed" onClose={menu.close}>
          {above}
          <div className="player-bar-speed-value" aria-live="polite">
            {formatSpeedValue(speed)}×
          </div>
          <div className="player-bar-speed-row">
            <IconButton
              variant="quiet"
              className="player-bar-icon player-bar-speed-nudge"
              label="Slower"
              disabled={atMin}
              onClick={() => set(speed - SPEED_STEP)}
            >
              <MinusGlyph />
            </IconButton>
            <Slider
              knob="always"
              label="Speed"
              valueText={`${formatSpeedValue(speed)} times`}
              min={SPEED_MIN}
              max={SPEED_MAX}
              step={SPEED_STEP}
              value={speed}
              onChange={set}
            />
            <IconButton
              variant="quiet"
              className="player-bar-icon player-bar-speed-nudge"
              label="Faster"
              disabled={atMax}
              onClick={() => set(speed + SPEED_STEP)}
            >
              <PlusGlyph />
            </IconButton>
          </div>
          <SegmentedControl
            className="player-bar-speed-presets"
            label="Speed presets"
            fill
            value={String(SPEED_PRESETS.find((p) => Math.abs(speed - p) < 1e-6) ?? "")}
            options={SPEED_PRESETS.map((p) => [String(p), `${formatSpeedValue(p)}×`] as const)}
            onChange={(v) => set(Number(v))}
          />
        </Popover>
      )}
    </div>
  );
}
