import { forwardRef, type CSSProperties, type InputHTMLAttributes, type ReactNode } from "react";
import { cx } from "../cx";
import "./Slider.css";

type SliderProps = Omit<InputHTMLAttributes<HTMLInputElement>, "type" | "value" | "onChange" | "min" | "max" | "children"> & {
  /** Its accessible name. */
  label: string;
  value: number;
  min: number;
  max: number;
  onChange: (value: number) => void;
  /** How a screen reader says the value ("1:20 of 4:00", "1.25 times"). */
  valueText?: string;
  /** hover (default): the knob shows on hover, focus or while dragging (a
   * scrubber). always: the knob always shows (a setting, a popover made to
   * be dragged). */
  knob?: "hover" | "always";
  /** Keeps the knob up while a drag is in progress. */
  dragging?: boolean;
  /** For the wrapper (layout: width, flex). */
  className?: string;
  /** Drawn on the track under the fill (a buffer band). */
  children?: ReactNode;
};

/** A thin track filled up to the value, with a round knob: the seek bar,
 * volume, speed, engines per book, a blend's amounts. A real range input
 * sits on top, invisible, so dragging, arrow keys and screen readers work
 * as usual; its other props (onPointerUp, onBlur, …) pass through. */
export const Slider = forwardRef<HTMLInputElement, SliderProps>(function Slider(
  { label, value, min, max, onChange, valueText, knob = "hover", dragging, className, children, ...rest },
  ref,
) {
  const pct = max > min ? ((Math.min(Math.max(value, min), max) - min) / (max - min)) * 100 : 0;
  return (
    <div
      className={cx("ui-slider", knob === "always" && "ui-slider--knob", dragging && "ui-slider--dragging", className)}
      style={{ "--pct": `${pct}%` } as CSSProperties}
    >
      {children}
      <span className="ui-slider-fill" aria-hidden="true" />
      <span className="ui-slider-knob" aria-hidden="true" />
      <input
        ref={ref}
        type="range"
        aria-label={label}
        aria-valuetext={valueText}
        min={min}
        max={max}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        {...rest}
      />
    </div>
  );
});
